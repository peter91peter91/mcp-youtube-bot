<!-- mcp-name: io.github.peter91peter91/mcp-youtube-bot -->

# YouTube MCP (`mcp-youtube-bot`) — Zero-Zapier YouTube + Telegram Autoposter

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![MCP SDK v2](https://img.shields.io/badge/MCP-SDK%20v2-8A2BE2.svg)](https://modelcontextprotocol.io/)
[![Tools: 23](https://img.shields.io/badge/MCP%20Tools-23-brightgreen.svg)](#included-mcp-tools-23-tools--2-resources)
[![Telegram Bot: @mcp_youtube_bot](https://img.shields.io/badge/Telegram%20Bot-@mcp__youtube__bot-26A5E4.svg?logo=telegram)](https://t.me/mcp_youtube_bot)
[![Monetization: Stars + x402 USDC](https://img.shields.io/badge/Monetization-Stars%20%7C%20x402%20USDC%20%7C%20MCPize-gold.svg)](#built-in-monetization-modes-mcp_youtube_billing_mode)
[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-peter91peter91-mcp-youtube-bot-f2680f39/badge.svg)](https://www.tensorblock.co/mcp/servers/github-peter91peter91-mcp-youtube-bot-f2680f39)


Turn any AI agent (**Antigravity, Claude Desktop, Cursor, Windsurf, Claude Code, OpenAI Agents**) into an autonomous YouTube & Telegram publishing studio — **with \$0/mo Zapier costs**, permanent auto-refreshing Google OAuth, resumable video uploads from local disk OR public URLs, daily scheduling, auto author-comments, Telegram cross-posting, and instant token packs via **[@mcp_youtube_bot](https://t.me/mcp_youtube_bot)**.

---

## Why `mcp-youtube-bot` Instead of Zapier?

| Feature | Zapier YouTube | `mcp-youtube-bot` |
|---|---|---|
| Monthly cost | \$20–\$50+/mo + task limits | **\$0/mo** (self-hosted BYOK) or pay-per-token |
| Upload from local MP4 file | No (public URL only) | **Both local file AND public URL** |
| Daily Shorts schedule queue | Separate paid Zap | **Built-in queue + 24/7 daemon** |
| Auto author-comment after upload | Extra Zap step | **Built-in** |
| Telegram channel cross-post + alerts | Extra Zap step | **Built-in** |
| Proxy support (HTTP / SOCKS5) | No | **Built-in (`MCP_YOUTUBE_PROXY`)** |
| Full YouTube management & intelligence | Limited | **23 MCP tools** (5 instant Zero-OAuth + 18 upload, queue, comments, analytics) |
| Built-in Monetization | No | **BYOK + [@mcp_youtube_bot](https://t.me/mcp_youtube_bot) Stars/RUB + MCPize + x402 USDC** |

---

## Included MCP Tools (23 Tools + 2 Resources)

### Instant Zero-OAuth Intelligence (Work Immediately — No Google Cloud Setup!)
- `youtube_get_transcript` — fetch full subtitles/transcript (with optional timestamps & language priority) of any public video or Short
- `youtube_analyze_video` — extract title, views, tags, duration, Shorts check, caption languages, description & actionable SEO audit
- `youtube_get_thumbnails` — get all thumbnail URLs (`maxresdefault`..`default`) with verified availability & highest-res picker
- `youtube_channel_feed` — fetch latest videos of any public YouTube channel by `@handle`, URL, or `UC...` ID via Atom RSS (0 quota)
- `youtube_search_public` — search public YouTube videos or Shorts by keyword without Google OAuth or API quota

### Channel & Analytics (OAuth)
- `youtube_whoami` — connected channel name, handle, subscribers, videos, total views
- `youtube_list_videos` — latest videos with views, likes, comments, privacy status
- `youtube_search` — search YouTube videos by keyword & language
- `youtube_list_comments` — list channel-wide or per-video comments

### Publishing & Video Management
- `youtube_upload_video` — resumable MP4 upload (local file or public URL) with 3× retries, optional custom thumbnail, auto author-comment, and Telegram cross-post
- `youtube_update_video` — edit title, description, tags, privacy (`public` / `unlisted` / `private`)
- `youtube_delete_video` — delete video by ID
- `youtube_set_thumbnail` — set custom JPG/PNG thumbnail

### Engagement
- `youtube_post_comment` — post a top-level comment
- `youtube_reply_comment` — reply to a comment thread
- `youtube_like_video` — like a video

### Schedule Queue & History (Zapier Replacement)
- `schedule_queue_list` — inspect full publishing queue & enabled status
- `schedule_queue_add` — schedule a video/Short for any `YYYY-MM-DD` date
- `schedule_queue_remove` — remove item from queue
- `schedule_toggle` — enable or pause daily publishing
- `schedule_run_due` — publish today's due video or force-publish by ID
- `runs_history` — Zapier-style execution history (`runs.json`)
- `billing_status` — inspect active monetization mode, per-tool credit cost, and caller's balance

**MCP Resources:** `youtube-mcp://pricing`, `youtube-mcp://queue`  
**HTTP Discovery Endpoints (Streamable HTTP mode):** `GET /health`, `GET /.well-known/mcp-pricing.json`

---

## Quick Start (3 Minutes)

### Option A — Instant Cloud Key (15 Free Trial Tokens)
1. Open **[@mcp_youtube_bot](https://t.me/mcp_youtube_bot)** in Telegram and tap **Claim 15 Free Tokens**.
2. Paste the generated JSON config into Claude Desktop / Cursor / Antigravity.

### Option B — Self-Hosted (BYOK, \$0/mo forever)
```bash
git clone https://github.com/peter91peter91/mcp-youtube-bot.git
cd mcp-youtube-bot
pip install -e .
cp .env.example .env
```
1. Open [Google Cloud Console](https://console.cloud.google.com/), enable **YouTube Data API v3**.
2. Go to **Google Auth Platform → Branding / Audience → Publish app** (keeps your OAuth refresh token permanent so it never expires after 7 days).
3. Create **OAuth Client ID → Desktop app** → download JSON and save as `data/client_secret.json`.
4. Authorize once:
```bash
mcp-youtube-bot --auth
```
5. Paste the stdio config from [`mcp_client_configs.json`](mcp_client_configs.json) into your AI client.

### Docker (Remote HTTP Server + 24/7 Scheduler + Billing Bot)
```bash
docker compose up -d --build
# With automated Telegram Stars + YooKassa billing bot:
docker compose --profile billing up -d --build
```

---

## Built-In Monetization Modes (`MCP_YOUTUBE_BILLING_MODE`)

1. **`byok` (Default — Self-Hosted):** Unlimited personal or boxed-license use.
2. **`api_key` (Token Packs via [@mcp_youtube_bot](https://t.me/mcp_youtube_bot)):** Built-in SQLite credit ledger (`billing.sqlite3`) + 24/7 automated Telegram Billing Bot (`mcp-youtube-bot --billing-bot`) supporting **Telegram Stars (`XTR`)** globally and **YooKassa (RUB/SBP)**.
3. **`mcpize` (MCPize Marketplace):** Ready [`mcpize.yaml`](mcpize.yaml) reads `X-MCPize-User-ID` and `X-MCPize-Plan-ID` headers.
4. **`x402` (Crypto Pay-Per-Call in USDC on Base):** Implements x402 v2 Base64 `PAYMENT-REQUIRED` / `PAYMENT-SIGNATURE` headers with facilitator `/verify` & `/settle` against `eip155:8453` Circle USDC.

---

## Registry & Marketplace Manifests Included

- [View YouTube MCP on Glama](https://glama.ai/mcp/servers/peter91peter91/mcp-youtube-bot)
- [`smithery.yaml`](smithery.yaml) — Smithery.ai deployment & schema
- [`glama.json`](glama.json) — Glama.ai ownership & metadata
- [`server.json`](server.json) — Official MCP Registry (`io.github.peter91peter91/mcp-youtube-bot`)
- [`mcpize.yaml`](mcpize.yaml) — MCPize hosted marketplace config

## License
MIT
