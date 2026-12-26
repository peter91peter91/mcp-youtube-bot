"""Configuration management for YTPost MCP (100% env-driven, zero hardcoded secrets)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path

from dotenv import load_dotenv


def _normalize_proxy(raw: str) -> str:
    val = raw.strip()
    if val.lower() in ("none", "direct", "off", ""):
        return ""
    # Shared .env with Docker may use host.docker.internal -> localhost on bare host
    if not Path("/.dockerenv").exists():
        val = val.replace("host.docker.internal", "127.0.0.1")
    return val


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    tz_offset_hours: float
    default_language: str
    proxy_url: str
    telegram_bot_token: str
    telegram_admin_chat_id: str
    telegram_crosspost_channel: str
    billing_mode: str  # byok | api_key | mcpize | x402
    billing_db_path: Path
    free_calls_limit: int
    x402_wallet: str
    x402_network: str
    x402_asset: str
    x402_facilitator_url: str
    x402_facilitator_token: str
    x402_price_usdc_upload: float
    x402_price_usdc_action: float
    topup_url: str
    billing_bot_token: str
    yookassa_shop_id: str
    yookassa_secret_key: str
    mcp_public_url: str

    @property
    def tz(self) -> timezone:
        return timezone(timedelta(hours=self.tz_offset_hours))

    @classmethod
    def from_env(cls, data_dir_override: str | Path | None = None) -> "Settings":
        # Load local .env first, then optional data_dir .env without overriding explicit env vars
        load_dotenv(override=False)
        raw_dir = str(data_dir_override or os.getenv("YTPOST_DATA_DIR", "")).strip()
        data_dir = Path(raw_dir).expanduser().resolve() if raw_dir else (Path.cwd() / "data").resolve()
        if (data_dir / ".env").exists():
            load_dotenv(data_dir / ".env", override=False)

        proxy = _normalize_proxy(
            os.getenv("YTPOST_PROXY")
            or os.getenv("YOUTUBE_PROXY")
            or os.getenv("TELEGRAM_PROXY")
            or ""
        )
        tz_raw = os.getenv("YTPOST_TZ_OFFSET", "3").strip()
        try:
            tz_hours = float(tz_raw)
        except ValueError:
            tz_hours = 3.0

        billing_mode = os.getenv("YTPOST_BILLING_MODE", "byok").strip().lower()
        if billing_mode not in ("byok", "api_key", "mcpize", "x402"):
            billing_mode = "byok"

        billing_db_env = os.getenv("YTPOST_BILLING_DB", "").strip()
        billing_db_path = Path(billing_db_env).expanduser().resolve() if billing_db_env else (data_dir / "billing.sqlite3")

        return cls(
            data_dir=data_dir,
            tz_offset_hours=tz_hours,
            default_language=os.getenv("YTPOST_DEFAULT_LANGUAGE", "en").strip() or "en",
            proxy_url=proxy,
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_admin_chat_id=os.getenv("TELEGRAM_ADMIN_CHAT_ID", os.getenv("ADMIN_IDS", "").split(",")[0]).strip(),
            telegram_crosspost_channel=os.getenv("TELEGRAM_CROSSPOST_CHANNEL", "").strip(),
            billing_mode=billing_mode,
            billing_db_path=billing_db_path,
            free_calls_limit=int(os.getenv("YTPOST_FREE_CALLS_LIMIT", "15")),
            x402_wallet=os.getenv("YTPOST_X402_WALLET", "").strip(),
            x402_network=os.getenv("YTPOST_X402_NETWORK", "eip155:8453").strip() or "eip155:8453",
            x402_asset=os.getenv(
                "YTPOST_X402_ASSET", "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
            ).strip(),
            x402_facilitator_url=os.getenv("YTPOST_X402_FACILITATOR_URL", "").strip(),
            x402_facilitator_token=os.getenv("YTPOST_X402_FACILITATOR_TOKEN", "").strip(),
            x402_price_usdc_upload=float(os.getenv("YTPOST_X402_PRICE_USDC_UPLOAD", "0.05")),
            x402_price_usdc_action=float(os.getenv("YTPOST_X402_PRICE_USDC_ACTION", "0.01")),
            topup_url=os.getenv("YTPOST_TOPUP_URL", "").strip(),
            billing_bot_token=os.getenv("YTPOST_BILLING_BOT_TOKEN", "").strip(),
            yookassa_shop_id=os.getenv("YOOKASSA_SHOP_ID", "").strip(),
            yookassa_secret_key=os.getenv("YOOKASSA_SECRET_KEY", "").strip(),
            mcp_public_url=os.getenv("YTPOST_PUBLIC_URL", "http://127.0.0.1:8765/mcp").strip(),
        )
