"""Zero-OAuth YouTube Public Intelligence Tools (transcripts, video/SEO analysis, thumbnails, channel RSS, public search).

Works immediately with zero Google Cloud OAuth setup (`client_secret.json` / `token.json` NOT required).
All network calls honor `MCP_YOUTUBE_PROXY` via the caller's requests.Session.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import requests

USER_AGENT_WEB = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
CHANNEL_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{20,26}$")


def extract_video_id(video_url_or_id: str) -> str:
    """Extract an 11-character YouTube video ID from a URL or raw ID."""
    raw = (video_url_or_id or "").strip()
    if not raw:
        raise ValueError("video_url_or_id is required.")
    if VIDEO_ID_RE.match(raw):
        return raw

    parsed = urllib.parse.urlparse(raw if "://" in raw else f"https://{raw}")
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""

    if host in ("youtu.be", "www.youtu.be"):
        candidate = path.strip("/").split("/")[0]
        if VIDEO_ID_RE.match(candidate):
            return candidate

    if "youtube.com" in host or "youtube-nocookie.com" in host:
        qs = urllib.parse.parse_qs(parsed.query)
        if "v" in qs and qs["v"] and VIDEO_ID_RE.match(qs["v"][0]):
            return qs["v"][0]
        for prefix in ("/shorts/", "/embed/", "/live/", "/v/"):
            if path.startswith(prefix):
                candidate = path[len(prefix) :].split("/")[0]
                if VIDEO_ID_RE.match(candidate):
                    return candidate

    m = re.search(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})", raw)
    if m:
        return m.group(1)
    raise ValueError(f"Could not extract a valid 11-char YouTube video ID from `{video_url_or_id}`.")


def _extract_balanced_json(text: str, marker: str) -> dict[str, Any] | None:
    """Extract a top-level JSON object immediately following `marker` in HTML/JS."""
    idx = text.find(marker)
    if idx == -1:
        return None
    start = text.find("{", idx + len(marker))
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except json.JSONDecodeError:
                        return None
    return None


def _fetch_watch_html(sess: requests.Session, video_id: str, hl: str = "en") -> str:
    url = f"https://www.youtube.com/watch?v={video_id}&hl={urllib.parse.quote(hl)}&bpctr=9999999999"
    resp = sess.get(
        url,
        headers={
            "User-Agent": USER_AGENT_WEB,
            "Accept-Language": f"{hl},en;q=0.9",
            "Cookie": "SOCS=CAESEwgDEgk2ODE3NDU3MjQaAmVuIAEaBgiA_LyaBg; CONSENT=YES+cb.20260101-00-p0.en+FX+000",
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.text


def _fetch_innertube_player(sess: requests.Session, video_id: str, hl: str = "en") -> dict[str, Any]:
    """Call YouTube Innertube player endpoint (ANDROID client) to reliably obtain metadata & captions."""
    payload = {
        "context": {
            "client": {
                "clientName": "ANDROID",
                "clientVersion": "20.10.38",
                "androidSdkVersion": 34,
                "hl": hl,
                "gl": "US",
            }
        },
        "videoId": video_id,
    }
    resp = sess.post(
        "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
        json=payload,
        headers={
            "User-Agent": "com.google.android.youtube/20.10.38 (Linux; U; Android 14) gzip",
            "Content-Type": "application/json",
            "X-YouTube-Client-Name": "3",
            "X-YouTube-Client-Version": "20.10.38",
        },
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def _parse_caption_payload(raw_text: str) -> list[dict[str, Any]]:
    """Parse YouTube transcript XML (timedtext) or JSON3 into [{start, duration, text}]."""
    stripped = (raw_text or "").strip()
    if not stripped:
        return []

    if stripped.startswith("{"):
        data = json.loads(stripped)
        segments: list[dict[str, Any]] = []
        for ev in data.get("events", []):
            segs = ev.get("segs")
            if not segs:
                continue
            txt = "".join(str(s.get("utf8", "")) for s in segs).replace("\n", " ").strip()
            if not txt:
                continue
            start_ms = int(ev.get("tStartMs", 0))
            dur_ms = int(ev.get("dDurationMs", 0))
            segments.append(
                {
                    "start": round(start_ms / 1000.0, 2),
                    "duration": round(dur_ms / 1000.0, 2),
                    "text": html_lib.unescape(txt),
                }
            )
        return segments

    root = ET.fromstring(stripped)
    segments = []
    # Supports both <text start=".." dur=".."> and srv3 <p t=".." d="..">
    for node in root.iter():
        tag = node.tag.split("}")[-1]
        if tag == "text":
            txt = html_lib.unescape("".join(node.itertext())).replace("\n", " ").strip()
            if not txt:
                continue
            segments.append(
                {
                    "start": round(float(node.attrib.get("start", "0")), 2),
                    "duration": round(float(node.attrib.get("dur", "0")), 2),
                    "text": txt,
                }
            )
        elif tag == "p":
            txt = html_lib.unescape("".join(node.itertext())).replace("\n", " ").strip()
            if not txt:
                continue
            t_ms = float(node.attrib.get("t", "0"))
            d_ms = float(node.attrib.get("d", "0"))
            segments.append(
                {
                    "start": round(t_ms / 1000.0, 2),
                    "duration": round(d_ms / 1000.0, 2),
                    "text": txt,
                }
            )
    return segments


def get_transcript(
    sess: requests.Session,
    video_url_or_id: str,
    languages: list[str] | None = None,
    include_timestamps: bool = False,
) -> dict[str, Any]:
    """Fetch full transcript/subtitles of any public YouTube video or Short without OAuth."""
    video_id = extract_video_id(video_url_or_id)
    preferred = [str(l).strip().lower() for l in (languages or ["en", "ru"]) if str(l).strip()]
    if not preferred:
        preferred = ["en", "ru"]

    tracks: list[dict[str, Any]] = []
    video_title = ""

    # Try Innertube ANDROID first (fast & clean JSON), fall back to web watch page
    try:
        player = _fetch_innertube_player(sess, video_id, hl=preferred[0])
        video_title = str((player.get("videoDetails") or {}).get("title", ""))
        tracks = (
            (player.get("captions") or {})
            .get("playerCaptionsTracklistRenderer", {})
            .get("captionTracks", [])
        ) or []
    except Exception:
        tracks = []

    if not tracks:
        page_html = _fetch_watch_html(sess, video_id, hl=preferred[0])
        player = _extract_balanced_json(page_html, "ytInitialPlayerResponse =") or {}
        if not video_title:
            video_title = str((player.get("videoDetails") or {}).get("title", ""))
        tracks = (
            (player.get("captions") or {})
            .get("playerCaptionsTracklistRenderer", {})
            .get("captionTracks", [])
        ) or []

    if not tracks:
        raise RuntimeError(
            f"No public subtitles/captions found for video `{video_id}`. "
            "The video may have captions disabled or be private/age-restricted."
        )

    def _track_score(tr: dict[str, Any]) -> tuple[int, int]:
        lang_code = str(tr.get("languageCode", "")).lower()
        is_asr = 1 if tr.get("kind") == "asr" else 0
        for idx, pref in enumerate(preferred):
            if lang_code == pref or lang_code.startswith(pref + "-"):
                return (idx, is_asr)
        return (len(preferred) + 10, is_asr)

    chosen = sorted(tracks, key=_track_score)[0]
    base_url = str(chosen.get("baseUrl", "")).strip()
    if not base_url:
        raise RuntimeError(f"Caption track for `{video_id}` had no download URL.")

    # Prefer json3 when possible; fall back to default XML
    sep = "&" if "?" in base_url else "?"
    fetch_url = base_url if "fmt=" in base_url else f"{base_url}{sep}fmt=json3"
    cap_resp = sess.get(fetch_url, headers={"User-Agent": USER_AGENT_WEB}, timeout=20)
    cap_resp.raise_for_status()
    segments = _parse_caption_payload(cap_resp.text)
    if not segments and fetch_url != base_url:
        cap_resp2 = sess.get(base_url, headers={"User-Agent": USER_AGENT_WEB}, timeout=20)
        cap_resp2.raise_for_status()
        segments = _parse_caption_payload(cap_resp2.text)

    full_text = " ".join(seg["text"] for seg in segments).strip()
    available_langs = sorted({str(t.get("languageCode", "")) for t in tracks if t.get("languageCode")})

    out: dict[str, Any] = {
        "video_id": video_id,
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": video_title,
        "language": str(chosen.get("languageCode", "")),
        "is_auto_generated": chosen.get("kind") == "asr",
        "available_languages": available_langs,
        "segment_count": len(segments),
        "word_count": len(full_text.split()) if full_text else 0,
        "char_count": len(full_text),
        "text": full_text,
    }
    if include_timestamps:
        out["segments"] = segments
    return out


def get_thumbnails(
    sess: requests.Session,
    video_url_or_id: str,
    verify_availability: bool = True,
) -> dict[str, Any]:
    """Return all standard YouTube thumbnail URLs and optionally verify which highest-res versions exist."""
    video_id = extract_video_id(video_url_or_id)
    variants = [
        ("maxresdefault", "1280x720", f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg"),
        ("sddefault", "640x480", f"https://i.ytimg.com/vi/{video_id}/sddefault.jpg"),
        ("hq720", "1280x720", f"https://i.ytimg.com/vi/{video_id}/hq720.jpg"),
        ("hqdefault", "480x360", f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"),
        ("mqdefault", "320x180", f"https://i.ytimg.com/vi/{video_id}/mqdefault.jpg"),
        ("default", "120x90", f"https://i.ytimg.com/vi/{video_id}/default.jpg"),
    ]
    items: list[dict[str, Any]] = []
    best_url = variants[3][2]  # hqdefault fallback

    for name, res, url in variants:
        entry: dict[str, Any] = {"quality": name, "expected_resolution": res, "url": url}
        if verify_availability:
            try:
                r = sess.head(url, headers={"User-Agent": USER_AGENT_WEB}, timeout=8)
                ok = r.status_code == 200
                entry["available"] = ok
                if "content-length" in r.headers:
                    entry["bytes"] = int(r.headers["content-length"])
            except Exception:
                entry["available"] = False
        items.append(entry)

    if verify_availability:
        for it in items:
            if it.get("available"):
                best_url = it["url"]
                break
    else:
        best_url = variants[0][2]

    return {
        "video_id": video_id,
        "best_thumbnail_url": best_url,
        "thumbnails": items,
    }


def analyze_video(sess: requests.Session, video_url_or_id: str) -> dict[str, Any]:
    """Analyze any public YouTube video/Short (metadata, tags, views, duration, Shorts check, SEO audit) without OAuth."""
    video_id = extract_video_id(video_url_or_id)
    player: dict[str, Any] = {}

    try:
        player = _fetch_innertube_player(sess, video_id)
    except Exception:
        player = {}

    vd = player.get("videoDetails") or {}
    mf = (player.get("microformat") or {}).get("playerMicroformatRenderer") or {}

    if not vd.get("title"):
        page_html = _fetch_watch_html(sess, video_id)
        player = _extract_balanced_json(page_html, "ytInitialPlayerResponse =") or {}
        vd = player.get("videoDetails") or {}
        mf = (player.get("microformat") or {}).get("playerMicroformatRenderer") or {}

    if not vd.get("title"):
        # Final fallback to public oEmbed
        oe = sess.get(
            f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json",
            headers={"User-Agent": USER_AGENT_WEB},
            timeout=12,
        )
        oe.raise_for_status()
        oed = oe.json()
        vd = {"title": oed.get("title", ""), "author": oed.get("author_name", "")}

    title = str(vd.get("title", ""))
    description = str(vd.get("shortDescription", ""))
    keywords = [str(k) for k in (vd.get("keywords") or [])]
    duration_sec = int(vd.get("lengthSeconds") or 0)
    views = int(vd.get("viewCount") or 0)
    channel_id = str(vd.get("channelId", ""))
    author = str(vd.get("author", ""))
    publish_date = str(mf.get("publishDate") or mf.get("uploadDate") or "")
    category = str(mf.get("category") or "")
    is_short = (0 < duration_sec <= 62) or ("#shorts" in (title + " " + description).lower())

    hashtags = re.findall(r"#[A-Za-zА-Яа-яЁё0-9_]+", title + " " + description)
    tips: list[str] = []
    if len(title) > 70:
        tips.append(f"Title is {len(title)} chars (may truncate on mobile; aim for 40-65 chars).")
    elif len(title) < 20:
        tips.append("Title is very short; add primary search keyword or curiosity hook.")
    if len(description) < 120:
        tips.append("Description is under 120 chars; expand first 2 lines with target keywords and CTA.")
    if not keywords:
        tips.append("No video tags detected; add 5-12 relevant tags.")
    if len(hashtags) > 5:
        tips.append(f"Found {len(hashtags)} hashtags; YouTube recommends 3-5 focused hashtags.")
    if is_short and "#shorts" not in (title + " " + description).lower():
        tips.append("Detected Short duration (<=60s) without #Shorts hashtag.")

    captions_list = (
        (player.get("captions") or {})
        .get("playerCaptionsTracklistRenderer", {})
        .get("captionTracks", [])
    ) or []

    return {
        "video_id": video_id,
        "url": f"https://www.youtube.com/shorts/{video_id}" if is_short else f"https://www.youtube.com/watch?v={video_id}",
        "title": title,
        "channel_name": author,
        "channel_id": channel_id,
        "channel_url": f"https://www.youtube.com/channel/{channel_id}" if channel_id else "",
        "is_short": is_short,
        "duration_seconds": duration_sec,
        "views": views,
        "publish_date": publish_date,
        "category": category,
        "is_live": bool(vd.get("isLiveContent", False)),
        "tags_count": len(keywords),
        "tags": keywords[:30],
        "hashtags": hashtags[:15],
        "caption_languages": sorted({str(t.get("languageCode", "")) for t in captions_list if t.get("languageCode")}),
        "description": description[:2000],
        "best_thumbnail_url": f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg",
        "seo_audit": {
            "title_length": len(title),
            "description_length": len(description),
            "hashtag_count": len(hashtags),
            "has_tags": bool(keywords),
            "has_captions": bool(captions_list),
            "recommendations": tips or ["Metadata looks well-optimized!"],
        },
    }


def _resolve_channel_id(sess: requests.Session, channel_id_or_handle: str) -> str:
    raw = (channel_id_or_handle or "").strip()
    if not raw:
        raise ValueError("channel_id_or_handle is required.")
    if CHANNEL_ID_RE.match(raw):
        return raw

    m_cid = re.search(r"/channel/(UC[A-Za-z0-9_-]{20,26})", raw)
    if m_cid:
        return m_cid.group(1)

    if raw.startswith("http://") or raw.startswith("https://"):
        url = raw
    elif raw.startswith("@"):
        url = f"https://www.youtube.com/{raw}"
    else:
        url = f"https://www.youtube.com/@{raw}"

    # 1. Primary: YouTube Innertube resolve_url (works globally including EU/NL without GDPR consent pages)
    try:
        r_api = sess.post(
            "https://www.youtube.com/youtubei/v1/navigation/resolve_url?prettyPrint=false",
            json={
                "context": {"client": {"clientName": "WEB", "clientVersion": "2.20260101.00.00", "hl": "en", "gl": "US"}},
                "url": url,
            },
            headers={"User-Agent": USER_AGENT_WEB, "Content-Type": "application/json"},
            timeout=15,
        )
        if r_api.status_code == 200:
            bid = ((r_api.json().get("endpoint") or {}).get("browseEndpoint") or {}).get("browseId", "")
            if CHANNEL_ID_RE.match(str(bid)):
                return str(bid)
    except Exception:
        pass

    # 2. Fallback: direct channel HTML with EU SOCS consent cookie
    resp = sess.get(
        url,
        headers={
            "User-Agent": USER_AGENT_WEB,
            "Cookie": "SOCS=CAESEwgDEgk2ODE3NDU3MjQaAmVuIAEaBgiA_LyaBg; CONSENT=YES+cb.20260101-00-p0.en+FX+000",
        },
        timeout=20,
    )
    resp.raise_for_status()
    text = resp.text

    for pat in (
        r'"externalId"\s*:\s*"(UC[A-Za-z0-9_-]{20,26})"',
        r'"channelId"\s*:\s*"(UC[A-Za-z0-9_-]{20,26})"',
        r'<meta\s+itemprop="identifier"\s+content="(UC[A-Za-z0-9_-]{20,26})"',
        r"youtube\.com/channel/(UC[A-Za-z0-9_-]{20,26})",
    ):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    raise RuntimeError(f"Could not resolve YouTube channel ID for `{channel_id_or_handle}`.")


def get_channel_feed(
    sess: requests.Session,
    channel_id_or_handle: str,
    limit: int = 10,
) -> dict[str, Any]:
    """Fetch latest public videos of any YouTube channel via Atom RSS feed (zero OAuth, zero quota)."""
    channel_id = _resolve_channel_id(sess, channel_id_or_handle)
    rss_url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    resp = sess.get(rss_url, headers={"User-Agent": USER_AGENT_WEB}, timeout=20)
    resp.raise_for_status()

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
        "media": "http://search.yahoo.com/mrss/",
    }
    root = ET.fromstring(resp.text)
    channel_title = (root.findtext("atom:title", default="", namespaces=ns) or "").strip()
    entries = root.findall("atom:entry", ns)[: max(1, min(int(limit), 15))]

    videos: list[dict[str, Any]] = []
    for entry in entries:
        vid = (entry.findtext("yt:videoId", default="", namespaces=ns) or "").strip()
        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip()
        published = (entry.findtext("atom:published", default="", namespaces=ns) or "").strip()
        link_el = entry.find("atom:link", ns)
        link = link_el.attrib.get("href", f"https://www.youtube.com/watch?v={vid}") if link_el is not None else f"https://www.youtube.com/watch?v={vid}"
        group = entry.find("media:group", ns)
        desc = ""
        views = 0
        if group is not None:
            desc = (group.findtext("media:description", default="", namespaces=ns) or "").strip()
            comm = group.find("media:community", ns)
            if comm is not None:
                stats = comm.find("media:statistics", ns)
                if stats is not None and stats.attrib.get("views", "").isdigit():
                    views = int(stats.attrib["views"])
        videos.append(
            {
                "video_id": vid,
                "title": title,
                "url": link,
                "published": published,
                "views": views,
                "thumbnail_url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else "",
                "description_preview": desc[:260],
            }
        )

    return {
        "channel_id": channel_id,
        "channel_title": channel_title,
        "rss_url": rss_url,
        "count": len(videos),
        "videos": videos,
    }


def _text_from_runs(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        if "simpleText" in obj:
            return str(obj["simpleText"])
        if "runs" in obj and isinstance(obj["runs"], list):
            return "".join(str(r.get("text", "")) for r in obj["runs"] if isinstance(r, dict))
    return ""


def _walk_video_renderers(node: Any, out: list[dict[str, Any]], limit: int) -> None:
    if len(out) >= limit:
        return
    if isinstance(node, dict):
        if "videoRenderer" in node and isinstance(node["videoRenderer"], dict):
            vr = node["videoRenderer"]
            vid = str(vr.get("videoId", ""))
            if vid:
                out.append(
                    {
                        "video_id": vid,
                        "url": f"https://www.youtube.com/watch?v={vid}",
                        "title": _text_from_runs(vr.get("title")),
                        "channel_name": _text_from_runs(vr.get("ownerText") or vr.get("longBylineText")),
                        "views_text": _text_from_runs(vr.get("viewCountText") or vr.get("shortViewCountText")),
                        "published_text": _text_from_runs(vr.get("publishedTimeText")),
                        "duration_text": _text_from_runs(vr.get("lengthText")),
                        "thumbnail_url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    }
                )
            return
        for val in node.values():
            _walk_video_renderers(val, out, limit)
    elif isinstance(node, list):
        for item in node:
            _walk_video_renderers(item, out, limit)


def search_public(
    sess: requests.Session,
    query: str,
    limit: int = 10,
    shorts_only: bool = False,
) -> dict[str, Any]:
    """Search public YouTube videos/Shorts by keyword without Google OAuth or API quota."""
    q = (query or "").strip()
    if not q:
        raise ValueError("query is required.")
    search_q = f"{q} #shorts" if shorts_only and "#shorts" not in q.lower() else q
    url = f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(search_q)}"
    resp = sess.get(
        url,
        headers={
            "User-Agent": USER_AGENT_WEB,
            "Accept-Language": "en-US,en;q=0.9",
            "Cookie": "SOCS=CAESEwgDEgk2ODE3NDU3MjQaAmVuIAEaBgiA_LyaBg; CONSENT=YES+cb.20260101-00-p0.en+FX+000",
        },
        timeout=20,
    )
    resp.raise_for_status()
    data = _extract_balanced_json(resp.text, "var ytInitialData =") or _extract_balanced_json(
        resp.text, "ytInitialData ="
    )
    if not data:
        raise RuntimeError("Could not parse public YouTube search results.")

    results: list[dict[str, Any]] = []
    _walk_video_renderers(data, results, max(1, min(int(limit), 25)))
    return {
        "query": q,
        "shorts_only": shorts_only,
        "count": len(results),
        "videos": results,
    }
