# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/engine.py
import asyncio
import logging
import re
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import api as yt_api
from . import config, texts
from .models import LEVELS, Message, clip, fmt_duration, norm, parse_item
from .overlay import Overlay
from .quota import Quota, seconds_to_reset
from .store import Store

log = logging.getLogger("ytlive.engine")


@dataclass
class Command:
    name: str
    handler: object
    module: str
    level: int = 0
    user_cd: float = 8.0
    global_cd: float = 3.0
    aliases: tuple = ()
    usage: str = ""


@dataclass
class Live:
    video_id: str = ""
    chat_id: str = ""
    title: str = ""
    channel_id: str = ""
    channel_title: str = ""
    started: float = 0.0


class Engine:
    def __init__(self, store: Store | None = None, client=None, notify=None, clock=time.time, sleep=asyncio.sleep):
        self.store = store or Store()
        self._cfg = None
        self._cfg_at = 0.0
        self.clock = clock
        self.sleep = sleep
        self.quota = Quota(self.store, self.cfg)
        self.api = client or yt_api.YouTube(self.cfg, self.quota)
        self.notify_hook = notify
        self.overlay = Overlay(self.cfg)
        self.commands: dict[str, Command] = {}
        self.aliases: dict[str, str] = {}
        self.modules: dict[str, object] = {}
        self.live: Live | None = None
        self.stream_id = 0
        self.status = "stopped"
        self.last_error = ""
        self.viewers = 0
        self.peak = 0
        self.page_token = ""
        self.first_page = True
        self.buffer: deque = deque(maxlen=80)
        self.chat_lines = 0
        self.sendq: deque = deque()
        self.sent_ids: deque = deque(maxlen=300)
        self.sent_texts: deque = deque(maxlen=60)
        self.send_times: deque = deque(maxlen=2000)
        self.cd_user: dict = {}
        self.cd_global: dict = {}
        self.counters = {"msgs": 0, "sent": 0, "actions": 0, "ai": 0}
        self.seen_names: dict[str, float] = {}
        self._stop = asyncio.Event()
        self._tasks: list = []
        self._runner = None
        self._notified: set = set()
        self._last_viewers = 0.0
        self._last_minute = 0.0
        self._last_prune = 0.0
        self._build_modules()

    def cfg(self) -> dict:
        now = time.time()
        if self._cfg is None or now - self._cfg_at > 2.0:
            self._cfg = config.load()
            self._cfg_at = now
        return self._cfg

    def invalidate(self) -> None:
        self._cfg = None

    def mcfg(self, name: str) -> dict:
        return config.mod(self.cfg(), name)

    def t(self, key: str, **kw) -> str:
        return texts.t(self.cfg().get("language", "fa"), key, **kw)

    def _build_modules(self) -> None:
        from .modules import ALL
        for cls in ALL:
            mod = cls(self)
            self.modules[mod.name] = mod
            mod.register()

    def register(self, name: str, handler, module: str, level: str | int = 0, user_cd: float = 8.0, global_cd: float = 3.0,
                 aliases: tuple = (), usage: str = "") -> None:
        lv = LEVELS.get(level, 0) if isinstance(level, str) else int(level)
        cmd = Command(name, handler, module, lv, user_cd, global_cd, tuple(aliases), usage)
        self.commands[name] = cmd
        for a in aliases:
            self.aliases[a] = name

    @property
    def prefix(self) -> str:
        return str(self.cfg().get("prefix") or "!")

    @property
    def bot_name(self) -> str:
        return str(self.cfg().get("bot_name") or "Solo")

    @property
    def uptime(self) -> float:
        if not self.live or not self.live.started:
            return 0.0
        return max(0.0, self.clock() - self.live.started)

    def level_of(self, m: Message) -> int:
        owners = {str(x) for x in self.cfg().get("owner_ids") or []}
        if m.is_owner or m.channel_id in owners or (self.live and m.channel_id and m.channel_id == self.live.channel_id):
            return LEVELS["owner"]
        if m.is_mod:
            return LEVELS["mod"]
        if m.is_member:
            return LEVELS["member"]
        return LEVELS["everyone"]

    def is_own(self, m: Message) -> bool:
        if m.id and m.id in self.sent_ids:
            return True
        me = (self.cfg().get("oauth") or {}).get("channel_id")
        if me and m.channel_id == me:
            body = norm(m.text)
            now = self.clock()
            return any(body == b and now - ts < 180 for b, ts in self.sent_texts)
        return False

    async def notify(self, text: str, key: str = "") -> None:
        if not self.cfg().get("notify", {}).get("telegram", True) or not self.notify_hook:
            return
        if key:
            if key in self._notified:
                return
            self._notified.add(key)
        try:
            await self.notify_hook(text)
        except Exception as e:
            log.warning("notify failed: %s", e)

    def say(self, text: str, priority: int = 1) -> None:
        text = str(text or "").strip()
        if not text:
            return
        limit = int(self.cfg().get("max_msg_len") or 190)
        parts = []
        while text and len(parts) < 3:
            if len(text) <= limit:
                parts.append(text)
                break
            cut = text.rfind(" ", 0, limit)
            cut = cut if cut > limit * 0.5 else limit
            parts.append(text[:cut].rstrip())
            text = text[cut:].lstrip()
        for p in parts:
            if priority == 0:
                self.sendq.appendleft((priority, p))
            else:
                if len(self.sendq) >= 25:
                    return
                self.sendq.append((priority, p))

    def reply(self, m: Message, text: str, priority: int = 1) -> None:
        self.say(f"{m.mention} {text}", priority)

    def hourly_sent(self) -> int:
        cut = self.clock() - 3600
        return sum(1 for t in self.send_times if t > cut)

    async def _sender(self) -> None:
        while not self._stop.is_set():
            await self.sleep(0.4)
            if not self.sendq or not self.live:
                continue
            cfg = self.cfg()
            cap = int(cfg.get("write_budget_per_hour") or 120)
            if self.hourly_sent() >= cap or not self.quota.can_write(20):
                continue
            prio, text = self.sendq.popleft()
            try:
                mid = await self.api.send(self.live.chat_id, text)
            except yt_api.ChatEnded:
                self.sendq.clear()
                continue
            except yt_api.QuotaExceeded:
                self.sendq.clear()
                continue
            except yt_api.APIError as e:
                log.warning("send failed: %s", e)
                self.last_error = str(e)
                await self.sleep(3)
                continue
            now = self.clock()
            if mid:
                self.sent_ids.append(mid)
            self.sent_texts.append((norm(text), now))
            self.send_times.append(now)
            self.counters["sent"] += 1
            self.overlay.push_chat(mid or f"b{now}", self.bot_name, text, "bot")
            await self.sleep(float(cfg.get("send_gap") or 1.6))

    async def start(self) -> None:
        if self._runner and not self._runner.done():
            return
        self._stop = asyncio.Event()
        self._runner = asyncio.create_task(self._run(), name="ytlive-run")

    async def stop(self) -> None:
        self._stop.set()
        if self._runner:
            self._runner.cancel()
            try:
                await self._runner
            except (asyncio.CancelledError, Exception):
                pass
            self._runner = None
        for t in self._tasks:
            t.cancel()
        self._tasks.clear()
        await self.overlay.stop()
        await self.api.close()
        self.status = "stopped"

    @property
    def running(self) -> bool:
        return bool(self._runner and not self._runner.done())

    async def _run(self) -> None:
        self.status = "starting"
        await self.overlay.start()
        self._tasks = [asyncio.create_task(self._sender(), name="ytlive-send"), asyncio.create_task(self._ticker(), name="ytlive-tick")]
        backoff = 5.0
        try:
            while not self._stop.is_set():
                try:
                    if not await self._attach():
                        continue
                    backoff = 5.0
                    await self._poll_loop()
                except yt_api.AuthError as e:
                    self.status = "error"
                    self.last_error = f"auth: {e}"
                    await self.notify(self.t("n_auth_error", err=str(e)), key="auth")
                    await self.sleep(120)
                except yt_api.QuotaExceeded:
                    await self._quota_wait()
                except yt_api.ChatEnded:
                    await self._end_stream()
                except yt_api.APIError as e:
                    self.status = "error"
                    self.last_error = str(e)
                    log.warning("api error: %s", e)
                    await self.sleep(backoff)
                    backoff = min(90.0, backoff * 2)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    self.status = "error"
                    self.last_error = f"{type(e).__name__}: {e}"
                    log.exception("engine crashed in loop")
                    await self.sleep(backoff)
                    backoff = min(90.0, backoff * 2)
        finally:
            await self._end_stream(quiet=True)

    async def _quota_wait(self) -> None:
        self.status = "paused"
        self.last_error = "quota exhausted"
        await self.notify(self.t("n_quota", mins=int(seconds_to_reset() // 60)), key=f"quota-{self.quota.snapshot()['day']}")
        while self.quota.exhausted() and not self._stop.is_set():
            await self.sleep(min(600, seconds_to_reset()))

    async def _attach(self) -> bool:
        cfg = self.cfg()
        o = cfg.get("oauth") or {}
        if not o.get("refresh_token"):
            self.status = "error"
            self.last_error = "not authorized"
            await self.sleep(15)
            return False
        if self.quota.exhausted():
            await self._quota_wait()
            return False
        if not o.get("channel_id"):
            try:
                ch = await self.api.my_channel()
                config.update(lambda c: c["oauth"].update(channel_id=ch["id"], channel_title=ch["title"]))
                self.invalidate()
            except yt_api.AuthError:
                raise
            except yt_api.APIError as e:
                log.warning("channel lookup failed: %s", e)
        info = await self.api.find_live(str(cfg.get("video_id") or ""), bool(cfg.get("attach_upcoming", True)))
        if not info:
            self.status = "idle"
            self.live = None
            await self.sleep(60 if self.quota.remaining() > 1500 else 180)
            return False
        started = self._parse_time(info.get("started")) or self.clock()
        self.live = Live(info["video_id"], info["chat_id"], info.get("title", ""), info.get("channel_id", ""), info.get("channel_title", ""), started)
        self.stream_id = self.store.stream_begin(self.live.video_id, self.live.title)
        self.page_token = ""
        self.first_page = True
        self.status = "live"
        self.last_error = ""
        self.counters = {"msgs": 0, "sent": 0, "actions": 0, "ai": 0}
        self._last_minute = self.clock()
        for m in self.modules.values():
            await m.on_stream_start()
        if self.store.kv_get(f"hello-{self.stream_id}") is None:
            self.store.kv_set(f"hello-{self.stream_id}", True)
            hello = str(cfg.get("hello_text") or "")
            if hello:
                self.say(hello.replace("{bot}", self.bot_name), 1)
        if cfg.get("notify", {}).get("telegram", True):
            await self.notify(self.t("n_live", title=self.live.title or self.live.video_id), key=f"live-{self.stream_id}")
        return True

    @staticmethod
    def _parse_time(value) -> float:
        if not value:
            return 0.0
        try:
            return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
        except ValueError:
            return 0.0

    async def _poll_loop(self) -> None:
        quiet_since = self.clock()
        while not self._stop.is_set() and self.live:
            if self.quota.exhausted():
                raise yt_api.QuotaExceeded("quota exhausted")
            d = await self.api.list_messages(self.live.chat_id, self.page_token)
            self.page_token = d["next"] or self.page_token
            backlog = self.first_page and not self.cfg().get("answer_backlog", False)
            self.first_page = False
            got = 0
            for item in d["items"]:
                m = parse_item(item)
                m.backlog = backlog
                if m.kind == "chatEndedEvent":
                    raise yt_api.ChatEnded("chat ended", 403, "liveChatEnded")
                try:
                    await self.handle(m)
                except Exception:
                    log.exception("message handler failed")
                got += 1
            if got and not backlog:
                quiet_since = self.clock()
            quiet = self.clock() - quiet_since > 120
            wait = self.quota.poll_interval(self.uptime, d["interval"], quiet)
            await self.sleep(wait)

    async def _end_stream(self, quiet: bool = False) -> None:
        if not self.live:
            return
        live, sid = self.live, self.stream_id
        self.live = None
        self.status = "idle" if not quiet else "stopped"
        self.sendq.clear()
        self.store.stream_update(sid, ended=self.clock(), peak_viewers=self.peak, uniques=self.store.stream_uniques(sid))
        if not quiet:
            for m in self.modules.values():
                try:
                    await m.on_stream_end(live, sid)
                except Exception:
                    log.exception("on_stream_end failed")
        self.peak = 0
        self.viewers = 0
        await self.sleep(30 if not quiet else 0)

    async def _ticker(self) -> None:
        while not self._stop.is_set():
            await self.sleep(2.0)
            now = self.clock()
            try:
                if self.live:
                    if now - self._last_viewers >= 60 and self.quota.remaining() > 800:
                        self._last_viewers = now
                        try:
                            v = await self.api.viewers(self.live.video_id)
                        except yt_api.QuotaExceeded:
                            v = None
                        except yt_api.APIError:
                            v = None
                        if v is not None:
                            self.viewers = v
                            self.peak = max(self.peak, v)
                    if now - self._last_minute >= 60:
                        self._last_minute = now
                        for m in self.modules.values():
                            if m.enabled():
                                await m.on_minute(now)
                    for m in self.modules.values():
                        if m.enabled():
                            await m.on_tick(now)
                if now - self._last_prune > 6 * 3600:
                    self._last_prune = now
                    self.store.prune()
                self.overlay.set(viewers=self.viewers, uptime=fmt_duration(self.uptime), msgs=self.counters["msgs"], chatters=len(self.seen_names))
            except Exception:
                log.exception("ticker failed")

    def parse_command(self, text: str) -> tuple[str, str] | None:
        p = self.prefix
        text = text.strip().replace("！", "!")
        if not text.startswith(p) or len(text) <= len(p):
            return None
        body = text[len(p):].strip()
        if not body or body[0].isspace():
            return None
        name, _, args = body.partition(" ")
        return name.lower().lstrip(), args.strip()

    def custom_commands(self) -> dict:
        return self.store.commands()

    def can_use(self, m: Message, key: str, level: int, user_cd: float, global_cd: float) -> bool:
        if m.level < level:
            return False
        if m.level >= LEVELS["mod"]:
            return True
        now = self.clock()
        if now - self.cd_global.get(key, 0) < global_cd:
            return False
        if now - self.cd_user.get((key, m.channel_id), 0) < user_cd:
            return False
        self.cd_global[key] = now
        self.cd_user[(key, m.channel_id)] = now
        return True

    async def handle(self, m: Message) -> None:
        m.level = self.level_of(m)
        if m.kind in ("messageDeletedEvent", "userBannedEvent", "sponsorOnlyModeStartedEvent", "sponsorOnlyModeEndedEvent"):
            return
        self.counters["msgs"] += 1
        own = self.is_own(m)
        if m.channel_id and not own:
            self.seen_names[m.channel_id] = self.clock()
        if m.text or m.amount or m.kind not in ("textMessageEvent",):
            self.store.log_message(self.stream_id, m)
        role = "owner" if m.level >= LEVELS["owner"] else "mod" if m.level >= LEVELS["mod"] else "member" if m.level >= LEVELS["member"] else ""
        if m.text and not own:
            self.overlay.push_chat(m.id, m.name, m.text, role)
        if own:
            return
        first = False
        if m.channel_id:
            first, user = self.store.touch_user(m.channel_id, m.name, m.ts)
            m.extra["first"] = first
            m.extra["user"] = user
        if m.text:
            self.buffer.append((m.name, m.text, self.clock()))
            self.chat_lines += 1
        if m.kind != "textMessageEvent":
            await self.modules["alerts"].on_event(m)
            if not m.text:
                return
        if m.backlog:
            return
        for name in ("moderation", "loyalty"):
            mod = self.modules[name]
            if mod.enabled() and await mod.on_message(m):
                return
        parsed = self.parse_command(m.text)
        if parsed:
            await self._dispatch(m, *parsed)
            return
        for name in ("polls", "giveaway", "greeter", "faq", "ai_chat"):
            mod = self.modules[name]
            if mod.enabled() and await mod.on_message(m):
                return

    async def _dispatch(self, m: Message, name: str, args: str) -> None:
        name = self.aliases.get(name, name)
        cmd = self.commands.get(name)
        if cmd:
            mod = self.modules.get(cmd.module)
            if mod and not mod.enabled():
                return
            if not self.can_use(m, name, cmd.level, cmd.user_cd, cmd.global_cd):
                return
            try:
                await cmd.handler(m, args)
            except Exception:
                log.exception("command %s failed", name)
            return
        await self.modules["commands"].run_custom(m, name, args)
