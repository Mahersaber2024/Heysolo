# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/oauth.py
import time

import httpx

DEVICE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/youtube"


class OAuthError(Exception):
    pass


def _err(r: httpx.Response) -> OAuthError:
    try:
        body = r.json()
        msg = body.get("error_description") or body.get("error") or body.get("error_code") or r.text
    except ValueError:
        msg = r.text
    return OAuthError(f"HTTP {r.status_code}: {str(msg)[:200]}")


async def start_device(client_id: str, transport=None) -> dict:
    if not client_id:
        raise OAuthError("client_id is empty")
    try:
        async with httpx.AsyncClient(timeout=20, transport=transport) as c:
            r = await c.post(DEVICE_URL, data={"client_id": client_id, "scope": SCOPE})
    except httpx.HTTPError as e:
        raise OAuthError(f"Network error: {type(e).__name__}") from e
    if r.status_code >= 400:
        raise _err(r)
    d = r.json()
    return {
        "device_code": d["device_code"], "user_code": d["user_code"],
        "url": d.get("verification_url") or d.get("verification_uri") or "https://www.google.com/device",
        "expires_at": time.time() + int(d.get("expires_in") or 1800), "interval": int(d.get("interval") or 5),
    }


async def poll_device(client_id: str, client_secret: str, device_code: str, transport=None) -> dict | None:
    try:
        async with httpx.AsyncClient(timeout=20, transport=transport) as c:
            r = await c.post(TOKEN_URL, data={
                "client_id": client_id, "client_secret": client_secret, "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
    except httpx.HTTPError as e:
        raise OAuthError(f"Network error: {type(e).__name__}") from e
    if r.status_code == 200:
        d = r.json()
        return {"access_token": d["access_token"], "refresh_token": d.get("refresh_token", ""), "expires_in": int(d.get("expires_in") or 3600)}
    try:
        code = r.json().get("error", "")
    except ValueError:
        code = ""
    if code in ("authorization_pending", "slow_down"):
        return None
    if code == "access_denied":
        raise OAuthError("Access was denied.")
    if code in ("expired_token", "invalid_grant"):
        raise OAuthError("The code expired. Start again.")
    raise _err(r)


async def wait_device(client_id: str, client_secret: str, dev: dict, transport=None, sleep=None) -> dict:
    import asyncio
    sleep = sleep or asyncio.sleep
    interval = max(3, int(dev.get("interval") or 5))
    while time.time() < dev["expires_at"]:
        await sleep(interval)
        got = await poll_device(client_id, client_secret, dev["device_code"], transport)
        if got:
            return got
    raise OAuthError("The code expired. Start again.")


async def refresh(client_id: str, client_secret: str, refresh_token: str, transport=None) -> tuple[str, float]:
    if not (client_id and client_secret and refresh_token):
        raise OAuthError("YouTube is not authorized yet.")
    try:
        async with httpx.AsyncClient(timeout=20, transport=transport) as c:
            r = await c.post(TOKEN_URL, data={"client_id": client_id, "client_secret": client_secret,
                                              "refresh_token": refresh_token, "grant_type": "refresh_token"})
    except httpx.HTTPError as e:
        raise OAuthError(f"Network error: {type(e).__name__}") from e
    if r.status_code >= 400:
        raise _err(r)
    d = r.json()
    return d["access_token"], time.time() + int(d.get("expires_in") or 3600) - 60
