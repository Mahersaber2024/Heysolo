# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/timers.py
import logging

from ai import client as ai_client
from ai import motivation

from .. import config
from ..models import fmt_duration
from ..overlay import fmt_r
from .base import Module

log = logging.getLogger("ytlive.timers")


class Timers(Module):
    name = "timers"

    def __init__(self, eng):
        super().__init__(eng)
        self.idx = 0
        self.last = 0.0
        self.lines_at_last = 0
        self.busy = False

    async def on_stream_start(self) -> None:
        self.last = self.eng.clock()
        self.lines_at_last = self.eng.chat_lines
        self.idx = 0

    def render(self, text: str) -> str:
        e = self.eng
        return (text.replace("{bot}", e.bot_name).replace("{viewers}", str(e.viewers)).replace("{uptime}", fmt_duration(e.uptime))
                .replace("{r}", fmt_r(e.overlay.state["r"])))

    async def on_tick(self, now: float) -> None:
        cfg = self.cfg()
        if not self.enabled() or self.busy or not self.eng.live:
            return
        if now - self.last < float(cfg.get("interval_min", 11)) * 60:
            return
        if self.eng.chat_lines - self.lines_at_last < int(cfg.get("min_chat_lines", 4)):
            return
        items = [i for i in cfg.get("items") or [] if i.get("on", True) and str(i.get("text", "")).strip()]
        if not items:
            return
        self.busy = True
        try:
            item = items[self.idx % len(items)] if cfg.get("rotate", True) else items[0]
            self.idx += 1
            text = str(item["text"]).strip()
            if text == "motivation":
                ai = config.ai_cfg(self.eng.cfg())
                if not ai_client.configured(ai):
                    self.last = now
                    return
                text, err = await motivation.make(ai, self.eng.cfg().get("language", "fa"))
                if not text:
                    log.warning("timer motivation failed: %s", err)
                    self.last = now
                    return
            else:
                text = self.render(text)
            self.last = now
            self.lines_at_last = self.eng.chat_lines
            self.eng.say(text, 2)
        finally:
            self.busy = False
