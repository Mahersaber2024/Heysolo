# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: publisher/panel.py
import html
import re
import secrets
import time
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from ai import client as ai_client
from ai import motivation
from session import manager as sessions

from . import config, targets
from .watcher import build_caption

CANCEL_CB = "CANCEL_PENDING"
ROW, OK, BAD, WAIT, BACK = "▸", "✔", "✖", "⋯", "←"
PAGE = 8
MODEL_TTL = 600
_MODELS: dict[int, tuple[float, list[str]]] = {}
SESSION_MAX = 5 * 1024 * 1024
_UPLOADS: dict[int, tuple[Path, str]] = {}


def _b(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=data)


def _e(v) -> str:
    return html.escape(str(v))


def _view(lines: list[str], rows: list[list[InlineKeyboardButton]]) -> dict:
    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(rows),
            "parse_mode": ParseMode.HTML, "disable_web_page_preview": True}


def _res(view=None, answer: str = "", alert: bool = False, send: list | None = None) -> dict:
    return {"view": view, "answer": answer, "alert": alert, "send": send or []}


def _ask(text: str, back: str) -> dict:
    return {"text": text, "parse_mode": ParseMode.HTML,
            "reply_markup": InlineKeyboardMarkup([[_b("✕ Cancel", CANCEL_CB)], [_b(f"{BACK} Back", back)]])}


def _lang_label(code: str) -> str:
    return motivation.LANG_LABELS.get(code, code)


def _ai_line(ai: dict) -> str:
    if not ai_client.configured(ai):
        return "<i>not set · posts are NOT sent until AI is set</i>"
    return f"<code>{_e(ai['model'])}</code> · {_e(ai_client.provider_name(ai['base_url']))}"


def main_view() -> dict:
    cfg = config.load()
    name = cfg["session"] or sessions.active_name()
    ai = cfg.get("ai") or {}
    dests = cfg["destinations"]
    active = [d for d in dests if not d.get("paused")]
    langs = sorted({config.dest_lang(cfg, d) for d in active})
    lines = [
        "◈ <b>Public Poster</b>",
        "Chart screenshot + short caption, posted from your own account.",
        "",
        f"{ROW} Status: {OK + ' on' if cfg['enabled'] else 'off'}",
        f"{ROW} Session: " + (f"<code>{_e(name)}</code>" if name else "<i>none · open Session to add one</i>"),
        f"{ROW} Destinations: <code>{len(active)}</code> active" + (f" of <code>{len(dests)}</code>" if len(active) != len(dests) else "") + (f" · {' '.join(langs)}" if langs else ""),
        f"{ROW} AI caption: {_ai_line(ai)}",
    ]
    toggle = _b("Turn off", "ADM_PB_OFF") if cfg["enabled"] else _b("▶ Turn on", "ADM_PB_ON")
    rows = [
        [toggle, _b("Session", "ADM_PB_SS")],
        [_b(f"Destinations ({len(dests)})", "ADM_PB_DS"), _b("AI caption", "ADM_PB_AI")],
        [_b(f"{BACK} Back", "ADM_PANEL")],
    ]
    return _view(lines, rows)


def _test_line(r: dict) -> str:
    if r["ok"]:
        return f"{OK} Connected · <code>{_e(r['label'] or '-')}</code> · id <code>{r['id']}</code> · {r['ms']} ms"
    return f"{BAD} {_e(str(r['error'])[:200])}"


def sessions_view(note: str = "") -> dict:
    cfg = config.load()
    current = cfg["session"] or sessions.active_name()
    items = [s for s in sessions.list_sessions() if s.get("file")]
    found = sessions.discover()
    lines = [note, ""] if note else []
    lines += ["◈ <b>Session</b>", "Telegram accounts that can publish. Tap one to use, test or remove it.", ""]
    rows = []
    for s in items:
        mark = f"{OK} " if s["name"] == current else ""
        rows.append([_b(f"{mark}{s['name']} · {s.get('label', '')}".rstrip(" ·"), f"ADM_PB_SSV_{s['name']}")])
    if not items:
        lines.append("<i>No session yet. Add one, or send a .session file to this chat.</i>")
    if found:
        lines.append(f"{ROW} <code>{len(found)}</code> unregistered .session file(s) found in the bot folder.")
    rows.append([_b("＋ Add", "PUB_LOGIN"), _b("⇪ Send file", "ADM_PB_SI")])
    ctl = []
    if found:
        ctl.append(_b(f"⌕ Import found ({len(found)})", "ADM_PB_SC"))
    if items:
        ctl.append(_b("◉ Test all", "ADM_PB_STA"))
    if ctl:
        rows.append(ctl)
    rows.append([_b(f"{BACK} Back", "ADM_PB")])
    return _view(lines, rows)


def session_view(name: str, note: str = "") -> dict:
    s = sessions.get_session(name)
    if not s:
        return sessions_view()
    cfg = config.load()
    current = (cfg["session"] or sessions.active_name()) == name
    lines = [f"◈ <b>{_e(name)}</b>"]
    if s.get("label"):
        lines.append(f"{ROW} Account: <code>{_e(s['label'])}</code>")
    if s.get("phone"):
        lines.append(f"{ROW} Phone: <code>{_e(s['phone'])}</code>")
    lines.append(f"{ROW} Used for posts: " + (f"{OK} yes" if current else "no"))
    if not s.get("file"):
        lines.append(f"{BAD} session file is missing")
    if note:
        lines += ["", note]
    rows = [[_b("◉ Test connection", f"ADM_PB_SST_{name}")]]
    if not current:
        rows.insert(0, [_b(f"{OK} Use for posts", f"ADM_PB_SSP_{name}")])
    rows.append([_b("✕ Remove", f"ADM_PB_SSD_{name}")])
    rows.append([_b(f"{BACK} Back", "ADM_PB_SS")])
    return _view(lines, rows)


def needs_working(data: str) -> str:
    if data.startswith("ADM_PB_SST_") or data == "ADM_PB_STA":
        return "Testing the connection..."
    if data.startswith("ADM_PB_DT_"):
        return "Testing the connection..."
    if data == "ADM_PB_SC":
        return "Importing the session files..."
    return ""


def _rm(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _upload_dir() -> Path:
    d = sessions.BASE / "_uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _purge_uploads() -> None:
    now = time.time()
    for f in _upload_dir().glob("*.session"):
        try:
            if now - f.stat().st_mtime > 3600:
                f.unlink()
        except OSError:
            pass
    for uid in [u for u, (p, _) in _UPLOADS.items() if not p.is_file()]:
        _UPLOADS.pop(uid, None)


async def _test_after_import(name: str) -> str:
    try:
        r = await sessions.test_session(name)
    except sessions.SessionError as e:
        r = {"ok": False, "error": str(e)}
    return f"<code>{_e(name)}</code>\n{_test_line(r)}"


async def _adopt(tmp: Path, raw_name: str, uid: int, pending: dict, api_id: int | None = None, api_hash: str | None = None) -> dict:
    try:
        r = sessions.adopt_file(tmp, raw_name, api_id, api_hash)
    except sessions.NeedApiError:
        old = _UPLOADS.pop(uid, None)
        if old and old[0] != tmp:
            _rm(old[0])
        _UPLOADS[uid] = (tmp, raw_name)
        pending[uid] = "pb_sapi"
        return _ask(f"{WAIT} <b>api_id and api_hash needed</b>\nSend them in one message: "
                    "<code>api_id api_hash</code> (from my.telegram.org). Your message is deleted right after.",
                    "ADM_PB_SS")
    except sessions.SessionError as e:
        _rm(tmp)
        return sessions_view(f"{BAD} {_e(e)}")
    return sessions_view(await _test_after_import(r["name"]))


async def receive_session(bot, uid: int, doc, pending: dict) -> dict:
    _purge_uploads()
    if doc.file_size and doc.file_size > SESSION_MAX:
        return sessions_view(f"{BAD} That file is too large to be a session.")
    tmp = _upload_dir() / f"{uid}_{secrets.token_hex(4)}.session"
    try:
        f = await bot.get_file(doc.file_id)
        await f.download_to_drive(custom_path=tmp)
    except Exception as e:
        _rm(tmp)
        return sessions_view(f"{BAD} Could not download the file ({_e(type(e).__name__)}).")
    return await _adopt(tmp, doc.file_name or "session", uid, pending)


ADD_HELP = {
    "discord": "＋ <b>Discord</b>\nSend the webhook address.\n"
               "Discord › channel settings › Integrations › Webhooks › New Webhook › Copy Webhook URL.\n"
               "<code>https://discord.com/api/webhooks/ID/TOKEN</code>\n<i>Your message is deleted right after.</i>",
    "bale": "＋ <b>Bale</b>\nSend <code>BOT_TOKEN CHAT</code> in one message.\n"
            "Make the bot with @botfather in Bale and add it as an admin of your channel. "
            "CHAT is <code>@channel</code> or the numeric id.\n<i>Your message is deleted right after.</i>",
    "eitaa": "＋ <b>Eitaa</b>\nSend <code>TOKEN CHANNEL</code> in one message.\n"
             "TOKEN comes from eitaayar.ir. CHANNEL is the channel id or username (no @ needed).\n"
             "<i>Your message is deleted right after.</i>",
    "slack": "＋ <b>Slack</b>\nSend <code>xoxb-TOKEN CHANNEL_ID</code> in one message.\n"
             "api.slack.com/apps › your app › bot scopes <code>chat:write</code> and <code>files:write</code>, install it, "
             "then in the channel type <code>/invite @yourapp</code>. The channel id is at the bottom of the channel details.\n"
             "<i>Your message is deleted right after.</i>",
    "mastodon": "＋ <b>Mastodon</b>\nSend <code>INSTANCE ACCESS_TOKEN</code> in one message.\n"
                "Example: <code>mastodon.social TOKEN</code>. On your instance: Preferences › Development › New application, "
                "scopes <code>write:statuses</code> and <code>write:media</code>, then copy <i>Your access token</i>.\n"
                "<i>Your message is deleted right after.</i>",
    "bluesky": "＋ <b>Bluesky</b>\nSend <code>HANDLE APP_PASSWORD</code> in one message.\n"
               "Example: <code>name.bsky.social abcd-efgh-ijkl-mnop</code>. Bluesky › Settings › Privacy and security › App passwords › Add. "
               "Never send your main password.\n<i>Your message is deleted right after.</i>",
    "facebook": "＋ <b>Facebook Page</b>\nSend <code>PAGE_ID PAGE_ACCESS_TOKEN</code> in one message.\n"
                "developers.facebook.com › your app › Graph API Explorer: choose the Page, ask for <code>pages_manage_posts</code>, "
                "<code>pages_read_engagement</code> and <code>pages_show_list</code>, then generate a Page token. "
                "Exchange it for a long-lived one so it does not expire in an hour. You must be an admin of the Page.\n"
                "<i>Your message is deleted right after.</i>",
    "linkedin": "＋ <b>LinkedIn</b>\nSend <code>ACCESS_TOKEN AUTHOR</code> in one message.\n"
                "AUTHOR is <code>urn:li:person:ID</code> for your profile, or <code>urn:li:organization:ID</code> "
                "(a bare number counts as a company page). Create an app at linkedin.com/developers, add the product "
                "<i>Share on LinkedIn</i> (scope <code>w_member_social</code>) or <i>Community Management API</i> "
                "(scope <code>w_organization_social</code>), and generate the token in the Token Generator. "
                "LinkedIn tokens last about 60 days.\n<i>Your message is deleted right after.</i>",
    "reddit": "＋ <b>Reddit</b>\nSend <code>CLIENT_ID CLIENT_SECRET USERNAME PASSWORD SUBREDDIT</code> in one message.\n"
              "Create an app of type <b>script</b> at reddit.com/prefs/apps (the id is under the app name). "
              "SUBREDDIT is like <code>r/name</code>. The password must not contain spaces, commas or semicolons; "
              "with 2FA use <code>PASSWORD:123456</code> (works only for the first post, so prefer an account without 2FA for a bot). "
              "Each subreddit has its own rules, and the post title is the caption (300 characters).\n"
              "<i>Your message is deleted right after.</i>",
    "whatsapp": "＋ <b>WhatsApp</b>\nSend <code>PHONE_NUMBER_ID ACCESS_TOKEN TO_NUMBER</code> in one message.\n"
                "developers.facebook.com › your app › WhatsApp › API Setup: copy the <b>Phone number ID</b> and a permanent token "
                "(System User). TO_NUMBER is digits with the country code, like <code>491701234567</code>.\n"
                "The Cloud API sends to single numbers, not groups or channels. Free-form messages work only within 24 hours "
                "after that person wrote to you; a test app can reach only numbers added in API Setup.\n"
                "<i>Your message is deleted right after.</i>",
    "instagram": "＋ <b>Instagram</b>\nSend <code>IG_ACCOUNT_ID ACCESS_TOKEN IMGBB_KEY</code> in one message.\n"
                 "The account must be Business or Creator and linked to a Facebook Page. Token permissions: "
                 "<code>instagram_basic</code>, <code>instagram_content_publish</code>, <code>pages_show_list</code>. "
                 "Instagram needs a public image address, so the photo is uploaded for 15 minutes to imgbb "
                 "(free key at api.imgbb.com) and deleted automatically. Posts without a photo are refused. "
                 "Wide or tall charts get white padding to fit Instagram's ratio.\n"
                 "<i>Your message is deleted right after.</i>",
    "threads": "＋ <b>Threads</b>\nSend <code>THREADS_USER_ID ACCESS_TOKEN IMGBB_KEY</code> in one message.\n"
               "developers.facebook.com › your app › Use case Threads API: add yourself as a Threads tester, generate a token with "
               "<code>threads_basic</code> and <code>threads_content_publish</code>. Photos are hosted for 15 minutes on imgbb "
               "(free key at api.imgbb.com). Text-only posts also work.\n<i>Your message is deleted right after.</i>",
    "pinterest": "＋ <b>Pinterest</b>\nSend <code>ACCESS_TOKEN BOARD_ID</code> in one message.\n"
                 "developers.pinterest.com › your app › generate a token with <code>boards:read</code> and <code>pins:write</code>. "
                 "BOARD_ID is the number from the board API (GET /v5/boards). Pins without an image are refused. "
                 "Apps in trial access may only post to a sandbox until approved.\n<i>Your message is deleted right after.</i>",
    "tumblr": "＋ <b>Tumblr</b>\nSend <code>BLOG CONSUMER_KEY CONSUMER_SECRET TOKEN TOKEN_SECRET</code> in one message.\n"
              "Register an app at tumblr.com/oauth/apps, then get the token and secret with the OAuth1 flow "
              "(the API console at api.tumblr.com/console can show them). BLOG is <code>myblog</code> or <code>myblog.tumblr.com</code>.\n"
              "<i>Your message is deleted right after.</i>",
    "vk": "＋ <b>VK</b>\nSend <code>ACCESS_TOKEN COMMUNITY_ID</code> in one message.\n"
          "In your community: Manage › API usage › Create key with <code>wall</code> and <code>photos</code> rights "
          "(for photo upload a user token with those rights is often required). COMMUNITY_ID is the number after <code>club</code>.\n"
          "<i>Your message is deleted right after.</i>",
    "wordpress": "＋ <b>WordPress</b>\nSend <code>SITE USERNAME APP_PASSWORD</code> in one message.\n"
                 "Example: <code>https://example.com editor abcd efgh ijkl mnop</code>. Users › Profile › Application Passwords › Add. "
                 "The spaces in the password are fine. A post is published with the chart and caption; the title is the first line.\n"
                 "<i>Your message is deleted right after.</i>",
    "matrix": "＋ <b>Matrix</b>\nSend <code>HOMESERVER ACCESS_TOKEN ROOM_ID</code> in one message.\n"
              "Example: <code>matrix.org syt_xxx !abc123:matrix.org</code>. Use a bot account, join it to the room, "
              "and copy the room's internal id from Element › Room settings › Advanced.\n<i>Your message is deleted right after.</i>",
    "mattermost": "＋ <b>Mattermost</b>\nSend <code>SERVER BOT_TOKEN CHANNEL_ID</code> in one message.\n"
                  "Integrations › Bot Accounts › Add (with post:all), add the bot to the channel, then copy the 26-character channel id "
                  "from channel menu › View Info.\n<i>Your message is deleted right after.</i>",
    "webhook": "＋ <b>Webhook</b>\nSend <code>URL</code> or <code>URL SECRET</code> in one message.\n"
               "Posts the caption and the chart to any address (Zapier, Make, n8n, your own server): multipart with the fields "
               "<code>text</code>, <code>caption</code>, <code>source</code> and the file <code>image</code>; without a photo, JSON with the same text fields. "
               "SECRET, if given, is sent as <code>Authorization: Bearer SECRET</code>. Use it to reach Teams, Google Chat and similar through automation.\n"
               "<i>Your message is deleted right after.</i>",
}


X_STEPS = [
    ("Consumer Key", "Consumer Key",
     "Xk9fQ2mT7bLpR4sVd8aNwZc3E",
     "It is the first value shown after creating the app, named <b>Consumer Key</b> (about 25 characters). "
     "Later: developer.x.com › your app › Keys and tokens › Consumer Keys (Regenerate if you cannot see it)."),
    ("Consumer Key Secret", "Consumer Key Secret",
     "Yp3Lr8TnQ5vXa2JdC7sMbK1WzE9uHf4GoR6iN0tVy2PqBcA8xD",
     "The second value, right under it, named <b>Consumer Key Secret</b> (about 50 characters). Not the Bearer Token."),
    ("Access Token", "Authentication Tokens",
     "1234567890123456789-AbCdEfGhIjKlMnOpQrStUvWxYz012345",
     "Keys and tokens › Authentication Tokens › Access Token and Secret › Generate. "
     "Make sure <b>Read and write</b> is set in User authentication settings first, then generate. "
     "It always has a number, a dash, then letters."),
    ("Access Token Secret", "Authentication Tokens",
     "Qw8ErTy2UiOp5AsDf9GhJk3LzXc6VbNm1QaWsEdRf4TgY",
     "Shown together with the Access Token, only once."),
]
_XSTEP: dict[int, list[str]] = {}
_XTARGET: dict[int, int] = {}
_X_ACCESS_RE = re.compile(r"^\d{5,}-[A-Za-z0-9]{20,}$")
_X_PLAIN_RE = re.compile(r"^[A-Za-z0-9_\-]{8,120}$")


def _x_ask(uid: int, pending: dict, n: int, note: str = "") -> dict:
    name, _, example, hint = X_STEPS[n - 1]
    pending[uid] = f"pb_x_{n}"
    lines = []
    if note:
        lines.append(note)
    lines += [f"＋ <b>X (Twitter)</b> · step {n} of 4",
              f"Send the <b>{_e(name)}</b> only.",
              f"<code>{_e(example)}</code>",
              hint,
              "<i>Do not send the Bearer Token. Your message is deleted right after.</i>"]
    back = f"ADM_PB_D_{_XTARGET[uid]}" if uid in _XTARGET else "ADM_PB_DA"
    return _ask("\n".join(lines), back)


def x_mode_view() -> dict:
    return _view(["＋ <b>X (Twitter)</b>",
                  "Choose how posts reach X. You can switch later from the destination page without losing anything.",
                  "",
                  f"{ROW} <b>API</b>: the bot posts by itself. X charges per post, so you need credits in the X Developer Console.",
                  f"{ROW} <b>Manual</b>: free. The bot sends the chart and caption to your chat with a <b>Post on X</b> button. "
                  "You tap it, attach the chart and press Post."],
                 [[_b("API (auto, paid credits)", "ADM_PB_XA"), _b("Manual (free)", "ADM_PB_XM")],
                  [_b(f"{BACK} Back", "ADM_PB_DA")]])


async def _x_attach(uid: int, pending: dict, idx: int, vals: list[str]) -> dict:
    cfg = config.load()
    if idx >= len(cfg["destinations"]):
        return _res(destinations_view(), send=[f"{BAD} That destination no longer exists."])
    try:
        d = targets.parse("x", " ".join(vals))
    except targets.TargetError as e:
        _XSTEP[uid] = []
        _XTARGET[uid] = idx
        return _res(_x_ask(uid, pending, 1, f"{BAD} {_e(e)} Start again."))
    warn = ""
    name = ""
    try:
        info = await targets.check(d)
        name = info.get("name", "")
    except targets.TargetError as e:
        if e.status in (0, 401):
            _XSTEP[uid] = []
            _XTARGET[uid] = idx
            return _res(_x_ask(uid, pending, 1, f"{BAD} {_e(str(e)[:200])}\nCheck the four values and start again."))
        warn = f"\n{WAIT} Could not verify the account ({str(e)[:120]}). Saved anyway."
    cur = cfg["destinations"][idx]
    cur.update({k: v for k, v in d.items() if k != "type"})
    cur["name"] = name
    cur.pop("mode", None)
    config.save(cfg)
    return _res(destination_view(idx), send=[f"{OK} Switched to API mode.{warn}"])


def _x_step_error(n: int, text: str) -> str:
    name = X_STEPS[n - 1][0]
    if len(text.split()) != 1:
        return f"{BAD} Send one value only: the {name}."
    if text.startswith("AAAAAAAA") or "%" in text:
        return f"{BAD} That is the Bearer Token, which is not needed. Send the {name} instead."
    if n == 3:
        if not _X_ACCESS_RE.match(text):
            return f"{BAD} The Access Token looks like <code>1234567890-AbCd...</code> (digits, a dash, letters)."
        return ""
    if not _X_PLAIN_RE.match(text):
        return f"{BAD} The {name} must be 8 to 120 letters, digits, - or _ with no spaces."
    return ""


def add_view() -> dict:
    ks = list(targets.KINDS)
    rows = [[_b(targets.kind_label(k), f"ADM_PB_DAT_{k}") for k in ks[i:i + 2]] for i in range(0, len(ks), 2)]
    rows.append([_b(f"{BACK} Back", "ADM_PB_DS")])
    return _view(["＋ <b>Add destination</b>", "Choose the platform. Each destination has its own caption language and prompt."], rows)


def destinations_view() -> dict:
    cfg = config.load()
    dests = cfg["destinations"]
    lines = ["◈ <b>Destinations</b>", f"{OK} active · paused. Tap one to change it.", ""]
    rows = []
    for i, d in enumerate(dests):
        lang = config.dest_lang(cfg, d)
        state = "" if d.get("paused") else OK + " "
        rows.append([_b(f"{state}{targets.label(d)} · {_lang_label(lang)}", f"ADM_PB_D_{i}")])
    if not dests:
        lines.append("<i>No destination yet.</i>")
    rows.append([_b("＋ Add destination", "ADM_PB_DA")])
    rows.append([_b(f"{BACK} Back", "ADM_PB")])
    return _view(lines, rows)


PROMPT_MAX = 1500


def destination_view(i: int, note: str = "") -> dict:
    cfg = config.load()
    d = cfg["destinations"][i]
    cur = config.dest_lang(cfg, d)
    custom = config.dest_prompt(d)
    confirm = config.needs_confirm(d)
    paused = bool(d.get("paused"))
    lines = [
        f"◈ <b>{_e(targets.label(d))}</b>",
        f"{ROW} Platform: <b>{_e(targets.kind_label(targets.kind(d)))}</b> · caption up to <code>{targets.LIMITS[targets.kind(d)]}</code> characters",
        f"{ROW} Posting: {'paused' if paused else OK + ' active'}",
        *([f"{ROW} X mode: <b>{'Manual (free: you tap Post on X)' if targets.is_manual(d) else 'API (auto, uses X credits)'}</b>"]
          if targets.kind(d) == "x" else []),
        f"{ROW} Confirm before sending: {OK + ' on' if confirm else 'off'}",
        f"{ROW} Caption language: <b>{_e(_lang_label(cur))}</b>",
        f"{ROW} Prompt: <b>{'custom' if custom else 'default'}</b>",
        f"<pre>{_e(motivation.system_prompt(cur, custom)[:PROMPT_MAX])}</pre>",
    ]
    if note:
        lines += ["", note]
    rows = [
        [_b(f"{OK} Resume" if paused else "Pause", f"ADM_PB_DP_{i}"),
         _b(f"Language: {_lang_label(cur)}", f"ADM_PB_DM_{i}")],
        [_b(f"Confirm: {OK + ' on' if confirm else 'off'}", f"ADM_PB_DC_{i}")],
        [_b("✎ Edit prompt", f"ADM_PB_DQ_{i}")] + ([_b("↺ Default prompt", f"ADM_PB_DX_{i}")] if custom else []),
        [_b("Remove", f"ADM_PB_DD_{i}"), _b(f"{BACK} Back", "ADM_PB_DS")],
    ]
    if targets.can_check(d):
        rows.insert(2, [_b("◉ Test connection", f"ADM_PB_DT_{i}")])
    if targets.kind(d) == "x":
        rows.insert(0, [_b("Switch to API (paid)" if targets.is_manual(d) else "Switch to Manual (free)", f"ADM_PB_DW_{i}")])
    return _view(lines, rows)


def language_view(i: int) -> dict:
    cfg = config.load()
    cur = config.dest_lang(cfg, cfg["destinations"][i])
    codes = list(motivation.LANGS)
    rows = []
    for k in range(0, len(codes), 2):
        rows.append([_b((f"{OK} " if c == cur else "") + _lang_label(c), f"ADM_PB_DL_{i}_{c}") for c in codes[k:k + 2]])
    rows.append([_b(f"{BACK} Back", f"ADM_PB_D_{i}")])
    return _view(["◈ <b>Caption language</b>", f"{_e(targets.label(cfg['destinations'][i]))}"], rows)


def confirm_view(i: int) -> dict:
    cfg = config.load()
    d = cfg["destinations"][i]
    return _view(["◈ <b>Remove destination?</b>", f"<code>{_e(targets.label(d))}</code>"],
                 [[_b("✔ Remove", f"ADM_PB_DY_{i}"), _b("✕ Keep", f"ADM_PB_D_{i}")]])


def ai_view() -> dict:
    ai = config.load().get("ai") or {}
    base = ai.get("base_url") or ""
    lines = [
        "◈ <b>AI caption</b>",
        "Any OpenAI-compatible service works. Pick a preset, add the key, then choose a model.",
        "",
        f"{ROW} Service: {_e(ai_client.provider_name(base)) if base else '<i>not set</i>'}",
        f"{ROW} Base URL: " + (f"<code>{_e(base)}</code>" if base else "<i>not set</i>"),
        f"{ROW} API key: " + (f"<code>{_e(ai_client.mask_key(ai.get('api_key')))}</code>" if ai.get("api_key") else "<i>not set</i>"),
        f"{ROW} Model: " + (f"<code>{_e(ai['model'])}</code>" if ai.get("model") else "<i>not chosen</i>"),
    ]
    preset_btns = []
    for key, (label, url, _) in ai_client.PRESETS.items():
        mark = f"{OK} " if base.rstrip("/").lower() == url.lower() else ""
        preset_btns.append(_b(mark + label, f"ADM_PB_AP_{key}"))
    rows = [preset_btns[:3], preset_btns[3:]]
    rows.append([_b("API key", "ADM_PB_AK"), _b("Model", "ADM_PB_AM"), _b("Base URL", "ADM_PB_AU")])
    rows.append([_b("Test", "ADM_PB_AT")])
    rows.append([_b(f"{BACK} Back", "ADM_PB")])
    return _view(lines, rows)


def models_view(models: list[str], page: int, current: str) -> dict:
    pages = max(1, -(-len(models) // PAGE))
    page = min(max(page, 0), pages - 1)
    chunk = models[page * PAGE:(page + 1) * PAGE]
    lines = ["◈ <b>Choose a model</b>", f"<code>{len(models)}</code> available from this service."]
    rows = []
    for off, m in enumerate(chunk):
        rows.append([_b((f"{OK} " if m == current else "") + m, f"ADM_PB_AMS_{page * PAGE + off}")])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(_b("‹ Prev", f"ADM_PB_AMP_{page - 1}"))
        nav.append(_b(f"{page + 1}/{pages}", "ADM_PB_AMP_" + str(page)))
        if page < pages - 1:
            nav.append(_b("Next ›", f"ADM_PB_AMP_{page + 1}"))
        rows.append(nav)
    rows.append([_b("Type a name", "ADM_PB_AMT"), _b("Refresh", "ADM_PB_AMR")])
    rows.append([_b(f"{BACK} Back", "ADM_PB_AI")])
    return _view(lines, rows)


def models_error_view(err: str) -> dict:
    return _view(["◈ <b>Choose a model</b>", f"{BAD} {_e(err)}", "", "You can still type the model name."],
                 [[_b("Type a name", "ADM_PB_AMT"), _b("Retry", "ADM_PB_AMR")], [_b(f"{BACK} Back", "ADM_PB_AI")]])


async def _models(uid: int, force: bool = False) -> list[str]:
    hit = _MODELS.get(uid)
    if hit and not force and time.time() - hit[0] < MODEL_TTL:
        return hit[1]
    ids = await ai_client.list_models(config.load().get("ai") or {})
    _MODELS[uid] = (time.time(), ids)
    return ids


def _save_ai(**changes) -> dict:
    cfg = config.load()
    ai = dict(cfg.get("ai") or {})
    ai.update(changes)
    cfg["ai"] = ai
    config.save(cfg)
    return ai


async def _show_models(uid: int, page: int = 0, force: bool = False) -> dict:
    try:
        ids = await _models(uid, force)
    except ai_client.AIError as e:
        return _res(models_error_view(str(e)))
    cur = (config.load().get("ai") or {}).get("model", "")
    if not force and cur in ids and page == 0:
        page = ids.index(cur) // PAGE
    return _res(models_view(ids, page, cur))


async def handle_callback(data: str, uid: int, pending: dict) -> dict:
    cfg = config.load()
    if data == "ADM_PB":
        return _res(main_view())
    if data in ("ADM_PB_ON", "ADM_PB_OFF"):
        cfg["enabled"] = data == "ADM_PB_ON"
        config.save(cfg)
        return _res(main_view(), "Public poster " + ("on" if cfg["enabled"] else "off"))
    if data == "ADM_PB_SS":
        return _res(sessions_view())
    if data.startswith("ADM_PB_SSV_"):
        name = data[len("ADM_PB_SSV_"):]
        if not sessions.get_session(name):
            return _res(sessions_view(), "That session no longer exists", True)
        return _res(session_view(name))
    if data.startswith("ADM_PB_SST_"):
        name = data[len("ADM_PB_SST_"):]
        try:
            r = await sessions.test_session(name)
        except sessions.SessionError as e:
            return _res(sessions_view(), str(e), True)
        return _res(session_view(name, _test_line(r)))
    if data == "ADM_PB_STA":
        out = []
        for item in sessions.list_sessions():
            try:
                r = await sessions.test_session(item["name"])
            except sessions.SessionError as e:
                r = {"ok": False, "error": str(e)}
            out.append(f"<code>{_e(item['name'])}</code>\n{_test_line(r)}")
        return _res(sessions_view("\n".join(out)))
    if data == "ADM_PB_SC":
        found = sessions.discover()
        if not found:
            return _res(sessions_view(), "Nothing new found", True)
        out = []
        for x in found:
            try:
                r = sessions.import_session(x["name"])
            except sessions.NeedApiError:
                out.append(f"{BAD} <code>{_e(x['name'])}</code> needs api_id/api_hash: use Send file instead")
                continue
            except sessions.SessionError as e:
                out.append(f"{BAD} <code>{_e(x['name'])}</code> {_e(e)}")
                continue
            out.append(await _test_after_import(r["name"]))
        return _res(sessions_view("\n".join(out)))
    if data == "ADM_PB_SI":
        return _res(_view(["⇪ <b>Send a session file</b>",
                           "Send a Telethon <code>.session</code> file to this chat. It is imported and tested "
                           "automatically, and your message is deleted.",
                           "<i>Anyone holding the file controls that account. Keep it private.</i>"],
                          [[_b(f"{BACK} Back", "ADM_PB_SS")]]))
    if data.startswith("ADM_PB_SSD_"):
        name = data[len("ADM_PB_SSD_"):]
        return _res(_view(["◈ <b>Remove session?</b>", f"<code>{_e(name)}</code>",
                           "The session file is deleted from the bot."],
                          [[_b(f"{OK} Yes, remove", f"ADM_PB_SSY_{name}")],
                           [_b("Cancel", f"ADM_PB_SSV_{name}")]]))
    if data.startswith("ADM_PB_SSY_"):
        name = data[len("ADM_PB_SSY_"):]
        sessions.delete_session(name)
        if cfg.get("session") == name:
            cfg["session"] = ""
            config.save(cfg)
        return _res(sessions_view(), f"Removed {name}")
    if data.startswith("ADM_PB_SSP_"):
        name = data[len("ADM_PB_SSP_"):]
        if not sessions.get_session(name):
            return _res(sessions_view(), "That session no longer exists", True)
        cfg["session"] = name
        config.save(cfg)
        return _res(session_view(name), "Session selected")
    if data == "ADM_PB_DS":
        return _res(destinations_view())
    if data == "ADM_PB_DA":
        return _res(add_view())
    if data.startswith("ADM_PB_DAT_"):
        k = data[len("ADM_PB_DAT_"):]
        if k == "telegram":
            pending[uid] = "pb_add"
            return _res(_ask("＋ <b>Telegram</b>\nSend <code>@channel</code>, <code>t.me/name</code>, "
                             "<code>t.me/c/id/topic</code> or <code>-100id[:topic]</code>.\n"
                             "<i>Invite links cannot be used.</i>", "ADM_PB_DA"))
        if k == "x":
            return _res(x_mode_view())
        if k not in ADD_HELP:
            return _res(add_view())
        pending[uid] = f"pb_sec_{k}"
        return _res(_ask(ADD_HELP[k], "ADM_PB_DA"))
    if data == "ADM_PB_XA":
        _XSTEP[uid] = []
        _XTARGET.pop(uid, None)
        return _res(_x_ask(uid, pending, 1))
    if data == "ADM_PB_XM":
        d = {"type": "x", "mode": "manual", "confirm": False, "lang": cfg.get("language") or "fa"}
        if any(config.same_dest(d, x) and x.get("mode") == "manual" for x in cfg["destinations"]):
            return _res(destinations_view(), "A manual X destination already exists", True)
        cfg["destinations"].append(d)
        config.save(cfg)
        return _res(destination_view(len(cfg["destinations"]) - 1), send=[f"{OK} Added {targets.label(d)}"])
    if data.startswith(("ADM_PB_DW_", "ADM_PB_D_", "ADM_PB_DL_", "ADM_PB_DD_", "ADM_PB_DY_", "ADM_PB_DP_", "ADM_PB_DM_", "ADM_PB_DQ_", "ADM_PB_DX_", "ADM_PB_DC_", "ADM_PB_DT_")):
        head, _, tail = data[len("ADM_PB_"):].partition("_")
        idx_s, _, code = tail.partition("_")
        if not idx_s.isdigit() or int(idx_s) >= len(cfg["destinations"]):
            return _res(destinations_view(), "That destination no longer exists", True)
        i = int(idx_s)
        if head == "D":
            return _res(destination_view(i))
        if head == "DL":
            if code not in motivation.LANGS:
                return _res(destination_view(i))
            cfg["destinations"][i]["lang"] = code
            config.save(cfg)
            return _res(destination_view(i), _lang_label(code))
        if head == "DW":
            cur = cfg["destinations"][i]
            if targets.kind(cur) != "x":
                return _res(destination_view(i))
            if targets.is_manual(cur):
                if not targets.has_x_keys(cur):
                    _XSTEP[uid] = []
                    _XTARGET[uid] = i
                    return _res(_x_ask(uid, pending, 1))
                cur.pop("mode", None)
                config.save(cfg)
                return _res(destination_view(i), "API mode")
            cur["mode"] = "manual"
            config.save(cfg)
            return _res(destination_view(i), "Manual mode")
        if head == "DM":
            return _res(language_view(i))
        if head == "DT":
            try:
                r = await targets.check(cfg["destinations"][i])
            except targets.TargetError as e:
                return _res(destination_view(i, f"{BAD} {_e(str(e)[:200])}"))
            return _res(destination_view(i, f"{OK} Connected · {r['info']}"))
        if head == "DC":
            now = not config.needs_confirm(cfg["destinations"][i])
            cfg["destinations"][i]["confirm"] = now
            config.save(cfg)
            return _res(destination_view(i), "Confirm on" if now else "Confirm off")
        if head == "DQ":
            pending[uid] = f"pb_prompt_{i}"
            return _res(_ask("✎ <b>Caption prompt</b>\n"
                             f"<code>{_e(targets.label(cfg['destinations'][i]))}</code>\n"
                             "Send the instruction the AI gets for this destination only. "
                             "Write <code>{language}</code> where the language name goes; if you leave it out, the language line is added for you.",
                             f"ADM_PB_D_{i}"))
        if head == "DX":
            cfg["destinations"][i].pop("prompt", None)
            config.save(cfg)
            return _res(destination_view(i), "Default prompt")
        if head == "DP":
            now = not cfg["destinations"][i].get("paused")
            cfg["destinations"][i]["paused"] = now
            config.save(cfg)
            return _res(destination_view(i), "Paused" if now else "Resumed")
        if head == "DD":
            return _res(confirm_view(i))
        gone = cfg["destinations"].pop(i)
        config.save(cfg)
        return _res(destinations_view(), f"Removed {targets.label(gone)}")
    if data == "ADM_PB_AI":
        return _res(ai_view())
    if data.startswith("ADM_PB_AP_"):
        key = data[len("ADM_PB_AP_"):]
        if key not in ai_client.PRESETS:
            return _res(ai_view())
        _, url, model = ai_client.PRESETS[key]
        old = cfg.get("ai") or {}
        same = str(old.get("base_url") or "").rstrip("/").lower() == url.lower()
        _save_ai(base_url=url, model=old.get("model", "") if same else model)
        _MODELS.pop(uid, None)
        return _res(ai_view(), ai_client.PRESETS[key][0] + " selected")
    if data == "ADM_PB_AK":
        pending[uid] = "pb_key"
        return _res(_ask("◈ <b>API key</b>\nSend the key. Your message is deleted right after.", "ADM_PB_AI"))
    if data == "ADM_PB_AU":
        pending[uid] = "pb_url"
        return _res(_ask("◈ <b>Base URL</b>\nSend the service address, e.g. <code>https://api.openai.com/v1</code>.", "ADM_PB_AI"))
    if data == "ADM_PB_AM":
        return await _show_models(uid)
    if data == "ADM_PB_AMR":
        return await _show_models(uid, force=True)
    if data.startswith("ADM_PB_AMP_"):
        page = data[len("ADM_PB_AMP_"):]
        return await _show_models(uid, int(page) if page.isdigit() else 0)
    if data.startswith("ADM_PB_AMS_"):
        idx = data[len("ADM_PB_AMS_"):]
        ids = (_MODELS.get(uid) or (0, []))[1]
        if not idx.isdigit() or int(idx) >= len(ids):
            return await _show_models(uid, force=True)
        _save_ai(model=ids[int(idx)])
        return _res(ai_view(), ids[int(idx)])
    if data == "ADM_PB_AMT":
        pending[uid] = "pb_model"
        return _res(_ask("◈ <b>Model name</b>\nSend the model name, e.g. <code>gpt-4o-mini</code>.", "ADM_PB_AM"))
    if data == "ADM_PB_AT":
        ai = cfg.get("ai") or {}
        if not ai_client.configured(ai):
            return _res(None, "Set the base URL, the key and a model first", True)
        lang = config.dest_lang(cfg, cfg["destinations"][0]) if cfg["destinations"] else cfg["language"]
        first = cfg["destinations"][0] if cfg["destinations"] else {}
        caption, err = await build_caption(cfg, "XAUUSD", "M30", lang, config.dest_prompt(first))
        if err:
            return _res(None, f"{BAD} {err}"[:190], True)
        return _res(None, f"{OK} Works", send=[caption])
    return _res(main_view())


async def handle_text(action: str, text: str, uid: int, pending: dict) -> dict:
    text = (text or "").strip()
    if action == "pb_sapi":
        up = _UPLOADS.get(uid)
        if not up or not up[0].is_file():
            _UPLOADS.pop(uid, None)
            return _res(sessions_view(f"{BAD} The uploaded file expired. Send it again."))
        parts = text.replace(",", " ").split()
        if len(parts) != 2 or not parts[0].isdigit() or not re.fullmatch(r"[0-9a-fA-F]{32}", parts[1]):
            pending[uid] = action
            return _res(_ask(f"{BAD} Send <code>api_id api_hash</code> separated by a space.", "ADM_PB_SS"))
        _UPLOADS.pop(uid, None)
        return _res(await _adopt(up[0], up[1], uid, pending, int(parts[0]), parts[1].lower()))
    if action.startswith("pb_x_"):
        n = int(action[len("pb_x_"):])
        if not text:
            return _res(_x_ask(uid, pending, n, f"{BAD} Send it as text."))
        err = _x_step_error(n, text)
        if err:
            return _res(_x_ask(uid, pending, n, err))
        vals = _XSTEP.setdefault(uid, [])[:n - 1] + [text]
        _XSTEP[uid] = vals
        if n < 4:
            return _res(_x_ask(uid, pending, n + 1, f"{OK} {X_STEPS[n - 1][0]} saved."))
        _XSTEP.pop(uid, None)
        idx = _XTARGET.pop(uid, None)
        if idx is not None:
            return await _x_attach(uid, pending, idx, vals)
        return await handle_text("pb_sec_x", " ".join(vals), uid, pending)
    back = "ADM_PB_DS" if action == "pb_add" else "ADM_PB_AI"
    if action.startswith("pb_sec_"):
        back = "ADM_PB_DA"
    if action.startswith("pb_prompt_"):
        i = int(action[len("pb_prompt_"):])
        back = f"ADM_PB_D_{i}"
    if not text:
        pending[uid] = action
        return _res(_ask(f"{BAD} Send it as text.", back))
    if action.startswith("pb_prompt_"):
        cfg = config.load()
        if i >= len(cfg["destinations"]):
            return _res(destinations_view(), send=[f"{BAD} That destination no longer exists."])
        if len(text) > PROMPT_MAX:
            pending[uid] = action
            return _res(_ask(f"{BAD} Too long ({len(text)}). Keep it under {PROMPT_MAX} characters.", back))
        cfg["destinations"][i]["prompt"] = text
        config.save(cfg)
        return _res(destination_view(i), send=[f"{OK} Prompt saved."])
    if action.startswith("pb_sec_"):
        k = action[len("pb_sec_"):]
        try:
            d = targets.parse(k, text)
        except targets.TargetError as e:
            if k == "x":
                _XSTEP[uid] = []
                return _res(_x_ask(uid, pending, 1, f"{BAD} {_e(e)} Start again."))
            pending[uid] = action
            return _res(_ask(f"{BAD} {_e(e)}", back))
        cfg = config.load()
        if any(config.same_dest(d, x) for x in cfg["destinations"]):
            return _res(destinations_view(), send=[f"{WAIT} Already in the list."])
        warn = ""
        if targets.can_check(d):
            try:
                info = await targets.check(d)
            except targets.TargetError as e:
                if k in ("x", "linkedin", "instagram", "whatsapp", "threads", "pinterest", "tumblr", "vk", "wordpress", "matrix", "mattermost") and e.status not in (0, 401):
                    info = {"name": ""}
                    warn = f"\n{WAIT} Could not verify the account ({str(e)[:120]}). Saved anyway."
                else:
                    if k == "x":
                        _XSTEP[uid] = []
                        return _res(_x_ask(uid, pending, 1, f"{BAD} {_e(str(e)[:200])}\nCheck the four values and start again."))
                    pending[uid] = action
                    return _res(_ask(f"{BAD} {_e(str(e)[:200])}\nSend the values again, or go back.", back))
            d["name"] = info.get("name", "")
        d["lang"] = cfg.get("language") or "fa"
        cfg["destinations"].append(d)
        config.save(cfg)
        return _res(destination_view(len(cfg["destinations"]) - 1), send=[f"{OK} Added {targets.label(d)}{warn}"])
    if action == "pb_add":
        d = sessions.parse_target(text.split()[0])
        if not d:
            pending[uid] = action
            return _res(_ask(f"{BAD} That is not a valid target. Invite links cannot be used.", back))
        cfg = config.load()
        if any(config.same_dest(d, x) for x in cfg["destinations"]):
            return _res(destinations_view(), send=[f"{WAIT} Already in the list."])
        d["lang"] = cfg.get("language") or "fa"
        cfg["destinations"].append(d)
        config.save(cfg)
        return _res(destination_view(len(cfg["destinations"]) - 1), send=[f"{OK} Added {targets.label(d)}"])
    if action == "pb_key":
        if len(text) < 8 or " " in text:
            pending[uid] = action
            return _res(_ask(f"{BAD} That does not look like an API key. Send it again.", back))
        _save_ai(api_key=text)
        _MODELS.pop(uid, None)
        return _res(ai_view(), send=[f"{OK} Key saved."])
    if action == "pb_url":
        if not text.lower().startswith(("https://", "http://")) or " " in text:
            pending[uid] = action
            return _res(_ask(f"{BAD} The address must start with <code>https://</code>.", back))
        _save_ai(base_url=text.rstrip("/"))
        _MODELS.pop(uid, None)
        return _res(ai_view(), send=[f"{OK} Base URL saved."])
    if action == "pb_model":
        if " " in text or len(text) > 120:
            pending[uid] = action
            return _res(_ask(f"{BAD} Send just the model name.", "ADM_PB_AM"))
        _save_ai(model=text)
        return _res(ai_view(), send=[f"{OK} Model set to {text}"])
    return _res(main_view())
