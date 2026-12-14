# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: publisher/targets.py
import asyncio
import base64
import hashlib
import hmac
import html as _html
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from session import manager as sessions

KINDS = {
    "telegram": "Telegram",
    "discord": "Discord",
    "bale": "Bale",
    "eitaa": "Eitaa",
    "x": "X (Twitter)",
    "slack": "Slack",
    "mastodon": "Mastodon",
    "bluesky": "Bluesky",
    "facebook": "Facebook Page",
    "linkedin": "LinkedIn",
    "reddit": "Reddit",
    "whatsapp": "WhatsApp",
    "instagram": "Instagram",
    "threads": "Threads",
    "pinterest": "Pinterest",
    "tumblr": "Tumblr",
    "vk": "VK",
    "wordpress": "WordPress",
    "matrix": "Matrix",
    "mattermost": "Mattermost",
    "webhook": "Webhook",
}
LIMITS = {"telegram": 1024, "discord": 2000, "bale": 1024, "eitaa": 1024, "x": 280, "slack": 3000,
          "mastodon": 500, "bluesky": 300, "facebook": 5000, "linkedin": 3000,
          "reddit": 300, "whatsapp": 1024, "instagram": 2200,
          "threads": 500, "pinterest": 500, "tumblr": 4000, "vk": 4000, "wordpress": 5000, "matrix": 4000, "mattermost": 4000, "webhook": 4000}
TIMEOUT = httpx.Timeout(40.0, connect=15.0)

_DISCORD_RE = re.compile(r"^https://(?:(?:canary|ptb)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/(\d{5,25})/([A-Za-z0-9_\-]{20,120})/?$")
_BALE_TOKEN_RE = re.compile(r"^\d{3,}:[A-Za-z0-9_\-]{10,}$")
_BALE_CHAT_RE = re.compile(r"^(?:@[A-Za-z][A-Za-z0-9_]{3,}|-?\d{3,})$")
_EITAA_TOKEN_RE = re.compile(r"^[A-Za-z0-9:_\-\.]{10,120}$")
_EITAA_CHAT_RE = re.compile(r"^@?[A-Za-z0-9_]{2,64}$")
_SLACK_TOKEN_RE = re.compile(r"^xox[bp]-[A-Za-z0-9\-]{10,}$")
_SLACK_CHANNEL_RE = re.compile(r"^[CGD][A-Z0-9]{8,}$")
_X_KEY_RE = re.compile(r"^[A-Za-z0-9_\-]{8,120}$")
_MASTODON_HOST_RE = re.compile(r"^(?:https?://)?([A-Za-z0-9](?:[A-Za-z0-9\-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,62}[A-Za-z0-9])?)+)(?::\d{2,5})?/?$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-\.~+/=]{8,2000}$")
_BSKY_HANDLE_RE = re.compile(r"^@?([A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)+)$")
_BSKY_PASS_RE = re.compile(r"^[A-Za-z0-9\-]{16,40}$")
_FB_PAGE_RE = re.compile(r"^\d{5,25}$")
_REDDIT_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{10,40}$")
_REDDIT_USER_RE = re.compile(r"^(?:u/)?([A-Za-z0-9_\-]{3,20})$")
_REDDIT_SUB_RE = re.compile(r"^(?:/?r/)?([A-Za-z0-9_]{2,21})$")
_WA_ID_RE = re.compile(r"^\d{8,20}$")
_WA_TO_RE = re.compile(r"^\+?(\d{8,15})$")
_IG_ID_RE = re.compile(r"^\d{8,25}$")
_HOST_KEY_RE = re.compile(r"^[A-Za-z0-9]{16,64}$")
_HOSTPORT_RE = re.compile(r"^(?:https?://)?([A-Za-z0-9](?:[A-Za-z0-9\-]{0,62}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,62}[A-Za-z0-9])?)+(?::\d{2,5})?)/?$")
_MATRIX_ROOM_RE = re.compile(r"^![A-Za-z0-9._=\-/+]{3,100}:[A-Za-z0-9.\-]+(?::\d{2,5})?$")
_MM_CHANNEL_RE = re.compile(r"^[a-z0-9]{26}$")
_URL_RE = re.compile(r"^https?://[^\s]{4,1900}$")
_PIN_BOARD_RE = re.compile(r"^\d{5,25}$")
_TUMBLR_BLOG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\-\.]{1,100}$")
_VK_GROUP_RE = re.compile(r"^-?(\d{3,15})$")
_WP_SITE_RE = re.compile(r"^(?:https?://)?([A-Za-z0-9\-\.]+(?::\d{2,5})?(?:/[A-Za-z0-9._~\-/]*)?)$")
_WP_PASS_RE = re.compile(r"^[A-Za-z0-9]{16,64}$")
_LI_URN_RE = re.compile(r"^(?:urn:li:(?:person|organization):[A-Za-z0-9_\-]{3,40}|\d{3,20})$")


class TargetError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def kind(dest: dict) -> str:
    k = str(dest.get("type") or "telegram").lower()
    return k if k in KINDS else "telegram"


_MANUAL_HOOK = None


def set_manual_hook(fn) -> None:
    global _MANUAL_HOOK
    _MANUAL_HOOK = fn


def is_manual(dest: dict) -> bool:
    return str(dest.get("type") or "").lower() == "x" and dest.get("mode") == "manual"


def has_x_keys(dest: dict) -> bool:
    return all(dest.get(f) for f in ("consumer_key", "consumer_secret", "access_token", "access_secret"))


def x_intent_url(text: str) -> str:
    text = fit(text, LIMITS["x"])
    while True:
        url = "https://x.com/intent/post?text=" + quote(text, safe="")
        if len(url) <= 1900 or len(text) <= 20:
            return url
        text = text[:-10].rstrip()


def kind_label(k: str) -> str:
    return KINDS.get(k, k)


def mask(value: str) -> str:
    value = str(value or "")
    return "…" + value[-4:] if len(value) >= 8 else ("set" if value else "")


def label(dest: dict) -> str:
    k = kind(dest)
    if k == "telegram":
        return sessions.target_label(dest)
    if k == "discord":
        return f"Discord · {dest.get('name') or mask(dest.get('token'))}"
    if k == "bale":
        return f"Bale · {dest.get('chat')}"
    if k == "eitaa":
        return f"Eitaa · {dest.get('chat')}"
    if k == "x":
        who = '@' + dest['name'] if dest.get('name') else mask(dest.get('access_token'))
        if is_manual(dest):
            return "X · manual" + (f" · {who}" if who else "")
        return f"X · {who}"
    if k == "mastodon":
        return f"Mastodon · {dest.get('name') or ''}@{dest.get('host')}".replace("· @", "· ")
    if k == "bluesky":
        return f"Bluesky · @{dest.get('handle')}"
    if k == "facebook":
        return f"Facebook · {dest.get('name') or dest.get('page')}"
    if k == "linkedin":
        return f"LinkedIn · {dest.get('name') or dest.get('author')}"
    if k == "reddit":
        return f"Reddit · r/{dest.get('subreddit')} · u/{dest.get('username')}"
    if k == "whatsapp":
        return f"WhatsApp · +{dest.get('to')}"
    if k == "instagram":
        return f"Instagram · {'@' + dest['name'] if dest.get('name') else dest.get('ig')}"
    if k == "threads":
        return f"Threads · {'@' + dest['name'] if dest.get('name') else dest.get('user')}"
    if k == "pinterest":
        return f"Pinterest · {dest.get('name') or ''} board {dest.get('board')}".replace("·  ", "· ")
    if k == "tumblr":
        return f"Tumblr · {dest.get('blog')}"
    if k == "vk":
        return f"VK · {dest.get('name') or 'club' + str(dest.get('group'))}"
    if k == "wordpress":
        return f"WordPress · {dest.get('site')}"
    if k == "matrix":
        return f"Matrix · {dest.get('room')}"
    if k == "mattermost":
        return f"Mattermost · {dest.get('name') or dest.get('channel')} @ {dest.get('host')}"
    if k == "webhook":
        return f"Webhook · {urlsplit(dest.get('url') or '').netloc}"
    return f"Slack · {dest.get('name') or ''} {dest.get('channel')}".replace("  ", " ")


def identity(dest: dict) -> tuple:
    k = kind(dest)
    if k == "telegram":
        return (k, dest.get("peer"), dest.get("topic") or None)
    if k == "discord":
        return (k, dest.get("hook"), dest.get("token"))
    if k == "bale":
        return (k, dest.get("token"), str(dest.get("chat")))
    if k == "eitaa":
        return (k, dest.get("token"), str(dest.get("chat")))
    if k == "x":
        return (k, dest.get("access_token") or "manual")
    if k == "mastodon":
        return (k, dest.get("host"), dest.get("token"))
    if k == "bluesky":
        return (k, str(dest.get("handle")).lower())
    if k == "facebook":
        return (k, str(dest.get("page")))
    if k == "linkedin":
        return (k, dest.get("author"))
    if k == "reddit":
        return (k, str(dest.get("username")).lower(), str(dest.get("subreddit")).lower())
    if k == "whatsapp":
        return (k, dest.get("phone_id"), dest.get("to"))
    if k == "instagram":
        return (k, dest.get("ig"))
    if k == "threads":
        return (k, dest.get("user"))
    if k == "pinterest":
        return (k, dest.get("token"), dest.get("board"))
    if k == "tumblr":
        return (k, str(dest.get("blog")).lower(), dest.get("access_token"))
    if k == "vk":
        return (k, dest.get("group"))
    if k == "wordpress":
        return (k, str(dest.get("site")).lower(), str(dest.get("user")).lower())
    if k == "matrix":
        return (k, dest.get("host"), dest.get("room"))
    if k == "mattermost":
        return (k, dest.get("host"), dest.get("channel"))
    if k == "webhook":
        return (k, dest.get("url"))
    return (k, dest.get("token"), dest.get("channel"))


def fit(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    body, _, last = text.rpartition("\n")
    if body and last.startswith("#") and len(last) < limit // 2:
        room = limit - len(last) - 2
        return body[:room].rstrip() + "…\n" + last
    return text[:limit - 1].rstrip() + "…"


def _split(text: str) -> list[str]:
    return [p for p in re.split(r"[\s,;]+", (text or "").strip()) if p]


def parse(k: str, text: str) -> dict:
    parts = _split(text)
    if k == "discord":
        if len(parts) < 1:
            raise TargetError("Send the webhook address.")
        m = _DISCORD_RE.match(parts[0])
        if not m:
            raise TargetError("That is not a Discord webhook address.")
        return {"type": k, "hook": m.group(1), "token": m.group(2)}
    if k == "bale":
        if len(parts) != 2:
            raise TargetError("Send two values: the bot token and the chat.")
        if not _BALE_TOKEN_RE.match(parts[0]):
            raise TargetError("The bot token looks wrong. It is like 123456:ABC-xyz...")
        if not _BALE_CHAT_RE.match(parts[1]):
            raise TargetError("The chat must be @channel or a numeric id.")
        return {"type": k, "token": parts[0], "chat": parts[1]}
    if k == "eitaa":
        if len(parts) != 2:
            raise TargetError("Send two values: the Eitaayar token and the channel.")
        if not _EITAA_TOKEN_RE.match(parts[0]):
            raise TargetError("The token looks wrong. Copy it from eitaayar.ir.")
        chat = parts[1].lstrip("@")
        if not _EITAA_CHAT_RE.match(chat):
            raise TargetError("The channel must be its id or username.")
        return {"type": k, "token": parts[0], "chat": chat}
    if k == "x":
        if len(parts) != 4:
            raise TargetError("Send four values: Consumer Key, Consumer Key Secret, Access Token, Access Token Secret.")
        if not all(_X_KEY_RE.match(p) for p in parts):
            raise TargetError("One of the four keys has a character that is not allowed.")
        return {"type": k, "consumer_key": parts[0], "consumer_secret": parts[1], "access_token": parts[2], "access_secret": parts[3]}
    if k == "slack":
        if len(parts) != 2:
            raise TargetError("Send two values: the bot token and the channel id.")
        if not _SLACK_TOKEN_RE.match(parts[0]):
            raise TargetError("The token must start with xoxb-")
        if not _SLACK_CHANNEL_RE.match(parts[1]):
            raise TargetError("Use the channel id (like C0123ABCDEF), not its name.")
        return {"type": k, "token": parts[0], "channel": parts[1]}
    if k == "mastodon":
        if len(parts) != 2:
            raise TargetError("Send two values: the instance address and the access token.")
        m = _MASTODON_HOST_RE.match(parts[0])
        if not m:
            raise TargetError("The instance must look like mastodon.social")
        if not _TOKEN_RE.match(parts[1]):
            raise TargetError("The access token looks wrong.")
        return {"type": k, "host": m.group(1).lower(), "token": parts[1]}
    if k == "bluesky":
        if len(parts) != 2:
            raise TargetError("Send two values: your handle and an app password.")
        m = _BSKY_HANDLE_RE.match(parts[0])
        if not m:
            raise TargetError("The handle must look like name.bsky.social")
        if not _BSKY_PASS_RE.match(parts[1]):
            raise TargetError("Use an app password (like abcd-efgh-ijkl-mnop), not your main password.")
        return {"type": k, "handle": m.group(1).lower(), "password": parts[1]}
    if k == "facebook":
        if len(parts) != 2:
            raise TargetError("Send two values: the Page id and the Page access token.")
        if not _FB_PAGE_RE.match(parts[0]):
            raise TargetError("The Page id must be a number.")
        if not _TOKEN_RE.match(parts[1]):
            raise TargetError("The Page access token looks wrong.")
        return {"type": k, "page": parts[0], "token": parts[1]}
    if k == "linkedin":
        if len(parts) != 2:
            raise TargetError("Send two values: the access token and the author.")
        if not _TOKEN_RE.match(parts[0]):
            raise TargetError("The access token looks wrong.")
        if not _LI_URN_RE.match(parts[1]):
            raise TargetError("The author is urn:li:person:ID or urn:li:organization:ID (a bare number means a company page).")
        author = parts[1] if parts[1].startswith("urn:") else f"urn:li:organization:{parts[1]}"
        return {"type": k, "token": parts[0], "author": author}
    if k == "reddit":
        if len(parts) != 5:
            raise TargetError("Send five values: client id, client secret, username, password, subreddit.")
        if not (_REDDIT_ID_RE.match(parts[0]) and _REDDIT_ID_RE.match(parts[1])):
            raise TargetError("The client id or secret looks wrong (from reddit.com/prefs/apps, type script).")
        mu = _REDDIT_USER_RE.match(parts[2])
        if not mu:
            raise TargetError("The username looks wrong.")
        ms = _REDDIT_SUB_RE.match(parts[4])
        if not ms:
            raise TargetError("The subreddit must look like r/name.")
        return {"type": k, "client_id": parts[0], "client_secret": parts[1], "username": mu.group(1), "password": parts[3], "subreddit": ms.group(1)}
    if k == "whatsapp":
        if len(parts) != 3:
            raise TargetError("Send three values: phone number id, access token, recipient number.")
        if not _WA_ID_RE.match(parts[0]):
            raise TargetError("The phone number id must be a number (not the phone number itself).")
        if not _TOKEN_RE.match(parts[1]):
            raise TargetError("The access token looks wrong.")
        mt = _WA_TO_RE.match(parts[2])
        if not mt:
            raise TargetError("The recipient must be digits with the country code, like 491701234567.")
        return {"type": k, "phone_id": parts[0], "token": parts[1], "to": mt.group(1)}
    if k == "instagram":
        if len(parts) != 3:
            raise TargetError("Send three values: Instagram account id, access token, imgbb API key.")
        if not _IG_ID_RE.match(parts[0]):
            raise TargetError("The Instagram account id must be a number.")
        if not _TOKEN_RE.match(parts[1]):
            raise TargetError("The access token looks wrong.")
        if not _HOST_KEY_RE.match(parts[2]):
            raise TargetError("The imgbb API key looks wrong (32 letters and digits from api.imgbb.com).")
        return {"type": k, "ig": parts[0], "token": parts[1], "host_key": parts[2]}
    if k == "threads":
        if len(parts) != 3:
            raise TargetError("Send three values: Threads user id, access token, imgbb API key.")
        if not _IG_ID_RE.match(parts[0]):
            raise TargetError("The Threads user id must be a number.")
        if not _TOKEN_RE.match(parts[1]):
            raise TargetError("The access token looks wrong.")
        if not _HOST_KEY_RE.match(parts[2]):
            raise TargetError("The imgbb API key looks wrong (32 letters and digits from api.imgbb.com).")
        return {"type": k, "user": parts[0], "token": parts[1], "host_key": parts[2]}
    if k == "pinterest":
        if len(parts) != 2:
            raise TargetError("Send two values: the access token and the board id.")
        if not _TOKEN_RE.match(parts[0]):
            raise TargetError("The access token looks wrong.")
        if not _PIN_BOARD_RE.match(parts[1]):
            raise TargetError("The board id must be a number.")
        return {"type": k, "token": parts[0], "board": parts[1]}
    if k == "tumblr":
        if len(parts) != 5:
            raise TargetError("Send five values: blog name, consumer key, consumer secret, token, token secret.")
        blog = parts[0].lower().replace("https://", "").replace("http://", "").strip("/")
        if not _TUMBLR_BLOG_RE.match(blog):
            raise TargetError("The blog must look like myblog or myblog.tumblr.com")
        if not all(_X_KEY_RE.match(p) for p in parts[1:]):
            raise TargetError("One of the four keys has a character that is not allowed.")
        return {"type": k, "blog": blog, "consumer_key": parts[1], "consumer_secret": parts[2], "access_token": parts[3], "access_secret": parts[4]}
    if k == "vk":
        if len(parts) != 2:
            raise TargetError("Send two values: the access token and the community id.")
        if not _TOKEN_RE.match(parts[0]):
            raise TargetError("The access token looks wrong.")
        mg = _VK_GROUP_RE.match(parts[1])
        if not mg:
            raise TargetError("The community id must be a number (the id after club).")
        return {"type": k, "token": parts[0], "group": mg.group(1)}
    if k == "wordpress":
        if len(parts) < 3:
            raise TargetError("Send the site address, the username and the application password.")
        site = _WP_SITE_RE.match(parts[0])
        if not site:
            raise TargetError("The site must look like https://example.com")
        password = "".join(parts[2:])
        if not _WP_PASS_RE.match(password):
            raise TargetError("Use an application password (Users › Profile › Application Passwords), not the login password.")
        host = site.group(1).rstrip("/").lower()
        return {"type": k, "site": ("http://" if parts[0].startswith("http://") else "https://") + host,
                "user": parts[1], "password": password}
    if k == "matrix":
        if len(parts) != 3:
            raise TargetError("Send three values: homeserver, access token, room id.")
        mh = _HOSTPORT_RE.match(parts[0])
        if not mh:
            raise TargetError("The homeserver must look like matrix.org")
        if not _TOKEN_RE.match(parts[1]):
            raise TargetError("The access token looks wrong.")
        if not _MATRIX_ROOM_RE.match(parts[2]):
            raise TargetError("The room must be its internal id like !abc123:matrix.org (not the #alias).")
        return {"type": k, "host": mh.group(1).lower(), "token": parts[1], "room": parts[2]}
    if k == "mattermost":
        if len(parts) != 3:
            raise TargetError("Send three values: server address, bot access token, channel id.")
        mh = _HOSTPORT_RE.match(parts[0])
        if not mh:
            raise TargetError("The server must look like chat.example.com")
        if not _TOKEN_RE.match(parts[1]):
            raise TargetError("The bot token looks wrong.")
        if not _MM_CHANNEL_RE.match(parts[2]):
            raise TargetError("The channel id must be the 26-character id (channel menu › View Info).")
        return {"type": k, "host": mh.group(1).lower(), "token": parts[1], "channel": parts[2]}
    if k == "webhook":
        if len(parts) not in (1, 2):
            raise TargetError("Send the webhook address, and optionally a secret token after it.")
        if not _URL_RE.match(parts[0]):
            raise TargetError("The address must start with https://")
        d = {"type": k, "url": parts[0]}
        if len(parts) == 2:
            d["secret"] = parts[1]
        return d
    raise TargetError("Unknown platform.")


def _short(text, n: int = 160) -> str:
    return " ".join(str(text or "").split())[:n]


def _json(r: httpx.Response):
    try:
        return r.json()
    except ValueError:
        return None


def _net(e: Exception) -> TargetError:
    return TargetError(f"network error ({type(e).__name__})")


def _read(photo: Path) -> bytes:
    try:
        return Path(photo).read_bytes()
    except OSError as e:
        raise TargetError(f"cannot read the screenshot ({type(e).__name__})") from e


def _discord_url(dest: dict) -> str:
    return f"https://discord.com/api/webhooks/{dest['hook']}/{dest['token']}"


async def _discord_send(dest: dict, text: str, photo: Path | None) -> None:
    payload = {"content": fit(text, LIMITS["discord"]), "allowed_mentions": {"parse": []}}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                r = await c.post(_discord_url(dest), params={"wait": "true"}, data={"payload_json": json.dumps(payload)},
                                 files={"files[0]": ("chart.png", _read(photo), "image/png")})
            else:
                r = await c.post(_discord_url(dest), params={"wait": "true"}, json=payload)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code in (200, 204):
        return
    body = _json(r) or {}
    if r.status_code == 429:
        raise TargetError(f"rate limited, retry after {body.get('retry_after', '?')} s", 429)
    if r.status_code in (401, 404):
        raise TargetError("the webhook was deleted or is wrong", r.status_code)
    raise TargetError(f"HTTP {r.status_code}: {_short(body.get('message') or r.text)}", r.status_code)


async def _discord_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(_discord_url(dest))
    except httpx.HTTPError as e:
        raise _net(e) from e
    body = _json(r) or {}
    if r.status_code != 200:
        raise TargetError("the webhook was deleted or is wrong" if r.status_code in (401, 404) else f"HTTP {r.status_code}: {_short(body.get('message') or r.text)}", r.status_code)
    return {"name": str(body.get("name") or "")[:40], "info": f"webhook <code>{_short(body.get('name'), 40)}</code> · channel <code>{body.get('channel_id', '-')}</code>"}


def _bale_url(dest: dict, method: str) -> str:
    return f"https://tapi.bale.ai/bot{dest['token']}/{method}"


def _bale_chat(dest: dict):
    chat = str(dest["chat"])
    return chat if chat.startswith("@") else int(chat)


async def _bale_send(dest: dict, text: str, photo: Path | None) -> None:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                r = await c.post(_bale_url(dest, "sendPhoto"), data={"chat_id": str(_bale_chat(dest)), "caption": fit(text, LIMITS["bale"])},
                                 files={"photo": ("chart.png", _read(photo), "image/png")})
            else:
                r = await c.post(_bale_url(dest, "sendMessage"), json={"chat_id": _bale_chat(dest), "text": text[:4096]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    body = _json(r) or {}
    if r.status_code == 200 and body.get("ok", True) is not False:
        return
    raise TargetError(f"HTTP {r.status_code}: {_short(body.get('description') or r.text)}", r.status_code)


async def _bale_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(_bale_url(dest, "getMe"))
    except httpx.HTTPError as e:
        raise _net(e) from e
    body = _json(r) or {}
    if r.status_code != 200 or body.get("ok") is False:
        raise TargetError("the bot token is wrong" if r.status_code in (401, 403, 404) else f"HTTP {r.status_code}: {_short(body.get('description') or r.text)}", r.status_code)
    res = body.get("result") or {}
    return {"name": "", "info": f"bot <code>{_short(res.get('username') or res.get('first_name'), 40)}</code>"}


async def _eitaa_send(dest: dict, text: str, photo: Path | None) -> None:
    base = f"https://eitaayar.ir/api/{dest['token']}"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                r = await c.post(base + "/sendFile", data={"chat_id": str(dest["chat"]), "caption": fit(text, LIMITS["eitaa"])},
                                 files={"file": ("chart.png", _read(photo), "image/png")})
            else:
                r = await c.post(base + "/sendMessage", data={"chat_id": str(dest["chat"]), "text": text[:4096]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    body = _json(r)
    if r.status_code >= 400:
        detail = body.get("message") or body.get("description") if isinstance(body, dict) else r.text
        raise TargetError(f"HTTP {r.status_code}: {_short(detail or r.text)}", r.status_code)
    if isinstance(body, dict) and (body.get("ok") is False or body.get("status") in ("error", "failed", False)):
        raise TargetError(_short(body.get("description") or body.get("message") or body.get("error") or "Eitaa refused the post"))


def _enc(v) -> str:
    return quote(str(v), safe="~")


def oauth1_header(method: str, url: str, dest: dict, params: dict | None = None, nonce: str = "", stamp: str = "") -> str:
    oauth = {
        "oauth_consumer_key": dest["consumer_key"],
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": stamp or str(int(time.time())),
        "oauth_token": dest["access_token"],
        "oauth_version": "1.0",
    }
    pairs = sorted((_enc(k), _enc(v)) for k, v in {**(params or {}), **oauth}.items())
    base = "&".join([method.upper(), _enc(url), _enc("&".join(f"{k}={v}" for k, v in pairs))])
    key = f"{_enc(dest['consumer_secret'])}&{_enc(dest['access_secret'])}"
    sig = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    oauth["oauth_signature"] = sig
    return "OAuth " + ", ".join(f'{_enc(k)}="{_enc(v)}"' for k, v in sorted(oauth.items()))


def _x_error(r: httpx.Response) -> TargetError:
    body = _json(r) or {}
    detail = ""
    if isinstance(body, dict):
        detail = body.get("detail") or body.get("title") or ""
        if not detail and body.get("errors"):
            first = body["errors"][0]
            detail = first.get("message") or first.get("detail") or "" if isinstance(first, dict) else str(first)
    if r.status_code == 401:
        return TargetError("X rejected the keys (401). Check all four keys and that the app has Read and write permission.", 401)
    if r.status_code == 429:
        return TargetError("X rate limit reached, try later", 429)
    return TargetError(f"HTTP {r.status_code}: {_short(detail or r.text)}", r.status_code)


async def _x_manual_send(dest: dict, text: str, photo: Path | None) -> None:
    if _MANUAL_HOOK is None:
        raise TargetError("manual X posting is not ready yet")
    await _MANUAL_HOOK(fit(text, LIMITS["x"]), photo, x_intent_url(text))


async def _x_send(dest: dict, text: str, photo: Path | None) -> None:
    if is_manual(dest):
        await _x_manual_send(dest, text, photo)
        return
    if not has_x_keys(dest):
        raise TargetError("X API keys are missing: switch this destination to Manual or add the four keys")
    tweet = {"text": fit(text, LIMITS["x"])}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                url = "https://api.x.com/2/media/upload"
                r = await c.post(url, headers={"Authorization": oauth1_header("POST", url, dest)},
                                 data={"media_category": "tweet_image"}, files={"media": ("chart.png", _read(photo), "image/png")})
                if r.status_code >= 400:
                    raise _x_error(r)
                media_id = str(((_json(r) or {}).get("data") or {}).get("id") or "")
                if not media_id:
                    raise TargetError("X did not return a media id")
                tweet["media"] = {"media_ids": [media_id]}
            url = "https://api.x.com/2/tweets"
            r = await c.post(url, headers={"Authorization": oauth1_header("POST", url, dest)}, json=tweet)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _x_error(r)


async def _x_check(dest: dict) -> dict:
    url = "https://api.x.com/2/users/me"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(url, headers={"Authorization": oauth1_header("GET", url, dest)})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _x_error(r)
    data = (_json(r) or {}).get("data") or {}
    name = str(data.get("username") or "")
    return {"name": name, "info": f"account <code>@{_short(name, 40)}</code>"}


def _slack_error(code: str) -> str:
    known = {
        "invalid_auth": "the token is wrong or revoked",
        "not_authed": "the token is missing",
        "account_inactive": "the token's account is inactive",
        "token_revoked": "the token was revoked",
        "missing_scope": "the app needs the files:write scope (and chat:write)",
        "channel_not_found": "channel not found: use the channel id",
        "not_in_channel": "the bot is not in that channel: invite it with /invite",
        "is_archived": "the channel is archived",
        "ratelimited": "Slack rate limit reached, try later",
    }
    return known.get(code, code or "unknown Slack error")


async def _slack_api(c: httpx.AsyncClient, method: str, token: str, **kw) -> dict:
    r = await c.post(f"https://slack.com/api/{method}", headers={"Authorization": f"Bearer {token}"}, **kw)
    body = _json(r) or {}
    if r.status_code >= 400 or not body.get("ok"):
        raise TargetError(_slack_error(str(body.get("error") or f"HTTP {r.status_code}")), r.status_code)
    return body


async def _slack_send(dest: dict, text: str, photo: Path | None) -> None:
    token, channel = dest["token"], dest["channel"]
    text = fit(text, LIMITS["slack"])
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is None:
                await _slack_api(c, "chat.postMessage", token, json={"channel": channel, "text": text})
                return
            data = _read(photo)
            up = await _slack_api(c, "files.getUploadURLExternal", token, data={"filename": "chart.png", "length": str(len(data))})
            put = await c.post(up["upload_url"], content=data, headers={"Content-Type": "application/octet-stream"})
            if put.status_code >= 400:
                raise TargetError(f"Slack upload HTTP {put.status_code}", put.status_code)
            await _slack_api(c, "files.completeUploadExternal", token,
                             json={"files": [{"id": up["file_id"], "title": "chart"}], "channel_id": channel, "initial_comment": text})
    except httpx.HTTPError as e:
        raise _net(e) from e


async def _slack_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            body = await _slack_api(c, "auth.test", dest["token"])
    except httpx.HTTPError as e:
        raise _net(e) from e
    name = str(body.get("team") or "")[:40]
    return {"name": name, "info": f"workspace <code>{_short(name, 40)}</code> · bot <code>{_short(body.get('user'), 40)}</code>"}


def _mastodon_url(dest: dict, path: str) -> str:
    return f"https://{dest['host']}{path}"


def _mastodon_headers(dest: dict) -> dict:
    return {"Authorization": f"Bearer {dest['token']}"}


def _mastodon_error(r: httpx.Response) -> TargetError:
    body = _json(r) or {}
    detail = body.get("error") if isinstance(body, dict) else ""
    if r.status_code in (401, 403):
        return TargetError("the instance rejected the token (needs write:media and write:statuses)", r.status_code)
    if r.status_code == 429:
        return TargetError("Mastodon rate limit reached, try later", 429)
    return TargetError(f"HTTP {r.status_code}: {_short(detail or r.text)}", r.status_code)


async def _mastodon_send(dest: dict, text: str, photo: Path | None) -> None:
    status = {"status": fit(text, LIMITS["mastodon"]), "visibility": "public"}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=_mastodon_headers(dest)) as c:
            if photo is not None:
                r = await c.post(_mastodon_url(dest, "/api/v2/media"), files={"file": ("chart.png", _read(photo), "image/png")})
                if r.status_code >= 400:
                    raise _mastodon_error(r)
                media_id = str((_json(r) or {}).get("id") or "")
                if not media_id:
                    raise TargetError("Mastodon did not return a media id")
                if r.status_code == 202:
                    for _ in range(10):
                        await asyncio.sleep(1.5)
                        g = await c.get(_mastodon_url(dest, f"/api/v1/media/{media_id}"))
                        if g.status_code == 200:
                            break
                status["media_ids"] = [media_id]
            r = await c.post(_mastodon_url(dest, "/api/v1/statuses"), json=status, headers={"Idempotency-Key": secrets.token_hex(16)})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _mastodon_error(r)


async def _mastodon_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=_mastodon_headers(dest)) as c:
            r = await c.get(_mastodon_url(dest, "/api/v1/accounts/verify_credentials"))
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _mastodon_error(r)
    name = str((_json(r) or {}).get("username") or "")[:40]
    return {"name": name, "info": f"account <code>@{_short(name, 40)}@{dest['host']}</code>"}


_BSKY_HOST = "https://bsky.social"


async def _bsky_login(c: httpx.AsyncClient, dest: dict) -> tuple[str, str, str]:
    r = await c.post(f"{_BSKY_HOST}/xrpc/com.atproto.server.createSession", json={"identifier": dest["handle"], "password": dest["password"]})
    body = _json(r) or {}
    if r.status_code in (400, 401):
        raise TargetError("Bluesky rejected the handle or app password", r.status_code)
    if r.status_code == 429:
        raise TargetError("Bluesky rate limit reached, try later", 429)
    if r.status_code >= 400 or not body.get("accessJwt"):
        raise TargetError(f"HTTP {r.status_code}: {_short(body.get('message') or r.text)}", r.status_code)
    return body["accessJwt"], body["did"], str(body.get("handle") or dest["handle"])


def _bsky_facets(text: str) -> list:
    facets = []
    raw = text.encode("utf-8")
    for m in re.finditer(r"(?<![\w#])#([^\W\d_][\w]*)", text):
        start = len(text[:m.start()].encode("utf-8"))
        end = start + len(m.group(0).encode("utf-8"))
        facets.append({"index": {"byteStart": start, "byteEnd": end}, "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": m.group(1)}]})
    for m in re.finditer(r"https?://[^\s]+", text):
        start = len(text[:m.start()].encode("utf-8"))
        end = start + len(m.group(0).encode("utf-8"))
        facets.append({"index": {"byteStart": start, "byteEnd": end}, "features": [{"$type": "app.bsky.richtext.facet#link", "uri": m.group(0)}]})
    return [f for f in facets if f["index"]["byteEnd"] <= len(raw)]


def _bsky_image(photo: Path) -> bytes:
    data = _read(photo)
    if len(data) <= 950_000:
        return data
    try:
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(data)).convert("RGB")
        for scale in (1.0, 0.8, 0.6, 0.45):
            w, h = int(img.width * scale), int(img.height * scale)
            buf = io.BytesIO()
            img.resize((w, h)).save(buf, "JPEG", quality=85, optimize=True)
            if buf.tell() <= 950_000:
                return buf.getvalue()
    except Exception as e:
        raise TargetError(f"cannot shrink the screenshot for Bluesky ({type(e).__name__})") from e
    raise TargetError("the screenshot is too large for Bluesky (limit about 1 MB)")


async def _bluesky_send(dest: dict, text: str, photo: Path | None) -> None:
    text = fit(text, LIMITS["bluesky"])
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            jwt, did, _ = await _bsky_login(c, dest)
            auth = {"Authorization": f"Bearer {jwt}"}
            record = {"$type": "app.bsky.feed.post", "text": text, "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()), "langs": ["en"]}
            facets = _bsky_facets(text)
            if facets:
                record["facets"] = facets
            if photo is not None:
                img = _bsky_image(photo)
                mime = "image/png" if img[:4] == b"\x89PNG" else "image/jpeg"
                r = await c.post(f"{_BSKY_HOST}/xrpc/com.atproto.repo.uploadBlob", headers={**auth, "Content-Type": mime}, content=img)
                if r.status_code >= 400:
                    raise TargetError(f"HTTP {r.status_code}: {_short((_json(r) or {}).get('message') or r.text)}", r.status_code)
                blob = (_json(r) or {}).get("blob")
                if not blob:
                    raise TargetError("Bluesky did not return the image blob")
                record["embed"] = {"$type": "app.bsky.embed.images", "images": [{"alt": "chart", "image": blob}]}
            r = await c.post(f"{_BSKY_HOST}/xrpc/com.atproto.repo.createRecord", headers=auth,
                             json={"repo": did, "collection": "app.bsky.feed.post", "record": record})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise TargetError(f"HTTP {r.status_code}: {_short((_json(r) or {}).get('message') or r.text)}", r.status_code)


async def _bluesky_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            _, did, handle = await _bsky_login(c, dest)
    except httpx.HTTPError as e:
        raise _net(e) from e
    return {"name": handle[:40], "info": f"account <code>@{_short(handle, 40)}</code> · <code>{_short(did, 40)}</code>"}


_FB_GRAPH = "https://graph.facebook.com/v21.0"


def _fb_error(r: httpx.Response) -> TargetError:
    body = _json(r) or {}
    err = body.get("error") if isinstance(body, dict) else None
    err = err if isinstance(err, dict) else {}
    code = err.get("code")
    msg = _short(err.get("message") or r.text)
    if code in (190, 102) or r.status_code == 401:
        return TargetError("Facebook rejected the Page token (expired or wrong)", r.status_code)
    if code in (200, 10, 283):
        return TargetError("the token lacks pages_manage_posts or the app is not allowed on this Page", r.status_code)
    if code in (4, 17, 32, 613):
        return TargetError("Facebook rate limit reached, try later", 429)
    return TargetError(f"HTTP {r.status_code}: {msg}", r.status_code)


async def _facebook_send(dest: dict, text: str, photo: Path | None) -> None:
    text = fit(text, LIMITS["facebook"])
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                r = await c.post(f"{_FB_GRAPH}/{dest['page']}/photos", data={"caption": text, "access_token": dest["token"], "published": "true"},
                                 files={"source": ("chart.png", _read(photo), "image/png")})
            else:
                r = await c.post(f"{_FB_GRAPH}/{dest['page']}/feed", data={"message": text, "access_token": dest["token"]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _fb_error(r)


async def _facebook_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{_FB_GRAPH}/{dest['page']}", params={"fields": "name,id", "access_token": dest["token"]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _fb_error(r)
    name = str((_json(r) or {}).get("name") or "")[:40]
    return {"name": name, "info": f"page <code>{_short(name, 40)}</code> · <code>{dest['page']}</code>"}


_LI_API = "https://api.linkedin.com"


def _li_headers(dest: dict, **extra) -> dict:
    return {"Authorization": f"Bearer {dest['token']}", "LinkedIn-Version": "202511", "X-Restli-Protocol-Version": "2.0.0", **extra}


def _li_error(r: httpx.Response) -> TargetError:
    body = _json(r) or {}
    msg = _short(body.get("message") or r.text) if isinstance(body, dict) else _short(r.text)
    if r.status_code == 401:
        return TargetError("LinkedIn rejected the token (expired or revoked)", 401)
    if r.status_code == 403:
        return TargetError("LinkedIn refused: the token needs w_member_social (person) or w_organization_social (company page)", 403)
    if r.status_code == 429:
        return TargetError("LinkedIn rate limit reached, try later", 429)
    return TargetError(f"HTTP {r.status_code}: {msg}", r.status_code)


def _li_commentary(text: str) -> str:
    return re.sub(r"([\\|{}@\[\]()<>#*_~])", r"\\\1", text)


async def _linkedin_send(dest: dict, text: str, photo: Path | None) -> None:
    text = fit(text, LIMITS["linkedin"])
    post = {
        "author": dest["author"],
        "commentary": _li_commentary(text),
        "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
        "lifecycleState": "PUBLISHED",
        "isReshareDisabledByAuthor": False,
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                r = await c.post(f"{_LI_API}/rest/images", params={"action": "initializeUpload"}, headers=_li_headers(dest, **{"Content-Type": "application/json"}),
                                 json={"initializeUploadRequest": {"owner": dest["author"]}})
                if r.status_code >= 400:
                    raise _li_error(r)
                val = (_json(r) or {}).get("value") or {}
                if not val.get("uploadUrl") or not val.get("image"):
                    raise TargetError("LinkedIn did not return an upload address")
                put = await c.put(val["uploadUrl"], content=_read(photo), headers={"Authorization": f"Bearer {dest['token']}", "Content-Type": "application/octet-stream"})
                if put.status_code >= 400:
                    raise TargetError(f"LinkedIn upload HTTP {put.status_code}", put.status_code)
                post["content"] = {"media": {"id": val["image"], "altText": "chart"}}
            r = await c.post(f"{_LI_API}/rest/posts", headers=_li_headers(dest, **{"Content-Type": "application/json"}), json=post)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _li_error(r)


async def _linkedin_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{_LI_API}/v2/userinfo", headers={"Authorization": f"Bearer {dest['token']}"})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code == 401:
        raise _li_error(r)
    if r.status_code >= 400:
        return {"name": "", "info": f"token accepted · author <code>{_short(dest['author'], 60)}</code>"}
    name = str((_json(r) or {}).get("name") or "")[:40]
    return {"name": name, "info": f"member <code>{_short(name, 40)}</code> · author <code>{_short(dest['author'], 60)}</code>"}


_REDDIT_UA = "HeySolo/1.0 (publisher)"


def _reddit_error(r: httpx.Response) -> TargetError:
    body = _json(r) or {}
    if r.status_code == 401:
        return TargetError("Reddit rejected the credentials (client id/secret, username or password)", 401)
    if r.status_code == 403:
        return TargetError("Reddit refused: the account may be banned or lacks rights in this subreddit", 403)
    if r.status_code == 429:
        return TargetError("Reddit rate limit reached, try later", 429)
    detail = body.get("message") or body.get("error") if isinstance(body, dict) else ""
    return TargetError(f"HTTP {r.status_code}: {_short(detail or r.text)}", r.status_code)


async def _reddit_login(c: httpx.AsyncClient, dest: dict) -> dict:
    r = await c.post("https://www.reddit.com/api/v1/access_token", auth=(dest["client_id"], dest["client_secret"]),
                     data={"grant_type": "password", "username": dest["username"], "password": dest["password"]},
                     headers={"User-Agent": _REDDIT_UA})
    body = _json(r) or {}
    if r.status_code >= 400:
        raise _reddit_error(r)
    if not body.get("access_token"):
        err = str(body.get("error") or "")
        if err in ("invalid_grant", "unauthorized_client"):
            raise TargetError("Reddit rejected the username or password (accounts with 2FA need password:CODE)", 401)
        raise TargetError(f"Reddit login failed: {_short(err or r.text)}")
    return {"Authorization": f"bearer {body['access_token']}", "User-Agent": _REDDIT_UA}


def _reddit_submit_errors(r: httpx.Response) -> None:
    if r.status_code >= 400:
        raise _reddit_error(r)
    body = _json(r) or {}
    errs = ((body.get("json") or {}).get("errors") or []) if isinstance(body, dict) else []
    if errs:
        first = errs[0]
        raise TargetError(_short(" ".join(str(x) for x in first if x) if isinstance(first, (list, tuple)) else first, 200))


async def _reddit_send(dest: dict, text: str, photo: Path | None) -> None:
    title = fit(" ".join((text or "").split()), LIMITS["reddit"])
    form = {"api_type": "json", "sr": dest["subreddit"], "title": title, "resubmit": "true", "sendreplies": "false"}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            headers = await _reddit_login(c, dest)
            if photo is None:
                form.update({"kind": "self", "text": (text or "")[:10000]})
            else:
                r = await c.post("https://oauth.reddit.com/api/media/asset.json", headers=headers, data={"filepath": "chart.png", "mimetype": "image/png"})
                if r.status_code >= 400:
                    raise _reddit_error(r)
                args = (_json(r) or {}).get("args") or {}
                fields = {f["name"]: f["value"] for f in args.get("fields") or [] if isinstance(f, dict) and "name" in f}
                action = str(args.get("action") or "")
                if not action or "key" not in fields:
                    raise TargetError("Reddit did not return an upload address")
                base = "https:" + action if action.startswith("//") else action
                up = await c.post(base, data=fields, files={"file": ("chart.png", _read(photo), "image/png")})
                if up.status_code >= 400:
                    raise TargetError(f"Reddit upload HTTP {up.status_code}", up.status_code)
                form.update({"kind": "image", "url": base.rstrip("/") + "/" + fields["key"]})
            r = await c.post("https://oauth.reddit.com/api/submit", headers=headers, data=form)
    except httpx.HTTPError as e:
        raise _net(e) from e
    _reddit_submit_errors(r)


async def _reddit_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            headers = await _reddit_login(c, dest)
            r = await c.get("https://oauth.reddit.com/api/v1/me", headers=headers)
            s = await c.get(f"https://oauth.reddit.com/r/{dest['subreddit']}/about", headers=headers)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _reddit_error(r)
    if s.status_code == 404:
        raise TargetError("that subreddit does not exist", 404)
    name = str((_json(r) or {}).get("name") or dest["username"])[:40]
    return {"name": name, "info": f"user <code>u/{_short(name, 40)}</code> · subreddit <code>r/{_short(dest['subreddit'], 40)}</code>"}


def _wa_url(dest: dict, path: str) -> str:
    return f"{_FB_GRAPH}/{dest['phone_id']}/{path}"


async def _whatsapp_send(dest: dict, text: str, photo: Path | None) -> None:
    headers = {"Authorization": f"Bearer {dest['token']}"}
    msg = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": dest["to"]}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=headers) as c:
            if photo is not None:
                up = await c.post(_wa_url(dest, "media"), data={"messaging_product": "whatsapp", "type": "image/png"},
                                  files={"file": ("chart.png", _read(photo), "image/png")})
                if up.status_code >= 400:
                    raise _fb_error(up)
                media_id = str((_json(up) or {}).get("id") or "")
                if not media_id:
                    raise TargetError("WhatsApp did not return a media id")
                msg.update({"type": "image", "image": {"id": media_id, "caption": fit(text, LIMITS["whatsapp"])}})
            else:
                msg.update({"type": "text", "text": {"body": (text or "")[:4096], "preview_url": False}})
            r = await c.post(_wa_url(dest, "messages"), json=msg)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        err = ((_json(r) or {}).get("error") or {}) if isinstance(_json(r), dict) else {}
        if err.get("code") == 131047:
            raise TargetError("WhatsApp: the 24-hour window is closed, the recipient must message you first", r.status_code)
        if err.get("code") == 131030:
            raise TargetError("WhatsApp: this number is not in the allowed recipient list of the app", r.status_code)
        raise _fb_error(r)


async def _whatsapp_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{_FB_GRAPH}/{dest['phone_id']}", params={"fields": "display_phone_number,verified_name"},
                            headers={"Authorization": f"Bearer {dest['token']}"})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _fb_error(r)
    body = _json(r) or {}
    name = str(body.get("verified_name") or "")[:40]
    return {"name": name, "info": f"number <code>{_short(body.get('display_phone_number'), 30)}</code> · <code>{_short(name, 40)}</code>"}


def _ig_jpeg(photo: Path) -> bytes:
    data = _read(photo)
    try:
        import io
        from PIL import Image
        img = Image.open(io.BytesIO(data)).convert("RGB")
        ratio = img.width / img.height
        if ratio < 0.8 or ratio > 1.91:
            if ratio > 1.91:
                canvas = Image.new("RGB", (img.width, int(img.width / 1.91) + 1), (255, 255, 255))
            else:
                canvas = Image.new("RGB", (int(img.height * 0.8) + 1, img.height), (255, 255, 255))
            canvas.paste(img, ((canvas.width - img.width) // 2, (canvas.height - img.height) // 2))
            img = canvas
        if img.width > 1440:
            img = img.resize((1440, int(img.height * 1440 / img.width)))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=90, optimize=True)
        return buf.getvalue()
    except Exception as e:
        raise TargetError(f"cannot prepare the screenshot for Instagram ({type(e).__name__})") from e


async def _instagram_host(c: httpx.AsyncClient, dest: dict, jpeg: bytes) -> str:
    r = await c.post("https://api.imgbb.com/1/upload", params={"key": dest["host_key"], "expiration": "900"},
                     data={"image": base64.b64encode(jpeg).decode()})
    body = _json(r) or {}
    if r.status_code >= 400 or not (body.get("data") or {}).get("url"):
        err = body.get("error") if isinstance(body, dict) else None
        msg = err.get("message") if isinstance(err, dict) else ""
        raise TargetError(f"image host (imgbb) failed: {_short(msg or r.text)}", r.status_code)
    return str(body["data"]["url"])


async def _instagram_send(dest: dict, text: str, photo: Path | None) -> None:
    if photo is None:
        raise TargetError("Instagram only accepts posts with a photo")
    caption = fit(text, LIMITS["instagram"])
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            url = await _instagram_host(c, dest, _ig_jpeg(photo))
            r = await c.post(f"{_FB_GRAPH}/{dest['ig']}/media", data={"image_url": url, "caption": caption, "access_token": dest["token"]})
            if r.status_code >= 400:
                raise _fb_error(r)
            cid = str((_json(r) or {}).get("id") or "")
            if not cid:
                raise TargetError("Instagram did not return a container id")
            for _ in range(20):
                s = await c.get(f"{_FB_GRAPH}/{cid}", params={"fields": "status_code", "access_token": dest["token"]})
                code = str((_json(s) or {}).get("status_code") or "")
                if code == "FINISHED":
                    break
                if code in ("ERROR", "EXPIRED"):
                    raise TargetError(f"Instagram could not process the image ({code})")
                await asyncio.sleep(1.5)
            r = await c.post(f"{_FB_GRAPH}/{dest['ig']}/media_publish", data={"creation_id": cid, "access_token": dest["token"]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _fb_error(r)


async def _instagram_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{_FB_GRAPH}/{dest['ig']}", params={"fields": "username", "access_token": dest["token"]})
            h = await c.get("https://api.imgbb.com/1/upload", params={"key": dest["host_key"]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _fb_error(r)
    if h.status_code in (400, 403) and "key" in str((_json(h) or {}).get("error") or "").lower() and "invalid" in str(h.text).lower():
        raise TargetError("the imgbb API key is wrong", h.status_code)
    name = str((_json(r) or {}).get("username") or "")[:40]
    return {"name": name, "info": f"account <code>@{_short(name, 40)}</code>"}


def _api_msg(r: httpx.Response) -> str:
    body = _json(r)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return _short(err.get("message") or err.get("error_msg") or r.text)
        return _short(body.get("message") or body.get("errcode") or body.get("detail") or err or r.text)
    return _short(r.text)


def _generic_error(name: str, r: httpx.Response, auth_hint: str = "the token is wrong or lacks permission") -> TargetError:
    if r.status_code in (401, 403):
        return TargetError(f"{name} refused: {auth_hint}", r.status_code)
    if r.status_code == 429:
        return TargetError(f"{name} rate limit reached, try later", 429)
    return TargetError(f"HTTP {r.status_code}: {_api_msg(r)}", r.status_code)


def _first_line(text: str, n: int) -> str:
    for line in (text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return fit(line, n)
    return "Chart"


def _matrix_base(dest: dict) -> str:
    return f"https://{dest['host']}"


async def _matrix_send(dest: dict, text: str, photo: Path | None) -> None:
    headers = {"Authorization": f"Bearer {dest['token']}"}
    text = fit(text, LIMITS["matrix"])
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=headers) as c:
            if photo is not None:
                data = _read(photo)
                up = await c.post(f"{_matrix_base(dest)}/_matrix/media/v3/upload", params={"filename": "chart.png"}, content=data,
                                  headers={"Content-Type": "image/png"})
                if up.status_code >= 400:
                    raise _generic_error("Matrix", up)
                uri = (_json(up) or {}).get("content_uri")
                if not uri:
                    raise TargetError("Matrix did not return a media address")
                event = {"msgtype": "m.image", "body": text or "chart.png", "filename": "chart.png", "url": uri,
                         "info": {"mimetype": "image/png", "size": len(data)}}
            else:
                event = {"msgtype": "m.text", "body": text}
            room = quote(dest["room"], safe="")
            r = await c.put(f"{_matrix_base(dest)}/_matrix/client/v3/rooms/{room}/send/m.room.message/{secrets.token_hex(12)}", json=event)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Matrix", r, "the token is wrong or the account is not in that room")


async def _matrix_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"{_matrix_base(dest)}/_matrix/client/v3/account/whoami", headers={"Authorization": f"Bearer {dest['token']}"})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Matrix", r)
    uid = str((_json(r) or {}).get("user_id") or "")[:60]
    return {"name": uid, "info": f"account <code>{_short(uid, 60)}</code>"}


async def _mattermost_send(dest: dict, text: str, photo: Path | None) -> None:
    base = f"https://{dest['host']}/api/v4"
    post = {"channel_id": dest["channel"], "message": fit(text, LIMITS["mattermost"])}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers={"Authorization": f"Bearer {dest['token']}"}) as c:
            if photo is not None:
                up = await c.post(f"{base}/files", data={"channel_id": dest["channel"]}, files={"files": ("chart.png", _read(photo), "image/png")})
                if up.status_code >= 400:
                    raise _generic_error("Mattermost", up)
                infos = (_json(up) or {}).get("file_infos") or []
                if not infos:
                    raise TargetError("Mattermost did not return the file id")
                post["file_ids"] = [infos[0]["id"]]
            r = await c.post(f"{base}/posts", json=post)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Mattermost", r, "the token is wrong or the bot is not in that channel")


async def _mattermost_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers={"Authorization": f"Bearer {dest['token']}"}) as c:
            r = await c.get(f"https://{dest['host']}/api/v4/users/me")
            ch = await c.get(f"https://{dest['host']}/api/v4/channels/{dest['channel']}")
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Mattermost", r)
    if ch.status_code >= 400:
        raise TargetError("the bot cannot see that channel: add it to the channel", ch.status_code)
    name = str((_json(r) or {}).get("username") or "")[:40]
    chn = str((_json(ch) or {}).get("display_name") or "")[:40]
    return {"name": chn, "info": f"bot <code>{_short(name, 40)}</code> · channel <code>{_short(chn, 40)}</code>"}


async def _webhook_send(dest: dict, text: str, photo: Path | None) -> None:
    text = fit(text, LIMITS["webhook"])
    headers = {"Authorization": f"Bearer {dest['secret']}"} if dest.get("secret") else {}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, headers=headers) as c:
            if photo is not None:
                r = await c.post(dest["url"], data={"text": text, "caption": text, "source": "heysolo"},
                                 files={"image": ("chart.png", _read(photo), "image/png")})
            else:
                r = await c.post(dest["url"], json={"text": text, "caption": text, "source": "heysolo"})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("the webhook", r, "the address or secret is wrong")


async def _threads_send(dest: dict, text: str, photo: Path | None) -> None:
    api = "https://graph.threads.net/v1.0"
    form = {"text": fit(text, LIMITS["threads"]), "access_token": dest["token"]}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                form.update({"media_type": "IMAGE", "image_url": await _instagram_host(c, dest, _ig_jpeg(photo))})
            else:
                form["media_type"] = "TEXT"
            r = await c.post(f"{api}/{dest['user']}/threads", data=form)
            if r.status_code >= 400:
                raise _fb_error(r)
            cid = str((_json(r) or {}).get("id") or "")
            if not cid:
                raise TargetError("Threads did not return a container id")
            for _ in range(20):
                s = await c.get(f"{api}/{cid}", params={"fields": "status", "access_token": dest["token"]})
                code = str((_json(s) or {}).get("status") or "")
                if code == "FINISHED":
                    break
                if code in ("ERROR", "EXPIRED"):
                    raise TargetError(f"Threads could not process the post ({code})")
                await asyncio.sleep(1.5)
            r = await c.post(f"{api}/{dest['user']}/threads_publish", data={"creation_id": cid, "access_token": dest["token"]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _fb_error(r)


async def _threads_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(f"https://graph.threads.net/v1.0/{dest['user']}", params={"fields": "username", "access_token": dest["token"]})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _fb_error(r)
    name = str((_json(r) or {}).get("username") or "")[:40]
    return {"name": name, "info": f"account <code>@{_short(name, 40)}</code>"}


async def _pinterest_send(dest: dict, text: str, photo: Path | None) -> None:
    if photo is None:
        raise TargetError("Pinterest only accepts pins with an image")
    pin = {
        "board_id": dest["board"],
        "title": _first_line(text, 100),
        "description": fit(text, LIMITS["pinterest"]),
        "media_source": {"source_type": "image_base64", "content_type": "image/png", "data": base64.b64encode(_read(photo)).decode()},
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.post("https://api.pinterest.com/v5/pins", headers={"Authorization": f"Bearer {dest['token']}"}, json=pin)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Pinterest", r, "the token is wrong, expired, or lacks boards:read and pins:write")


async def _pinterest_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get("https://api.pinterest.com/v5/user_account", headers={"Authorization": f"Bearer {dest['token']}"})
            b = await c.get(f"https://api.pinterest.com/v5/boards/{dest['board']}", headers={"Authorization": f"Bearer {dest['token']}"})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Pinterest", r, "the token is wrong, expired, or lacks scopes")
    if b.status_code >= 400:
        raise TargetError("that board id was not found for this account", b.status_code)
    name = str((_json(r) or {}).get("username") or "")[:40]
    board = str((_json(b) or {}).get("name") or "")[:40]
    return {"name": name, "info": f"account <code>{_short(name, 40)}</code> · board <code>{_short(board, 40)}</code>"}


async def _tumblr_send(dest: dict, text: str, photo: Path | None) -> None:
    url = f"https://api.tumblr.com/v2/blog/{dest['blog']}/posts"
    blocks = []
    files = {}
    if photo is not None:
        blocks.append({"type": "image", "media": [{"type": "image/png", "identifier": "image0"}], "alt_text": "chart"})
        files["image0"] = ("chart.png", _read(photo), "image/png")
    blocks.append({"type": "text", "text": fit(text, LIMITS["tumblr"])})
    files["json"] = (None, json.dumps({"content": blocks, "state": "published"}), "application/json")
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.post(url, headers={"Authorization": oauth1_header("POST", url, dest)}, files=files)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Tumblr", r, "the keys are wrong or the blog is not yours")


async def _tumblr_check(dest: dict) -> dict:
    url = "https://api.tumblr.com/v2/user/info"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            r = await c.get(url, headers={"Authorization": oauth1_header("GET", url, dest)})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("Tumblr", r, "the keys are wrong")
    name = str((((_json(r) or {}).get("response") or {}).get("user") or {}).get("name") or "")[:40]
    return {"name": name, "info": f"account <code>{_short(name, 40)}</code> · blog <code>{_short(dest['blog'], 60)}</code>"}


_VK_API = "https://api.vk.com/method"


async def _vk_call(c: httpx.AsyncClient, dest: dict, method: str, **params) -> dict:
    r = await c.post(f"{_VK_API}/{method}", data={**params, "access_token": dest["token"], "v": "5.199"})
    body = _json(r) or {}
    if r.status_code >= 400:
        raise TargetError(f"HTTP {r.status_code}: {_api_msg(r)}", r.status_code)
    err = body.get("error")
    if err:
        code = err.get("error_code")
        if code in (5, 27, 28):
            raise TargetError("VK rejected the token", 401)
        if code in (15, 7, 214):
            raise TargetError("VK: no right to post on this community wall (use a token with wall and photos rights)", 403)
        if code == 29:
            raise TargetError("VK rate limit reached, try later", 429)
        raise TargetError(f"VK error {code}: {_short(err.get('error_msg'))}")
    return body.get("response")


async def _vk_send(dest: dict, text: str, photo: Path | None) -> None:
    form = {"owner_id": f"-{dest['group']}", "from_group": "1", "message": fit(text, LIMITS["vk"])}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            if photo is not None:
                srv = await _vk_call(c, dest, "photos.getWallUploadServer", group_id=dest["group"])
                up = await c.post(srv["upload_url"], files={"photo": ("chart.png", _read(photo), "image/png")})
                ub = _json(up) or {}
                if up.status_code >= 400 or not ub.get("photo") or ub.get("photo") == "[]":
                    raise TargetError("VK did not accept the image upload", up.status_code)
                saved = await _vk_call(c, dest, "photos.saveWallPhoto", group_id=dest["group"], server=str(ub["server"]), photo=ub["photo"], hash=ub["hash"])
                item = saved[0]
                form["attachments"] = f"photo{item['owner_id']}_{item['id']}"
            await _vk_call(c, dest, "wall.post", **form)
    except httpx.HTTPError as e:
        raise _net(e) from e


async def _vk_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as c:
            res = await _vk_call(c, dest, "groups.getById", group_id=dest["group"])
    except httpx.HTTPError as e:
        raise _net(e) from e
    groups = res.get("groups") if isinstance(res, dict) else res
    name = str((groups or [{}])[0].get("name") or "")[:40]
    return {"name": name, "info": f"community <code>{_short(name, 40)}</code> · <code>{dest['group']}</code>"}


def _wp_auth(dest: dict) -> tuple:
    return (dest["user"], dest["password"])


async def _wordpress_send(dest: dict, text: str, photo: Path | None) -> None:
    api = f"{dest['site']}/wp-json/wp/v2"
    text = fit(text, LIMITS["wordpress"])
    paras = "".join(f"<p>{_html.escape(p).replace(chr(10), '<br>')}</p>" for p in re.split(r"\n\s*\n", text) if p.strip())
    post = {"title": _first_line(text, 100), "status": "publish"}
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, auth=_wp_auth(dest)) as c:
            img = ""
            if photo is not None:
                m = await c.post(f"{api}/media", content=_read(photo),
                                 headers={"Content-Disposition": 'attachment; filename="chart.png"', "Content-Type": "image/png"})
                if m.status_code >= 400:
                    raise _generic_error("WordPress", m, "the user or application password is wrong, or the user cannot upload")
                media = _json(m) or {}
                if media.get("id"):
                    post["featured_media"] = media["id"]
                if media.get("source_url"):
                    img = f'<figure class="wp-block-image"><img src="{_html.escape(media["source_url"], quote=True)}" alt="chart"/></figure>'
            post["content"] = img + paras
            r = await c.post(f"{api}/posts", json=post)
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("WordPress", r, "the user or application password is wrong, or the user cannot publish")


async def _wordpress_check(dest: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT, auth=_wp_auth(dest)) as c:
            r = await c.get(f"{dest['site']}/wp-json/wp/v2/users/me", params={"context": "edit"})
    except httpx.HTTPError as e:
        raise _net(e) from e
    if r.status_code >= 400:
        raise _generic_error("WordPress", r, "the user or application password is wrong (or REST API is blocked)")
    name = str((_json(r) or {}).get("name") or "")[:40]
    return {"name": name, "info": f"user <code>{_short(name, 40)}</code> · <code>{_short(dest['site'], 60)}</code>"}


_SENDERS = {"discord": _discord_send, "bale": _bale_send, "eitaa": _eitaa_send, "x": _x_send, "slack": _slack_send,
            "mastodon": _mastodon_send, "bluesky": _bluesky_send, "facebook": _facebook_send, "linkedin": _linkedin_send,
            "reddit": _reddit_send, "whatsapp": _whatsapp_send, "instagram": _instagram_send,
            "threads": _threads_send, "pinterest": _pinterest_send, "tumblr": _tumblr_send, "vk": _vk_send, "wordpress": _wordpress_send,
            "matrix": _matrix_send, "mattermost": _mattermost_send, "webhook": _webhook_send}
_CHECKS = {"discord": _discord_check, "bale": _bale_check, "x": _x_check, "slack": _slack_check,
           "mastodon": _mastodon_check, "bluesky": _bluesky_check, "facebook": _facebook_check, "linkedin": _linkedin_check,
           "reddit": _reddit_check, "whatsapp": _whatsapp_check, "instagram": _instagram_check,
           "threads": _threads_check, "pinterest": _pinterest_check, "tumblr": _tumblr_check, "vk": _vk_check, "wordpress": _wordpress_check,
           "matrix": _matrix_check, "mattermost": _mattermost_check}


def can_check(dest: dict) -> bool:
    return kind(dest) in _CHECKS and not is_manual(dest) and (kind(dest) != "x" or has_x_keys(dest))


async def check(dest: dict) -> dict:
    fn = _CHECKS.get(kind(dest))
    if fn is None:
        raise TargetError("This platform has no test call. Use Send public to try it.")
    return await fn(dest)


async def send(session: str, dest: dict, text: str = "", photo: Path | None = None) -> None:
    k = kind(dest)
    if k == "telegram":
        await sessions.send(session, dest, text, photo)
        return
    await _SENDERS[k](dest, text, photo)


def needs_session(dests: list) -> bool:
    return any(kind(d) == "telegram" for d in dests)
