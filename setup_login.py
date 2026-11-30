"""One-time login for the burner account via QR code.

Creates `burner.session` in the project folder. Run once, scan the QR from the
phone where the BURNER account is logged in (Telegram > Settings > Devices >
Link Desktop Device). Never scan with the main account.
"""
import asyncio
import os

from telethon import TelegramClient
from telethon.errors import (AuthTokenExpiredError, AuthTokenInvalidError,
                             AuthTokenInvalid2Error)

from common import PROJECT_DIR, SESSION_NAME, API_ID, API_HASH, log

QR_PATH = os.path.join(PROJECT_DIR, "login_qr.png")


def save_qr_png(url: str):
    import qrcode
    img = qrcode.make(url)
    img.save(QR_PATH)
    log(f"QR_URL: {url}")
    log(f"QR saved to {QR_PATH}")


async def main():
    client = TelegramClient(SESSION_NAME, API_ID, API_HASH)
    await client.connect()

    if await client.is_user_authorized():
        me = await client.get_me()
        log(f"ALREADY_LOGGED_IN as {me.first_name} (id {me.id})")
        await client.disconnect()
        return

    log("NOT_LOGGED_IN — requesting QR login codes (refreshes every ~30s)...")

    for attempt in range(10):
        try:
            qr = await client.qr_login()
            save_qr_png(qr.url)
            await qr.wait(timeout=30)
            me = await client.get_me()
            log(f"AUTHORIZED as {me.first_name} (id {me.id})")
            break
        except (AuthTokenExpiredError, AuthTokenInvalidError, AuthTokenInvalid2Error):
            log(f"QR expired, refreshing (attempt {attempt + 1})...")
            continue
        except asyncio.TimeoutError:
            log("No scan within 30s, refreshing QR...")
            continue
    else:
        log("GAVE_UP — no scan in ~5 minutes. Run this script again.")

    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
