import asyncio, json, os, time
from telethon.errors import FloodWaitError
from common import (make_client, SOURCE_CHANNEL_ID, STORAGE_CHANNEL_ID,
                    PUBLIC_CHANNEL_ID, PROJECT_DIR, log)
from leech import (parse_group, our_caption, known_codes, is_copyable_doc,
                   media_label, send_kwargs, TMP)

POSTS = 50
FIRST_WAIT = 55
QUIET = 14
LISTEN_MAX = 180
GAP = 45
ROUND_SLEEP = 180
ROUNDS = 8
STATE = os.path.join(PROJECT_DIR, "state", "last50.json")


def load_state():
    try:
        with open(STATE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"done": [], "tries": {}}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(st, fh)


def wait_seconds(err):
    import re
    m = re.search(r"wants (\d+)s wait", str(err))
    if m:
        return int(m.group(1))
    return int(getattr(err, "seconds", 0) or 0)


async def copy_to_storage(c, m, code):
    for _ in range(3):
        try:
            await c.send_file(STORAGE_CHANNEL_ID, m.media, caption=code,
                              **send_kwargs(m.media))
            return True
        except FloodWaitError as e:
            w = min(wait_seconds(e), 900)
            log(f"      copy flood {w}s")
            await asyncio.sleep(w + 5)
        except Exception as e:
            log(f"      copy failed: {type(e).__name__}: {e}")
            await asyncio.sleep(3)
    return False


async def collect(c, bot, code):
    start = await c.get_messages(bot, limit=1)
    base = start[0].id if start else 0
    try:
        await c.send_message(bot, f"/start {code}")
    except FloodWaitError as e:
        w = min(wait_seconds(e), 900)
        log(f"   click flood {w}s")
        await asyncio.sleep(w + 5)
        await c.send_message(bot, f"/start {code}")
    seen, copied = set(), 0
    t0, last_new = time.time(), 0.0
    while True:
        await asyncio.sleep(2)
        got = await c.get_messages(bot, min_id=base, limit=200)
        for m in reversed(got):
            if m.out or m.id in seen:
                continue
            seen.add(m.id)
            if is_copyable_doc(m.media):
                if await copy_to_storage(c, m, code):
                    copied += 1
                    last_new = time.time()
                    log(f"      <- {media_label(m.media)} {copied}")
        el = time.time() - t0
        if copied == 0 and el > FIRST_WAIT:
            break
        if copied and time.time() - last_new > QUIET:
            break
        if el > LISTEN_MAX:
            break
    return copied


async def post_poster(c, p, code, n):
    paths = []
    for ph in p["photos"]:
        try:
            paths.append(await c.download_media(ph, file=os.path.join(TMP, "p")))
        except Exception as e:
            log(f"   poster photo failed: {type(e).__name__}: {e}")
    cap = our_caption(p["text"], code)
    if paths:
        await c.send_file(PUBLIC_CHANNEL_ID, paths, caption=cap)
    else:
        await c.send_message(PUBLIC_CHANNEL_ID, cap)
    for x in paths:
        try:
            os.remove(x)
        except OSError:
            pass


async def main():
    os.makedirs(TMP, exist_ok=True)
    st = load_state()
    st.setdefault("done", [])
    st.setdefault("tries", {})
    done = set(st["done"])
    c = make_client()
    await c.connect()
    src = await c.get_entity(SOURCE_CHANNEL_ID)
    known = await known_codes(c)
    albums, singles = {}, []
    async for m in c.iter_messages(src, limit=900):
        if m.grouped_id:
            albums.setdefault(m.grouped_id, []).append(m)
        else:
            singles.append([m])
    groups = list(albums.values()) + singles
    groups.sort(key=lambda g: max(x.id for x in g))
    window = [parse_group(g) for g in groups[-POSTS:]]
    log(f"window {len(window)} post(s); done {len(done)}")
    total_ok = total_files = 0
    for rnd in range(1, ROUNDS + 1):
        todo = [p for p in window
                if p["codes"] and p["codes"][0] not in done
                and p["codes"][0] not in known]
        if not todo:
            log("everything in the window is mirrored")
            break
        log(f"--- round {rnd}: {len(todo)} post(s) left")
        for i, p in enumerate(todo, 1):
            code = p["codes"][0]
            pid = p["post_id"]
            bot = await c.get_entity(p["bots"][0])
            log(f"[{i}/{len(todo)}] #{pid} tries={st['tries'].get(str(pid), 0)}")
            try:
                n = await collect(c, bot, code)
            except Exception as e:
                log(f"   error: {type(e).__name__}: {e}")
                n = 0
                if not c.is_connected():
                    log("   reconnecting")
                    await c.connect()
            if n:
                try:
                    await post_poster(c, p, code, n)
                    log(f"   posted #{pid} ({n} file(s))")
                    done.add(code)
                    st["done"] = sorted(done)
                    total_ok += 1
                    total_files += n
                except Exception as e:
                    log(f"   public post failed: {type(e).__name__}: {e}")
            else:
                st["tries"][str(pid)] = st["tries"].get(str(pid), 0) + 1
                log(f"   silent for #{pid}")
            save_state(st)
            await asyncio.sleep(GAP)
        if rnd < ROUNDS:
            log(f"--- sleeping {ROUND_SLEEP}s before the next round")
            await asyncio.sleep(ROUND_SLEEP)
    log(f"=== FINISHED === {total_ok} post(s) this run, {total_files} file(s); {len(done)}/{len(window)} done")
    await c.disconnect()


asyncio.run(main())