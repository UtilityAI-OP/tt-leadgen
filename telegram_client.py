"""
Telegram client — sends real notifications via the Telegram Bot API.

Requires TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env. To get these:
1. Message @BotFather on Telegram, send /newbot, follow the prompts —
   it gives you a bot token.
2. Message your new bot once (anything), then visit
   https://api.telegram.org/bot<TOKEN>/getUpdates in a browser — your
   chat_id is in the JSON response under message.chat.id.
"""
import requests
from typing import Dict

import settings


class TelegramClient:
    def __init__(self):
        self.bot_token = settings.TELEGRAM_BOT_TOKEN
        self.chat_id = settings.TELEGRAM_CHAT_ID

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def send_listing_alert(self, listing: Dict, score: int) -> bool:
        """Send a Telegram message for a scored listing, including its
        Facebook Marketplace URL. Returns True if sent, False if the
        client isn't configured or the request failed (never raises —
        a Telegram hiccup shouldn't crash a scan)."""
        if not self.is_configured:
            print("   ⚠️ Telegram not configured (missing TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID in .env) — skipping.")
            return False

        title = listing.get("title", "Listing")
        price = listing.get("price", 0) or 0
        url = listing.get("url", "")
        valuation = (listing.get("valuation") or {}).get("value")

        lines = [
            f"🚜 {title}",
            f"💰 ${price:,.0f}",
        ]
        if valuation:
            lines.append(f"📊 IronValue est: ${valuation:,.0f}")
        lines.append(f"⭐ Score: {score}/100")
        if url:
            lines.append(url)
        text = "\n".join(lines)

        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{self.bot_token}/sendMessage",
                json={
                    "chat_id": self.chat_id,
                    "text": text,
                    "disable_web_page_preview": False,
                },
                timeout=10,
            )
            resp.raise_for_status()
            return True
        except Exception as exc:
            print(f"   ⚠️ Telegram send failed: {exc}")
            return False
