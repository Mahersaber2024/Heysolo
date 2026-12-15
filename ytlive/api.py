# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/api.py
import logging

import httpx

from . import oauth
from .quota import COSTS

log = logging.getLogger("ytlive.api")
BASE = "https://www.googleapis.com/youtube/v3"


class APIError(Exception):
    def __init__(self, message: str, status: int = 0, reason: str = ""):
        super().__init__(message)
        self.status = status
        self.reason = reason


class AuthError(APIError):
    pass


class QuotaExceeded(APIError):
    pass


class ChatEnded(APIError):
    pass


class Forbidden(APIError):
    pass


def _classify(status: int, body: dict) -> APIError:
    err = (body or {}).get("error") or {}
    errors = err.get("errors") or [{}]
    reason = str(errors[0].get("reason") or err.get("status") or "")
    msg = str(err.get("message") or reason or f"HTTP {status}")[:200]
    if reason in ("quotaExceeded", "dailyLimitExceeded"):
        return QuotaExceeded(msg, status, reason)
    if reason in ("liveChatEnded", "liveChatNotFound", "liveChatDisabled"):
        return ChatEnded(msg, status, reason)
    if status in (401,) or reason in ("authError", "invalid_grant"):
        return AuthError(msg, status, reason)
    if status == 403:
        return Forbidden(msg, status, reason)
    return APIError(msg, status, reason)


class YouTube:
    def __init__(self, get_cfg, quota, save_cfg=None, transport=None):
        self.get_cfg = get_cfg
        self.quota = quota
        self.save_cfg = save_cfg
        self.transport = transport
        self._token = ""
        self._exp = 0.0
        self._client: httpx.AsyncClient | None = None

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    def _http(self) -> httpx.AsyncClient:
        if not self._client:
            self._client = httpx.AsyncClient(timeout=30, transport=self.transport)
        return self._client

    async def _auth(self, force: bool = False) -> str:
        import time
        if self._token and time.time() < self._exp and not force:
            return self._token
        o = self.get_cfg().get("oauth") or {}
        try:
            self._token, self._exp = await oauth.refresh(o.get("client_id", ""), o.get("client_secret", ""), o.get("refresh_token", ""), self.transport)
        except oauth.OAuthError as e:
            raise AuthError(str(e), 401, "authError") from e
        return self._token

    async def _req(self, method: str, path: str, cost_key: str, kind: str = "other", params: dict | None = None, body: dict | None = None):
        cost = COSTS[cost_key]
        for attempt in (0, 1):
            token = await self._auth(force=attempt == 1)
            try:
                r = await self._http().request(method, BASE + path, params=params, json=body,
                                               headers={"Authorization": f"Bearer {token}"})
            except httpx.HTTPError as e:
                raise APIError(f"Network error: {type(e).__name__}") from e
            self.quota.spend(cost, kind)
            if r.status_code == 401 and attempt == 0:
                continue
            break
        if r.status_code == 204:
            return {}
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code >= 400:
            e = _classify(r.status_code, data)
            if isinstance(e, QuotaExceeded):
                self.quota.mark_exhausted()
            raise e
        return data

    async def my_channel(self) -> dict:
        d = await self._req("GET", "/channels", "channels.list", params={"part": "id,snippet", "mine": "true"})
        items = d.get("items") or []
        if not items:
            raise APIError("No YouTube channel on this account.")
        it = items[0]
        return {"id": it["id"], "title": (it.get("snippet") or {}).get("title", "")}

    async def find_live(self, video_id: str = "", attach_upcoming: bool = True) -> dict | None:
        if video_id:
            d = await self._req("GET", "/videos", "videos.list", params={"part": "liveStreamingDetails,snippet,statistics", "id": video_id})
            items = d.get("items") or []
            if not items:
                return None
            it = items[0]
            det = it.get("liveStreamingDetails") or {}
            if not det.get("activeLiveChatId"):
                return None
            return self._live(it["id"], it, det.get("activeLiveChatId"), det)
        d = await self._req("GET", "/liveBroadcasts", "broadcasts.list",
                            params={"part": "id,snippet,status", "broadcastStatus": "active", "mine": "true", "maxResults": 5})
        items = d.get("items") or []
        if not items and attach_upcoming:
            d = await self._req("GET", "/liveBroadcasts", "broadcasts.list",
                                params={"part": "id,snippet,status", "broadcastStatus": "upcoming", "mine": "true", "maxResults": 10})
            items = [i for i in (d.get("items") or []) if (i.get("status") or {}).get("lifeCycleStatus") in ("testing", "ready", "liveStarting", "created")]
            items.sort(key=lambda i: (i.get("snippet") or {}).get("scheduledStartTime") or "")
        for it in items:
            chat = (it.get("snippet") or {}).get("liveChatId")
            if chat:
                return self._live(it["id"], it, chat, it.get("snippet") or {})
        return None

    @staticmethod
    def _live(video_id: str, item: dict, chat_id: str, det: dict) -> dict:
        sn = item.get("snippet") or {}
        return {"video_id": video_id, "chat_id": chat_id, "title": sn.get("title", ""),
                "channel_id": sn.get("channelId", ""), "channel_title": sn.get("channelTitle", ""),
                "started": det.get("actualStartTime") or ""}

    async def viewers(self, video_id: str) -> int | None:
        d = await self._req("GET", "/videos", "videos.list", params={"part": "liveStreamingDetails", "id": video_id})
        items = d.get("items") or []
        if not items:
            return None
        v = (items[0].get("liveStreamingDetails") or {}).get("concurrentViewers")
        return int(v) if v is not None else None

    async def list_messages(self, chat_id: str, page_token: str = "") -> dict:
        params = {"liveChatId": chat_id, "part": "snippet,authorDetails", "maxResults": 200}
        if page_token:
            params["pageToken"] = page_token
        d = await self._req("GET", "/liveChat/messages", "messages.list", "poll", params=params)
        return {"items": d.get("items") or [], "next": d.get("nextPageToken") or "", "interval": float(d.get("pollingIntervalMillis") or 5000) / 1000.0}

    async def send(self, chat_id: str, text: str) -> str:
        d = await self._req("POST", "/liveChat/messages", "messages.insert", "write", params={"part": "snippet"},
                            body={"snippet": {"liveChatId": chat_id, "type": "textMessageEvent", "textMessageDetails": {"messageText": text}}})
        return str(d.get("id") or "")

    async def delete(self, message_id: str) -> None:
        await self._req("DELETE", "/liveChat/messages", "messages.delete", "write", params={"id": message_id})

    async def ban(self, chat_id: str, channel_id: str, seconds: int | None = None) -> None:
        snippet = {"liveChatId": chat_id, "type": "temporary" if seconds else "permanent", "bannedUserDetails": {"channelId": channel_id}}
        if seconds:
            snippet["banDurationSeconds"] = int(seconds)
        await self._req("POST", "/liveChat/bans", "bans.insert", "write", params={"part": "snippet"}, body={"snippet": snippet})
