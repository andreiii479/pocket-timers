"""Send an alert to one Telegram chat. Optional: needs two variables set."""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

TOKEN_VARIABLE = "POCKET_TIMERS_TELEGRAM_TOKEN"
CHAT_VARIABLE = "POCKET_TIMERS_TELEGRAM_CHAT_ID"
SECRET_VARIABLES = (TOKEN_VARIABLE, CHAT_VARIABLE)
MAX_TEXT = 4096                     # Telegram refuses longer messages


class Telegram:
    def __init__(self, token: str, chat_id: str,
                 api: str = "https://api.telegram.org", timeout: float = 10):
        self.token, self.chat_id = token, chat_id
        self.api, self.timeout = api, timeout

    @classmethod
    def from_env(cls) -> Telegram | None:
        token = os.environ.get(TOKEN_VARIABLE, "").strip()
        chat_id = os.environ.get(CHAT_VARIABLE, "").strip()
        return cls(token, chat_id) if token and chat_id else None

    def send(self, title: str, body: str) -> bool:
        """True if Telegram accepted the message. Never raises."""
        text = f"{title}\n{body}"
        if len(text) > MAX_TEXT:
            text = text[:MAX_TEXT - 1] + "…"
        request = urllib.request.Request(
            f"{self.api}/bot{self.token}/sendMessage",
            data=json.dumps({"chat_id": self.chat_id, "text": text}).encode(),
            headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as reply:
                return bool(json.load(reply).get("ok"))
        except Exception as e:      # an alert must never stop the scheduler
            log.warning("alert not sent: %s", self._hide(_reason(e)))
            return False

    def _hide(self, text: str) -> str:
        """The token is part of the URL, and some errors quote the URL."""
        return text.replace(self.token, "***")


def _reason(error: Exception) -> str:
    if isinstance(error, urllib.error.HTTPError):
        try:
            return f"HTTP {error.code}: {json.load(error)['description']}"
        except Exception:           # not Telegram's usual JSON answer
            return f"HTTP {error.code}"
    return f"{type(error).__name__}: {error}"
