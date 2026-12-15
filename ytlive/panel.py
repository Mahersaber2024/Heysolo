# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/panel.py
import secrets
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from ai import client as ai_client
from publisher.panel import BACK, BAD, OK, ROW, WAIT, _ask, _b, _e, _res, _view

from . import config, oauth
from .models import fmt_duration
from .overlay import WIDGETS
from .runtime import get_engine

_DEV: dict[int, dict] = {}
_CRED: dict[int, str] = {}
MOD_LABELS = {
    "moderation": "Moderation", "commands": "Commands", "faq": "FAQ", "timers": "Timers", "ai_chat": "AI chat",
    "loyalty": "Points", "greeter": "Greeter", "polls": "Polls", "giveaway": "Giveaway", "quotes": "Quotes",
    "trading": "Trading tools", "alerts": "Alerts", "translate": "Translate", "recap": "Recap",
}
MOD_KEYS = ("links", "caps", "repeat", "flood", "emotes", "symbols", "scam", "impersonation")


def needs_working(data: str) -> str:
    if data == "ADM_YT_LC":
        return "Checking the authorization..."
    if data == "ADM_YT_AIT":
        return "Asking the AI..."
    if data == "ADM_YT_TS":
        return "Sending a test message..."
    return ""


def _status_icon(st: str) -> str:
    return {"live": "🔴 live", "idle": "⏳ waiting for a live stream", "paused": "⏸ paused (quota)", "error": f"{BAD} error",
            "starting": f"{WAIT} starting", "stopped": "■ stopped"}.get(st, st)


def main_view(note: str = "") -> dict:
    cfg = config.load()
    eng = get_engine()
    o = cfg["oauth"]
    lines = [note, ""] if note else []
    lines += ["▶ <b>YouTube Live Bot</b>", "Chat bot, moderation, AI answers and OBS overlays for your live stream.", ""]
    lines.append(f"{ROW} Status: {_status_icon(eng.status if eng.running else 'stopped')}")
    if eng.running and eng.live:
        lines.append(f"{ROW} Stream: <code>{_e(eng.live.title or eng.live.video_id)}</code> · {fmt_duration(eng.uptime)} · 👁 {eng.viewers}")
    if eng.running and eng.last_error:
        lines.append(f"{ROW} Last error: <code>{_e(eng.last_error[:120])}</code>")
    lines.append(f"{ROW} Account: " + (f"{OK} <code>{_e(o.get('channel_title') or o.get('channel_id') or 'connected')}</code>" if o.get("refresh_token") else "<i>not connected</i>"))
    snap = eng.quota.snapshot()
    lines.append(f"{ROW} API quota today: <code>{snap['used']}/{snap['daily']}</code>")
    on = sum(1 for k in MOD_LABELS if config.mod(cfg, k).get("enabled", True))
    lines.append(f"{ROW} Modules: <code>{on}/{len(MOD_LABELS)}</code> on · Overlay: " + (f"{OK} on" if eng.overlay.running else "off"))
    run = _b("■ Stop", "ADM_YT_OFF") if eng.running else _b("▶ Start", "ADM_YT_ON")
    rows = [
        [run, _b("Account", "ADM_YT_AC")],
        [_b("Modules", "ADM_YT_M"), _b("Moderation", "ADM_YT_MD")],
        [_b("Timers", "ADM_YT_TM"), _b("FAQ", "ADM_YT_FQ")],
        [_b("AI", "ADM_YT_AI"), _b("Overlay", "ADM_YT_OV")],
        [_b("Settings", "ADM_YT_ST"), _b("Stats", "ADM_YT_QT")],
        [_b("✉ Test message", "ADM_YT_TS")],
        [_b(f"{BACK} Back", "ADM_PANEL")],
    ]
    return _view(lines, rows)


def account_view(note: str = "") -> dict:
    cfg = config.load()
    o = cfg["oauth"]
    lines = [note, ""] if note else []
    lines += ["▶ <b>Account</b>",
              "Create an OAuth client of type <b>TVs and Limited Input devices</b> in Google Cloud Console, enable <b>YouTube Data API v3</b>, then enter its client id and secret here.", ""]
    lines.append(f"{ROW} Client id: " + (f"<code>…{_e(o['client_id'][-12:])}</code>" if o.get("client_id") else "<i>not set</i>"))
    lines.append(f"{ROW} Client secret: " + ("set" if o.get("client_secret") else "<i>not set</i>"))
    lines.append(f"{ROW} Login: " + (f"{OK} <code>{_e(o.get('channel_title') or o.get('channel_id') or 'connected')}</code>" if o.get("refresh_token") else "<i>not logged in</i>"))
    rows = [[_b("✎ Client id", "ADM_YT_CID"), _b("✎ Client secret", "ADM_YT_CSE")]]
    rows.append([_b("◉ Log in with Google" if not o.get("refresh_token") else "◉ Log in again", "ADM_YT_LG")])
    if o.get("refresh_token"):
        rows.append([_b("✕ Log out", "ADM_YT_LO")])
    rows.append([_b(f"{BACK} Back", "ADM_YT")])
    return _view(lines, rows)


def login_view(dev: dict) -> dict:
    lines = ["▶ <b>Google login</b>", "",
             f"1. Open <code>{_e(dev['url'])}</code> on any device",
             f"2. Enter this code: <code>{_e(dev['user_code'])}</code>",
             "3. Choose the YouTube account the bot should use, then allow access.",
             "4. Come back and press the button.", "",
             "Tip: use a second Google account/channel for the bot, add it as a moderator of your channel, and it will not post under your own name."]
    return _view(lines, [[_b("✔ I authorized", "ADM_YT_LC")], [_b(f"{BACK} Back", "ADM_YT_AC")]])


def modules_view() -> dict:
    cfg = config.load()
    rows, row = [], []
    for key, label in MOD_LABELS.items():
        on = config.mod(cfg, key).get("enabled", True)
        row.append(_b(f"{OK if on else '✖'} {label}", f"ADM_YT_MT_{key}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_b(f"{BACK} Back", "ADM_YT")])
    return _view(["▶ <b>Modules</b>", "Tap to switch a module on or off. Changes apply within seconds."], rows)


def moderation_view(note: str = "") -> dict:
    cfg = config.load()
    m = config.mod(cfg, "moderation")
    lines = [note, ""] if note else []
    lines += ["▶ <b>Moderation</b>", f"Bad words: <code>{len(m.get('badwords') or [])}</code> · max bans/hour: <code>{m.get('max_bans_per_hour')}</code>",
              "Scam/impersonation → delete + permanent ban. Other rules → delete, then timeouts on repeats.", ""]
    rows, row = [], []
    for key in MOD_KEYS:
        on = (m.get(key) or {}).get("on", True)
        row.append(_b(f"{OK if on else '✖'} {key}", f"ADM_YT_MDT_{key}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_b("＋ Bad words", "ADM_YT_MDB"), _b("✕ Clear bad words", "ADM_YT_MDC")])
    rows.append([_b(f"{BACK} Back", "ADM_YT")])
    return _view(lines, rows)


def timers_view(note: str = "") -> dict:
    cfg = config.load()
    t = config.mod(cfg, "timers")
    lines = [note, ""] if note else []
    lines += ["▶ <b>Timers</b>", f"Every <code>{t.get('interval_min')}</code> min, if at least <code>{t.get('min_chat_lines')}</code> chat lines passed. The text <code>motivation</code> asks the AI for a short line.",
              "Placeholders: {bot} {viewers} {uptime} {r}", ""]
    rows = []
    for i, it in enumerate(t.get("items") or []):
        lines.append(f"{i + 1}. {OK if it.get('on', True) else '✖'} {_e(str(it.get('text'))[:80])}")
        rows.append([_b(f"{OK if it.get('on', True) else '✖'} {i + 1}", f"ADM_YT_TMT_{i}"), _b(f"✕ {i + 1}", f"ADM_YT_TMD_{i}")])
    rows.append([_b("＋ Add", "ADM_YT_TMA"), _b("✎ Interval", "ADM_YT_TMI")])
    rows.append([_b(f"{BACK} Back", "ADM_YT")])
    return _view(lines, rows)


def faq_view(note: str = "") -> dict:
    cfg = config.load()
    f = config.mod(cfg, "faq")
    lines = [note, ""] if note else []
    lines += ["▶ <b>FAQ</b>", "When a chat message contains one of the keywords, the bot answers (no AI cost).", ""]
    rows = []
    for i, it in enumerate(f.get("items") or []):
        lines.append(f"{i + 1}. <code>{_e(', '.join(it.get('keys') or [])[:40])}</code> → {_e(str(it.get('answer'))[:70])}")
        rows.append([_b(f"✕ {i + 1}", f"ADM_YT_FQD_{i}")])
    rows.append([_b("＋ Add", "ADM_YT_FQA")])
    rows.append([_b(f"{BACK} Back", "ADM_YT")])
    return _view(lines, rows)


def ai_view(note: str = "") -> dict:
    cfg = config.load()
    own = cfg.get("ai") or {}
    ai = config.ai_cfg(cfg)
    lines = [note, ""] if note else []
    lines += ["▶ <b>AI</b>", "By default the bot reuses the AI of Public Poster. You can set a separate one here.", ""]
    if ai_client.configured(ai):
        src = "own" if own.get("base_url") else "Public Poster"
        lines.append(f"{ROW} Using: <code>{_e(ai['model'])}</code> · {_e(ai_client.provider_name(ai['base_url']))} ({src})")
    else:
        lines.append(f"{ROW} <i>not set · AI answers are off</i>")
    rows = [[_b("✎ Base URL", "ADM_YT_AIU"), _b("✎ Key", "ADM_YT_AIK")], [_b("✎ Model", "ADM_YT_AIM"), _b("◉ Test", "ADM_YT_AIT")]]
    if own:
        rows.append([_b("↺ Use Public Poster AI", "ADM_YT_AIC")])
    rows.append([_b(f"{BACK} Back", "ADM_YT")])
    return _view(lines, rows)


def overlay_view(note: str = "") -> dict:
    cfg = config.load()
    eng = get_engine()
    ov = cfg["overlay"]
    lines = [note, ""] if note else []
    lines += ["▶ <b>OBS overlays</b>", f"Server: {OK + ' running' if eng.overlay.running else 'off'} on <code>{_e(ov['host'])}:{ov['port']}</code>",
              "Add each link in OBS as a <b>Browser Source</b> (transparent background). If the bot runs on a server, open a tunnel from your PC: <code>ssh -L %s:localhost:%s user@SERVER</code>" % (ov["port"], ov["port"]), ""]
    for w, u in eng.overlay.urls().items():
        lines.append(f"{ROW} {w}: <code>{_e(u)}</code>")
    rows = [[_b("Turn off" if ov.get("enabled") else "▶ Turn on", "ADM_YT_OVT"), _b("↻ New token", "ADM_YT_OVR")], [_b(f"{BACK} Back", "ADM_YT")]]
    return _view(lines, rows)


def settings_view(note: str = "") -> dict:
    cfg = config.load()
    lines = [note, ""] if note else []
    lines += ["▶ <b>Settings</b>", f"{ROW} Bot name: <code>{_e(cfg['bot_name'])}</code> (viewers mention it as @{_e(cfg['bot_name'])})",
              f"{ROW} Language: <code>{cfg['language']}</code>", f"{ROW} Video id: <code>{_e(cfg['video_id'] or 'auto-detect')}</code>",
              f"{ROW} Attach to upcoming (practice) streams: {OK + ' yes' if cfg['attach_upcoming'] else 'no'}"]
    rows = [[_b("✎ Bot name", "ADM_YT_STN"), _b("🌐 Language", "ADM_YT_STL")],
            [_b("✎ Video id", "ADM_YT_STV"), _b("Upcoming: " + ("on" if cfg["attach_upcoming"] else "off"), "ADM_YT_STU")],
            [_b(f"{BACK} Back", "ADM_YT")]]
    return _view(lines, rows)


def stats_view() -> dict:
    eng = get_engine()
    snap = eng.quota.snapshot()
    lines = ["▶ <b>Stats</b>", f"{ROW} API quota: <code>{snap['used']}/{snap['daily']}</code> (poll {snap['poll']}, write {snap['write']}, other {snap['other']}) · resets in {fmt_duration(snap['reset_in'])}"]
    if snap["exhausted"]:
        lines.append(f"{BAD} quota exhausted")
    lines.append(f"{ROW} This session: msgs <code>{eng.counters['msgs']}</code>, sent <code>{eng.counters['sent']}</code>, AI <code>{eng.counters['ai']}</code>, mod actions <code>{eng.counters['actions']}</code>")
    lines.append(f"{ROW} Users known: <code>{eng.store.user_count()}</code>")
    lines.append("")
    for s in eng.store.streams(5):
        dur = (s.get("ended") or time.time()) - (s.get("started") or time.time())
        lines.append(f"• {_e(str(s.get('title') or s.get('video_id'))[:40])} · {fmt_duration(dur)} · 👁 {s.get('peak_viewers')} · 💬 {s.get('msgs') or 0}")
    return _view(lines, [[_b("↻ Refresh", "ADM_YT_QT")], [_b(f"{BACK} Back", "ADM_YT")]])


def _save(mut) -> None:
    config.update(mut)
    get_engine().invalidate()


async def handle_callback(data: str, uid: int, pending: dict) -> dict:
    eng = get_engine()
    cfg = config.load()
    if data == "ADM_YT":
        return _res(main_view())
    if data == "ADM_YT_ON":
        if not cfg["oauth"].get("refresh_token"):
            return _res(account_view(f"{BAD} Log in first."), "Log in first", True)
        _save(lambda c: c.update(enabled=True))
        await eng.start()
        return _res(main_view(f"{OK} Started"))
    if data == "ADM_YT_OFF":
        _save(lambda c: c.update(enabled=False))
        await eng.stop()
        return _res(main_view("Stopped"))
    if data == "ADM_YT_AC":
        return _res(account_view())
    if data == "ADM_YT_CID":
        pending[uid] = "yt_cid"
        return _res(_ask("▶ <b>Client id</b>\nSend the OAuth client id (ends with .apps.googleusercontent.com).", "ADM_YT_AC"))
    if data == "ADM_YT_CSE":
        pending[uid] = "yt_csec"
        return _res(_ask("▶ <b>Client secret</b>\nSend the client secret. Your message is deleted right after.", "ADM_YT_AC"))
    if data == "ADM_YT_LG":
        o = cfg["oauth"]
        if not (o.get("client_id") and o.get("client_secret")):
            return _res(account_view(f"{BAD} Set the client id and secret first."), "Set the client id and secret first", True)
        try:
            dev = await oauth.start_device(o["client_id"])
        except oauth.OAuthError as e:
            return _res(account_view(f"{BAD} {_e(e)}"))
        _DEV[uid] = dev
        return _res(login_view(dev))
    if data == "ADM_YT_LC":
        dev = _DEV.get(uid)
        o = cfg["oauth"]
        if not dev or time.time() > dev["expires_at"]:
            _DEV.pop(uid, None)
            return _res(account_view(f"{BAD} The code expired. Start the login again."))
        try:
            tok = await oauth.poll_device(o["client_id"], o["client_secret"], dev["device_code"])
        except oauth.OAuthError as e:
            _DEV.pop(uid, None)
            return _res(account_view(f"{BAD} {_e(e)}"))
        if not tok:
            return _res(login_view(dev), "Not authorized yet - finish step 3 first", True)
        _DEV.pop(uid, None)
        _save(lambda c: c["oauth"].update(refresh_token=tok.get("refresh_token") or c["oauth"].get("refresh_token", ""), channel_id="", channel_title=""))
        eng.api._token = ""
        try:
            ch = await eng.api.my_channel()
            _save(lambda c: c["oauth"].update(channel_id=ch["id"], channel_title=ch["title"]))
        except Exception as e:
            return _res(account_view(f"{OK} Logged in, but the channel lookup failed: {_e(str(e)[:120])}"))
        return _res(account_view(f"{OK} Logged in as <b>{_e(ch['title'])}</b>"))
    if data == "ADM_YT_LO":
        await eng.stop()
        _save(lambda c: c["oauth"].update(refresh_token="", channel_id="", channel_title="") or c.update(enabled=False))
        return _res(account_view("Logged out"))
    if data == "ADM_YT_M":
        return _res(modules_view())
    if data.startswith("ADM_YT_MT_"):
        key = data[len("ADM_YT_MT_"):]
        if key in MOD_LABELS:
            _save(lambda c: c["modules"][key].update(enabled=not c["modules"][key].get("enabled", True)))
        return _res(modules_view())
    if data == "ADM_YT_MD":
        return _res(moderation_view())
    if data.startswith("ADM_YT_MDT_"):
        key = data[len("ADM_YT_MDT_"):]
        if key in MOD_KEYS:
            _save(lambda c: c["modules"]["moderation"][key].update(on=not c["modules"]["moderation"][key].get("on", True)))
        return _res(moderation_view())
    if data == "ADM_YT_MDB":
        pending[uid] = "yt_bad"
        return _res(_ask("▶ <b>Bad words</b>\nSend words separated by commas or new lines.", "ADM_YT_MD"))
    if data == "ADM_YT_MDC":
        _save(lambda c: c["modules"]["moderation"].update(badwords=[]))
        return _res(moderation_view("Cleared"))
    if data == "ADM_YT_TM":
        return _res(timers_view())
    if data == "ADM_YT_TMA":
        pending[uid] = "yt_tm_add"
        return _res(_ask("▶ <b>Timer message</b>\nSend the text the bot should post periodically (or <code>motivation</code>).", "ADM_YT_TM"))
    if data == "ADM_YT_TMI":
        pending[uid] = "yt_tm_int"
        return _res(_ask("▶ <b>Interval</b>\nSend the minutes between timer messages (3 to 120).", "ADM_YT_TM"))
    if data.startswith("ADM_YT_TMT_") or data.startswith("ADM_YT_TMD_"):
        i = data.rsplit("_", 1)[1]
        items = cfg["modules"]["timers"]["items"]
        if i.isdigit() and int(i) < len(items):
            idx = int(i)
            if data.startswith("ADM_YT_TMT_"):
                _save(lambda c: c["modules"]["timers"]["items"][idx].update(on=not c["modules"]["timers"]["items"][idx].get("on", True)))
            else:
                _save(lambda c: c["modules"]["timers"]["items"].pop(idx))
        return _res(timers_view())
    if data == "ADM_YT_FQ":
        return _res(faq_view())
    if data == "ADM_YT_FQA":
        pending[uid] = "yt_fq_add"
        return _res(_ask("▶ <b>FAQ</b>\nSend: <code>keyword1, keyword2 | answer</code>", "ADM_YT_FQ"))
    if data.startswith("ADM_YT_FQD_"):
        i = data[len("ADM_YT_FQD_"):]
        if i.isdigit() and int(i) < len(cfg["modules"]["faq"]["items"]):
            idx = int(i)
            _save(lambda c: c["modules"]["faq"]["items"].pop(idx))
        return _res(faq_view())
    if data == "ADM_YT_AI":
        return _res(ai_view())
    if data == "ADM_YT_AIU":
        pending[uid] = "yt_aiu"
        return _res(_ask("▶ <b>Base URL</b>\nSend the service address, e.g. <code>https://api.openai.com/v1</code>.", "ADM_YT_AI"))
    if data == "ADM_YT_AIK":
        pending[uid] = "yt_aik"
        return _res(_ask("▶ <b>API key</b>\nSend the key. Your message is deleted right after.", "ADM_YT_AI"))
    if data == "ADM_YT_AIM":
        pending[uid] = "yt_aim"
        return _res(_ask("▶ <b>Model</b>\nSend the model name, e.g. <code>gpt-4o-mini</code>.", "ADM_YT_AI"))
    if data == "ADM_YT_AIC":
        _save(lambda c: c.update(ai={}))
        return _res(ai_view("Using the Public Poster AI"))
    if data == "ADM_YT_AIT":
        ai = config.ai_cfg(cfg)
        if not ai_client.configured(ai):
            return _res(ai_view(f"{BAD} Set the base URL, key and model first."))
        try:
            out = await ai_client.chat_messages(ai, [{"role": "system", "content": config.persona(cfg)}, {"role": "user", "content": "Say hello to the chat in one short sentence."}], temperature=0.7, timeout=40, max_tokens=80)
        except ai_client.AIError as e:
            return _res(ai_view(f"{BAD} {_e(str(e)[:160])}"))
        return _res(ai_view(f"{OK} Works: {_e(out[:160])}"))
    if data == "ADM_YT_OV":
        return _res(overlay_view())
    if data == "ADM_YT_OVT":
        on = not cfg["overlay"].get("enabled", True)
        _save(lambda c: c["overlay"].update(enabled=on))
        if on:
            await eng.overlay.start()
        else:
            await eng.overlay.stop()
        return _res(overlay_view())
    if data == "ADM_YT_OVR":
        _save(lambda c: c["overlay"].update(token=secrets.token_urlsafe(12)))
        return _res(overlay_view("New token set. Update the links in OBS."))
    if data == "ADM_YT_ST":
        return _res(settings_view())
    if data == "ADM_YT_STN":
        pending[uid] = "yt_name"
        return _res(_ask("▶ <b>Bot name</b>\nSend the name viewers will mention (letters and digits, up to 20).", "ADM_YT_ST"))
    if data == "ADM_YT_STV":
        pending[uid] = "yt_vid"
        return _res(_ask("▶ <b>Video id</b>\nSend the video id or link of the stream, or <code>auto</code> to detect it.", "ADM_YT_ST"))
    if data == "ADM_YT_STL":
        _save(lambda c: c.update(language="en" if c.get("language") == "fa" else "fa"))
        return _res(settings_view())
    if data == "ADM_YT_STU":
        _save(lambda c: c.update(attach_upcoming=not c.get("attach_upcoming", True)))
        return _res(settings_view())
    if data == "ADM_YT_QT":
        return _res(stats_view())
    if data == "ADM_YT_TS":
        if not (eng.running and eng.live):
            return _res(main_view(f"{BAD} The bot is not attached to a live stream yet."), "Not live yet", True)
        eng.say(f"🤖 {eng.bot_name}: test ✔", 0)
        return _res(main_view(f"{OK} Test message queued"))
    return _res(main_view())


def _video_id(text: str) -> str:
    import re
    m = re.search(r"(?:v=|youtu\.be/|live/)([\w-]{11})", text)
    if m:
        return m.group(1)
    return text if re.fullmatch(r"[\w-]{11}", text) else ""


async def handle_text(action: str, text: str, uid: int, pending: dict) -> dict:
    text = (text or "").strip()
    back = {"yt_cid": "ADM_YT_AC", "yt_csec": "ADM_YT_AC", "yt_name": "ADM_YT_ST", "yt_vid": "ADM_YT_ST", "yt_bad": "ADM_YT_MD",
            "yt_tm_add": "ADM_YT_TM", "yt_tm_int": "ADM_YT_TM", "yt_fq_add": "ADM_YT_FQ"}.get(action, "ADM_YT_AI")
    if not text:
        pending[uid] = action
        return _res(_ask(f"{BAD} Send it as text.", back))
    if action == "yt_cid":
        if ".apps.googleusercontent.com" not in text:
            pending[uid] = action
            return _res(_ask(f"{BAD} That does not look like a client id (it ends with .apps.googleusercontent.com).", back))
        _save(lambda c: c["oauth"].update(client_id=text))
        return _res(account_view(f"{OK} Client id saved."))
    if action == "yt_csec":
        _save(lambda c: c["oauth"].update(client_secret=text))
        return _res(account_view(f"{OK} Client secret saved."))
    if action == "yt_name":
        name = "".join(ch for ch in text if ch.isalnum() or ch == "_")[:20]
        if not name:
            pending[uid] = action
            return _res(_ask(f"{BAD} Use letters, digits or underscore.", back))
        _save(lambda c: c.update(bot_name=name))
        return _res(settings_view(f"{OK} Saved."))
    if action == "yt_vid":
        vid = "" if text.lower() == "auto" else _video_id(text)
        if text.lower() != "auto" and not vid:
            pending[uid] = action
            return _res(_ask(f"{BAD} I could not find a video id in that.", back))
        _save(lambda c: c.update(video_id=vid))
        return _res(settings_view(f"{OK} Saved."))
    if action == "yt_bad":
        words = [w.strip() for w in text.replace("\n", ",").split(",") if w.strip()]
        _save(lambda c: c["modules"]["moderation"].update(badwords=sorted(set(c["modules"]["moderation"].get("badwords") or []) | set(words))[:500]))
        return _res(moderation_view(f"{OK} Added {len(words)}."))
    if action == "yt_tm_add":
        _save(lambda c: c["modules"]["timers"]["items"].append({"text": text[:180], "on": True}))
        return _res(timers_view(f"{OK} Added."))
    if action == "yt_tm_int":
        if not text.isdigit() or not 3 <= int(text) <= 120:
            pending[uid] = action
            return _res(_ask(f"{BAD} Send a number between 3 and 120.", back))
        _save(lambda c: c["modules"]["timers"].update(interval_min=int(text)))
        return _res(timers_view(f"{OK} Saved."))
    if action == "yt_fq_add":
        keys, _, answer = text.partition("|")
        keys = [k.strip() for k in keys.split(",") if k.strip()]
        if not keys or not answer.strip():
            pending[uid] = action
            return _res(_ask(f"{BAD} Use: <code>keyword1, keyword2 | answer</code>", back))
        _save(lambda c: c["modules"]["faq"]["items"].append({"keys": keys, "answer": answer.strip()[:170]}))
        return _res(faq_view(f"{OK} Added."))
    if action == "yt_aiu":
        if not text.lower().startswith(("https://", "http://")):
            pending[uid] = action
            return _res(_ask(f"{BAD} The address must start with https://", back))
        _save(lambda c: c["ai"].update(base_url=text.rstrip("/")))
        return _res(ai_view(f"{OK} Saved."))
    if action == "yt_aik":
        _save(lambda c: c["ai"].update(api_key=text))
        return _res(ai_view(f"{OK} Key saved."))
    if action == "yt_aim":
        _save(lambda c: c["ai"].update(model=text))
        return _res(ai_view(f"{OK} Saved."))
    return _res(main_view())
