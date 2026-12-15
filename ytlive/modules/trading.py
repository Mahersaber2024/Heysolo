# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/trading.py
import os
import re
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from ..models import Message, clip
from ..overlay import fmt_r
from .base import Module

CONTRACT = {
    "XAUUSD": 100.0, "XAGUSD": 5000.0, "EURUSD": 100000.0, "GBPUSD": 100000.0, "AUDUSD": 100000.0, "NZDUSD": 100000.0,
    "BTCUSD": 1.0, "ETHUSD": 1.0, "US30": 1.0, "NAS100": 1.0, "US500": 1.0, "XTIUSD": 1000.0, "USOIL": 1000.0,
}
NUM = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")


def num(s: str) -> float | None:
    s = str(s).strip().replace(",", ".").replace("%", "").replace("$", "")
    return float(s) if NUM.match(s) else None


def lot_size(balance: float, risk_pct: float, distance: float, symbol: str) -> tuple[float, float] | None:
    contract = CONTRACT.get(symbol.upper())
    if not contract or balance <= 0 or risk_pct <= 0 or distance <= 0:
        return None
    risk = balance * risk_pct / 100.0
    lots = risk / (distance * contract)
    return risk, lots


class Trading(Module):
    name = "trading"

    def __init__(self, eng):
        super().__init__(eng)
        self._rfile_mtime = 0.0
        self._rfile_last = 0.0

    def register(self) -> None:
        e = self.eng
        e.register("lot", self.cmd_lot, self.name, aliases=("لات",), user_cd=10, global_cd=2, usage="!lot balance risk% sl_distance [symbol]")
        e.register("rr", self.cmd_rr, self.name, user_cd=8, global_cd=2)
        e.register("session", self.cmd_session, self.name, aliases=("سشن",), user_cd=20, global_cd=5)
        e.register("r", self.cmd_r, self.name, aliases=("برآیند",), user_cd=10, global_cd=3)
        e.register("setr", self.cmd_setr, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("addr", self.cmd_addr, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("resetr", self.cmd_resetr, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("banner", self.cmd_banner, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("disclaimer", self.cmd_disc, self.name, aliases=("هشدار",), user_cd=60, global_cd=20)

    async def cmd_lot(self, m: Message, args: str) -> None:
        p = args.split()
        cfg = self.cfg()
        if len(p) < 3:
            self.eng.reply(m, self.t("lot_usage"))
            return
        bal, risk, dist = num(p[0]), num(p[1]), num(p[2])
        sym = (p[3] if len(p) > 3 else str(cfg.get("default_symbol", "XAUUSD"))).upper()
        if bal is None or risk is None or dist is None:
            self.eng.reply(m, self.t("lot_usage"))
            return
        res = lot_size(bal, risk, dist, sym)
        if not res:
            self.eng.reply(m, self.t("lot_bad", syms=" ".join(sorted(CONTRACT))[:90]))
            return
        r, lots = res
        self.eng.reply(m, self.t("lot_ok", risk=f"{r:.2f}", sl=dist, sym=sym, lots=f"{lots:.2f}"))

    async def cmd_rr(self, m: Message, args: str) -> None:
        p = [num(x) for x in args.split()[:3]]
        if len(p) < 3 or any(x is None for x in p):
            self.eng.reply(m, self.t("rr_usage"))
            return
        entry, sl, tp = p
        risk, reward = abs(entry - sl), abs(tp - entry)
        if risk == 0 or (entry - sl) * (tp - entry) < 0:
            self.eng.reply(m, self.t("rr_bad"))
            return
        self.eng.reply(m, self.t("rr_ok", rr=f"{reward / risk:.2f}", win=f"{100 / (1 + reward / risk):.0f}"))

    def session_status(self, now_utc: datetime | None = None) -> list[tuple[str, bool, float]]:
        now_utc = now_utc or datetime.now(ZoneInfo("UTC"))
        out = []
        for s in self.cfg().get("sessions") or []:
            try:
                tz = ZoneInfo(s["tz"])
                local = now_utc.astimezone(tz)
                oh, om = map(int, s["open"].split(":"))
                ch, cm = map(int, s["close"].split(":"))
            except (KeyError, ValueError, Exception):
                continue
            o = datetime.combine(local.date(), dtime(oh, om), tz)
            c = datetime.combine(local.date(), dtime(ch, cm), tz)
            is_open = local.weekday() < 5 and o <= local < c
            if is_open:
                out.append((s["name"], True, (c - local).total_seconds()))
                continue
            nxt = o if local < o else o + timedelta(days=1)
            while nxt.weekday() >= 5:
                nxt += timedelta(days=1)
            out.append((s["name"], False, (nxt - local).total_seconds()))
        return out

    async def cmd_session(self, m: Message, args: str) -> None:
        rows = []
        for name, is_open, secs in self.session_status():
            h, mi = divmod(int(secs // 60), 60)
            rows.append(f"{name} {'🟢' if is_open else '⚪'} {h}h{mi:02d}m")
        self.eng.reply(m, " | ".join(rows) or self.t("session_none"))

    async def cmd_r(self, m: Message, args: str) -> None:
        self.eng.reply(m, self.t("r_now", r=fmt_r(self.eng.overlay.state["r"])))

    async def cmd_setr(self, m: Message, args: str) -> None:
        v = num(args.split()[0]) if args.split() else None
        if v is None:
            self.eng.reply(m, self.t("r_usage"))
            return
        self.eng.overlay.set(r=round(v, 2))
        self.eng.reply(m, self.t("r_now", r=fmt_r(v)))

    async def cmd_addr(self, m: Message, args: str) -> None:
        v = num(args.split()[0]) if args.split() else None
        if v is None:
            self.eng.reply(m, self.t("r_usage"))
            return
        self.eng.reply(m, self.t("r_now", r=fmt_r(self.eng.overlay.add_r(v))))

    async def cmd_resetr(self, m: Message, args: str) -> None:
        self.eng.overlay.set(r=0.0)
        self.eng.reply(m, self.t("r_now", r=fmt_r(0.0)))

    async def cmd_banner(self, m: Message, args: str) -> None:
        if not args.strip():
            self.eng.reply(m, self.t("banner_usage"))
            return
        self.eng.overlay.set(banner_label=clip(args, 40))
        self.eng.reply(m, self.t("banner_ok"))

    async def cmd_disc(self, m: Message, args: str) -> None:
        self.eng.say(str(self.cfg().get("disclaimer") or self.t("disclaimer")), 1)

    async def on_tick(self, now: float) -> None:
        path = str(self.cfg().get("r_file") or "").strip()
        if not path or now - self._rfile_last < 5:
            return
        self._rfile_last = now
        p = Path(path)
        try:
            mt = p.stat().st_mtime
            if mt == self._rfile_mtime:
                return
            v = num(p.read_text(encoding="utf-8", errors="ignore").strip().splitlines()[0])
        except (OSError, IndexError):
            return
        self._rfile_mtime = mt
        if v is not None:
            self.eng.overlay.set(r=round(v, 2))
