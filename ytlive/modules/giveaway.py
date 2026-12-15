# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/giveaway.py
import secrets

from ..models import Message, norm
from .base import Module


class Giveaway(Module):
    name = "giveaway"

    def __init__(self, eng):
        super().__init__(eng)
        self.g: dict | None = None

    def register(self) -> None:
        self.eng.register("giveaway", self.cmd_give, self.name, level="mod", user_cd=0, global_cd=0, aliases=("قرعه",))
        self.eng.register("join", self.cmd_join, self.name, aliases=("شرکت",), user_cd=1, global_cd=0)

    def _eligible(self, m: Message) -> str:
        cfg = self.cfg()
        if cfg.get("members_only") and not m.is_member:
            return "giveaway_members"
        need = int(cfg.get("min_points", 0))
        if need and self.eng.store.user(m.channel_id).get("points", 0) < need:
            return "giveaway_points"
        return ""

    def _enter(self, m: Message) -> str:
        g = self.g
        if not g or not g["open"]:
            return ""
        bad = self._eligible(m)
        if bad:
            return bad
        if m.channel_id in g["entries"]:
            return "giveaway_in"
        g["entries"][m.channel_id] = m.name
        return "ok"

    async def cmd_join(self, m: Message, args: str) -> None:
        res = self._enter(m)
        if res and res != "ok":
            self.eng.reply(m, self.t(res, n=int(self.cfg().get("min_points", 0))))
        elif not res:
            self.eng.reply(m, self.t("giveaway_none"))

    async def on_message(self, m: Message) -> bool:
        g = self.g
        if g and g["open"] and g["keyword"] and norm(m.text) == g["keyword"]:
            self._enter(m)
            return True
        return False

    async def cmd_give(self, m: Message, args: str) -> None:
        sub, _, rest = args.strip().partition(" ")
        sub = sub.lower()
        if sub == "start":
            kw = norm(rest) if rest.strip() else ""
            self.g = {"entries": {}, "open": True, "keyword": kw}
            how = f"!join" + (f" / {kw}" if kw else "")
            self.eng.say(self.t("giveaway_start", how=how), 0)
        elif sub == "count":
            self.eng.reply(m, self.t("giveaway_count", n=len(self.g["entries"]) if self.g else 0))
        elif sub == "stop":
            if self.g:
                self.g["open"] = False
            self.eng.say(self.t("giveaway_closed", n=len(self.g["entries"]) if self.g else 0), 0)
        elif sub == "draw":
            if not self.g or not self.g["entries"]:
                self.eng.reply(m, self.t("giveaway_empty"))
                return
            self.g["open"] = False
            n = int(rest) if rest.strip().isdigit() else 1
            pool = dict(self.g["entries"])
            winners = []
            for _ in range(min(n, 5, len(pool))):
                cid = secrets.choice(list(pool))
                winners.append(pool.pop(cid))
                self.g["entries"].pop(cid, None)
            self.eng.say(self.t("giveaway_win", users=" ".join("@" + w for w in winners)), 0)
            self.eng.overlay.push_alert("🎁 " + self.t("giveaway_title"), " ".join(winners), 10000)
        else:
            self.eng.reply(m, self.t("giveaway_usage"))
