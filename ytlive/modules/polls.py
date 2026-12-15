# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/polls.py
from ..models import Message, clip
from .base import Module


class Polls(Module):
    name = "polls"

    def __init__(self, eng):
        super().__init__(eng)
        self.poll: dict | None = None

    def register(self) -> None:
        self.eng.register("poll", self.cmd_poll, self.name, level="mod", user_cd=0, global_cd=0)
        self.eng.register("pollend", self.cmd_end, self.name, level="mod", user_cd=0, global_cd=0)
        self.eng.register("vote", self.cmd_vote, self.name, aliases=("رای",), user_cd=2, global_cd=0)

    def _sync(self) -> None:
        p = self.poll
        if not p:
            self.eng.overlay.set(poll=None)
            return
        self.eng.overlay.set(poll={"question": p["q"], "options": p["opts"], "votes": p["votes"], "open": p["open"]})

    async def cmd_poll(self, m: Message, args: str) -> None:
        args = args.strip()
        secs = 0
        head, _, rest = args.partition(" ")
        if head.isdigit() and "|" in rest:
            secs, args = int(head), rest
        parts = [p.strip() for p in args.split("|") if p.strip()]
        if len(parts) < 3 or len(parts) > 7:
            self.eng.reply(m, self.t("poll_usage"))
            return
        self.poll = {"q": clip(parts[0], 120), "opts": [clip(x, 40) for x in parts[1:]], "votes": [0] * (len(parts) - 1),
                     "voters": set(), "open": True, "until": self.eng.clock() + secs if secs else 0}
        self._sync()
        opts = " ".join(f"{i}) {o}" for i, o in enumerate(self.poll["opts"], 1))
        self.eng.say(self.t("poll_start", q=self.poll["q"], opts=opts), 0)

    def _results(self) -> str:
        p = self.poll
        total = sum(p["votes"]) or 1
        return " | ".join(f"{o} {v} ({round(v * 100 / total)}%)" for o, v in zip(p["opts"], p["votes"]))

    async def cmd_end(self, m: Message, args: str) -> None:
        if not self.poll or not self.poll["open"]:
            self.eng.reply(m, self.t("poll_none"))
            return
        self._close()

    def _close(self) -> None:
        p = self.poll
        p["open"] = False
        self._sync()
        self.eng.say(self.t("poll_result", q=p["q"], r=self._results()), 0)

    async def cmd_vote(self, m: Message, args: str) -> None:
        await self._cast(m, args.strip())

    async def _cast(self, m: Message, text: str) -> bool:
        p = self.poll
        if not p or not p["open"] or not text.isdigit():
            return False
        i = int(text)
        if not 1 <= i <= len(p["opts"]) or m.channel_id in p["voters"]:
            return False
        p["voters"].add(m.channel_id)
        p["votes"][i - 1] += 1
        self._sync()
        return True

    async def on_message(self, m: Message) -> bool:
        if self.poll and self.poll["open"]:
            return await self._cast(m, m.text.strip())
        return False

    async def on_tick(self, now: float) -> None:
        p = self.poll
        if p and p["open"] and p["until"] and now >= p["until"]:
            self._close()
