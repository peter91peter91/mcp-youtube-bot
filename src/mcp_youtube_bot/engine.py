"""Core Zero-Zapier YouTube Data API v3 + Telegram Automation Engine."""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import tempfile
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

import google_auth_httplib2
import httplib2
import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from . import public_intel
from .config import Settings

SCOPES = [
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.upload",
]


VALID_PRIVACY_STATUSES = {"public", "unlisted", "private"}
RESTRICTED_INTERNAL_FILENAMES = {"token.json", "client_secret.json", "billing.sqlite3", ".env"}


def _safe_tenant_slug(tenant_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", tenant_id)[:48] or "default"


def _strip_https_urls(text: str) -> str:
    return re.sub(r"https?://\S+", "", text).replace("  ", " ").strip()


def _validate_iso_date(date_str: str) -> str:
    cleaned = (date_str or "").strip()
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Invalid date `{date_str}`. Expected YYYY-MM-DD (e.g. 2027-01-15).") from exc
    return cleaned


def _validate_privacy(status: str) -> str:
    cleaned = (status or "").strip().lower()
    if cleaned not in VALID_PRIVACY_STATUSES:
        raise ValueError(f"Invalid privacy_status `{status}`. Allowed: public, unlisted, private.")
    return cleaned


class AutoposterEngine:
    """Direct YouTube + Telegram publishing, scheduling, and channel management engine."""

    def __init__(self, settings: Settings, tenant_id: str | None = None):
        self.settings = settings
        self.is_tenant = bool(tenant_id)
        if tenant_id:
            self.work_dir = (settings.data_dir / "tenants" / _safe_tenant_slug(tenant_id)).resolve()
        else:
            self.work_dir = settings.data_dir.resolve()
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.client_secret_file = self.work_dir / "client_secret.json"
        self.token_file = self.work_dir / "token.json"
        self.schedule_file = self.work_dir / "schedule.json"
        self.runs_file = self.work_dir / "runs.json"

    def _safe_local_path(self, raw_path: str) -> Path:
        p = Path(raw_path)
        if not p.is_absolute():
            p = self.work_dir / p
        resolved = p.resolve()
        if self.is_tenant:
            if not resolved.is_relative_to(self.work_dir):
                raise PermissionError("Access denied: file_path must stay inside the isolated tenant directory.")
            if resolved.name.lower() in RESTRICTED_INTERNAL_FILENAMES:
                raise PermissionError(f"Access denied: reading internal file `{resolved.name}` is not allowed.")
        return resolved

    def _validate_public_url(self, clean_url: str) -> None:
        parsed = urllib.parse.urlparse(clean_url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"Invalid video URL `{clean_url}`: only http:// and https:// URLs are allowed.")
        host = parsed.hostname.strip().lower()
        if host in ("169.254.169.254", "metadata.google.internal"):
            raise PermissionError("Access denied: cloud metadata URLs are blocked.")
        if self.is_tenant:
            if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0", "host.docker.internal"):
                raise PermissionError("Access denied: private/loopback URLs are blocked in multi-tenant mode.")
            try:
                infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
                for _, _, _, _, sockaddr in infos:
                    ip_obj = ipaddress.ip_address(sockaddr[0])
                    if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                        raise PermissionError("Access denied: URL resolves to a private or loopback IP address.")
            except PermissionError:
                raise
            except OSError:
                pass

    # ------------------------------------------------------------------
    # Network & Proxy Helpers
    # ------------------------------------------------------------------
    def _requests_session(self) -> requests.Session:
        sess = requests.Session()
        if self.settings.proxy_url:
            sess.proxies = {"http": self.settings.proxy_url, "https": self.settings.proxy_url}
        return sess

    def _httplib2_http(self, timeout: int = 90) -> httplib2.Http:
        proxy = self.settings.proxy_url
        if not proxy:
            return httplib2.Http(timeout=timeout)
        u = urllib.parse.urlparse(proxy)
        scheme = (u.scheme or "http").lower()
        if scheme in ("socks5", "socks5h"):
            ptype = httplib2.socks.PROXY_TYPE_SOCKS5
        elif scheme == "socks4":
            ptype = httplib2.socks.PROXY_TYPE_SOCKS4
        else:
            ptype = httplib2.socks.PROXY_TYPE_HTTP
        pinfo = httplib2.ProxyInfo(
            proxy_type=ptype,
            proxy_host=u.hostname or "127.0.0.1",
            proxy_port=u.port or (1080 if "socks" in scheme else 8080),
            proxy_rdns=True,
            proxy_user=urllib.parse.unquote(u.username) if u.username else None,
            proxy_pass=urllib.parse.unquote(u.password) if u.password else None,
        )
        return httplib2.Http(proxy_info=pinfo, timeout=timeout)

    def _now_iso(self) -> str:
        return datetime.now(self.settings.tz).isoformat(timespec="seconds")

    # ------------------------------------------------------------------
    # Telegram Helpers
    # ------------------------------------------------------------------
    def notify_telegram(self, text: str, chat_id: str | int | None = None) -> bool:
        token = self.settings.telegram_bot_token
        target = chat_id if chat_id is not None else self.settings.telegram_admin_chat_id
        if not token or not target:
            return False
        try:
            sess = self._requests_session()
            r = sess.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": int(target) if str(target).lstrip("-").isdigit() else str(target),
                    "text": text,
                    "disable_web_page_preview": True,
                },
                timeout=20,
            )
            return r.status_code == 200
        except Exception:
            return False

    def send_telegram_video(self, video_path: Path, caption: str, chat_id: str | int) -> bool:
        token = self.settings.telegram_bot_token
        if not token or not chat_id or not video_path.exists():
            return False
        try:
            sess = self._requests_session()
            with open(video_path, "rb") as f:
                r = sess.post(
                    f"https://api.telegram.org/bot{token}/sendVideo",
                    data={"chat_id": str(chat_id), "caption": caption[:1024], "supports_streaming": "true"},
                    files={"video": (video_path.name, f, "video/mp4")},
                    timeout=120,
                )
            return r.status_code == 200
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Run History
    # ------------------------------------------------------------------
    def _record_run(self, action: str, status: str, item_id: str = "", details: dict[str, Any] | None = None) -> None:
        runs: list[dict[str, Any]] = []
        if self.runs_file.exists():
            try:
                runs = json.loads(self.runs_file.read_text(encoding="utf-8"))
            except Exception:
                runs = []
        runs.append(
            {
                "ts": self._now_iso(),
                "action": action,
                "item_id": item_id,
                "status": status,
                "details": details or {},
            }
        )
        self.runs_file.write_text(json.dumps(runs[-200:], ensure_ascii=False, indent=2), encoding="utf-8")

    def get_runs(self, limit: int = 15) -> dict[str, Any]:
        if not self.runs_file.exists():
            return {"count": 0, "runs": []}
        runs = json.loads(self.runs_file.read_text(encoding="utf-8"))
        sliced = runs[-max(1, min(100, limit)) :]
        return {"count": len(sliced), "runs": sliced}

    # ------------------------------------------------------------------
    # OAuth & YouTube API Client
    # ------------------------------------------------------------------
    def _get_credentials(self, interactive: bool = False) -> Credentials:
        creds: Credentials | None = None
        if self.token_file.exists():
            creds = Credentials.from_authorized_user_file(str(self.token_file), SCOPES)
        if creds and creds.valid:
            return creds
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request(session=self._requests_session()))
            self.token_file.write_text(creds.to_json(), encoding="utf-8")
            return creds
        if not interactive:
            raise RuntimeError(
                f"No valid YouTube OAuth token at {self.token_file}. Run `mcp-youtube-bot --auth` once to authorize."
            )
        if not self.client_secret_file.exists():
            raise FileNotFoundError(
                f"Place Google Cloud OAuth Desktop client JSON at: {self.client_secret_file}"
            )
        flow = InstalledAppFlow.from_client_secrets_file(str(self.client_secret_file), SCOPES)
        if self.settings.proxy_url:
            flow.oauth2session.proxies = {"http": self.settings.proxy_url, "https": self.settings.proxy_url}
        creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
        self.token_file.write_text(creds.to_json(), encoding="utf-8")
        return creds

    def _youtube(self, interactive: bool = False):
        creds = self._get_credentials(interactive=interactive)
        authed_http = google_auth_httplib2.AuthorizedHttp(creds, http=self._httplib2_http(timeout=90))
        return build("youtube", "v3", http=authed_http, cache_discovery=False)

    def authorize_interactive(self) -> dict[str, Any]:
        yt = self._youtube(interactive=True)
        info = self._whoami_with_client(yt)
        return {"authorized": True, "token_file": str(self.token_file), "channel": info}

    # ------------------------------------------------------------------
    # YouTube Channel & Video Operations
    # ------------------------------------------------------------------
    def _whoami_with_client(self, yt) -> dict[str, Any]:
        resp = yt.channels().list(part="snippet,statistics", mine=True).execute()
        items = resp.get("items", [])
        if not items:
            return {"found": False, "message": "No YouTube channel attached to this Google account."}
        ch = items[0]
        sn = ch.get("snippet", {})
        st = ch.get("statistics", {})
        return {
            "found": True,
            "channel_id": ch.get("id"),
            "title": sn.get("title"),
            "handle": sn.get("customUrl"),
            "subscribers": int(st.get("subscriberCount", 0)),
            "videos": int(st.get("videoCount", 0)),
            "views": int(st.get("viewCount", 0)),
        }

    def whoami(self) -> dict[str, Any]:
        return self._whoami_with_client(self._youtube(interactive=False))

    def list_videos(self, limit: int = 15) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        ch = yt.channels().list(part="contentDetails", mine=True).execute()
        items = ch.get("items", [])
        if not items:
            return {"count": 0, "videos": []}
        uploads_pl = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        pl_items = (
            yt.playlistItems()
            .list(part="snippet,contentDetails", playlistId=uploads_pl, maxResults=max(1, min(50, limit)))
            .execute()
        )
        vid_ids = [it["contentDetails"]["videoId"] for it in pl_items.get("items", [])]
        if not vid_ids:
            return {"count": 0, "videos": []}
        vids = yt.videos().list(part="snippet,statistics,status", id=",".join(vid_ids)).execute()
        out = []
        for v in vids.get("items", []):
            sn = v.get("snippet", {})
            st = v.get("statistics", {})
            stt = v.get("status", {})
            out.append(
                {
                    "video_id": v["id"],
                    "url": f"https://www.youtube.com/watch?v={v['id']}",
                    "title": sn.get("title", ""),
                    "privacy_status": stt.get("privacyStatus", "unknown"),
                    "published_at": sn.get("publishedAt", ""),
                    "views": int(st.get("viewCount", 0)),
                    "likes": int(st.get("likeCount", 0)),
                    "comments": int(st.get("commentCount", 0)),
                }
            )
        return {"count": len(out), "videos": out}

    def search_videos(self, query: str, limit: int = 10, language: str | None = None) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        lang = (language or self.settings.default_language).strip()
        params: dict[str, Any] = {
            "part": "snippet",
            "q": query,
            "type": "video",
            "order": "relevance",
            "maxResults": max(1, min(25, limit)),
        }
        if lang:
            params["relevanceLanguage"] = lang
        resp = yt.search().list(**params).execute()
        results = []
        for it in resp.get("items", []):
            vid_id = it["id"]["videoId"]
            sn = it["snippet"]
            results.append(
                {
                    "video_id": vid_id,
                    "url": f"https://www.youtube.com/watch?v={vid_id}",
                    "title": sn.get("title", ""),
                    "channel": sn.get("channelTitle", ""),
                    "published_at": sn.get("publishedAt", ""),
                }
            )
        return {"query": query, "count": len(results), "results": results}

    def update_video(
        self,
        video_id: str,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        privacy_status: str | None = None,
    ) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        resp = yt.videos().list(part="snippet,status", id=video_id).execute()
        items = resp.get("items", [])
        if not items:
            raise ValueError(f"Video not found: {video_id}")
        v = items[0]
        sn = v["snippet"]
        st = v["status"]
        if title is not None:
            sn["title"] = title[:100]
        if description is not None:
            sn["description"] = description[:5000]
        if tags is not None:
            sn["tags"] = tags
        if privacy_status is not None:
            st["privacyStatus"] = _validate_privacy(privacy_status)
        yt.videos().update(part="snippet,status", body={"id": video_id, "snippet": sn, "status": st}).execute()
        self._record_run("update_video", "ok", video_id, {"title": sn.get("title")})
        return {
            "updated": True,
            "video_id": video_id,
            "url": f"https://www.youtube.com/watch?v={video_id}",
            "title": sn.get("title"),
            "privacy_status": st.get("privacyStatus"),
        }

    def delete_video(self, video_id: str) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        yt.videos().delete(id=video_id).execute()
        self._record_run("delete_video", "ok", video_id)
        return {"deleted": True, "video_id": video_id}

    def set_thumbnail(self, video_id: str, image_path: str) -> dict[str, Any]:
        p = self._safe_local_path(image_path)
        if not p.exists():
            raise FileNotFoundError(f"Thumbnail file not found: {p}")
        mime = "image/png" if p.suffix.lower() == ".png" else "image/jpeg"
        yt = self._youtube(interactive=False)
        media = MediaFileUpload(str(p), mimetype=mime)
        try:
            yt.thumbnails().set(videoId=video_id, media_body=media).execute()
        finally:
            try:
                media.stream().close()
            except Exception:
                pass
        self._record_run("thumbnail", "ok", video_id, {"file": p.name})
        return {"updated": True, "video_id": video_id, "thumbnail": p.name}

    def post_comment(self, video_id: str, text: str) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        body = {"snippet": {"videoId": video_id, "topLevelComment": {"snippet": {"textOriginal": text}}}}
        resp = yt.commentThreads().insert(part="snippet", body=body).execute()
        cid = resp["id"]
        self._record_run("comment", "ok", video_id, {"comment_id": cid})
        return {"posted": True, "video_id": video_id, "comment_id": cid}

    def list_comments(self, video_id: str | None = None, limit: int = 20) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        max_res = max(1, min(50, limit))
        if video_id:
            resp = yt.commentThreads().list(part="snippet", videoId=video_id, maxResults=max_res).execute()
        else:
            ch = yt.channels().list(part="id", mine=True).execute()
            if not ch.get("items"):
                return {"count": 0, "comments": []}
            ch_id = ch["items"][0]["id"]
            resp = yt.commentThreads().list(part="snippet", allThreadsRelatedToChannelId=ch_id, maxResults=max_res).execute()
        out = []
        for it in resp.get("items", []):
            top = it["snippet"]["topLevelComment"]
            sn = top["snippet"]
            out.append(
                {
                    "comment_id": top["id"],
                    "video_id": sn.get("videoId"),
                    "author": sn.get("authorDisplayName", ""),
                    "text": sn.get("textOriginal", ""),
                    "published_at": sn.get("publishedAt", ""),
                    "likes": int(sn.get("likeCount", 0)),
                }
            )
        return {"count": len(out), "comments": out}

    def reply_comment(self, parent_id: str, text: str) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        resp = yt.comments().insert(part="snippet", body={"snippet": {"parentId": parent_id, "textOriginal": text}}).execute()
        cid = resp["id"]
        self._record_run("reply", "ok", parent_id, {"reply_id": cid})
        return {"replied": True, "parent_id": parent_id, "reply_id": cid}

    def like_video(self, video_id: str) -> dict[str, Any]:
        yt = self._youtube(interactive=False)
        yt.videos().rate(id=video_id, rating="like").execute()
        self._record_run("like", "ok", video_id)
        return {"liked": True, "video_id": video_id}

    # ------------------------------------------------------------------
    # Video Resolution & Upload
    # ------------------------------------------------------------------
    def _resolve_video_file(self, file_path: str = "", url: str = "", item_id: str = "vid") -> tuple[Path, bool]:
        if file_path:
            p = self._safe_local_path(file_path)
            if p.exists():
                return p, False
            if not url:
                raise FileNotFoundError(f"Local video file not found: {p}")

        clean_url = (url or "").strip()
        if not clean_url:
            raise ValueError("Provide either `file_path` (local MP4) or `url` (public MP4 URL).")
        self._validate_public_url(clean_url)

        tmp = Path(tempfile.gettempdir()) / f"ymcp_{_safe_tenant_slug(item_id)}_{int(time.time())}.mp4"
        sess = self._requests_session()
        with sess.get(clean_url, headers={"User-Agent": "mcp-youtube-bot/1.0"}, timeout=120, stream=True) as r:
            r.raise_for_status()
            with open(tmp, "wb") as out_f:
                for chunk in r.iter_content(chunk_size=262144):
                    if chunk:
                        out_f.write(chunk)
        if tmp.stat().st_size < 10_000:
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"Downloaded video is too small (<10 KB): {clean_url}")
        return tmp, True

    def upload_video(
        self,
        title: str,
        description: str = "",
        file_path: str = "",
        url: str = "",
        tags: list[str] | None = None,
        privacy_status: str = "public",
        category_id: str = "28",
        language: str | None = None,
        author_comment: str = "",
        post_author_comment: bool = False,
        crosspost_tg: bool = False,
        tg_channel: str = "",
        tg_caption: str = "",
        thumbnail_path: str = "",
        strip_urls: bool = False,
        item_id: str = "direct_upload",
    ) -> dict[str, Any]:
        privacy_status = _validate_privacy(privacy_status)
        yt = self._youtube(interactive=False)
        video_path, is_temp = self._resolve_video_file(file_path=file_path, url=url, item_id=item_id)
        try:
            desc = (description or title).rstrip()
            if strip_urls:
                desc = _strip_https_urls(desc)
            lang = (language or self.settings.default_language).strip() or "en"
            body = {
                "snippet": {
                    "title": title[:100],
                    "description": desc[:5000],
                    "tags": tags or [],
                    "categoryId": str(category_id),
                    "defaultLanguage": lang,
                    "defaultAudioLanguage": lang,
                },
                "status": {
                    "privacyStatus": privacy_status,
                    "selfDeclaredMadeForKids": False,
                },
            }

            vid_id = ""
            last_exc: Exception | None = None
            for attempt in range(1, 4):
                media = None
                try:
                    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True, chunksize=2 * 1024 * 1024)
                    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
                    response = None
                    while response is None:
                        _, response = request.next_chunk()
                    vid_id = response["id"]
                    break
                except Exception as exc:
                    last_exc = exc
                    if attempt < 3:
                        time.sleep(attempt * 10)
                finally:
                    if media is not None:
                        try:
                            media.stream().close()
                        except Exception:
                            pass
            if not vid_id:
                raise RuntimeError(f"YouTube upload failed after 3 attempts: {last_exc}")

            thumb_ok = False
            if thumbnail_path:
                try:
                    self.set_thumbnail(vid_id, thumbnail_path)
                    thumb_ok = True
                except Exception:
                    thumb_ok = False

            comment_id = ""
            if post_author_comment and author_comment.strip():
                time.sleep(4)
                try:
                    cmt_text = _strip_https_urls(author_comment.strip()) if strip_urls else author_comment.strip()
                    comment_id = self.post_comment(vid_id, cmt_text)["comment_id"]
                except Exception:
                    comment_id = ""

            tg_ok = False
            target_tg = (tg_channel or self.settings.telegram_crosspost_channel).strip()
            if crosspost_tg and target_tg:
                tg_ok = self.send_telegram_video(video_path, tg_caption or title, target_tg)

            vid_url = f"https://www.youtube.com/shorts/{vid_id}" if "#shorts" in title.lower() else f"https://www.youtube.com/watch?v={vid_id}"
            self._record_run(
                "publish",
                "ok",
                item_id,
                {"video_id": vid_id, "comment_id": comment_id, "tg_crosspost": tg_ok, "thumbnail": thumb_ok},
            )
            self.notify_telegram(
                f"YouTube video published via @mcp_youtube_bot\nTitle: {title}\nURL: {vid_url}\n"
                f"Author comment: {'yes' if comment_id else 'no'} | TG crosspost: {'yes' if tg_ok else 'no'}"
            )
            return {
                "uploaded": True,
                "video_id": vid_id,
                "url": vid_url,
                "title": title[:100],
                "privacy_status": privacy_status,
                "thumbnail_set": thumb_ok,
                "author_comment_id": comment_id or None,
                "telegram_crossposted": tg_ok,
            }
        finally:
            if is_temp:
                video_path.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # Schedule & Queue Engine
    # ------------------------------------------------------------------
    def _default_schedule(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "publish_time": "11:00",
            "strip_urls_for_new_channel": False,
            "crosspost_tg_channel": self.settings.telegram_crosspost_channel,
            "default_footer": "",
            "default_author_comment": "",
            "queue": [],
        }

    def load_schedule(self) -> dict[str, Any]:
        if not self.schedule_file.exists():
            data = self._default_schedule()
            self.save_schedule(data)
            return data
        return json.loads(self.schedule_file.read_text(encoding="utf-8"))

    def save_schedule(self, data: dict[str, Any]) -> None:
        self.schedule_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def queue_list(self) -> dict[str, Any]:
        data = self.load_schedule()
        return {
            "enabled": bool(data.get("enabled", True)),
            "publish_time": data.get("publish_time") or data.get("publish_time_msk", "11:00"),
            "total": len(data.get("queue", [])),
            "pending": sum(1 for x in data.get("queue", []) if x.get("status") == "pending"),
            "queue": data.get("queue", []),
        }

    def queue_add(
        self,
        item_id: str,
        date: str,
        title: str,
        description: str = "",
        file_path: str = "",
        url: str = "",
        tags: list[str] | None = None,
        privacy_status: str = "public",
        crosspost_tg: bool = False,
        post_author_comment: bool = True,
        author_comment: str = "",
        thumbnail_path: str = "",
    ) -> dict[str, Any]:
        if not file_path and not url:
            raise ValueError("Provide either `file_path` or `url`.")
        date = _validate_iso_date(date)
        privacy_status = _validate_privacy(privacy_status)
        if file_path:
            self._safe_local_path(file_path)
        if url:
            self._validate_public_url(url.strip())
        if thumbnail_path:
            self._safe_local_path(thumbnail_path)
        data = self.load_schedule()
        if any(x.get("id") == item_id for x in data.get("queue", [])):
            raise ValueError(f"Queue item with id `{item_id}` already exists.")
        new_item: dict[str, Any] = {
            "id": item_id,
            "date": date,
            "file": file_path,
            "url": url,
            "title": title,
            "description": description or title,
            "tags": tags or ["shorts"],
            "privacy_status": privacy_status,
            "status": "pending",
            "crosspost_tg": bool(crosspost_tg),
            "post_author_comment": bool(post_author_comment),
            "video_id": None,
            "published_at": None,
        }
        if author_comment:
            new_item["author_comment"] = author_comment
        if thumbnail_path:
            new_item["thumbnail"] = thumbnail_path
        data.setdefault("queue", []).append(new_item)
        data["queue"].sort(key=lambda x: x.get("date", "9999-99-99"))
        self.save_schedule(data)
        return {"added": True, "item": new_item}

    def queue_remove(self, item_id: str) -> dict[str, Any]:
        data = self.load_schedule()
        before = len(data.get("queue", []))
        data["queue"] = [x for x in data.get("queue", []) if x.get("id") != item_id]
        removed = before - len(data["queue"])
        self.save_schedule(data)
        return {"removed": removed, "item_id": item_id}

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        data = self.load_schedule()
        data["enabled"] = bool(enabled)
        self.save_schedule(data)
        return {"enabled": bool(enabled)}

    def run_due(self, force_id: str | None = None) -> dict[str, Any]:
        data = self.load_schedule()
        if not force_id and not data.get("enabled", True):
            return {"status": "paused", "uploaded": 0, "message": "Schedule is disabled (enabled=false)."}

        today = datetime.now(self.settings.tz).strftime("%Y-%m-%d")
        targets = []
        for item in data.get("queue", []):
            if force_id:
                if item.get("id") == force_id:
                    targets.append(item)
            else:
                if item.get("status") == "pending" and item.get("date", "9999-99-99") <= today:
                    targets.append(item)
                    break

        if not targets:
            return {"status": "idle", "date": today, "uploaded": 0, "message": f"No pending items due on {today}."}

        results = []
        default_footer = data.get("default_footer", "")
        default_comment = data.get("default_author_comment", "")
        strip_urls_global = bool(data.get("strip_urls_for_new_channel", False))

        for item in targets:
            try:
                desc = (item.get("description") or item["title"]).rstrip()
                if item.get("append_footer", True) and default_footer and default_footer.strip() not in desc:
                    desc = desc + default_footer
                res = self.upload_video(
                    title=item["title"],
                    description=desc,
                    file_path=item.get("file", ""),
                    url=item.get("url", ""),
                    tags=item.get("tags", []),
                    privacy_status=item.get("privacy_status", "public"),
                    category_id=str(item.get("category_id", "28")),
                    author_comment=item.get("author_comment", default_comment),
                    post_author_comment=bool(item.get("post_author_comment", True)),
                    crosspost_tg=bool(item.get("crosspost_tg", False)),
                    tg_channel=item.get("crosspost_tg_channel", data.get("crosspost_tg_channel", "")),
                    tg_caption=item.get("tg_caption", ""),
                    thumbnail_path=item.get("thumbnail", ""),
                    strip_urls=strip_urls_global and bool(item.get("strip_urls", True)),
                    item_id=item["id"],
                )
                item["status"] = "published"
                item["video_id"] = res["video_id"]
                item["published_url"] = res["url"]
                item["published_at"] = self._now_iso()
                self.save_schedule(data)
                results.append({"id": item["id"], "status": "ok", **res})
            except Exception as exc:
                item["last_error"] = str(exc)[:400]
                self.save_schedule(data)
                self._record_run("publish", "error", item.get("id", ""), {"error": str(exc)[:300]})
                self.notify_telegram(f"YouTube autoposter error ({item.get('id')}): {str(exc)[:300]}")
                results.append({"id": item.get("id"), "status": "error", "error": str(exc)})

        return {
            "status": "completed",
            "uploaded": sum(1 for r in results if r["status"] == "ok"),
            "results": results,
        }

    # ------------------------------------------------------------------
    # Zero-OAuth Public Intelligence Tools (no client_secret.json needed)
    # ------------------------------------------------------------------
    def get_transcript(
        self,
        video_url_or_id: str,
        languages: list[str] | None = None,
        include_timestamps: bool = False,
    ) -> dict[str, Any]:
        return public_intel.get_transcript(
            self._requests_session(),
            video_url_or_id=video_url_or_id,
            languages=languages,
            include_timestamps=include_timestamps,
        )

    def analyze_video(self, video_url_or_id: str) -> dict[str, Any]:
        return public_intel.analyze_video(self._requests_session(), video_url_or_id=video_url_or_id)

    def get_thumbnails(self, video_url_or_id: str, verify_availability: bool = True) -> dict[str, Any]:
        return public_intel.get_thumbnails(
            self._requests_session(),
            video_url_or_id=video_url_or_id,
            verify_availability=verify_availability,
        )

    def get_channel_feed(self, channel_id_or_handle: str, limit: int = 10) -> dict[str, Any]:
        return public_intel.get_channel_feed(
            self._requests_session(),
            channel_id_or_handle=channel_id_or_handle,
            limit=limit,
        )

    def search_public(self, query: str, limit: int = 10, shorts_only: bool = False) -> dict[str, Any]:
        return public_intel.search_public(
            self._requests_session(),
            query=query,
            limit=limit,
            shorts_only=shorts_only,
        )
