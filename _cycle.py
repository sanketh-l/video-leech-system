import asyncio, time
from common import make_client

CODE = "Z2V0LTEzMTE5NjY4NjE2MjM2ODYwLTEzMTIwNjcyOTU0MzM4"

async def collect(c, bot, base, seconds):
    t0, seen, got = time.time(), set(), []
    while time.time() - t0 < seconds:
        await asyncio.sleep(2)
        async for m in c.iter_messages(bot, min_id=base, reverse=True):
            if m.id in seen: continue
            seen.add(m.id)
            kind = "video" if m.video else ("photo" if m.photo else "text")
            got.append((m.id, kind, (m.raw_text or "")[:55]))
            print("   %4.0fs %-5s %r" % (time.time() - t0, kind, (m.raw_text or "")[:55]), flush=True)
    return got

async def main():
    c = make_client(); await c.connect()
    bot = await c.get_entity("samvidsbot")
    base = 0
    async for m in c.iter_messages(bot, limit=1): base = m.id

    print("PHASE A: ask our bot for the code (as a user would)", flush=True)
    sent = time.time()
    await c.send_message(bot, "/start " + CODE)
    got = await collect(c, bot, base, 90)
    vids = [i for i, k, _ in got if k == "video"]
    print("A: delivered %d video(s), ids %s" % (len(vids), vids), flush=True)

    wait = 690 - (time.time() - sent)
    print("waiting %d s for the 10-minute timer..." % max(0, wait), flush=True)
    await asyncio.sleep(max(0, wait))

    print("PHASE B: are those messages still there?", flush=True)
    left = await c.get_messages(bot, ids=vids)
    alive = sum(1 for m in left if m is not None)
    print("B: %d of %d delivered video messages still exist (0 = all deleted)" % (alive, len(vids)), flush=True)

    print("PHASE C: ask again with the SAME code -> does it come back from storage?", flush=True)
    base2 = 0
    async for m in c.iter_messages(bot, limit=1): base2 = m.id
    await c.send_message(bot, "/start " + CODE)
    got2 = await collect(c, bot, base2, 90)
    vids2 = [i for i, k, _ in got2 if k == "video"]
    print("C: re-delivered %d video(s) from the Worker store" % len(vids2), flush=True)
    await c.disconnect()

asyncio.run(main())
