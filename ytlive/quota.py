# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/quota.py
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")

COSTS = {
    "messages.list": 5,
    "messages.insert": 20,
    "messages.delete": 20,
    "bans.insert": 200,
    "broadcasts.list": 1,
    "videos.list": 1,
    "channels.list": 1,
}


def pt_day(now: float | None = None) -> str:
    return datetime.fromtimestamp(now or time.time(), PT).strftime("%Y-%m-%d")


def seconds_to_reset(now: float | None = None) -> float:
    cur = datetime.fromtimestamp(now or time.time(), PT)
    nxt = cur.replace(hour=0, minute=0, second=0, microsecond=0)
    nxt = nxt + timedelta(days=1)
    return max(1.0, (nxt - cur).total_seconds())


class Quota:
    def __init__(self, store, get_cfg):
        self.store = store
        self.get_cfg = get_cfg
        self._state = {"day": pt_day(), "poll": 0, "write": 0, "other": 0, "exhausted": False}
        saved = store.kv_get("quota") if store else None
        if isinstance(saved, dict) and saved.get("day") == self._state["day"]:
            self._state.update(saved)

    def _roll(self) -> None:
        today = pt_day()
        if self._state["day"] != today:
            self._state = {"day": today, "poll": 0, "write": 0, "other": 0, "exhausted": False}
            self._save()

    def _save(self) -> None:
        if self.store:
            self.store.kv_set("quota", self._state)

    @property
    def cfg(self) -> dict:
        return self.get_cfg().get("quota") or {}

    @property
    def daily(self) -> int:
        return int(self.cfg.get("daily") or 10000)

    def spend(self, cost: int, kind: str = "other") -> None:
        self._roll()
        if kind not in ("poll", "write"):
            kind = "other"
        self._state[kind] += int(cost)
        self._save()

    def used(self) -> int:
        self._roll()
        return int(self._state["poll"] + self._state["write"] + self._state["other"])

    def remaining(self) -> int:
        return max(0, self.daily - self.used())

    def exhausted(self) -> bool:
        self._roll()
        return bool(self._state["exhausted"]) or self.remaining() <= 0

    def mark_exhausted(self) -> None:
        self._roll()
        self._state["exhausted"] = True
        self._save()

    def can_write(self, cost: int) -> bool:
        self._roll()
        if self.exhausted():
            return False
        poll_cap = self.daily * float(self.cfg.get("poll_share") or 0.6)
        reserve = max(0.0, poll_cap - self._state["poll"])
        return self.remaining() - reserve >= cost or self.remaining() >= cost + 400

    def poll_interval(self, stream_elapsed: float, server_hint: float = 0.0, quiet: bool = False) -> float:
        self._roll()
        cfg = self.cfg
        lo, hi = float(cfg.get("min_poll") or 5), float(cfg.get("max_poll") or 25)
        budget = self.daily * float(cfg.get("poll_share") or 0.6) - self._state["poll"]
        left_secs = max(900.0, float(cfg.get("stream_hours") or 3) * 3600 - stream_elapsed)
        polls = max(1.0, budget / COSTS["messages.list"])
        want = left_secs / polls
        if quiet:
            want = max(want, lo * 1.6)
        return min(hi, max(lo, want, server_hint))

    def snapshot(self) -> dict:
        self._roll()
        return {"day": self._state["day"], "poll": self._state["poll"], "write": self._state["write"], "other": self._state["other"],
                "used": self.used(), "daily": self.daily, "remaining": self.remaining(), "exhausted": self.exhausted(),
                "reset_in": seconds_to_reset()}
