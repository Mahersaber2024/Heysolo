# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/modules/alerts.py
from ..models import MEMBER_KINDS, MONEY_KINDS, Message
from .base import Module


class Alerts(Module):
    name = "alerts"

    async def on_event(self, m: Message) -> None:
        if not self.enabled():
            return
        cfg = self.cfg()
        eng = self.eng
        if m.kind in MONEY_KINDS:
            eng.store.stream_incr(eng.stream_id, supers=1, super_total=m.amount)
            eng.store.add_points(m.channel_id, max(10, int(m.amount * 10)))
            eng.overlay.push_alert(f"💛 {m.name}", f"{m.amount_text} {m.text}".strip(), 9000)
            if cfg.get("thank_superchat", True):
                eng.say(str(cfg.get("superchat_text", "")).replace("{user}", m.name).replace("{amount}", m.amount_text), 0)
            if eng.cfg().get("notify", {}).get("superchat", True):
                await eng.notify(self.t("n_super", user=m.name, amount=m.amount_text, text=m.text[:100]))
        elif m.kind in ("newSponsorEvent", "memberMilestoneChatEvent"):
            eng.store.stream_incr(eng.stream_id, new_members=1)
            title = "🎉 " + m.name
            sub = self.t("alert_member") if m.kind == "newSponsorEvent" else self.t("alert_milestone", n=m.extra.get("months", 0))
            eng.overlay.push_alert(title, sub, 8000)
            if cfg.get("thank_member", True):
                eng.say(str(cfg.get("member_text", "")).replace("{user}", m.name), 0)
        elif m.kind in ("membershipGiftingEvent",):
            n = int(m.extra.get("count", 0))
            eng.overlay.push_alert("🎁 " + m.name, self.t("alert_gift", n=n), 8000)
            if cfg.get("thank_gift", True):
                eng.say(str(cfg.get("gift_text", "")).replace("{user}", m.name).replace("{count}", str(n)), 0)
