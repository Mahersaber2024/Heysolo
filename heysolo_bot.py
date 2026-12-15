# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: heysolo_bot.py
import asyncio
import functools
import html
import json
import logging
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from dataclasses import dataclass, field
from pathlib import Path
import os
import glob
import shutil
import time
import subprocess
import threading
import uuid
import concurrent.futures

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonCommands, ReplyKeyboardMarkup, Update, WebAppInfo
from telegram.constants import ParseMode
from telegram.error import BadRequest, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.request import HTTPXRequest
from telegram.ext import (
    AIORateLimiter,
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("heysolo_bot")

for _noisy in ("httpx", "httpcore", "telegram", "telegram.ext", "telegram.bot", "apscheduler"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

import heysolo_settings as settings
from publisher import watch_public, register_admin_handlers as register_public_admin
from publisher import panel as public_panel
from publisher import targets as public_targets
from publisher import watcher as public_watcher
from ytlive import panel as yt_panel
from ytlive import runtime as yt_runtime
import language as L
import logger_bot
import ea_settings
from db import database as heysolo_db
from prop import notifications as prop_notifications
from copier import server as copier_server
from copier import panel as copier_panel
from biasfeed import server as bias_server
from biasfeed import panel as bias_panel
from backup import panel as backup_panel
from dashboard_web import server as dash_server
from prop.plan_prop import format_prop_panel_message as _format_prop_panel_message
from prop.plan_settings import format_settings_panel_message as _format_settings_panel_message
from prop.plan_status import (
    format_status_panel_message as _format_status_panel_message,
    link_button_label as _link_button_label,
    link_headline as _link_headline,
)

BOT_TOKEN = settings.get_bot_token()
CHAT_ID = settings.get_chat_id()
_threads = settings.get_threads()
THREAD_BIAS, THREAD_TRADE, THREAD_LOG, THREAD_RESULT, THREAD_ALERT, THREAD_PUBLIC, THREAD_ANALYSIS = (
    _threads.get("bias") or None, _threads.get("trade") or None,
    _threads.get("log") or None, _threads.get("result") or None,
    _threads.get("alert") or None, _threads.get("public") or None,
    _threads.get("analysis") or None,
)
OUTBOX_POLL_SECONDS = settings.get_outbox_poll_seconds()


_COMMON_GLOB_PATTERNS = [
    "/home/*/*/*/drive_c/users/*/AppData/Roaming/MetaQuotes/Terminal/Common/Files",
    "/home/*/.wine/drive_c/users/*/AppData/Roaming/MetaQuotes/Terminal/Common/Files",
    "/root/.wine/drive_c/users/*/AppData/Roaming/MetaQuotes/Terminal/Common/Files",
]

def find_common_files_candidates() -> list[Path]:
    found = []
    for pattern in _COMMON_GLOB_PATTERNS:
        for p in glob.glob(pattern):
            pp = Path(p)
            if pp.is_dir():
                found.append(pp)
    found.sort(key=lambda pp: pp.stat().st_mtime, reverse=True)
    return found

DEFAULT_MOUNT_POINT = "/mnt/mt5-common"
CREDENTIALS_FILE = "/etc/mt5-share.credentials"

def auto_detect_common_files_dir() -> Path | None:
    candidates = find_common_files_candidates()
    return candidates[0] if candidates else None


@dataclass(frozen=True)
class Root:
    path: Path
    source: str

    @property
    def hs(self) -> Path:
        # every EA file/folder lives inside Common\Files\HeySolo
        return self.path / "HeySolo"

    @property
    def bridge(self) -> Path:
        return self.hs / "TelegramBridge"

    @property
    def outbox(self) -> Path:
        return self.bridge / "Outbox"

    @property
    def photos(self) -> Path:
        return self.bridge / "Photos"

    @property
    def control(self) -> Path:
        return self.bridge / "Control"

    @property
    def accounts(self) -> Path:
        return self.hs / "AccountStatus"

    @property
    def dashboards(self) -> Path:
        return self.hs / "PropDashboard"

    @property
    def dirs(self) -> tuple[Path, ...]:
        return (self.outbox, self.photos, self.control, self.accounts, self.dashboards)

    @property
    def is_share(self) -> bool:
        return self.source == "share"

    @property
    def label(self) -> str:
        return "share" if self.is_share else "local"

    @property
    def key(self) -> str:
        return str(self.path)


def _looks_like_share(path: Path) -> bool:
    sp = str(path)
    return sp == DEFAULT_MOUNT_POINT or sp.startswith(DEFAULT_MOUNT_POINT.rstrip("/") + "/")


def _split_paths(raw: str) -> list[Path]:
    if not raw:
        return []
    out, seen = [], set()
    for chunk in raw.replace("\n", os.pathsep).split(os.pathsep):
        chunk = chunk.strip()
        if chunk and chunk not in seen:
            seen.add(chunk)
            out.append(Path(chunk))
    return out


def get_manual_roots() -> list[Path]:
    return _split_paths(settings.get_common_files_dir() or "")


def save_manual_roots(paths: list[Path]) -> None:
    settings.set_common_files_dir(os.pathsep.join(str(p) for p in paths))


def add_manual_root(path: Path) -> bool:
    current = get_manual_roots()
    if any(str(p) == str(path) for p in current):
        return False
    ident = _identity_of(path)
    for p in current:
        if _identity_of(p) == ident:
            return False
    for r in ROOTS:
        if _identity_of(r.path) == ident:
            return False
    save_manual_roots(current + [path])
    return True


def remove_manual_root(path: Path) -> bool:
    current = get_manual_roots()
    kept = [p for p in current if str(p) != str(path)]
    if len(kept) == len(current):
        return False
    save_manual_roots(kept)
    return True


def _identity_of(path: Path) -> str:
    try:
        st = path.stat()
        if st.st_dev and st.st_ino:
            return f"dev:{st.st_dev}:ino:{st.st_ino}"
    except OSError:
        pass
    try:
        return "real:" + str(path.resolve(strict=False))
    except OSError:
        return "path:" + os.path.normpath(str(path))


def resolve_roots() -> list[Root]:
    roots: list[Root] = []
    seen: set[str] = set()
    seen_real: dict[str, Path] = {}

    def add(path: Path, source: str) -> None:
        key = str(path)
        if key in seen:
            return
        ident = _identity_of(path)
        first = seen_real.get(ident)
        if first is not None:
            log.info("Ignoring %s (%s) - it is the same folder as %s, so events "
                     "there would be relayed twice", path, source, first)
            seen.add(key)
            return
        seen.add(key)
        seen_real[ident] = path
        roots.append(Root(path, source))

    for p in get_manual_roots():
        add(p, "share" if _looks_like_share(p) else "manual")
    appdata = os.environ.get("APPDATA")
    if appdata:
        add(Path(appdata) / "MetaQuotes" / "Terminal" / "Common" / "Files", "appdata")
    for p in find_common_files_candidates():
        add(p, "auto")
    if not roots:
        add(Path("./MT5_Common_Files"), "fallback")
    return roots


ROOTS: list[Root] = []


def roots_key() -> tuple[str, ...]:
    return tuple(r.key for r in ROOTS)


def primary_root() -> Root:
    return ROOTS[0] if ROOTS else Root(Path("./MT5_Common_Files"), "fallback")


def _ensure_root_dirs(root: Root) -> bool:
    try:
        for d in root.dirs:
            d.mkdir(parents=True, exist_ok=True)
        for d in (root.hs, root.bridge) + root.dirs:
            bias_server.give_to_mt5(d, 0o2775)
        return True
    except OSError as e:
        log.warning("Cannot prepare %s (%s): %s", root.path, root.source, e)
        return False


def apply_roots(new_roots: list[Root] | None = None) -> list[Root]:
    global ROOTS
    ROOTS = list(new_roots if new_roots is not None else resolve_roots())
    if not ROOTS:
        ROOTS = [Root(Path("./MT5_Common_Files"), "fallback")]
    for r in ROOTS:
        _ensure_root_dirs(r)
    return ROOTS


if not BOT_TOKEN:
    raise SystemExit("bot_token is empty - run install.sh or set it in heysolo_settings.json")

apply_roots()

for _r in ROOTS:
    log.debug("Common\\Files folder (%s): %s", _r.source, _r.path)

G_ACCOUNT = "ℹ"
G_BIAS = "◈"
G_MANUAL = "✎"
G_AUTO = "⟳"
G_ON = "▶"
G_ADMIN = "⚙"
G_USER = "◍"
G_BACK = "←"
G_ADD = "＋"
G_DEL = "✕"
G_OK = "✔"
G_BAD = "✖"
G_WAIT = "⋯"
G_NEUTRAL = "·"
G_BULL = "🟢"
G_BEAR = "🔴"
G_FLAT = "○"
G_ROW = "▸"
G_SETTINGS = "🛠"
G_EXPERT = "🧩"
G_DM = "📩"
G_GROUP = "👥"
G_DEFAULT = "↩"
G_BELL = "🔔"
G_MUTE = "🔕"
G_TRADE = "📈"
G_LOG = "📝"
G_RESULT = "📊"
G_PROP = "🏆"

CANCEL_CB = "CANCEL_PENDING"

def cancel_kb(*extra_rows, lang: str = "en") -> InlineKeyboardMarkup:
    rows = [list(r) for r in extra_rows if r]
    rows.append([InlineKeyboardButton(L.t(lang, "btn_cancel"), callback_data=CANCEL_CB)])
    return InlineKeyboardMarkup(rows)
RULE = "─" * 27
EA_HEARTBEAT_SECONDS = 45.0

def _read_text_resilient(path: Path, attempts: int = 3, delay: float = 0.05) -> str | None:
    for attempt in range(attempts):
        try:
            return path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            if attempt == attempts - 1:
                return None
            time.sleep(delay)
    return None

def _read_account_file(path: Path) -> dict:
    out: dict[str, str] = {}
    text = _read_text_resilient(path)
    if text is None:
        return out
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            out[key.strip()] = value.strip()
    return out

def _f(raw: dict, key: str, default: float = 0.0) -> float:
    try:
        return float(raw[key])
    except (KeyError, TypeError, ValueError):
        return default

def _i(raw: dict, key: str, default: int = 0) -> int:
    try:
        return int(float(raw[key]))
    except (KeyError, TypeError, ValueError):
        return default


def _link_from_raw(raw: dict, mtime: float, file_ms: float | None = None) -> dict:
    age = (time.time() - mtime) if mtime else None
    connected = raw.get("linkConnected")
    trade = raw.get("linkTradeAllowed")
    try:
        ping = float(raw.get("linkPingMs", "") or 0.0)
    except ValueError:
        ping = 0.0
    return {
        "known": bool(raw) or bool(mtime),
        "connected": (connected.strip().lower() == "true") if connected else None,
        "trade_allowed": (trade.strip().lower() == "true") if trade else None,
        "ping_ms": ping if ping > 0 else None,
        "server": raw.get("linkServer", ""),
        "server_time": raw.get("linkServerTime", ""),
        "age_s": age,
        "fresh": age is not None and age <= EA_HEARTBEAT_SECONDS,
        "file_ms": file_ms,
    }

def _prop_block(text: str, key: str) -> str:
    m = re.search(r"\b" + re.escape(key) + r"\s*:\s*\{", text)
    if not m:
        return ""
    start = m.end() - 1
    depth = 0
    for i in range(start, len(text)):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1:i]
    return ""

def _pstr(body: str, key: str, default: str = "") -> str:
    m = re.search(r"\b" + re.escape(key) + r'\s*:\s*"([^"]*)"', body)
    return m.group(1) if m else default

def _pnum(body: str, key: str, default: float = 0.0) -> float:
    m = re.search(r"\b" + re.escape(key) + r"\s*:\s*(-?\d+(?:\.\d+)?)", body)
    try:
        return float(m.group(1)) if m else default
    except ValueError:
        return default

def _pbool(body: str, key: str) -> bool:
    m = re.search(r"\b" + re.escape(key) + r"\s*:\s*(true|false)", body, re.I)
    return bool(m) and m.group(1).lower() == "true"

def card_path(login: str) -> Path:
    return root_for_login(login).accounts / f"account_{login}.txt"

def data_path(login: str) -> Path:
    return root_for_login(login).dashboards / f"data_{login}.txt"

def settings_path(login: str) -> Path:
    return root_for_login(login).accounts / f"settings_{login}.txt"

def ea_state_path(login: str) -> Path:
    return root_for_login(login).accounts / f"ea_{login}.txt"

EA_STATE_KEYS = ("eaMode", "eaTrading", "eaBias", "symbols")

def read_card(login: str) -> dict | None:
    path = card_path(login)
    ea_path = ea_state_path(login)
    if not path.exists() and not ea_path.exists():
        return None
    t0 = time.monotonic()
    try:
        raw = _read_account_file(path) if path.exists() else {}
        if ea_path.exists():
            ea_raw = _read_account_file(ea_path)
            for key in EA_STATE_KEYS:
                if ea_raw.get(key):
                    raw[key] = ea_raw[key]
    except OSError:
        return None
    elapsed_ms = (time.monotonic() - t0) * 1000
    result = {
        "broker": raw.get("broker", ""),
        "currency": raw.get("currency", ""),
        "mode": raw.get("accountMode", ""),
        "symbols": raw.get("symbols", ""),
        "ea_mode": raw.get("eaMode", ""),
        "ea_trading": raw.get("eaTrading", ""),
        "ea_bias": raw.get("eaBias", ""),
        "ea": heysolo_db.canon_expert_code(raw.get("ea", "")),
        "ea_name": heysolo_db.canon_expert_name(raw.get("ea", ""), raw.get("eaName", "")),
        "balance": _f(raw, "balance"),
        "equity": _f(raw, "equity"),
        "open_positions": _i(raw, "openPositions"),
        "today_pct": _f(raw, "todayPct"),
        "today_usd": _f(raw, "todayUsd"),
        "target_min_pct": _f(raw, "targetMinPct"),
        "target_pct": _f(raw, "targetPct"),
        "target_status": raw.get("targetStatus", ""),
        "loss_max_pct": _f(raw, "lossMaxPct"),
        "loss_pct": _f(raw, "lossPct"),
        "loss_status": raw.get("lossStatus", ""),
        "daily_max_pct": _f(raw, "dailyMaxPct"),
        "daily_pct": _f(raw, "dailyPct"),
        "daily_status": raw.get("dailyStatus", ""),
        "trading_days": _i(raw, "tradingDays"),
        "trading_days_min": _i(raw, "tradingDaysMin"),
        "updated": raw.get("updated", ""),
        "account_failed": raw.get("accountFailed", "").lower() == "true",
        "challenge_passed": raw.get("challengePassed", "").lower() == "true",
        "init_balance": _f(raw, "initBalance"),
        "yesterday_balance": _f(raw, "yesterdayBalance"),
        "today_gain_usd": _f(raw, "todayGainUsd"),
        "today_gain_pct": _f(raw, "todayGainPct"),
        "yesterday_gain_usd": _f(raw, "yesterdayGainUsd"),
        "yesterday_gain_pct": _f(raw, "yesterdayGainPct"),
        "week_gain_usd": _f(raw, "weekGainUsd"),
        "week_gain_pct": _f(raw, "weekGainPct"),
        "max_day_drop_usd": _f(raw, "maxDayDropUsd"),
        "max_day_drop_pct": _f(raw, "maxDayDropPct"),
        "total_drop_usd": _f(raw, "totalDropUsd"),
        "total_drop_pct": _f(raw, "totalDropPct"),
        "cons_max_pct": _f(raw, "consMaxPct"),
        "cons_curr_pct": _f(raw, "consCurrPct"),
        "cons_largest_profit_usd": _f(raw, "consLargestProfitUsd"),
        "cons_largest_profit_date": raw.get("consLargestProfitDate", ""),
        "cons_status": raw.get("consStatus", ""),
        "next_reset_ts": _f(raw, "nextResetTs"),
        "daily_stop_enabled": raw.get("dailyStopEnabled", "").lower() == "true",
        "daily_stop_max_usd": _f(raw, "dailyStopMaxUsd"),
        "daily_stop_used_usd": _f(raw, "dailyStopUsedUsd"),
        "daily_stop_used_pct": _f(raw, "dailyStopUsedPct"),
        "daily_stop_status": raw.get("dailyStopStatus", ""),
        "daily_lock_enabled": raw.get("dailyLockEnabled", "").lower() == "true",
        "daily_lock_max_usd": _f(raw, "dailyLockMaxUsd"),
        "daily_lock_used_usd": _f(raw, "dailyLockUsedUsd"),
        "daily_lock_used_pct": _f(raw, "dailyLockUsedPct"),
        "daily_lock_status": raw.get("dailyLockStatus", ""),
        "alert_daily_ratio": _f(raw, "alertDailyRatio"),
        "alert_total_ratio": _f(raw, "alertTotalRatio"),
        "alert_warn_at": _f(raw, "alertWarnAt"),
        "alert_critical_at": _f(raw, "alertCriticalAt"),
        "inact_max_days": _i(raw, "inactMaxDays"),
        "inact_days": _i(raw, "inactDays", -1),
        "inact_last_trade": raw.get("inactLastTrade", ""),
        "inact_status": raw.get("inactStatus", ""),
        "source": "AccountStatus",
    }
    if root_for_login(login).is_share:
        result["latency_ms"] = elapsed_ms
    return result

def read_prop_data(login: str) -> dict | None:
    path = data_path(login)
    if not path.exists():
        return None
    t0 = time.monotonic()
    text = _read_text_resilient(path)
    elapsed_ms = (time.monotonic() - t0) * 1000
    if text is None:
        return None
    meta = _prop_block(text, "meta")
    status = _prop_block(text, "status")
    general = _prop_block(text, "general")
    today = _prop_block(general, "today")
    yesterday = _prop_block(general, "yesterday")
    week = _prop_block(general, "week")
    max_day_drop = _prop_block(general, "maxDayDrop")
    total_drop = _prop_block(general, "totalDrop")
    target = _prop_block(text, "targetProfit")
    loss = _prop_block(text, "totalLoss")
    daily = _prop_block(text, "dailyLoss")
    days = _prop_block(text, "tradingDaysReq")
    cons = _prop_block(text, "consistency")
    dstop = _prop_block(text, "dailyLossStop")
    dlock = _prop_block(text, "dailyProfitLock")
    alerts = _prop_block(text, "alerts")
    inact = _prop_block(text, "inactivity")
    if not (meta or general):
        return None
    result = {
        "broker": _pstr(meta, "broker"),
        "currency": _pstr(meta, "currency"),
        "mode": _pstr(meta, "accountMode"),
        "symbols": "",
        "ea_mode": "",
        "ea_trading": "",
        "ea_bias": "",
        "ea": heysolo_db.canon_expert_code(_pstr(meta, "ea")),
        "ea_name": heysolo_db.canon_expert_name(_pstr(meta, "ea"), _pstr(meta, "eaName")),
        "balance": _pnum(general, "currentBalance"),
        "equity": _pnum(general, "currentEquity"),
        "open_positions": int(_pnum(general, "openPositions")),
        "today_pct": _pnum(today, "pct"),
        "today_usd": _pnum(today, "usd"),
        "target_min_pct": _pnum(target, "minPercent"),
        "target_pct": _pnum(target, "currentPercent"),
        "target_status": _pstr(target, "status"),
        "loss_max_pct": _pnum(loss, "maxPercent"),
        "loss_pct": _pnum(loss, "currentPercent"),
        "loss_status": _pstr(loss, "status"),
        "daily_max_pct": _pnum(daily, "maxPercent"),
        "daily_pct": _pnum(daily, "currentPercent"),
        "daily_status": _pstr(daily, "status"),
        "trading_days": int(_pnum(days, "currentDays")),
        "trading_days_min": int(_pnum(days, "minDays")),
        "updated": _pstr(meta, "lastUpdate"),
        "account_failed": _pbool(status, "accountFailed"),
        "challenge_passed": _pbool(status, "challengePassed"),
        "init_balance": _pnum(general, "initialBalance"),
        "yesterday_balance": _pnum(daily, "yesterdayBalance"),
        "today_gain_usd": _pnum(today, "usd"),
        "today_gain_pct": _pnum(today, "pct"),
        "yesterday_gain_usd": _pnum(yesterday, "usd"),
        "yesterday_gain_pct": _pnum(yesterday, "pct"),
        "week_gain_usd": _pnum(week, "usd"),
        "week_gain_pct": _pnum(week, "pct"),
        "max_day_drop_usd": _pnum(max_day_drop, "usd"),
        "max_day_drop_pct": _pnum(max_day_drop, "pct"),
        "total_drop_usd": _pnum(total_drop, "usd"),
        "total_drop_pct": _pnum(total_drop, "pct"),
        "cons_max_pct": _pnum(cons, "maxPercent"),
        "cons_curr_pct": _pnum(cons, "currentPercent"),
        "cons_largest_profit_usd": _pnum(cons, "largestProfit"),
        "cons_largest_profit_date": _pstr(cons, "largestProfitDate"),
        "cons_status": _pstr(cons, "status"),
        "next_reset_ts": _mtime(path) + _pnum(meta, "resetSecondsLeft"),
        "daily_stop_enabled": _pbool(dstop, "enabled"),
        "daily_stop_max_usd": _pnum(dstop, "maxUsd"),
        "daily_stop_used_usd": _pnum(dstop, "usedUsd"),
        "daily_stop_used_pct": _pnum(dstop, "usedPercent"),
        "daily_stop_status": _pstr(dstop, "status"),
        "daily_lock_enabled": _pbool(dlock, "enabled"),
        "daily_lock_max_usd": _pnum(dlock, "maxUsd"),
        "daily_lock_used_usd": _pnum(dlock, "usedUsd"),
        "daily_lock_used_pct": _pnum(dlock, "usedPercent"),
        "daily_lock_status": _pstr(dlock, "status"),
        "alert_daily_ratio": _pnum(alerts, "dailyLossRatio"),
        "alert_total_ratio": _pnum(alerts, "totalLossRatio"),
        "alert_warn_at": _pnum(alerts, "warnAt", 0.7),
        "alert_critical_at": _pnum(alerts, "criticalAt", 0.9),
        "inact_max_days": int(_pnum(inact, "maxDays")),
        "inact_days": int(_pnum(inact, "currentDays", -1)),
        "inact_last_trade": _pstr(inact, "lastTradeDate"),
        "inact_status": _pstr(inact, "status"),
        "source": "PropDashboard",
    }
    if root_for_login(login).is_share:
        result["latency_ms"] = elapsed_ms
    return result

def read_live_settings(login: str) -> dict | None:
    path = settings_path(login)
    if not path.exists():
        return None
    text = _read_text_resilient(path)
    if not text:
        return None
    groups: list[dict] = []
    current: dict | None = None
    updated = ""
    link_raw: dict[str, str] = {}
    symbol = ""
    for line in text.splitlines():
        if not line or line.startswith("login="):
            continue
        if line.startswith("symbol="):
            symbol = line[len("symbol="):].strip()
            continue
        if line.startswith("updated="):
            updated = line[len("updated="):].strip()
            continue
        if line.startswith("link"):
            key, sep, value = line.partition("=")
            if sep:
                link_raw[key.strip()] = value.strip()
            continue
        if line.startswith("G|"):
            current = {"title": line[2:].strip(), "rows": []}
            groups.append(current)
            continue
        if line.startswith("R|") and current is not None:
            parts = line.split("|")
            if len(parts) >= 3:
                label, value = parts[1].strip(), parts[2].strip()
                try:
                    state = int(parts[3]) if len(parts) > 3 else 0
                except ValueError:
                    state = 0
                ratio: float | None
                try:
                    ratio = float(parts[4]) if len(parts) > 4 else None
                except ValueError:
                    ratio = None
                if ratio is not None and ratio < 0:
                    ratio = None
                tip = parts[5].strip() if len(parts) > 5 else ""
                current["rows"].append((label, value, state, ratio, tip))
    if not groups:
        return None
    link = _link_from_raw(link_raw, _mtime(path))
    return {"login": login, "updated": updated, "groups": groups, "symbol": symbol,
            "link": link, "stale": not link["fresh"]}

def read_link(login: str) -> dict:
    best_raw: dict[str, str] = {}
    best_mtime = 0.0
    file_ms: float | None = None
    for path in (settings_path(login), card_path(login)):
        mtime = _mtime(path)
        if not mtime:
            continue
        t0 = time.monotonic()
        raw = _read_account_file(path)
        elapsed_ms = (time.monotonic() - t0) * 1000
        picked = {k: v for k, v in raw.items() if k.startswith("link")}
        if mtime > best_mtime:
            best_mtime = mtime
            file_ms = elapsed_ms
            if picked:
                best_raw = picked
        elif picked and not best_raw:
            best_raw = picked
    data_mtime = _mtime(data_path(login))
    if data_mtime > best_mtime:
        best_mtime = data_mtime
    if not root_for_login(login).is_share:
        file_ms = None
    return _link_from_raw(best_raw, best_mtime, file_ms)

def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0

def _merge_dashboards(primary: dict, secondary: dict) -> dict:
    out = dict(primary)
    for k, v in secondary.items():
        if k == "source":
            continue
        if isinstance(v, bool):
            if k not in out:
                out[k] = v
            continue
        if isinstance(v, (str, int, float)) and v and not out.get(k):
            out[k] = v
    out["source"] = f"{primary['source']}+{secondary['source']}"
    return out

LOGIN_MAP_TTL = 5.0
_login_map_cache: dict[str, object] = {"at": 0.0, "roots": (), "value": {}}
_login_map_lock = threading.Lock()


def _scan_login_roots() -> dict[str, "Root"]:
    best: dict[str, tuple[float, Root]] = {}
    for r in ROOTS:
        for folder, prefix in ((r.accounts, "account_"), (r.dashboards, "data_")):
            try:
                paths = list(folder.glob(f"{prefix}*.txt"))
            except OSError as e:
                log.warning("Cannot list %s: %s", folder, e)
                continue
            for path in paths:
                login = path.stem[len(prefix):]
                if not login:
                    continue
                ts = _mtime(path)
                current = best.get(login)
                if current is None or ts > current[0]:
                    best[login] = (ts, r)
    return {login: r for login, (_, r) in best.items()}


def login_root_map(max_age: float | None = None) -> dict[str, "Root"]:
    ttl = LOGIN_MAP_TTL if max_age is None else max_age
    now = time.monotonic()
    key = roots_key()
    with _login_map_lock:
        fresh = (_login_map_cache["roots"] == key and _login_map_cache["at"]
                 and now - float(_login_map_cache["at"]) < ttl)
        if fresh:
            return dict(_login_map_cache["value"])
    value = _scan_login_roots()
    with _login_map_lock:
        _login_map_cache.update({"at": time.monotonic(), "roots": key, "value": value})
    return dict(value)


def root_for_login(login: str) -> "Root":
    return login_root_map().get(login) or primary_root()


def accounts_per_root() -> dict[str, int]:
    counts: dict[str, int] = {}
    for r in login_root_map().values():
        counts[r.key] = counts.get(r.key, 0) + 1
    return counts


def known_logins() -> list[str]:
    return sorted(l for l in login_root_map() if l)

ACCOUNTS_TTL = 5.0
_accounts_cache: dict[str, object] = {"at": 0.0, "roots": (), "value": [], "registered": set()}
_accounts_lock = threading.Lock()

_SCAN_WORKERS = int(os.environ.get("HEYSOLO_SCAN_WORKERS", "8"))
_scan_executor = concurrent.futures.ThreadPoolExecutor(
    max_workers=_SCAN_WORKERS, thread_name_prefix="hs-scan"
)


def invalidate_accounts_cache() -> None:
    with _accounts_lock:
        _accounts_cache["at"] = 0.0
    with _login_map_lock:
        _login_map_cache["at"] = 0.0


def _scan_one_account(login: str) -> dict | None:
    d = read_dashboard(login)
    if d is None:
        return None
    files = []
    if card_path(login).exists():
        files.append(card_path(login).name)
    if data_path(login).exists():
        files.append(data_path(login).name)
    root = root_for_login(login)
    return {
        "login": login,
        "broker": d.get("broker", ""),
        "currency": d.get("currency", ""),
        "file": ", ".join(files),
        "source": d.get("source", ""),
        "root": root.key,
        "root_label": root.label,
    }


def _scan_accounts() -> list[dict]:
    logins = known_logins()
    if not logins:
        return []
    accounts = [a for a in _scan_executor.map(_scan_one_account, logins) if a is not None]
    registered = _accounts_cache["registered"]
    for a in accounts:
        if a["login"] in registered:
            continue
        try:
            heysolo_db.get_db().ensure_account(a["login"])
            registered.add(a["login"])
        except Exception as e:
            log.warning("Could not register account %s in the database: %s", a["login"], e)
    return accounts


def list_accounts(max_age: float | None = None) -> list[dict]:
    ttl = ACCOUNTS_TTL if max_age is None else max_age
    now = time.monotonic()
    key = roots_key()
    with _accounts_lock:
        fresh = (_accounts_cache.get("roots") == key and _accounts_cache["at"]
                 and now - float(_accounts_cache["at"]) < ttl)
        if fresh:
            return list(_accounts_cache["value"])
    value = _scan_accounts()
    with _accounts_lock:
        _accounts_cache["value"] = value
        _accounts_cache["roots"] = key
        _accounts_cache["at"] = time.monotonic()
    return list(value)


def account_count() -> int:
    return len(list_accounts())

def read_dashboard(login: str) -> dict | None:
    card = read_card(login)
    data = read_prop_data(login)
    if card and data:
        if _mtime(data_path(login)) >= _mtime(card_path(login)):
            return _merge_dashboards(data, card)
        return _merge_dashboards(card, data)
    return card or data

_STATUS_GLYPH = {
    "Completed": G_OK, "Allowed": G_OK, "Active": G_OK,
    "In Progress": G_WAIT,
    "Failed": G_BAD, "Stopped": G_BAD, "Locked": G_BAD,
}

def _mark(status: str) -> str:
    return _STATUS_GLYPH.get(status, G_NEUTRAL)

E_MET, E_PROGRESS, E_BREACHED, E_UNKNOWN = "✅", "⏳", "❌", "⚪"
_STATUS_EMOJI = {
    "Completed": E_MET, "Allowed": E_MET, "Active": E_MET,
    "In Progress": E_PROGRESS,
    "Failed": E_BREACHED, "Stopped": E_BREACHED, "Locked": E_BREACHED,
}
BAR_FULL, BAR_EMPTY, BAR_WIDTH = "\u25b0", "\u25b1", 10

def _emoji_mark(status: str) -> str:
    return _STATUS_EMOJI.get(status, E_UNKNOWN)

def _bar(current: float, limit: float) -> str:
    if limit <= 0:
        return BAR_EMPTY * BAR_WIDTH
    filled = int(round(max(0.0, min(current / limit, 1.0)) * BAR_WIDTH))
    return BAR_FULL * filled + BAR_EMPTY * (BAR_WIDTH - filled)

def _rule(emoji: str, label: str, current: float, limit: float, status: str, unit: str = "%") -> str:
    fmt = "{:.2f}" if unit == "%" else "{:.0f}"
    cur, lim = fmt.format(current), fmt.format(limit)
    return (
        f"{emoji} {label} {_bar(current, limit)} "
        f"<b>{cur}{unit}</b> / {lim}{unit} {_emoji_mark(status)}"
    )

def _row(label: str, value: str, mark: str = "") -> str:
    return f"{label:<17}{value:>16}{('  ' + mark) if mark else ''}"

DOT_FULL, DOT_EMPTY, DOT_WIDTH = "\u2022", "\u25cb", 10

def _dot_bar(magnitude: float, scale: float) -> str:
    if scale <= 0:
        return DOT_EMPTY * DOT_WIDTH
    ratio = max(0.0, min(abs(magnitude) / scale, 1.0))
    filled = int(round(ratio * DOT_WIDTH))
    if magnitude != 0 and filled == 0:
        filled = 1
    return DOT_FULL * filled + DOT_EMPTY * (DOT_WIDTH - filled)

def _dot_row(label: str, bar: str, value: str) -> str:
    return f"{label:<14}{bar}  {value:>10}"

def owner_label_for_login(login: str) -> str:
    try:
        db = heysolo_db.get_db()
        uids = db.get_account_users(login)
    except Exception as exc:
        log.debug("Could not resolve owner for %s: %s", login, exc)
        return ""
    if not uids:
        return ""
    names = heysolo_db.get_user_names()
    return ", ".join(user_label(u, names, with_id=False) for u in sorted(uids))

def _dashboard_footer(d: dict, login: str, lang: str = "en") -> list[str]:
    root = root_for_login(login)
    lines = [""]
    if root.is_share:
        lines.append(root.label)
    updated_bits = []
    if d.get("updated"):
        updated_bits.append(L.t(lang, "updated", when=ltr(d['updated'])))
    if d.get("latency_ms") is not None:
        latency = f"{d['latency_ms']:.0f} ms"
        updated_bits.append(f"🌐 {ltr(latency)}")
    if updated_bits:
        lines.append(f"<i>{' · '.join(updated_bits)}</i>")
    return lines

def format_account_info_message(login: str, lang: str = "en") -> str:
    d = read_dashboard(login)
    if not d:
        return L.t(lang, "acc_no_data")

    cur = d["currency"] or ""
    mode_label = (d["mode"] or "-").title()
    ea_mode = (L.t(lang, "manual") if d["ea_mode"] == "MANUAL"
               else (L.t(lang, "auto") if d["ea_mode"] == "AUTO" else "-"))
    ea_trading = (L.t(lang, "on_cap") if d["ea_trading"] == "ON"
                  else (L.t(lang, "off_cap") if d["ea_trading"] == "OFF" else "-"))
    today_emoji = "🟢" if d["today_usd"] >= 0 else "🔴"
    has_manual_controls = bool(d["ea_mode"] or d["ea_trading"] or d["symbols"])
    owner = owner_label_for_login(login)

    lines = [
        L.t(lang, "acc_title", login=login),
        f"<i>{html.escape(d['broker'])} · {mode_label}</i>",
    ]
    if d.get("ea_name") or d.get("ea"):
        lines.append(L.t(lang, "acc_expert", name=html.escape(d.get('ea_name') or '-'),
                         code=html.escape(d.get('ea') or '-')))
    lines.append(L.t(lang, "acc_owner", owner=html.escape(owner) if owner else L.t(lang, "unassigned")))
    lines += [
        "",
        L.t(lang, "acc_balance", v=L.sp(ltr(f"{d['balance']:,.2f} {cur}"))),
        L.t(lang, "acc_equity", v=L.sp(ltr(f"{d['equity']:,.2f} {cur}"))),
        L.t(lang, "acc_today", e=today_emoji, v=L.sp(ltr(f"{d['today_usd']:+,.2f} {cur}")),
            p=ltr(f"{d['today_pct']:+.2f}%")),
        L.t(lang, "acc_open", n=d['open_positions']),
    ]
    if has_manual_controls:
        lines.append("")
        lines.append(L.t(lang, "acc_mode_trading", mode=ea_mode, trading=ea_trading))
        lines.append(L.t(lang, "acc_symbols", s=d['symbols'] or L.t(lang, "waiting_for_ea")))

    lines += _dashboard_footer(d, login, lang)
    return "\n".join(lines)

def _footer_for(lang: str):
    return lambda d, login: _dashboard_footer(d, login, lang)

def format_prop_panel_message(login: str, lang: str = "en") -> str:
    return _format_prop_panel_message(login, read_dashboard, _footer_for(lang), lang)

def link_line(login: str, lang: str = "en") -> str:
    return _link_headline(read_link(login), lang)

def format_settings_panel_message(login: str, lang: str = "en") -> str:
    return _format_settings_panel_message(login, read_live_settings, _footer_for(lang),
                                          link_line(login, lang), lang)

def format_status_panel_message(login: str, lang: str = "en") -> str:
    return _format_status_panel_message(login, read_live_settings, read_link,
                                        _footer_for(lang), lang)

def get_symbols_for_login(login: str | None) -> list[str]:
    if not login:
        return []
    d = read_dashboard(login)
    if not d or not d.get("symbols"):
        return []
    seen, out = set(), []
    for s in d["symbols"].split(","):
        s = s.strip().upper()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out

NO_SYMBOLS_TEXT = L.t("en", "no_symbols")

def no_symbols_text(lang: str = "en") -> str:
    return L.t(lang, "no_symbols")

@dataclass
class AccountState:
    mode: str = "AUTO"
    trading: bool = True
    bias: dict = field(default_factory=dict)
    pending: dict = field(default_factory=dict)
    _seeded: bool = False

_state: dict[str, AccountState] = {}
_active_login: dict[int, str] = {}
_control_locks: dict[str, asyncio.Lock] = {}

PENDING_TTL_SECONDS = 120

def control_lock(login: str) -> asyncio.Lock:
    lock = _control_locks.get(login)
    if lock is None:
        lock = _control_locks[login] = asyncio.Lock()
    return lock

def mark_pending(st: "AccountState", key: str, value) -> None:
    st.pending[key] = (value, time.time())

def clear_pending(st: "AccountState", key: str) -> None:
    st.pending.pop(key, None)

def pending_age(st: "AccountState", key: str) -> int:
    entry = st.pending.get(key)
    return max(0, int(time.time() - entry[1])) if entry else 0

def _hold_pending(st: "AccountState", key: str, reported) -> bool:
    entry = st.pending.get(key)
    if not entry:
        return False
    want, at = entry
    if reported is not None and reported == want:
        st.pending.pop(key, None)
        return False
    if (time.time() - at) > PENDING_TTL_SECONDS:
        st.pending.pop(key, None)
        return False
    return True

def get_state(login: str) -> AccountState:
    st = _state.get(login)
    if st is None or not st._seeded:
        return refresh_state(login)
    return st

def _read_control_blocking(login: str) -> dict:
    path = root_for_login(login).control / f"Control_{login}.txt"
    out: dict = {"mode": None, "trading": None, "bias": {}}
    raw = _read_text_resilient(path)
    if not raw:
        return out
    for ln in raw.splitlines():
        ln = ln.strip()
        if ln.startswith("MODE="):
            value = ln.split("=", 1)[1].strip().upper()
            if value in ("AUTO", "MANUAL"):
                out["mode"] = value
        elif ln.startswith("TRADING="):
            value = ln.split("=", 1)[1].strip().upper()
            if value in ("ON", "OFF"):
                out["trading"] = value == "ON"
        elif ln.startswith("BIAS:"):
            sym, _, value = ln[5:].partition("=")
            try:
                out["bias"][sym.strip().upper()] = int(value.strip())
            except ValueError:
                continue
    return out

def _parse_bias_csv(raw: str) -> dict:
    out = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part or "=" not in part:
            continue
        sym, _, value = part.partition("=")
        try:
            out[sym.strip().upper()] = int(value.strip())
        except ValueError:
            continue
    return out

def refresh_state(login: str) -> AccountState:
    st = _state.setdefault(login, AccountState())
    ctl = _read_control_blocking(login)
    if ctl["mode"]:
        st.mode = ctl["mode"]
    if ctl["trading"] is not None:
        st.trading = ctl["trading"]
    if ctl["bias"]:
        st.bias.update(ctl["bias"])
    d = read_dashboard(login) or {}
    reported_mode = d.get("ea_mode") or None
    reported_trading = None if not d.get("ea_trading") else (d["ea_trading"] == "ON")
    if not _hold_pending(st, "mode", reported_mode) and reported_mode:
        st.mode = reported_mode
    if not _hold_pending(st, "trading", reported_trading) and reported_trading is not None:
        st.trading = reported_trading
    reported_bias = _parse_bias_csv(d.get("ea_bias", ""))
    for sym, val in reported_bias.items():
        key = f"bias_{sym}"
        if not _hold_pending(st, key, val):
            st.bias[sym] = val
    st._seeded = True
    return st

def _write_control_blocking(login: str, st: "AccountState") -> bool:
    path = root_for_login(login).control / f"Control_{login}.txt"
    lines = [f"MODE={st.mode}", f"TRADING={'ON' if st.trading else 'OFF'}"]
    lines += [f"BIAS:{sym}={val}" for sym, val in sorted(st.bias.items())]
    payload = "\n".join(lines) + "\n"
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        bias_server.give_to_mt5(path.parent, 0o2775)
        tmp.write_text(payload, encoding="ascii", errors="replace")
        bias_server.give_to_mt5(tmp, 0o664)
        tmp.replace(path)
        return True
    except (OSError, ValueError) as e:
        log.error("Could not write the control file for %s (%s): %s", login, path, e)
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


async def write_control(login: str, st: "AccountState | None" = None) -> bool:
    if st is None:
        st = await asyncio.to_thread(get_state, login)
    return await asyncio.to_thread(_write_control_blocking, login, st)

NO_CAPS = {
    "id": None, "code": None, "display_name": None,
    "has_bias": False, "has_mode": False, "has_trading": False,
    "notify_kinds": [],
}

def user_expert(user_id: int | None) -> dict | None:
    if user_id is None:
        return None
    return heysolo_db.get_expert_for_user(user_id)

def expert_caps(user_id: int | None) -> dict:
    return user_expert(user_id) or NO_CAPS

NO_EXPERT_TEXT = L.t("en", "no_expert")

def no_expert_text(lang: str = "en") -> str:
    return L.t(lang, "no_expert")

def caps_denied_text(caps: dict, what: str, lang: str = "en") -> str:
    if not caps.get("code"):
        return no_expert_text(lang)
    return L.t(lang, "caps_denied", name=caps['display_name'], what=L.t(lang, what))

def visible_accounts(user_id: int | None = None) -> list[dict]:
    accounts = list_accounts()
    if user_id is None or heysolo_db.is_admin(user_id):
        return accounts
    try:
        allowed = set(heysolo_db.get_db().get_user_logins(user_id))
    except Exception as e:
        log.warning("Could not read account assignments for %s: %s", user_id, e)
        return []
    return [a for a in accounts if a["login"] in allowed]

def assigned_logins(user_id: int) -> list[str]:
    """Strictly the accounts granted to this person in the bot, with no admin bypass.
    Used by the web dashboard so an admin only sees the accounts assigned to them."""
    try:
        granted = set(heysolo_db.get_db().get_user_logins(int(user_id)))
    except Exception as e:
        log.warning("Could not read account assignments for %s: %s", user_id, e)
        return []
    return [a["login"] for a in list_accounts() if a["login"] in granted]

def resolve_login(user_id: int) -> str | None:
    accounts = visible_accounts(user_id)
    if not accounts:
        return None
    if len(accounts) == 1:
        return accounts[0]["login"]
    logins = {a["login"] for a in accounts}
    active = _active_login.get(user_id)
    if active not in logins:
        try:
            active = heysolo_db.get_db().get_active_login(user_id)
        except Exception:
            active = None
    if active not in logins:
        active = accounts[0]["login"]
    _active_login[user_id] = active
    return active

def is_allowed(user_id) -> bool:
    return heysolo_db.is_authorized(user_id)

_EVENT_TYPE_TO_THREAD = {
    "BIAS": THREAD_BIAS,
    "TRADE": THREAD_TRADE,
    "LOG": THREAD_LOG,
    "RESULT": THREAD_RESULT,
    "ALERT": THREAD_ALERT,
    "ANALYSIS": THREAD_ANALYSIS,
}

NY_TZ = ZoneInfo("America/New_York")

_TME_LINK = re.compile(r"t\.me/c/(\d+)(?:/(\d+))?(?:/(\d+))?")


def _parse_group_target(text: str) -> tuple[int | None, int | None] | None:
    raw = text.strip()

    m = _TME_LINK.search(raw)
    if m:
        return int(f"-100{m.group(1)}"), None

    parts = [p for p in re.split(r"[,\s]+", raw) if p]
    if not parts:
        return None
    p = parts[0]
    if not p.lstrip("-").isdigit():
        return None
    n = int(p)
    if n < 0 or len(p.lstrip("-")) >= 10:
        return n, None
    return None


async def verify_group_target(bot, chat_id: int | None, thread_id: int | None,
                              kind: str, lang: str = "en") -> tuple[bool, str]:
    target = chat_id if chat_id is not None else CHAT_ID
    if not target:
        return False, L.t(lang, "vg_no_group")
    try:
        chat = await bot.get_chat(target)
    except Exception:
        return False, L.t(lang, "vg_cant_see", target=target)
    try:
        probe = await bot.send_message(
            chat_id=target,
            message_thread_id=thread_id or None,
            text=L.t(lang, "vg_probe", label=topic_label(kind, lang)),
        )
        try:
            await bot.delete_message(chat_id=target, message_id=probe.message_id)
        except Exception:
            pass
    except Exception as exc:
        hint = (L.t(lang, "vg_thread_hint", tid=thread_id) if thread_id
                else L.t(lang, "vg_member_hint"))
        return False, L.t(lang, "vg_post_failed", title=chat.title or target,
                          exc=html.escape(str(exc)), hint=hint)
    where = chat.title or str(target)
    return True, L.t(lang, "vg_ok", where=where,
                     thread=L.t(lang, "vg_thread", tid=thread_id) if thread_id else "")

def _thread_for_event(event_type: str) -> int | None:
    thread = _EVENT_TYPE_TO_THREAD.get(event_type, THREAD_LOG)
    if not thread and event_type == "ALERT":
        return THREAD_LOG
    return thread

def parse_event(path: Path) -> tuple[str, int, str, str, str]:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    header, _, body = raw.partition("---\n")
    event_type, thread_id, photo, account = "LOG", THREAD_LOG, "", ""
    for ln in header.splitlines():
        if ln.startswith("TYPE="):
            event_type = ln.split("=", 1)[1].strip().upper()
            thread_id = _thread_for_event(event_type)
        elif ln.startswith("PHOTO="):
            photo = ln.split("=", 1)[1].strip()
        elif ln.startswith("ACCOUNT="):
            account = ln.split("=", 1)[1].strip()
    return event_type, thread_id, photo, account, body

def _norm_target(chat: int, thread: int | None) -> tuple[int, int | None]:
    return (int(chat), thread or None)


def relay_targets(login: str, kind: str, fallback_thread: int | None,
                  ea_code: str = "") -> set[tuple[int, int | None]]:
    try:
        db = heysolo_db.get_db()
        recipients = set(db.get_account_users(login)) if login else set()
        if not recipients:
            return set()
        targets: set[tuple[int, int | None]] = set()
        for uid in recipients:
            user_exp = user_expert(uid) or {}
            allowed_kinds = user_exp.get("notify_kinds") or []
            if kind not in allowed_kinds and not (kind == "alert" and "log" in allowed_kinds):
                continue
            if ea_code and heysolo_db.canon_expert_code(user_exp.get("code")) != heysolo_db.canon_expert_code(ea_code):
                continue
            if not heysolo_db.is_user_notify_enabled(uid, kind):
                continue
            if heysolo_db.is_admin(uid):
                if CHAT_ID:
                    targets.add(_norm_target(CHAT_ID, fallback_thread))
                else:
                    targets.add(_norm_target(uid, None))
                continue
            dest = heysolo_db.get_user_dest(uid)
            if dest["mode"] == "dm":
                targets.add(_norm_target(uid, None))
                continue
            chat = dest.get("chat_id") or CHAT_ID
            if not chat:
                log.warning("User %s routes to a group but none is set.", uid)
                continue
            thread = db.get_user_thread(uid, kind)
            if thread is None and kind == "alert":
                thread = db.get_user_thread(uid, "log")
            if thread is None:
                thread = fallback_thread
            targets.add(_norm_target(chat, thread))
        return targets
    except Exception as e:
        log.warning("relay_targets failed for %s/%s: %s", login, kind, e)
        return set()

def _resolve_photo_path(root: "Root", photo_name: str) -> Path | None:
    photo_name = photo_name.replace("\\", "/")
    candidate = root.path / photo_name
    if candidate.exists():
        return candidate
    legacy = root.photos / Path(photo_name).name
    if legacy.exists():
        return legacy
    return candidate

def _account_ea(account: str) -> tuple[str, str]:
    code, name = "", ""
    try:
        card = read_card(account) or {}
        code = heysolo_db.canon_expert_code(card.get("ea"))
        name = heysolo_db.canon_expert_name(card.get("ea"), card.get("ea_name")).strip()
    except Exception as e:
        log.warning("Could not read the EA card for account %s: %s", account, e)
    if not code and not name:
        try:
            expert = heysolo_db.get_db().get_expert_for_login(account) or {}
            code = str(expert.get("code") or "").strip().lower()
            name = str(expert.get("display_name") or "").strip()
        except Exception as e:
            log.warning("Could not read the expert for account %s: %s", account, e)
    return code, name

def _prepare_outbox_batch() -> list[dict]:
    jobs: list[dict] = []
    multi_account = account_count() > 1
    for root, evt in _outbox_events():
        if _is_quarantined(evt):
            continue
        try:
            event_type, thread_id, photo_name, account, text = parse_event(evt)
            if event_type == "ALERT" and account:
                try:
                    dash_server.save_alert(account, text)
                except Exception as e:
                    log.warning("Dashboard alert save failed for %s: %s", account, e)
            photo_path = _resolve_photo_path(root, photo_name) if photo_name else None

            ea_code, ea_name = _account_ea(account) if account else ("", "")
            if account and multi_account:
                suffix = f" | {ea_name}" if ea_name else ""
                text = f"{text}\n\n Account: {account}{suffix}"
            if event_type == "ANALYSIS":
                targets = ({_norm_target(CHAT_ID, thread_id)} if CHAT_ID
                           else {_norm_target(aid, None) for aid in settings.get_admin_ids()})
            else:
                targets = (relay_targets(account, event_type.lower(), thread_id, ea_code) if account
                           else {_norm_target(CHAT_ID, thread_id)})

            if not targets:
                try:
                    recipients = heysolo_db.get_db().get_account_users(account) if account else []
                except Exception:
                    recipients = []
                if account and not recipients:
                    reason = f"account {account!r} is not linked to any bot user (user_accounts)"
                elif account:
                    reason = (f"account {account!r} has {len(recipients)} linked user(s), but none "
                              f"is eligible for kind={event_type.lower()!r} "
                              "(no expert assigned, or notify switched off)")
                else:
                    reason = "no account on the event and no fallback CHAT_ID configured"
                log.warning("Dropping outbox event %s (TYPE=%s, ACCOUNT=%s): no delivery targets - %s",
                            evt.name, event_type, account or "-", reason)

            photo_bytes = None
            if photo_path and photo_path.exists():
                try:
                    photo_bytes = public_watcher.stamp_bytes(photo_path.read_bytes())
                except OSError as e:
                    log.warning("Could not read %s: %s", photo_path, e)

            jobs.append({
                "evt": evt,
                "photo_path": photo_path,
                "photo_name": photo_name,
                "text": text,
                "targets": targets,
                "photo_bytes": photo_bytes,
                "kind": event_type.lower(),
                "account": account,
            })
        except Exception as e:
            _note_failure(evt, e)
    return jobs


OUTBOX_BATCH_LIMIT = 50
OUTBOX_MAX_FAILURES = 5
_evt_failures: dict[str, int] = {}
_evt_quarantined: set[str] = set()


def _outbox_events() -> list[tuple["Root", Path]]:
    roots = ROOTS or [primary_root()]
    share = max(1, OUTBOX_BATCH_LIMIT // len(roots))
    found: list[tuple[Root, Path]] = []
    seen_events: set[str] = set()
    for r in roots:
        try:
            evts = sorted(r.outbox.glob("*.evt"))[:share]
        except OSError as e:
            log.warning("Cannot list %s: %s", r.outbox, e)
            continue
        for evt in evts:
            ident = _identity_of(evt)
            if ident in seen_events:
                continue
            seen_events.add(ident)
            found.append((r, evt))
    return found


def _evt_key(evt: Path) -> str:
    return str(evt)


def _is_quarantined(evt: Path) -> bool:
    return _evt_key(evt) in _evt_quarantined


def _note_failure(evt: Path, exc: Exception) -> None:
    key = _evt_key(evt)
    n = _evt_failures.get(key, 0) + 1
    _evt_failures[key] = n
    if n >= OUTBOX_MAX_FAILURES:
        _evt_quarantined.add(key)
        _evt_failures.pop(key, None)
        if _quarantine_file(evt):
            log.error("Giving up on %s after %d attempts (%s) - moved to Failed\\",
                      evt.name, n, exc)
        else:
            log.error("Giving up on %s after %d attempts (%s) - ignoring it for "
                      "the rest of this run", evt.name, n, exc)
    else:
        log.warning("Failed to relay %s: %s (attempt %d/%d)",
                    evt.name, exc, n, OUTBOX_MAX_FAILURES)


def _quarantine_file(path: Path) -> bool:
    try:
        failed_dir = path.parent / "Failed"
        failed_dir.mkdir(parents=True, exist_ok=True)
        path.rename(failed_dir / path.name)
        return True
    except OSError:
        return False


def _safe_unlink(path: Path | None) -> bool:
    if path is None:
        return True
    try:
        path.unlink(missing_ok=True)
        return True
    except OSError as e:
        log.warning("Could not delete %s: %s", path.name, e)
        return False


_JOURNAL_SHOT_RE = re.compile(r"\d+_(open|close)\.png", re.I)


def _is_journal_shot(p: Path | None) -> bool:
    """<posId>_open.png / <posId>_close.png in PropDashboard/shots/<login>/ belong to the
    trade journal (the web dashboard serves them). The Telegram relay must never delete them."""
    return bool(p and _JOURNAL_SHOT_RE.fullmatch(p.name) and "shots" in p.parts)


def _cleanup_event_files(evt: Path, photo_path: Path | None) -> None:
    if not _is_journal_shot(photo_path):
        _safe_unlink(photo_path)
    if not _safe_unlink(evt):
        if _quarantine_file(evt):
            log.warning("Delivered %s but could not delete it - moved to Failed\\", evt.name)
        else:
            _evt_quarantined.add(_evt_key(evt))
            log.error("Delivered %s but cannot delete or move it - check share "
                      "permissions; skipping it for the rest of this run", evt.name)


_TOPIC_HEAL_COOLDOWN = 300
_recent_topic_heals: dict[tuple, float] = {}

def _topic_heal_allowed(chat_id, kind: str) -> bool:
    key = (str(chat_id), str(kind))
    now = time.monotonic()
    last = _recent_topic_heals.get(key)
    if last is not None and (now - last) < _TOPIC_HEAL_COOLDOWN:
        return False
    _recent_topic_heals[key] = now
    return True

async def _recreate_topic_in_chat(bot, chat_id: int, kind: str) -> int | None:
    try:
        topic = await bot.create_forum_topic(chat_id=chat_id, name=settings.topic_name(kind))
    except TelegramError as e:
        log.error("Could not recreate the '%s' topic in chat %s: %s", kind, chat_id, e)
        return None
    return topic.message_thread_id

JL_KEEP = 30
JL_MAX_AGE = 14 * 86400
JL_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "journal_links.json")
_jl_state: dict | None = None
_RE_JL_SYMBOL_TRADE = re.compile(r"^➖\s*([^\s:➖]+)\s*$", re.M)
_RE_JL_SYMBOL_RESULT = re.compile(r"Symbol:\s*(\S+)")
_RE_JL_TICKET = re.compile(r"(?:Position|Order) Ticket:\s*([\d,\s]+)")
_RE_JL_NET = re.compile(r"Net (?:Profit|Loss):\s*(-?\d+(?:\.\d+)?)")


def _jl_load() -> dict:
    global _jl_state
    if _jl_state is None:
        try:
            with open(JL_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            _jl_state = data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            _jl_state = {}
    return _jl_state


def _jl_save() -> None:
    tmp = JL_FILE + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(_jl_state or {}, f)
        os.replace(tmp, JL_FILE)
    except OSError as e:
        log.warning("Could not save %s: %s", JL_FILE, e)


def _jl_url(chat, thread, mid) -> str | None:
    c = str(chat)
    if not c.startswith("-100"):
        return None
    prefix = f"{int(thread)}/" if thread else ""
    return f"https://t.me/c/{c[4:]}/{prefix}{int(mid)}"


def _jl_label(text: str) -> str:
    m = _RE_JL_NET.search(text or "")
    if not m:
        return "Closed"
    v = float(m.group(1))
    return f"Closed {'+' if v > 0 else ''}{v:.2f}$"


def _jl_markup(buttons: list[tuple[str, str | None]]) -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(label, url=url) for label, url in buttons if url]
    return InlineKeyboardMarkup([btns[i:i + 3] for i in range(0, len(btns), 3)])


async def _journal_link(bot, kind: str, account: str, text: str, chat, thread, msg) -> None:
    try:
        mid = msg.message_id
        thread = getattr(msg, "message_thread_id", None) or thread or 0
        if kind == "trade":
            if re.search(r"Unsuccessful|Failure Reason", text):
                return
            m = _RE_JL_SYMBOL_TRADE.search(text)
        else:
            m = _RE_JL_SYMBOL_RESULT.search(text)
        symbol = m.group(1) if m else ""
        if not symbol:
            return
        tm = _RE_JL_TICKET.search(text)
        tickets = [x.strip() for x in tm.group(1).split(",") if x.strip()] if tm else []
        key = f"{chat}:{account}"
        state = _jl_load()
        now = time.time()
        entries = [x for x in state.get(key, []) if now - x.get("ts", 0) < JL_MAX_AGE]
        if kind == "trade":
            entries.append({"id": mid, "thread": thread, "ts": now, "symbol": symbol,
                            "tickets": tickets, "posts": []})
            state[key] = entries[-JL_KEEP:]
            _jl_save()
            return
        res_ticket = tickets[0] if tickets else ""
        entry = None
        for x in reversed(entries):
            et = x.get("tickets") or []
            hit = (res_ticket in et) if res_ticket else (not et and x.get("symbol") == symbol)
            if hit:
                entry = x
                break
        back = entry and _jl_url(chat, entry.get("thread"), entry["id"])
        if not back:
            return
        entry["posts"].append({"id": mid, "thread": thread, "label": _jl_label(text)})
        state[key] = entries
        _jl_save()
        await bot.edit_message_reply_markup(chat_id=chat, message_id=mid,
                                            reply_markup=_jl_markup([("Entry", back)]))
        await bot.edit_message_reply_markup(
            chat_id=chat, message_id=entry["id"],
            reply_markup=_jl_markup([(p["label"], _jl_url(chat, p.get("thread"), p["id"]))
                                     for p in entry["posts"]]))
    except Exception as e:
        log.warning("Could not link journal posts for account %s (%s): %s", account, kind, e)


def _as_jpeg(data: bytes) -> bytes:
    """Re-encode a picture as a plain RGB JPEG (max 2560 px) - the safest thing Telegram accepts as a photo."""
    from io import BytesIO
    from PIL import Image
    im = Image.open(BytesIO(data)).convert("RGB")
    im.thumbnail((2560, 2560))
    out = BytesIO()
    im.save(out, "JPEG", quality=92)
    return out.getvalue()


async def watch_outbox(app: Application):
    bot = app.bot
    consecutive_errors = 0
    while True:
        try:
            jobs = await asyncio.to_thread(_prepare_outbox_batch)
            for job in jobs:
                text, photo_bytes, photo_name = job["text"], job["photo_bytes"], job["photo_name"]
                if job.get("kind") == "analysis" and CHAT_ID and not THREAD_ANALYSIS:
                    made = await _recreate_missing_topic(bot, "analysis")
                    if made:
                        job["targets"] = {(c, (made if t is None and str(c) == str(CHAT_ID) else t))
                                          for c, t in job["targets"]}
                for target_chat, target_thread in job["targets"]:
                    sent_msg = None
                    try:
                        if photo_bytes is not None:
                            try:
                                sent_msg = await bot.send_photo(
                                    chat_id=target_chat,
                                    message_thread_id=target_thread or None,
                                    photo=photo_bytes,
                                    caption=text[:1024],
                                )
                            except RetryAfter:
                                raise
                            except Exception as photo_err:
                                log.warning("send_photo failed for %s (%s: %s, %d bytes) - retrying as JPEG",
                                            photo_name, type(photo_err).__name__, photo_err,
                                            len(photo_bytes))
                                sent_msg = None
                                try:
                                    sent_msg = await bot.send_photo(
                                        chat_id=target_chat,
                                        message_thread_id=target_thread or None,
                                        photo=await asyncio.to_thread(_as_jpeg, photo_bytes),
                                        caption=text[:1024],
                                    )
                                except RetryAfter:
                                    raise
                                except Exception as jpg_err:
                                    log.warning("JPEG retry failed for %s (%s: %s) - sending as document",
                                                photo_name, type(jpg_err).__name__, jpg_err)
                                if sent_msg is None:
                                    sent_msg = await bot.send_document(
                                        chat_id=target_chat,
                                        message_thread_id=target_thread or None,
                                        document=photo_bytes,
                                        filename=photo_name or "attachment",
                                        caption=text[:1024],
                                    )
                        else:
                            sent_msg = await bot.send_message(
                                chat_id=target_chat,
                                message_thread_id=target_thread or None,
                                text=text,
                            )
                    except RetryAfter as e:
                        log.warning("Flood control hit sending %s to chat %s (retry_after=%s) - "
                                    "skipping this target for now", job["evt"].name, target_chat,
                                    getattr(e, "retry_after", "?"))
                    except Exception as send_err:
                        err_text = str(send_err).lower()
                        kind = job.get("kind", "log")

                        if "thread not found" in err_text:
                            if not _topic_heal_allowed(target_chat, kind):
                                log.warning("Failed to deliver %s to chat %s / thread %s: %s "
                                            "(topic was already recreated for this chat/kind "
                                            "recently - not recreating again, check the group "
                                            "manually)", job["evt"].name, target_chat,
                                            target_thread, send_err)
                                continue

                            is_global_chat = bool(CHAT_ID) and str(target_chat) == str(CHAT_ID)
                            if is_global_chat:
                                new_thread = await _recreate_missing_topic(bot, kind)
                                fixed_desc = "global settings"
                            else:
                                new_thread = await _recreate_topic_in_chat(bot, target_chat, kind)
                                fixed_desc = "0 user(s)"
                                if new_thread is not None:
                                    fixed = await asyncio.to_thread(
                                        heysolo_db.get_db().update_thread_for_chat,
                                        target_chat, kind, target_thread, new_thread)
                                    fixed_desc = f"{len(fixed)} user(s)"

                            if new_thread is None:
                                log.error("Could not recreate the missing '%s' topic in chat %s "
                                          "for %s.", kind, target_chat, job["evt"].name)
                                continue
                            log.warning("Recreated the '%s' topic in chat %s (was thread %s, now "
                                        "%s) - updated %s.", kind, target_chat,
                                        target_thread, new_thread, fixed_desc)
                            try:
                                if photo_bytes is not None:
                                    sent_msg = await bot.send_photo(chat_id=target_chat,
                                                          message_thread_id=new_thread,
                                                          photo=photo_bytes, caption=text[:1024])
                                else:
                                    sent_msg = await bot.send_message(chat_id=target_chat,
                                                            message_thread_id=new_thread, text=text)
                            except Exception as retry_err:
                                log.warning("Retry after recreating the topic still failed for "
                                            "%s: %s", job["evt"].name, retry_err)

                        elif ("chat not found" in err_text or "bot was kicked" in err_text
                              or "forbidden" in err_text or "not a member" in err_text):
                            if not _topic_heal_allowed(target_chat, "chatgone"):
                                continue
                            reset_uids = await asyncio.to_thread(
                                heysolo_db.get_db().reset_dest_to_dm_for_chat, target_chat)
                            if not reset_uids:
                                if CHAT_ID and str(target_chat) == str(CHAT_ID):
                                    log.error("The global report group (chat %s) is unreachable: "
                                              "%s. This cannot self-heal - set a new group as "
                                              "chat_id from the admin panel.", target_chat,
                                              send_err)
                                else:
                                    log.warning("Failed to deliver %s to chat %s / thread %s: %s "
                                                "(chat unreachable, no linked group users to "
                                                "fall back to DM)", job["evt"].name, target_chat,
                                                target_thread, send_err)
                                continue
                            log.warning("Chat %s is gone - switched %d user(s) back to DM: %s",
                                        target_chat, len(reset_uids), reset_uids)
                            for uid in reset_uids:
                                try:
                                    if photo_bytes is not None:
                                        await bot.send_photo(chat_id=uid, photo=photo_bytes,
                                                              caption=text[:1024])
                                    else:
                                        await bot.send_message(chat_id=uid, text=text)
                                except Exception as dm_err:
                                    log.warning("Could not DM %s after chat %s vanished: %s",
                                                uid, target_chat, dm_err)
                        else:
                            log.warning("Failed to deliver %s to chat %s / thread %s: %s",
                                        job["evt"].name, target_chat, target_thread, send_err)

                    if sent_msg is not None and job.get("kind") in ("trade", "result"):
                        await _journal_link(bot, job["kind"], job.get("account", ""), text,
                                            target_chat, target_thread, sent_msg)

                await asyncio.to_thread(_cleanup_event_files, job["evt"], job["photo_path"])
            consecutive_errors = 0
        except Exception as e:
            consecutive_errors += 1
            delay = min(OUTBOX_POLL_SECONDS * (2 ** min(consecutive_errors, 5)), 120)
            log.error("Outbox watcher error: %s (retrying in %ss)", e, delay)
            await asyncio.sleep(delay)
            continue
        await asyncio.sleep(OUTBOX_POLL_SECONDS)

BTN_BIAS = f"{G_BIAS} Bias"
BTN_EA = "EA Controller"
BTN_ACCOUNT = f"Account"
BTN_PROP = f"{G_PROP} Prop Panel"
BTN_STATUS = "📊 Running Panel"
BTN_ADMIN = f"{G_ADMIN} Admin"
BTN_SETTINGS = f"{G_SETTINGS} Settings"
LBL_EA_INPUTS = "📊 Running Panel"
LBL_STATUS = "📊 Running Panel"
LBL_PROP = f"{G_PROP} Prop Panel"
LBL_ACCOUNT = f"{G_ACCOUNT} Account info"

_TOGGLE_RE = re.compile(
    r"^\s*\S*\s*(Mode|Trading)\s*(?:\(.*\)|[:\u00b7\-]\s*\S+)\s*$", re.IGNORECASE)

def toggle_kind(text: str) -> str | None:
    m = _TOGGLE_RE.match(text or "")
    return m.group(1).capitalize() if m else None

def is_button(text: str, key: str) -> bool:
    return text in L.variants(key)

def build_main_keyboard(user_id: int, st: "AccountState | None" = None,
                         login: str | None = None) -> ReplyKeyboardMarkup:
    st = st or AccountState()
    lang = L.get_lang(user_id)
    caps = expert_caps(user_id)
    top_row = [L.t(lang, "btn_account")]
    if caps["has_bias"] or caps["has_mode"] or caps["has_trading"]:
        top_row.insert(0, L.t(lang, "btn_ea"))
    rows = [top_row, [L.t(lang, "btn_eas")]]
    if heysolo_db.is_admin(user_id):
        rows.append([BTN_ADMIN, L.t(lang, "btn_language")])
    else:
        rows.append([L.t(lang, "btn_settings"), L.t(lang, "btn_language")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True)

def language_picker_view(user_id: int | None = None) -> dict:
    current = L.get_lang(user_id) if L.has_lang(user_id) else None
    return {"text": L.t("en", "lang_prompt"),
            "reply_markup": InlineKeyboardMarkup(L.picker_rows(InlineKeyboardButton, current)),
            "parse_mode": ParseMode.HTML}

def bias_keyboard(login: str, st: AccountState, lang: str = "en") -> InlineKeyboardMarkup | None:
    syms = get_symbols_for_login(login)
    if not syms:
        return None
    emoji = {1: G_BULL, -1: G_BEAR, 0: G_FLAT}
    rows, row = [], []
    for s in syms:
        row.append(InlineKeyboardButton(f"{emoji[st.bias.get(s, 0)]} {s}", callback_data=f"SYM_{s}"))
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton(L.t(lang, "bias_back_ea"), callback_data="EA_OPEN")])
    return InlineKeyboardMarkup(rows)

def _account_tag(login: str) -> str:
    if len(list_accounts()) > 1:
        return f"<code>{login}</code>\n"
    return ""

def bias_header(login: str, st: "AccountState", lang: str = "en") -> str:
    manual = (st.mode == "MANUAL")
    glyph = G_MANUAL if manual else G_AUTO
    mode_line = L.t(lang, "bias_mode_manual" if manual else "bias_mode_auto", g=glyph)
    return (
        f"{_account_tag(login)}"
        f"{L.t(lang, 'bias_title')}\n"
        f"{mode_line}\n"
        f"{L.t(lang, 'bias_legend')}"
    )

def _ago_text(ts: int, lang: str = "en") -> str:
    ts = int(ts or 0)
    if ts <= 0:
        return L.t(lang, "ago_unknown")
    return L.ago(lang, time.time() - ts)

def _last_control_line(login: str, lang: str = "en") -> str:
    info = heysolo_db.get_control_change(login)
    if not info or not info.get("user_id"):
        return L.t(lang, "last_change_none")
    who = user_label(info["user_id"], heysolo_db.get_user_names(), with_id=False)
    bits = [who]
    if info.get("action"):
        bits.append(html.escape(L.translate_action(lang, info["action"])))
    bits.append(_ago_text(info.get("changed_at") or 0, lang))
    return L.t(lang, "last_change", bits=ltr(' \u00b7 '.join(bits)) if lang == "en"
               else ' \u00b7 '.join(bits))

def mode_label(mode: str, lang: str = "en") -> str:
    return L.t(lang, "manual") if (mode or "").upper() == "MANUAL" else L.t(lang, "auto")

def trading_label(on: bool, lang: str = "en") -> str:
    return L.t(lang, "on_cap") if on else L.t(lang, "off_cap")

def _pending_note(st: "AccountState", key: str, lang: str = "en") -> str:
    if key not in st.pending:
        return ""
    return L.t(lang, "pending_note", n=pending_age(st, key))

def ea_controller_view(user_id: int, login: str, st: "AccountState") -> dict:
    caps = expert_caps(user_id)
    lang = L.get_lang(user_id)

    if not (caps["has_mode"] or caps["has_trading"] or caps["has_bias"]):
        text = no_expert_text(lang) if not caps.get("code") else L.t(
            lang, "ea_nothing", name=html.escape(caps.get('display_name') or L.t(lang, "this_ea")))
        return {"text": text, "parse_mode": ParseMode.HTML,
                "reply_markup": InlineKeyboardMarkup(
                    [[InlineKeyboardButton(L.t(lang, "btn_close"), callback_data="EA_CLOSE")]])}

    manual = (st.mode or "").upper() == "MANUAL"
    mode_now = mode_label(st.mode, lang)
    mode_next = L.t(lang, "auto") if manual else L.t(lang, "manual")
    trade_now = trading_label(st.trading, lang)
    trade_next = L.t(lang, "off_cap") if st.trading else L.t(lang, "on_cap")
    mode_glyph = G_MANUAL if manual else G_AUTO
    trade_glyph = G_ON if st.trading else ""

    lines = [f"{G_EXPERT} <b>{html.escape(str(login))} · "
             f"{html.escape(caps.get('display_name') or 'EA')}</b>", RULE]
    if caps["has_mode"]:
        lines.append(L.t(lang, "ea_mode_line", g=mode_glyph, now=mode_now,
                         note=_pending_note(st, 'mode', lang)))
    if caps["has_trading"]:
        lines.append(L.t(lang, "ea_trading_line", g=trade_glyph, now=trade_now,
                         note=_pending_note(st, 'trading', lang)).lstrip())
    lines.append(RULE)
    lines.append(_last_control_line(login, lang))
    lines.append(L.t(lang, "ea_read_at", time=ltr(datetime.now(NY_TZ).strftime('%H:%M:%S'))))

    rows = []
    if caps["has_mode"]:
        rows.append([
            InlineKeyboardButton(L.t(lang, "mode_value", v=mode_now), callback_data="EA_MODE_INFO"),
            InlineKeyboardButton(f"→ {mode_next}", callback_data="EA_MODE_SET"),
        ])
    if caps["has_trading"]:
        rows.append([
            InlineKeyboardButton(L.t(lang, "trading_value", v=trade_now), callback_data="EA_TRADING_INFO"),
            InlineKeyboardButton(f"→ {trade_next}", callback_data="EA_TRADING_SET"),
        ])
    if caps["has_bias"]:
        picker = (L.t(lang, "btn_bias_picker_mode", mode=mode_now) if caps["has_mode"]
                  else L.t(lang, "btn_bias_picker"))
        rows.append([InlineKeyboardButton(picker, callback_data="EA_BIAS")])

    rows.append([InlineKeyboardButton(L.t(lang, "btn_refresh"), callback_data="EA_REFRESH"),
                 InlineKeyboardButton(L.t(lang, "btn_close_x"), callback_data="EA_CLOSE")])

    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(rows),
            "parse_mode": ParseMode.HTML}

async def show_ea_panel(q, user_id: int, login: str, st: "AccountState") -> None:
    v = await asyncio.to_thread(ea_controller_view, user_id, login, st)
    await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                 parse_mode=v["parse_mode"])

async def apply_control_toggle(q, uid: int, login: str, key: str) -> None:
    lang = L.get_lang(uid)
    async with control_lock(login):
        st = await asyncio.to_thread(refresh_state, login)
        if key == "mode":
            target = "AUTO" if (st.mode or "").upper() == "MANUAL" else "MANUAL"
            st.mode = target
            action = f"Mode {mode_label(target)}"
            toast = L.t(lang, "mode_value", v=mode_label(target, lang))
        else:
            target = not st.trading
            st.trading = target
            action = f"Trading {trading_label(target)}"
            toast = L.t(lang, "trading_value", v=trading_label(target, lang))
        mark_pending(st, key, target)
        ok = await write_control(login, st)
        if not ok:
            clear_pending(st, key)
            st = await asyncio.to_thread(refresh_state, login)
    if ok:
        await asyncio.to_thread(heysolo_db.record_control_change, login, uid,
                                action, st.mode, st.trading)
        await q.answer(L.t(lang, "toast_sent", toast=toast))
    else:
        await q.answer(L.t(lang, "write_failed"), show_alert=True)
    await show_ea_panel(q, uid, login, st)

def accounts_list_view(user_id: int) -> dict:
    lang = L.get_lang(user_id)
    accounts = visible_accounts(user_id)
    active = resolve_login(user_id)
    rows = []
    for a in accounts:
        d = read_dashboard(a["login"]) or {}
        mark = G_ROW if a["login"] == active else G_NEUTRAL
        bal = f"{d['balance']:,.0f}" if d else "-"
        label = f"{mark} {a['login']} \u00b7 {a['broker'] or '-'} \u00b7 {bal} {a['currency'] or ''}".strip()
        rows.append([InlineKeyboardButton(label, callback_data=f"ACC_VIEW_{a['login']}")])
    text = L.t(lang, "accounts_title", n=len(accounts), active=active or '-')
    return {"text": text, "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def account_detail_view(user_id: int, login: str) -> dict:
    lang = L.get_lang(user_id)
    active = resolve_login(user_id)
    text = format_account_info_message(login, lang)
    kb_rows = []
    if login != active:
        kb_rows.append([InlineKeyboardButton(L.t(lang, "set_active"), callback_data=f"ACC_SET_{login}")])
    kb_rows.append([InlineKeyboardButton(L.t(lang, "btn_positions"), callback_data=f"POS_VIEW_{login}"),
                    InlineKeyboardButton(L.t(lang, "btn_today"), callback_data=f"TDY_VIEW_{login}"),
                    InlineKeyboardButton(L.t(lang, "btn_yesterday"), callback_data=f"YST_VIEW_{login}")])
    kb_rows.append([InlineKeyboardButton(L.t(lang, "lbl_status"), callback_data=f"STAT_VIEW_{login}"),
                    InlineKeyboardButton(L.t(lang, "lbl_prop"), callback_data=f"PROP_VIEW_{login}")])
    kb_rows.append([InlineKeyboardButton(L.t(lang, "btn_eas"), callback_data=f"EAS_L_{login}")])
    kb_rows.append([InlineKeyboardButton(L.t(lang, "btn_all_accounts"), callback_data="ACC_LIST")])
    return {"text": text, "reply_markup": InlineKeyboardMarkup(kb_rows), "parse_mode": ParseMode.HTML}

def prop_list_view(user_id: int) -> dict:
    lang = L.get_lang(user_id)
    accounts = visible_accounts(user_id)
    active = resolve_login(user_id)
    rows = []
    for a in accounts:
        d = read_dashboard(a["login"]) or {}
        if d.get("account_failed"):
            mark = E_BREACHED
        elif d.get("challenge_passed"):
            mark = E_MET
        else:
            mark = E_PROGRESS
        cur_login = a["login"]
        tag = f" {G_ROW}" if cur_login == active else ""
        label = L.t(lang, "prop_target_label", mark=mark, login=cur_login,
                    pct=f"{d.get('target_pct', 0):.1f}", tag=tag)
        rows.append([InlineKeyboardButton(label, callback_data=f"PROP_VIEW_{cur_login}")])
    text = L.t(lang, "prop_list_title", n=len(accounts), active=active or '-')
    return {"text": text, "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def prop_detail_view(user_id: int, login: str) -> dict:
    lang = L.get_lang(user_id)
    text = format_prop_panel_message(login, lang)
    kb_rows = [
        [InlineKeyboardButton(L.t(lang, "btn_refresh"), callback_data=f"PROP_VIEW_{login}")],
        [InlineKeyboardButton(L.t(lang, "btn_alert_settings"), callback_data=f"PROP_ALERTS_{login}")],
        [InlineKeyboardButton(L.t(lang, "btn_back_account"), callback_data=f"ACC_VIEW_{login}")],
    ]
    return {"text": text, "reply_markup": InlineKeyboardMarkup(kb_rows), "parse_mode": ParseMode.HTML}

def settings_detail_view(user_id: int, login: str) -> dict:
    lang = L.get_lang(user_id)
    text = format_settings_panel_message(login, lang)
    kb_rows = [
        [InlineKeyboardButton(L.t(lang, "btn_refresh"), callback_data=f"SETT_VIEW_{login}"),
         InlineKeyboardButton(L.t(lang, "btn_run_compact"), callback_data=f"STAT_VIEW_{login}")],
        [InlineKeyboardButton(L.t(lang, "btn_back_account"), callback_data=f"ACC_VIEW_{login}")],
    ]
    return {"text": text, "reply_markup": InlineKeyboardMarkup(kb_rows), "parse_mode": ParseMode.HTML}

def status_list_view(user_id: int) -> dict:
    lang = L.get_lang(user_id)
    accounts = visible_accounts(user_id)
    active = resolve_login(user_id)
    rows = []
    for a in accounts:
        cur_login = a["login"]
        link = read_link(cur_login)
        tag = f" {G_ROW}" if cur_login == active else ""
        rows.append([InlineKeyboardButton(
            f"{_link_button_label(link, lang)} · {cur_login}{tag}",
            callback_data=f"STAT_VIEW_{cur_login}")])
    text = L.t(lang, "status_list_title", n=len(accounts), active=active or '-')
    return {"text": text, "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def status_detail_view(user_id: int, login: str) -> dict:
    lang = L.get_lang(user_id)
    text = format_status_panel_message(login, lang)
    kb_rows = [
        [InlineKeyboardButton(L.t(lang, "btn_refresh"), callback_data=f"STAT_VIEW_{login}"),
         InlineKeyboardButton(L.t(lang, "btn_run_full"), callback_data=f"SETT_VIEW_{login}")],
        [InlineKeyboardButton(L.t(lang, "btn_back_account"), callback_data=f"ACC_VIEW_{login}")],
    ]
    return {"text": text, "reply_markup": InlineKeyboardMarkup(kb_rows), "parse_mode": ParseMode.HTML}

def _prop_array(text: str, anchor: str) -> list[str]:
    m = re.search(anchor, text)
    if not m:
        return []
    start = m.end()
    depth = 1
    i = start
    while i < len(text) and depth:
        c = text[i]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        i += 1
    body = text[start:i - 1]
    rows = []
    level = 0
    begin = None
    for j, c in enumerate(body):
        if c == "{":
            if level == 0:
                begin = j + 1
            level += 1
        elif c == "}":
            level -= 1
            if level == 0 and begin is not None:
                rows.append(body[begin:j])
                begin = None
    return rows

def _px(value: float) -> str:
    if not value:
        return "-"
    text = f"{value:.5f}".rstrip("0")
    whole, _, frac = text.partition(".")
    return f"{whole}.{frac.ljust(2, '0')}"

_RE_STAMP = re.compile(r"(\d{4})\.(\d{2})\.(\d{2})\s+(\d{2}):(\d{2})(?::(\d{2}))?")

def _stamp_secs(stamp: str) -> int | None:
    m = _RE_STAMP.search(stamp or "")
    if not m:
        return None
    y, mo, dd, hh, mi, ss = (int(x or 0) for x in m.groups())
    return ((y * 372 + mo * 31 + dd) * 24 + hh) * 3600 + mi * 60 + ss

QUICK_RAIL_PCT = 50

def _quick_secs(r: dict) -> int | None:
    a, b = _stamp_secs(r.get("open_time")), _stamp_secs(r.get("close_time"))
    if a is None or b is None:
        return None
    d = b - a
    return d if 0 <= d < 60 else None

def _hhmm(stamp: str) -> str:
    return stamp[11:16] if len(stamp) >= 16 else stamp

def read_open_positions(login: str) -> list[dict] | None:
    path = data_path(login)
    if not path.exists():
        return None
    text = _read_text_resilient(path)
    if text is None:
        return None
    out = []
    for body in _prop_array(text, r"\bopenPositions\s*:\s*\["):
        out.append({
            "ticket": int(_pnum(body, "ticket")),
            "symbol": _pstr(body, "symbol"),
            "type": _pstr(body, "type"),
            "volume": _pnum(body, "volume"),
            "open": _pnum(body, "openPrice"),
            "price": _pnum(body, "currentPrice"),
            "sl": _pnum(body, "sl"),
            "tp": _pnum(body, "tp"),
            "profit": _pnum(body, "profit"),
            "swap": _pnum(body, "swap"),
            "time": _pstr(body, "openTime"),
        })
    return out

def read_trades_block(login: str, key: str) -> list[dict] | None:
    path = data_path(login)
    if not path.exists():
        return None
    text = _read_text_resilient(path)
    if text is None:
        return None
    anchor = rf"\b{key}\s*:\s*\{{\s*trades\s*:\s*\["
    if not re.search(anchor, text):
        return None
    out = []
    for body in _prop_array(text, anchor):
        out.append({
            "ticket": int(_pnum(body, "ticket")),
            "symbol": _pstr(body, "symbol"),
            "type": _pstr(body, "type"),
            "volume": _pnum(body, "volume"),
            "open": _pnum(body, "openPrice"),
            "close": _pnum(body, "closePrice"),
            "net": _pnum(body, "net"),
            "open_time": _pstr(body, "openTime"),
            "close_time": _pstr(body, "closeTime"),
        })
    return out

def _fit_blocks(header: list[str], blocks: list[str], lang: str, limit: int = 3700) -> list[str]:
    lines = list(header)
    used = sum(len(x) + 1 for x in lines)
    shown = 0
    for block in blocks:
        if used + len(block) + 2 > limit:
            break
        lines.append("")
        lines.append(block)
        used += len(block) + 2
        shown += 1
    if shown < len(blocks):
        lines.append("")
        lines.append(L.t(lang, "list_more", n=len(blocks) - shown))
    return lines

def _tabs_keyboard(lang: str, login: str, current: str) -> InlineKeyboardMarkup:
    items = (
        ("pos", "btn_positions", "POS_VIEW_"),
        ("tdy", "btn_today", "TDY_VIEW_"),
        ("yst", "btn_yesterday", "YST_VIEW_"),
    )
    tabs = []
    for tag, key, prefix in items:
        label = L.t(lang, key)
        if tag == current:
            label = f"• {label}"
        tabs.append(InlineKeyboardButton(label, callback_data=f"{prefix}{login}"))
    own = {"pos": "POS_VIEW_", "tdy": "TDY_VIEW_", "yst": "YST_VIEW_"}[current]
    rows = [
        tabs,
        [InlineKeyboardButton(L.t(lang, "btn_refresh"), callback_data=f"{own}{login}"),
         InlineKeyboardButton(L.t(lang, "btn_back_account"), callback_data=f"ACC_VIEW_{login}")],
    ]
    return InlineKeyboardMarkup(rows)

def positions_view(user_id: int, login: str) -> dict:
    lang = L.get_lang(user_id)
    d = read_dashboard(login)
    rows = read_open_positions(login) if d else None
    if d is None or rows is None:
        text = L.t(lang, "acc_no_data")
    else:
        cur = d.get("currency") or ""
        header = [L.t(lang, "pos_title", login=login)]
        blocks = []
        if not rows:
            header += ["", L.t(lang, "pos_none")]
        else:
            total = sum(r["profit"] + r["swap"] for r in rows)
            header += [L.t(lang, "pos_total", v=L.sp(ltr(f"{total:+,.2f} {cur}")), n=len(rows))]
            for r in rows:
                pl = r["profit"] + r["swap"]
                mark = "▲" if pl >= 0 else "▼"
                blocks.append("\n".join([
                    L.t(lang, "trade_l1", mark=mark, sym=html.escape(r["symbol"]), side=r["type"],
                        vol=ltr(format(r["volume"], "g")), pl=L.sp(ltr(f"{pl:+,.2f} {cur}")), cur=""),
                    L.t(lang, "pos_l2", prices=ltr(f"{_px(r['open'])} → {_px(r['price'])}"),
                        when=ltr(_hhmm(r["time"]))),
                    L.t(lang, "pos_l3", sl=ltr(_px(r["sl"])), tp=ltr(_px(r["tp"]))),
                ]))
        text = "\n".join(_fit_blocks(header, blocks, lang) + _dashboard_footer(d, login, lang))
    return {"text": text, "reply_markup": _tabs_keyboard(lang, login, "pos"), "parse_mode": ParseMode.HTML}

def _trades_view(user_id: int, login: str, key: str, tab: str) -> dict:
    lang = L.get_lang(user_id)
    d = read_dashboard(login)
    rows = read_trades_block(login, key) if d else None
    if d is None:
        text = L.t(lang, "acc_no_data")
    elif rows is None:
        text = L.t(lang, "acc_no_data" if key == "today" else "yst_need_ea")
    else:
        cur = d.get("currency") or ""
        header = [L.t(lang, f"{tab}_title", login=login)]
        blocks = []
        if not rows:
            header += ["", L.t(lang, f"{tab}_none")]
        else:
            total = sum(r["net"] for r in rows)
            wins = sum(1 for r in rows if r["net"] > 0)
            losses = sum(1 for r in rows if r["net"] < 0)
            rate = round(100.0 * wins / len(rows))
            header += [L.t(lang, "tdy_summary", n=len(rows), w=wins, l=losses,
                           v=L.sp(ltr(f"{total:+,.2f} {cur}")), rate=rate, bar=_bar(wins, len(rows)))]
            quick_rows = [r for r in rows if _quick_secs(r) is not None]
            if quick_rows:
                quick_net = sum(r["net"] for r in quick_rows if r["net"] > 0)
                header += [L.t(lang, "quick_summary", n=len(quick_rows),
                               v=L.sp(ltr(f"{quick_net:+,.2f}")),
                               pct=QUICK_RAIL_PCT,
                               half=L.sp(ltr(f"{quick_net * QUICK_RAIL_PCT / 100:+,.2f} {cur}")))]
            for r in rows:
                mark = "▲" if r["net"] > 0 else ("▼" if r["net"] < 0 else "▬")
                q = _quick_secs(r)
                blocks.append("\n".join([
                    L.t(lang, "trade_l1", mark=mark, sym=html.escape(r["symbol"]), side=r["type"],
                        vol=ltr(format(r["volume"], "g")), pl=L.sp(ltr(f"{r['net']:+,.2f} {cur}")), cur=""),
                    L.t(lang, "trade_l2", prices=ltr(f"{_px(r['open'])} → {_px(r['close'])}"),
                        times=ltr(f"{_hhmm(r['open_time'])} → {_hhmm(r['close_time'])}" + (f" | ⚡ {q}s" if q is not None else ""))),
                ]))
        text = "\n".join(_fit_blocks(header, blocks, lang) + _dashboard_footer(d, login, lang))
    return {"text": text, "reply_markup": _tabs_keyboard(lang, login, tab), "parse_mode": ParseMode.HTML}

def today_trades_view(user_id: int, login: str) -> dict:
    return _trades_view(user_id, login, "today", "tdy")

def yesterday_trades_view(user_id: int, login: str) -> dict:
    return _trades_view(user_id, login, "yesterday", "yst")

TOPIC_KIND_LABELS = {"bias": "Bias", "trade": "Trades", "log": "Logs", "result": "Results", "alert": "Alerts", "public": "Public", "analysis": "Analysis"}

def topic_label(kind: str, lang: str = "en") -> str:
    if kind in TOPIC_KIND_LABELS:
        return L.t(lang, f"topic_{kind}")
    return kind

def _dest_line(user_id: int) -> str:
    lang = L.get_lang(user_id)
    dest = heysolo_db.get_user_dest(user_id)
    if dest["mode"] == "dm":
        return L.t(lang, "dest_dm")
    chat = dest.get("chat_id") or CHAT_ID
    return L.t(lang, "dest_group", chat=chat) if chat else L.t(lang, "dest_group_unset")


def _active_kinds(user_id: int | None) -> list[str]:
    caps = expert_caps(user_id)
    return [k for k in ("bias", "trade", "log", "result", "alert") if k in caps.get("notify_kinds", [])]

def user_settings_view(user_id: int, login: str | None) -> dict:
    lang = L.get_lang(user_id)
    kinds = _active_kinds(user_id)
    lang_row = [InlineKeyboardButton(L.t(lang, "btn_lang_current"), callback_data=L.LANG_OPEN_CB)]

    if not kinds:
        caps = expert_caps(user_id)
        detail = (
            L.t(lang, "no_events", name=caps['display_name'])
            if caps.get("code") else no_expert_text(lang)
        )
        text = f"{L.t(lang, 'my_settings')}\n{detail}"
        kb = InlineKeyboardMarkup([lang_row, [InlineKeyboardButton(
            L.t(lang, "btn_back_close"), callback_data="SET_CLOSE")]])
        return {"text": text, "reply_markup": kb, "parse_mode": ParseMode.HTML}

    dest = heysolo_db.get_user_dest(user_id)
    in_group = dest["mode"] == "group"
    dm_mark = "" if in_group else f"{G_OK} "
    gr_mark = f"{G_OK} " if in_group else ""
    rows = [[
        InlineKeyboardButton(f"{dm_mark}{L.t(lang, 'btn_here_bot')}", callback_data="SET_DEST_DM"),
        InlineKeyboardButton(f"{gr_mark}{L.t(lang, 'btn_my_group')}", callback_data="SET_DEST_GROUP"),
    ]]

    text = (
        f"{L.t(lang, 'my_settings')}\n"
        + L.t(lang, "settings_body", ea=expert_caps(user_id)['display_name'] or '-',
              login=login or '-', dest=_dest_line(user_id))
    )

    switches = heysolo_db.get_user_notify(user_id)
    for k in kinds:
        on = switches.get(k, True)
        rows.append([
            InlineKeyboardButton(topic_label(k, lang), callback_data=f"SET_NTOG_{k}"),
            InlineKeyboardButton(G_BELL if on else G_MUTE, callback_data=f"SET_NTOG_{k}"),
        ])

    text += L.t(lang, "settings_hint_group" if in_group else "settings_hint_dm")

    rows.append(lang_row)
    rows.append([InlineKeyboardButton(L.t(lang, "btn_back_close"), callback_data="SET_CLOSE")])
    return {"text": text, "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

async def provision_user_topics(bot, chat_id: int, user_id: int,
                                kinds: list[str]) -> tuple[int, int]:
    db = heysolo_db.get_db()
    lang = L.get_lang(user_id)
    made, failed = 0, 0
    for k in kinds:
        try:
            topic = await bot.create_forum_topic(
                chat_id=chat_id, name=topic_label(k, lang))
            db.set_user_thread(user_id, k, topic.message_thread_id)
            made += 1
        except TelegramError as exc:
            log.info("create_forum_topic(%s) failed for %s: %s", k, user_id, exc)
            try:
                db.set_user_thread(user_id, k, None)
            except Exception:
                pass
            failed += 1
        except Exception as exc:
            log.warning("create_forum_topic(%s) error for %s: %s", k, user_id, exc)
            failed += 1
    return made, failed


def group_prompt_text(bot_username: str, lang: str = "en") -> str:
    return L.t(lang, "group_prompt", bot=bot_username)

_name_seen: dict[int, tuple[str, str]] = {}


_FSI, _PDI, _LRI = "\u2068", "\u2069", "\u2066"

def iso(value: object) -> str:
    return f"{_FSI}{value}{_PDI}"

def ltr(value: str) -> str:
    return f"{_LRI}{value}{_PDI}"


def user_label(uid: int, names: dict | None = None, with_id: bool = True) -> str:
    info = (names or {}).get(int(uid)) or {}
    name = (info.get("display_name") or "").strip()
    handle = (info.get("username") or "").strip()
    if not name:
        name = f"@{handle}" if handle else ""
    if not name:
        return f"ID {uid}"
    return f"{iso(name)} \u00b7 ID {uid}" if with_id else iso(name)


async def guard(update: Update) -> bool:
    tg_user = update.effective_user
    if not is_allowed(tg_user.id):
        if L.has_lang(tg_user.id):
            denied = L.tu(tg_user.id, "not_authorized")
        else:
            denied = "\n".join(L.t(code, "not_authorized") for code in L.LANGS)
        await update.effective_message.reply_text(denied)
        return False
    seen = (tg_user.full_name or "", tg_user.username or "")
    if _name_seen.get(tg_user.id) != seen:
        _name_seen[tg_user.id] = seen
        try:
            await asyncio.to_thread(heysolo_db.remember_user, tg_user.id,
                                    tg_user.full_name, tg_user.username)
        except Exception as exc:
            log.debug("remember_user failed for %s: %s", tg_user.id, exc)
    return True


async def resolve_missing_names(bot) -> None:
    try:
        names = await asyncio.to_thread(heysolo_db.get_user_names)
    except Exception:
        return
    for uid, info in names.items():
        if info.get("display_name") or info.get("username"):
            continue
        try:
            chat = await bot.get_chat(uid)
        except Exception:
            continue
        await asyncio.to_thread(heysolo_db.remember_user, uid,
                                getattr(chat, "full_name", None) or chat.title,
                                getattr(chat, "username", None))

async def build_home(uid: int) -> tuple[str, object]:
    lang = L.get_lang(uid)
    login = await asyncio.to_thread(resolve_login, uid)
    st = await asyncio.to_thread(refresh_state, login) if login else AccountState()
    caps = await asyncio.to_thread(expert_caps, uid)
    text = L.t(lang, "start_ready")
    if caps["has_mode"]:
        text += "\n" + L.t(lang, "start_mode", mode=mode_label(st.mode, lang))
    if caps["has_trading"]:
        text += "\n" + L.t(lang, "start_trading", state=trading_label(st.trading, lang))

    if not heysolo_db.get_admin_ids():
        text += "\n\n" + L.t(lang, "start_no_admin")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(L.t(lang, "btn_claim"), callback_data="ADM_CLAIM")]])
        return text, kb

    if caps.get("code"):
        text += "\n" + L.t(lang, "start_ea", name=caps['display_name'])
    else:
        text += "\n" + L.t(lang, "start_no_ea_admin" if heysolo_db.is_admin(uid) else "start_no_ea_user")
    kb = await asyncio.to_thread(build_main_keyboard, uid, st, login)
    return text, kb

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    uid = update.effective_user.id
    if not L.has_lang(uid):
        v = language_picker_view(uid)
        await update.effective_message.reply_text(v["text"], reply_markup=v["reply_markup"],
                                                  parse_mode=v["parse_mode"])
        return
    text, kb = await build_home(uid)
    await update.effective_message.reply_text(text, reply_markup=kb, parse_mode=ParseMode.HTML)

async def cmd_language(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    v = language_picker_view(update.effective_user.id)
    await update.effective_message.reply_text(v["text"], reply_markup=v["reply_markup"],
                                              parse_mode=v["parse_mode"])

_pending: dict[int, str] = {}
_DIGITS_TO_ASCII = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩٫", "01234567890123456789.")
CANCEL_WORDS = {"cancel", "/cancel", "لغو", "انصراف"}

async def restore_menu_button(bot) -> None:
    try:
        await bot.set_chat_menu_button(menu_button=MenuButtonCommands())
    except TelegramError as e:
        log.warning("Menu button not restored: %s", e)

def dash_view() -> dict:
    st = dash_server.status()
    url = st["url"]
    if st["running"]:
        state = "online" + (f" · port {st['port']}" if st["tls"] else "")
    else:
        state = "offline" + (f" ({html.escape(st['error'])})" if st["error"] else "")
    rows = []
    if url and st["running"]:
        rows.append([InlineKeyboardButton("◌  Open Dashboard  ◌", web_app=WebAppInfo(url=url))])
    rows.append([InlineKeyboardButton("✎  Domain", callback_data="ADM_DS_SET"),
                 InlineKeyboardButton("⟳  Refresh", callback_data="ADM_DS")])
    rows.append([InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_PANEL")])
    lines = ["◈ <b>Dashboard</b>", "━━━━━━━━━━━━━━",
             f"{G_ROW} Server   <b>{state}</b>",
             f"{G_ROW} Domain   <code>{html.escape(st['domain']) if st['domain'] else 'not set'}</code>"]
    if st["domain"]:
        dns = st["dns"] or {}
        if not dns.get("ok"):
            lines.append(f"{G_ROW} DNS      <b>not found</b> - add an A record for this domain to the server IP")
        else:
            lines.append(f"{G_ROW} DNS      <b>ok</b> · " + ("Cloudflare" if dns.get("cloudflare") else "direct"))
        last = st["last"]
        if st.get("le"):
            lines.append(f"{G_ROW} HTTPS    <b>Let's Encrypt</b>" + (f" · until {st['not_after']}" if st["not_after"] else ""))
        elif st["busy"]:
            lines.append(f"{G_ROW} HTTPS    <b>requesting certificate...</b>")
        elif last and not last.get("ok"):
            lines.append(f"{G_ROW} HTTPS    <b>temporary</b> · {html.escape(str(last.get('msg') or ''))[:200]}")
        else:
            lines.append(f"{G_ROW} HTTPS    <b>temporary</b> · certificate pending")
        lines.append("")
        lines.append("Tap Open Dashboard to launch it inside Telegram." if st.get("le")
                     else "Wait for the Let's Encrypt certificate, then tap ⟳ Refresh.")
    else:
        lines += ["", "Send your domain with ✎ Domain. HTTPS and the address are set up automatically."]
    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def admin_panel_view() -> dict:
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton(f"{G_USER} Access", callback_data="ADM_ACCESS"),
         InlineKeyboardButton("📓 Chat Journal", callback_data="ADM_REPORT")],
        [InlineKeyboardButton("🗂 Files", callback_data="ADM_COMMON"),
         InlineKeyboardButton("📡 Copy Server", callback_data="ADM_CP")],
        [InlineKeyboardButton("🧭 Liquidity Hunter Feed", callback_data="ADM_BF"),
         InlineKeyboardButton("💾 Backup", callback_data="ADM_BK")],
        [InlineKeyboardButton("◈ Public Poster", callback_data="ADM_PB"),
         InlineKeyboardButton("◌ Dashboard", callback_data="ADM_DS")],
        [InlineKeyboardButton("▶ YouTube Live", callback_data="ADM_YT")],
    ])
    return {
        "text": f"{G_ADMIN} <b>Admin</b>\nPick an option.",
        "reply_markup": kb,
        "parse_mode": ParseMode.HTML,
    }

def access_view() -> dict:
    admin_ids = heysolo_db.get_admin_ids()
    user_ids = heysolo_db.get_user_ids()
    all_ids = sorted(set(admin_ids) | set(user_ids))
    names = heysolo_db.get_user_names()
    experts = heysolo_db.get_user_experts()
    db = heysolo_db.get_db()
    rows = []
    for i in all_ids:
        role_icon = G_ADMIN if i in admin_ids else G_USER
        n_acc = len(db.get_user_logins(i))
        exp = experts.get(i)
        ea_label = exp["display_name"] if exp else G_WAIT
        who = user_label(i, names, with_id=False)
        rows.append([InlineKeyboardButton(
            ltr(f"{role_icon} {who}  \u2502  {G_EXPERT} {ea_label}  \u2502  {G_ACCOUNT} {n_acc}"),
            callback_data=f"ADM_UDET_{i}")])
    rows.append([InlineKeyboardButton(f"{G_ADD} Add User", callback_data="ADM_ADDUSER"),
                 InlineKeyboardButton(f"{G_ACCOUNT} Accounts", callback_data="ADM_ACCOUNTS")])
    rows.append([InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_PANEL")])
    text = (
        f"{G_USER} <b>Access</b>\nTap a person to manage their role and account access."
        if all_ids else
        f"{G_USER} <b>Access</b>\nNo one added yet."
    )
    text += (
        f"\n{G_ROW} Each row: <b>who</b> \u2502 {G_EXPERT} <b>EA</b> \u2502 {G_ACCOUNT} <b>accounts granted</b>"
        f"\n{G_ROW} {G_ADMIN} admin \u00b7 {G_USER} user \u00b7 {G_EXPERT}{G_WAIT} means no EA yet"
        f"\n<i>No EA means no EA Controller for that person until you assign one.</i>"
    )
    return {"text": text, "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def user_detail_view(target_uid: int) -> dict:
    admin_ids = heysolo_db.get_admin_ids()
    is_admin_role = target_uid in admin_ids
    db = heysolo_db.get_db()
    granted = set(db.get_user_logins(target_uid))
    accounts = list_accounts()
    cur_expert = heysolo_db.get_expert_for_user(target_uid)
    cur_expert_id = (cur_expert or {}).get("id")

    role_label = "Admin" if is_admin_role else "User"
    _names = heysolo_db.get_user_names()
    who = user_label(target_uid, _names, with_id=False)
    handle = ((_names.get(int(target_uid)) or {}).get("username") or "").strip()
    lines = [
        f"{G_USER} <b>{who}</b>",
        f"{G_ROW} Telegram ID: <code>{target_uid}</code>",
    ]
    if handle:
        lines.append(f"{G_ROW} Username: <code>@{handle}</code>")
    lines.append(f"{G_ROW} Role: <b>{role_label}</b>")
    rows = [[InlineKeyboardButton(
        f"Make {'regular User' if is_admin_role else 'Admin'}",
        callback_data=f"ADM_UROLE_{target_uid}")]]

    if cur_expert:
        supports = [name for flag, name in (("has_bias", "Bias"),
                                            ("has_mode", "Mode"),
                                            ("has_trading", "Trading"))
                    if cur_expert.get(flag)]
        lines.append(f"{G_EXPERT} EA: <b>{cur_expert['display_name']}</b>")
        lines.append(f"{G_ROW} Buttons: <b>{', '.join(supports) if supports else 'none'}</b>")
        kinds = cur_expert.get("notify_kinds") or []
        lines.append(f"{G_ROW} Events: <b>{', '.join(kinds) if kinds else 'none'}</b>")
    else:
        lines.append(f"{G_EXPERT} EA: <b>{G_WAIT} not assigned</b> - this person gets no "
                     "EA Controller and no event routing until you pick one.")
    lines.append(f"{G_ROW} Tap an EA below to assign it to this person.")
    exp_row = []
    for e in heysolo_db.list_experts():
        mark = f"{G_OK} " if cur_expert_id == e["id"] else ""
        exp_row.append(InlineKeyboardButton(f"{mark}{e['display_name']}",
                                            callback_data=f"ADM_UEXP_{target_uid}_{e['id']}"))
        if len(exp_row) == 2:
            rows.append(exp_row); exp_row = []
    if exp_row:
        rows.append(exp_row)
    if cur_expert:
        rows.append([InlineKeyboardButton(f"{G_DEL} Clear EA",
                                          callback_data=f"ADM_UEXP_{target_uid}_0")])

    if accounts:
        lines.append(f"{G_ROW} Tap an account below to grant/revoke access for this person.")
        acc_row = []
        for a in accounts:
            login = a["login"]
            mark = G_OK if login in granted else G_NEUTRAL
            acc_row.append(InlineKeyboardButton(f"{mark} {login}", callback_data=f"ADM_UACC_{target_uid}_{login}"))
            if len(acc_row) == 3:
                rows.append(acc_row); acc_row = []
        if acc_row:
            rows.append(acc_row)
    else:
        lines.append(f"{G_NEUTRAL} No accounts have reported yet, so nothing to grant.")

    rows.append([InlineKeyboardButton(f"{G_DEL} Remove {who}", callback_data=f"ADM_UDEL_{target_uid}")])
    rows.append([InlineKeyboardButton(f"{G_BACK} Access", callback_data="ADM_ACCESS")])
    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def reset_account_status_dirs() -> tuple[int, int, list[str]]:
    dirs, files, errors = 0, 0, []
    for r in list(ROOTS or [primary_root()]):
        folder = r.accounts
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            files += sum(1 for p in folder.rglob("*") if p.is_file())
            shutil.rmtree(folder)
            dirs += 1
        except OSError as e:
            log.error("Could not delete %s: %s", folder, e)
            errors.append(str(folder))
        _ensure_root_dirs(r)
    invalidate_accounts_cache()
    return dirs, files, errors


def account_status_delete_view() -> dict:
    lines = [f"{G_DEL} <b>Delete AccountStatus folder</b>"]
    for r in list(ROOTS or [primary_root()]):
        lines.append(f"{G_ROW} <code>{html.escape(str(r.accounts))}</code>")
    lines.append("")
    lines.append("Every account card in it is removed, so old accounts disappear from the bot. "
                 "An EA that is still running writes its card again on the next update. This can't be undone.")
    rows = [[InlineKeyboardButton(f"{G_DEL} Yes, delete", callback_data="ADM_ACCDEL_YES"),
             InlineKeyboardButton(f"{G_BACK} Cancel", callback_data="ADM_ACCOUNTS")]]
    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}


def accounts_admin_view() -> dict:
    accounts = list_accounts()
    db = heysolo_db.get_db()
    rows = []
    for a in accounts:
        login = a["login"]
        n = len(db.get_account_users(login))
        rows.append([InlineKeyboardButton(
            f"#{login} \u00b7 {n} user{'s' if n != 1 else ''}",
            callback_data=f"ADM_ACC_{login}")])
    rows.append([InlineKeyboardButton(f"{G_DEL} Delete AccountStatus folder", callback_data="ADM_ACCDEL")])
    rows.append([InlineKeyboardButton(f"{G_BACK} Access", callback_data="ADM_ACCESS")])
    text = (
        f"{G_ACCOUNT} <b>Accounts</b>\nTap an account to choose who may see it. "
        f"Each person's EA is set on their own row under {G_USER} Access."
        if accounts else
        f"{G_ACCOUNT} <b>Accounts</b>\nNo account has reported yet."
    )
    return {"text": text, "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def account_admin_detail_view(login: str) -> dict:
    db = heysolo_db.get_db()
    db.ensure_account(login)

    assigned = set(db.get_account_users(login))
    user_ids = sorted(set(heysolo_db.get_admin_ids()) | set(heysolo_db.get_user_ids()))
    names = heysolo_db.get_user_names()
    usr_rows, row = [], []
    for u in user_ids:
        mark = G_OK if u in assigned else G_NEUTRAL
        row.append(InlineKeyboardButton(
            ltr(f"{mark} {user_label(u, names, with_id=False)}"),
            callback_data=f"ADM_ACCUSR_{login}_{u}"))
        if len(row) == 2:
            usr_rows.append(row); row = []
    if row:
        usr_rows.append(row)

    lines = [
        f"{G_ACCOUNT} <b>Account {login}</b>",
        f"{G_ROW} {len(assigned)} user{'s' if len(assigned) != 1 else ''} can see it.",
    ]
    if user_ids:
        lines.append(f"{G_ROW} Tap a person below to grant/revoke access to this account.")
        lines.append(f"<i>Which buttons each of them gets is their own EA, under {G_USER} Access.</i>")
    else:
        lines.append(f"{G_NEUTRAL} No users added yet - add them from Access first.")
    kb_rows = usr_rows + [[InlineKeyboardButton(f"{G_BACK} Accounts", callback_data="ADM_ACCOUNTS")]]
    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(kb_rows), "parse_mode": ParseMode.HTML}

NOTIFY_LABELS = [("bias", "Bias"), ("trade", "Trades"),
                 ("log", "Logs"), ("result", "Results"), ("alert", "Alerts"), ("public", "Public"), ("analysis", "Analysis")]

def reporting_view() -> dict:
    chat_id = settings.get_chat_id()
    t = settings.get_threads()
    topics_ok = all(t.get(k) for k in ("bias", "trade", "log", "result", "alert", "public", "analysis"))

    lines = [
        f"📓 <b>Chat Journal</b>",
        f"{G_ROW} Group: <code>{chat_id or 'not set'}</code>",
        f"{G_ROW} Topics: {G_OK + ' ready' if topics_ok else G_WAIT + ' not created'}",
    ]
    for k, label in NOTIFY_LABELS:
        lines.append(f"{G_ROW} {label}: {G_OK if t.get(k) else G_WAIT}")
    lines.append(f"<i>{G_ROW} Topics are created automatically. Just set the group.</i>")
    top = [InlineKeyboardButton(f"{G_MANUAL} Set group", callback_data="ADM_SETCHAT")]
    if chat_id:
        top.append(InlineKeyboardButton(f"{G_AUTO} Recreate topics", callback_data="ADM_REPROVISION"))
    rows = [top]
    if chat_id and not topics_ok:
        rows.append([InlineKeyboardButton(f"{G_AUTO} Create missing topics", callback_data="ADM_TOPICS_FILL")])
    rows.append([InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_PANEL")])
    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(rows), "parse_mode": ParseMode.HTML}

def _safe_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _newest_file_under(root: Path, exclude_prefix: str = ".heysolo_test_") -> tuple[float | None, str | None]:
    newest_ts, newest_rel = None, None
    if not _safe_exists(root):
        return None, None
    try:
        for fp in root.rglob("*"):
            if not fp.is_file() or fp.name.startswith(exclude_prefix):
                continue
            try:
                ts = fp.stat().st_mtime
            except OSError:
                continue
            if newest_ts is None or ts > newest_ts:
                newest_ts = ts
                try:
                    newest_rel = str(fp.relative_to(root))
                except ValueError:
                    newest_rel = fp.name
    except OSError:
        pass
    return newest_ts, newest_rel

def _activity_mark(root: "Root | None" = None) -> str:
    targets = [root] if root is not None else (ROOTS or [primary_root()])
    if not any(_safe_exists(r.path) for r in targets):
        return f"{G_BAD} folder missing"
    stamps = [t for t in (_newest_file_under(r.path)[0] for r in targets) if t]
    ts = max(stamps) if stamps else None
    if ts is None:
        return f"{G_WAIT} no files yet"
    age = time.time() - ts
    if age < 300:
        return f"{G_OK} {int(age)}s ago"
    if age < 3600:
        return f"{G_WAIT} {int(age // 60)}m ago"
    return f"{G_BAD} {int(age // 3600)}h+ ago"

def common_dir_view() -> dict:
    roots = ROOTS or [primary_root()]
    counts = accounts_per_root()
    share = share_state()
    source_label = {
        "share": "mounted share",
        "manual": "added by hand",
        "appdata": "from $APPDATA (Wine)",
        "auto": "auto-detected",
        "fallback": "not found on this server",
    }

    lines = [f"🗂 <b>Common Files Folders</b> ({len(roots)})"]
    for i, r in enumerate(roots, 1):
        exists = _safe_exists(r.path)
        fstype, device = _detect_mount(r.path) if exists else ("", "")
        if not exists:
            where = "not mounted" if r.is_share else "unreachable"
        elif fstype in _NETWORK_FS_TYPES:
            where = f"network share ({fstype})"
        elif fstype:
            where = "local disk"
        else:
            where = "unknown"
        if r.is_share or fstype in _NETWORK_FS_TYPES:
            badge = f"{G_ON} share" if exists else "share (down)"
        else:
            badge = f"{G_NEUTRAL} local"
        n_acc = counts.get(r.key, 0)
        lines.append("")
        lines.append(f"<b>{i}. {badge}</b> · {source_label.get(r.source, r.source)}")
        lines.append(f"{G_ROW} <code>{html.escape(str(r.path))}</code>")
        lines.append(f"{G_ROW} {G_OK + ' exists' if exists else G_BAD + ' missing'}"
                     f" · {where} · accounts: <b>{n_acc}</b>")
        lines.append(f"{G_ROW} EA activity: {_activity_mark(r)}")

    lines.append("")
    reachable = [r for r in roots if _safe_exists(r.path)]
    if not reachable:
        lines.append(f"{G_BAD} <b>Next:</b> none of these are reachable. Same server → "
                     f"{G_AUTO} <b>Rescan</b>. MT5 on another server → 📖 <b>share guide</b>.")
    elif not counts:
        lines.append(f"{G_WAIT} <b>Next:</b> folders are reachable but no EA has written "
                     "anything yet. Attach the EA to a chart and it turns up here.")
    else:
        lines.append(f"{G_OK} <b>All good.</b> {sum(counts.values())} account(s) reporting "
                     f"across {len(counts)} folder(s).")
    missing = [r for r in roots if not _safe_exists(r.path)]
    if missing and reachable:
        which = ", ".join(f"<b>{i}</b>" for i, r in enumerate(roots, 1) if r in missing)
        lines.append(f"{G_WAIT} Folder {which} is not there right now - the rest keep "
                     f"working. Share down? <b>share on</b>.")
    lines.append(f"<i>Accounts never mix: each login is served from the folder that "
                 f"exported it last, and its commands go back to that same one.</i>")

    rows = [[InlineKeyboardButton(f"{G_AUTO} Rescan", callback_data="ADM_COMMON_AUTO"),
             InlineKeyboardButton("📖 share guide", callback_data="ADM_COMMON_GUIDE")]]
    if share["active"]:
        rows.append([InlineKeyboardButton("share off", callback_data="ADM_COMMON_OFF")])
    elif share["attached"]:
        rows.append([InlineKeyboardButton("share on", callback_data="ADM_COMMON_ON"),
                     InlineKeyboardButton("share off", callback_data="ADM_COMMON_OFF")])
    elif share["configured"]:
        rows.append([InlineKeyboardButton("share on", callback_data="ADM_COMMON_ON"),
                     InlineKeyboardButton("Forget share", callback_data="ADM_COMMON_FORGET")])
    if any(r.source == "manual" for r in roots):
        rows.append([InlineKeyboardButton("↺ Drop hand-added folders",
                                         callback_data="ADM_COMMON_CLEAR")])
    rows.append([InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_PANEL")])
    return {"text": "\n".join(lines), "reply_markup": InlineKeyboardMarkup(rows),
            "parse_mode": ParseMode.HTML}

_NETWORK_FS_TYPES = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "sshfs", "fuse.sshfs"}

def _detect_mount(path: Path) -> tuple[str, str]:
    try:
        target = str(path.resolve())
    except Exception:
        target = str(path)
    best_mp, best_fs, best_dev = "", "", ""
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                device, mountpoint, fstype = parts[0], parts[1].replace("\\040", " "), parts[2]
                if (target == mountpoint or target.startswith(mountpoint.rstrip("/") + "/")) \
                        and len(mountpoint) >= len(best_mp):
                    best_mp, best_fs, best_dev = mountpoint, fstype, device
    except OSError:
        pass
    return best_fs, best_dev

def common_dir_test_result() -> str:
    roots = ROOTS or [primary_root()]
    blocks, problems = [], 0

    for i, r in enumerate(roots, 1):
        lines = [f"<b>{i}. {r.label}</b> <code>{html.escape(str(r.path))}</code>"]
        if not _safe_exists(r.path):
            problems += 1
            lines.append(f"{G_BAD} Not reachable")
            if r.is_share:
                lines.append(f"{G_ROW} The share is down - <b>share on</b>.")
            blocks.append("\n".join(lines))
            continue

        fstype, device = _detect_mount(r.path)
        if fstype in _NETWORK_FS_TYPES:
            lines.append(f"{G_OK} Network share ({fstype}): <code>{html.escape(device)}</code>")
        elif fstype:
            lines.append(f"{G_NEUTRAL} Local disk ({fstype}) - MT5 on this same server")
        else:
            lines.append(f"{G_WAIT} Could not determine mount type")

        probe = r.control / f".heysolo_test_{uuid.uuid4().hex[:8]}.tmp"
        try:
            probe.parent.mkdir(parents=True, exist_ok=True)
            t0 = time.monotonic()
            probe.write_text("ping", encoding="utf-8")
            ok_readback = probe.read_text(encoding="utf-8") == "ping"
            probe.unlink(missing_ok=True)
            ms = (time.monotonic() - t0) * 1000
            if ok_readback:
                lines.append(f"{G_OK} Write/read round-trip OK ({ms:.0f} ms)")
            else:
                problems += 1
                lines.append(f"{G_BAD} Wrote a file but the read-back did not match")
        except Exception as e:
            problems += 1
            lines.append(f"{G_BAD} Write/read failed: <code>{html.escape(str(e))}</code>")

        newest_ts, newest_rel = _newest_file_under(r.path)
        if newest_ts is None:
            lines.append(f"{G_WAIT} No files from MT5/EA seen yet - is an EA running "
                         "and pointed at this folder?")
        else:
            age = time.time() - newest_ts
            rel = html.escape(newest_rel or "?")
            if age < 300:
                lines.append(f"{G_OK} EA looks live - last wrote <code>{rel}</code> {int(age)}s ago")
            elif age < 3600:
                lines.append(f"{G_WAIT} EA seen but quiet - last wrote <code>{rel}</code> "
                             f"{int(age // 60)}m ago")
            else:
                problems += 1
                lines.append(f"{G_BAD} EA looks disconnected - last write <code>{rel}</code> "
                             f"was {int(age // 3600)}h+ ago")
        blocks.append("\n".join(lines))

    header = (f"{G_OK} <b>Connection Test - looks good</b>" if problems == 0
              else f"{G_BAD} <b>Connection Test - {problems} issue(s) found</b>")
    return header + "\n\n" + "\n\n".join(blocks)

_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

def share_connect_prompt_text() -> str:
    return (
        f"\U0001f50c <b>Connect Windows share</b>\n"
        f"Send the three things from the MT5 (Windows) server on one line:\n\n"
        f"{G_ROW} <code>IP  username  password</code>\n"
        f"<i>e.g. <code>192.168.1.50 mt5user Str0ngPass!</code></i>\n\n"
        f"I'll hand you back the finished mount commands with your own values "
        f"already filled in - copy the block, paste it on this bot server once, "
        f"then tap Test.\n\n"
        f"{G_NEUTRAL} Windows side not prepared yet? Use \U0001f4d6 share guide → "
        f"Windows first."
    )

def parse_share_credentials(text: str) -> tuple[str, str, str] | None:
    parts = text.replace("\n", " ").strip().split(None, 2)
    if len(parts) < 3:
        return None
    host, user, password = parts[0], parts[1], parts[2].strip()
    host = host.strip().replace("\\", "/").strip("/").split("/")[0]
    if not host or not _HOST_RE.match(host) or not user or not password:
        return None
    return host, user, password

def share_mount_script(host: str, user: str, password: str,
                       mount_point: str = DEFAULT_MOUNT_POINT) -> str:
    opts = (f"credentials={CREDENTIALS_FILE},vers=3.0,uid={os.getuid()},"
            f"gid={os.getgid()},file_mode=0664,dir_mode=0775,_netdev,nofail,nobrl")
    opts_line = f"//{host}/Files {mount_point} cifs {opts} 0 0"
    return "\n".join([
        "sudo apt-get install -y cifs-utils",
        f"sudo mkdir -p {mount_point}",
        f"sudo tee {CREDENTIALS_FILE} > /dev/null <<'CREDS'",
        f"username={user}",
        f"password={password}",
        "CREDS",
        f"sudo chmod 600 {CREDENTIALS_FILE}",
        f"sudo sed -i '\\| {mount_point} |s|^#\\+||' /etc/fstab",
        f"grep -q ' {mount_point} ' /etc/fstab || echo "
        f"'{opts_line}' | sudo tee -a /etc/fstab",
        "sudo systemctl daemon-reload",
        f"sudo mount {mount_point}",
        f"touch {mount_point}/.write_test && rm {mount_point}/.write_test && echo MOUNT_OK",
    ])

def share_state() -> dict:
    mp = Path(DEFAULT_MOUNT_POINT)
    root = next((r for r in (ROOTS or []) if r.is_share), None)
    fstype, device = _detect_mount(mp) if mp.is_dir() else ("", "")
    active = fstype in _NETWORK_FS_TYPES
    configured = (root is not None or active or Path(CREDENTIALS_FILE).exists()
                  or mp.is_dir())
    return {"attached": root is not None, "active": active, "configured": configured,
            "fstype": fstype, "device": device, "mount_point": DEFAULT_MOUNT_POINT,
            "root": root}

def share_off_script(mount_point: str = DEFAULT_MOUNT_POINT) -> str:
    return "\n".join([
        f"sudo umount {mount_point} || sudo umount -l {mount_point}",
        f"sudo sed -i '\\| {mount_point} |s|^|#|' /etc/fstab",
        "sudo systemctl daemon-reload",
        f"mountpoint -q {mount_point} && echo STILL_MOUNTED || echo SHARE_OFF",
    ])

def share_on_script(mount_point: str = DEFAULT_MOUNT_POINT) -> str:
    return "\n".join([
        f"sudo sed -i '\\| {mount_point} |s|^#\\+||' /etc/fstab",
        "sudo systemctl daemon-reload",
        f"sudo mount {mount_point}",
        f"touch {mount_point}/.write_test && rm {mount_point}/.write_test && echo SHARE_ON",
    ])

def share_forget_script(mount_point: str = DEFAULT_MOUNT_POINT) -> str:
    return "\n".join([
        f"sudo umount {mount_point} 2>/dev/null || sudo umount -l {mount_point} 2>/dev/null || true",
        f"sudo sed -i '\\| {mount_point} |d' /etc/fstab",
        f"sudo rm -f {CREDENTIALS_FILE}",
        f"sudo rmdir {mount_point} 2>/dev/null || true",
        "sudo systemctl daemon-reload",
        "echo SHARE_FORGOTTEN",
    ])

def run_privileged_script(script: str, success_marker: str, timeout: int = 25) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            ["/bin/bash", "-c", script],
            capture_output=True, text=True, timeout=timeout,
        )
        output = (proc.stdout + proc.stderr).strip()
    except subprocess.TimeoutExpired:
        return False, "Timed out - sudo may be waiting on a password prompt."
    except Exception as e:
        return False, str(e)
    ok = output.splitlines()[-1].strip() == success_marker if output else False
    return ok, output

def share_off_execute() -> tuple[bool, str]:
    return run_privileged_script(share_off_script(), "SHARE_OFF")

def share_on_execute() -> tuple[bool, str]:
    return run_privileged_script(share_on_script(), "SHARE_ON")

def share_forget_execute() -> tuple[bool, str]:
    return run_privileged_script(share_forget_script(), "SHARE_FORGOTTEN")

def share_action_view(mode: str, ok: bool, output: str) -> dict:
    mp = DEFAULT_MOUNT_POINT
    title = {"off": "share off", "on": "share on", "forget": "Forget share"}[mode]
    local = [r for r in (ROOTS or []) if not r.is_share]
    local_line = ("\n".join(f"{G_NEUTRAL} <code>{html.escape(str(r.path))}</code>" for r in local)
                  or f"{G_WAIT} none found on this server")

    if ok:
        head = f"{G_OK} <b>{title}</b> - done."
        if mode == "off":
            tail = (f"{G_ROW} The share is dropped. EAs on the other machine can't reach "
                    f"the bot until you turn it back on.\n"
                    f"{G_ROW} Credentials are kept - turning it back on is one tap.\n"
                    f"{G_ROW} Still reading:\n{local_line}")
            buttons = [[InlineKeyboardButton("share on", callback_data="ADM_COMMON_ON"),
                        InlineKeyboardButton("Forget share",
                                            callback_data="ADM_COMMON_FORGET")]]
        elif mode == "on":
            tail = (f"{G_ROW} Mounted at <code>{mp}</code>, added alongside:\n{local_line}\n"
                    f"{G_ROW} Tap \U0001f50c <b>Test</b> to confirm the round-trip.")
            buttons = [[InlineKeyboardButton("\U0001f50c Test", callback_data="ADM_COMMON_TEST"),
                        InlineKeyboardButton("share off", callback_data="ADM_COMMON_OFF")]]
        else:
            tail = (f"{G_ROW} Mount, fstab entry and saved password are gone.\n"
                    f"{G_ROW} Still reading:\n{local_line}")
            buttons = [[InlineKeyboardButton("\U0001f50c Connect Windows share",
                                             callback_data="ADM_COMMON_WIZ")]]
    else:
        head = f"{G_BAD} <b>{title}</b> failed - nothing changed."
        tail = (f"<pre>{html.escape(output) or '(no output)'}</pre>\n"
                f"{G_ROW} This runs directly on the server now, which needs passwordless "
                f"sudo set up for it there for the mount/umount/fstab commands.")
        retry_cb = {"off": "ADM_COMMON_OFF", "on": "ADM_COMMON_ON",
                    "forget": "ADM_COMMON_FORGET"}[mode]
        buttons = [[InlineKeyboardButton("↺ Try again", callback_data=retry_cb)]]

    buttons.append([InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_COMMON")])
    return {"text": f"{head}\n{tail}", "reply_markup": InlineKeyboardMarkup(buttons),
            "parse_mode": ParseMode.HTML}

def share_connect_result_view(host: str, user: str, password: str,
                              mount_point: str = DEFAULT_MOUNT_POINT) -> dict:
    script = html.escape(share_mount_script(host, user, password, mount_point))
    text = (
        f"\U0001f50c <b>Your mount commands</b>\n"
        f"{G_ROW} Share: <code>//{html.escape(host)}/Files</code>\n"
        f"{G_ROW} User: <code>{html.escape(user)}</code>\n"
        f"{G_ROW} Mounts at: <code>{mount_point}</code>\n"
        f"{G_ROW} Added alongside the local folders, not instead of them.\n\n"
        f"<b>1.</b> Copy the whole block and run it on this bot server (sudo):\n"
        f"<pre>{script}</pre>\n"
        f"<b>2.</b> It should end with <code>MOUNT_OK</code>. Then tap "
        f"\U0001f50c <b>Test</b> below - I've already pointed the bot at "
        f"<code>{mount_point}</code>.\n\n"
        f"{G_NEUTRAL} Ends in <code>Permission denied</code>? The Windows user's "
        f"share and NTFS permissions are the usual cause - \U0001f4d6 share guide → Windows, "
        f"steps 2-4.\n"
        f"{G_BAD} This message holds your password. Delete it once the mount works."
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("\U0001f50c Test", callback_data="ADM_COMMON_TEST"),
         InlineKeyboardButton("\U0001f501 New values", callback_data="ADM_COMMON_WIZ")],
        [InlineKeyboardButton("\U0001f4d6 Windows steps", callback_data="ADM_COMMON_GUIDE_WIN")],
        [InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_COMMON")],
    ])
    return {"text": text, "reply_markup": kb, "parse_mode": ParseMode.HTML}

def common_dir_guide_index_view() -> dict:
    text = (
        f"\U0001f4d6 <b>Bot and MT5 on different servers</b>\n"
        f"Three stages, in order:\n\n"
        f"{G_ROW} <b>1. Windows</b> (MT5 server) - share the <code>Files</code> folder "
        f"and note the IP.\n"
        f"{G_ROW} <b>2. Linux</b> (this bot server) - mount that share. Easiest path: "
        f"\U0001f50c <b>Connect Windows share</b> writes the commands for you.\n"
        f"{G_ROW} <b>3. Test</b> - confirm the round-trip.\n\n"
        f"<i>Once it is connected, the Files panel can turn the share "
        f"off and {G_ON} on again without redoing any of this.</i>\n\n"
        f"<i>Share only <code>Common\\Files</code>, never all of <code>Common</code>.</i>"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("1️⃣ Windows steps", callback_data="ADM_COMMON_GUIDE_WIN"),
         InlineKeyboardButton("2️⃣ Linux steps", callback_data="ADM_COMMON_GUIDE_LNX")],
        [InlineKeyboardButton("\U0001f50c Connect Windows share", callback_data="ADM_COMMON_WIZ")],
        [InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_COMMON")],
    ])
    return {"text": text, "reply_markup": kb, "parse_mode": ParseMode.HTML}

def common_dir_guide_windows_view() -> dict:
    text = (
        f"\U0001f4d6 <b>1. Windows (MT5 server)</b>\n"
        f"<i>All of this is on the machine running MT5.</i>\n\n"
        f"<b>Create a user</b>\n"
        f"1. <code>Win+R</code> → <code>lusrmgr.msc</code> → Users → right-click → "
        f"New User → strong password.\n\n"
        f"<b>Share the folder</b> (right-click "
        f"<code>%APPDATA%\\MetaQuotes\\Terminal\\Common\\Files</code> → Properties)\n"
        f"2. Sharing → Advanced Sharing → tick <i>Share this folder</i> → keep the "
        f"share name <code>Files</code> → Permissions → add the user → Full Control.\n"
        f"3. Sharing → <b>Share...</b> (the simple button) → add the same user → "
        f"<b>Read/Write</b> → Share.\n"
        f"4. Security → Edit → add the same user → <b>Modify</b>.\n\n"
        f"<b>Let it through the network</b>\n"
        f"5. If Windows asks about discovery, choose <i>No, make this a private "
        f"network</i> - the Public profile blocks sharing.\n"
        f"6. Windows Defender Firewall → Allow an app → tick "
        f"<b>File and Printer Sharing</b>.\n\n"
        f"<b>Get the IP</b>\n"
        f"7. <code>cmd</code> → <code>ipconfig</code> → the IPv4 address. That plus "
        f"<code>\\Files</code> is the share, e.g. "
        f"<code>\\\\192.168.1.50\\Files</code>.\n\n"
        f"{G_OK} Done? Take the IP, that username and its password to "
        f"\U0001f50c <b>Connect Windows share</b>."
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("\U0001f50c Connect Windows share", callback_data="ADM_COMMON_WIZ")],
        [InlineKeyboardButton("2️⃣ Linux steps", callback_data="ADM_COMMON_GUIDE_LNX"),
         InlineKeyboardButton(f"{G_BACK} share guide", callback_data="ADM_COMMON_GUIDE")],
    ])
    return {"text": text, "reply_markup": kb, "parse_mode": ParseMode.HTML}

def common_dir_guide_linux_view() -> dict:
    sample = html.escape(share_mount_script("192.168.1.50", "mt5user", "YOUR_PASSWORD"))
    text = (
        f"\U0001f4d6 <b>2. Linux (this bot server)</b>\n"
        f"<i>Don't type this by hand - \U0001f50c <b>Connect Windows share</b> returns "
        f"the same block with your real IP, user and password already in it.</i>\n\n"
        f"<pre>{sample}</pre>\n"
        f"{G_ROW} <code>MOUNT_OK</code> at the end means the share is mounted, "
        f"survives a reboot (<code>_netdev,nofail</code> in fstab) and is writable.\n"
        f"{G_ROW} No domain line in the credentials file - it is the most common "
        f"cause of <code>Permission denied</code>.\n"
        f"{G_ROW} \U0001f50c <b>Connect Windows share</b> has already pointed the bot "
        f"at <code>{DEFAULT_MOUNT_POINT}</code> - just tap \U0001f50c <b>Test</b> after "
        f"the block ends in <code>MOUNT_OK</code>."
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("\U0001f50c Connect Windows share", callback_data="ADM_COMMON_WIZ")],
        [InlineKeyboardButton("1️⃣ Windows steps", callback_data="ADM_COMMON_GUIDE_WIN"),
         InlineKeyboardButton(f"{G_BACK} share guide", callback_data="ADM_COMMON_GUIDE")],
    ])
    return {"text": text, "reply_markup": kb, "parse_mode": ParseMode.HTML}

TOPIC_SPECS = [("bias", "Bias"), ("trade", "Trades"), ("log", "Logs"), ("result", "Results"), ("alert", "Alerts"), ("public", "Public"), ("analysis", "Analysis")]

def _apply_group(chat_id_str: str, thread_ids: dict):
    settings.set_chat_id(chat_id_str)
    settings.set_threads(**thread_ids)
    global CHAT_ID, THREAD_BIAS, THREAD_TRADE, THREAD_LOG, THREAD_RESULT, THREAD_ALERT, THREAD_PUBLIC, THREAD_ANALYSIS, _EVENT_TYPE_TO_THREAD
    CHAT_ID = chat_id_str
    THREAD_BIAS, THREAD_TRADE, THREAD_LOG, THREAD_RESULT, THREAD_ALERT, THREAD_PUBLIC, THREAD_ANALYSIS = (
        thread_ids["bias"], thread_ids["trade"], thread_ids["log"], thread_ids["result"],
        thread_ids["alert"], thread_ids["public"], thread_ids.get("analysis") or None
    )
    _EVENT_TYPE_TO_THREAD.update({
        "BIAS": THREAD_BIAS, "TRADE": THREAD_TRADE, "LOG": THREAD_LOG, "RESULT": THREAD_RESULT,
        "ALERT": THREAD_ALERT, "ANALYSIS": THREAD_ANALYSIS,
    })

async def provision_group(bot, chat_id_str: str, force: bool = False) -> tuple[bool, str, InlineKeyboardMarkup | None]:
    try:
        chat_id = int(chat_id_str)
    except ValueError:
        return False, f"{G_BAD} That is not a numeric chat ID.", None

    existing = settings.get_threads()
    same_chat = str(chat_id) == str(settings.get_chat_id())
    if (not force and same_chat
            and all(existing.get(k) for k, _ in TOPIC_SPECS)):
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"{G_AUTO} Recreate topics", callback_data="ADM_REPROVISION")],
            [InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_REPORT")],
        ])
        return True, (
            f"{G_OK} This group is already set up with all topics. Nothing recreated."
        ), kb

    try:
        thread_ids = {}
        for key, name in TOPIC_SPECS:
            if not force and same_chat and existing.get(key):
                thread_ids[key] = existing[key]
                continue
            topic = await bot.create_forum_topic(chat_id=chat_id, name=name)
            thread_ids[key] = topic.message_thread_id
    except TelegramError as e:
        return False, (
            f"{G_BAD} Could not create topics: <code>{e}</code>\n\n"
            "Check that the bot is an admin in that group with <b>Manage Topics</b>, "
            "and that Topics are enabled (forum supergroup). Then send the ID again."
        ), None

    _apply_group(chat_id_str, thread_ids)
    return True, (
        f"{G_OK} <b>Group linked and topics created</b>\n"
        + "\n".join(f"{G_ROW} {name}" for _, name in TOPIC_SPECS)
    ), None


_topic_wiz: dict[int, dict] = {}
TW_CREATE_CB = "ADM_TW_CREATE"

def _parse_topic_ref(text: str, chat_id: int):
    t = (text or "").strip().translate(_DIGITS_TO_ASCII)
    if t.isdigit() and int(t) > 0:
        return int(t), None
    m = re.search(r"t\.me/c/(\d+)/(\d+)", t)
    if m:
        s_id = str(abs(chat_id))
        if s_id.startswith("100"):
            s_id = s_id[3:]
        if m.group(1) != s_id:
            return None, "That link belongs to a different group."
        return int(m.group(2)), None
    m = re.search(r"t\.me/[A-Za-z0-9_]+/(\d+)", t)
    if m:
        return int(m.group(1)), None
    return None, "I could not read that. Send the topic link or just its number."

async def _topic_exists(bot, chat_id: int, thread_id: int):
    try:
        await bot.send_chat_action(chat_id=chat_id, action="typing", message_thread_id=thread_id)
        return True, None
    except BadRequest as e:
        low = str(e).lower()
        if "thread not found" in low or "topic" in low and "not found" in low:
            return False, f"No topic with number <code>{thread_id}</code> exists in this group."
        return False, f"Could not check it: <code>{html.escape(str(e))}</code>"
    except TelegramError as e:
        return False, f"Could not check it: <code>{html.escape(str(e))}</code>"

def _topic_ask_view(wiz: dict, prefix: str = "") -> tuple[str, InlineKeyboardMarkup]:
    key, name = wiz["queue"][0]
    n = wiz["total"] - len(wiz["queue"]) + 1
    text = (
        (prefix + "\n\n" if prefix else "")
        + f"▣ <b>Topic {n}/{wiz['total']}: {name}</b>\n"
        f"Does a <b>{name}</b> topic already exist in this group?\n\n"
        f"{G_ROW} If yes, send its link (e.g. <code>https://t.me/c/4423911233/11</code>) "
        "or its topic number.\n"
        f"{G_ROW} If not, tap <b>Create</b>."
    )
    kb = cancel_kb([InlineKeyboardButton(f"{G_AUTO} Create {name}", callback_data=TW_CREATE_CB)])
    return text, kb

async def topic_wizard_begin(bot, uid: int, chat_id_str: str):
    try:
        chat_id = int(chat_id_str)
    except ValueError:
        return "bad", f"{G_BAD} That is not a numeric chat ID.", None
    existing = settings.get_threads()
    same_chat = str(chat_id) == str(settings.get_chat_id())
    threads, how, queue = {}, {}, []
    for key, name in TOPIC_SPECS:
        if same_chat and existing.get(key):
            threads[key] = existing[key]
            how[key] = "saved"
        else:
            queue.append((key, name))
    if not queue:
        ok, text, kb = await provision_group(bot, chat_id_str, force=False)
        return "ok", text, kb
    wiz = {"chat_id": chat_id, "chat_id_str": chat_id_str, "threads": threads,
           "how": how, "queue": queue, "total": len(queue)}
    _topic_wiz[uid] = wiz
    text, kb = _topic_ask_view(wiz)
    return "ask", text, kb

async def topic_wizard_step(bot, uid: int, thread_id: int | None = None):
    wiz = _topic_wiz.get(uid)
    if not wiz or not wiz["queue"]:
        return True, f"{G_BAD} Nothing to do. Open Set group again.", None
    key, name = wiz["queue"][0]
    if thread_id is None:
        try:
            topic = await bot.create_forum_topic(chat_id=wiz["chat_id"], name=name)
        except TelegramError as e:
            text, kb = _topic_ask_view(
                wiz,
                prefix=(f"{G_BAD} Could not create <b>{name}</b>: <code>{html.escape(str(e))}</code>\n"
                        "Check that the bot is an admin in that group with <b>Manage Topics</b>, "
                        "and that Topics are enabled (forum supergroup). Then tap Create again."))
            return False, text, kb
        thread_id = topic.message_thread_id
        wiz["how"][key] = "created"
    else:
        wiz["how"][key] = "linked"
    wiz["threads"][key] = int(thread_id)
    wiz["queue"].pop(0)
    if wiz["queue"]:
        text, kb = _topic_ask_view(wiz, prefix=f"{G_OK} {name}: <code>{thread_id}</code>")
        return False, text, kb
    _apply_group(wiz["chat_id_str"], wiz["threads"])
    _topic_wiz.pop(uid, None)
    lines = [f"{G_OK} <b>Group linked</b>"]
    for k, nm in TOPIC_SPECS:
        lines.append(f"{G_ROW} {nm}: <code>{wiz['threads'][k]}</code> ({wiz['how'][k]})")
    return True, "\n".join(lines), None

async def safe_edit_message_text(q, *args, **kwargs):
    try:
        return await q.edit_message_text(*args, **kwargs)
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return None
        raise


LOADING_BAR = "▰▰▰▰▰▰▰▰▰▰"


async def run_share_toggle(q, turn_on: bool) -> None:
    label = "share on" if turn_on else "share off"
    ok, output = await asyncio.to_thread(share_on_execute if turn_on else share_off_execute)
    if ok:
        if turn_on:
            add_manual_root(Path(DEFAULT_MOUNT_POINT))
        else:
            remove_manual_root(Path(DEFAULT_MOUNT_POINT))
        apply_roots()
        invalidate_accounts_cache()
        note = f"{label} - done."
    else:
        detail = (output.strip().splitlines() or ["no output"])[-1].strip()[:150]
        note = f"{label} failed - nothing changed.\n{detail}"
    try:
        await q.answer(note, show_alert=not ok)
    except (BadRequest, TelegramError):
        pass
    v = common_dir_view()
    try:
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                     parse_mode=v["parse_mode"])
    except (BadRequest, TelegramError):
        pass

async def show_working(q, label: str) -> None:
    try:
        await safe_edit_message_text(q, f"⏳ {label}\n{LOADING_BAR}", parse_mode=ParseMode.HTML)
    except (BadRequest, TelegramError):
        pass


async def send_admin_panel(update: Update):
    v = admin_panel_view()
    try:
        await update.effective_message.reply_text(
            v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
    except RetryAfter as e:
        wait = int(getattr(e, "retry_after", 0) or 0)
        log.warning("send_admin_panel throttled by Telegram flood control (%ss)", wait)
        try:
            await update.effective_message.reply_text(
                f"{G_BAD} Telegram is rate-limiting this bot right now - "
                f"try again in about {wait or 60}s.")
        except TelegramError:
            pass

async def handle_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
    q = update.callback_query
    try:
        await _handle_admin_callback(update, context, data)
    except BadRequest:
        log.exception("Admin callback %r failed", data)
    except (TimedOut, NetworkError) as e:
        log.warning("Admin callback %r: Telegram did not answer in time (%s)", data, e.__class__.__name__)
        try:
            await q.answer(f"{G_BAD} Telegram is slow right now - tap again.")
        except TelegramError:
            pass
    except Exception:
        log.exception("Admin callback %r failed", data)
        try:
            await q.answer(f"{G_BAD} Something went wrong - try again.", show_alert=True)
        except TelegramError:
            pass


async def _handle_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
    q = update.callback_query
    uid = update.effective_user.id

    if data == "ADM_CLAIM":
        if heysolo_db.get_admin_ids():
            await q.answer("An admin is already set.", show_alert=True)
            return
        heysolo_db.add_admin_id(uid)
        await q.answer("You are the bot admin now")
        await safe_edit_message_text(q, f"{G_OK} You are the bot owner. Send /start for the menu.")
        return

    if not heysolo_db.is_admin(uid):
        await q.answer("Admins only.", show_alert=True)
        return

    if data == "ADM_PANEL":
        await q.answer()
        v = admin_panel_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_DS":
        await q.answer()
        await asyncio.to_thread(dash_server.refresh)
        v = await asyncio.to_thread(dash_view)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_DS_SET":
        await q.answer()
        _pending[uid] = "ds_domain"
        await safe_edit_message_text(
            q, "✎ <b>Dashboard domain</b>\nSend the domain, e.g. <code>dash.example.com</code>\nIts DNS A record must point to this server (Cloudflare proxy on is fine). Everything else is automatic.\nSend cancel to stop.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_DS")]]),
            parse_mode=ParseMode.HTML)

    elif data == "ADM_ACCESS":
        await q.answer()
        await resolve_missing_names(q.get_bot())
        v = await asyncio.to_thread(access_view)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data.startswith("ADM_UDET_"):
        target = int(data[len("ADM_UDET_"):])
        await q.answer()
        v = await asyncio.to_thread(user_detail_view, target)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data.startswith("ADM_UROLE_"):
        target = int(data[len("ADM_UROLE_"):])
        admin_ids = heysolo_db.get_admin_ids()
        if target in admin_ids:
            if len(admin_ids) == 1:
                await q.answer("You cannot demote the last admin.", show_alert=True)
                return
            heysolo_db.add_user_id(target)
            await q.answer("Now a regular user")
        else:
            heysolo_db.add_admin_id(target)
            await q.answer("Now an admin")
        v = await asyncio.to_thread(user_detail_view, target)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data.startswith("ADM_UACC_"):
        rest = data[len("ADM_UACC_"):]
        target_s, login = rest.split("_", 1)
        target = int(target_s)
        db = heysolo_db.get_db()
        if db.is_account_assigned(target, login):
            db.unassign_account(target, login)
            await q.answer("Access revoked")
        else:
            db.assign_account(target, login)
            await q.answer("Access granted")
        v = await asyncio.to_thread(user_detail_view, target)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data.startswith("ADM_UEXP_"):
        rest = data[len("ADM_UEXP_"):]
        target_s, expert_id_s = rest.rsplit("_", 1)
        target = int(target_s)
        expert_id = int(expert_id_s) or None
        if not await asyncio.to_thread(heysolo_db.set_user_expert, target, expert_id):
            await q.answer("Could not save that - the database is unreachable.", show_alert=True)
            return
        exp = await asyncio.to_thread(heysolo_db.get_expert_for_user, target)
        await q.answer(f"EA: {exp['display_name']}" if exp else "EA cleared")
        v = await asyncio.to_thread(user_detail_view, target)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data.startswith("ADM_UDEL_"):
        target = int(data[len("ADM_UDEL_"):])
        admin_ids = heysolo_db.get_admin_ids()
        if target in admin_ids and len(admin_ids) == 1:
            await q.answer("You cannot remove the last admin.", show_alert=True)
            return
        heysolo_db.remove_user_id(target)
        await q.answer("Removed")
        v = await asyncio.to_thread(access_view)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_ADDUSER":
        _pending[uid] = "add_user"
        await q.answer()
        await safe_edit_message_text(q,
            f"{G_ADD} Send the new user's numeric <b>Telegram</b> ID - not an MT5 account "
            "number (they get it from @userinfobot).\n"
            "Then grant them accounts by tapping their name under " + f"{G_USER} Access.",
            reply_markup=cancel_kb(),
            parse_mode=ParseMode.HTML,
        )

    elif data == "ADM_ACCOUNTS":
        await q.answer()
        v = await asyncio.to_thread(accounts_admin_view)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_ACCDEL":
        await q.answer()
        v = account_status_delete_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_ACCDEL_YES":
        dirs, files, errors = await asyncio.to_thread(reset_account_status_dirs)
        await q.answer(f"Deleted {files} file(s)" if not errors else "Some folders could not be deleted", show_alert=bool(errors))
        v = await asyncio.to_thread(accounts_admin_view)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data.startswith("ADM_ACCUSR_"):
        rest = data[len("ADM_ACCUSR_"):]
        login, target_uid_s = rest.rsplit("_", 1)
        target_uid = int(target_uid_s)
        if heysolo_db.get_db().is_account_assigned(target_uid, login):
            heysolo_db.get_db().unassign_account(target_uid, login)
            await q.answer("Access revoked")
        else:
            heysolo_db.get_db().assign_account(target_uid, login)
            await q.answer("Access granted")
        v = account_admin_detail_view(login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data.startswith("ADM_ACC_"):
        login = data[len("ADM_ACC_"):]
        await q.answer()
        v = account_admin_detail_view(login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_REPORT":
        await q.answer()
        v = reporting_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_SETCHAT":
        _pending[uid] = "set_chat"
        await q.answer()
        cur = settings.get_chat_id()
        cur_line = f"Current: <code>{cur}</code>\n" if cur else ""
        await safe_edit_message_text(q,
            f"▣ <b>Reporting Group</b>\n{cur_line}"
            "Send the numeric group ID (e.g. <code>-1001234567890</code>). "
            "Then the bot asks about the Bias, Trades, Logs, Results, Alerts and Public topics one by one: "
            "send the link of an existing topic, or let it create it.",
            reply_markup=cancel_kb(),
            parse_mode=ParseMode.HTML,
        )

    elif data == "ADM_REPROVISION":
        await q.answer()
        await show_working(q, "Recreating topics...")
        ok, text, kb = await provision_group(context.bot, settings.get_chat_id(), force=True)
        await safe_edit_message_text(q, text, parse_mode=ParseMode.HTML, reply_markup=kb or
                                  InlineKeyboardMarkup([[InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_REPORT")]]))

    elif data == "ADM_TOPICS_FILL":
        await q.answer()
        state, text, kb = await topic_wizard_begin(context.bot, uid, settings.get_chat_id())
        if state == "ask":
            _pending[uid] = "topic_ask"
        await safe_edit_message_text(q, text, parse_mode=ParseMode.HTML, reply_markup=kb or
                                  InlineKeyboardMarkup([[InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_REPORT")]]))

    elif data == TW_CREATE_CB:
        if _pending.get(uid) != "topic_ask":
            await q.answer("This question has expired. Open Set group again.", show_alert=True)
            return
        await q.answer()
        done, text, kb = await topic_wizard_step(context.bot, uid, None)
        if not done:
            _pending[uid] = "topic_ask"
        else:
            _pending.pop(uid, None)
        await safe_edit_message_text(q, text, parse_mode=ParseMode.HTML, reply_markup=kb or
                                  InlineKeyboardMarkup([[InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_REPORT")]]))

    elif data == "ADM_COMMON":
        await q.answer()
        v = common_dir_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_COMMON_AUTO":
        await show_working(q, "Rescanning for folders...")
        roots = await asyncio.to_thread(apply_roots)
        invalidate_accounts_cache()
        local = sum(1 for r in roots if not r.is_share)
        if local:
            await q.answer(f"{local} local folder(s), {len(roots)} in total")
        else:
            await q.answer("No MT5 Common\\Files folder found on this server yet.",
                           show_alert=True)
        v = common_dir_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_COMMON_SET":
        _pending[uid] = "set_common"
        await q.answer()
        await safe_edit_message_text(q,
            f"{G_MANUAL} <b>Add a Common Files Folder</b>\n"
            f"Already reading: <code>{len(ROOTS)}</code> folder(s)\n"
            "Send the full Linux path to another terminal's <code>Common/Files</code> "
            "folder and it is added to the list, e.g.:\n"
            "<code>/home/mt5user/mt5-terminals/drive_c/users/mt5user/AppData/Roaming/MetaQuotes/Terminal/Common/Files</code>",
            reply_markup=cancel_kb(),
            parse_mode=ParseMode.HTML,
        )

    elif data == "ADM_COMMON_OFF":
        await run_share_toggle(q, turn_on=False)

    elif data == "ADM_COMMON_ON":
        await run_share_toggle(q, turn_on=True)

    elif data == "ADM_COMMON_FORGET":
        await q.answer("Forgetting share...")
        await show_working(q, "Forgetting the share...")
        ok, output = await asyncio.to_thread(share_forget_execute)
        if ok:
            remove_manual_root(Path(DEFAULT_MOUNT_POINT))
            apply_roots()
            invalidate_accounts_cache()
        v = share_action_view("forget", ok, output)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_COMMON_CLEAR":
        save_manual_roots([p for p in get_manual_roots() if _looks_like_share(p)])
        apply_roots()
        invalidate_accounts_cache()
        await q.answer("Hand-added folders dropped")
        v = common_dir_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_COMMON_GUIDE":
        await q.answer()
        v = common_dir_guide_index_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_COMMON_GUIDE_WIN":
        await q.answer()
        v = common_dir_guide_windows_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_COMMON_GUIDE_LNX":
        await q.answer()
        v = common_dir_guide_linux_view()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

    elif data == "ADM_COMMON_WIZ":
        await q.answer()
        _pending[uid] = "connect_share"
        await safe_edit_message_text(q,
            share_connect_prompt_text(),
            reply_markup=cancel_kb(
                [InlineKeyboardButton("\U0001f4d6 share guide", callback_data="ADM_COMMON_GUIDE")]),
            parse_mode=ParseMode.HTML)

    elif data.startswith("ADM_CP"):
        res = await copier_panel.handle_callback(data, uid, _pending)
        await q.answer(res["answer"] or None, show_alert=res["alert"])
        thread_id = q.message.message_thread_id if getattr(q.message, "is_topic_message", False) else None
        for line in res["send"]:
            await context.bot.send_message(chat_id=q.message.chat_id, message_thread_id=thread_id,
                                           text=line, disable_web_page_preview=True)
        v = res["view"]
        if v:
            await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                         parse_mode=v["parse_mode"], disable_web_page_preview=True)

    elif data.startswith("ADM_PB"):
        working = public_panel.needs_working(data)
        if working:
            await q.answer()
            await show_working(q, working)
        res = await public_panel.handle_callback(data, uid, _pending)
        if not working:
            await q.answer(res["answer"] or None, show_alert=res["alert"])
        thread_id = q.message.message_thread_id if getattr(q.message, "is_topic_message", False) else None
        for line in res["send"]:
            await context.bot.send_message(chat_id=q.message.chat_id, message_thread_id=thread_id,
                                           text=line, disable_web_page_preview=True)
        v = res["view"]
        if v:
            await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                         parse_mode=v["parse_mode"], disable_web_page_preview=True)

    elif data.startswith("ADM_YT"):
        working = yt_panel.needs_working(data)
        if working:
            await q.answer()
            await show_working(q, working)
        res = await yt_panel.handle_callback(data, uid, _pending)
        if not working:
            await q.answer(res["answer"] or None, show_alert=res["alert"])
        v = res["view"]
        if v:
            await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                         parse_mode=v["parse_mode"], disable_web_page_preview=True)

    elif data.startswith("ADM_BF"):
        res = await bias_panel.handle_callback(data, uid, _pending)
        await q.answer(res["answer"] or None, show_alert=res["alert"])
        thread_id = q.message.message_thread_id if getattr(q.message, "is_topic_message", False) else None
        for line in res["send"]:
            await context.bot.send_message(chat_id=q.message.chat_id, message_thread_id=thread_id,
                                           text=line, disable_web_page_preview=True)
        v = res["view"]
        if v:
            await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                         parse_mode=v["parse_mode"], disable_web_page_preview=True)

    elif data.startswith("ADM_BK"):
        working = backup_panel.needs_working(data)
        if working:
            await q.answer()
            await show_working(q, working)
        res = await backup_panel.handle_callback(data, uid, _pending)
        if not working:
            await q.answer(res["answer"] or None, show_alert=res["alert"])
        elif res["alert"] and res["answer"] and not res["view"]:
            await context.bot.send_message(chat_id=q.message.chat_id, text=res["answer"])
        for doc in res["docs"]:
            if not await backup_panel.send_doc(context.bot, backup_panel.main_admin(uid), doc):
                await context.bot.send_message(
                    chat_id=q.message.chat_id,
                    text="✖ Could not send the backup to your private chat - open the bot "
                         "privately, press Start, then try again.")
        v = res["view"]
        if v:
            await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                         parse_mode=v["parse_mode"], disable_web_page_preview=True)
        if res["restart"]:
            backup_panel.restart_soon()

    elif data == "ADM_COMMON_TEST":
        await q.answer("Testing...")
        await show_working(q, "Running connection test...")
        result_text = await asyncio.to_thread(common_dir_test_result)
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🔁 Test again", callback_data="ADM_COMMON_TEST")],
            [InlineKeyboardButton(f"{G_BACK} Back", callback_data="ADM_COMMON")],
        ])
        await safe_edit_message_text(q, result_text, reply_markup=kb, parse_mode=ParseMode.HTML)

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    msg = update.effective_message
    text = (msg.text or "").strip()
    uid = update.effective_user.id
    lang = L.get_lang(uid)

    if uid in _pending:
        action = _pending.pop(uid)
        if ea_settings.is_pending_action(action):
            await ea_settings.handle_text(update, action, text, _pending)
            return
        if text.lower() in CANCEL_WORDS:
            await msg.reply_text(L.t(lang, "cancelled"))
            if heysolo_db.is_admin(uid):
                await send_admin_panel(update)
            else:
                v = user_settings_view(uid, resolve_login(uid))
                await msg.reply_text(v["text"], reply_markup=v["reply_markup"],
                                     parse_mode=v["parse_mode"])
            return
        if action == "ds_domain":
            if not heysolo_db.is_admin(uid):
                await msg.reply_text(f"{G_BAD} Admins only.")
                return
            domain = dash_server.parse_domain(text)
            if not domain:
                _pending[uid] = "ds_domain"
                await msg.reply_text("Send a domain like dash.example.com (or cancel).")
                return
            ok, why = await asyncio.to_thread(dash_server.set_domain, domain)
            v = await asyncio.to_thread(dash_view)
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
            if not ok:
                await msg.reply_text(f"{G_BAD} {why}")
            return
        if action.startswith("cp_"):
            if not heysolo_db.is_admin(uid):
                await msg.reply_text(f"{G_BAD} Admins only.")
                return
            res = await copier_panel.handle_text(action, text, uid, _pending)
            for line in res["send"]:
                await msg.reply_text(line, disable_web_page_preview=True)
            v = res["view"]
            if v:
                await msg.reply_text(v["text"], reply_markup=v["reply_markup"],
                                     parse_mode=v["parse_mode"], disable_web_page_preview=True)
            return
        if action.startswith("pb_"):
            if not heysolo_db.is_admin(uid):
                await msg.reply_text(f"{G_BAD} Admins only.")
                return
            if action in ("pb_key", "pb_sapi") or action.startswith(("pb_sec_", "pb_x_")):
                try:
                    await msg.delete()
                except Exception:
                    pass
            res = await public_panel.handle_text(action, text, uid, _pending)
            for line in res["send"]:
                await context.bot.send_message(chat_id=msg.chat_id, text=line, disable_web_page_preview=True)
            v = res["view"]
            if v:
                await context.bot.send_message(chat_id=msg.chat_id, text=v["text"], reply_markup=v["reply_markup"],
                                               parse_mode=v["parse_mode"], disable_web_page_preview=True)
            return
        if action.startswith("yt_"):
            if not heysolo_db.is_admin(uid):
                await msg.reply_text(f"{G_BAD} Admins only.")
                return
            if action in ("yt_csec", "yt_aik"):
                try:
                    await msg.delete()
                except Exception:
                    pass
            res = await yt_panel.handle_text(action, text, uid, _pending)
            v = res["view"]
            if v:
                await context.bot.send_message(chat_id=msg.chat_id, text=v["text"], reply_markup=v["reply_markup"],
                                               parse_mode=v["parse_mode"], disable_web_page_preview=True)
            return
        if action.startswith("bf_"):
            if not heysolo_db.is_admin(uid):
                await msg.reply_text(f"{G_BAD} Admins only.")
                return
            res = await bias_panel.handle_text(action, text, uid, _pending)
            for line in res["send"]:
                await msg.reply_text(line, disable_web_page_preview=True)
            v = res["view"]
            if v:
                await msg.reply_text(v["text"], reply_markup=v["reply_markup"],
                                     parse_mode=v["parse_mode"], disable_web_page_preview=True)
            return
        if action.startswith("bk_"):
            if not heysolo_db.is_admin(uid):
                await msg.reply_text(f"{G_BAD} Admins only.")
                return
            res = await backup_panel.handle_text(action, text, uid, _pending)
            for line in res["send"]:
                await msg.reply_text(line, disable_web_page_preview=True)
            v = res["view"]
            if v:
                await msg.reply_text(v["text"], reply_markup=v["reply_markup"],
                                     parse_mode=v["parse_mode"], disable_web_page_preview=True)
            return
        if action == "add_user":
            if not text.lstrip("-").isdigit():
                await msg.reply_text(f"{G_BAD} Numbers only. Send it again.",
                                     reply_markup=cancel_kb(), parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            target = int(text)
            if heysolo_db.is_admin(target) and heysolo_db.get_admin_ids():
                await msg.reply_text(f"{G_NEUTRAL} That ID is already an admin.")
            else:
                added = heysolo_db.add_user_id(target)
                await msg.reply_text(f"{G_OK} User added." if added else f"{G_NEUTRAL} Already a user.")
            v = await asyncio.to_thread(access_view)
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        elif action in ("set_prop_daily_threshold", "set_prop_overall_threshold"):
            raw = text.strip().rstrip("%").replace(",", ".")
            try:
                value = float(raw)
            except ValueError:
                value = 0
            if not 1 <= value <= 99:
                await msg.reply_text(
                    f"{G_BAD} Send a number from <code>1</code> to <code>99</code>.",
                    reply_markup=cancel_kb(), parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            kwargs = ({"daily_threshold": value} if action == "set_prop_daily_threshold"
                      else {"overall_threshold": value})
            try:
                config = await asyncio.to_thread(heysolo_db.set_prop_alert_settings, **kwargs)
            except Exception as exc:
                await msg.reply_text(
                    f"{G_BAD} Could not save that setting: <code>{html.escape(str(exc))}</code>",
                    parse_mode=ParseMode.HTML)
                return
            await msg.reply_text(f"{G_OK} Prop warning threshold set to {value:.0f}%.")
            v = prop_notifications.settings_view(config)
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        elif "set_prop_" in action:
            parts = action.split(":")
            action_type = parts[0]
            target_login = ":".join(parts[1:]) if len(parts) > 1 else ""
            raw = text.strip().rstrip("%").replace(",", ".").translate(_DIGITS_TO_ASCII)
            try:
                value = float(raw)
            except ValueError:
                value = 0
            if not 1 <= value <= 99:
                await msg.reply_text(
                    L.t(lang, "num_1_99"),
                    reply_markup=cancel_kb(lang=lang), parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            kwargs = ({"daily_threshold": value} if action_type == "set_prop_daily_threshold"
                      else {"overall_threshold": value})
            try:
                config = await asyncio.to_thread(heysolo_db.set_user_prop_alerts, uid, **kwargs)
            except Exception as exc:
                await msg.reply_text(
                    L.t(lang, "save_failed", err=html.escape(str(exc))),
                    parse_mode=ParseMode.HTML)
                return
            await msg.reply_text(L.t(lang, "threshold_set", v=f"{value:.0f}"))
            v = prop_notifications.settings_view(uid, config, target_login)
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        elif action == "set_chat":
            state, result_text, kb = await topic_wizard_begin(context.bot, uid, text)
            await msg.reply_text(result_text, parse_mode=ParseMode.HTML,
                                 reply_markup=kb if state != "bad" else (kb or cancel_kb()))
            if state == "bad":
                _pending[uid] = "set_chat"
                return
            if state == "ask":
                _pending[uid] = "topic_ask"
                return
            if kb is None:
                v = reporting_view()
                await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        elif action == "topic_ask":
            wiz = _topic_wiz.get(uid)
            if not wiz:
                await msg.reply_text(f"{G_BAD} Nothing to do. Open Set group again.")
                return
            thread_id, err = _parse_topic_ref(text, wiz["chat_id"])
            if err:
                ask_text, ask_kb = _topic_ask_view(wiz, prefix=f"{G_BAD} {err}")
                await msg.reply_text(ask_text, reply_markup=ask_kb, parse_mode=ParseMode.HTML)
                _pending[uid] = "topic_ask"
                return
            exists, err = await _topic_exists(context.bot, wiz["chat_id"], thread_id)
            if not exists:
                ask_text, ask_kb = _topic_ask_view(wiz, prefix=f"{G_BAD} {err}")
                await msg.reply_text(ask_text, reply_markup=ask_kb, parse_mode=ParseMode.HTML)
                _pending[uid] = "topic_ask"
                return
            done, result_text, kb = await topic_wizard_step(context.bot, uid, thread_id)
            await msg.reply_text(result_text, parse_mode=ParseMode.HTML, reply_markup=kb)
            if not done:
                _pending[uid] = "topic_ask"
                return
            v = reporting_view()
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        elif action == "set_common":
            p = Path(text)
            if not p.is_absolute():
                await msg.reply_text(
                    f"{G_BAD} Send a full absolute path, starting with <code>/</code>. "
                    "Send it again.", reply_markup=cancel_kb(), parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            if not p.is_dir():
                await msg.reply_text(
                    f"{G_BAD} That path does not exist on this server: <code>{p}</code>\n"
                    "Double check it (create the folder first if it's really missing). "
                    "Send it again.", reply_markup=cancel_kb(), parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            added = add_manual_root(p)
            apply_roots()
            invalidate_accounts_cache()
            await msg.reply_text(
                (f"{G_OK} Folder added:\n<code>{p}</code>" if added
                 else f"{G_NEUTRAL} Already being read (same folder as one in the "
                      f"list, so it was not added twice):\n<code>{p}</code>"),
                parse_mode=ParseMode.HTML)
            v = common_dir_view()
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        elif action == "connect_share":
            parsed = parse_share_credentials(text)
            if parsed is None:
                await msg.reply_text(
                    f"{G_BAD} Need all three, space separated: "
                    f"<code>IP username password</code>\n"
                    f"<i>e.g. <code>192.168.1.50 mt5user Str0ngPass!</code></i>\n"
                    "Send it again.", reply_markup=cancel_kb(), parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            host, share_user, password = parsed
            add_manual_root(Path(DEFAULT_MOUNT_POINT))
            apply_roots()
            invalidate_accounts_cache()
            v = share_connect_result_view(host, share_user, password)
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        elif action == "set_dest_group":
            parsed = _parse_group_target(text.translate(_DIGITS_TO_ASCII))
            chat_id = parsed[0] if parsed else None
            if chat_id is None:
                await msg.reply_text(
                    L.t(lang, "not_group"),
                    reply_markup=cancel_kb(lang=lang), parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            ok, detail = await verify_group_target(msg.get_bot(), chat_id, None, "log", lang)
            if not ok:
                await msg.reply_text(detail, reply_markup=cancel_kb(lang=lang),
                                     parse_mode=ParseMode.HTML)
                _pending[uid] = action
                return
            heysolo_db.set_user_dest(uid, "group", chat_id)
            kinds = _active_kinds(uid)
            made, failed = await provision_user_topics(msg.get_bot(), chat_id, uid, kinds)
            summary = (
                L.t(lang, "dest_group_ok", chat=chat_id) + "\n"
                + "\n".join(f"{G_ROW} {topic_label(k, lang)}" for k in kinds)
            )
            if failed:
                summary += L.t(lang, "topics_failed_some" if made else "topics_failed_all")
            await msg.reply_text(summary, parse_mode=ParseMode.HTML)
            v = user_settings_view(uid, resolve_login(uid))
            await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if text == BTN_ADMIN:
        if not heysolo_db.is_admin(uid):
            await msg.reply_text(f"{G_BAD} Admins only.")
            return
        await send_admin_panel(update)
        return

    if is_button(text, "btn_language"):
        v = language_picker_view(uid)
        await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if is_button(text, "btn_eas"):
        v = await asyncio.to_thread(ea_settings.entry_view, uid)
        await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if is_button(text, "btn_settings"):
        if heysolo_db.is_admin(uid):
            await send_admin_panel(update)
            return
        v = user_settings_view(uid, resolve_login(uid))
        await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    login = resolve_login(uid)
    if login is None:
        if not heysolo_db.is_admin(uid):
            await msg.reply_text(L.t(lang, "no_account_user"))
            return
        if await asyncio.to_thread(account_count) > 0:
            await msg.reply_text(
                f"{G_WAIT} No account is assigned to you yet. "
                "Grant yourself one under Admin \u203a Access.")
            return
        await msg.reply_text(
            f"{G_WAIT} No account has reported yet (waiting for the EA's first export).\n"
            + "\n".join(f"{G_ROW} <code>{html.escape(str(r.path))}</code>"
                        for r in (ROOTS or [primary_root()])),
            parse_mode=ParseMode.HTML,
        )
        return
    caps = expert_caps(uid)

    if is_button(text, "btn_ea") or is_button(text, "btn_bias") or toggle_kind(text):
        if not (caps["has_mode"] or caps["has_trading"] or caps["has_bias"]):
            await msg.reply_text(caps_denied_text(caps, "what_ea_controls", lang),
                                 parse_mode=ParseMode.HTML)
            return
        st = await asyncio.to_thread(refresh_state, login)
        v = await asyncio.to_thread(ea_controller_view, uid, login, st)
        await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
    elif is_button(text, "btn_account"):
        if len(await asyncio.to_thread(visible_accounts, uid)) > 1:
            v = await asyncio.to_thread(accounts_list_view, uid)
        else:
            v = await asyncio.to_thread(account_detail_view, uid, login)
        await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
    elif is_button(text, "btn_prop"):
        if len(await asyncio.to_thread(visible_accounts, uid)) > 1:
            v = await asyncio.to_thread(prop_list_view, uid)
        else:
            v = await asyncio.to_thread(prop_detail_view, uid, login)
        await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
    elif is_button(text, "btn_status"):
        if len(await asyncio.to_thread(visible_accounts, uid)) > 1:
            v = await asyncio.to_thread(status_list_view, uid)
        else:
            v = await asyncio.to_thread(status_detail_view, uid, login)
        await msg.reply_text(v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])

async def public_send(bot, text: str = "", photo: str | None = None, markup=None) -> bool:
    async def post(chat, thread):
        if photo:
            with open(photo, "rb") as fh:
                await bot.send_photo(chat_id=chat, message_thread_id=thread, photo=fh,
                                     caption=text[:1024], reply_markup=markup)
        else:
            await bot.send_message(chat_id=chat, message_thread_id=thread, text=text[:4000],
                                   reply_markup=markup)

    if CHAT_ID:
        thread = THREAD_PUBLIC or await _recreate_missing_topic(bot, "public")
        for _ in range(2):
            if not thread:
                break
            try:
                await post(CHAT_ID, thread)
                return True
            except TelegramError as e:
                if "thread not found" in str(e).lower() and _topic_heal_allowed(CHAT_ID, "public"):
                    thread = await _recreate_missing_topic(bot, "public")
                    continue
                log.warning("Public topic send failed: %s", e)
                break
    sent = False
    for aid in settings.get_admin_ids():
        try:
            await post(aid, None)
            sent = True
        except TelegramError as e:
            log.warning("Public send to admin %s failed: %s", aid, e)
    return sent

def public_kb(token: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Send", callback_data=f"PUBOK_{token}"),
         InlineKeyboardButton("✖ Cancel", callback_data=f"PUBNO_{token}")],
        [InlineKeyboardButton("🔄 New caption", callback_data=f"PUBNEW_{token}")],
    ])

async def public_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str):
    q = update.callback_query
    if not heysolo_db.is_admin(update.effective_user.id):
        await q.answer("Admins only.", show_alert=True)
        return
    yes = data.startswith("PUBOK_")
    token = data.split("_", 1)[1]
    base = q.message.caption or ""

    async def mark(suffix: str, markup=None):
        try:
            await q.edit_message_caption(caption=(base + suffix)[:1024], reply_markup=markup)
        except TelegramError:
            pass

    if not public_watcher.has_pending(token):
        await q.answer("Expired or already handled.", show_alert=True)
        await mark("")
        return
    if data.startswith("PUBNEW_"):
        text = await public_watcher.regen(token)
        if text is None:
            await q.answer("Expired or already handled.", show_alert=True)
            await mark("")
            return
        await q.answer("New caption")
        base = text
        await mark("", public_kb(token))
        return
    if not yes:
        public_watcher.cancel(token)
        await q.answer("Cancelled")
        await mark("\n\n✖ Cancelled")
        return
    await q.answer("Sending...")
    await mark("\n\n⋯ Sending...")
    sent, result = await public_watcher.confirm(token)
    await mark("\n\n✔ Confirmed" if sent else "\n\n✖ Not sent")
    if result:
        await public_send(context.bot, text=result)

async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    q = update.callback_query
    data = q.data

    if data == L.LANG_OPEN_CB:
        await q.answer()
        v = language_picker_view(update.effective_user.id)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                     parse_mode=v["parse_mode"])
        return

    if data.startswith(L.LANG_CB_PREFIX):
        uid = update.effective_user.id
        code = data[len(L.LANG_CB_PREFIX):]
        if code not in L.LANGS:
            await q.answer()
            return
        first_time = not L.has_lang(uid)
        if not await asyncio.to_thread(L.set_lang, uid, code):
            await q.answer(L.t(code, "db_unreachable"), show_alert=True)
            return
        await q.answer(L.LANG_NAMES[code])
        await safe_edit_message_text(q, L.t(code, "lang_saved"), parse_mode=ParseMode.HTML)
        text, kb = await build_home(uid)
        if first_time or not isinstance(kb, InlineKeyboardMarkup):
            await context.bot.send_message(chat_id=update.effective_chat.id, text=text,
                                           reply_markup=kb, parse_mode=ParseMode.HTML)
        return

    if data == CANCEL_CB:
        uid = update.effective_user.id
        action = _pending.pop(uid, None) or ""
        _topic_wiz.pop(uid, None)
        await q.answer(L.tu(uid, "cancelled_toast"))
        if action == "set_dest_group":
            v = user_settings_view(uid, resolve_login(uid))
        elif heysolo_db.is_admin(uid):
            v = admin_panel_view()
        else:
            v = user_settings_view(uid, resolve_login(uid))
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"],
                                  parse_mode=v["parse_mode"])
        return

    if data.startswith(("PUBOK_", "PUBNO_", "PUBNEW_")):
        await public_confirm_callback(update, context, data)
        return

    if data.startswith("ADM_"):
        await handle_admin_callback(update, context, data)
        return

    if data.startswith("EAS_"):
        await ea_settings.handle_callback(update, context, data, _pending)
        return

    uid = update.effective_user.id
    lang = L.get_lang(uid)

    if data == "ACC_LIST":
        await q.answer()
        v = await asyncio.to_thread(accounts_list_view, uid)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("ACC_VIEW_"):
        target_login = data[len("ACC_VIEW_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        await q.answer()
        v = await asyncio.to_thread(account_detail_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data == "PROP_LIST":
        await q.answer()
        v = await asyncio.to_thread(prop_list_view, uid)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("PROP_VIEW_"):
        target_login = data[len("PROP_VIEW_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        await q.answer()
        v = await asyncio.to_thread(prop_detail_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("POS_VIEW_"):
        target_login = data[len("POS_VIEW_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        await q.answer()
        v = await asyncio.to_thread(positions_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("TDY_VIEW_"):
        target_login = data[len("TDY_VIEW_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        await q.answer()
        v = await asyncio.to_thread(today_trades_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("YST_VIEW_"):
        target_login = data[len("YST_VIEW_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        await q.answer()
        v = await asyncio.to_thread(yesterday_trades_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("SETT_VIEW_"):
        target_login = data[len("SETT_VIEW_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        await q.answer()
        v = await asyncio.to_thread(settings_detail_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data == "STAT_LIST":
        await q.answer()
        v = await asyncio.to_thread(status_list_view, uid)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("STAT_VIEW_"):
        target_login = data[len("STAT_VIEW_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        await q.answer()
        v = await asyncio.to_thread(status_detail_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("PROP_ALERTS_"):
        target_login = data[len("PROP_ALERTS_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        config = await asyncio.to_thread(heysolo_db.get_user_prop_alerts, uid)
        v = prop_notifications.settings_view(uid, config, target_login)
        await q.answer()
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("PROP_SET_TOGGLE_"):
        target_login = data[len("PROP_SET_TOGGLE_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        config = await asyncio.to_thread(heysolo_db.get_user_prop_alerts, uid)
        config = await asyncio.to_thread(
            heysolo_db.set_user_prop_alerts, uid, enabled=not config.get("enabled", True))
        await q.answer(L.t(lang, "prop_alerts_toast", state=L.t(lang, "on" if config['enabled'] else "off")))
        v = prop_notifications.settings_view(uid, config, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data.startswith("PROP_SET_DAILY_") or data.startswith("PROP_SET_OVERALL_"):
        is_daily = data.startswith("PROP_SET_DAILY_")
        target_login = data[len("PROP_SET_DAILY_" if is_daily else "PROP_SET_OVERALL_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "not_your_account"), show_alert=True)
            return
        action = "set_prop_daily_threshold" if is_daily else "set_prop_overall_threshold"
        _pending[uid] = f"{action}:{target_login}"
        config = await asyncio.to_thread(heysolo_db.get_user_prop_alerts, uid)
        key = "daily_threshold" if is_daily else "overall_threshold"
        await q.answer()
        await safe_edit_message_text(
            q,
            L.t(lang, "threshold_prompt_daily" if is_daily else "threshold_prompt_total",
                v=f"{config[key]:.0f}"),
            reply_markup=cancel_kb(lang=lang),
            parse_mode=ParseMode.HTML,
        )
        return

    if data.startswith("ACC_SET_"):
        target_login = data[len("ACC_SET_"):]
        visible = await asyncio.to_thread(visible_accounts, uid)
        if target_login not in {a["login"] for a in visible}:
            await q.answer(L.t(lang, "account_gone"), show_alert=True)
            return
        _active_login[uid] = target_login
        try:
            heysolo_db.get_db().set_active_login(uid, target_login)
        except Exception as e:
            log.warning("Could not persist active login for %s: %s", uid, e)
        await q.answer(L.t(lang, "account_switched_toast", login=target_login))
        st = await asyncio.to_thread(get_state, target_login)
        v = await asyncio.to_thread(account_detail_view, uid, target_login)
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        kb = await asyncio.to_thread(build_main_keyboard, uid, st, target_login)
        await context.bot.send_message(
            chat_id=update.effective_chat.id,
            text=L.t(lang, "account_switched", login=target_login),
            reply_markup=kb,
            parse_mode=ParseMode.HTML,
        )
        return

    if data.startswith("EA_"):
        login = resolve_login(uid)
        if login is None:
            await q.answer(L.t(lang, "no_account_assigned"), show_alert=True)
            return
        caps = expert_caps(uid)

        if data == "EA_CLOSE":
            await q.answer()
            await safe_edit_message_text(
                q, L.t(lang, "ea_closed", btn=L.t(lang, "btn_ea")))
            return

        if data in ("EA_MODE_INFO", "EA_TRADING_INFO"):
            st = await asyncio.to_thread(refresh_state, login)
            if data == "EA_MODE_INFO":
                key = "mode"
                note = L.t(lang, "info_manual" if (st.mode or "").upper() == "MANUAL" else "info_auto")
            else:
                key = "trading"
                note = L.t(lang, "info_on" if st.trading else "info_off")
            if key in st.pending:
                note += L.t(lang, "info_pending", n=pending_age(st, key))
            await q.answer(note, show_alert=True)
            return

        if data in ("EA_MODE_SET", "EA_TRADING_SET"):
            key = "mode" if data == "EA_MODE_SET" else "trading"
            if key == "mode" and not caps["has_mode"]:
                await q.answer(L.t(lang, "no_mode"), show_alert=True)
                return
            if key == "trading" and not caps["has_trading"]:
                await q.answer(L.t(lang, "no_trading"), show_alert=True)
                return
            await apply_control_toggle(q, uid, login, key)
            return

        if data == "EA_BIAS":
            if not caps["has_bias"]:
                await q.answer(L.t(lang, "no_bias"), show_alert=True)
                return
            st = await asyncio.to_thread(refresh_state, login)
            kb = await asyncio.to_thread(bias_keyboard, login, st, lang)
            await q.answer()
            if kb is None:
                await safe_edit_message_text(
                    q, no_symbols_text(lang), parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                        L.t(lang, "bias_back_ea"), callback_data="EA_OPEN")]]))
                return
            await safe_edit_message_text(q, bias_header(login, st, lang), reply_markup=kb,
                                      parse_mode=ParseMode.HTML)
            return

        st = await asyncio.to_thread(refresh_state, login)
        await q.answer(L.t(lang, "reread") if data == "EA_REFRESH" else None)
        await show_ea_panel(q, uid, login, st)
        return

    if data == "SET_DEST_DM":
        if not await asyncio.to_thread(heysolo_db.set_user_dest, uid, "dm"):
            await q.answer(L.t(lang, "db_unreachable"), show_alert=True)
            return
        await q.answer(L.t(lang, "alerts_here_toast"))
        v = user_settings_view(uid, resolve_login(uid))
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data == "SET_DEST_GROUP":
        _pending[uid] = "set_dest_group"
        await q.answer()
        me = (await q.get_bot().get_me()).username
        await safe_edit_message_text(q, group_prompt_text(me, lang), reply_markup=cancel_kb(lang=lang),
                                  parse_mode=ParseMode.HTML)
        return

    if data.startswith("SET_NTOG_"):
        kind = data[len("SET_NTOG_"):]
        if kind not in _active_kinds(uid):
            await q.answer(L.t(lang, "ea_not_send"), show_alert=True)
            return
        now_on = await asyncio.to_thread(heysolo_db.toggle_user_notify, uid, kind)
        if now_on is None:
            await q.answer(L.t(lang, "db_unreachable"), show_alert=True)
            return
        await q.answer(f"{topic_label(kind, lang)}: {L.t(lang, 'on' if now_on else 'off')}")
        v = user_settings_view(uid, resolve_login(uid))
        await safe_edit_message_text(q, v["text"], reply_markup=v["reply_markup"], parse_mode=v["parse_mode"])
        return

    if data == "SET_CLOSE":
        await q.answer()
        await safe_edit_message_text(q, L.t(lang, "settings_closed", btn=L.t(lang, "btn_settings")))
        return

    if not data.startswith(("SYM_", "BIAS_")):
        await q.answer()
        return

    login = await asyncio.to_thread(resolve_login, uid)
    if login is None:
        await q.answer(L.t(lang, "no_account_assigned"), show_alert=True)
        return

    caps = await asyncio.to_thread(expert_caps, uid)
    if not caps["has_bias"]:
        await q.answer(L.t(lang, "no_bias"), show_alert=True)
        await safe_edit_message_text(q, caps_denied_text(caps, "what_bias", lang),
                                  parse_mode=ParseMode.HTML)
        return
    st = await asyncio.to_thread(refresh_state, login)

    if data == "BIAS_BACK":
        await q.answer()
        kb = await asyncio.to_thread(bias_keyboard, login, st, lang)
        if kb is None:
            await safe_edit_message_text(q, no_symbols_text(lang), parse_mode=ParseMode.HTML)
            return
        await safe_edit_message_text(q, bias_header(login, st, lang), reply_markup=kb, parse_mode=ParseMode.HTML)

    elif data.startswith("SYM_"):
        if (st.mode or "").upper() != "MANUAL":
            await q.answer(L.t(lang, "bias_locked"), show_alert=True)
            return
        await q.answer()
        sym = data[4:]
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton(f"{G_BULL} {L.t(lang, 'bullish')}", callback_data=f"BIAS_{sym}_1"),
             InlineKeyboardButton(f"{G_BEAR} {L.t(lang, 'bearish')}", callback_data=f"BIAS_{sym}_-1")],
            [InlineKeyboardButton(f"{G_FLAT} {L.t(lang, 'none')}", callback_data=f"BIAS_{sym}_0")],
            [InlineKeyboardButton(L.t(lang, "btn_back"), callback_data="BIAS_BACK")],
        ])
        current_emoji = {1: G_BULL, -1: G_BEAR, 0: G_FLAT}[st.bias.get(sym, 0)]
        await safe_edit_message_text(q,
            L.t(lang, "bias_sym_pick", sym=sym, e=current_emoji),
            reply_markup=kb, parse_mode=ParseMode.HTML,
        )

    elif data.startswith("BIAS_"):
        try:
            sym, val = data[5:].rsplit("_", 1)
            val = int(val)
        except ValueError:
            await q.answer(L.t(lang, "bias_outdated"), show_alert=True)
            return
        if (st.mode or "").upper() != "MANUAL":
            await q.answer(L.t(lang, "bias_locked"), show_alert=True)
            await show_ea_panel(q, uid, login, st)
            return
        async with control_lock(login):
            st = await asyncio.to_thread(refresh_state, login)
            previous = st.bias.get(sym, 0)
            st.bias[sym] = val
            mark_pending(st, f"bias_{sym}", val)
            ok = await write_control(login, st)
            if not ok:
                st.bias[sym] = previous
                clear_pending(st, f"bias_{sym}")
        if not ok:
            await q.answer(L.t(lang, "write_failed"), show_alert=True)
            return
        word = {1: "Bullish", -1: "Bearish", 0: "None"}[val]
        word_shown = L.t(lang, {1: "bullish", -1: "bearish", 0: "none"}[val])
        glyph = {1: G_BULL, -1: G_BEAR, 0: G_FLAT}[val]
        await asyncio.to_thread(heysolo_db.record_control_change, login, uid,
                                f"Bias {sym} {word}", st.mode, st.trading)
        await q.answer(f"{glyph} {sym}: {word_shown}")
        kb = await asyncio.to_thread(bias_keyboard, login, st, lang)
        if kb is None:
            await safe_edit_message_text(q, no_symbols_text(lang), parse_mode=ParseMode.HTML)
            return
        await safe_edit_message_text(q, bias_header(login, st, lang), reply_markup=kb, parse_mode=ParseMode.HTML)

STARTUP_TEXT = (
    "🤖 <b>Bot is running</b>\n"
    "🟢 Connected to Telegram and listening for EA events."
)

def _plain(html_text: str) -> str:
    return re.sub(r"<[^>]+>", "", html_text)

async def _recreate_missing_topic(bot, kind: str) -> int | None:
    if not CHAT_ID:
        return None
    try:
        chat_id_int = int(CHAT_ID)
    except ValueError:
        log.error("Cannot recreate the %s topic: CHAT_ID %r is not numeric.", kind, CHAT_ID)
        return None
    try:
        topic = await bot.create_forum_topic(chat_id=chat_id_int, name=settings.topic_name(kind))
    except TelegramError as e:
        log.error("Could not recreate the %s topic in %s: %s", kind, CHAT_ID, e)
        return None
    new_id = topic.message_thread_id
    current = settings.get_threads()
    current[kind] = new_id
    settings.set_threads(**current)
    global THREAD_BIAS, THREAD_TRADE, THREAD_LOG, THREAD_RESULT, THREAD_ALERT, THREAD_PUBLIC, THREAD_ANALYSIS
    if kind == "bias":
        THREAD_BIAS = new_id
    elif kind == "trade":
        THREAD_TRADE = new_id
    elif kind == "log":
        THREAD_LOG = new_id
    elif kind == "result":
        THREAD_RESULT = new_id
    elif kind == "alert":
        THREAD_ALERT = new_id
    elif kind == "public":
        THREAD_PUBLIC = new_id
    elif kind == "analysis":
        THREAD_ANALYSIS = new_id
    _EVENT_TYPE_TO_THREAD[kind.upper()] = new_id
    log.warning("Recreated the missing '%s' topic (new thread_id=%s) and saved it.", kind, new_id)
    return new_id

async def send_startup_notice(bot):
    accounts = await asyncio.to_thread(list_accounts)
    text = STARTUP_TEXT
    if not accounts:
        text += "\n⏳ Waiting for the EA to export its first account file."

    log.debug(_plain(text))

    if not CHAT_ID:
        log.warning("No reporting group set yet - skipping the startup notice.")
        return
    try:
        await bot.send_message(
            chat_id=CHAT_ID,
            message_thread_id=THREAD_LOG or None,
            text=text,
            parse_mode=ParseMode.HTML,
        )
    except TelegramError as e:
        if "thread not found" in str(e).lower():
            log.warning("The 'log' topic is gone - recreating it: %s", e)
            new_thread = await _recreate_missing_topic(bot, "log")
            if new_thread is not None:
                try:
                    await bot.send_message(
                        chat_id=CHAT_ID,
                        message_thread_id=new_thread,
                        text=text,
                        parse_mode=ParseMode.HTML,
                    )
                    return
                except TelegramError as e2:
                    log.error("Still could not post the startup notice after recreating "
                              "the topic: %s", e2)
                    return
        log.error("Could not post the startup notice: %s", e)

async def post_init(app: Application):
    logger_bot.install(app, lambda: CHAT_ID, lambda: THREAD_LOG, level=logging.WARNING,
                        on_missing_thread=lambda: _recreate_missing_topic(app.bot, "log"))
    asyncio.create_task(watch_outbox(app))

    async def _public_notify(text: str):
        await public_send(app.bot, text=text)

    async def _public_preview(token: str, photo: str, text: str):
        if not await public_send(app.bot, text=text, photo=photo, markup=public_kb(token)):
            raise RuntimeError("no chat reachable")
    async def _public_x_manual(text: str, photo, url: str):
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("🐦 Post on X", url=url)]])
        body = "X · tap the button, attach this chart, press Post\n\n" + text
        if not await public_send(app.bot, text=body, photo=str(photo) if photo else None, markup=kb):
            raise RuntimeError("no chat reachable")
    public_targets.set_manual_hook(_public_x_manual)
    asyncio.create_task(watch_public(notify=_public_notify, preview=_public_preview))

    async def _yt_notify(text: str):
        admins = heysolo_db.get_admin_ids()
        if admins:
            await app.bot.send_message(chat_id=admins[0], text=text[:4000], disable_web_page_preview=True)
    yt_runtime.set_notify(_yt_notify)
    asyncio.create_task(yt_runtime.autostart())
    ea_settings.setup(
        roots_fn=lambda: list(ROOTS or [primary_root()]),
        visible_fn=visible_accounts,
        edit_fn=safe_edit_message_text,
        label_fn=lambda u: user_label(u, heysolo_db.get_user_names(), with_id=True),
    )
    asyncio.create_task(ea_settings.watch(app))
    asyncio.create_task(
        prop_notifications.watch_prop_alerts(
            app, read_dashboard, list_accounts, heysolo_db, CHAT_ID))
    bias_panel.setup(roots_fn=lambda: list(ROOTS or [primary_root()]))
    await asyncio.to_thread(copier_server.start_from_settings)
    await asyncio.to_thread(bias_server.start_from_settings)
    dash_server.setup(BOT_TOKEN, assigned_logins, root_for_login)
    await asyncio.to_thread(dash_server.start_from_settings)
    await restore_menu_button(app.bot)
    asyncio.create_task(backup_panel.watch(app, heysolo_db.get_admin_ids))
    await send_startup_notice(app.bot)
    log.debug("Bot started. Watching %d folder(s): %s", len(ROOTS),
             " | ".join(f"{r.source}:{r.path}" for r in ROOTS))

async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await guard(update):
        return
    uid = update.effective_user.id
    doc = update.effective_message.document
    if not doc or not heysolo_db.is_admin(uid):
        return
    if (doc.file_name or "").lower().endswith(".session"):
        note = await update.effective_message.reply_text("⏳ Importing the session...")
        v = await public_panel.receive_session(context.bot, uid, doc, _pending)
        for m in (update.effective_message, note):
            try:
                await m.delete()
            except TelegramError:
                pass
        await context.bot.send_message(chat_id=update.effective_chat.id, text=v["text"],
                                       reply_markup=v["reply_markup"], parse_mode=v["parse_mode"],
                                       disable_web_page_preview=True)
        return
    if not backup_panel.wants_document(uid, _pending, doc.file_name or ""):
        return
    note = await update.effective_message.reply_text("⏳ Checking the backup file...")
    v = await backup_panel.receive_document(context.bot, uid, _pending, doc)
    try:
        await note.delete()
    except TelegramError:
        pass
    await update.effective_message.reply_text(v["text"], reply_markup=v["reply_markup"],
                                              parse_mode=v["parse_mode"], disable_web_page_preview=True)

async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    if isinstance(context.error, (NetworkError, TimedOut)):
        log.debug("Network hiccup ignored: %s", context.error)
        return
    log.error("Unhandled exception while processing %r", update, exc_info=context.error)

PAD_CHAR = "\u2800"
PAD_MAX = 40
_TAG_RE = re.compile(r"<[^>]*>")
_widen_installed = False

def widen_text(text, markup):
    if not isinstance(text, str) or not text.strip() or not isinstance(markup, InlineKeyboardMarkup):
        return text
    widths = [sum(len(b.text) for b in row) + 3 * max(0, len(row) - 1) for row in markup.inline_keyboard]
    target = min(PAD_MAX, max(widths, default=0))
    body = text.rstrip()
    lines = html.unescape(_TAG_RE.sub("", body)).split("\n")
    if max(len(line) for line in lines) >= target:
        return text
    return body + PAD_CHAR * (target - len(lines[-1]))

def _widen_wrap(original):
    @functools.wraps(original)
    async def wrapper(self, *args, **kwargs):
        markup = kwargs.get("reply_markup")
        if markup is not None and "text" in kwargs:
            kwargs["text"] = widen_text(kwargs["text"], markup)
        return await original(self, *args, **kwargs)
    return wrapper

def install_widen():
    global _widen_installed
    if _widen_installed:
        return
    for name in ("send_message", "edit_message_text"):
        setattr(Bot, name, _widen_wrap(getattr(Bot, name)))
    _widen_installed = True

def main():
    install_widen()
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .request(HTTPXRequest(connection_pool_size=64, connect_timeout=20.0, read_timeout=30.0,
                              write_timeout=30.0, pool_timeout=15.0))
        .get_updates_request(HTTPXRequest(connection_pool_size=4, connect_timeout=20.0, read_timeout=45.0,
                                          write_timeout=30.0, pool_timeout=15.0))
        .concurrent_updates(16)
        .rate_limiter(AIORateLimiter(max_retries=3))
        .post_init(post_init)
        .build()
    )
    app.add_handler(CommandHandler(["start", "menu"], cmd_start))
    app.add_handler(CommandHandler(["language", "lang"], cmd_language))
    register_public_admin(app)
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(filters.Document.ALL & filters.ChatType.PRIVATE, on_document))
    app.add_error_handler(on_error)
    app.run_polling(close_loop=False)

if __name__ == "__main__":
    main()
