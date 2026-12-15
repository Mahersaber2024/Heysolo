# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/faq.py
from ..models import Message, norm
from .base import Module


class Faq(Module):
    name = "faq"

    def __init__(self, eng):
        super().__init__(eng)
        self.last: dict = {}

    async def on_message(self, m: Message) -> bool:
        cfg = self.cfg()
        body = norm(m.text)
        if len(body) < 3 or m.kind != "textMessageEvent":
            return False
        now = self.eng.clock()
        for i, item in enumerate(cfg.get("items") or []):
            keys = [norm(k) for k in item.get("keys") or [] if str(k).strip()]
            if keys and any(k in body for k in keys) and now - self.last.get(i, 0) >= float(cfg.get("cooldown", 90)):
                self.last[i] = now
                self.eng.reply(m, str(item.get("answer") or ""), 2)
                return True
        return False
