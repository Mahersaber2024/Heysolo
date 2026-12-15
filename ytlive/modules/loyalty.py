# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/loyalty.py
import random

from ..models import Message
from ..quota import pt_day
from .base import Module


class Loyalty(Module):
    name = "loyalty"

    def __init__(self, eng):
        super().__init__(eng)
        self.last_award: dict = {}

    def register(self) -> None:
        e = self.eng
        e.register("points", self.cmd_points, self.name, aliases=("xp", "امتیاز"), user_cd=10, global_cd=2)
        e.register("top", self.cmd_top, self.name, aliases=("لیدربورد", "برترین"), user_cd=30, global_cd=10)
        e.register("rank", self.cmd_rank, self.name, aliases=("رتبه",), user_cd=15, global_cd=2)
        e.register("give", self.cmd_give, self.name, aliases=("بده",), user_cd=10, global_cd=1)
        e.register("daily", self.cmd_daily, self.name, aliases=("روزانه",), user_cd=5, global_cd=1)
        e.register("addpoints", self.cmd_addpoints, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("gamble", self.cmd_gamble, self.name, aliases=("شرط",), user_cd=20, global_cd=2)
        e.register("watchtime", self.cmd_watch, self.name, aliases=("زمان",), user_cd=20, global_cd=2)

    def cur(self) -> str:
        return str(self.cfg().get("currency") or "XP")

    def mult(self, m_member: bool) -> float:
        return float(self.cfg().get("member_multiplier", 1.0)) if m_member else 1.0

    async def on_message(self, m: Message) -> bool:
        cfg = self.cfg()
        if not m.channel_id or not m.text:
            return False
        now = self.eng.clock()
        if now - self.last_award.get(m.channel_id, 0) >= float(cfg.get("message_cooldown", 30)):
            self.last_award[m.channel_id] = now
            self.eng.store.add_points(m.channel_id, float(cfg.get("per_message", 1)) * self.mult(m.is_member))
        return False

    async def on_minute(self, now: float) -> None:
        if not self.enabled():
            return
        cfg = self.cfg()
        win = float(cfg.get("active_window_min", 10)) * 60
        for cid, ts in list(self.eng.seen_names.items()):
            if now - ts <= win:
                u = self.eng.store.user(cid)
                if not u:
                    continue
                self.eng.store.add_minutes(cid, 1)
                self.eng.store.add_points(cid, float(cfg.get("per_minute", 1)))
            elif now - ts > win * 6:
                self.eng.seen_names.pop(cid, None)

    def _target(self, args: str, m: Message) -> dict:
        word = args.split()[0] if args.split() else ""
        if not word:
            return self.eng.store.user(m.channel_id)
        return self.eng.store.find_user(word)

    async def cmd_points(self, m: Message, args: str) -> None:
        u = self._target(args, m)
        if not u:
            self.eng.reply(m, self.t("user_not_found"))
            return
        self.eng.reply(m, self.t("points", user=u["name"], p=int(u["points"]), cur=self.cur(), rank=self.eng.store.rank(u["channel_id"])))

    async def cmd_rank(self, m: Message, args: str) -> None:
        await self.cmd_points(m, args)

    async def cmd_top(self, m: Message, args: str) -> None:
        rows = self.eng.store.top(5)
        txt = " | ".join(f"{i}. {r['name']} {int(r['points'])}" for i, r in enumerate(rows, 1))
        self.eng.say(self.t("top", rows=txt or "-"), 1)

    async def cmd_watch(self, m: Message, args: str) -> None:
        u = self._target(args, m)
        if not u:
            self.eng.reply(m, self.t("user_not_found"))
            return
        h, mi = divmod(int(u["minutes"]), 60)
        self.eng.reply(m, self.t("watchtime", user=u["name"], h=h, m=mi))

    async def cmd_give(self, m: Message, args: str) -> None:
        parts = args.split()
        if len(parts) < 2 or not parts[1].isdigit():
            self.eng.reply(m, self.t("give_usage"))
            return
        target, amount = self.eng.store.find_user(parts[0]), int(parts[1])
        me = self.eng.store.user(m.channel_id)
        if not target or target["channel_id"] == m.channel_id:
            self.eng.reply(m, self.t("user_not_found"))
            return
        if amount <= 0 or me.get("points", 0) < amount:
            self.eng.reply(m, self.t("not_enough", cur=self.cur()))
            return
        self.eng.store.add_points(m.channel_id, -amount)
        self.eng.store.add_points(target["channel_id"], amount)
        self.eng.reply(m, self.t("gave", n=amount, cur=self.cur(), user=target["name"]))

    async def cmd_daily(self, m: Message, args: str) -> None:
        u = self.eng.store.user(m.channel_id)
        today = pt_day(self.eng.clock())
        if u.get("last_daily") == today:
            self.eng.reply(m, self.t("daily_done"))
            return
        bonus = int(float(self.cfg().get("daily_bonus", 25)) * self.mult(m.is_member))
        self.eng.store.set_user(m.channel_id, last_daily=today)
        total = self.eng.store.add_points(m.channel_id, bonus)
        self.eng.reply(m, self.t("daily", n=bonus, cur=self.cur(), total=int(total)))

    async def cmd_addpoints(self, m: Message, args: str) -> None:
        parts = args.split()
        if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
            self.eng.reply(m, self.t("give_usage"))
            return
        u = self.eng.store.find_user(parts[0])
        if not u:
            self.eng.reply(m, self.t("user_not_found"))
            return
        total = self.eng.store.add_points(u["channel_id"], int(parts[1]))
        self.eng.reply(m, f"{u['name']}: {int(total)} {self.cur()}")

    async def cmd_gamble(self, m: Message, args: str) -> None:
        if not self.eng.mcfg("games").get("enabled", True):
            return
        me = self.eng.store.user(m.channel_id)
        a = args.strip().lower()
        amount = int(me.get("points", 0)) if a == "all" else int(a) if a.isdigit() else 0
        cost_min = int(self.eng.mcfg("games").get("cost_gamble", 10))
        if amount < cost_min:
            self.eng.reply(m, self.t("gamble_usage", n=cost_min))
            return
        if me.get("points", 0) < amount:
            self.eng.reply(m, self.t("not_enough", cur=self.cur()))
            return
        if random.random() < 0.45:
            total = self.eng.store.add_points(m.channel_id, amount)
            self.eng.reply(m, self.t("gamble_win", n=amount, total=int(total)))
        else:
            total = self.eng.store.add_points(m.channel_id, -amount)
            self.eng.reply(m, self.t("gamble_lose", n=amount, total=int(total)))
