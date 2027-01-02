"""End-to-end tests for YTPost MCP server, queue engine, x402 v2, and Telegram Stars/YooKassa billing bot."""
from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest

from mcp_youtube_bot import server
from mcp_youtube_bot.billing import BillingError, BillingStore
from mcp_youtube_bot.billing_bot import TokenBillingBot
from mcp_youtube_bot.config import Settings
from mcp_youtube_bot.engine import AutoposterEngine


def _make_settings(tmp_path: Path, mode: str = "byok", **overrides: Any) -> Settings:
    return Settings(
        data_dir=tmp_path,
        tz_offset_hours=3.0,
        default_language="ru",
        proxy_url="",
        telegram_bot_token="",
        telegram_admin_chat_id="100001",
        telegram_crosspost_channel="",
        billing_mode=mode,
        billing_db_path=tmp_path / "billing.sqlite3",
        free_calls_limit=int(overrides.get("free_calls_limit", 2)),
        x402_wallet=str(overrides.get("x402_wallet", "0x1234567890abcdef1234567890abcdef12345678")),
        x402_network="eip155:8453",
        x402_asset="0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
        x402_facilitator_url=str(overrides.get("x402_facilitator_url", "")),
        x402_facilitator_token="",
        x402_price_usdc_upload=0.05,
        x402_price_usdc_action=0.01,
        topup_url="https://t.me/test_topup_bot",
        billing_bot_token=str(overrides.get("billing_bot_token", "123:TEST_TOKEN")),
        yookassa_shop_id=str(overrides.get("yookassa_shop_id", "")),
        yookassa_secret_key=str(overrides.get("yookassa_secret_key", "")),
        mcp_public_url="https://mcp.example.com/mcp",
        mcp_ecom_public_url=str(overrides.get("mcp_ecom_public_url", "https://ecom.example.com/mcp")),
    )


def test_mcp_registers_all_23_tools_and_2_resources() -> None:
    tools = asyncio.run(server.mcp.list_tools())
    names = {t.name for t in tools}
    expected = {
        "billing_status",
        "youtube_get_transcript",
        "youtube_analyze_video",
        "youtube_get_thumbnails",
        "youtube_channel_feed",
        "youtube_search_public",
        "youtube_whoami",
        "youtube_list_videos",
        "youtube_search",
        "youtube_list_comments",
        "youtube_upload_video",
        "youtube_update_video",
        "youtube_delete_video",
        "youtube_set_thumbnail",
        "youtube_post_comment",
        "youtube_reply_comment",
        "youtube_like_video",
        "schedule_queue_list",
        "schedule_queue_add",
        "schedule_queue_remove",
        "schedule_toggle",
        "schedule_run_due",
        "runs_history",
    }
    assert expected.issubset(names)
    assert len(tools) == 23

    resources = asyncio.run(server.mcp.list_resources())
    uris = {str(r.uri) for r in resources}
    assert "youtube-mcp://pricing" in uris
    assert "youtube-mcp://queue" in uris


def test_queue_lifecycle_via_mcp_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_YOUTUBE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCP_YOUTUBE_BILLING_MODE", "byok")
    server.configure_runtime(str(tmp_path))

    add_res = json.loads(
        server.schedule_queue_add(
            item_id="test_short_1",
            date="2027-02-01",
            title="Test Short #Shorts",
            description="Demo description",
            url="https://example.com/demo.mp4",
            tags=["shorts", "demo"],
            crosspost_tg=True,
        )
    )
    assert add_res["ok"] is True
    assert add_res["added"] is True

    list_res = json.loads(server.schedule_queue_list())
    assert list_res["ok"] is True
    assert list_res["total"] == 1
    assert list_res["pending"] == 1

    tog = json.loads(server.schedule_toggle(False))
    assert tog["ok"] is True and tog["enabled"] is False

    rem = json.loads(server.schedule_queue_remove("test_short_1"))
    assert rem["ok"] is True and rem["removed"] == 1


def test_billing_api_key_credits_flow(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, mode="api_key")
    store = BillingStore(settings)

    with pytest.raises(BillingError) as exc:
        store.authorize_and_charge("youtube_upload_video", api_key="")
    assert exc.value.code == "API_KEY_REQUIRED"

    issued = store.create_key(owner="@buyer1", plan="starter", credits=6)
    key = issued["api_key"]
    r1 = store.authorize_and_charge("youtube_upload_video", api_key=key)
    assert r1["charged_credits"] == 5
    assert r1["credits_remaining"] == 1

    with pytest.raises(BillingError) as exc2:
        store.authorize_and_charge("youtube_upload_video", api_key=key)
    assert exc2.value.code == "INSUFFICIENT_CREDITS"

    top = store.topup_credits(issued["key_prefix"], 10)
    assert top["credits"] == 11
    r2 = store.authorize_and_charge("youtube_upload_video", api_key=key)
    assert r2["credits_remaining"] == 6

    summary = store.usage_summary()
    assert summary["total_calls"] == 2
    assert summary["total_credits_spent"] == 10


def test_billing_mcpize_and_x402_v2_modes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s_mcpize = _make_settings(tmp_path / "m", mode="mcpize", free_calls_limit=2)
    st_m = BillingStore(s_mcpize)
    st_m.authorize_and_charge("youtube_search", mcpize_user_id="u1", mcpize_plan_id="free")
    st_m.authorize_and_charge("youtube_search", mcpize_user_id="u1", mcpize_plan_id="free")
    with pytest.raises(BillingError) as exc:
        st_m.authorize_and_charge("youtube_search", mcpize_user_id="u1", mcpize_plan_id="free")
    assert exc.value.code == "PLAN_LIMIT_REACHED"
    pro_res = st_m.authorize_and_charge("youtube_upload_video", mcpize_user_id="u1", mcpize_plan_id="pro")
    assert pro_res["plan"] == "pro"

    # x402 v2 challenge & strict facilitator verification
    monkeypatch.delenv("MCP_YOUTUBE_X402_ALLOW_UNVERIFIED", raising=False)
    s_x402 = _make_settings(tmp_path / "x", mode="x402")
    st_x = BillingStore(s_x402)
    with pytest.raises(BillingError) as exc_x:
        st_x.authorize_and_charge("youtube_upload_video", x402_payment_header="")
    assert exc_x.value.code == "HTTP_402_PAYMENT_REQUIRED"
    assert exc_x.value.payment_details["network"] == "eip155:8453"
    assert exc_x.value.payment_details["amount"] == "50000"  # $0.05 USDC = 50000 micro-units
    decoded_hdr = json.loads(base64.b64decode(exc_x.value.payment_details["payment_required_header"]).decode("utf-8"))
    assert decoded_hdr["x402Version"] == 2

    # Invalid signature rejected
    with pytest.raises(BillingError) as bad_sig:
        st_x.authorize_and_charge("youtube_upload_video", x402_payment_header="not-valid-base64-json!!!")
    assert bad_sig.value.code == "X402_INVALID_SIGNATURE"

    # Without facilitator URL, unverified signatures MUST be rejected by default
    sig_b64 = base64.b64encode(json.dumps({"payer": "0xabc", "signature": "0xsig"}).encode("utf-8")).decode("ascii")
    with pytest.raises(BillingError) as no_fac:
        st_x.authorize_and_charge("youtube_upload_video", x402_payment_header=sig_b64)
    assert no_fac.value.code == "X402_FACILITATOR_NOT_CONFIGURED"

    # Explicit local dev flag allows mock signature
    monkeypatch.setenv("MCP_YOUTUBE_X402_ALLOW_UNVERIFIED", "1")
    ok_x = st_x.authorize_and_charge("youtube_upload_video", x402_payment_header=sig_b64)
    assert ok_x["charged_usdc"] == 0.05
    assert ok_x["payer"] == "0xabc"


def test_telegram_stars_passive_billing_bot_flow(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, mode="api_key")
    store = BillingStore(settings)
    bot = TokenBillingBot(settings, store)

    sent_calls: list[tuple[str, dict[str, Any]]] = []

    def fake_tg(method: str, payload: dict[str, Any], timeout: int = 35) -> dict[str, Any]:
        sent_calls.append((method, payload))
        return {"ok": True, "result": {}}

    bot._tg = fake_tg  # type: ignore[method-assign]

    # 1. Pre-checkout query answered immediately
    bot.handle_update({"pre_checkout_query": {"id": "pq_1"}})
    assert sent_calls[-1] == ("answerPreCheckoutQuery", {"pre_checkout_query_id": "pq_1", "ok": True})

    # 2. First Telegram Stars payment -> creates API key with 100 credits
    stars_update = {
        "message": {
            "chat": {"id": 555001},
            "from": {"id": 555001, "username": "alice_creator"},
            "successful_payment": {
                "currency": "XTR",
                "total_amount": 150,
                "invoice_payload": "stars:pack_100:ord_001",
                "telegram_payment_charge_id": "tg_chg_001",
            },
        }
    }
    bot.handle_update(stars_update)
    key_row = store.get_key_by_telegram_user(555001)
    assert key_row is not None
    assert key_row["credits"] == 100
    assert key_row["owner"] == "@alice_creator"

    # 3. Replay same order_id -> idempotent (no double credit!)
    bot.handle_update(stars_update)
    assert store.get_key_by_telegram_user(555001)["credits"] == 100  # type: ignore[index]

    # 4. Second purchase (pack_500) -> tops up same key to 600 credits
    bot.handle_update(
        {
            "message": {
                "chat": {"id": 555001},
                "from": {"id": 555001, "username": "alice_creator"},
                "successful_payment": {
                    "currency": "XTR",
                    "total_amount": 550,
                    "invoice_payload": "stars:pack_500:ord_002",
                    "telegram_payment_charge_id": "tg_chg_002",
                },
            }
        }
    )
    assert store.get_key_by_telegram_user(555001)["credits"] == 600  # type: ignore[index]
    assert store.usage_summary()["paid_orders"] == 2
    assert store.usage_summary()["sold_credits"] == 600

    # 5. Free trial for a brand new user -> 15 credits once (idempotent on 2nd click)
    bot.handle_update(
        {
            "callback_query": {
                "id": "cb_trial_1",
                "data": "trial",
                "from": {"id": 777002, "username": "bob_new", "language_code": "en"},
                "message": {"chat": {"id": 777002}},
            }
        }
    )
    bob = store.get_key_by_telegram_user(777002)
    assert bob is not None and bob["credits"] == 15 and bob["plan"] == "trial"
    bot.handle_update(
        {
            "callback_query": {
                "id": "cb_trial_2",
                "data": "trial",
                "from": {"id": 777002, "username": "bob_new", "language_code": "en"},
                "message": {"chat": {"id": 777002}},
            }
        }
    )
    assert store.get_key_by_telegram_user(777002)["credits"] == 15  # type: ignore[index]


def test_engine_tenant_isolation(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, mode="byok")
    eng_a = AutoposterEngine(settings, tenant_id="client_A")
    eng_b = AutoposterEngine(settings, tenant_id="client_B")
    eng_a.queue_add(item_id="a1", date="2027-01-10", title="A", url="https://example.com/a.mp4")
    assert eng_a.queue_list()["total"] == 1
    assert eng_b.queue_list()["total"] == 0

    # Path traversal across tenants must be blocked
    victim_token = eng_b.work_dir / "token.json"
    victim_token.write_text('{"refresh_token":"secret"}', encoding="utf-8")
    with pytest.raises(PermissionError):
        eng_a._resolve_video_file(file_path=str(victim_token))
    with pytest.raises(PermissionError):
        eng_a._resolve_video_file(url="http://127.0.0.1:8765/health")


def test_no_charge_on_failed_or_idle_tool_calls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_YOUTUBE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCP_YOUTUBE_BILLING_MODE", "api_key")
    monkeypatch.setenv("MCP_YOUTUBE_MULTI_TENANT", "1")
    _, store = server.configure_runtime(str(tmp_path))
    issued = store.create_key(owner="@tester", plan="starter", credits=10)
    monkeypatch.setenv("MCP_YOUTUBE_CLIENT_API_KEY", issued["api_key"])

    # 1. Idle schedule_run_due (0 uploads) MUST charge 0 credits
    idle_res = json.loads(server.schedule_run_due())
    assert idle_res["ok"] is True
    assert idle_res["status"] == "idle"
    assert idle_res["_billing"]["charged_credits"] == 0
    assert store.get_key_info(issued["api_key"])["credits"] == 10  # type: ignore[index]

    # 2. Failed youtube_upload_video (no token.json) MUST charge 0 credits
    fail_res = json.loads(server.youtube_upload_video(title="Fail Test"))
    assert fail_res["ok"] is False
    assert store.get_key_info(issued["api_key"])["credits"] == 10  # type: ignore[index]

    # 3. Direct resource_queue MUST be restricted in SaaS / multi-tenant mode
    q_res = json.loads(server.resource_queue())
    assert q_res.get("restricted") is True


def test_queue_validation_date_and_privacy(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path, mode="byok")
    eng = AutoposterEngine(settings)
    with pytest.raises(ValueError):
        eng.queue_add(item_id="bad_date", date="tomorrow", title="Oops", url="https://example.com/a.mp4")
    with pytest.raises(ValueError):
        eng.queue_add(item_id="bad_priv", date="2027-02-01", title="Oops", url="https://example.com/a.mp4", privacy_status="secret")


def test_zero_oauth_public_intel_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp_youtube_bot import public_intel

    assert public_intel.extract_video_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert public_intel.extract_video_id("https://youtu.be/dQw4w9WgXcQ?t=10") == "dQw4w9WgXcQ"
    assert public_intel.extract_video_id("https://www.youtube.com/shorts/dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    with pytest.raises(ValueError):
        public_intel.extract_video_id("not-a-valid-video-id")

    class _FakeResp:
        def __init__(self, text: str = "", json_data: Any = None, status_code: int = 200, headers: dict[str, str] | None = None):
            self.text = text
            self._json = json_data
            self.status_code = status_code
            self.headers = headers or {}

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self) -> Any:
            return self._json

    class _FakeSession:
        def post(self, url: str, **_kwargs: Any) -> _FakeResp:
            return _FakeResp(
                json_data={
                    "videoDetails": {
                        "title": "Zero-Zapier YouTube MCP Tutorial #Shorts",
                        "shortDescription": "Build an automated YouTube Shorts MCP server in Python without Zapier. #Shorts #MCP",
                        "keywords": ["youtube", "mcp", "shorts"],
                        "lengthSeconds": "45",
                        "viewCount": "12345",
                        "channelId": "UC1234567890123456789012",
                        "author": "Peter Dev",
                    },
                    "microformat": {
                        "playerMicroformatRenderer": {
                            "publishDate": "2027-01-01",
                            "category": "Science & Technology",
                        }
                    },
                    "captions": {
                        "playerCaptionsTracklistRenderer": {
                            "captionTracks": [
                                {"languageCode": "en", "baseUrl": "https://www.youtube.com/api/timedtext?v=dQw4w9WgXcQ&lang=en"}
                            ]
                        }
                    },
                }
            )

        def get(self, url: str, **_kwargs: Any) -> _FakeResp:
            if "timedtext" in url:
                return _FakeResp(
                    text=json.dumps(
                        {
                            "events": [
                                {"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "Hello YouTube MCP"}]},
                                {"tStartMs": 2000, "dDurationMs": 2500, "segs": [{"utf8": "zero OAuth works!"}]},
                            ]
                        }
                    )
                )
            if "feeds/videos.xml" in url:
                xml = """<?xml version="1.0" encoding="UTF-8"?>
                <feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/" xmlns="http://www.w3.org/2005/Atom">
                  <title>Peter Dev Channel</title>
                  <entry>
                    <yt:videoId>dQw4w9WgXcQ</yt:videoId>
                    <title>Demo Video</title>
                    <link rel="alternate" href="https://www.youtube.com/watch?v=dQw4w9WgXcQ"/>
                    <published>2027-01-01T00:00:00+00:00</published>
                    <media:group>
                      <media:description>Demo desc</media:description>
                      <media:community><media:statistics views="500"/></media:community>
                    </media:group>
                  </entry>
                </feed>"""
                return _FakeResp(text=xml)
            if "/results?" in url:
                data = {
                    "contents": {
                        "item": {
                            "videoRenderer": {
                                "videoId": "dQw4w9WgXcQ",
                                "title": {"runs": [{"text": "Top MCP Server"}]},
                                "ownerText": {"runs": [{"text": "Peter Dev"}]},
                                "viewCountText": {"simpleText": "10K views"},
                                "publishedTimeText": {"simpleText": "2 days ago"},
                                "lengthText": {"simpleText": "0:55"},
                            }
                        }
                    }
                }
                return _FakeResp(text=f"<html><script>var ytInitialData = {json.dumps(data)};</script></html>")
            return _FakeResp(text='"externalId":"UC1234567890123456789012"')

        def head(self, url: str, **_kwargs: Any) -> _FakeResp:
            ok = "maxresdefault" not in url
            return _FakeResp(status_code=200 if ok else 404, headers={"content-length": "42000"} if ok else {})

    monkeypatch.setattr(AutoposterEngine, "_requests_session", lambda self: _FakeSession())
    monkeypatch.setenv("MCP_YOUTUBE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MCP_YOUTUBE_BILLING_MODE", "api_key")
    monkeypatch.setenv("MCP_YOUTUBE_MULTI_TENANT", "1")
    _, store = server.configure_runtime(str(tmp_path))
    issued = store.create_key(owner="@zero_oauth_user", plan="trial", credits=15)
    monkeypatch.setenv("MCP_YOUTUBE_CLIENT_API_KEY", issued["api_key"])

    tr = json.loads(server.youtube_get_transcript("https://youtu.be/dQw4w9WgXcQ", include_timestamps=True))
    assert tr["ok"] is True
    assert "Hello YouTube MCP" in tr["text"]
    assert len(tr["segments"]) == 2
    assert tr["_billing"]["charged_credits"] == 1

    an = json.loads(server.youtube_analyze_video("dQw4w9WgXcQ"))
    assert an["ok"] is True
    assert an["is_short"] is True
    assert an["views"] == 12345
    assert an["tags_count"] == 3

    th = json.loads(server.youtube_get_thumbnails("dQw4w9WgXcQ"))
    assert th["ok"] is True
    assert th["best_thumbnail_url"].endswith("sddefault.jpg")

    cf = json.loads(server.youtube_channel_feed("@peterdev", limit=5))
    assert cf["ok"] is True
    assert cf["count"] == 1
    assert cf["videos"][0]["video_id"] == "dQw4w9WgXcQ"

    sp = json.loads(server.youtube_search_public("mcp server", limit=5, shorts_only=True))
    assert sp["ok"] is True
    assert sp["count"] == 1
    assert sp["videos"][0]["title"] == "Top MCP Server"

    # 5 calls * 1 token = 5 tokens spent -> 10 remaining
    assert store.get_key_info(issued["api_key"])["credits"] == 10  # type: ignore[index]
