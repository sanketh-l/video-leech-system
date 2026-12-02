"""Video leech — fast collector (no downloads, only server-side copies).

One run:
  1. Connect as the account in .env.local / GitHub secrets.
  2. Read the next N post groups from the source channel IN CHANNEL ORDER,
     starting after the stored cursor (cursor 0 = start of the channel, so a
     fresh start backfills the whole channel oldest -> newest, exactly the
     order of their channel). The cursor lives in the Worker KV, so a run
     never repeats a post it already handled.
  3. Skip codes already in the storage channel.
  4. Per new post:
       a. video already inside the post  -> use it (no click)
       b. otherwise ONE /start click -> poll their bot chat every 2 s for up
          to ~14 s and grab EVERY video it sends (bundles: up to 6).
       c. copy each video to STORAGE server-side (caption = code) so the
          online Worker records code -> file_id(s).
       d. repost poster album + our link -> PUBLIC channel.
  5. 3-6 s pause between posts.

Their bot answers a *fresh* code in ~6 s. A code it already delivered once
(auto-deleted after 10 min) answers with "Previous Message was Deleted" and
then a store link behind a join-gate — we detect that and skip fast.
"""
import asyncio
import json
import os
import random
import re
import sys
import time

from telethon.errors import FloodWaitError
from telethon.tl.types import MessageMediaDocument, MessageMediaPhoto

from common import (PROJECT_DIR, log, make_client, bot_api, ENV,
                    SOURCE_CHANNEL_ID, STORAGE_CHANNEL_ID, PUBLIC_CHANNEL_ID,
                    OWNER_USER_ID, alert, get_cursor, set_cursor,
                    get_retry, set_retry)

OUR_BOT_USERNAME = "samvidsbot"
TMP = os.path.join(PROJECT_DIR, "tmp")

MAX_POSTS_PER_RUN = int(os.environ.get("MAX_POSTS_PER_RUN")
                        or ENV.get("MAX_POSTS_PER_RUN", "40"))  # posts per run
PAUSE_MIN, PAUSE_MAX = 8, 14    # gap between one finished post and the next click
REPLY_TIMEOUT = 20              # their bot answers in 5-10 s when it is healthy
QUIET_AFTER_VIDEO = 10          # stop once the bundle has gone quiet
RETRY_OLD = os.environ.get("RETRY_OLD", "0") == "1"  # off: new posts only
DRY_RUN = os.environ.get("DRY_RUN", "0") == "1"      # plan only, never touch their bot
DRY_RUN_FROM = int(os.environ.get("DRY_RUN_FROM") or 0)  # plan as if the cursor were here
TOTAL_CAP = 240                 # one code can legitimately carry 80+ files

LINK_RE = re.compile(r"t\.me/([A-Za-z0-9_]+)\?start=([A-Za-z0-9_\-]+)")

# ---------------------------------------------------------------- cooldown gate
# If their bot answers nothing, we must NOT try again on the next tick: that is
# how an account starts looking like a scraper. Each silence buys a longer quiet
# period (3 h -> 6 h -> 12 h -> 24 h), reset the moment a post succeeds. The state
# lives in state/gate.json because every run is a fresh GitHub runner.
GATE_PATH = os.path.join(PROJECT_DIR, "state", "gate.json")
COOL_HOURS = [0, 3, 6, 12, 24]


def gate_read():
    try:
        with open(GATE_PATH, "r", encoding="utf-8") as f:
            g = json.load(f)
        return int(g.get("streak", 0)), int(g.get("until", 0))
    except Exception:
        return 0, 0


def gate_write(streak, until):
    os.makedirs(os.path.dirname(GATE_PATH), exist_ok=True)
    payload = {"streak": streak, "until": until,
               "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    with open(GATE_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f)
        f.write("\n")
    when = time.strftime("%H:%M UTC", time.gmtime(until)) if until else "—"
    log(f"      gate: streak={streak} quiet-until={when}")


def gate_ok():
    if any(gate_read()):
        gate_write(0, 0)


def gate_fail():
    streak, _ = gate_read()
    streak = min(streak + 1, len(COOL_HOURS) - 1)
    gate_write(streak, int(time.time()) + COOL_HOURS[streak] * 3600)


def flood_seconds(e):
    """Telethon puts the wait in .seconds on new versions, .value on old ones."""
    return getattr(e, "seconds", None) or getattr(e, "value", None) or 30


def flood_pause(e, extra=3):
    """Sleep a flood wait, but never park the run for hours."""
    n = flood_seconds(e)
    if n > 240:
        raise RuntimeError(f"Telegram wants {n}s wait — stopping this run")
    return n + extra


def is_video_doc(media):
    if isinstance(media, MessageMediaDocument):
        doc = media.document
        return any(a.__class__.__name__ == "DocumentAttributeVideo"
                   for a in getattr(doc, "attributes", []))
    return False


def is_animation_doc(media):
    """GIFs arrive as documents flagged 'animated'."""
    if isinstance(media, MessageMediaDocument):
        doc = media.document
        return any(a.__class__.__name__ == "DocumentAttributeAnimated"
                   for a in getattr(doc, "attributes", []))
    return False


def is_copyable_doc(media):
    """Videos AND GIFs are mirrored the same way."""
    return is_video_doc(media) or is_animation_doc(media)


def is_photo_media(media):
    return isinstance(media, MessageMediaPhoto)


def is_file_media(media):
    """Anything their bot hands out that we mirror: video, GIF or photo."""
    return is_copyable_doc(media) or is_photo_media(media)


def media_label(media):
    if is_photo_media(media):
        return "photo"
    return "GIF" if is_animation_doc(media) else "video"


def send_kwargs(media):
    return {"supports_streaming": True} if is_video_doc(media) else {}


def text_of(msg):
    return (msg.raw_text or "") if msg else ""


LINK_ANY = re.compile(r"(?:https?://)?(?:t\.me|telegram\.me)/", re.I)


def classify(text):
    """What kind of reply is this? Never follow anything -> we only classify."""
    if not text:
        return "other"
    t = text.lower()
    if "ᴘʀᴇᴠɪᴏᴜs" in text or "previous message" in t:
        return "nag"          # "Previous Message was Deleted"
    if LINK_ANY.search(text):
        # another bot / channel / invite link (e.g. RISK_TAKING_02_bot, t.me/+...)
        return "redirect"
    if "here is your link" in t:
        return "store"        # text-only pointer at their file-store bot
    if "join now" in t or "ᴠᴇʀɪғʏ" in text or "verify" in t:
        return "gate"
    return "other"            # "Fuck off...", copyright notice, etc.


def has_external_button(msg):
    """Inline URL buttons that send people to another bot or channel."""
    for row in (getattr(msg, "buttons", None) or []):
        for b in row:
            url = getattr(b, "url", None)
            if url and LINK_ANY.search(url):
                return True
    return False


STATUS_TEXT = {
    "nag": "their bot: previous delivery expired (nag screen)",
    "store": "their bot: store link instead (needs joining their promo channel)",
    "redirect": "their bot sent another bot/channel link — skipped, not followed",
    "gate": "their bot: join/verify gate",
    "empty": "no reply from their bot",
    "refused": "their bot refuses this code (already used or dead)",
    "no-bot": "no link in the post",
}


async def known_codes(client):
    """Codes already in the storage channel = already processed."""
    seen = set()
    async for m in client.iter_messages(STORAGE_CHANNEL_ID, limit=400):
        cap = text_of(m).strip()
        if cap and " " not in cap:
            seen.add(cap)
    return seen


async def scan_source(client, cursor=0, max_posts=MAX_POSTS_PER_RUN):
    """Next max_posts post groups after `cursor`, oldest first.

    cursor=0 -> start at the very first post of their channel (full mirror in
    their order). Otherwise only posts newer than the cursor are returned.
    """
    src = await client.get_entity(SOURCE_CHANNEL_ID)
    albums, singles = {}, []
    kwargs = {"reverse": True, "limit": 400}
    if cursor:
        kwargs["min_id"] = cursor
    async for m in client.iter_messages(src, **kwargs):
        if m.grouped_id:
            albums.setdefault(m.grouped_id, []).append(m)
        else:
            singles.append([m])
        if len(albums) + len(singles) >= max_posts + 2:
            break
    groups = list(albums.values()) + singles
    groups.sort(key=lambda g: max(x.id for x in g))
    return src, groups[:max_posts]


def group_age_hours(group):
    """How old the post is — a code only stays worth retrying while it is fresh."""
    try:
        newest = max(m.date.timestamp() for m in group if getattr(m, "date", None))
    except ValueError:
        return 99.0
    return (time.time() - newest) / 3600.0


def parse_group(group):
    photos = [m for m in group if isinstance(m.media, MessageMediaPhoto)]
    direct_docs = [m for m in group if isinstance(m.media, MessageMediaDocument)]
    cap = next((m for m in group if text_of(m)), None)
    text = text_of(cap)
    links = LINK_RE.findall(text)
    return {"post_id": max(x.id for x in group), "photos": photos,
            "direct_docs": direct_docs, "text": text,
            "bots": sorted({b for b, _ in links}),
            "codes": sorted({c for _, c in links})}


BOT_URL = f"https://t.me/{OUR_BOT_USERNAME}"


def our_caption(text, code):
    """Their brand and their link both replaced by ours."""
    text = re.sub(r"https://t\.me/[A-Za-z0-9_]+\?start=\S+",
                  f"{BOT_URL}?start={code}", text)
    # "**Premium Insta**" heading -> our bot, so every forwarded post leads to us
    text = re.sub(r"\*{0,2}\s*Premium\s+Insta\s*\*{0,2}", BOT_URL, text, flags=re.I)
    return text


async def newest_id(client, peer):
    async for m in client.iter_messages(peer, limit=1):
        return m.id
    return 0


async def fetch_since(client, peer, baseline, seen):
    out = []
    async for m in client.iter_messages(peer, min_id=baseline, reverse=True):
        if m.id not in seen:
            seen.add(m.id)
            out.append(m)
    return out


async def request_code(client, peer, code, sink=None):
    """Send ONE /start and grab every video the instant their bot sends it."""
    if DRY_RUN:
        log("      DRY RUN — click suppressed")
        return [], "dry", []
    baseline = await newest_id(client, peer)
    try:
        await client.send_message(peer, f"/start {code}")
    except FloodWaitError as e:
        log(f"      FloodWait {flood_seconds(e)}s — waiting")
        await asyncio.sleep(flood_pause(e))
        await client.send_message(peer, f"/start {code}")
    log(f"      clicked /start {code[:22]}...")

    t0 = time.time()
    seen, videos, saw_text, unstored = set(), [], False, []
    last_video = 0.0
    while time.time() - t0 < TOTAL_CAP:
        await asyncio.sleep(2)
        for m in await fetch_since(client, peer, baseline, seen):
            if is_file_media(m.media):
                videos.append(m)
                last_video = time.time()
                doc = getattr(m.media, "document", None)
                mb = doc.size / 1e6 if doc else 0.0
                size = f" ({mb:.1f} MB)" if mb else ""
                label = media_label(m.media)
                if sink is not None and await sink(m):
                    log(f"      <- {label} {len(videos)}{size} — stored")
                else:
                    unstored.append(m)
                    log(f"      <- {label} {len(videos)}{size}")
            elif not m.media:
                text = text_of(m)
                if text.startswith("/start"):
                    continue          # our own request
                if text.strip():
                    saw_text = True   # "Fuck off...." is their normal greeting
                kind = classify(text)
                if kind == "other" and has_external_button(m):
                    kind = "redirect"
                if kind in ("nag", "store", "gate", "redirect") and not videos:
                    return [], kind, []
        if videos and time.time() - last_video >= QUIET_AFTER_VIDEO:
            break
        if not videos:
            # their "Fuck off..." greeting can land seconds before the files,
            # so a bot that has already answered text gets extra slack before
            # we call it a refusal
            limit = REPLY_TIMEOUT + (10 if saw_text else 0)
            if time.time() - t0 >= limit:
                break
    if videos:
        return videos, "ok", unstored
    return [], ("refused" if saw_text else "empty"), []


async def copy_one(client, msg, code):
    """Copy one video into storage the moment it lands. Never waits for a batch."""
    for _ in range(2):
        try:
            await client.send_file(STORAGE_CHANNEL_ID, msg.media, caption=code,
                                   **send_kwargs(msg.media))
            return True
        except FloodWaitError as e:
            log(f"      FloodWait {flood_seconds(e)}s — retrying instant copy")
            await asyncio.sleep(flood_pause(e))
        except Exception as e:
            log(f"      instant copy error: {type(e).__name__}: {e}")
            await asyncio.sleep(2)
    return False


async def store_videos(client, videos, code):
    """Server-side copy into STORAGE (caption = code). No download/upload."""
    stored = 0
    for i, v in enumerate(videos, 1):
        try:
            await client.send_file(STORAGE_CHANNEL_ID, v.media, caption=code,
                                   **send_kwargs(v.media))
            stored += 1
            log(f"      {media_label(v.media)} {i}: copied to storage OK")
        except FloodWaitError as e:
            log(f"      FloodWait {flood_seconds(e)}s — retrying {media_label(v.media)} {i}")
            await asyncio.sleep(flood_pause(e))
            await client.send_file(STORAGE_CHANNEL_ID, v.media, caption=code,
                                   **send_kwargs(v.media))
            stored += 1
            log(f"      video {i}: copied to storage OK")
        await asyncio.sleep(1)
    return stored


async def process_group(client, p, code):
    """One post: get videos -> storage -> public. Returns (count, status)."""
    videos = [m for m in p["direct_docs"] if is_copyable_doc(m.media)]
    status = "direct"
    unstored = list(videos)
    if videos:
        log("      video already in the post — no click needed")
    else:
        if not p["bots"]:
            return 0, "no-bot"
        their_bot = await client.get_entity(p["bots"][0])
        sink = lambda m: copy_one(client, m, code)
        # exactly one click per post — a second request is what overloads their bot
        videos, status, unstored = await request_code(client, their_bot, code, sink)
    if not videos:
        return 0, status

    if unstored:
        log(f"      {len(unstored)} video(s) missed the instant copy — catching up")
        await store_videos(client, unstored, code)
    log(f"      {len(videos)} video(s) in storage — Worker records file_id(s) online")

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
    log(f"      reposted to public channel OK (post #{p['post_id']})")
    return len(videos), "ok"


async def main():
    os.makedirs(TMP, exist_ok=True)
    client = make_client()
    await client.connect()
    if not await client.is_user_authorized():
        alert("❌ Leech: account not logged in.")
        sys.exit(1)
    me = await client.get_me()
    log(f"Connected: {me.first_name} (id {me.id})")

    streak, until = gate_read()
    if until and time.time() < until:
        log(f"Cooling down until {time.strftime('%Y-%m-%d %H:%M', time.gmtime(until))} "
            f"after {streak} silent run(s) — their bot gets no request this run")
        await client.disconnect()
        return

    known = await known_codes(client)
    cursor = DRY_RUN_FROM if (DRY_RUN and DRY_RUN_FROM) else get_cursor()
    where = f"after post #{cursor}" if cursor else "start of their channel"
    log(f"In storage: {len(known)} code(s) | resuming {where}")

    src = await client.get_entity(SOURCE_CHANNEL_ID)
    _, groups = await scan_source(client, cursor)
    retry_ids = get_retry()
    retry_set = set(retry_ids)
    retry_groups = []
    for pid in retry_ids[:8]:
        try:
            near = await client.get_messages(
                src, ids=list(range(max(1, pid - 5), pid + 1)))
        except Exception as e:
            log(f"retry fetch failed for #{pid}: {e}")
            continue
        near = [m for m in near if m is not None]
        if not near:
            continue
        tail = next((m for m in near if m.id == pid), near[-1])
        gid = getattr(tail, "grouped_id", None)
        grp = [m for m in near if getattr(m, "grouped_id", None) == gid] if gid else [tail]
        retry_groups.append(grp or [tail])
        if retry_groups:
            log(f"Retrying {len(retry_groups)} post(s) that refused us earlier")
    log(f"Picked {len(groups)} post(s), oldest first")
    work = [(g, True) for g in retry_groups] + [(g, False) for g in groups]

    if DRY_RUN:
        log("\n=== DRY RUN — no click, no post, nothing sent to their bot ===")
        for g, is_retry in work:
            p = parse_group(g)
            tag = "[retry] " if is_retry else ""
            if not p["codes"]:
                log(f"  {tag}#{p['post_id']}: no bot link — would skip")
            elif p["codes"][0] in known:
                log(f"  {tag}#{p['post_id']}: already mirrored — would skip")
            else:
                n = len(p["direct_docs"])
                if n:
                    log(f"  {tag}#{p['post_id']}: no click — {n} file(s) already in the post")
                else:
                    log(f"  {tag}#{p['post_id']}: would click /start {p['codes'][0]}")
                log("      then copy → storage → posters channel")
        log(f"=== DRY RUN END === {len(work)} post(s) in the plan, 0 request(s) sent")
        await client.disconnect()
        return

    total, skipped, done = 0, [], 0
    refuse_streak = 0
    for i, (g, is_retry) in enumerate(work, 1):
        p = parse_group(g)
        pid = p["post_id"]
        tag = "[retry] " if is_retry else ""
        if not p["codes"]:
            log(f"\n[{i}/{len(work)}] {tag}post #{pid}: no bot link — skipping")
            if not is_retry:
                set_cursor(pid)
            done += 1
            continue
        code = p["codes"][0]
        if code in known:
            log(f"\n[{i}/{len(work)}] {tag}post #{pid}: already mirrored — skipping")
            if not is_retry:
                set_cursor(pid)
            retry_set.discard(pid)
            done += 1
            continue

        log(f"\n[{i}/{len(work)}] {tag}post #{pid} code {code[:26]}...")
        stop, advance = False, True
        try:
            n, status = await process_group(client, p, code)
            if not n and status == "empty":
                log("      their bot said nothing — stopping here (no repeated clicks)")
                gate_fail()
                stop, advance = True, False
            total += n
            if n:
                refuse_streak = 0
                gate_ok()
                known.add(code)
                retry_set.discard(pid)
            else:
                log(f"      SKIP: {STATUS_TEXT.get(status, status)}")
                skipped.append((pid, status))
                if status == "refused" and group_age_hours(g) < 2:
                    retry_set.add(pid)      # fresh code may just be slow — look again
                else:
                    retry_set.discard(pid)
                if status == "refused":
                    refuse_streak += 1
                    if refuse_streak >= 3:
                        log("      refused 3 times in a row — this bot is struggling, ending the run")
                        stop, advance = True, False
        except FloodWaitError as e:
            log(f"      FloodWait {flood_seconds(e)}s — stopping this run")
            stop, advance = True, False
        except Exception as e:
            log(f"      error on post #{pid}: {type(e).__name__}: {e}")
            skipped.append((pid, f"error: {e}"))
            stop, advance = True, False
        if stop:
            log("      will resume from this post next run")
            if advance and not is_retry:
                set_cursor(pid)
            break

        done += 1
        if not is_retry:
            set_cursor(pid)
        if i < len(work):
            pause = random.randint(PAUSE_MIN, PAUSE_MAX)
            log(f"      pausing {pause}s...")
            await asyncio.sleep(pause)

    if retry_set != set(retry_ids):
        set_retry(sorted(retry_set))

    log(f"\n=== RUN COMPLETE === {done} post(s) handled, {total} video(s) stored")
    if skipped:
        lines = [f"• #{pid}: {STATUS_TEXT.get(st, st)}" for pid, st in skipped[:8]]
        more = f"\n…and {len(skipped) - 8} more" if len(skipped) > 8 else ""
        alert("⚠️ Leech run finished with skips:\n" + "\n".join(lines) + more)
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
