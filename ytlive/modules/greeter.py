# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/greeter.py
from ..models import Message
from .base import Module


class Greeter(Module):
    name = "greeter"

    async def on_message(self, m: Message) -> bool:
        cfg = self.cfg()
        if not m.channel_id or m.kind != "textMessageEvent" or m.backlog:
            return False
        if cfg.get("members_only") and not m.is_member:
            return False
        user = m.extra.get("user") or {}
        now = self.eng.clock()
        first = bool(m.extra.get("first"))
        text = str(cfg.get("first") if first else cfg.get("returning") or "")
        if not text:
            return False
        gap = float(cfg.get("cooldown_min", 600)) * 60
        if not first and now - float(user.get("last_greet") or 0) < gap:
            return False
        self.eng.store.set_user(m.channel_id, last_greet=now)
        self.eng.say(text.replace("{user}", m.name).replace("{bot}", self.eng.bot_name), 2)
        return False
