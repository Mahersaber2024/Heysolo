# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/commands.py
import random
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from ..models import LEVELS, LEVEL_NAMES, Message, clip, fmt_duration
from .base import Module

VAR = re.compile(r"\{(\w+)(?::([^}]*))?\}")


class Commands(Module):
    name = "commands"

    def register(self) -> None:
        e = self.eng
        e.register("help", self.cmd_help, self.name, aliases=("commands", "راهنما", "دستورات"), user_cd=20, global_cd=8)
        e.register("uptime", self.cmd_uptime, self.name, aliases=("آپتایم",), user_cd=20)
        e.register("time", self.cmd_time, self.name, aliases=("ساعت",), user_cd=20)
        e.register("bot", self.cmd_bot, self.name, aliases=("ربات",), user_cd=30)
        e.register("addcmd", self.cmd_add, self.name, level="mod", user_cd=0, global_cd=0, usage="!addcmd name text")
        e.register("editcmd", self.cmd_add, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("delcmd", self.cmd_del, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("cmds", self.cmd_list, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("ticker", self.cmd_ticker, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("goal", self.cmd_goal, self.name, level="mod", user_cd=0, global_cd=0)
        e.register("say", self.cmd_say, self.name, level="owner", user_cd=0, global_cd=0)

    def public_names(self) -> list[str]:
        names = []
        for n, c in self.eng.commands.items():
            mod = self.eng.modules.get(c.module)
            if c.level == 0 and mod and mod.enabled() and n not in ("help",):
                names.append(n)
        for n, c in self.eng.custom_commands().items():
            if int(c.get("level", 0)) == 0:
                names.append(n)
        return sorted(set(names))

    async def cmd_help(self, m: Message, args: str) -> None:
        p = self.eng.prefix
        names = [f"{p}{n}" for n in self.public_names() if n.isascii()]
        self.eng.reply(m, " ".join(names)[:170] or self.t("help_empty"))

    async def cmd_uptime(self, m: Message, args: str) -> None:
        self.eng.reply(m, self.t("uptime", t=fmt_duration(self.eng.uptime)))

    async def cmd_time(self, m: Message, args: str) -> None:
        tz = args.strip() or "UTC"
        try:
            now = datetime.now(ZoneInfo(tz))
        except Exception:
            now = datetime.now(ZoneInfo("UTC"))
            tz = "UTC"
        self.eng.reply(m, f"{now:%H:%M} ({tz})")

    async def cmd_bot(self, m: Message, args: str) -> None:
        self.eng.reply(m, self.t("about", bot=self.eng.bot_name))

    def render(self, text: str, m: Message, args: str) -> str:
        eng = self.eng
        user = eng.store.user(m.channel_id) if m.channel_id else {}

        def sub(match):
            key, arg = match.group(1).lower(), match.group(2)
            if key == "user":
                return m.name
            if key == "touser":
                return args.split()[0].lstrip("@") if args.split() else m.name
            if key == "args":
                return args
            if key == "points":
                return str(int(user.get("points", 0)))
            if key == "uptime":
                return fmt_duration(eng.uptime)
            if key == "viewers":
                return str(eng.viewers)
            if key == "r":
                return f"{eng.overlay.state['r']:+.2f}R"
            if key == "bot":
                return eng.bot_name
            if key == "time":
                return datetime.now(ZoneInfo("UTC")).strftime("%H:%M UTC")
            if key == "random" and arg:
                return random.choice([x.strip() for x in arg.split("|") if x.strip()] or [""])
            if key == "count":
                return str(eng.store.commands().get(self._cur, {}).get("uses", 0) + 1)
            return match.group(0)
        self._cur = getattr(self, "_cur", "")
        return VAR.sub(sub, text)

    async def run_custom(self, m: Message, name: str, args: str) -> None:
        if not self.enabled():
            return
        cmds = self.eng.custom_commands()
        row = cmds.get(name)
        if not row:
            for r in cmds.values():
                if name in (r.get("aliases") or []):
                    row = r
                    break
        if not row:
            return
        key = "custom:" + row["name"]
        if not self.eng.can_use(m, key, int(row.get("level", 0)), float(row.get("cooldown", 10)), float(self.cfg().get("global_cooldown", 3))):
            return
        self._cur = row["name"]
        self.eng.store.bump_command(row["name"])
        self.eng.say(self.render(row["text"], m, args), 1)

    async def cmd_add(self, m: Message, args: str) -> None:
        name, _, text = args.partition(" ")
        name = name.lstrip(self.eng.prefix).lower().strip()
        text = text.strip()
        if not name or not text or not re.fullmatch(r"[\w\u0600-\u06FF]{1,24}", name) or name in self.eng.commands:
            self.eng.reply(m, self.t("cmd_usage"))
            return
        old = self.eng.store.commands().get(name, {})
        self.eng.store.set_command(name, text, int(old.get("level", 0)), int(old.get("cooldown", 10)), old.get("aliases") or [])
        self.eng.reply(m, self.t("cmd_saved", name=name))

    async def cmd_del(self, m: Message, args: str) -> None:
        name = args.split()[0].lstrip(self.eng.prefix).lower() if args.split() else ""
        ok = self.eng.store.del_command(name) if name else False
        self.eng.reply(m, self.t("cmd_deleted" if ok else "cmd_missing", name=name))

    async def cmd_list(self, m: Message, args: str) -> None:
        rows = [f"{n}({LEVEL_NAMES.get(int(c.get('level', 0)), '')[:1]})" for n, c in sorted(self.eng.custom_commands().items())]
        self.eng.reply(m, (" ".join(rows) or self.t("cmd_none"))[:170])

    async def cmd_ticker(self, m: Message, args: str) -> None:
        sub, _, rest = args.partition(" ")
        items = list(self.eng.overlay.state["ticker"])
        if sub == "add" and rest.strip():
            items.append(clip(rest, 160))
        elif sub == "clear":
            items = []
        elif sub == "del" and rest.strip().isdigit() and 0 < int(rest) <= len(items):
            items.pop(int(rest) - 1)
        elif sub == "set" and rest.strip():
            items = [clip(rest, 160)]
        else:
            self.eng.reply(m, self.t("ticker_usage"))
            return
        self.eng.overlay.set(ticker=items)
        self.eng.reply(m, self.t("ticker_ok", n=len(items)))

    async def cmd_goal(self, m: Message, args: str) -> None:
        g = dict(self.eng.overlay.state["goal"])
        a = args.strip()
        if a.startswith(("+", "-")) and re.fullmatch(r"[+-]\d+", a):
            g["current"] = max(0, int(g.get("current", 0)) + int(a))
        elif "|" in a:
            title, _, target = a.partition("|")
            if not target.strip().isdigit():
                self.eng.reply(m, self.t("goal_usage"))
                return
            g = {"title": title.strip(), "current": 0, "target": int(target)}
        elif a.isdigit():
            g["current"] = int(a)
        else:
            self.eng.reply(m, self.t("goal_usage"))
            return
        self.eng.overlay.set(goal=g)
        self.eng.reply(m, f"{g['title']}: {g['current']}/{g['target']}")

    async def cmd_say(self, m: Message, args: str) -> None:
        if args.strip():
            self.eng.say(args.strip(), 0)
