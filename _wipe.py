import asyncio, json, urllib.request
from common import (make_client, STORAGE_CHANNEL_ID, PUBLIC_CHANNEL_ID,
                    WORKER_URL, worker_token)

def purge():
    req = urllib.request.Request(WORKER_URL + "/admin/purge",
        headers={"X-Admin-Token": worker_token(), "User-Agent": "video-leech/1.0"})
    return json.load(urllib.request.urlopen(req, timeout=60))

async def wipe(client, peer, name):
    ids = []
    async for m in client.iter_messages(peer):
        if m.action is None:
            ids.append(m.id)
    print(f"{name}: {len(ids)} message(s) to delete")
    for i in range(0, len(ids), 100):
        await client.delete_messages(peer, ids[i:i + 100], revoke=True)
        await asyncio.sleep(1)
    left = 0
    async for _ in client.iter_messages(peer):
        left += 1
    print(f"{name}: now {left} message(s)")

async def main():
    print("KV purge:", purge())
    c = make_client(); await c.connect()
    await wipe(c, STORAGE_CHANNEL_ID, "storage")
    await wipe(c, PUBLIC_CHANNEL_ID, "public")
    await c.disconnect()

asyncio.run(main())
