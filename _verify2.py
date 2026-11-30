import asyncio, json, urllib.request, re
from common import (make_client, STORAGE_CHANNEL_ID, PUBLIC_CHANNEL_ID,
                    WORKER_URL, worker_token)

def api(path):
    req = urllib.request.Request(WORKER_URL + path,
        headers={"X-Admin-Token": worker_token(), "User-Agent": "video-leech/1.0"})
    return json.load(urllib.request.urlopen(req, timeout=30))

CODE_RE = re.compile(r"start=([A-Za-z0-9_\-]+)")

async def main():
    c = make_client(); await c.connect()
    storage, codes = 0, set()
    async for m in c.iter_messages(STORAGE_CHANNEL_ID):
        if m.action is None:
            storage += 1
            if (m.raw_text or "").strip(): codes.add(m.raw_text.strip())
    pub = []
    async for m in c.iter_messages(PUBLIC_CHANNEL_ID):
        if m.action is not None: continue
        m2 = CODE_RE.search(m.raw_text or "")
        pub.append((m.id, m2.group(1)[:24] if m2 else "-"))
    pub.reverse()
    st = api("/stats")
    wm = api("/admin/watermark")
    print("storage messages:", storage, "| distinct codes:", len(codes))
    print("KV codes:", st["codes"], "| pending deletions:", st["pending_deletions"])
    print("cursor:", wm["watermark"])
    print("public posts:", len(pub), "(oldest first)")
    for mid, code in pub:
        print("   public #%d  code %s" % (mid, code))
    await c.disconnect()

asyncio.run(main())
