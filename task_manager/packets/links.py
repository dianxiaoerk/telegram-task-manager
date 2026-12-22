"""Parse allowlisted Telegram bot and Mini App links without resolving entities."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


_WEB_TARGET = re.compile(
    r"https://(?:t\.me|telegram\.me|telegram\.dog)/([^/]+)(?:/([^/]+))?", re.IGNORECASE
)
_USERNAME = re.compile(r"[a-z][a-z0-9_]{3,30}[a-z0-9]")
_SHORT_NAME = re.compile(r"[A-Za-z0-9_]{3,30}")
_START = re.compile(r"[A-Za-z0-9_-]{1,64}")
_START_APP = re.compile(r"[A-Za-z0-9_-]{0,512}")

# These t.me paths describe other actions, even when the second segment
# looks like an app short name. Check tg://resolve before rewriting it, too.
_RESERVED_PATHS = {
    "addemoji", "addlist", "addstickers", "addtheme", "bg", "boost", "c",
    "confirmphone", "contact", "giftcode", "invoice", "iv", "joinchat",
    "login", "m", "msg", "msg_url", "nft", "proxy", "s", "setlanguage",
    "settings", "share", "socks", "telegrampassport", "web",
}


@dataclass(frozen=True)
class TelegramLink:
    kind: Literal["start", "mini_app"]
    username: str
    parameter: str
    short_name: str
    url: str


def parse_telegram_link(url: str) -> TelegramLink | None:
    """Validate the raw link syntax. The caller must verify the bot identity."""
    if not isinstance(url, str) or not url.isascii() or not url.isprintable():
        return None

    # No allowed component needs percent decoding or '+' substitution.
    target, separator, query = url.partition("?")
    if separator and not query:
        return None
    params = {}
    if query:
        # At most domain, appname, startapp and mode can occur together.
        for field in query.split("&", 4):
            key, equals, value = field.partition("=")
            if key in params or (not equals and key != "startapp"):
                return None
            params[key] = value

    if target.lower() == "tg://resolve":
        username = params.pop("domain", "")
        short_name = params.pop("appname", None)
    else:
        match = _WEB_TARGET.fullmatch(target)
        if not match:
            return None
        username, short_name = match.groups()

    username = username.lower()
    if not _USERNAME.fullmatch(username) or username in _RESERVED_PATHS:
        return None
    base = f"https://t.me/{username}"
    if "start" in params:
        token = params["start"]
        if short_name is not None or len(params) != 1 or not _START.fullmatch(token):
            return None
        return TelegramLink("start", username, token, "", f"{base}?start={token}")

    if params.keys() - {"startapp", "mode"}:
        return None
    if short_name is not None:
        if not _SHORT_NAME.fullmatch(short_name) or short_name.isdigit():
            return None
        base += f"/{short_name}"
    elif "startapp" not in params:
        return None

    token = params.get("startapp", "")
    if not _START_APP.fullmatch(token):
        return None
    fields = []
    if token:
        fields.append(f"startapp={token}")
    elif not short_name:
        fields.append("startapp")
    if "mode" in params:
        if params["mode"] not in ("compact", "fullscreen"):
            return None
        fields.append(f"mode={params['mode']}")
    if fields:
        base += "?" + "&".join(fields)
    return TelegramLink("mini_app", username, token, short_name or "", base)
