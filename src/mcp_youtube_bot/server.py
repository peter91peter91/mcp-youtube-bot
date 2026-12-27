"""MCP SDK v2 server exposing 18 YouTube + Telegram Autoposter tools with built-in monetization."""
from __future__ import annotations

import json
import os
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import __version__
from .billing import TOOL_CREDIT_COSTS, BillingError, BillingStore
from .config import Settings
from .engine import AutoposterEngine

mcp = MCPServer(
    name="mcp-youtube-bot",
    title="YouTube MCP — Autoposter & Tokens (@mcp_youtube_bot)",
    description=(
        "Direct YouTube Data API v3 + Telegram MCP server (@mcp_youtube_bot) with daily scheduling, "
        "local/URL video uploads, auto-comments, proxy support, and built-in credit/MCPize/x402 monetization."
    ),
    instructions=(
        "YouTube MCP (@mcp_youtube_bot) — Zero-Zapier YouTube + Telegram Autoposter MCP Server. "
        "Upload Shorts/videos from local files or public URLs, manage daily publishing queues, "
        "post auto-comments, cross-post to Telegram, and manage YouTube channel analytics & engagement."
    ),
    version=__version__,
)

_SETTINGS: Settings | None = None
_BILLING: BillingStore | None = None


def configure_runtime(data_dir: str | None = None) -> tuple[Settings, BillingStore]:
    global _SETTINGS, _BILLING
    _SETTINGS = Settings.from_env(data_dir_override=data_dir)
    _BILLING = BillingStore(_SETTINGS)
    return _SETTINGS, _BILLING


def _runtime() -> tuple[Settings, BillingStore]:
    if _SETTINGS is None or _BILLING is None:
        return configure_runtime()
    return _SETTINGS, _BILLING


def _extract_headers(ctx: Context | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if ctx is None:
        return headers
    try:
        raw = getattr(ctx, "headers", None)
        if raw:
            headers = {str(k).lower(): str(v) for k, v in dict(raw).items()}
            return headers
    except Exception:
        pass
    try:
        req = getattr(ctx.request_context, "request", None)
        if req is not None and hasattr(req, "headers"):
            headers = {k.lower(): v for k, v in req.headers.items()}
    except Exception:
        pass
    return headers


def _auth_and_engine(tool_name: str, ctx: Context | None) -> tuple[AutoposterEngine, dict[str, Any]]:
    settings, billing = _runtime()
    headers = _extract_headers(ctx)

    auth_header = headers.get("authorization", "")
    bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    api_key = (
        bearer
        or headers.get("x-api-key", "")
        or os.getenv("MCP_YOUTUBE_CLIENT_API_KEY", "")
        or os.getenv("YTPOST_CLIENT_API_KEY", "")
    )
    mcpize_uid = headers.get("x-mcpize-user-id", "") or os.getenv("MCPIZE_USER_ID", "")
    mcpize_plan = headers.get("x-mcpize-plan-id", "") or os.getenv("MCPIZE_PLAN_ID", "")
    x402_hdr = (
        headers.get("payment-signature", "")
        or headers.get("x-payment", "")
        or os.getenv("MCP_YOUTUBE_X402_PAYMENT", "")
        or os.getenv("YTPOST_X402_PAYMENT", "")
    )

    billing_meta = billing.authorize_and_charge(
        tool_name=tool_name,
        api_key=api_key,
        mcpize_user_id=mcpize_uid,
        mcpize_plan_id=mcpize_plan,
        x402_payment_header=x402_hdr,
    )
    tenant_id = billing_meta.get("tenant_id")
    if (os.getenv("MCP_YOUTUBE_MULTI_TENANT") or os.getenv("YTPOST_MULTI_TENANT") or "0").strip() != "1":
        tenant_id = None
    return AutoposterEngine(settings, tenant_id=tenant_id), billing_meta


def _format_ok(result: dict[str, Any], billing_meta: dict[str, Any]) -> str:
    payload: dict[str, Any] = {"ok": True, **result}
    if billing_meta.get("mode") != "byok":
        payload["_billing"] = billing_meta
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _format_err(exc: Exception) -> str:
    if isinstance(exc, BillingError):
        return json.dumps(
            {"ok": False, "error": str(exc), "code": exc.code, "payment": exc.payment_details},
            ensure_ascii=False,
            indent=2,
        )
    return json.dumps({"ok": False, "error": str(exc), "type": type(exc).__name__}, ensure_ascii=False, indent=2)


def _pricing_payload() -> dict[str, Any]:
    settings, _ = _runtime()
    return {
        "server": "mcp-youtube-bot",
        "bot": "@mcp_youtube_bot",
        "version": __version__,
        "billing_mode": settings.billing_mode,
        "tool_credit_costs": TOOL_CREDIT_COSTS,
        "x402": {
            "version": 2,
            "network": settings.x402_network,
            "asset": settings.x402_asset,
            "currency": "USDC",
            "upload_price_usdc": settings.x402_price_usdc_upload,
            "action_price_usdc": settings.x402_price_usdc_action,
            "pay_to": settings.x402_wallet,
        },
        "topup_url": settings.topup_url,
    }


# ----------------------------------------------------------------------
# HTTP Custom Routes (active in streamable-http / sse modes)
# ----------------------------------------------------------------------
@mcp.custom_route("/health", methods=["GET"])
async def http_health(_request: Request) -> JSONResponse:
    settings, _ = _runtime()
    return JSONResponse({"ok": True, "server": "mcp-youtube-bot", "bot": "@mcp_youtube_bot", "version": __version__, "billing_mode": settings.billing_mode})


@mcp.custom_route("/.well-known/mcp-pricing.json", methods=["GET"])
async def http_pricing(_request: Request) -> JSONResponse:
    return JSONResponse(_pricing_payload())


# ----------------------------------------------------------------------
# MCP Resources
# ----------------------------------------------------------------------
@mcp.resource("youtube-mcp://pricing")
def resource_pricing() -> str:
    """Credit/token pricing table and active billing mode for mcp-youtube-bot."""
    return json.dumps(_pricing_payload(), ensure_ascii=False, indent=2)


@mcp.resource("youtube-mcp://queue")
def resource_queue() -> str:
    """Current YouTube publishing schedule queue (read-only snapshot)."""
    settings, _ = _runtime()
    eng = AutoposterEngine(settings)
    return json.dumps(eng.queue_list(), ensure_ascii=False, indent=2)


# ----------------------------------------------------------------------
# Billing & Account Info Tools
# ----------------------------------------------------------------------
@mcp.tool()
def billing_status(ctx: Context | None = None) -> str:
    """Show active billing mode, credit costs per tool, and caller's remaining token/credit balance."""
    try:
        settings, billing = _runtime()
        headers = _extract_headers(ctx)
        auth_header = headers.get("authorization", "")
        bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
        api_key = (
            bearer
            or headers.get("x-api-key", "")
            or os.getenv("MCP_YOUTUBE_CLIENT_API_KEY", "")
            or os.getenv("YTPOST_CLIENT_API_KEY", "")
        )
        key_info = billing.get_key_info(api_key) if api_key else None
        return json.dumps(
            {
                "ok": True,
                "billing_mode": settings.billing_mode,
                "account": key_info,
                "tool_credit_costs": TOOL_CREDIT_COSTS,
                "topup_url": settings.topup_url,
            },
            ensure_ascii=False,
            indent=2,
        )
    except Exception as exc:
        return _format_err(exc)


# ----------------------------------------------------------------------
# YouTube Read & Analytics Tools
# ----------------------------------------------------------------------
@mcp.tool()
def youtube_whoami(ctx: Context | None = None) -> str:
    """Return connected YouTube channel name, handle, subscriber count, video count, and total views."""
    try:
        eng, bm = _auth_and_engine("youtube_whoami", ctx)
        return _format_ok(eng.whoami(), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_list_videos(limit: int = 15, ctx: Context | None = None) -> str:
    """List latest videos on the connected YouTube channel with views, likes, comments, and privacy status."""
    try:
        eng, bm = _auth_and_engine("youtube_list_videos", ctx)
        return _format_ok(eng.list_videos(limit=limit), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_search(query: str, limit: int = 10, language: str = "", ctx: Context | None = None) -> str:
    """Search YouTube videos by keyword query (useful for niche research and organic engagement)."""
    try:
        eng, bm = _auth_and_engine("youtube_search", ctx)
        return _format_ok(eng.search_videos(query=query, limit=limit, language=language or None), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_list_comments(video_id: str = "", limit: int = 20, ctx: Context | None = None) -> str:
    """List recent comments across the entire channel (if video_id is empty) or on a specific video_id."""
    try:
        eng, bm = _auth_and_engine("youtube_list_comments", ctx)
        return _format_ok(eng.list_comments(video_id=video_id or None, limit=limit), bm)
    except Exception as exc:
        return _format_err(exc)


# ----------------------------------------------------------------------
# YouTube Publishing & Management Tools
# ----------------------------------------------------------------------
@mcp.tool()
def youtube_upload_video(
    title: str,
    description: str = "",
    file_path: str = "",
    url: str = "",
    tags: list[str] | None = None,
    privacy_status: str = "public",
    category_id: str = "28",
    language: str = "",
    author_comment: str = "",
    post_author_comment: bool = False,
    crosspost_tg: bool = False,
    tg_channel: str = "",
    tg_caption: str = "",
    thumbnail_path: str = "",
    strip_urls: bool = False,
    ctx: Context | None = None,
) -> str:
    """Upload a video or Short to YouTube from a local file_path OR remote public URL, with optional auto-comment and Telegram cross-post."""
    try:
        eng, bm = _auth_and_engine("youtube_upload_video", ctx)
        res = eng.upload_video(
            title=title,
            description=description,
            file_path=file_path,
            url=url,
            tags=tags,
            privacy_status=privacy_status,
            category_id=category_id,
            language=language or None,
            author_comment=author_comment,
            post_author_comment=post_author_comment,
            crosspost_tg=crosspost_tg,
            tg_channel=tg_channel,
            tg_caption=tg_caption,
            thumbnail_path=thumbnail_path,
            strip_urls=strip_urls,
        )
        return _format_ok(res, bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_update_video(
    video_id: str,
    title: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    privacy_status: str | None = None,
    ctx: Context | None = None,
) -> str:
    """Update title, description, tags, or privacy status (public/unlisted/private) of an existing YouTube video."""
    try:
        eng, bm = _auth_and_engine("youtube_update_video", ctx)
        return _format_ok(
            eng.update_video(
                video_id=video_id,
                title=title,
                description=description,
                tags=tags,
                privacy_status=privacy_status,
            ),
            bm,
        )
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_delete_video(video_id: str, ctx: Context | None = None) -> str:
    """Permanently delete a video from the connected YouTube channel by video_id."""
    try:
        eng, bm = _auth_and_engine("youtube_delete_video", ctx)
        return _format_ok(eng.delete_video(video_id=video_id), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_set_thumbnail(video_id: str, image_path: str, ctx: Context | None = None) -> str:
    """Set a custom JPG/PNG thumbnail on an existing YouTube video."""
    try:
        eng, bm = _auth_and_engine("youtube_set_thumbnail", ctx)
        return _format_ok(eng.set_thumbnail(video_id=video_id, image_path=image_path), bm)
    except Exception as exc:
        return _format_err(exc)


# ----------------------------------------------------------------------
# YouTube Engagement Tools
# ----------------------------------------------------------------------
@mcp.tool()
def youtube_post_comment(video_id: str, text: str, ctx: Context | None = None) -> str:
    """Post a top-level comment on a YouTube video."""
    try:
        eng, bm = _auth_and_engine("youtube_post_comment", ctx)
        return _format_ok(eng.post_comment(video_id=video_id, text=text), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_reply_comment(parent_id: str, text: str, ctx: Context | None = None) -> str:
    """Reply to an existing YouTube comment thread by parent_id."""
    try:
        eng, bm = _auth_and_engine("youtube_reply_comment", ctx)
        return _format_ok(eng.reply_comment(parent_id=parent_id, text=text), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def youtube_like_video(video_id: str, ctx: Context | None = None) -> str:
    """Like a YouTube video by video_id."""
    try:
        eng, bm = _auth_and_engine("youtube_like_video", ctx)
        return _format_ok(eng.like_video(video_id=video_id), bm)
    except Exception as exc:
        return _format_err(exc)


# ----------------------------------------------------------------------
# Schedule Queue & Zapier-Style Run History Tools
# ----------------------------------------------------------------------
@mcp.tool()
def schedule_queue_list(ctx: Context | None = None) -> str:
    """Show the scheduled publishing queue, enabled status, publish time, and pending item count."""
    try:
        eng, bm = _auth_and_engine("schedule_queue_list", ctx)
        return _format_ok(eng.queue_list(), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def schedule_queue_add(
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
    ctx: Context | None = None,
) -> str:
    """Add a video (local file_path or remote public url) to the daily publishing schedule queue (date format YYYY-MM-DD)."""
    try:
        eng, bm = _auth_and_engine("schedule_queue_add", ctx)
        return _format_ok(
            eng.queue_add(
                item_id=item_id,
                date=date,
                title=title,
                description=description,
                file_path=file_path,
                url=url,
                tags=tags,
                privacy_status=privacy_status,
                crosspost_tg=crosspost_tg,
                post_author_comment=post_author_comment,
                author_comment=author_comment,
                thumbnail_path=thumbnail_path,
            ),
            bm,
        )
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def schedule_queue_remove(item_id: str, ctx: Context | None = None) -> str:
    """Remove an item from the publishing schedule queue by item_id."""
    try:
        eng, bm = _auth_and_engine("schedule_queue_remove", ctx)
        return _format_ok(eng.queue_remove(item_id=item_id), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def schedule_toggle(enabled: bool, ctx: Context | None = None) -> str:
    """Enable (true) or pause (false) automatic scheduled daily publishing."""
    try:
        eng, bm = _auth_and_engine("schedule_toggle", ctx)
        return _format_ok(eng.set_enabled(enabled=enabled), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def schedule_run_due(force_id: str = "", ctx: Context | None = None) -> str:
    """Publish the next due pending item for today, or force-publish a specific queue item by force_id."""
    try:
        eng, bm = _auth_and_engine("schedule_run_due", ctx)
        return _format_ok(eng.run_due(force_id=force_id or None), bm)
    except Exception as exc:
        return _format_err(exc)


@mcp.tool()
def runs_history(limit: int = 15, ctx: Context | None = None) -> str:
    """Return the last N autoposter execution logs (Zapier Run History equivalent)."""
    try:
        eng, bm = _auth_and_engine("runs_history", ctx)
        return _format_ok(eng.get_runs(limit=limit), bm)
    except Exception as exc:
        return _format_err(exc)


def run_server(transport: str = "stdio", host: str = "0.0.0.0", port: int = 8765, data_dir: str | None = None) -> None:
    configure_runtime(data_dir=data_dir)
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport=transport, host=host, port=port)


if __name__ == "__main__":
    run_server(transport=os.getenv("MCP_YOUTUBE_TRANSPORT", os.getenv("YTPOST_TRANSPORT", "streamable-http")))
