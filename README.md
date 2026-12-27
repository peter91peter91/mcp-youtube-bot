# YTPost MCP — Zero-Zapier YouTube + Telegram Autoposter MCP Server

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/)
[![MCP SDK v2](https://img.shields.io/badge/MCP-SDK%20v2-8A2BE2.svg)](https://modelcontextprotocol.io/)
[![Tools: 18](https://img.shields.io/badge/MCP%20Tools-18-brightgreen.svg)](#included-mcp-tools-18-tools--2-resources)
[![Monetization: Stars + x402 USDC](https://img.shields.io/badge/Monetization-Stars%20%7C%20x402%20USDC%20%7C%20MCPize-gold.svg)](#built-in-monetization-modes-ytpost_billing_mode)
[![Telegram Bot: @mcp_youtube_bot](https://img.shields.io/badge/Telegram%20Bot-@mcp__youtube__bot-26A5E4.svg?logo=telegram)](https://t.me/mcp_youtube_bot)

Turn any AI agent (**Antigravity, Claude Desktop, Cursor, Windsurf, Claude Code, OpenAI Agents**) into an autonomous YouTube & Telegram publishing studio — **with \$0/mo Zapier costs**, permanent auto-refreshing Google OAuth, resumable video uploads from local disk OR public URLs, daily scheduling, auto author-comments, Telegram cross-posting, and built-in **credit / Telegram Stars / MCPize / x402 USDC monetization**.

---

## Why YTPost MCP Instead of Zapier?

| Feature | Zapier YouTube | YTPost MCP |
|---|---|---|
| Monthly cost | \$20–\$50+/mo + task limits | **\$0/mo** (self-hosted BYOK) or pay-per-token |
| Upload from local MP4 file | No (public URL only) | **Both local file AND public URL** |
| Daily Shorts schedule queue | Separate paid Zap | **Built-in queue + 24/7 daemon** |
| Auto author-comment after upload | Extra Zap step | **Built-in** |
| Telegram channel cross-post + alerts | Extra Zap step | **Built-in** |
| Proxy support (HTTP / SOCKS5) | No | **Built-in (`YTPOST_PROXY`)** |
| Full YouTube management & engagement | Limited | **18 MCP tools** (upload, update, delete, thumbnail, search, comments, replies, likes) |
| Built-in Monetization | No | **BYOK + API-key Credits + Telegram Stars Bot + MCPize + x402 USDC** |

---

## Included MCP Tools (18 Tools + 2 Resources)

### Channel & Analytics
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

**MCP Resources:** `ytpost://pricing`, `ytpost://queue`  
**HTTP Discovery Endpoints (Streamable HTTP mode):** `GET /health`, `GET /.well-known/mcp-pricing.json`

---

## Quick Start (3 Minutes)

### 1. Install
```bash
git clone https://github.com/peter91peter91/ytpost-mcp.git
cd ytpost-mcp
pip install -e .
cp .env.example .env
```

### 2. Connect Your YouTube Channel (One-Time OAuth)
1. Open [Google Cloud Console](https://console.cloud.google.com/), enable **YouTube Data API v3**.
2. Go to **Google Auth Platform → Branding / Audience → Publish app** (keeps your OAuth refresh token permanent so it never expires after 7 days).
3. Create **OAuth Client ID → Desktop app** → download JSON and save as `data/client_secret.json`.
4. Authorize once:
```bash
ytpost-mcp --auth
```

### 3. Connect to Your AI Client
Ready-to-paste configs for **Antigravity**, **Claude Desktop**, **Cursor**, and **Claude Code** are in [`mcp_client_configs.json`](mcp_client_configs.json).

### 4. Run as Remote HTTP Server + 24/7 Scheduler + Billing Bot (Docker)
```bash
# Start MCP Streamable HTTP server (port 8765) + 24/7 daily scheduler:
docker compose up -d --build

# Also start the automated Telegram Stars + YooKassa Token-Pack Sales Bot:
docker compose --profile billing up -d --build
```

---

## Built-In Monetization Modes (`YTPOST_BILLING_MODE`)

1. **`byok` (Default — Self-Hosted):** Unlimited personal or boxed-license use.
2. **`api_key` (Passive Token Packs via [@mcp_youtube_bot](https://t.me/mcp_youtube_bot) — Telegram Stars / YooKassa):** Built-in SQLite credit ledger (`billing.sqlite3`) + 24/7 automated Telegram Billing Bot (`ytpost-mcp --billing-bot`) that accepts **Telegram Stars (`XTR`)** globally and **YooKassa (RUB/SBP)** and instantly issues/tops up `ytp_live_...` API keys. Get instant token packs in [@mcp_youtube_bot](https://t.me/mcp_youtube_bot).
   ```bash
   ytpost-mcp --admin-create-key --owner "@client_tg" --plan starter --credits 100
   ytpost-mcp --admin-topup ytp_live_xxxx --credits 500
   ytpost-mcp --admin-stats
   ```
3. **`mcpize` (MCPize Marketplace):** Ready [`mcpize.yaml`](mcpize.yaml) reads `X-MCPize-User-ID` and `X-MCPize-Plan-ID` headers and enforces Free vs Pro limits automatically.
4. **`x402` (Crypto Pay-Per-Call in USDC on Base):** Implements x402 v2 Base64 `PAYMENT-REQUIRED` / `PAYMENT-SIGNATURE` headers with optional facilitator `/verify` & `/settle` against `eip155:8453` Circle USDC — zero Stripe required.

---

## Registry & Marketplace Manifests Included
- [`smithery.yaml`](smithery.yaml) — Smithery.ai deployment & schema
- [`glama.json`](glama.json) — Glama.ai ownership & metadata
- [`server.json`](server.json) — Official MCP Registry (`io.github.peter91peter91/ytpost-mcp`)
- [`mcpize.yaml`](mcpize.yaml) — MCPize hosted marketplace config

---

## License
Dual-licensed: MIT for personal/open-source use; commercial hosting & turnkey setup available.
