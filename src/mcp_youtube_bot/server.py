"""MCP SDK v2 server exposing 23 YouTube Intelligence + Autoposter & Telegram tools with built-in monetization."""
from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Support direct execution (`python src/mcp_youtube_bot/server.py`) as well as package import
if __package__ in (None, ""):
    _src_root = str(Path(__file__).resolve().parent.parent)
    if _src_root not in sys.path:
        sys.path.insert(0, _src_root)
    __package__ = "mcp_youtube_bot"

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
        "Zero-Zapier YouTube Intelligence & Autoposter MCP server (@mcp_youtube_bot, 23 tools): "
        "5 instant Zero-OAuth tools (transcripts, video/SEO audit, thumbnails, channel RSS, public search) "
        "plus 18 OAuth publishing, scheduling, auto-comments & Telegram cross-post tools."
    ),
    instructions=(
        "YouTube MCP (@mcp_youtube_bot) — 23 tools. Start immediately with Zero-OAuth tools "
        "(youtube_get_transcript, youtube_analyze_video, youtube_get_thumbnails, youtube_channel_feed, youtube_search_public) "
        "without Google Cloud setup, or connect OAuth to upload Shorts/videos, manage daily queues, and cross-post to Telegram."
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


def _is_multi_tenant() -> bool:
    return (os.getenv("MCP_YOUTUBE_MULTI_TENANT") or os.getenv("YTPOST_MULTI_TENANT") or "0").strip() == "1"


def _run_tool(
    tool_name: str,
    ctx: Context | None,
    fn: Callable[[AutoposterEngine], dict[str, Any]],
    cost_fn: Callable[[dict[str, Any]], int | None] | None = None,
) -> str:
    """Authorize caller, execute tool, and charge credits ONLY if execution succeeds."""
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
        mcpize_uid = headers.get("x-mcpize-user-id", "") or os.getenv("MCPIZE_USER_ID", "")
        mcpize_plan = headers.get("x-mcpize-plan-id", "") or os.getenv("MCPIZE_PLAN_ID", "")
        x402_hdr = (
            headers.get("payment-signature", "")
            or headers.get("x-payment", "")
            or os.getenv("MCP_YOUTUBE_X402_PAYMENT", "")
            or os.getenv("YTPOST_X402_PAYMENT", "")
        )

        auth_ctx = billing.authorize_call(
            tool_name=tool_name,
            api_key=api_key,
            mcpize_user_id=mcpize_uid,
            mcpize_plan_id=mcpize_plan,
            x402_payment_header=x402_hdr,
        )
        tenant_id = auth_ctx.get("tenant_id") if _is_multi_tenant() else None
        eng = AutoposterEngine(settings, tenant_id=tenant_id)
        result = fn(eng)
        actual_cost = cost_fn(result) if cost_fn is not None else None
        billing_meta = billing.commit_charge(auth_ctx, actual_cost=actual_cost)
        return _format_ok(result, billing_meta)
    except Exception as exc:
        return _format_err(exc)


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
    """Current YouTube publishing schedule queue (read-only snapshot in single-tenant BYOK mode)."""
    settings, _ = _runtime()
    if settings.billing_mode != "byok" or _is_multi_tenant():
        return json.dumps(
            {
                "restricted": True,
                "message": "Direct queue resource is disabled in multi-tenant/SaaS mode. Call the authenticated `schedule_queue_list` tool instead.",
            },
            ensure_ascii=False,
            indent=2,
        )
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
# Zero-OAuth Instant Public Intelligence Tools (No Google Cloud Setup!)
# ----------------------------------------------------------------------
@mcp.tool()
def youtube_get_transcript(
    video_url_or_id: str,
    languages: list[str] | None = None,
    include_timestamps: bool = False,
    ctx: Context | None = None,
) -> str:
    """Fetch full subtitles/transcript of any public YouTube video or Short without Google OAuth."""
    return _run_tool(
        "youtube_get_transcript",
        ctx,
        lambda eng: eng.get_transcript(
            video_url_or_id=video_url_or_id,
            languages=languages,
            include_timestamps=include_timestamps,
        ),
    )


@mcp.tool()
def youtube_analyze_video(video_url_or_id: str, ctx: Context | None = None) -> str:
    """Analyze any public YouTube video/Short (title, views, tags, duration, Shorts check, SEO audit) without Google OAuth."""
    return _run_tool("youtube_analyze_video", ctx, lambda eng: eng.analyze_video(video_url_or_id=video_url_or_id))


@mcp.tool()
def youtube_get_thumbnails(
    video_url_or_id: str,
    verify_availability: bool = True,
    ctx: Context | None = None,
) -> str:
    """Get all YouTube thumbnail URLs (maxresdefault..default) and verify highest available resolution without Google OAuth."""
    return _run_tool(
        "youtube_get_thumbnails",
        ctx,
        lambda eng: eng.get_thumbnails(video_url_or_id=video_url_or_id, verify_availability=verify_availability),
    )


@mcp.tool()
def youtube_channel_feed(channel_id_or_handle: str, limit: int = 10, ctx: Context | None = None) -> str:
    """Fetch latest public videos of any YouTube channel by @handle, URL, or UC... ID via Atom RSS without Google OAuth."""
    return _run_tool(
        "youtube_channel_feed",
        ctx,
        lambda eng: eng.get_channel_feed(channel_id_or_handle=channel_id_or_handle, limit=limit),
    )


@mcp.tool()
def youtube_search_public(
    query: str,
    limit: int = 10,
    shorts_only: bool = False,
    ctx: Context | None = None,
) -> str:
    """Search public YouTube videos or Shorts by keyword without Google OAuth or YouTube API quota."""
    return _run_tool(
        "youtube_search_public",
        ctx,
        lambda eng: eng.search_public(query=query, limit=limit, shorts_only=shorts_only),
    )


# ----------------------------------------------------------------------
# YouTube Read & Analytics Tools (OAuth)
# ----------------------------------------------------------------------
@mcp.tool()
def youtube_whoami(ctx: Context | None = None) -> str:
    """Return connected YouTube channel name, handle, subscriber count, video count, and total views."""
    return _run_tool("youtube_whoami", ctx, lambda eng: eng.whoami())


@mcp.tool()
def youtube_list_videos(limit: int = 15, ctx: Context | None = None) -> str:
    """List latest videos on the connected YouTube channel with views, likes, comments, and privacy status."""
    return _run_tool("youtube_list_videos", ctx, lambda eng: eng.list_videos(limit=limit))


@mcp.tool()
def youtube_search(query: str, limit: int = 10, language: str = "", ctx: Context | None = None) -> str:
    """Search YouTube videos by keyword query (useful for niche research and organic engagement)."""
    return _run_tool("youtube_search", ctx, lambda eng: eng.search_videos(query=query, limit=limit, language=language or None))


@mcp.tool()
def youtube_list_comments(video_id: str = "", limit: int = 20, ctx: Context | None = None) -> str:
    """List recent comments across the entire channel (if video_id is empty) or on a specific video_id."""
    return _run_tool("youtube_list_comments", ctx, lambda eng: eng.list_comments(video_id=video_id or None, limit=limit))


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
    return _run_tool(
        "youtube_upload_video",
        ctx,
        lambda eng: eng.upload_video(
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
        ),
    )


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
    return _run_tool(
        "youtube_update_video",
        ctx,
        lambda eng: eng.update_video(
            video_id=video_id,
            title=title,
            description=description,
            tags=tags,
            privacy_status=privacy_status,
        ),
    )


@mcp.tool()
def youtube_delete_video(video_id: str, ctx: Context | None = None) -> str:
    """Permanently delete a video from the connected YouTube channel by video_id."""
    return _run_tool("youtube_delete_video", ctx, lambda eng: eng.delete_video(video_id=video_id))


@mcp.tool()
def youtube_set_thumbnail(video_id: str, image_path: str, ctx: Context | None = None) -> str:
    """Set a custom JPG/PNG thumbnail on an existing YouTube video."""
    return _run_tool("youtube_set_thumbnail", ctx, lambda eng: eng.set_thumbnail(video_id=video_id, image_path=image_path))


# ----------------------------------------------------------------------
# YouTube Engagement Tools
# ----------------------------------------------------------------------
@mcp.tool()
def youtube_post_comment(video_id: str, text: str, ctx: Context | None = None) -> str:
    """Post a top-level comment on a YouTube video."""
    return _run_tool("youtube_post_comment", ctx, lambda eng: eng.post_comment(video_id=video_id, text=text))


@mcp.tool()
def youtube_reply_comment(parent_id: str, text: str, ctx: Context | None = None) -> str:
    """Reply to an existing YouTube comment thread by parent_id."""
    return _run_tool("youtube_reply_comment", ctx, lambda eng: eng.reply_comment(parent_id=parent_id, text=text))


@mcp.tool()
def youtube_like_video(video_id: str, ctx: Context | None = None) -> str:
    """Like a YouTube video by video_id."""
    return _run_tool("youtube_like_video", ctx, lambda eng: eng.like_video(video_id=video_id))


# ----------------------------------------------------------------------
# Schedule Queue & Zapier-Style Run History Tools
# ----------------------------------------------------------------------
@mcp.tool()
def schedule_queue_list(ctx: Context | None = None) -> str:
    """Show the scheduled publishing queue, enabled status, publish time, and pending item count."""
    return _run_tool("schedule_queue_list", ctx, lambda eng: eng.queue_list())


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
    return _run_tool(
        "schedule_queue_add",
        ctx,
        lambda eng: eng.queue_add(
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
    )


@mcp.tool()
def schedule_queue_remove(item_id: str, ctx: Context | None = None) -> str:
    """Remove an item from the publishing schedule queue by item_id."""
    return _run_tool("schedule_queue_remove", ctx, lambda eng: eng.queue_remove(item_id=item_id))


@mcp.tool()
def schedule_toggle(enabled: bool, ctx: Context | None = None) -> str:
    """Enable (true) or pause (false) automatic scheduled daily publishing."""
    return _run_tool("schedule_toggle", ctx, lambda eng: eng.set_enabled(enabled=enabled))


@mcp.tool()
def schedule_run_due(force_id: str = "", ctx: Context | None = None) -> str:
    """Publish the next due pending item for today, or force-publish a specific queue item by force_id."""
    return _run_tool(
        "schedule_run_due",
        ctx,
        lambda eng: eng.run_due(force_id=force_id or None),
        cost_fn=lambda res: None if int(res.get("uploaded", 0)) > 0 else 0,
    )


@mcp.tool()
def runs_history(limit: int = 15, ctx: Context | None = None) -> str:
    """Return the last N autoposter execution logs (Zapier Run History equivalent)."""
    return _run_tool("runs_history", ctx, lambda eng: eng.get_runs(limit=limit))


def run_server(transport: str = "stdio", host: str = "0.0.0.0", port: int = 8765, data_dir: str | None = None) -> None:
    configure_runtime(data_dir=data_dir)
    if transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport=transport, host=host, port=port)


if __name__ == "__main__":
    run_server(transport=os.getenv("MCP_YOUTUBE_TRANSPORT", os.getenv("YTPOST_TRANSPORT", "streamable-http")))
