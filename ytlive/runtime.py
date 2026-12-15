# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/runtime.py
import logging

from . import config
from .engine import Engine

log = logging.getLogger("ytlive.runtime")
_ENGINE: Engine | None = None
_NOTIFY = None


async def _proxy(text: str) -> None:
    if _NOTIFY:
        await _NOTIFY(text)


def set_notify(fn) -> None:
    global _NOTIFY
    _NOTIFY = fn


def get_engine() -> Engine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = Engine(notify=_proxy)
    return _ENGINE


async def autostart() -> None:
    cfg = config.load()
    if cfg.get("enabled") and (cfg.get("oauth") or {}).get("refresh_token"):
        await get_engine().start()
        log.info("YouTube live bot started")


async def shutdown() -> None:
    if _ENGINE is not None:
        await _ENGINE.stop()
