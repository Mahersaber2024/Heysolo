# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/quotes.py
from ..models import Message, clip
from .base import Module


class Quotes(Module):
    name = "quotes"

    def register(self) -> None:
        self.eng.register("quote", self.cmd_quote, self.name, aliases=("نقل",), user_cd=20, global_cd=6)
        self.eng.register("addquote", self.cmd_add, self.name, level="mod", user_cd=0, global_cd=0)
        self.eng.register("delquote", self.cmd_del, self.name, level="mod", user_cd=0, global_cd=0)

    async def cmd_quote(self, m: Message, args: str) -> None:
        q = self.eng.store.quote(int(args) if args.strip().isdigit() else None)
        if not q:
            self.eng.reply(m, self.t("quote_none"))
            return
        self.eng.say(f"#{q['id']} “{q['text']}”", 1)

    async def cmd_add(self, m: Message, args: str) -> None:
        if not args.strip():
            self.eng.reply(m, self.t("quote_usage"))
            return
        qid = self.eng.store.add_quote(clip(args, 160), m.name)
        self.eng.reply(m, self.t("quote_added", n=qid))

    async def cmd_del(self, m: Message, args: str) -> None:
        ok = args.strip().isdigit() and self.eng.store.del_quote(int(args))
        self.eng.reply(m, self.t("quote_deleted" if ok else "quote_none"))
