"""Silent health check: reads everything, sends nothing, clicks nothing."""
import asyncio
import sys
import urllib.request

from common import (bot_api, _worker, worker_token, WORKER_URL, make_client,
                    SOURCE_CHANNEL_ID, STORAGE_CHANNEL_ID, PUBLIC_CHANNEL_ID,
                    get_cursor, get_retry)

fails = 0


def ok(label, value):
    print(f"  [ok]   {label}: {value}", flush=True)


def bad(label, err):
    global fails
    fails += 1
    print(f"  [FAIL] {label}: {err}", flush=True)


def health():
    req = urllib.request.Request(WORKER_URL + "/health", headers={
        "X-Admin-Token": worker_token(),
        "User-Agent": "video-leech/1.0",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode().strip()


async def telegram_checks():
    c = make_client()
    await c.connect()
    try:
        me = await c.get_me()
        ok("account", f"{me.first_name} (id {me.id})")
        counts = {}
        for cid, name in ((SOURCE_CHANNEL_ID, "source"),
                          (STORAGE_CHANNEL_ID, "storage"),
                          (PUBLIC_CHANNEL_ID, "posters")):
            ent = await c.get_entity(cid)
            title = getattr(ent, "title", cid)
            n = 0
            async for _m in c.iter_messages(ent, limit=500):
                n += 1
            counts[name] = n
            ok(name + " channel", str(title) + " (" + str(n) + " message(s))")
        src = await c.get_entity(SOURCE_CHANNEL_ID)
        top = await c.get_messages(src, limit=1)
        ok("newest source post", ("#" + str(top[0].id)) if top else "none")
        ok("cursor", get_cursor())
        if counts["storage"] or counts["posters"]:
            print("  [note] channels are not empty yet", flush=True)
    finally:
        await c.disconnect()


def main():
    print(f"Worker  {WORKER_URL}", flush=True)
    try:
        ok("health", health())
    except Exception as e:
        bad("health", e)
    try:
        st = _worker("/stats")
        ok("codes in KV", st.get("codes"))
        ok("pending deletions", st.get("pending_deletions"))
    except Exception as e:
        bad("stats", e)
    try:
        ok("cursor (watermark)", _worker("/admin/watermark").get("watermark"))
    except Exception as e:
        bad("watermark", e)
    try:
        ok("retry queue", get_retry())
    except Exception as e:
        bad("retry queue", e)

    print("Bot API", flush=True)
    try:
        ok("bot", "@" + bot_api("getMe", {})["result"].get("username", "?"))
    except Exception as e:
        bad("getMe", e)
    try:
        wh = bot_api("getWebhookInfo", {})["result"]
        ok("webhook", wh.get("url") or "(none)")
        ok("pending updates", wh.get("pending_update_count"))
    except Exception as e:
        bad("getWebhookInfo", e)

    print("Telegram account (read only)", flush=True)
    try:
        asyncio.run(telegram_checks())
    except Exception as e:
        bad("account", e)

    print("", flush=True)
    if fails:
        print(f"=== {fails} check(s) FAILED ===", flush=True)
        sys.exit(1)
    print("=== all checks passed, nothing was sent ===", flush=True)


if __name__ == "__main__":
    main()