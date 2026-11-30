# VIDEO LEECH SYSTEM — FULL BUILD PLAN

**Project:** Auto-repost videos from a private Telegram channel (with their bot) to our own channel + our own bot, fully automatic and 100% free.
**Owner:** Sanketh · **Date:** 30 Nov 2026 · **Status:** Plan ready — waiting for inputs (see `INPUTS.md`)

---

## 1. WHAT WE ARE BUILDING (one paragraph)

A source channel (private, invite-only) posts entertainment videos like reels: one message containing
an album of posters/thumbnails + a caption with a link like `t.me/TheirBot?start=CODE`. Clicking that
link makes THEIR bot send the video. We build a system that, every 6 hours, wakes up, reads their
channel's new posts, "clicks" those links using a disposable Telegram account, receives the videos,
stores them in our own private storage channel, and reposts the same album + movie/title text to OUR
channel with OUR bot's link. Users who click OUR link get the video from our bot, as a streamable
Telegram **video** (not a file download). Total cost: ₹0. No VPS — ever.

---

## 2. THE ARCHITECTURE

```
[THEIR CHANNEL]  (private — we are inside it)
      │  new post: album + caption with t.me/TheirBot?start=CODE
      ▼
[BURNER ACCOUNT]  (Telethon script, runs on GitHub Actions every 6 h)
      │  1. detects new post (album + code)
      │  2. sends /start CODE to their bot   ← the "click"
      │  3. their bot: "processing..." typing → sends VIDEO
      │  4. downloads video (small, few MB) to the temp machine
      │  5. uploads video → [OUR STORAGE CHANNEL] with caption = code
      │  6. downloads posters, uploads album → [OUR CHANNEL]
      │     caption = same title text + OUR link t.me/OurBot?start=CODE
      │  7. alerts Sanketh via Telegram if anything needs attention
      ▼
[OUR STORAGE CHANNEL]  (private; OUR BOT is admin)
      │  our bot receives each video post (channel_post update)
      ▼
[CLOUDFLARE WORKER — our bot's brain]  (free tier)
      │  sees video + caption code → saves  code → file_id  in KV
      ▼
[USER CLICKS OUR LINK] → Worker looks up code in KV → sendVideo(file_id)
      → user gets the streamable video, same experience as their bot
```

**Key properties**
- Our Worker NEVER touches their bot — only the burner does.
- Our channel posts look identical to theirs (album of posters + title text + link).
- Their codes never expire → links in our channel stay valid forever.
- Everything missed while asleep is picked up next run. Nothing is lost, only delayed.

---

## 3. COMPONENTS — WHAT, WHERE, WHY

### A. Burner account (the worker bee)
- A **disposable SIM** registered as a normal Telegram account (NOT Sanketh's main number).
- Given a normal-looking profile (photo, ordinary username) because it joins their private
  channel and their admins can see who joined.
- Member of: their private channel (joined via their auto-request-acceptor bot),
  our storage channel (admin, so it can upload), our public channel (admin, so it can post).
- Holds a **Telethon session** = the logged-in key. Lives encrypted in GitHub Secrets.

### B. The leech script (Python + Telethon) — runs on GitHub Actions
One file, `leech.py`. Each run does:

1. **Connect** with the burner session (decrypted from secret in memory).
2. **Scan** the last ~30 posts of their channel. For each post not yet processed:
   - Extract the album (all posters) + caption + the `?start=CODE` link.
   - Skip if the code already exists in our storage channel (state check, see D).
3. **For each new code** (with random 30–90 s delays between, human-like):
   - Send `/start CODE` to their bot.
   - Ignore the "processing"/typing messages; wait for the **video** message.
   - If instead it replies with the **verify screen** → alert Sanketh, mark code pending, move on.
   - Download the video to the temp machine (few MB — fast).
   - Upload it to our storage channel with caption exactly = the code.
4. **Repost to our channel**: download the album posters, upload them as an album with the
   original title text, plus our link line: `▶️ Watch: t.me/OurBot?start=CODE`.
5. **Heartbeat**: if nothing new for a long time, no alert needed; but if the run FAILS to
   connect/find the channel, alert Sanketh immediately.
6. Save nothing on disk between runs — state lives in the storage channel (see D).

Safety rules baked in:
- Handle Telegram `FloodWait` (sleep exactly as long as Telegram says, then retry).
- Cap: process at most N videos per run (e.g. 15) so a backlog never floods.
- All actions spaced with random delays. The burner behaves like a slow human.

### C. GitHub Actions (the 6-hour alarm clock) — free
- Workflow file runs on a cron schedule (every 6 h; adjustable 2–6 h, still free).
- Free minutes: ~4 runs/day × ~3 min ≈ 360–400 min/month vs 2,000 free — huge headroom.
- Runs may start 10–15 min late sometimes — harmless (batch design).
- Secrets stored in the repo: encrypted Telethon session, api_id, api_hash, bot token, all IDs.
  Session is encrypted with a password only Sanketh knows, so even a leak is useless without it.

### D. State: our storage channel IS the database
No database needed (Sanketh prefers stateless). The code→video mapping is *self-evident*:
- Every video sits in the storage channel with its code as the caption.
- The script checks "does this code already exist in storage?" by searching the channel.
- The Worker indexes every video post that arrives (below). Duplicates self-skip.

### E. Cloudflare Worker (our bot's brain) — free tier, already have CF account
A new Worker (separate from the forward-name-remover bot) with a webhook that handles:

1. **`/start CODE` from users** (deep-link clicks):
   - Look up code in Workers KV → if found → `sendVideo(file_id)` (streamable, not document).
   - If not found → friendly "video coming soon, try again in a bit" message.
   - Optional: "🎬 More videos" button to our channel.
2. **`channel_post` from the storage channel** (bot is admin, gets every post):
   - New video with caption code → save `code → {file_id, type:video}` in KV.
3. **Health**: a tiny endpoint Sanketh can open to see codes stored / last activity.

Workers KV free tier: 100k reads/day, 1k writes/day. We use a few dozen/day. Fine forever.

### F. Alerts to Sanketh (via his main account — read-only for the system)
The bot token is used to send plain messages to Sanketh's user ID:
- ⚠️ "Their bot wants verification — AroLinks time" (the 12-hr habit trigger)
- ⚠️ Burner couldn't connect / got kicked / FloodWait loop
- ✅ Optional daily summary: "Today: 12 videos posted"

His main account never sends anything anywhere — it only *receives* alerts.

---

## 4. DATA FLOW — ONE VIDEO, END TO END

1. Their channel: new post — 3 posters, caption "Title... t.me/TheirBot?start=abc123".
2. Within ≤6 h, Actions wakes up. Burner sees the post (it's a member).
3. Burner sends `/start abc123` to their bot.
4. Their bot: "processing..." → sends the video.
5. Burner downloads it (few MB), uploads to our storage channel, caption = `abc123`.
6. Our bot (admin there) receives the post → stores `abc123 → file_id` in KV.
7. Burner uploads the 3 posters as an album to our channel, caption = same title +
   `▶️ Watch: t.me/OurBot?start=abc123`.
8. A user clicks our link → our bot sends the video (streamable). Done.
9. Our channel looks exactly like theirs, but every link goes to OUR bot.

---

## 5. ONE-TIME SETUP — WHAT SANKETH DOES MANUALLY (with help at each step)

In order. Each step is minutes.

1. **Get a burner SIM** (₹100–200) → register a new Telegram account on it. Never use it personally.
2. **Join their private channel** with the burner via their join-request bot; confirm auto-accept.
3. **api_id + api_hash** from my.telegram.org (log in — main account fine for this, it's just
   app credentials, no session risk) → provide to me.
4. **Create our bot** in @BotFather (new bot, new token) → provide the token.
5. **Create our private STORAGE channel** → add BOTH our bot (admin: all except invite) and the
   burner (admin: post messages) → provide channel ID/username.
6. **Our public channel** (new or existing) → add the burner as admin (post messages)
   and our bot as admin (optional, for stats) → provide channel ID/username.
7. **Sanketh's own user ID** (via @userinfobot or similar) → for alerts.
8. **A GitHub account** (free) if not already having one — I will guide repo creation, or he
   provides a fine-grained token and I set everything up via API.
9. **One-time login**: on Sanketh's PC we run the script once; he types the login code Telegram
   sends the burner; we save the encrypted session → upload to GitHub Secrets. PC never needed again.

---

## 6. BUILD ORDER (what I do when inputs arrive)

1. `leech.py` + config from inputs → **dry-run test locally on Sanketh's PC** (connect, read
   their channel, print found posts — no clicking yet). He confirms the posts look right.
2. One real video end-to-end on PC: /start → download → storage → KV → repost album.
3. Worker: webhook + KV + sendVideo → deploy with `wrangler` → test click from Sanketh's phone.
4. GitHub repo + Actions workflow + secrets → let cron take over → watch 2–3 runs.
5. Alerts wiring + heartbeat + verify-detection.
6. Optional: back-catalog import script (slow-drip old posts, e.g. 20/day for a week) so the
   channel starts full. Uses the same code path, just walks older posts.
7. Handover: I test everything live, report in plain English, and document the 2 manual habits
   (12-hr verify; glance at alerts).

## 7. TESTING CHECKLIST (before calling it done)

- [ ] Album post with multiple posters → detected correctly, all posters extracted
- [ ] One code per post → one video per code, no duplicates ever reposted
- [ ] "Processing" message ignored, video captured, sent as VIDEO not document
- [ ] Our channel post: album + title + our link, visually matching theirs
- [ ] User click → video plays streamably (test on phone)
- [ ] Verify screen detected → alert arrives on Sanketh's main account
- [ ] Missed run → next run sweeps everything (simulate: disable 12 h, re-enable)
- [ ] FloodWait handled without crash
- [ ] Burner ban/kick simulated → alert fires

## 8. HONEST LIMITS & RISKS

- If their bot gets paid-only someday, leeching stops (manual decision then).
- Their channel could change format/link style → small script update needed.
- Burner ban risk exists but is minimized: light volume, random delays, real-looking profile.
  If banned: new ₹150 SIM, re-login, new session secret, 10 minutes total.
- Their admin could kick the burner from the channel → heartbeat alert catches it fast;
  re-join via their auto-acceptor.
- Content legality: same gray zone as the whole ecosystem; Telegram removes channels on
  copyright complaints. Accept the risk; keep our channel name free of trademarks.

## 9. TOTAL COST — FOREVER

| Item | Cost |
|---|---|
| GitHub Actions (leech runs) | $0 (well inside free tier) |
| Cloudflare Worker + KV (user-facing bot) | $0 |
| Burner SIM | ₹150 once (+ replaceable) |
| Storage channel, our channel, bot, alerts | $0 (Telegram) |
| VPS | NEVER — banned word in this project |
