# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/base.py
from ..models import Message


class Module:
    name = ""

    def __init__(self, eng):
        self.eng = eng

    def cfg(self) -> dict:
        return self.eng.mcfg(self.name)

    def enabled(self) -> bool:
        return bool(self.cfg().get("enabled", True))

    def t(self, key: str, **kw) -> str:
        return self.eng.t(key, **kw)

    def register(self) -> None:
        return None

    async def on_message(self, m: Message) -> bool:
        return False

    async def on_event(self, m: Message) -> None:
        return None

    async def on_tick(self, now: float) -> None:
        return None

    async def on_minute(self, now: float) -> None:
        return None

    async def on_stream_start(self) -> None:
        return None

    async def on_stream_end(self, live, sid: int) -> None:
        return None
