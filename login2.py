"""One-time QR login for the spare account -> session2.txt (never printed)."""
import asyncio
import os
import sys

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import (AuthTokenExpiredError, AuthTokenInvalidError,
                             AuthTokenInvalid2Error)

from common import PROJECT_DIR, _cfg

API_ID = int(_cfg("TELEGRAM_API_ID_2") or 0)
API_HASH = _cfg("TELEGRAM_API_HASH_2")
SESSION_FILE = os.path.join(PROJECT_DIR, "burner2")
OUT = os.path.join(PROJECT_DIR, "session2.txt")
QR = os.path.join(PROJECT_DIR, "login_qr2.png")


def save_qr(url):
    import qrcode
    qrcode.make(url).save(QR)
    print(f"QR ready -> {QR}", flush=True)


async def main():
    if not API_ID or not API_HASH:
        sys.exit("TELEGRAM_API_ID_2 / TELEGRAM_API_HASH_2 missing")
    client = TelegramClient(SESSION_FILE, API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        print("waiting for QR scan (refreshes every 30 s, up to 10 min)...", flush=True)
        for attempt in range(20):
            try:
                qr = await client.qr_login()
                save_qr(qr.url)
                await qr.wait(timeout=30)
                break
            except (AuthTokenExpiredError, AuthTokenInvalidError,
                    AuthTokenInvalid2Error):
                print(f"qr {attempt + 1} expired, refreshing", flush=True)
            except asyncio.TimeoutError:
                print(f"qr {attempt + 1} not scanned, refreshing", flush=True)
        else:
            sys.exit("gave up — no scan in 10 min")
    me = await client.get_me()
    if me is None:
        sys.exit("authorised but get_me returned nothing")
    print(f"LOGGED IN as {me.first_name} (id {me.id}) username={me.username}", flush=True)
    s = StringSession.save(client.session)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(s)
    print(f"session string written to {OUT} ({len(s)} chars) — not printed", flush=True)
    await client.disconnect()


asyncio.run(main())