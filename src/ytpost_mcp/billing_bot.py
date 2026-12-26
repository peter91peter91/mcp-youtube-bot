"""24/7 Automated Telegram Billing Bot for selling YTPost MCP Token Packs (Telegram Stars XTR + YooKassa RUB)."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

import requests

from .billing import BillingStore
from .config import Settings

TOKEN_PACKS: dict[str, dict[str, Any]] = {
    "pack_100": {
        "title": "Starter — 100 токенов (~20 Shorts)",
        "credits": 100,
        "stars": 150,
        "rub": 290,
        "plan": "starter",
    },
    "pack_500": {
        "title": "Creator — 500 токенов (~100 Shorts)",
        "credits": 500,
        "stars": 550,
        "rub": 990,
        "plan": "creator",
    },
    "pack_2000": {
        "title": "Studio Pro — 2 000 токенов (~400 Shorts)",
        "credits": 2000,
        "stars": 1800,
        "rub": 2990,
        "plan": "pro",
    },
}


class TokenBillingBot:
    """Zero-dependency long-polling Telegram Bot that sells MCP API-key credit packs automatically."""

    def __init__(self, settings: Settings, store: BillingStore):
        self.settings = settings
        self.store = store
        self.token = settings.billing_bot_token or settings.telegram_bot_token
        if not self.token:
            raise RuntimeError("Set YTPOST_BILLING_BOT_TOKEN (or TELEGRAM_BOT_TOKEN) to run --billing-bot.")
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        self.sess = requests.Session()
        if settings.proxy_url:
            self.sess.proxies = {"http": settings.proxy_url, "https": settings.proxy_url}

    def _tg(self, method: str, payload: dict[str, Any], timeout: int = 35) -> dict[str, Any]:
        r = self.sess.post(f"{self.base_url}/{method}", json=payload, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram API error ({method}): {data}")
        return data

    def _notify_admin(self, text: str) -> None:
        admin = self.settings.telegram_admin_chat_id
        if not admin:
            return
        try:
            self._tg(
                "sendMessage",
                {
                    "chat_id": int(admin) if admin.lstrip("-").isdigit() else admin,
                    "text": text,
                    "disable_web_page_preview": True,
                },
                timeout=15,
            )
        except Exception:
            pass

    def _yookassa_enabled(self) -> bool:
        return bool(self.settings.yookassa_shop_id and self.settings.yookassa_secret_key)

    def _create_yookassa_payment(self, order_id: str, pack_id: str, user_id: int) -> tuple[str, str]:
        pack = TOKEN_PACKS[pack_id]
        resp = requests.post(
            "https://api.yookassa.ru/v3/payments",
            auth=(self.settings.yookassa_shop_id, self.settings.yookassa_secret_key),
            headers={"Idempotence-Key": str(uuid.uuid4()), "Content-Type": "application/json"},
            json={
                "amount": {"value": f"{pack['rub']}.00", "currency": "RUB"},
                "confirmation": {
                    "type": "redirect",
                    "return_url": self.settings.topup_url or "https://t.me",
                },
                "capture": True,
                "description": f"YTPost MCP — {pack['title']} (#{order_id})",
                "metadata": {"order_id": order_id, "user_id": str(user_id), "pack_id": pack_id},
            },
            timeout=20,
        )
        resp.raise_for_status()
        data = resp.json()
        return str(data["id"]), str(data["confirmation"]["confirmation_url"])

    def _check_yookassa_paid(self, payment_id: str) -> bool:
        resp = requests.get(
            f"https://api.yookassa.ru/v3/payments/{payment_id}",
            auth=(self.settings.yookassa_shop_id, self.settings.yookassa_secret_key),
            timeout=20,
        )
        resp.raise_for_status()
        return str(resp.json().get("status")) == "succeeded"

    def _mcp_snippet(self, api_key_placeholder: str) -> str:
        cfg = {
            "mcpServers": {
                "ytpost-mcp": {
                    "serverUrl": self.settings.mcp_public_url,
                    "headers": {"Authorization": f"Bearer {api_key_placeholder}"},
                }
            }
        }
        return json.dumps(cfg, indent=2)

    def _main_keyboard(self) -> dict[str, Any]:
        rows: list[list[dict[str, Any]]] = []
        for pid, p in TOKEN_PACKS.items():
            rows.append([{"text": f"⭐ {p['title']} — {p['stars']} Stars", "callback_data": f"stars:{pid}"}])
            if self._yookassa_enabled():
                rows.append([{"text": f"💳 {p['title']} — {p['rub']} ₽ (СБП/карта РФ)", "callback_data": f"yk:{pid}"}])
        rows.append(
            [
                {"text": "📊 Мой баланс", "callback_data": "balance"},
                {"text": "🔌 Конфиг MCP", "callback_data": "config"},
            ]
        )
        if self.settings.x402_wallet:
            rows.append([{"text": "💎 Оплата для ИИ-агентов (x402 USDC)", "callback_data": "x402"}])
        return {"inline_keyboard": rows}

    def _send_welcome(self, chat_id: int) -> None:
        text = (
            "🎬 <b>YTPost MCP — Токены для YouTube + Telegram автопостера</b>\n\n"
            "Замена Zapier для Claude Desktop, Cursor, Antigravity и любых ИИ-агентов:\n"
            "• Загрузка YouTube Shorts / видео (5 токенов)\n"
            "• Очередь расписания, авто-комментарии, кросспост в TG (1–2 токена)\n"
            "• Аналитика канала, поиск, лайки, ответы на комменты (1–2 токена)\n\n"
            "Выберите пакет токенов — API-ключ и конфиг выдаются автоматически сразу после оплаты:"
        )
        self._tg(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "reply_markup": self._main_keyboard()},
        )

    def _send_balance(self, chat_id: int, user_id: int) -> None:
        info = self.store.get_key_by_telegram_user(user_id)
        if not info:
            self._tg(
                "sendMessage",
                {
                    "chat_id": chat_id,
                    "text": "У вас пока нет активного API-ключа. Выберите любой пакет токенов ниже — ключ создастся автоматически.",
                    "reply_markup": self._main_keyboard(),
                },
            )
            return
        self._tg(
            "sendMessage",
            {
                "chat_id": chat_id,
                "text": (
                    f"🔑 Ключ: <code>{info['key_prefix']}...</code>\n"
                    f"📦 Тариф: <b>{info['plan']}</b>\n"
                    f"🪙 Остаток токенов: <b>{info['credits']}</b>\n"
                    f"📈 Потрачено всего: {info['total_spent']}"
                ),
                "parse_mode": "HTML",
                "reply_markup": self._main_keyboard(),
            },
        )

    def _fulfill_paid_order(
        self,
        chat_id: int,
        user_id: int,
        username: str,
        order_id: str,
        pack_id: str,
        provider: str,
        provider_payment_id: str,
        amount_str: str,
    ) -> dict[str, Any]:
        pack = TOKEN_PACKS[pack_id]
        owner = f"@{username}" if username else f"tg:{user_id}"

        existing_order = self.store.get_order(order_id)
        if existing_order and existing_order["status"] == "paid":
            return {"already_fulfilled": True}

        if not existing_order:
            self.store.record_order(
                order_id=order_id,
                telegram_user_id=user_id,
                provider=provider,
                pack_id=pack_id,
                credits=pack["credits"],
                amount_str=amount_str,
                provider_payment_id=provider_payment_id,
                status="pending",
            )

        res = self.store.grant_or_topup_telegram_user(
            telegram_user_id=user_id,
            owner=owner,
            credits=pack["credits"],
            plan=pack["plan"],
        )
        first_time = self.store.mark_order_paid(order_id, res["key_prefix"], provider_payment_id)
        if not first_time:
            return {"already_fulfilled": True}

        if res["is_new_key"]:
            key_text = (
                f"✅ <b>Оплата получена! Начислено +{pack['credits']} токенов.</b>\n\n"
                f"🔑 Ваш персональный API-ключ (сохраните его):\n"
                f"<code>{res['api_key']}</code>\n\n"
                f"🔌 Готовый конфиг для Antigravity / Claude / Cursor:\n"
                f"<pre>{self._mcp_snippet(res['api_key'])}</pre>"
            )
        else:
            key_text = (
                f"✅ <b>Оплата получена! Баланс пополнен на +{pack['credits']} токенов.</b>\n\n"
                f"🔑 Ключ: <code>{res['key_prefix']}...</code>\n"
                f"🪙 Текущий баланс: <b>{res['credits']} токенов</b>"
            )

        self._tg("sendMessage", {"chat_id": chat_id, "text": key_text, "parse_mode": "HTML"})
        self._notify_admin(
            f"💰 Новая оплата YTPost MCP ({provider})!\n"
            f"Покупатель: {owner} (id={user_id})\n"
            f"Пакет: {pack['title']} ({amount_str})\n"
            f"Ключ: {res['key_prefix']}... | Баланс: {res['credits']}"
        )
        return res

    def handle_update(self, update: dict[str, Any]) -> None:
        # 1. Telegram Stars Pre-Checkout Query (must answer within 10s!)
        pre = update.get("pre_checkout_query")
        if pre:
            self._tg("answerPreCheckoutQuery", {"pre_checkout_query_id": pre["id"], "ok": True})
            return

        # 2. Message (commands + Telegram Stars successful_payment)
        msg = update.get("message")
        if msg:
            chat_id = msg["chat"]["id"]
            user = msg.get("from", {})
            user_id = int(user.get("id", chat_id))
            username = str(user.get("username", ""))

            sp = msg.get("successful_payment")
            if sp:
                payload_raw = str(sp.get("invoice_payload", ""))
                # format: stars:<pack_id>:<order_id>
                parts = payload_raw.split(":")
                if len(parts) == 3 and parts[1] in TOKEN_PACKS:
                    pack_id, order_id = parts[1], parts[2]
                    self._fulfill_paid_order(
                        chat_id=chat_id,
                        user_id=user_id,
                        username=username,
                        order_id=order_id,
                        pack_id=pack_id,
                        provider="telegram_stars",
                        provider_payment_id=str(sp.get("telegram_payment_charge_id", "")),
                        amount_str=f"{sp.get('total_amount', 0)} XTR",
                    )
                return

            text = str(msg.get("text", "")).strip()
            if text.startswith("/balance"):
                self._send_balance(chat_id, user_id)
            elif text.startswith("/config"):
                self._tg(
                    "sendMessage",
                    {
                        "chat_id": chat_id,
                        "text": f"🔌 Конфиг MCP (подставьте ваш ключ):\n<pre>{self._mcp_snippet('ytp_live_YOUR_KEY')}</pre>",
                        "parse_mode": "HTML",
                    },
                )
            else:
                self._send_welcome(chat_id)
            return

        # 3. Inline Callback Buttons
        cb = update.get("callback_query")
        if cb:
            cb_id = cb["id"]
            data = str(cb.get("data", ""))
            chat_id = cb["message"]["chat"]["id"]
            user = cb.get("from", {})
            user_id = int(user.get("id", chat_id))
            username = str(user.get("username", ""))
            self._tg("answerCallbackQuery", {"callback_query_id": cb_id})

            if data == "balance":
                self._send_balance(chat_id, user_id)
            elif data == "config":
                self._tg(
                    "sendMessage",
                    {
                        "chat_id": chat_id,
                        "text": f"🔌 Конфиг MCP:\n<pre>{self._mcp_snippet('ytp_live_YOUR_KEY')}</pre>",
                        "parse_mode": "HTML",
                    },
                )
            elif data == "x402":
                self._tg(
                    "sendMessage",
                    {
                        "chat_id": chat_id,
                        "text": (
                            "💎 <b>Оплата по протоколу x402 (USDC / Base)</b>\n\n"
                            f"• MCP Endpoint: <code>{self.settings.mcp_public_url}</code>\n"
                            f"• Сеть: <code>{self.settings.x402_network}</code>\n"
                            f"• Загрузка видео: <b>${self.settings.x402_price_usdc_upload:.2f} USDC</b>\n"
                            f"• Действия/аналитика: <b>${self.settings.x402_price_usdc_action:.2f} USDC</b>\n"
                            f"• Получатель: <code>{self.settings.x402_wallet}</code>"
                        ),
                        "parse_mode": "HTML",
                    },
                )
            elif data.startswith("stars:"):
                pack_id = data.split(":", 1)[1]
                if pack_id in TOKEN_PACKS:
                    pack = TOKEN_PACKS[pack_id]
                    order_id = f"st_{uuid.uuid4().hex[:10]}"
                    self._tg(
                        "sendInvoice",
                        {
                            "chat_id": chat_id,
                            "title": f"YTPost MCP — {pack['credits']} токенов",
                            "description": f"{pack['title']}. Мгновенное начисление на API-ключ.",
                            "payload": f"stars:{pack_id}:{order_id}",
                            "provider_token": "",
                            "currency": "XTR",
                            "prices": [{"label": f"{pack['credits']} токенов", "amount": int(pack["stars"])}],
                        },
                    )
            elif data.startswith("yk:"):
                pack_id = data.split(":", 1)[1]
                if pack_id in TOKEN_PACKS and self._yookassa_enabled():
                    pack = TOKEN_PACKS[pack_id]
                    order_id = f"yk_{uuid.uuid4().hex[:10]}"
                    pay_id, pay_url = self._create_yookassa_payment(order_id, pack_id, user_id)
                    self.store.record_order(
                        order_id=order_id,
                        telegram_user_id=user_id,
                        provider="yookassa",
                        pack_id=pack_id,
                        credits=pack["credits"],
                        amount_str=f"{pack['rub']} RUB",
                        provider_payment_id=pay_id,
                        status="pending",
                    )
                    self._tg(
                        "sendMessage",
                        {
                            "chat_id": chat_id,
                            "text": f"💳 <b>{pack['title']} — {pack['rub']} ₽</b>\n\nОплатите по ссылке и нажмите «Проверить оплату»:",
                            "parse_mode": "HTML",
                            "reply_markup": {
                                "inline_keyboard": [
                                    [{"text": f"Перейти к оплате ({pack['rub']} ₽)", "url": pay_url}],
                                    [{"text": "✅ Проверить оплату", "callback_data": f"ykcheck:{order_id}"}],
                                ]
                            },
                        },
                    )
            elif data.startswith("ykcheck:"):
                order_id = data.split(":", 1)[1]
                order = self.store.get_order(order_id)
                if not order:
                    self._tg("sendMessage", {"chat_id": chat_id, "text": "Заказ не найден."})
                    return
                if order["status"] == "paid":
                    self._tg("sendMessage", {"chat_id": chat_id, "text": "✅ Этот заказ уже оплачен и зачислен."})
                    return
                if self._check_yookassa_paid(order["provider_payment_id"]):
                    self._fulfill_paid_order(
                        chat_id=chat_id,
                        user_id=user_id,
                        username=username,
                        order_id=order_id,
                        pack_id=order["pack_id"],
                        provider="yookassa",
                        provider_payment_id=order["provider_payment_id"],
                        amount_str=order["amount_str"],
                    )
                else:
                    self._tg(
                        "sendMessage",
                        {"chat_id": chat_id, "text": "⏳ Оплата пока не подтверждена. Попробуйте нажать ещё раз через пару секунд."},
                    )

    def run_forever(self) -> None:
        print("[BILLING_BOT] YTPost MCP Token Billing Bot started (Telegram Stars + YooKassa)...", flush=True)
        offset = 0
        while True:
            try:
                resp = self._tg("getUpdates", {"offset": offset, "timeout": 25}, timeout=35)
                for upd in resp.get("result", []):
                    offset = int(upd["update_id"]) + 1
                    try:
                        self.handle_update(upd)
                    except Exception as inner_exc:
                        print(f"[BILLING_BOT_UPDATE_ERR] {inner_exc}", flush=True)
            except Exception as exc:
                print(f"[BILLING_BOT_POLL_ERR] {exc}", flush=True)
                time.sleep(5)
