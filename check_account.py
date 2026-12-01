import asyncio
from common import (make_client, ACCOUNT, SOURCE_CHANNEL_ID,
                    STORAGE_CHANNEL_ID, PUBLIC_CHANNEL_ID)


async def main():
    c = make_client()
    await c.connect()
    me = await c.get_me()
    print(f"account {ACCOUNT}: {me.first_name} id={me.id} @{me.username}")
    for cid, name in ((SOURCE_CHANNEL_ID, "source"),
                      (STORAGE_CHANNEL_ID, "storage"),
                      (PUBLIC_CHANNEL_ID, "posters")):
        try:
            ent = await c.get_entity(cid)
            p = await c.get_permissions(ent, me)
            flags = {k: getattr(p, k) for k in
                     ("is_admin", "is_creator", "post_messages", "delete_messages",
                      "edit_messages", "invite_users") if hasattr(p, k)}
            try:
                msgs = await c.get_messages(ent, limit=1)
                readable = "yes" if msgs is not None else "no"
            except Exception as e:
                readable = f"{type(e).__name__}"
            print(f"{name}: {ent.title} id={ent.id} read={readable} {flags}")
        except Exception as e:
            print(f"{name}: ERROR {type(e).__name__}: {e}")
    await c.disconnect()


asyncio.run(main())