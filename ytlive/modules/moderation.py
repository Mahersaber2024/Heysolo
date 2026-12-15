# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/moderation.py
import logging
import re
from collections import defaultdict, deque

from .. import api as yt_api
from ..models import LEVELS, Message, norm
from .base import Module

log = logging.getLogger("ytlive.mod")

URL = re.compile(
    r"(?:https?://|www\.)[^\s]+|\b[a-z0-9][a-z0-9-]{1,60}\.(?:com|net|org|io|me|ir|co|xyz|ru|cc|tv|info|link|ly|gl|app|dev|ai|site|online|top|club|vip|shop|live|bet|win|pro|biz|click|store)\b(?:/[^\s]*)?",
    re.I)
EMOTE = re.compile(r":[a-z0-9_\-]{2,40}:", re.I)
EMOJI = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF]")
LETTER = re.compile(r"[A-Za-z]")
WORDCH = re.compile(r"[\w\u0600-\u06FF]", re.U)


def host_of(link: str) -> str:
    s = re.sub(r"^https?://", "", link.lower())
    s = re.split(r"[/?#:]", s, maxsplit=1)[0]
    return s[4:] if s.startswith("www.") else s


class Moderation(Module):
    name = "moderation"

    def __init__(self, eng):
        super().__init__(eng)
        self.hist: dict = defaultdict(lambda: deque(maxlen=30))
        self.flood: dict = defaultdict(lambda: deque(maxlen=40))
        self.strikes: dict = defaultdict(list)
        self.permits: dict = {}
        self.bans: deque = deque(maxlen=200)
        self.warned: dict = {}
        self._compiled = None
        self._compiled_key = None

    def register(self) -> None:
        self.eng.register("permit", self.cmd_permit, self.name, level="mod", user_cd=0, global_cd=0)
        self.eng.register("strikes", self.cmd_strikes, self.name, level="mod", user_cd=0, global_cd=0)
        self.eng.register("clearstrikes", self.cmd_clear, self.name, level="mod", user_cd=0, global_cd=0)

    def _patterns(self, cfg: dict):
        key = (tuple(cfg.get("scam", {}).get("patterns") or ()), tuple(cfg.get("badwords") or ()))
        if self._compiled_key != key:
            scam = []
            for p in key[0]:
                try:
                    scam.append(re.compile(p, re.I))
                except re.error:
                    log.warning("bad scam pattern skipped: %s", p)
            bad = [norm(w) for w in key[1] if str(w).strip()]
            self._compiled = (scam, bad)
            self._compiled_key = key
        return self._compiled

    def exempt(self, m: Message, cfg: dict) -> bool:
        names = cfg.get("exempt") or []
        return any(m.level >= LEVELS[n] and (n != "member" or m.is_member) for n in names if n in LEVELS) or m.level >= LEVELS["mod"]

    def detect(self, m: Message, cfg: dict) -> str:
        text = m.text
        body = norm(text)
        now = self.eng.clock()
        scam, bad = self._patterns(cfg)
        if cfg.get("scam", {}).get("on", True):
            flat = re.sub(r"\s+", " ", text)
            if any(p.search(flat) or p.search(body) for p in scam):
                return "scam"
        if cfg.get("impersonation", {}).get("on", True) and self.eng.live and self.eng.live.channel_title:
            owner = norm(self.eng.live.channel_title)
            nm = norm(m.name)
            if len(owner) >= 4 and m.channel_id != self.eng.live.channel_id and (nm == owner or (owner in nm and len(nm) <= len(owner) + 12)):
                return "impersonation"
        if bad and any(w in body for w in bad):
            return "badword"
        links = cfg.get("links", {})
        if links.get("on", True):
            found = URL.findall(text)
            if found:
                allowed = [norm(d) for d in links.get("allow_domains") or []]
                permitted = self.permits.get(m.channel_id, 0) > now or (links.get("members_may", True) and m.is_member)
                if not permitted and not all(any(host_of(f) == d or host_of(f).endswith("." + d) for d in allowed) for f in found):
                    return "link"
        flood = cfg.get("flood", {})
        times = self.flood[m.channel_id]
        times.append(now)
        if flood.get("on", True):
            win = float(flood.get("window", 10))
            if sum(1 for t in times if now - t <= win) > int(flood.get("max", 6)):
                return "flood"
        rep = cfg.get("repeat", {})
        h = self.hist[m.channel_id]
        if rep.get("on", True) and len(body) >= 4:
            win = float(rep.get("window", 40))
            same = sum(1 for t, b in h if b == body and now - t <= win)
            if same + 1 > int(rep.get("max", 3)):
                h.append((now, body))
                return "repeat"
        h.append((now, body))
        caps = cfg.get("caps", {})
        if caps.get("on", True):
            letters = LETTER.findall(text)
            if len(text) >= int(caps.get("min_len", 14)) and len(letters) >= 8:
                if sum(1 for c in letters if c.isupper()) / len(letters) >= float(caps.get("ratio", 0.75)):
                    return "caps"
        em = cfg.get("emotes", {})
        if em.get("on", True) and len(EMOTE.findall(text)) + len(EMOJI.findall(text)) > int(em.get("max", 12)):
            return "emotes"
        sy = cfg.get("symbols", {})
        if sy.get("on", True) and len(text) >= int(sy.get("min_len", 12)):
            words = len(WORDCH.findall(text))
            if 1 - words / max(1, len(text.replace(" ", ""))) >= float(sy.get("ratio", 0.6)) and not EMOJI.search(text):
                return "symbols"
        return ""

    def text_ok(self, text: str) -> bool:
        cfg = self.cfg()
        scam, bad = self._patterns(cfg)
        body = norm(text)
        if any(p.search(text) or p.search(body) for p in scam):
            return False
        if bad and any(w in body for w in bad):
            return False
        return True

    async def on_message(self, m: Message) -> bool:
        cfg = self.cfg()
        if not m.text or self.exempt(m, cfg):
            return False
        reason = self.detect(m, cfg)
        if not reason:
            return False
        await self.punish(m, reason, cfg)
        return True

    def _budget_ok(self) -> bool:
        cut = self.eng.clock() - 3600
        recent = sum(1 for t in self.bans if t > cut)
        return recent < int(self.cfg().get("max_bans_per_hour", 6)) and self.eng.quota.can_write(200)

    def _action_for(self, m: Message, reason: str, cfg: dict) -> str:
        now = self.eng.clock()
        decay = float(cfg.get("strike_decay_min", 30)) * 60
        st = [t for t in self.strikes[m.channel_id] if now - t < decay]
        st.append(now)
        self.strikes[m.channel_id] = st
        if reason in ("scam", "impersonation"):
            return "ban"
        ladder = cfg.get("ladder") or ["delete"]
        return ladder[min(len(st), len(ladder)) - 1]

    async def punish(self, m: Message, reason: str, cfg: dict | None = None) -> None:
        cfg = cfg or self.cfg()
        action = self._action_for(m, reason, cfg)
        chat_id = self.eng.live.chat_id if self.eng.live else ""
        done = "none"
        try:
            if m.id and self.eng.quota.can_write(20):
                await self.eng.api.delete(m.id)
                done = "delete"
            if action != "delete" and chat_id and self._budget_ok():
                if action == "ban":
                    await self.eng.api.ban(chat_id, m.channel_id, None)
                    done = "ban"
                elif action.startswith("timeout:"):
                    await self.eng.api.ban(chat_id, m.channel_id, int(action.split(":", 1)[1]))
                    done = action
                self.bans.append(self.eng.clock())
        except yt_api.QuotaExceeded:
            done = "quota"
        except yt_api.APIError as e:
            log.warning("moderation action failed: %s", e)
            done = f"failed:{e.reason or e.status}"
        self.eng.counters["actions"] += 1
        self.eng.store.stream_incr(self.eng.stream_id, actions=1)
        self.eng.store.event("mod", {"user": m.name, "channel": m.channel_id, "reason": reason, "action": done, "text": m.text[:120]})
        if done in ("delete",) or done.startswith("timeout"):
            last = self.warned.get(m.channel_id, 0)
            if self.eng.clock() - last > 60:
                self.warned[m.channel_id] = self.eng.clock()
                self.eng.say(f"{m.mention} " + self.t(f"warn_{reason}"), 2)
        if cfg.get("notify_actions", True) and self.eng.cfg().get("notify", {}).get("bans", True) and done not in ("delete", "none") :
            await self.eng.notify(self.t("n_mod", user=m.name, reason=reason, action=done, text=m.text[:80]))

    async def cmd_permit(self, m: Message, args: str) -> None:
        target = args.split()[0] if args.split() else ""
        user = self.eng.store.find_user(target) if target else {}
        if not user:
            self.eng.reply(m, self.t("user_not_found"))
            return
        secs = int(self.cfg().get("links", {}).get("permit_sec", 90))
        self.permits[user["channel_id"]] = self.eng.clock() + secs
        self.eng.reply(m, self.t("permit_ok", user=user["name"], secs=secs))

    async def cmd_strikes(self, m: Message, args: str) -> None:
        user = self.eng.store.find_user(args.split()[0]) if args.split() else {}
        if not user:
            self.eng.reply(m, self.t("user_not_found"))
            return
        n = len(self.strikes.get(user["channel_id"], []))
        self.eng.reply(m, self.t("strikes", user=user["name"], n=n))

    async def cmd_clear(self, m: Message, args: str) -> None:
        user = self.eng.store.find_user(args.split()[0]) if args.split() else {}
        if not user:
            self.eng.reply(m, self.t("user_not_found"))
            return
        self.strikes.pop(user["channel_id"], None)
        self.eng.reply(m, self.t("strikes_cleared", user=user["name"]))
