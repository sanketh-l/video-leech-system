# INPUTS I NEED FROM YOU (Sanketh) — before I can build

Checklist — provide these one by one or all at once. I'll tell you exactly how to get each one when you get to it.

## 1. Telegram app credentials (for the burner account's API)
- `api_id` — a number
- `api_hash` — a long string
- How: go to **my.telegram.org** → log in → "API development tools" → create an app (any name) → copy both values.
- This is free, instant, and safe — it's just app credentials, not a login session.

## 2. Our new bot's token
- Create a new bot in **@BotFather** (`/newbot`) → copy the token (looks like `123456:AAExxx...`).
- Name it anything (e.g. "VideoHub Bot"). This bot answers OUR users.

## 3. Their channel — just tell me:
- The channel's name/ID as you know it (or a post link from it — like `https://t.me/c/1234567890/500`).
- If you have the invite link (`t.me/+xxxx`), give me that too — helps for setup/testing.
- **Their bot's username** (from the links, e.g. `@TheirMoviesBot`).

## 4. One sample post link from their channel
- Any ONE post link (the ones with poster + link). I need it to test detection and to
  build the link pattern. Best: one OLD post + one NEW post (proves codes don't expire).

## 5. Our channels
- **Storage channel**: create a new private channel (name anything) → I need its ID or username.
  (Later: you add our bot + burner as admins — I'll guide you exactly.)
- **Your public channel**: the one users will join — new or existing? Give me its ID/username.

## 6. Your own Telegram user ID
- Message **@userinfobot** on Telegram → it replies with your numeric ID (like `123456789`).
- Used only for sending you alerts.

## 7. The verify screen text (small but important)
- Next time their bot shows you the 12-hour AroLinks verify screen, copy/paste me a screenshot
  or the exact text it shows. I need it so the script can *detect* that screen and alert you
  instead of waiting for a video that will never come.

## 8. GitHub account (free) — if you don't have one
- Sign up at github.com → tell me your username.
- I'll need either a fine-grained access token from you (I'll show you exactly which
  checkboxes to tick) OR I guide you click-by-click through 4 minutes of setup.

## 9. The burner account itself
- When you have the SIM registered: log into the burner ONCE on your PC when I say so
  (you type the login code Telegram sends). After that your PC is done forever.
- The burner must join their private channel (via their auto-acceptor) and later be added
  as admin in our two channels — I'll walk you through each click when we reach setup.

---

**Priority order if you want to give things gradually:**
`#2 bot token` + `#6 your user ID` + `#1 api_id/api_hash` first (lets me build & test the Worker),
then `#3/#4/#5` (lets me build the leech script), then `#8/#9` (final wiring).
