# NO COMMENTS: every comment and docstring was intentionally removed from this file. Do not add any comments or docstrings in future edits.
# PATH: ytlive/cli.py
import argparse
import asyncio
import getpass
import logging
import sys

from . import config, oauth
from .engine import Engine


async def _login() -> int:
    cfg = config.load()
    o = cfg["oauth"]
    cid = input(f"Client id [{o['client_id'][-20:] or 'none'}]: ").strip() or o["client_id"]
    secret = getpass.getpass("Client secret (hidden, Enter keeps the saved one): ").strip() or o["client_secret"]
    if not cid or not secret:
        print("Client id and secret are required.")
        return 1
    config.update(lambda c: c["oauth"].update(client_id=cid, client_secret=secret))
    try:
        dev = await oauth.start_device(cid)
    except oauth.OAuthError as e:
        print(f"Could not start the login: {e}")
        return 1
    print(f"\nOpen {dev['url']} and enter the code: {dev['user_code']}\nWaiting for you to allow access...")
    try:
        tok = await oauth.wait_device(cid, secret, dev)
    except oauth.OAuthError as e:
        print(f"Login failed: {e}")
        return 1
    config.update(lambda c: c["oauth"].update(refresh_token=tok["refresh_token"], channel_id="", channel_title=""))
    eng = Engine()
    try:
        ch = await eng.api.my_channel()
        config.update(lambda c: c["oauth"].update(channel_id=ch["id"], channel_title=ch["title"]))
        print(f"Logged in as: {ch['title']}")
    except Exception as e:
        print(f"Logged in, channel lookup failed: {e}")
    finally:
        await eng.api.close()
    return 0


async def _run() -> int:
    async def notify(text: str) -> None:
        print("[notify]", text)

    eng = Engine(notify=notify)
    cfg = config.load()
    if not cfg["oauth"].get("refresh_token"):
        print("Not logged in. Run: python -m ytlive.cli login")
        return 1
    config.update(lambda c: c.update(enabled=True))
    await eng.start()
    for name, url in eng.overlay.urls().items():
        print(f"overlay {name}: {url}")
    last = ""
    try:
        while True:
            await asyncio.sleep(5)
            line = f"status={eng.status} live={bool(eng.live)} viewers={eng.viewers} msgs={eng.counters['msgs']} sent={eng.counters['sent']} quota={eng.quota.used()}/{eng.quota.daily}"
            if line != last:
                print(line)
                last = line
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await eng.stop()
    return 0


def _status() -> int:
    cfg = config.load()
    eng = Engine()
    snap = eng.quota.snapshot()
    o = cfg["oauth"]
    print(f"logged in: {bool(o.get('refresh_token'))} channel: {o.get('channel_title') or o.get('channel_id') or '-'}")
    print(f"quota: {snap['used']}/{snap['daily']} (resets in {int(snap['reset_in'] // 60)} min)")
    for name, mod in cfg["modules"].items():
        print(f"module {name}: {'on' if mod.get('enabled', True) else 'off'}")
    return 0


def _urls() -> int:
    eng = Engine()
    for name, url in eng.overlay.urls().items():
        print(f"{name}: {url}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ytlive")
    ap.add_argument("command", choices=["login", "run", "status", "urls"])
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if args.command == "login":
        return asyncio.run(_login())
    if args.command == "run":
        try:
            return asyncio.run(_run())
        except KeyboardInterrupt:
            return 0
    if args.command == "status":
        return _status()
    return _urls()


if __name__ == "__main__":
    sys.exit(main())
