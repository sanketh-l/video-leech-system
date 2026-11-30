import asyncio, json, os, re, time
from telethon.errors import FloodWaitError
from common import (make_client, SOURCE_CHANNEL_ID, STORAGE_CHANNEL_ID,
                    PUBLIC_CHANNEL_ID, PROJECT_DIR, log)
from leech import (parse_group, our_caption, known_codes, is_copyable_doc,
                   media_label, send_kwargs, TMP)

POSTS = 50
LISTEN_MAX = 95
QUIET = 13
FIRST_WAIT = 45
PAUSE = 8
STATE = os.path.join(PROJECT_DIR, "state", "last50.json")


def load_state():
    try:
        with open(STATE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"done": []}


def save_state(st):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(st, fh)


def wait_seconds(err):
    m = re.search(r"wants (\d+)s wait", str(err))
    if m:
        return int(m.group(1))
    return int(getattr(err, "seconds", 0) or 0)


async def copy_to_storage(c, m, code):
    for attempt in range(3):
        try:
            await c.send_file(STORAGE_CHANNEL_ID, m.media, caption=code,
                              **send_kwargs(m.media))
            return True
        except FloodWaitError as e:
            w = min(wait_seconds(e), 900)
            log(f"      copy flood {w}s — waiting")
            await asyncio.sleep(w + 5)
        except Exception as e:
            log(f"      copy failed: {type(e).__name__}: {e}")
            await asyncio.sleep(3)
    return False


async def click_and_collect(c, bot, code):
    start = await c.get_messages(bot, limit=1)
    base = start[0].id if start else 0
    for attempt in range(3):
        try:
            await c.send_message(bot, f"/start {code}")
            break
        except FloodWaitError as e:
            w = min(wait_seconds(e), 900)
            log(f"   click flood {w}s — waiting")
            await asyncio.sleep(w + 5)
        except Exception as e:
            log(f"   click failed: {type(e).__name__}: {e}")
            await asyncio.sleep(5)
    seen = set()
    copied = 0
    t0 = time.time()
    last_new = 0.0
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


async def main():
    os.makedirs(TMP, exist_ok=True)
    st = load_state()
    done = set(st.get("done", []))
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
    last = groups[-POSTS:]
    log(f"window: {len(last)} post(s); already stored {len(known)} code(s)")
    ok = vids = skipped = 0
    for i, g in enumerate(last, 1):
        p = parse_group(g)
        pid = p["post_id"]
        if not p["codes"]:
            log(f"[{i}/{len(last)}] #{pid}: no link — skip")
            skipped += 1
            continue
        code = p["codes"][0]
        if code in done:
            log(f"[{i}/{len(last)}] #{pid}: finished earlier")
            skipped += 1
            continue
        if code in known:
            log(f"[{i}/{len(last)}] #{pid}: already in storage")
            done.add(code)
            skipped += 1
            continue
        bot = await c.get_entity(p["bots"][0])
        log(f"[{i}/{len(last)}] #{pid} {p['bots'][0]} code {code[:22]}...")
        try:
            n = await click_and_collect(c, bot, code)
        except Exception as e:
            log(f"   error: {type(e).__name__}: {e}")
            n = 0
        if n:
            paths = []
            for ph in p["photos"]:
                try:
                    paths.append(await c.download_media(ph, file=os.path.join(TMP, "p")))
                except Exception as e:
                    log(f"   poster photo failed: {type(e).__name__}: {e}")
            cap = our_caption(p["text"], code)
            try:
                if paths:
                    await c.send_file(PUBLIC_CHANNEL_ID, paths, caption=cap)
                else:
                    await c.send_message(PUBLIC_CHANNEL_ID, cap)
                for x in paths:
                    try:
                        os.remove(x)
                    except OSError:
                        pass
                log(f"   posted #{pid} ({n} file(s))")
                ok += 1
                vids += n
                done.add(code)
                st["done"] = sorted(done)
                save_state(st)
            except Exception as e:
                log(f"   public post failed: {type(e).__name__}: {e}")
        else:
            log(f"   nothing came back for #{pid}")
            skipped += 1
        await asyncio.sleep(PAUSE)
    log(f"=== DONE === {ok} post(s) mirrored, {vids} file(s), {skipped} skipped")
    await c.disconnect()


asyncio.run(main())