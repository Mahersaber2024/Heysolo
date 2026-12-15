# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/models.py
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

LEVELS = {"everyone": 0, "member": 1, "mod": 2, "owner": 3}
LEVEL_NAMES = {v: k for k, v in LEVELS.items()}

TEXT_KINDS = {"textMessageEvent"}
MONEY_KINDS = {"superChatEvent", "superStickerEvent"}
MEMBER_KINDS = {"newSponsorEvent", "memberMilestoneChatEvent", "membershipGiftingEvent", "giftMembershipReceivedEvent"}


@dataclass
class Message:
    id: str
    kind: str
    channel_id: str
    name: str
    text: str
    ts: float = field(default_factory=time.time)
    is_owner: bool = False
    is_mod: bool = False
    is_member: bool = False
    amount: float = 0.0
    currency: str = ""
    amount_text: str = ""
    tier: int = 0
    level: int = 0
    backlog: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def is_text(self) -> bool:
        return self.kind in TEXT_KINDS or self.kind in MONEY_KINDS and bool(self.text)

    @property
    def is_staff(self) -> bool:
        return self.level >= LEVELS["mod"]

    @property
    def mention(self) -> str:
        return "@" + self.name.lstrip("@")


def _ts(value: str) -> float:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except (ValueError, TypeError):
        return time.time()


def parse_item(item: dict) -> Message:
    sn = item.get("snippet") or {}
    au = item.get("authorDetails") or {}
    kind = str(sn.get("type") or "")
    text = ""
    amount = 0.0
    currency = ""
    amount_text = ""
    tier = 0
    extra: dict = {}
    if kind == "textMessageEvent":
        text = (sn.get("textMessageDetails") or {}).get("messageText") or sn.get("displayMessage") or ""
    elif kind == "superChatEvent":
        d = sn.get("superChatDetails") or {}
        text = d.get("userComment") or ""
        amount = float(d.get("amountMicros") or 0) / 1_000_000
        currency = str(d.get("currency") or "")
        amount_text = str(d.get("amountDisplayString") or "")
        tier = int(d.get("tier") or 0)
    elif kind == "superStickerEvent":
        d = sn.get("superStickerDetails") or {}
        amount = float(d.get("amountMicros") or 0) / 1_000_000
        currency = str(d.get("currency") or "")
        amount_text = str(d.get("amountDisplayString") or "")
        tier = int(d.get("tier") or 0)
        extra["sticker"] = ((d.get("superStickerMetadata") or {}).get("altText")) or ""
    elif kind == "newSponsorEvent":
        d = sn.get("newSponsorDetails") or {}
        extra["level"] = d.get("memberLevelName") or ""
        extra["upgrade"] = bool(d.get("isUpgrade"))
        text = sn.get("displayMessage") or ""
    elif kind == "memberMilestoneChatEvent":
        d = sn.get("memberMilestoneChatDetails") or {}
        extra["months"] = int(d.get("memberMonth") or 0)
        extra["level"] = d.get("memberLevelName") or ""
        text = d.get("userComment") or ""
    elif kind == "membershipGiftingEvent":
        d = sn.get("membershipGiftingDetails") or {}
        extra["count"] = int(d.get("giftMembershipsCount") or 0)
        extra["level"] = d.get("giftMembershipsLevelName") or ""
    elif kind == "messageDeletedEvent":
        extra["deleted_id"] = (sn.get("messageDeletedDetails") or {}).get("deletedMessageId") or ""
    elif kind == "userBannedEvent":
        d = sn.get("userBannedDetails") or {}
        extra["banned_channel"] = ((d.get("bannedUserDetails") or {}).get("channelId")) or ""
        extra["ban_type"] = d.get("banType") or ""
    else:
        text = sn.get("displayMessage") or ""
    return Message(
        id=str(item.get("id") or ""), kind=kind, channel_id=str(au.get("channelId") or sn.get("authorChannelId") or ""),
        name=str(au.get("displayName") or ""), text=str(text or "").strip(), ts=_ts(sn.get("publishedAt")),
        is_owner=bool(au.get("isChatOwner")), is_mod=bool(au.get("isChatModerator")),
        is_member=bool(au.get("isChatSponsor")), amount=amount, currency=currency, amount_text=amount_text,
        tier=tier, extra=extra,
    )


_WS = re.compile(r"\s+")
_ZW = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")
_AR = str.maketrans({"ي": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه", "أ": "ا", "إ": "ا", "ؤ": "و", "٠": "0", "١": "1", "٢": "2",
                     "٣": "3", "٤": "4", "٥": "5", "٦": "6", "٧": "7", "٨": "8", "٩": "9", "۰": "0", "۱": "1", "۲": "2",
                     "۳": "3", "۴": "4", "۵": "5", "۶": "6", "۷": "7", "۸": "8", "۹": "9"})


def norm(text: str) -> str:
    text = _ZW.sub("", str(text or "")).translate(_AR).lower()
    return _WS.sub(" ", text).strip()


def clip(text: str, limit: int) -> str:
    text = _WS.sub(" ", str(text or "")).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    for sep in (". ", "؟ ", "! ", "، ", ", ", " "):
        i = cut.rfind(sep)
        if i > limit * 0.5:
            cut = cut[:i + (1 if sep.strip() else 0)]
            break
    return cut.rstrip() + "…"


def fmt_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"
