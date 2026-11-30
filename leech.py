"""Video leech script — FULL MODE (gentle pacing).

Each run:
  1. Connect as the burner account.
  2. Scan the last SCAN_LIMIT posts of the source channel, group albums.
  3. Skip codes already stored (storage channel captions = state).
  4. For each new post (max MAX_VIDEOS_PER_RUN):
       a. If the video(s) are already IN the post → grab directly, no click.
       b. Otherwise ONE /start click → capture the video their bot sends
          (dedupe repeated copies), ignore "processing"/verify texts.
       c. Download video → upload to STORAGE (caption = code).
       d. Capture Bot-API file_id(s) via getUpdates.
       e. Post album + title (their link replaced with OURS) → PUBLIC channel.
  5. Random 35–65 s pause between clicks (human-like, ban-safe).

Usage:
    python leech.py           # normal run (process up to 10-15 new posts)
"""
import asyncio
import json
import os
import random
import re
import time

from telethon import events
from telethon.errors import FloodWaitError
from telethon.tl.types import MessageMediaDocument, MessageMediaPhoto

from common import (PROJECT_DIR, log, make_client, bot_api, ENV,
                    SOURCE_CHANNEL_ID, STORAGE_CHANNEL_ID, PUBLIC_CHANNEL_ID,
                    OWNER_USER_ID, alert)

OUR_BOT_USERNAME = "samvidsbot"
TMP = os.path.join(PROJECT_DIR, "tmp")

SCAN_LIMIT = 25
MAX_POSTS_PER_RUN = int(ENV.get("MAX_POSTS_PER_RUN", "15"))
PAUSE_MIN, PAUSE_MAX = 3, 6          # seconds between clicks (fast mode)
VIDEO_COLLECT_GRACE = 5              # seconds to wait for extra distinct videos

LINK_RE = re.compile(r"t\.me/([A-Za-z0-9_]+)\?start=([A-Za-z0-9_\-]+)")
VERIFY_HINTS = ("ᴠᴇʀɪғʏ", "verify", "ᴀʀᴏʟɪɴᴋ", "aralink", "ᴠᴇʀɪғɪᴄᴀᴛɪᴏɴ")


def is_video_doc(media):
    if isinstance(media, MessageMediaDocument):
        doc = media.document
        return any(a.__class__.__name__ == "DocumentAttributeVideo"
                   for a in getattr(doc, "attributes", []))
    return False


def text_of(msg):
    return (msg.raw_text or "") if msg else ""


async def known_codes(client):
    """Codes already in the storage channel = already processed."""
    seen = set()
    async for m in client.iter_messages(STORAGE_CHANNEL_ID, limit=300):
        cap = text_of(m).strip()
        if cap and " " not in cap:
            seen.add(cap)
    return seen


async def scan_source(client):
    """Return list of post-groups (oldest→newest) from the source channel."""
    src = await client.get_entity(SOURCE_CHANNEL_ID)
    albums, singles = {}, []
    count = 0
    async for m in client.iter_messages(src, limit=SCAN_LIMIT):
        count += 1
        if m.grouped_id:
            albums.setdefault(m.grouped_id, []).append(m)
        else:
            singles.append([m])
    groups = list(albums.values()) + singles
    groups.sort(key=lambda g: max(x.id for x in g))
    return src, groups


def parse_group(group):
    photos = [m for m in group if isinstance(m.media, MessageMediaPhoto)]
    direct_docs = [m for m in group if isinstance(m.media, MessageMediaDocument)]
    cap = next((m for m in group if text_of(m)), None)
    text = text_of(cap)
    links = LINK_RE.findall(text)
    bots = sorted({b for b, _ in links})
    codes = sorted({c for _, c in links})
    return {"post_id": max(x.id for x in group), "photos": photos,
            "direct_docs": direct_docs, "text": text, "bots": bots,
            "codes": codes}


def our_caption(text, code):
    """Their title text with their link replaced by ours."""
    return re.sub(r"https://t\.me/[A-Za-z0-9_]+\?start=\S+",
                  f"https://t.me/{OUR_BOT_USERNAME}?start={code}", text)


async def collect_videos_from_bot(client, their_bot, code, direct_seen_ids):
    """ONE /start click; collect DISTINCT videos (dedupe copies)."""
    received = []
    stop = asyncio.Event()

    @client.on(events.NewMessage(chats=their_bot))
    async def on_msg(event):
        received.append(event.message)
        m = event.message
        if isinstance(m.media, MessageMediaDocument) and is_video_doc(m.media):
            if m.media.document.id not in direct_seen_ids:
                direct_seen_ids.add(m.media.document.id)
                if len([x for x in received
                        if isinstance(x.media, MessageMediaDocument)
                        and is_video_doc(x.media)]) >= 1:
                    stop.set()
        elif not m.media and any(h in text_of(m).lower() for h in VERIFY_HINTS):
            log(f"      ⚠️ VERIFY SCREEN detected: {text_of(m)[:60]!r}")
            stop.set()

    await client.send_message(their_bot, f"/start {code}")
    log(f"      clicked /start {code[:20]}...")
    try:
        await asyncio.wait_for(stop.wait(), timeout=150)
    except asyncio.TimeoutError:
        log("      ❌ no video in 150s — skipping this code")
        return []
    await asyncio.sleep(VIDEO_COLLECT_GRACE)   # allow extra distinct copies
    client.remove_event_handler(on_msg)

    videos = [m for m in received
              if isinstance(m.media, MessageMediaDocument) and is_video_doc(m.media)]
    # dedupe by document id, keep first of each
    seen, out = set(), []
    for v in videos:
        if v.media.document.id not in seen:
            seen.add(v.media.document.id)
            out.append(v)
    return out


# NOTE: file_id capture is NOT done here anymore. The online Cloudflare
# Worker receives every storage channel_post via webhook and records
# code -> [file_id] in Workers KV. No polling, no stale updates, no mismatch.


async def process_group(client, src, g, code, state):
    """Handle ONE post group: click/grab → storage → public. Returns #videos."""
    p = g
    their_bot = await client.get_entity(p["bots"][0]) if p["bots"] else None

    # a) videos already inside the post — no click needed
    direct = [m for m in p["direct_docs"] if is_video_doc(m.media)]
    videos = direct
    if not videos and their_bot:
        log("      no direct video — clicking their bot (1 click)")
        videos = await collect_videos_from_bot(client, their_bot, code, state["seen_ids"])
    if not videos:
        alert(f"⚠️ No video for code {code[:20]} (post #{p['post_id']})")
        return 0

    # b) SERVER-SIDE COPY: re-send the received media directly to storage
    #    (no download, no upload — instant, Telegram does the copy internally)
    for i, v in enumerate(videos, 1):
        try:
            await client.send_file(STORAGE_CHANNEL_ID, v.media,
                                   caption=code, supports_streaming=True)
        except FloodWaitError as e:
            log(f"      FloodWait {e.value}s — sleeping...")
            await asyncio.sleep(e.value + 5)
            await client.send_file(STORAGE_CHANNEL_ID, v.media,
                                   caption=code, supports_streaming=True)
        log(f"      video {i}: copied server-side (no download) ✅")
        await asyncio.sleep(2)
    # file_id capture happens automatically by the online Worker webhook
    state.setdefault("files", {})[code] = "captured-by-worker"
    log(f"      {len(videos)} video(s) in storage — Worker records file_id(s) online")

    # c) repost album + our link to the public channel
    cap = our_caption(p["text"], code)
    paths = []
    for ph in p["photos"]:
        paths.append(await client.download_media(ph, file=os.path.join(TMP, "p")))
    if paths:
        await client.send_file(PUBLIC_CHANNEL_ID, paths, caption=cap)
    else:
        await client.send_message(PUBLIC_CHANNEL_ID, cap)
    for path in paths:
        try:
            os.remove(path)
        except OSError:
            pass
    log(f"      reposted to public channel ✅ (post #{p['post_id']})")
    return len(videos)


async def main():
    os.makedirs(TMP, exist_ok=True)
    client = make_client()
    await client.connect()
    if not await client.is_user_authorized():
        alert("❌ Leech: burner not logged in.")
        sys.exit(1)
    me = await client.get_me()
    log(f"Connected: {me.first_name} (id {me.id})")

    state = {"seen_ids": set(), "files": {}, "offset": None}
    known = await known_codes(client)
    log(f"Already in storage: {len(known)} code(s)")

    src, groups = await scan_source(client)
    new_groups = []
    for g in groups:
        p = parse_group(g)
        if p["codes"] and not (set(p["codes"]) & known):
            new_groups.append(p)
    # oldest first, cap per run
    new_groups = [g for g in new_groups if g["codes"]][:MAX_POSTS_PER_RUN]
    log(f"New posts to process this run: {len(new_groups)}")

    done = 0
    for i, p in enumerate(new_groups, 1):
        code = p["codes"][0]
        log(f"\n[{i}/{len(new_groups)}] post #{p['post_id']} code {code[:25]}...")
        try:
            n = await process_group(client, src, p, code, state)
            done += n
        except FloodWaitError as e:
            log(f"      FloodWait {e.value}s — pausing run")
            await asyncio.sleep(e.value + 10)
        except Exception as e:
            log(f"      ⚠️ error on post #{p['post_id']}: {type(e).__name__}: {e}")
            alert(f"⚠️ Leech error on post #{p['post_id']}: {e}")
        if i < len(new_groups):
            pause = random.randint(PAUSE_MIN, PAUSE_MAX)
            log(f"      pausing {pause}s (human-like)...")
            await asyncio.sleep(pause)

    log(f"\n=== RUN COMPLETE === {len(new_groups)} posts, {done} video(s) processed")
    if new_groups:
        bot_api("sendMessage", {
            "chat_id": OWNER_USER_ID,
            "text": f"✅ Leech run: {len(new_groups)} posts, {done} videos stored & reposted."})
    await client.disconnect()


import sys
if __name__ == "__main__":
    asyncio.run(main())
