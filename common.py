"""Shared config + Telegram client helpers for the video leech system."""
import os
import sys

# Windows consoles often default to cp1252 — force UTF-8 so emoji/✅ don't crash
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
ENV_PATH = os.path.join(PROJECT_DIR, ".env.local")



def load_env(path=ENV_PATH):
    """Parse a simple KEY=VALUE env file (optional — Actions uses OS env vars)."""
    env = {}
    if not os.path.exists(path):
        return env
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                key, _, value = line.partition("=")
                env[key.strip()] = value.strip()
    return env


ENV = load_env()

# OS environment variables win over .env.local (GitHub Actions sets them as secrets)
def _cfg(key):
    return os.environ.get(key) or ENV.get(key)

# Which Telegram account does the clicking: "1" = original, "2" = the spare.
# Switch on GitHub with the repo variable LEECH_ACCOUNT — no code change needed.
ACCOUNT = str(_cfg("ACCOUNT") or "1").strip() or "1"
_SUF = "" if ACCOUNT == "1" else "_" + ACCOUNT


def _acct(key):
    """Account-scoped secret: TELEGRAM_API_ID / TELEGRAM_API_ID_2 ..."""
    val = _cfg(key + _SUF)
    if not val:
        raise SystemExit(f"{key}{_SUF} is missing — account {ACCOUNT} is not configured")
    return val


API_ID = int(_acct("TELEGRAM_API_ID"))
API_HASH = _acct("TELEGRAM_API_HASH")
BOT_TOKEN = _cfg("BOT_TOKEN")
SOURCE_CHANNEL_ID = int(_cfg("SOURCE_CHANNEL_ID"))
STORAGE_CHANNEL_ID = int(_cfg("STORAGE_CHANNEL_ID"))
PUBLIC_CHANNEL_ID = int(_cfg("PUBLIC_CHANNEL_ID"))
OWNER_USER_ID = int(_cfg("OWNER_USER_ID"))
SESSION_STRING = _cfg("SESSION_STRING" + _SUF)  # portable session for GitHub Actions
SESSION_NAME = os.path.join(PROJECT_DIR, "burner" + ("" if ACCOUNT == "1" else ACCOUNT))
WORKER_URL = _cfg("WORKER_URL") or "https://video-leech-bot.sanketh700.workers.dev"


def worker_token():
    """Admin token for the Worker (GitHub secret, else the local token file)."""
    tok = _cfg("WORKER_ADMIN_TOKEN")
    if tok:
        return tok
    try:
        with open(os.path.join(PROJECT_DIR, "webhook_secret.txt"), "r",
                  encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _worker(path, method="GET"):
    import json
    import urllib.request
    req = urllib.request.Request(WORKER_URL + path, method=method, headers={
        "X-Admin-Token": worker_token(),
        "User-Agent": "video-leech/1.0",
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_cursor():
    """Last source post id finished -> 'only new posts' marker."""
    try:
        return int(_worker("/admin/watermark").get("watermark") or 0)
    except Exception as e:
        print(f"[cursor read FAILED: {e}]", flush=True)
        return 0


def set_cursor(post_id):
    try:
        _worker(f"/admin/watermark?v={int(post_id)}", method="POST")
    except Exception as e:
        print(f"[cursor write FAILED: {e}]", flush=True)


def get_retry():
    """Posts whose code refused us -> worth another try on a later run."""
    try:
        return [int(x) for x in (_worker("/admin/retry").get("ids") or [])]
    except Exception as e:
        print(f"[retry read FAILED: {e}]", flush=True)
        return []


def set_retry(ids):
    try:
        v = ",".join(str(int(x)) for x in sorted(set(ids)))
        _worker(f"/admin/retry?v={v}", method="POST")
    except Exception as e:
        print(f"[retry write FAILED: {e}]", flush=True)


def make_client():
    """Create a Telethon client: portable string session (Actions) or local file."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    if SESSION_STRING:
        return TelegramClient(StringSession(SESSION_STRING), API_ID, API_HASH)
    return TelegramClient(SESSION_NAME, API_ID, API_HASH)


def bot_api(method: str, payload: dict, retries: int = 3):
    """Call our bot's Bot API with retries (transient TLS drops happen on runners)."""
    import json
    import time
    import urllib.request
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    data = json.dumps(payload).encode("utf-8")
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers={
                "Content-Type": "application/json",
                "User-Agent": "video-leech/1.0",
            })
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise last


def bot_get_updates(offset=None, timeout=0):
    """Long-poll our bot's updates (used to capture file_ids from storage)."""
    import json
    import urllib.parse
    import urllib.request
    params = {"timeout": timeout}
    if offset:
        params["offset"] = offset
    url = (f"https://api.telegram.org/bot{BOT_TOKEN}/getUpdates?"
           + urllib.parse.urlencode(params))
    with urllib.request.urlopen(url, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def alert(text: str):
    """Send an alert to Sanketh's main account via the bot."""
    try:
        bot_api("sendMessage", {"chat_id": OWNER_USER_ID, "text": text})
        print(f"[alert sent] {text[:80]}")
    except Exception as e:  # never crash a run because of an alert
        print(f"[alert FAILED: {e}] {text[:80]}")


def log(*args):
    print(*args, flush=True)
