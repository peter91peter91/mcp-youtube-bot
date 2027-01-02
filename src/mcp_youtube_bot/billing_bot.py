"""24/7 Automated Telegram Billing Bot (@mcp_youtube_bot) for selling YouTube MCP Token Packs (Stars XTR + YooKassa RUB)."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

import requests

from .billing import BillingStore
from .config import Settings
from .engine import _safe_tenant_slug

FREE_TRIAL_CREDITS = 15
REPO_URL = "https://github.com/peter91peter91/mcp-youtube-bot"

TOKEN_PACKS: dict[str, dict[str, Any]] = {
    "pack_100": {
        "title_ru": "100 токенов (~20 Shorts)",
        "title_en": "100 tokens (~20 Shorts)",
        "short_ru": "100 токенов",
        "short_en": "100 tokens",
        "credits": 100,
        "stars": 150,
        "rub": 290,
        "plan": "starter",
    },
    "pack_500": {
        "title_ru": "500 токенов (~100 Shorts)",
        "title_en": "500 tokens (~100 Shorts)",
        "short_ru": "500 токенов",
        "short_en": "500 tokens",
        "credits": 500,
        "stars": 550,
        "rub": 990,
        "plan": "creator",
    },
    "pack_2000": {
        "title_ru": "2 000 токенов (~400 Shorts)",
        "title_en": "2,000 tokens (~400 Shorts)",
        "short_ru": "2 000 токенов",
        "short_en": "2,000 tokens",
        "credits": 2000,
        "stars": 1800,
        "rub": 2990,
        "plan": "pro",
    },
}

RU_LANGS = {"ru", "uk", "be", "kk"}


class TokenBillingBot:
    """Zero-dependency long-polling Telegram Bot selling YouTube MCP API-key token packs (Stars + YooKassa)."""

    def __init__(self, settings: Settings, store: BillingStore):
        self.settings = settings
        self.store = store
        self.token = settings.billing_bot_token or settings.telegram_bot_token
        if not self.token:
            raise RuntimeError("Set MCP_YOUTUBE_BOT_TOKEN (or TELEGRAM_BOT_TOKEN) to run --billing-bot.")
        self.base_url = f"https://api.telegram.org/bot{self.token}"
        self.file_url = f"https://api.telegram.org/file/bot{self.token}"
        self._user_lang: dict[int, str] = {}
        self.sess = self._new_session()

    def _new_session(self) -> requests.Session:
        s = requests.Session()
        if self.settings.proxy_url:
            s.proxies = {"http": self.settings.proxy_url, "https": self.settings.proxy_url}
        return s

    def _redact(self, text: str) -> str:
        return text.replace(self.token, "<BOT_TOKEN>")

    def _lang(self, user_id: int, tg_user: dict[str, Any] | None = None) -> str:
        if user_id in self._user_lang:
            return self._user_lang[user_id]
        code = str((tg_user or {}).get("language_code", "")).lower()[:2]
        lang = "ru" if (not code or code in RU_LANGS) else "en"
        self._user_lang[user_id] = lang
        return lang

    def _tg(self, method: str, payload: dict[str, Any], timeout: int = 25) -> dict[str, Any]:
        try:
            r = self.sess.post(f"{self.base_url}/{method}", json=payload, timeout=timeout)
        except requests.RequestException:
            self.sess = self._new_session()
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
                    "return_url": self.settings.topup_url or "https://t.me/mcp_youtube_bot",
                },
                "capture": True,
                "description": f"YouTube MCP (@mcp_youtube_bot) — {pack['title_ru']} (#{order_id})",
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
        servers: dict[str, Any] = {
            "mcp-youtube-bot": {
                "serverUrl": self.settings.mcp_public_url,
                "headers": {"Authorization": f"Bearer {api_key_placeholder}"},
            }
        }
        if self.settings.mcp_ecom_public_url:
            servers["mcp-ru-ecom-intel"] = {
                "serverUrl": self.settings.mcp_ecom_public_url,
                "headers": {"Authorization": f"Bearer {api_key_placeholder}"},
            }
        return json.dumps({"mcpServers": servers}, indent=2)

    def _main_keyboard(self, user_id: int, lang: str) -> dict[str, Any]:
        has_key = self.store.get_key_by_telegram_user(user_id) is not None
        rows: list[list[dict[str, Any]]] = []
        if not has_key:
            trial_lbl = (
                f"🎁 Получить {FREE_TRIAL_CREDITS} токенов бесплатно"
                if lang == "ru"
                else f"🎁 Claim {FREE_TRIAL_CREDITS} Free Tokens"
            )
            rows.append([{"text": trial_lbl, "callback_data": "trial"}])

        for pid, p in TOKEN_PACKS.items():
            short = p["short_ru"] if lang == "ru" else p["short_en"]
            rows.append([{"text": f"⭐ {short} — {p['stars']} Stars", "callback_data": f"stars:{pid}"}])
            if self._yookassa_enabled() and lang == "ru":
                rows.append([{"text": f"💳 {short} — {p['rub']} ₽ (СБП)", "callback_data": f"yk:{pid}"}])

        if lang == "ru":
            rows.append(
                [
                    {"text": "📊 Мой баланс", "callback_data": "balance"},
                    {"text": "🔌 Конфиг MCP", "callback_data": "config"},
                ]
            )
            rows.append(
                [
                    {"text": "📺 Подключить YouTube", "callback_data": "connect_yt"},
                    {"text": "🌐 English", "callback_data": "lang:en"},
                ]
            )
        else:
            rows.append(
                [
                    {"text": "📊 My Balance", "callback_data": "balance"},
                    {"text": "🔌 MCP Config", "callback_data": "config"},
                ]
            )
            rows.append(
                [
                    {"text": "📺 Connect YouTube", "callback_data": "connect_yt"},
                    {"text": "🌐 На русском", "callback_data": "lang:ru"},
                ]
            )

        if self.settings.x402_wallet:
            lbl = "💎 ИИ-агентам (x402 USDC)" if lang == "ru" else "💎 AI Agents (x402 USDC)"
            rows.append([{"text": lbl, "callback_data": "x402"}])
        return {"inline_keyboard": rows}

    def _send_welcome(self, chat_id: int, user_id: int, lang: str) -> None:
        if lang == "ru":
            text = (
                "🎬 <b>MCP Suite (@mcp_youtube_bot) — 33 инструмента в 1 ключе</b>\n\n"
                "Единый баланс токенов для <b>Claude, Cursor, Antigravity</b> сразу на <b>два MCP-сервера</b>:\n"
                "⚡ <b>YouTube MCP (23 инструмента, 5 работают сразу без OAuth):</b>\n"
                "• Транскрипты, SEO-аудит, HD-превью, RSS каналов, поиск — <b>1 токен</b>\n"
                "• Загрузка Shorts/видео, расписание, кросспост в TG — <b>1–5 токенов</b>\n"
                "🛒 <b>RU E-Com &amp; ФНС MCP (10 инструментов, 100% без API-ключей):</b>\n"
                "• Карточка WB + история цен + отзывы + проверка ИНН в ФНС ЕГРЮЛ\n"
                "• Юнит-экономика WB/Ozon, курсы ЦБ РФ, аудит YML и сайтов — <b>1–3 токена</b>\n\n"
                "🎁 Пакеты: 100 • 500 • 2 000 токенов (Stars / СБП / x402 USDC):"
            )
        else:
            text = (
                "🎬 <b>MCP Suite (@mcp_youtube_bot) — 33 Tools on 1 API Key</b>\n\n"
                "One shared token balance for <b>Claude, Cursor, Antigravity</b> across <b>two MCP servers</b>:\n"
                "⚡ <b>YouTube MCP (23 tools — 5 Zero-OAuth instant):</b>\n"
                "• Transcripts, SEO &amp; tag audit, HD thumbnails, channel RSS, search — <b>1 token</b>\n"
                "• Upload Shorts/videos, daily queue, Telegram cross-post — <b>1–5 tokens</b>\n"
                "🛒 <b>RU E-Com &amp; FNS Intel MCP (10 tools — 100% Zero-OAuth):</b>\n"
                "• Wildberries dossier, price history, reviews, official FNS EGRUL INN check\n"
                "• Unit-economics, CBR FX rates, YML feed &amp; checkout audit — <b>1–3 tokens</b>\n\n"
                "🎁 Packs: 100 • 500 • 2,000 tokens (Stars / RUB / x402 USDC):"
            )
        self._tg(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "reply_markup": self._main_keyboard(user_id, lang)},
        )

    def _send_balance(self, chat_id: int, user_id: int, lang: str) -> None:
        info = self.store.get_key_by_telegram_user(user_id)
        if not info:
            msg = (
                "У вас пока нет API-ключа. Заберите 15 бесплатных токенов или выберите пакет ниже:"
                if lang == "ru"
                else "You don't have an API key yet. Claim 15 free tokens or pick a pack below:"
            )
            self._tg("sendMessage", {"chat_id": chat_id, "text": msg, "reply_markup": self._main_keyboard(user_id, lang)})
            return
        tenant_token = self.settings.data_dir / "tenants" / _safe_tenant_slug(info["key_prefix"]) / "token.json"
        yt_state_ru = "✅ подключён" if tenant_token.exists() else "⏳ не загружен (нажмите «Подключить YouTube»)"
        yt_state_en = "✅ connected" if tenant_token.exists() else "⏳ not uploaded (tap Connect YouTube)"
        if lang == "ru":
            text = (
                f"🔑 Ключ: <code>{info['key_prefix']}...</code>\n"
                f"📦 Тариф: <b>{info['plan']}</b>\n"
                f"🪙 Остаток токенов: <b>{info['credits']}</b>\n"
                f"📈 Потрачено всего: {info['total_spent']}\n"
                f"📺 YouTube-канал: {yt_state_ru}"
            )
        else:
            text = (
                f"🔑 Key: <code>{info['key_prefix']}...</code>\n"
                f"📦 Plan: <b>{info['plan']}</b>\n"
                f"🪙 Tokens remaining: <b>{info['credits']}</b>\n"
                f"📈 Total spent: {info['total_spent']}\n"
                f"📺 YouTube channel: {yt_state_en}"
            )
        self._tg(
            "sendMessage",
            {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "reply_markup": self._main_keyboard(user_id, lang)},
        )

    def _send_connect_youtube_help(self, chat_id: int, user_id: int, lang: str) -> None:
        info = self.store.get_key_by_telegram_user(user_id)
        if not info:
            msg = (
                "Сначала получите бесплатный API-ключ (кнопка «🎁 Получить 15 токенов бесплатно») или купите пакет."
                if lang == "ru"
                else "First claim your free API key (15 Free Tokens) or purchase a pack."
            )
            self._tg("sendMessage", {"chat_id": chat_id, "text": msg, "reply_markup": self._main_keyboard(user_id, lang)})
            return
        if lang == "ru":
            text = (
                "📺 <b>Как подключить ваш YouTube-канал (2 минуты, навсегда):</b>\n\n"
                f"1. Откройте гайд в нашем GitHub: {REPO_URL}#quick-start-3-minutes\n"
                "2. Скачайте <code>client_secret.json</code> в Google Cloud и выполните один раз <code>mcp-youtube-bot --auth</code> — появится файл <code>token.json</code>.\n"
                "3. <b>Просто отправьте файл <code>token.json</code> сюда в чат</b> — бот автоматически привяжет его к вашему ключу "
                f"<code>{info['key_prefix']}...</code> в изолированной папке.\n\n"
                "💡 Или запускайте полностью локально на своём ПК (BYOK, 0 ₽/мес) через тот же GitHub-репозиторий."
            )
        else:
            text = (
                "📺 <b>Connect your YouTube channel (2 minutes, permanent token):</b>\n\n"
                f"1. Follow the 3-minute OAuth guide: {REPO_URL}#quick-start-3-minutes\n"
                "2. Run <code>mcp-youtube-bot --auth</code> once to generate your permanent <code>token.json</code>.\n"
                "3. <b>Upload <code>token.json</code> right here in this chat</b> — the bot attaches it securely to your isolated tenant "
                f"<code>{info['key_prefix']}...</code>.\n\n"
                "💡 Or run 100% locally via stdio using our open GitHub repo."
            )
        self._tg("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True})

    def _handle_token_json_upload(self, chat_id: int, user_id: int, doc: dict[str, Any], lang: str) -> None:
        info = self.store.get_key_by_telegram_user(user_id)
        if not info:
            msg = "Сначала получите API-ключ через /start." if lang == "ru" else "Claim an API key via /start first."
            self._tg("sendMessage", {"chat_id": chat_id, "text": msg})
            return
        fname = str(doc.get("file_name", "")).lower()
        fsize = int(doc.get("file_size", 0))
        if not fname.endswith(".json") or fsize > 64_000:
            msg = (
                "⚠️ Принимаю только файл <code>token.json</code> (до 64 КБ)."
                if lang == "ru"
                else "⚠️ Only <code>token.json</code> files (under 64 KB) are accepted."
            )
            self._tg("sendMessage", {"chat_id": chat_id, "text": msg, "parse_mode": "HTML"})
            return

        file_info = self._tg("getFile", {"file_id": doc["file_id"]})
        file_path = file_info["result"]["file_path"]
        raw = self.sess.get(f"{self.file_url}/{file_path}", timeout=20)
        raw.raise_for_status()
        try:
            parsed = json.loads(raw.text)
        except Exception:
            self._tg("sendMessage", {"chat_id": chat_id, "text": "❌ Invalid JSON file."})
            return

        if not isinstance(parsed, dict) or not (parsed.get("refresh_token") and parsed.get("client_id")):
            msg = (
                "❌ Это не <code>token.json</code> (нет <code>refresh_token</code> и <code>client_id</code>). "
                "Нужен файл, полученный после <code>mcp-youtube-bot --auth</code>."
                if lang == "ru"
                else "❌ Missing <code>refresh_token</code> / <code>client_id</code>. Upload the <code>token.json</code> generated by <code>mcp-youtube-bot --auth</code>."
            )
            self._tg("sendMessage", {"chat_id": chat_id, "text": msg, "parse_mode": "HTML"})
            return

        tenant_dir = self.settings.data_dir / "tenants" / _safe_tenant_slug(info["key_prefix"])
        tenant_dir.mkdir(parents=True, exist_ok=True)
        (tenant_dir / "token.json").write_text(json.dumps(parsed, ensure_ascii=False, indent=2), encoding="utf-8")
        ok_msg = (
            f"✅ <b>YouTube OAuth токен привязан к вашему ключу <code>{info['key_prefix']}...</code>!</b>\n"
            "Теперь можете вызывать <code>youtube_whoami</code> и все 18 инструментов через MCP."
            if lang == "ru"
            else f"✅ <b>YouTube OAuth token attached to key <code>{info['key_prefix']}...</code>!</b>\n"
            "You can now call <code>youtube_whoami</code> and all 18 MCP tools."
        )
        self._tg("sendMessage", {"chat_id": chat_id, "text": ok_msg, "parse_mode": "HTML"})

    def _claim_free_trial(self, chat_id: int, user_id: int, username: str, lang: str) -> dict[str, Any]:
        existing = self.store.get_key_by_telegram_user(user_id)
        if existing:
            self._send_balance(chat_id, user_id, lang)
            return {"already_exists": True, **existing}
        owner = f"@{username}" if username else f"tg:{user_id}"
        res = self.store.create_key(owner=owner, plan="trial", credits=FREE_TRIAL_CREDITS, telegram_user_id=str(user_id))
        if lang == "ru":
            text = (
                f"🎁 <b>Выдано {FREE_TRIAL_CREDITS} бесплатных токенов для теста!</b>\n\n"
                f"🔑 Ваш API-ключ (сохраните его):\n<code>{res['api_key']}</code>\n\n"
                f"🔌 Конфиг для Claude / Cursor / Antigravity:\n<pre>{self._mcp_snippet(res['api_key'])}</pre>\n"
                "⚡ 5 инструментов (транскрипты, анализ видео, превью, лента каналов, поиск) <b>работают сразу без настройки YouTube!</b>\n"
                "📺 Для автопостинга нажмите «Подключить YouTube»."
            )
        else:
            text = (
                f"🎁 <b>{FREE_TRIAL_CREDITS} free trial tokens activated!</b>\n\n"
                f"🔑 Your API key (save it):\n<code>{res['api_key']}</code>\n\n"
                f"🔌 MCP Config (Claude / Cursor / Antigravity):\n<pre>{self._mcp_snippet(res['api_key'])}</pre>\n"
                "⚡ 5 Zero-OAuth tools (transcripts, video/SEO audit, thumbnails, channel feeds, search) <b>work immediately!</b>\n"
                "📺 Tap «Connect YouTube» only when you need video uploads."
            )
        self._tg("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML"})
        self._notify_admin(f"🆕 Новый тест @mcp_youtube_bot: {owner} (id={user_id}), выдано {FREE_TRIAL_CREDITS} токенов ({res['key_prefix']}...)")
        return res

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
        lang: str = "ru",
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

        # Atomically claim the order as paid FIRST to prevent double-crediting under concurrent retries
        first_time = self.store.mark_order_paid(order_id, "", provider_payment_id)
        if not first_time:
            return {"already_fulfilled": True}

        res = self.store.grant_or_topup_telegram_user(
            telegram_user_id=user_id,
            owner=owner,
            credits=pack["credits"],
            plan=pack["plan"],
        )
        self.store.set_order_key_prefix(order_id, res["key_prefix"])

        if res["is_new_key"]:
            key_text = (
                f"✅ <b>Оплата получена! Начислено +{pack['credits']} токенов.</b>\n\n"
                f"🔑 Ваш персональный API-ключ (сохраните его):\n"
                f"<code>{res['api_key']}</code>\n\n"
                f"🔌 Готовый конфиг для Antigravity / Claude / Cursor:\n"
                f"<pre>{self._mcp_snippet(res['api_key'])}</pre>"
                if lang == "ru"
                else f"✅ <b>Payment received! +{pack['credits']} tokens credited.</b>\n\n"
                f"🔑 Your API key (save it):\n<code>{res['api_key']}</code>\n\n"
                f"🔌 MCP config:\n<pre>{self._mcp_snippet(res['api_key'])}</pre>"
            )
        else:
            key_text = (
                f"✅ <b>Оплата получена! Баланс пополнен на +{pack['credits']} токенов.</b>\n\n"
                f"🔑 Ключ: <code>{res['key_prefix']}...</code>\n"
                f"🪙 Текущий баланс: <b>{res['credits']} токенов</b>"
                if lang == "ru"
                else f"✅ <b>Payment received! Balance topped up by +{pack['credits']} tokens.</b>\n\n"
                f"🔑 Key: <code>{res['key_prefix']}...</code>\n"
                f"🪙 Current balance: <b>{res['credits']} tokens</b>"
            )

        self._tg("sendMessage", {"chat_id": chat_id, "text": key_text, "parse_mode": "HTML"})
        self._notify_admin(
            f"💰 Новая оплата @mcp_youtube_bot ({provider})!\n"
            f"Покупатель: {owner} (id={user_id})\n"
            f"Пакет: {pack['title_ru']} ({amount_str})\n"
            f"Ключ: {res['key_prefix']}... | Баланс: {res['credits']}"
        )
        return res

    def handle_update(self, update: dict[str, Any]) -> None:
        pre = update.get("pre_checkout_query")
        if pre:
            self._tg("answerPreCheckoutQuery", {"pre_checkout_query_id": pre["id"], "ok": True})
            return

        msg = update.get("message")
        if msg:
            chat_id = msg["chat"]["id"]
            user = msg.get("from", {})
            user_id = int(user.get("id", chat_id))
            username = str(user.get("username", ""))
            lang = self._lang(user_id, user)

            sp = msg.get("successful_payment")
            if sp:
                payload_raw = str(sp.get("invoice_payload", ""))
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
                        lang=lang,
                    )
                return

            if msg.get("document"):
                self._handle_token_json_upload(chat_id, user_id, msg["document"], lang)
                return

            text = str(msg.get("text", "")).strip()
            if text.startswith("/balance"):
                self._send_balance(chat_id, user_id, lang)
            elif text.startswith("/config"):
                lbl = "🔌 Конфиг MCP (подставьте ваш ключ):" if lang == "ru" else "🔌 MCP Config (paste your key):"
                self._tg(
                    "sendMessage",
                    {"chat_id": chat_id, "text": f"{lbl}\n<pre>{self._mcp_snippet('ymcp_live_YOUR_KEY')}</pre>", "parse_mode": "HTML"},
                )
            else:
                self._send_welcome(chat_id, user_id, lang)
            return

        cb = update.get("callback_query")
        if cb:
            cb_id = cb["id"]
            data = str(cb.get("data", ""))
            chat_id = cb["message"]["chat"]["id"]
            user = cb.get("from", {})
            user_id = int(user.get("id", chat_id))
            username = str(user.get("username", ""))
            lang = self._lang(user_id, user)
            self._tg("answerCallbackQuery", {"callback_query_id": cb_id})

            if data.startswith("lang:"):
                new_lang = data.split(":", 1)[1]
                self._user_lang[user_id] = "en" if new_lang == "en" else "ru"
                self._send_welcome(chat_id, user_id, self._user_lang[user_id])
            elif data == "trial":
                self._claim_free_trial(chat_id, user_id, username, lang)
            elif data == "balance":
                self._send_balance(chat_id, user_id, lang)
            elif data == "connect_yt":
                self._send_connect_youtube_help(chat_id, user_id, lang)
            elif data == "config":
                lbl = "🔌 Конфиг MCP:" if lang == "ru" else "🔌 MCP Config:"
                self._tg(
                    "sendMessage",
                    {"chat_id": chat_id, "text": f"{lbl}\n<pre>{self._mcp_snippet('ymcp_live_YOUR_KEY')}</pre>", "parse_mode": "HTML"},
                )
            elif data == "x402":
                self._tg(
                    "sendMessage",
                    {
                        "chat_id": chat_id,
                        "text": (
                            "💎 <b>x402 USDC Pay-Per-Call (Base)</b>\n\n"
                            f"• MCP Endpoint: <code>{self.settings.mcp_public_url}</code>\n"
                            f"• Network: <code>{self.settings.x402_network}</code>\n"
                            f"• Upload video: <b>${self.settings.x402_price_usdc_upload:.2f} USDC</b>\n"
                            f"• Actions/analytics: <b>${self.settings.x402_price_usdc_action:.2f} USDC</b>\n"
                            f"• PayTo: <code>{self.settings.x402_wallet}</code>"
                        ),
                        "parse_mode": "HTML",
                    },
                )
            elif data.startswith("stars:"):
                pack_id = data.split(":", 1)[1]
                if pack_id in TOKEN_PACKS:
                    pack = TOKEN_PACKS[pack_id]
                    order_id = f"st_{uuid.uuid4().hex[:10]}"
                    title = f"YouTube MCP — {pack['short_ru']}" if lang == "ru" else f"YouTube MCP — {pack['short_en']}"
                    desc = (
                        f"{pack['title_ru']}. Мгновенное начисление на API-ключ."
                        if lang == "ru"
                        else f"{pack['title_en']}. Instant credit to your API key."
                    )
                    self._tg(
                        "sendInvoice",
                        {
                            "chat_id": chat_id,
                            "title": title,
                            "description": desc,
                            "payload": f"stars:{pack_id}:{order_id}",
                            "provider_token": "",
                            "currency": "XTR",
                            "prices": [{"label": title, "amount": int(pack["stars"])}],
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
                            "text": f"💳 <b>{pack['title_ru']} — {pack['rub']} ₽</b>\n\nОплатите по ссылке и нажмите «Проверить оплату»:",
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
                if not order or str(order.get("telegram_user_id", "")) != str(user_id):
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
                        lang=lang,
                    )
                else:
                    self._tg(
                        "sendMessage",
                        {"chat_id": chat_id, "text": "⏳ Оплата пока не подтверждена. Попробуйте нажать ещё раз через пару секунд."},
                    )

    def run_forever(self) -> None:
        print("[BILLING_BOT] @mcp_youtube_bot started (Telegram Stars + YooKassa + Trial + RU/EN)...", flush=True)
        offset = 0
        while True:
            try:
                resp = self._tg("getUpdates", {"offset": offset, "timeout": 15}, timeout=25)
                for upd in resp.get("result", []):
                    offset = int(upd["update_id"]) + 1
                    try:
                        self.handle_update(upd)
                    except Exception as inner_exc:
                        print(f"[BILLING_BOT_UPDATE_ERR] {self._redact(str(inner_exc))}", flush=True)
            except Exception as exc:
                print(f"[BILLING_BOT_POLL_ERR] {self._redact(str(exc))}", flush=True)
                self.sess = self._new_session()
                time.sleep(3)
