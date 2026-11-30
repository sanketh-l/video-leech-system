"""LIVE TEST — exactly ONE video, end to end, gentle pacing.

Flow for ONE code (the sample post #1278):
  1. /start CODE  →  their bot  (ONE click only)
  2. wait for the video message (ignore "processing" typing texts)
  3. download video to temp dir
  4. upload to STORAGE channel, caption = code
  5. read bot getUpdates → find the storage post → capture Bot-API file_id
  6. download poster(s) → upload album to PUBLIC channel, caption with OUR link
  7. bot sends the video to Sanketh's chat → he taps play to verify

Safety: single code, sleeps between every action, no loops, no batches.
"""
import asyncio
import json
import os
import time
import urllib.parse
import urllib.request

from telethon import events
from telethon.tl.types import MessageMediaDocument, MessageMediaPhoto

from common import (PROJECT_DIR, log, make_client, bot_api,
                    SOURCE_CHANNEL_ID, STORAGE_CHANNEL_ID, PUBLIC_CHANNEL_ID,
                    OWNER_USER_ID)

OUR_BOT_USERNAME = "samvidsbot"     # from getMe earlier
THEIR_BOT_USERNAME = "Pinky_x_Bot"  # seen in the dry-run scan
TEST_CODE = "Z2V0LTE1Njc4NzIyMDk4MTQ1NDIwLTE1NjgyNzM5NDUwNTUwMzAw"  # post #1278
TMP = os.path.join(PROJECT_DIR, "tmp")

API_BASE = f"https://api.telegram.org/bot{bot_api and ''}"  # placeholder, replaced below


def bot_get_updates(offset=None, timeout=0):
    from common import BOT_TOKEN
    params = {"timeout": timeout}
    if offset:
        params["offset"] = offset
    url = ("https://api.telegram.org/bot" + BOT_TOKEN + "/getUpdates?"
           + urllib.parse.urlencode(params))
    with urllib.request.urlopen(url, timeout=60) as r:
        return json.loads(r.read().decode("utf-8"))


def find_video_attr(doc):
    return any(a.__class__.__name__ == "DocumentAttributeVideo"
               for a in getattr(doc, "attributes", []))


async def main():
    os.makedirs(TMP, exist_ok=True)
    client = make_client()
    await client.connect()
    assert await client.is_user_authorized(), "not logged in"

    log("[1/7] One /start click → their bot (gentle mode)")
    their_bot = await client.get_entity(THEIR_BOT_USERNAME)

    # Collect everything their bot sends us during the wait window
    received = []
    stop_event = asyncio.Event()

    @client.on(events.NewMessage(chats=their_bot))
    async def on_bot_msg(event):
        received.append(event.message)
        kind = "?"
        if isinstance(event.message.media, MessageMediaDocument):
            kind = "VIDEO" if find_video_attr(event.message.media.document) else "DOCUMENT"
        elif isinstance(event.message.media, MessageMediaPhoto):
            kind = "PHOTO"
        elif not event.message.media:
            kind = "TEXT"
        log(f"      bot sent: [{kind}] {(event.message.raw_text or '')[:60]!r}")
        if kind == "VIDEO":
            stop_event.set()

    time.sleep(3)
    await client.send_message(their_bot, f"/start {TEST_CODE}")
    log("      clicked. waiting for their bot's reply (up to 120s)...")

    video_msg = None
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=120)
        video_msg = next(m for m in received
                         if isinstance(m.media, MessageMediaDocument)
                         and find_video_attr(m.media.document))
    except asyncio.TimeoutError:
        log("      ❌ No video arrived in 120s. Messages seen: "
            + str([(m.id, (m.raw_text or '')[:50]) for m in received]))
        alert_test_fail("their bot never sent a video (verify screen?)")
        await client.disconnect()
        return

    log("[2/7] Downloading video (few MB, please wait)...")
    vpath = await client.download_media(video_msg, file=os.path.join(TMP, "test_video"))
    size_mb = os.path.getsize(vpath) / 1024 / 1024
    log(f"      downloaded: {vpath} ({size_mb:.1f} MB)")
    await asyncio.sleep(4)

    log("[3/7] Uploading video → STORAGE channel (caption = code)")
    smsg = await client.send_file(STORAGE_CHANNEL_ID, vpath,
                                  caption=TEST_CODE, supports_streaming=True)
    log(f"      stored as message #{smsg.id}")
    await asyncio.sleep(6)

    log("[4/7] Reading our bot's getUpdates → capturing Bot-API file_id")
    file_id = None
    for _ in range(5):
        res = bot_get_updates()
        for upd in res.get("result", []):
            cp = upd.get("channel_post") or {}
            if (cp.get("chat", {}).get("id") == STORAGE_CHANNEL_ID
                    and (cp.get("video") or cp.get("document"))
                    and (cp.get("caption") or "") == TEST_CODE):
                v = cp.get("video") or cp.get("document")
                file_id = v["file_id"]
                break
        if file_id:
            break
        time.sleep(3)
    if not file_id:
        log("      ❌ Bot didn't see the storage post. Is the bot admin there?")
        await client.disconnect()
        return
    log(f"      got file_id: {file_id[:40]}...")

    log("[5/7] Downloading poster(s) from source post #1278")
    src = await client.get_entity(SOURCE_CHANNEL_ID)
    album = [m async for m in client.iter_messages(src, ids=list(range(1278, 1284)))]
    album = [m for m in album if m]
    photos = [m for m in album if isinstance(m.media, MessageMediaPhoto)]
    caption_msg = next((m for m in album if m.raw_text), None)
    title_text = caption_msg.raw_text if caption_msg else ""
    # Swap their link for ours
    import re
    our_text = re.sub(r"https://t\.me/[A-Za-z0-9_]+\?start=\S+",
                      f"https://t.me/{OUR_BOT_USERNAME}?start={TEST_CODE}", title_text)
    log(f"      {len(photos)} poster(s); caption:\n      {our_text[:100]!r}")

    log("[6/7] Posting album → PUBLIC channel with OUR link")
    paths = []
    for p in photos:
        paths.append(await client.download_media(p, file=os.path.join(TMP, "poster")))
    if paths:
        await client.send_file(PUBLIC_CHANNEL_ID, paths, caption=our_text)
    else:  # fallback: text-only post
        await client.send_message(PUBLIC_CHANNEL_ID, our_text)
    log("      posted to your channel ✅")
    await asyncio.sleep(4)

    log("[7/7] Final check — our BOT sends the video to you (tap play!)")
    bot_api("sendVideo", {"chat_id": OWNER_USER_ID, "video": file_id,
                          "caption": "✅ Live test: video sent by OUR bot. Tap to play."})
    log("      check your Telegram DMs from @samvidsbot — if it plays, EVERYTHING works.")

    log("\nLIVE TEST COMPLETE — 1 click, 1 video, gentle pacing throughout ✅")
    await client.disconnect()


def alert_test_fail(reason):
    try:
        from common import BOT_TOKEN, OWNER_USER_ID
        bot_api("sendMessage", {"chat_id": OWNER_USER_ID,
                                "text": f"⚠️ Live test failed: {reason}"})
    except Exception:
        pass


if __name__ == "__main__":
    asyncio.run(main())
