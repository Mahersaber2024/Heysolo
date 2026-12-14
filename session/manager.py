# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: session/manager.py
import asyncio
import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path

log = logging.getLogger("session")

BASE = Path(__file__).resolve().parent / "data"
INDEX = BASE / "sessions.json"
CAPTION_LIMIT = 1024

_lock = threading.RLock()
_logins: dict[int, dict] = {}
_send_locks: dict[str, asyncio.Lock] = {}


class SessionError(Exception):
    pass


class NeedApiError(SessionError):
    pass


def _tl():
    try:
        import telethon
    except ImportError as e:
        raise SessionError("Telethon is not installed. Run: pip install telethon") from e
    return telethon


def _prepare() -> None:
    BASE.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(BASE, 0o700)
    except OSError:
        pass


def _load() -> dict:
    with _lock:
        try:
            data = json.loads(INDEX.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    data.setdefault("sessions", {})
    data.setdefault("active", "")
    return data


def _save(data: dict) -> None:
    _prepare()
    with _lock:
        tmp = INDEX.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, INDEX)


def list_sessions() -> list[dict]:
    data = _load()
    out = []
    for name, meta in sorted(data["sessions"].items()):
        item = dict(meta)
        item["name"] = name
        item["active"] = (name == data["active"])
        item["file"] = (BASE / f"{name}.session").exists()
        out.append(item)
    return out


def get_session(name: str) -> dict | None:
    for s in list_sessions():
        if s["name"] == name:
            return s
    return None


def active_name() -> str:
    data = _load()
    name = data.get("active") or ""
    return name if name in data["sessions"] else ""


def set_active(name: str) -> bool:
    data = _load()
    if name not in data["sessions"]:
        return False
    data["active"] = name
    _save(data)
    return True


def delete_session(name: str) -> bool:
    data = _load()
    if name not in data["sessions"]:
        return False
    data["sessions"].pop(name, None)
    if data["active"] == name:
        data["active"] = next(iter(data["sessions"]), "")
    _save(data)
    for ext in (".session", ".session-journal"):
        try:
            (BASE / f"{name}{ext}").unlink(missing_ok=True)
        except OSError as e:
            log.warning("Could not delete %s%s: %s", name, ext, e)
    return True


def last_api() -> tuple[int, str] | None:
    sessions = _load()["sessions"]
    for name in sorted(sessions, key=lambda n: sessions[n].get("added", 0), reverse=True):
        meta = sessions[name]
        if meta.get("api_id") and meta.get("api_hash"):
            return int(meta["api_id"]), str(meta["api_hash"])
    return None


def parse_target(raw: str) -> dict | None:
    t = (raw or "").strip()
    if not t:
        return None
    m = re.match(r"^(?:https?://)?t\.me/c/(\d+)(?:/(\d+))?", t, re.I)
    if m:
        return {"peer": int("-100" + m.group(1)), "topic": int(m.group(2)) if m.group(2) else None}
    if re.match(r"^(?:https?://)?t\.me/(?:\+|joinchat/)", t, re.I):
        return None
    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z][A-Za-z0-9_]{3,})", t, re.I)
    if m:
        return {"peer": "@" + m.group(1), "topic": None}
    m = re.match(r"^@([A-Za-z][A-Za-z0-9_]{3,})$", t)
    if m:
        return {"peer": "@" + m.group(1), "topic": None}
    m = re.match(r"^(-?\d{5,})(?::(\d+))?$", t)
    if m:
        return {"peer": int(m.group(1)), "topic": int(m.group(2)) if m.group(2) else None}
    return None


def target_label(dest: dict) -> str:
    base = str(dest.get("peer"))
    return f"{base}:{dest['topic']}" if dest.get("topic") else base


def _rm_tmp(path: Path) -> None:
    for ext in (".session", ".session-journal"):
        try:
            Path(str(path) + ext).unlink(missing_ok=True)
        except OSError:
            pass


async def cancel_login(uid: int) -> None:
    st = _logins.pop(uid, None)
    if st:
        try:
            await st["client"].disconnect()
        except Exception:
            pass
        _rm_tmp(st["tmp"])


async def begin_login(uid: int, api_id: int, api_hash: str, phone: str) -> str:
    tl = _tl()
    await cancel_login(uid)
    _prepare()
    digits = re.sub(r"\D", "", phone)
    if not digits:
        raise SessionError("Phone number is not valid.")
    name = "s" + digits
    last: Exception | None = None
    tmp = BASE / f"_login_{uid}"
    for v6 in (True, False):
        _rm_tmp(tmp)
        client = tl.TelegramClient(str(tmp), int(api_id), api_hash, use_ipv6=v6, timeout=10, connection_retries=1)
        try:
            await asyncio.wait_for(client.connect(), 25)
            sent = await asyncio.wait_for(client.send_code_request("+" + digits), 25)
        except Exception as e:
            last = e
            log.warning("Login: %s connection failed: %s %s", "IPv6" if v6 else "IPv4", e.__class__.__name__, e)
            try:
                await client.disconnect()
            except Exception:
                pass
            continue
        log.warning("Login: code requested over %s, type=%s", "IPv6" if v6 else "IPv4",
                    sent.type.__class__.__name__ if getattr(sent, "type", None) is not None else "?")
        _logins[uid] = {"client": client, "name": name, "phone": "+" + digits, "api_id": int(api_id),
                        "api_hash": api_hash, "hash": sent.phone_code_hash, "at": time.time(), "ipv6": v6,
                        "tmp": tmp}
        return name
    _rm_tmp(tmp)
    raise SessionError(f"could not reach Telegram ({last.__class__.__name__}: {last}). Check the server network.")


async def _finish(uid: int) -> dict:
    st = _logins.pop(uid)
    client = st["client"]
    try:
        me = await client.get_me()
        label = (getattr(me, "username", "") or getattr(me, "first_name", "") or st["phone"])
    finally:
        await client.disconnect()
    for ext in (".session", ".session-journal"):
        try:
            os.replace(Path(str(st["tmp"]) + ext), BASE / f"{st['name']}{ext}")
        except OSError:
            pass
    data = _load()
    data["sessions"][st["name"]] = {"phone": st["phone"], "api_id": st["api_id"], "api_hash": st["api_hash"],
                                    "label": str(label), "added": int(time.time()),
                                    "ipv6": bool(st.get("ipv6", True))}
    if not data["active"]:
        data["active"] = st["name"]
    _save(data)
    try:
        os.chmod(BASE / f"{st['name']}.session", 0o600)
    except OSError:
        pass
    return {"name": st["name"], "label": str(label)}


async def submit_code(uid: int, code: str) -> str:
    tl = _tl()
    st = _logins.get(uid)
    if not st:
        raise SessionError("No login in progress. Start again.")
    digits = re.sub(r"\D", "", code)
    try:
        await st["client"].sign_in(phone=st["phone"], code=digits, phone_code_hash=st["hash"])
    except tl.errors.SessionPasswordNeededError:
        return "password"
    except (tl.errors.PhoneCodeInvalidError, tl.errors.PhoneCodeExpiredError) as e:
        raise SessionError("That code is wrong or expired.") from e
    await _finish(uid)
    return "ok"


async def submit_password(uid: int, password: str) -> dict:
    tl = _tl()
    st = _logins.get(uid)
    if not st:
        raise SessionError("No login in progress. Start again.")
    try:
        await st["client"].sign_in(password=password)
    except tl.errors.PasswordHashInvalidError as e:
        raise SessionError("Wrong 2FA password.") from e
    return await _finish(uid)


def _client_for(name: str):
    tl = _tl()
    meta = _load()["sessions"].get(name)
    if not meta:
        raise SessionError("Session not found.")
    return tl.TelegramClient(str(BASE / name), int(meta["api_id"]), meta["api_hash"], use_ipv6=bool(meta.get("ipv6", True)), timeout=15, connection_retries=3)


async def send(name: str, dest: dict, text: str = "", photo: Path | None = None) -> None:
    lock = _send_locks.setdefault(name, asyncio.Lock())
    async with lock:
        client = _client_for(name)
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise SessionError("This session is logged out. Add it again.")
            peer = dest["peer"]
            try:
                entity = await client.get_entity(peer)
            except ValueError:
                await client.get_dialogs()
                entity = await client.get_entity(peer)
            topic = dest.get("topic") or None
            if photo is not None:
                await client.send_file(entity, str(photo), caption=text[:CAPTION_LIMIT], reply_to=topic)
            else:
                await client.send_message(entity, text[:4096], reply_to=topic)
        finally:
            await client.disconnect()


EXTRA_DIRS = [Path(p) for p in os.environ.get("HEYSOLO_SESSION_DIRS", "").split(os.pathsep) if p.strip()]


def _search_dirs() -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for d in [BASE, BASE.parent, *EXTRA_DIRS]:
        try:
            key = d.resolve()
        except OSError:
            continue
        if key not in seen and d.is_dir():
            seen.add(key)
            out.append(d)
    return out


def discover() -> list[dict]:
    known = _load()["sessions"]
    found: dict[str, dict] = {}
    for d in _search_dirs():
        for f in sorted(d.glob("*.session")):
            name = f.stem
            if name.startswith("_login_") or safe_name(name) in known or name in found:
                continue
            try:
                size = f.stat().st_size
            except OSError:
                continue
            found[name] = {"name": name, "path": f, "size": size}
    return list(found.values())


def safe_name(raw: str) -> str:
    stem = re.sub(r"\.session(-journal)?$", "", raw or "", flags=re.I)
    stem = re.sub(r"[^\w\-]", "_", stem, flags=re.A)[:30].strip("_")
    return stem or "session"


def session_kind(path: Path) -> str:
    import sqlite3
    try:
        con = sqlite3.connect(str(path), timeout=5)
        try:
            tables = {r[0] for r in con.execute("select name from sqlite_master where type='table'")}
        finally:
            con.close()
    except sqlite3.Error:
        return ""
    if "peers" in tables:
        return "pyrogram"
    if {"sessions", "entities"} <= tables:
        return "telethon"
    return ""


def adopt_file(src: Path, raw_name: str, api_id: int | None = None, api_hash: str | None = None) -> dict:
    kind = session_kind(src)
    if kind == "pyrogram":
        raise SessionError("This is a Pyrogram session. Only Telethon .session files are supported.")
    if kind != "telethon":
        raise SessionError("This is not a valid Telethon .session file.")
    if not (api_id and api_hash):
        known = last_api()
        if not known:
            raise NeedApiError("api_id and api_hash are needed for this session.")
        api_id, api_hash = known
    _prepare()
    name = safe_name(raw_name)
    dst = BASE / f"{name}.session"
    if src.resolve() != dst.resolve():
        shutil.move(str(src), str(dst))
        journal = src.with_name(src.name + "-journal")
        if journal.exists():
            shutil.move(str(journal), str(BASE / f"{name}.session-journal"))
    try:
        os.chmod(dst, 0o600)
    except OSError:
        pass
    data = _load()
    data["sessions"][name] = {"phone": "", "api_id": int(api_id), "api_hash": str(api_hash), "label": "",
                              "added": int(time.time()), "ipv6": False, "imported": True}
    if not data["active"]:
        data["active"] = name
    _save(data)
    return {"name": name}


def import_session(name: str, api_id: int | None = None, api_hash: str | None = None) -> dict:
    src = next((x["path"] for x in discover() if x["name"] == name), None)
    if src is None:
        raise SessionError("No unregistered .session file with that name.")
    return adopt_file(src, name, api_id, api_hash)


async def test_session(name: str) -> dict:
    tl = _tl()
    meta = _load()["sessions"].get(name)
    if not meta:
        raise SessionError("Session not found.")
    if not (BASE / f"{name}.session").exists():
        return {"name": name, "ok": False, "error": "session file is missing"}
    lock = _send_locks.setdefault(name, asyncio.Lock())
    async with lock:
        first = bool(meta.get("ipv6", True))
        last = ""
        for v6 in (first, not first):
            client = tl.TelegramClient(str(BASE / name), int(meta["api_id"]), meta["api_hash"],
                                       use_ipv6=v6, timeout=10, connection_retries=1)
            t0 = time.monotonic()
            me = None
            try:
                await asyncio.wait_for(client.connect(), 25)
                if not await asyncio.wait_for(client.is_user_authorized(), 25):
                    return {"name": name, "ok": False, "error": "logged out or revoked, add it again"}
                me = await asyncio.wait_for(client.get_me(), 25)
            except Exception as e:
                last = f"{e.__class__.__name__}: {e}"
            finally:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            if me is None:
                continue
            label = str(getattr(me, "username", "") or getattr(me, "first_name", "") or "")
            data = _load()
            item = data["sessions"].get(name)
            if item is not None:
                item["ipv6"] = v6
                item["label"] = label or item.get("label", "")
                if not item.get("phone") and getattr(me, "phone", None):
                    item["phone"] = "+" + str(me.phone)
                _save(data)
            return {"name": name, "ok": True, "label": label, "id": me.id,
                    "ms": int((time.monotonic() - t0) * 1000)}
        return {"name": name, "ok": False, "error": last or "could not connect"}
