"""Monetization, credit-token ledger, MCPize header auth, and x402 v2 USDC payment verification."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from .config import Settings

# Credit ("token") cost per MCP tool invocation in SaaS / api_key mode
TOOL_CREDIT_COSTS: dict[str, int] = {
    "billing_status": 0,
    "youtube_whoami": 0,
    "youtube_list_videos": 1,
    "youtube_search": 1,
    "youtube_list_comments": 1,
    "schedule_queue_list": 0,
    "runs_history": 0,
    "schedule_toggle": 1,
    "schedule_queue_add": 2,
    "schedule_queue_remove": 1,
    "youtube_like_video": 2,
    "youtube_post_comment": 2,
    "youtube_reply_comment": 2,
    "youtube_update_video": 2,
    "youtube_delete_video": 2,
    "youtube_set_thumbnail": 2,
    "youtube_upload_video": 5,
    "schedule_run_due": 5,
    # Zero-OAuth instant public intelligence tools (no Google Cloud setup needed)
    "youtube_get_transcript": 1,
    "youtube_analyze_video": 1,
    "youtube_get_thumbnails": 1,
    "youtube_channel_feed": 1,
    "youtube_search_public": 1,
}

UPLOAD_TOOLS = {"youtube_upload_video", "schedule_run_due"}


class BillingError(RuntimeError):
    """Raised when an API key is invalid, credits are exhausted, or payment is required."""

    def __init__(self, message: str, code: str = "PAYMENT_REQUIRED", payment_details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.payment_details = payment_details or {}


def _hash_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_x402_requirements(settings: Settings, tool_name: str, price_usdc: float) -> dict[str, Any]:
    """Build standard x402 v2 PaymentRequirements object (USDC 6 decimals on Base eip155:8453)."""
    micro_units = str(int(round(price_usdc * 1_000_000)))
    return {
        "x402Version": 2,
        "scheme": "exact",
        "network": settings.x402_network,
        "asset": settings.x402_asset,
        "amount": micro_units,
        "payTo": settings.x402_wallet,
        "maxTimeoutSeconds": 60,
        "resource": f"{settings.mcp_public_url}#tool/{tool_name}",
        "description": f"YouTube MCP (@mcp_youtube_bot) tool call: {tool_name} (${price_usdc:.4f} USDC)",
        "extra": {"name": "USD Coin", "version": "2"},
    }


def encode_x402_header(requirements: dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(requirements, separators=(",", ":")).encode("utf-8")).decode("ascii")


def verify_and_settle_x402(
    settings: Settings,
    payment_header: str,
    requirements: dict[str, Any],
) -> dict[str, Any]:
    """
    Verify (and optionally settle) an x402 v2 PAYMENT-SIGNATURE header via configured facilitator.
    - If YTPOST_X402_FACILITATOR_URL is configured (e.g. Coinbase CDP or custom facilitator),
      performs real HTTP POST /verify + /settle calls.
    - If facilitator URL is empty, validates base64 JSON payload structure for local/gateway-proxied testing.
    """
    raw = payment_header.strip()
    try:
        decoded_json = base64.b64decode(raw).decode("utf-8")
        payment_payload = json.loads(decoded_json)
        if not isinstance(payment_payload, dict):
            raise ValueError("Payload must be a JSON object")
    except Exception:
        # Allow raw JSON string in testing/gateway contexts
        try:
            payment_payload = json.loads(raw)
            if not isinstance(payment_payload, dict):
                raise ValueError("Not a JSON object")
        except Exception as exc:
            raise BillingError(
                f"Invalid x402 PAYMENT-SIGNATURE header (expected base64-encoded JSON): {exc}",
                code="X402_INVALID_SIGNATURE",
                payment_details=requirements,
            ) from exc

    fac_base = settings.x402_facilitator_url.rstrip("/")
    if not fac_base:
        if os.getenv("MCP_YOUTUBE_X402_ALLOW_UNVERIFIED", "").strip() == "1":
            return {"verified": True, "mode": "unverified_dev", "payer": payment_payload.get("payer", "agent")}
        raise BillingError(
            "x402 payment verification is unavailable: set MCP_YOUTUBE_X402_FACILITATOR_URL (or MCP_YOUTUBE_X402_ALLOW_UNVERIFIED=1 for local dev).",
            code="X402_FACILITATOR_NOT_CONFIGURED",
            payment_details=requirements,
        )

    headers = {"Content-Type": "application/json"}
    if settings.x402_facilitator_token:
        headers["Authorization"] = f"Bearer {settings.x402_facilitator_token}"

    body = {
        "x402Version": 2,
        "paymentPayload": payment_payload,
        "paymentRequirements": requirements,
    }
    try:
        v_resp = requests.post(f"{fac_base}/verify", json=body, headers=headers, timeout=20)
        v_resp.raise_for_status()
        v_data = v_resp.json()
    except Exception as exc:
        raise BillingError(
            f"x402 facilitator verification error: {exc}",
            code="X402_FACILITATOR_ERROR",
            payment_details=requirements,
        ) from exc

    if not v_data.get("isValid"):
        raise BillingError(
            f"x402 payment rejected by facilitator: {v_data.get('invalidReason', 'unknown')}",
            code="X402_PAYMENT_INVALID",
            payment_details=requirements,
        )

    settle_tx = ""
    try:
        s_resp = requests.post(f"{fac_base}/settle", json=body, headers=headers, timeout=30)
        if s_resp.status_code == 200:
            s_data = s_resp.json()
            settle_tx = str(s_data.get("transaction") or s_data.get("txHash") or "")
    except Exception:
        settle_tx = ""

    return {
        "verified": True,
        "mode": "facilitator",
        "payer": v_data.get("payer", ""),
        "tx_hash": settle_tx,
    }


class BillingStore:
    """SQLite-backed credit ledger for token/credit-based MCP monetization + Telegram/YooKassa orders."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.db_path: Path = settings.billing_db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._db() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS api_keys (
                    key_hash TEXT PRIMARY KEY,
                    key_prefix TEXT NOT NULL UNIQUE,
                    owner TEXT NOT NULL,
                    telegram_user_id TEXT NOT NULL DEFAULT '',
                    plan TEXT NOT NULL DEFAULT 'starter',
                    credits INTEGER NOT NULL DEFAULT 0,
                    total_spent INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    key_prefix TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    cost INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    meta TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS mcpize_usage (
                    user_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL DEFAULT 'free',
                    calls_used INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS payment_orders (
                    order_id TEXT PRIMARY KEY,
                    telegram_user_id TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    provider_payment_id TEXT NOT NULL DEFAULT '',
                    pack_id TEXT NOT NULL,
                    credits INTEGER NOT NULL,
                    amount_str TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    key_prefix TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    paid_at TEXT NOT NULL DEFAULT ''
                );
                """
            )
            # Safe migration for older billing.sqlite3 files without telegram_user_id column
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(api_keys)").fetchall()}
            if "telegram_user_id" not in cols:
                conn.execute("ALTER TABLE api_keys ADD COLUMN telegram_user_id TEXT NOT NULL DEFAULT ''")

    # --- Admin API Key & Credit Management ---
    def create_key(
        self,
        owner: str,
        plan: str = "starter",
        credits: int = 100,
        telegram_user_id: str = "",
    ) -> dict[str, Any]:
        raw_key = f"ymcp_live_{secrets.token_hex(20)}"
        prefix = raw_key[:16]
        kh = _hash_key(raw_key)
        created = _utc_now()
        with self._db() as conn:
            conn.execute(
                """
                INSERT INTO api_keys (key_hash, key_prefix, owner, telegram_user_id, plan, credits, total_spent, active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, 1, ?)
                """,
                (kh, prefix, owner.strip() or "customer", str(telegram_user_id or ""), plan.strip().lower(), int(credits), created),
            )
        return {
            "api_key": raw_key,
            "key_prefix": prefix,
            "owner": owner,
            "telegram_user_id": str(telegram_user_id or ""),
            "plan": plan,
            "credits": int(credits),
            "created_at": created,
        }

    def get_key_by_telegram_user(self, telegram_user_id: str | int) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute(
                """
                SELECT key_prefix, owner, telegram_user_id, plan, credits, total_spent, active, created_at
                FROM api_keys WHERE telegram_user_id = ? ORDER BY created_at DESC LIMIT 1
                """,
                (str(telegram_user_id),),
            ).fetchone()
        return dict(row) if row else None

    def topup_credits(self, key_or_prefix: str, amount: int) -> dict[str, Any]:
        target = key_or_prefix.strip()
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM api_keys WHERE key_prefix = ? OR key_hash = ?",
                (target, _hash_key(target)),
            ).fetchone()
            if not row:
                raise KeyError(f"API key not found: {target}")
            new_credits = int(row["credits"]) + int(amount)
            conn.execute(
                "UPDATE api_keys SET credits = ? WHERE key_hash = ?",
                (new_credits, row["key_hash"]),
            )
        return {
            "key_prefix": row["key_prefix"],
            "owner": row["owner"],
            "plan": row["plan"],
            "added": int(amount),
            "credits": new_credits,
        }

    def grant_or_topup_telegram_user(
        self,
        telegram_user_id: str | int,
        owner: str,
        credits: int,
        plan: str = "starter",
    ) -> dict[str, Any]:
        """Top up existing user's key if present, otherwise issue a brand new API key."""
        existing = self.get_key_by_telegram_user(telegram_user_id)
        if existing:
            top = self.topup_credits(existing["key_prefix"], credits)
            return {"is_new_key": False, **top}
        created = self.create_key(owner=owner, plan=plan, credits=credits, telegram_user_id=str(telegram_user_id))
        return {"is_new_key": True, **created}

    def record_order(
        self,
        order_id: str,
        telegram_user_id: str | int,
        provider: str,
        pack_id: str,
        credits: int,
        amount_str: str,
        provider_payment_id: str = "",
        status: str = "pending",
        key_prefix: str = "",
    ) -> None:
        now = _utc_now()
        with self._db() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO payment_orders
                (order_id, telegram_user_id, provider, provider_payment_id, pack_id, credits, amount_str, status, key_prefix, created_at, paid_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    str(telegram_user_id),
                    provider,
                    provider_payment_id,
                    pack_id,
                    int(credits),
                    amount_str,
                    status,
                    key_prefix,
                    now,
                    now if status == "paid" else "",
                ),
            )

    def mark_order_paid(self, order_id: str, key_prefix: str = "", provider_payment_id: str = "") -> bool:
        """Atomically transition an order to paid. Returns True ONLY on the first transition."""
        with self._db() as conn:
            cur = conn.execute(
                """
                UPDATE payment_orders
                SET status = 'paid',
                    key_prefix = COALESCE(NULLIF(?, ''), key_prefix),
                    provider_payment_id = COALESCE(NULLIF(?, ''), provider_payment_id),
                    paid_at = ?
                WHERE order_id = ? AND status != 'paid'
                """,
                (key_prefix, provider_payment_id, _utc_now(), order_id),
            )
            return cur.rowcount == 1

    def set_order_key_prefix(self, order_id: str, key_prefix: str) -> None:
        with self._db() as conn:
            conn.execute("UPDATE payment_orders SET key_prefix = ? WHERE order_id = ?", (key_prefix, order_id))

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute("SELECT * FROM payment_orders WHERE order_id = ?", (order_id,)).fetchone()
        return dict(row) if row else None

    def set_key_active(self, key_or_prefix: str, active: bool) -> dict[str, Any]:
        target = key_or_prefix.strip()
        with self._db() as conn:
            row = conn.execute(
                "SELECT * FROM api_keys WHERE key_prefix = ? OR key_hash = ?",
                (target, _hash_key(target)),
            ).fetchone()
            if not row:
                raise KeyError(f"API key not found: {target}")
            conn.execute(
                "UPDATE api_keys SET active = ? WHERE key_hash = ?",
                (1 if active else 0, row["key_hash"]),
            )
        return {"key_prefix": row["key_prefix"], "owner": row["owner"], "active": active}

    def list_keys(self) -> list[dict[str, Any]]:
        with self._db() as conn:
            rows = conn.execute(
                "SELECT key_prefix, owner, telegram_user_id, plan, credits, total_spent, active, created_at FROM api_keys ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_key_info(self, raw_key: str) -> dict[str, Any] | None:
        with self._db() as conn:
            row = conn.execute(
                "SELECT key_prefix, owner, telegram_user_id, plan, credits, total_spent, active, created_at FROM api_keys WHERE key_hash = ?",
                (_hash_key(raw_key.strip()),),
            ).fetchone()
        return dict(row) if row else None

    def usage_summary(self, limit: int = 25) -> dict[str, Any]:
        with self._db() as conn:
            totals = conn.execute(
                "SELECT COUNT(*) AS total_calls, COALESCE(SUM(cost), 0) AS total_credits FROM usage_log"
            ).fetchone()
            orders = conn.execute(
                "SELECT COUNT(*) AS paid_orders, COALESCE(SUM(credits), 0) AS sold_credits FROM payment_orders WHERE status = 'paid'"
            ).fetchone()
            recent = conn.execute(
                "SELECT ts, key_prefix, owner, tool, cost, status FROM usage_log ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return {
            "billing_mode": self.settings.billing_mode,
            "total_calls": int(totals["total_calls"]),
            "total_credits_spent": int(totals["total_credits"]),
            "paid_orders": int(orders["paid_orders"]),
            "sold_credits": int(orders["sold_credits"]),
            "recent": [dict(r) for r in recent],
        }

    # --- Runtime Authorization & Deferred Metering (charge ONLY on success) ---
    def authorize_call(
        self,
        tool_name: str,
        api_key: str = "",
        mcpize_user_id: str = "",
        mcpize_plan_id: str = "",
        x402_payment_header: str = "",
    ) -> dict[str, Any]:
        """Validate caller auth & balance/quota WITHOUT deducting credits yet."""
        mode = self.settings.billing_mode
        cost = TOOL_CREDIT_COSTS.get(tool_name, 1)

        if mode == "byok":
            return {"mode": "byok", "tool_name": tool_name, "cost": 0, "tenant_id": None}

        if mode == "api_key":
            raw = api_key.strip()
            if not raw and x402_payment_header.strip() and self.settings.x402_wallet:
                # Hybrid mode: accept x402 v2 USDC pay-per-call alongside API-key token packs
                if cost == 0:
                    return {"mode": "x402", "tool_name": tool_name, "cost": 0, "charged_usdc": 0.0, "tenant_id": None}
                price = self.settings.x402_price_usdc_upload if tool_name in UPLOAD_TOOLS else self.settings.x402_price_usdc_action
                reqs = build_x402_requirements(self.settings, tool_name, price)
                return {
                    "mode": "x402",
                    "tool_name": tool_name,
                    "cost": cost,
                    "price_usdc": price,
                    "requirements": reqs,
                    "payment_header": x402_payment_header,
                    "tenant_id": None,
                }
            if not raw:
                details: dict[str, Any] = {"topup_url": self.settings.topup_url}
                if self.settings.x402_wallet and cost > 0:
                    price = self.settings.x402_price_usdc_upload if tool_name in UPLOAD_TOOLS else self.settings.x402_price_usdc_action
                    reqs = build_x402_requirements(self.settings, tool_name, price)
                    details["x402"] = {**reqs, "payment_required_header": encode_x402_header(reqs)}
                raise BillingError(
                    "Missing API key or x402 PAYMENT-SIGNATURE header. Get 15 free tokens via @mcp_youtube_bot or pay per call in USDC (Base) via x402.",
                    code="API_KEY_REQUIRED",
                    payment_details=details,
                )
            kh = _hash_key(raw)
            with self._db() as conn:
                row = conn.execute("SELECT * FROM api_keys WHERE key_hash = ?", (kh,)).fetchone()
            if not row:
                raise BillingError("Invalid API key.", code="INVALID_API_KEY")
            if not int(row["active"]):
                raise BillingError("API key is suspended.", code="KEY_SUSPENDED")

            plan = str(row["plan"]).lower()
            credits_left = int(row["credits"])
            if plan != "unlimited" and credits_left < cost:
                hint = f" Top up at {self.settings.topup_url}" if self.settings.topup_url else ""
                raise BillingError(
                    f"Insufficient credits for `{tool_name}` (need {cost}, balance {credits_left}).{hint}",
                    code="INSUFFICIENT_CREDITS",
                    payment_details={
                        "required_credits": cost,
                        "balance_credits": credits_left,
                        "topup_url": self.settings.topup_url,
                    },
                )
            return {
                "mode": "api_key",
                "tool_name": tool_name,
                "cost": cost,
                "key_hash": kh,
                "key_prefix": row["key_prefix"],
                "owner": row["owner"],
                "plan": plan,
                "credits_before": credits_left,
                "tenant_id": row["key_prefix"],
            }

        if mode == "mcpize":
            uid = mcpize_user_id.strip() or "anonymous"
            plan = (mcpize_plan_id.strip() or "free").lower()
            with self._db() as conn:
                row = conn.execute("SELECT calls_used FROM mcpize_usage WHERE user_id = ?", (uid,)).fetchone()
            used = int(row["calls_used"]) if row else 0
            if plan == "free" and cost > 0 and used >= self.settings.free_calls_limit:
                raise BillingError(
                    f"Free plan limit reached ({used}/{self.settings.free_calls_limit} calls). Upgrade to Pro on MCPize.",
                    code="PLAN_LIMIT_REACHED",
                    payment_details={"plan": plan, "used": used, "limit": self.settings.free_calls_limit},
                )
            return {
                "mode": "mcpize",
                "tool_name": tool_name,
                "cost": cost,
                "user_id": uid,
                "plan": plan,
                "calls_used_before": used,
                "tenant_id": f"mcpize_{uid}",
            }

        if mode == "x402":
            if cost == 0:
                return {"mode": "x402", "tool_name": tool_name, "cost": 0, "charged_usdc": 0.0, "tenant_id": None}
            price = self.settings.x402_price_usdc_upload if tool_name in UPLOAD_TOOLS else self.settings.x402_price_usdc_action
            reqs = build_x402_requirements(self.settings, tool_name, price)
            if not x402_payment_header.strip():
                raise BillingError(
                    f"HTTP 402 Payment Required: pay {price:.4f} USDC on {self.settings.x402_network} to {self.settings.x402_wallet or '<configure MCP_YOUTUBE_X402_WALLET>'}",
                    code="HTTP_402_PAYMENT_REQUIRED",
                    payment_details={
                        **reqs,
                        "payment_required_header": encode_x402_header(reqs),
                        "currency": "USDC",
                        "price_usdc": f"{price:.4f}",
                    },
                )
            return {
                "mode": "x402",
                "tool_name": tool_name,
                "cost": cost,
                "price_usdc": price,
                "requirements": reqs,
                "payment_header": x402_payment_header,
                "tenant_id": None,
            }

        return {"mode": mode, "tool_name": tool_name, "cost": 0, "tenant_id": None}

    def commit_charge(self, auth_ctx: dict[str, Any], actual_cost: int | None = None) -> dict[str, Any]:
        """Deduct credits / settle x402 / increment MCPize counter AFTER tool succeeds."""
        mode = auth_ctx["mode"]
        tool_name = auth_ctx["tool_name"]
        cost = int(auth_ctx["cost"] if actual_cost is None else actual_cost)

        if mode == "byok":
            return {"mode": "byok", "charged_credits": 0, "tenant_id": None}

        if mode == "api_key":
            kh = auth_ctx["key_hash"]
            plan = auth_ctx["plan"]
            charged = 0 if plan == "unlimited" else cost
            with self._db() as conn:
                if charged > 0:
                    cur = conn.execute(
                        "UPDATE api_keys SET credits = credits - ?, total_spent = total_spent + ? WHERE key_hash = ? AND credits >= ?",
                        (charged, charged, kh, charged),
                    )
                    if cur.rowcount != 1:
                        raise BillingError(
                            f"Insufficient credits for `{tool_name}` during commit.",
                            code="INSUFFICIENT_CREDITS",
                            payment_details={"required_credits": charged, "topup_url": self.settings.topup_url},
                        )
                row = conn.execute("SELECT credits FROM api_keys WHERE key_hash = ?", (kh,)).fetchone()
                credits_left = int(row["credits"]) if row else 0
                conn.execute(
                    "INSERT INTO usage_log (ts, key_prefix, owner, tool, cost, status, meta) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (_utc_now(), auth_ctx["key_prefix"], auth_ctx["owner"], tool_name, charged, "charged" if charged > 0 else "free", json.dumps({"plan": plan})),
                )
            return {
                "mode": "api_key",
                "owner": auth_ctx["owner"],
                "plan": plan,
                "charged_credits": charged,
                "credits_remaining": credits_left,
                "tenant_id": auth_ctx["tenant_id"],
            }

        if mode == "mcpize":
            uid = auth_ctx["user_id"]
            plan = auth_ctx["plan"]
            inc = 1 if cost > 0 else 0
            with self._db() as conn:
                row = conn.execute("SELECT calls_used FROM mcpize_usage WHERE user_id = ?", (uid,)).fetchone()
                used = int(row["calls_used"]) if row else 0
                new_used = used + inc
                conn.execute(
                    """
                    INSERT INTO mcpize_usage (user_id, plan_id, calls_used, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET plan_id=excluded.plan_id, calls_used=excluded.calls_used, updated_at=excluded.updated_at
                    """,
                    (uid, plan, new_used, _utc_now()),
                )
                conn.execute(
                    "INSERT INTO usage_log (ts, key_prefix, owner, tool, cost, status, meta) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (_utc_now(), f"mcpize:{uid[:10]}", uid, tool_name, cost, "ok", json.dumps({"plan": plan})),
                )
            return {
                "mode": "mcpize",
                "user_id": uid,
                "plan": plan,
                "calls_used": new_used,
                "tenant_id": auth_ctx["tenant_id"],
            }

        if mode == "x402":
            if cost == 0:
                return {"mode": "x402", "charged_usdc": 0.0, "tenant_id": None}
            price = float(auth_ctx["price_usdc"])
            ver = verify_and_settle_x402(self.settings, auth_ctx["payment_header"], auth_ctx["requirements"])
            with self._db() as conn:
                conn.execute(
                    "INSERT INTO usage_log (ts, key_prefix, owner, tool, cost, status, meta) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        _utc_now(),
                        "x402",
                        str(ver.get("payer", "agent"))[:42],
                        tool_name,
                        cost,
                        f"x402_{ver.get('mode', 'ok')}",
                        json.dumps({"usdc": price, "tx_hash": ver.get("tx_hash", "")}),
                    ),
                )
            return {
                "mode": "x402",
                "charged_usdc": price,
                "network": self.settings.x402_network,
                "payer": ver.get("payer", ""),
                "tx_hash": ver.get("tx_hash", ""),
                "tenant_id": None,
            }

        return {"mode": mode, "charged_credits": 0, "tenant_id": None}

    def authorize_and_charge(
        self,
        tool_name: str,
        api_key: str = "",
        mcpize_user_id: str = "",
        mcpize_plan_id: str = "",
        x402_payment_header: str = "",
    ) -> dict[str, Any]:
        """Authorize and immediately charge (kept for direct/unit callers)."""
        auth_ctx = self.authorize_call(
            tool_name=tool_name,
            api_key=api_key,
            mcpize_user_id=mcpize_user_id,
            mcpize_plan_id=mcpize_plan_id,
            x402_payment_header=x402_payment_header,
        )
        return self.commit_charge(auth_ctx)
