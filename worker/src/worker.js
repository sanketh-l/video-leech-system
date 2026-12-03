/**
 * Video Leech Bot — Cloudflare Worker (always online)
 *
 *  1. t.me/samvidsbot?start=CODE -> send ALL videos stored for that code
 *  2. after FILE_TTL_SECONDS (default 600 = 10 min) those messages are
 *     deleted and a "deleted, get it again" message with the same link is sent
 *  3. storage channel posts (video + caption=CODE) -> record code -> file_id(s)
 *  4. cron every minute -> runCleanup()
 *
 * Routes: /health  /stats  /admin/purge  /admin/code  /admin/run-cleanup
 */

const DEFAULT_TTL = 600;
// poster channel invite — every new /start is pointed here
const CHANNEL_INVITE = "https://t.me/+RDvytHWbBpA4Nzg1";

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return new Response("video-leech worker alive", {
        status: 200,
        headers: { "X-Next-Due": String(await getNextDue()) },
      });
    }

    if (url.pathname === "/stats") {
      const keys = await listAll(env.KV, "");
      const jobs = keys.filter(function (k) { return k.indexOf("job:") === 0; }).length;
      const codes = keys.filter(function (k) { return k.indexOf("code:") === 0; }).length;
      return json({ codes: codes, pending_deletions: jobs, keys: keys });
    }

    // one-shot maintenance: wipe every code -> files mapping
    if (url.pathname === "/admin/purge") {
      if (!adminOk(request, env)) return forbidden();
      const names = await listAll(env.KV, "");
      for (const name of names) await env.KV.delete(name);
      return json({ deleted: names.length });
    }

    // inspect what the bot will send for a code
    if (url.pathname === "/admin/code") {
      if (!adminOk(request, env)) return forbidden();
      const code = url.searchParams.get("c") || "";
      const data = await env.KV.get("code:" + code, "json");
      return json(data || { files: [] });
    }

    // last mirrored source post id -> "only new posts" marker
    if (url.pathname === "/admin/watermark") {
      if (!adminOk(request, env)) return forbidden();
      if (request.method === "POST") {
        const v = url.searchParams.get("v") || "0";
        await env.KV.put("meta:watermark", v);
        return json({ watermark: parseInt(v, 10) || 0 });
      }
      const v = await env.KV.get("meta:watermark");
      return json({ watermark: v ? parseInt(v, 10) : 0 });
    }

    // posts whose code refused the leech -> retried on a later run
    if (url.pathname === "/admin/retry") {
      if (!adminOk(request, env)) return forbidden();
      if (request.method === "POST") {
        const v = url.searchParams.get("v") || "";
        await env.KV.put("meta:retry", v);
        return json({ ids: parseIds(v) });
      }
      const v = await env.KV.get("meta:retry");
      return json({ ids: parseIds(v || "") });
    }

    // kick a GitHub Actions run right now (the 30-min cron does this too)
    if (url.pathname === "/admin/dispatch") {
      if (!adminOk(request, env)) return forbidden();
      const force = url.searchParams.get("force") === "1";
      return json(await maybeDispatch(env, force));
    }

    // force a sweep now (cron also runs it every minute)
    if (url.pathname === "/admin/run-cleanup") {
      if (!adminOk(request, env)) return forbidden();
      const n = await runCleanup(env, true);
      return json({ cleaned: n });
    }

    // the dashboard page itself carries no data; it asks for the admin token
    if (url.pathname === "/dashboard") {
      return new Response(DASHBOARD_HTML, {
        headers: {
          "Content-Type": "text/html; charset=utf-8",
          "X-Robots-Tag": "noindex",
        },
      });
    }

    if (url.pathname === "/admin/analytics") {
      if (!adminOk(request, env)) return forbidden();
      return json(await analytics(env, url.searchParams.get("day")));
    }

    if (url.pathname === "/webhook" && request.method === "POST") {
      if (env.WEBHOOK_SECRET &&
          request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
        return forbidden();
      }
      const update = await request.json();
      ctx.waitUntil(handleUpdate(update, env));
      return new Response("ok", { status: 200 });
    }

    return new Response("not found", { status: 404 });
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(runCleanup(env));
    ctx.waitUntil(maybeDispatch(env, false));
  }
};

// GitHub cron never fires for this repo, so the Worker cron (which runs every
// minute anyway) starts the Actions run at :00 and :30. If a run is still
// queued or going, it skips instead of stacking runs on top of each other.
const DISPATCH_EVERY_MIN = 30;

async function ghFetch(env, path, init) {
  const opts = init || {};
  const headers = Object.assign({
    "Authorization": "Bearer " + env.GITHUB_TOKEN,
    "Accept": "application/vnd.github+json",
    "User-Agent": "video-leech-worker",
  }, opts.headers || {});
  return fetch("https://api.github.com/repos/" + env.GH_REPO + path,
               Object.assign({}, opts, { headers: headers }));
}

async function maybeDispatch(env, force) {
  if (!env.GITHUB_TOKEN || !env.GH_REPO) return { skipped: "not configured" };
  const now = Date.now();
  if (!force) {
    if (new Date(now).getUTCMinutes() % DISPATCH_EVERY_MIN !== 0) {
      return { skipped: "off-tick" };
    }
  }
  try {
    const runs = await ghFetch(env, "/actions/runs?per_page=1");
    if (runs.ok) {
      const j = await runs.json();
      const run = (j.workflow_runs || [])[0];
      if (run && (run.status === "queued" || run.status === "in_progress")) {
        return { skipped: "run-already-" + run.status };
      }
    }
    const r = await ghFetch(env, "/actions/workflows/leech.yml/dispatches", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ref: "main" }),
    });
    if (r.ok || r.status === 204) {
      console.log("dispatched leech run " + new Date(now).toISOString());
      return { dispatched: true, at: new Date(now).toISOString() };
    }
    const body = (await r.text()).slice(0, 300);
    console.error("dispatch failed " + r.status + " " + body);
    return { dispatched: false, status: r.status, body: body };
  } catch (e) {
    console.error("dispatch error " + e.message);
    return { dispatched: false, error: e.message };
  }
}

function parseIds(v) {
  return v.split(",").map(function (x) { return parseInt(x, 10); })
    .filter(function (n) { return !isNaN(n); });
}

function json(obj) {
  return new Response(JSON.stringify(obj), {
    status: 200, headers: { "Content-Type": "application/json" },
  });
}

function forbidden() {
  return new Response("forbidden", { status: 403 });
}

function adminOk(request, env) {
  if (!env.WEBHOOK_SECRET) return true;
  return request.headers.get("X-Admin-Token") === env.WEBHOOK_SECRET;
}

async function tg(env, method, payload) {
  const url = "https://api.telegram.org/bot" + env.BOT_TOKEN + "/" + method;
  const init = {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  };
  let r = await fetch(url, init);
  // Telegram allows about 30 messages a second in total. A burst of taps can
  // hit that, so wait the retry_after it hands back instead of dropping the file.
  for (let attempt = 0; attempt < 2 && r.status === 429; attempt++) {
    let wait = 1;
    try {
      const j = await r.clone().json();
      wait = (j.parameters && j.parameters.retry_after) || 1;
    } catch (e) {}
    await sleep(Math.min(wait, 10) * 1000);
    r = await fetch(url, init);
  }
  return r;
}

function ttl(env) {
  const n = parseInt(env.FILE_TTL_SECONDS || "", 10);
  return isNaN(n) || n < 30 ? DEFAULT_TTL : n;
}

function botUser(env) {
  return env.BOT_USERNAME || "samvidsbot";
}

const MEDIA_CAPTION = "📥 More videos: https://t.me/samvidsbot";

// Join gate: a link is only served to members of the poster channel, so the
// membership check is the first thing every /start does.
const NOT_MEMBER_TEXT = "🔒 Join our channel first to get the videos:\n" +
  CHANNEL_INVITE +
  "\n\nJoin, then tap the link again.";

async function isMember(env, chatId, userId) {
  if (env.REQUIRE_JOIN === "0") return true;
  const r = await tg(env, "getChatMember", {
    chat_id: chatId,
    user_id: userId,
  });
  const j = await r.json();
  if (!j.ok) {
    // a failed check must never block a paying customer
    console.error("getChatMember failed: " + (j.description || r.status));
    return true;
  }
  const status = j.result && j.result.status;
  return status === "creator" || status === "administrator" || status === "member";
}

async function sendJoinGate(env, chatId) {
  return tg(env, "sendMessage", {
    chat_id: chatId,
    text: NOT_MEMBER_TEXT,
    reply_markup: {
      inline_keyboard: [[{ text: "📢 Join Channel", url: CHANNEL_INVITE }]],
    },
  });
}

function posterChatId(env) {
  return String(env.POSTER_CHAT_ID || "-1006006694288");
}

function isPrivateChat(msg) {
  return !!(msg.chat && typeof msg.chat.id === "number" && msg.chat.id > 0);
}

function storageChatId(env) {
  return Number(env.STORAGE_CHAT_ID);
}

async function listAll(kv, prefix) {
  const names = [];
  let cursor = undefined;
  do {
    const opts = cursor ? { cursor: cursor } : {};
    if (prefix) opts.prefix = prefix;
    const page = await kv.list(opts);
    for (const k of page.keys) names.push(k.name);
    cursor = page.list_complete ? undefined : page.cursor;
  } while (cursor);
  return names;
}

async function handleUpdate(update, env) {
  try {
    // ---- 1. channel_post from the STORAGE channel: record file_ids ----
    const cp = update.channel_post;
    if (cp && cp.chat && Number(cp.chat.id) === storageChatId(env)) {
      const photo = (cp.photo && cp.photo.length) ? cp.photo[cp.photo.length - 1] : null;
      const media = cp.video || cp.animation || cp.document || photo;
      const code = (cp.caption || "").trim();
      if (media && code) {
        const kind = photo ? "photo" : (cp.animation ? "animation" : (cp.video ? "video" : "document"));
        const existing = await env.KV.get("code:" + code, "json") || { files: [] };
        if (!existing.files.some(function (f) { return f.id === media.file_id; })) {
          existing.files.push({ id: media.file_id, type: kind });
        }
        existing.updated_at = new Date().toISOString();
        await env.KV.put("code:" + code, JSON.stringify(existing));
        console.log("stored code=" + code + " total_files=" + existing.files.length);
      }
      return;
    }

    // ---- 2. user clicks the link: /start CODE ----
    const msg = update.message;
    if (msg && msg.text && msg.text.indexOf("/start") === 0) {
      const parts = msg.text.split(" ");
      const payload = parts[1] || "";
      const chatId = msg.chat.id;
      await recordClick(env, update, msg, payload);

      // no join, no video — only checked for real users, not channel previews
      if (isPrivateChat(msg) && msg.from && msg.from.id) {
        const member = await isMember(env, posterChatId(env), msg.from.id);
        if (!member) {
          await sendJoinGate(env, chatId);
          return;
        }
      }

      if (!payload) {
        const who = (msg.from && msg.from.first_name) ? " " + msg.from.first_name : "";
        await tg(env, "sendMessage", {
          chat_id: chatId,
          text: "👋 Hello" + who + "! Welcome to " + botUser(env) + " — your video bot.\n\n" +
            "🎬 For the latest videos, join our channel:\n" + CHANNEL_INVITE + "\n\n" +
            "Tap any video link posted in the channel and I will send it here.",
        });
        return;
      }

      const data = await env.KV.get("code:" + payload, "json");
      if (!data || !data.files || data.files.length === 0) {
        await tg(env, "sendMessage", {
          chat_id: chatId,
          text: "⏳ This video is still being prepared. Please try again in a few minutes!",
        });
        return;
      }

      await deliverBundle(env, chatId, payload, data.files);
    }
  } catch (e) {
    console.error("handleUpdate error:", e.message);
  }
}

async function deliverBundle(env, chatId, code, files) {
  const ids = [];
  let sent = 0;
  for (const f of files) {
    const type = f.type || "document";
    const method = type === "photo" ? "sendPhoto"
      : (type === "video" ? "sendVideo"
      : (type === "animation" ? "sendAnimation" : "sendDocument"));
    const body = { chat_id: chatId };
    body[type] = f.id;
    // caption travels with the media, so a forward carries our bot name too
    if (type !== "animation") body.caption = MEDIA_CAPTION;
    const r = await tg(env, method, body);
    const j = await r.json();
    if (j.ok) {
      sent++;
      ids.push(j.result.message_id);
    }
    await sleep(700);
  }

  if (sent === 0) {
    await tg(env, "sendMessage", {
      chat_id: chatId,
      text: "⚠️ Video file issue — it will be restored soon. Try again later.",
    });
    return;
  }

  // same notice their bot sends
  const mins = Math.max(1, Math.round(ttl(env) / 60));
  const notice = await tg(env, "sendMessage", {
    chat_id: chatId,
    text: "⚠️ Due to copyright issues, your files will be deleted within " +
          mins + (mins === 1 ? " minute." : " minutes."),
  });
  const nj = await notice.json();
  if (nj.ok) ids.push(nj.result.message_id);

  const due = Math.floor(Date.now() / 1000) + ttl(env);
  const key = "job:" + due + ":" + crypto.randomUUID().slice(0, 8);
  await env.KV.put(key, JSON.stringify({ chat: chatId, code: code, ids: ids, due: due }));
  console.log("scheduled deletion for " + code + " in " + ttl(env) + "s (" + ids.length + " msgs)");
}

// KV list requests are a hard free-tier ceiling (1,000 a day) and this cron
// ticks 1,440 times a day, so never list unless a deletion is actually due.
// The wake-up pointer lives in the edge cache, not KV: it is throwaway data and
// KV writes are the scarce free-tier resource (1,000 a day). A cache miss only
// costs one extra list, so it can never leave files up forever.
const NEXT_DUE_URL = "https://video-leech.internal/next-due";
const CLEANUP_HEARTBEAT = 600;

async function getNextDue() {
  try {
    const hit = await caches.default.match(NEXT_DUE_URL);
    if (!hit) return 0;
    return parseInt(await hit.text(), 10) || 0;
  } catch (e) {
    return 0;
  }
}

async function setNextDue(sec) {
  try {
    await caches.default.put(NEXT_DUE_URL, new Response(String(sec), {
      headers: { "Cache-Control": "max-age=86400" },
    }));
  } catch (e) {}
}
const MAX_JOBS_PER_TICK = 3;   // ~11 subrequests per job keeps us under 50

async function runCleanup(env, force) {
  const now = Math.floor(Date.now() / 1000);
  if (!force) {
    const nextDue = await getNextDue();
    if (nextDue > now) return 0;
  }
  const names = await listAll(env.KV, "job:");
  let cleaned = 0;
  let earliest = 0;
  for (const name of names) {
    const due = parseInt(name.split(":")[1], 10);
    if (isNaN(due)) continue;
    if (due > now || cleaned >= MAX_JOBS_PER_TICK) {
      if (!earliest || due < earliest) earliest = due;
      continue;
    }
    let job = null;
    try {
      job = await env.KV.get(name, "json");
    } catch (e) {
      console.error("cleanup: bad job value for " + name + " (" + e.message + ")");
    }
    await env.KV.delete(name);
    if (!job) { cleaned++; continue; }

    for (const id of job.ids || []) {
      await tg(env, "deleteMessage", { chat_id: job.chat, message_id: id });
      await sleep(200);
    }

    if (job.code) {
      await tg(env, "sendMessage", {
        chat_id: job.chat,
        text: "🗑 Previous files were deleted (copyright).\n\nTap below to get them again:",
        reply_markup: {
          inline_keyboard: [[{
            text: "♻️ Click Here",
            url: "https://t.me/" + botUser(env) + "?start=" + job.code,
          }]],
        },
      });
    }
    cleaned++;
  }
  let wake = now + CLEANUP_HEARTBEAT;
  if (earliest && earliest < wake) wake = earliest;
  await setNextDue(wake);
  if (cleaned) console.log("cleanup: processed " + cleaned + " job(s)");
  return cleaned;
}


// ---------------------------------------------------------------- analytics
const IST_OFFSET = 19800;   // every timestamp on the dashboard is IST

function istDay(sec) {
  return new Date((sec + IST_OFFSET) * 1000).toISOString().slice(0, 10);
}

// One KV key per IST day holds that day's clicks. Reads are cheap, writes are
// the scarce free-tier resource, so this costs exactly one write per click.
// Clicks are chained so two people tapping at once cannot overwrite each other.
let clickChain = Promise.resolve();

function recordClick(env, update, msg, code) {
  const next = clickChain
    .then(function () { return recordClickInner(env, update, msg, code); })
    .catch(function () {});
  clickChain = next;
  return next;
}

async function recordClickInner(env, update, msg, code) {
  try {
    const from = msg.from || {};
    const nowMs = Date.now();
    const day = istDay(Math.floor(nowMs / 1000));
    const key = "ev:" + day.replace(/-/g, "");
    const arr = (await env.KV.get(key, "json")) || [];
    const ev = {
      u: (update && update.update_id) || 0,
      t: nowMs,
      uid: from.id || 0,
      un: from.username || "",
      n: [from.first_name, from.last_name].filter(Boolean).join(" "),
      c: code || "",
      ch: (msg.chat && msg.chat.id) || 0,
    };
    // Telegram redelivers an update when it does not get a fast 200: do not count twice
    if (ev.u && arr.some(function (e) { return e.u === ev.u; })) return;
    arr.push(ev);
    if (arr.length > 4000) arr.splice(0, arr.length - 4000);
    await env.KV.put(key, JSON.stringify(arr));
  } catch (e) {
    console.error("recordClick failed: " + e.message);
  }
}

async function analytics(env, dayParam) {
  const nowSec = Math.floor(Date.now() / 1000);
  const today = istDay(nowSec);
  const yesterday = istDay(nowSec - 86400);
  const monthKey = today.slice(0, 7);

  const names = await listAll(env.KV, "ev:");
  const dates = names.map(function (n) { return n.slice(3); }).sort();
  const loaded = await Promise.all(dates.map(async function (d) {
    let events = [];
    try {
      events = (await env.KV.get("ev:" + d, "json")) || [];
    } catch (e) {
      events = [];
    }
    return {
      date: d.slice(0, 4) + "-" + d.slice(4, 6) + "-" + d.slice(6, 8),
      events: Array.isArray(events) ? events : [],
    };
  }));

  const byDate = {};
  const byUser = {};
  const allUsers = new Set();
  let allClicks = 0;
  for (const item of loaded) {
    const set = new Set();
    for (const e of item.events) {
      set.add(e.uid);
      allUsers.add(e.uid);
      allClicks++;
      const u = byUser[e.uid];
      if (!u) {
        byUser[e.uid] = { uid: e.uid, un: e.un, n: e.n, clicks: 1, first: e.t, last: e.t };
      } else {
        u.clicks++;
        if (e.t < u.first) u.first = e.t;
        if (e.t >= u.last) { u.last = e.t; u.un = e.un || u.un; u.n = e.n || u.n; }
      }
    }
    byDate[item.date] = { date: item.date, clicks: item.events.length, users: set.size, set: set };
  }

  let monthClicks = 0;
  const monthUsers = new Set();
  for (const date of Object.keys(byDate)) {
    if (date.slice(0, 7) !== monthKey) continue;
    monthClicks += byDate[date].clicks;
    byDate[date].set.forEach(function (u) { monthUsers.add(u); });
  }

  const days = loaded.map(function (x) {
    return { date: x.date, clicks: byDate[x.date].clicks, users: byDate[x.date].users };
  });

  const sel = (dayParam && /^\d{4}-\d{2}-\d{2}$/.test(dayParam)) ? dayParam : today;
  const selData = loaded.find(function (x) { return x.date === sel; });
  const selEvents = (selData ? selData.events : []).slice();
  const hours = new Array(24).fill(0);
  for (const e of selEvents) {
    const h = Number(new Date((Math.floor(e.t / 1000) + IST_OFFSET) * 1000)
      .toISOString().slice(11, 13));
    hours[h]++;
  }
  selEvents.sort(function (a, b) { return b.t - a.t; });

  const users = Object.keys(byUser).map(function (k) { return byUser[k]; })
    .sort(function (a, b) { return b.clicks - a.clicks; })
    .slice(0, 300);

  const byCode = {};
  for (const item of loaded) {
    for (const e of item.events) {
      const c = e.c || "(no code)";
      const o = byCode[c] || (byCode[c] = { code: c, clicks: 0, users: new Set(), last: 0 });
      o.clicks++;
      o.users.add(e.uid);
      if (e.t > o.last) o.last = e.t;
    }
  }
  const codes = Object.keys(byCode).map(function (k) {
    return { code: k, clicks: byCode[k].clicks, users: byCode[k].users.size, last: byCode[k].last };
  }).sort(function (a, b) { return b.clicks - a.clicks; }).slice(0, 40);

  function stat(date) {
    const d = byDate[date];
    return d ? { clicks: d.clicks, users: d.users } : { clicks: 0, users: 0 };
  }

  return {
    now: nowSec,
    today: today,
    day: sel,
    days: days,
    todayStats: stat(today),
    yesterdayStats: stat(yesterday),
    monthStats: { clicks: monthClicks, users: monthUsers.size },
    allStats: { clicks: allClicks, users: allUsers.size },
    hours: hours,
    users: users,
    codes: codes,
    events: selEvents.slice(0, 500),
  };
}

const DASHBOARD_HTML = `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Leech analytics</title>
<style>
:root{--bg:#0b0d10;--card:#14171c;--line:#242a33;--tx:#e9ecf1;--mut:#8b949e;--acc:#4c8dff}
@media (prefers-color-scheme:light){:root{--bg:#f5f6f8;--card:#fff;--line:#e2e5e9;--tx:#111418;--mut:#5b636e;--acc:#2f6fed}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.45 -apple-system,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1040px;margin:0 auto;padding:26px 18px 70px}
h1{font-size:21px;margin:0;letter-spacing:-.01em}
h2{font-size:11px;letter-spacing:.12em;text-transform:uppercase;color:var(--mut);font-weight:600;margin:0 0 10px}
.muted{color:var(--mut)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:12px;margin:20px 0 4px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.k-l{font-size:10.5px;letter-spacing:.09em;text-transform:uppercase;color:var(--mut)}
.k-v{font-size:27px;font-weight:650;margin-top:7px;letter-spacing:-.02em}
.k-s{font-size:12px;color:var(--mut);margin-top:1px}
section{margin:28px 0}
.bars{display:flex;align-items:flex-end;gap:3px;height:130px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 10px 6px}
.col{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;height:100%;cursor:pointer;min-width:0;max-width:56px}
.bar{width:100%;background:var(--acc);border-radius:3px 3px 0 0;opacity:.8}
.col:hover .bar{opacity:1}
.col.sel .bar{background:#f0883e}
.lbl{font-size:8.5px;color:var(--mut);margin-top:4px;white-space:nowrap}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);border-radius:12px;overflow:hidden}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:10.5px;text-transform:uppercase;letter-spacing:.07em;color:var(--mut);font-weight:600}
tr:last-child td{border-bottom:0}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px;color:var(--mut)}
.row{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.login{max-width:380px;margin:14vh auto;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:22px}
input{width:100%;padding:10px 12px;border-radius:9px;border:1px solid var(--line);background:var(--bg);color:var(--tx);font-size:13px;margin:12px 0}
button{padding:8px 14px;border-radius:9px;border:1px solid var(--line);background:var(--acc);color:#fff;font-size:13px;cursor:pointer}
button.ghost{background:transparent;color:var(--tx)}
.err{color:#f85149;font-size:12px;min-height:16px;margin:6px 0 0}
.code{font-family:ui-monospace,monospace;font-size:11.5px;color:var(--mut);max-width:190px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
</style></head>
<body>
<div class="login" id="login">
  <h1>Leech analytics</h1>
  <p class="muted" style="margin:8px 0 0;font-size:13px">Paste the admin token to open the dashboard.</p>
  <input id="tok" type="password" placeholder="admin token" autocomplete="off">
  <button id="open">Open dashboard</button>
  <p class="err" id="err"></p>
</div>

<div class="wrap" id="app" hidden>
  <div class="row">
    <div>
      <h1>Leech analytics</h1>
      <p class="muted" style="margin:4px 0 0;font-size:12.5px" id="sub">loading…</p>
    </div>
    <div class="row" style="gap:8px">
      <button class="ghost" id="today">Today</button>
      <button id="refresh">Refresh</button>
    </div>
  </div>

  <div class="kpis" id="kpis"></div>

  <section>
    <h2>Daily clicks</h2>
    <div class="bars" id="chart"></div>
  </section>

  <section>
    <h2 id="hourTitle">By hour (IST)</h2>
    <div class="bars" id="hours" style="height:96px"></div>
  </section>

  <section>
    <h2>People</h2>
    <table id="users"></table>
  </section>

  <section>
    <h2>Links</h2>
    <table id="codes"></table>
  </section>

  <section>
    <div class="row"><h2 id="evTitle">Clicks</h2><button class="ghost" id="csv">Download CSV</button></div>
    <table id="events"></table>
  </section>
</div>

<script>
var token = localStorage.getItem('leech_token') || '';
var selDay = null;
var d = null;

function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
function num(n){return String(n).replace(/\B(?=(\d{3})+(?!\d))/g,',');}
function fmt(t){return new Date(t).toLocaleString('en-IN',{timeZone:'Asia/Kolkata',day:'2-digit',month:'short',hour:'2-digit',minute:'2-digit',hour12:true});}
function who(u){
  var name = u.n || '';
  var un = u.un ? '@' + u.un : '';
  var line = name || un || 'unknown';
  if (name && un) line = name + ' · ' + un;
  return esc(line);
}

function showLogin(msg){
  document.getElementById('app').hidden = true;
  document.getElementById('login').hidden = false;
  document.getElementById('err').textContent = msg || '';
  document.getElementById('tok').focus();
}

function load(){
  var q = selDay ? '?day=' + selDay : '';
  fetch('/admin/analytics' + q, { headers: { 'X-Admin-Token': token } })
    .then(function(r){
      if (r.status === 403) { localStorage.removeItem('leech_token'); token=''; throw new Error('Token rejected.'); }
      if (!r.ok) throw new Error('Server said ' + r.status);
      return r.json();
    })
    .then(function(j){ d = j; render(); })
    .catch(function(e){ showLogin(e.message || 'Failed to load.'); });
}

function kpi(label, stats){
  return '<div class="kpi"><div class="k-l">' + label + '</div><div class="k-v">' + num(stats.clicks) +
    '</div><div class="k-s">' + num(stats.users) + (stats.users === 1 ? ' person' : ' people') + '</div></div>';
}

function render(){
  document.getElementById('login').hidden = true;
  document.getElementById('app').hidden = false;
  document.getElementById('sub').textContent = 'All times in IST · updated ' + fmt(d.now * 1000);

  document.getElementById('kpis').innerHTML =
    kpi('Today', d.todayStats) + kpi('Yesterday', d.yesterdayStats) +
    kpi('This month', d.monthStats) + kpi('All time', d.allStats);

  var days = d.days.slice(-30);
  var max = 1;
  for (var i = 0; i < days.length; i++) if (days[i].clicks > max) max = days[i].clicks;
  var html = '';
  for (var j = 0; j < days.length; j++) {
    var x = days[j];
    var h = Math.round(x.clicks / max * 100);
    html += '<div class="col' + (x.date === d.day && d.day !== d.today ? ' sel' : '') + '" data-day="' + x.date + '" title="' +
      x.date + ' — ' + x.clicks + ' clicks · ' + x.users + ' people">' +
      '<div class="bar" style="height:' + (x.clicks ? Math.max(h, 2) : 0) + '%"></div>' +
      '<span class="lbl">' + x.date.slice(8) + '</span></div>';
  }
  document.getElementById('chart').innerHTML = html || '<span class="muted" style="margin:auto">No clicks yet.</span>';

  var bars = '';
  for (var k = 0; k < 24; k++) {
    var hh = Math.round(d.hours[k] / Math.max(1, Math.max.apply(null, d.hours)) * 100);
    bars += '<div class="col" title="' + k + ':00 — ' + d.hours[k] + ' clicks">' +
      '<div class="bar" style="height:' + (d.hours[k] ? Math.max(hh, 2) : 0) + '%"></div>' +
      '<span class="lbl">' + (k % 3 === 0 ? k : '') + '</span></div>';
  }
  document.getElementById('hours').innerHTML = bars;
  document.getElementById('hourTitle').textContent = 'By hour · ' + d.day;

  var u = '<tr><th>Person</th><th>User id</th><th class="num">Clicks</th><th>First</th><th>Last seen</th></tr>';
  for (var m = 0; m < d.users.length; m++) {
    var p = d.users[m];
    u += '<tr><td>' + who(p) + '</td><td class="mono">' + p.uid + '</td><td class="num">' + num(p.clicks) +
      '</td><td class="mono">' + fmt(p.first) + '</td><td class="mono">' + fmt(p.last) + '</td></tr>';
  }
  document.getElementById('users').innerHTML = u +
    (d.users.length ? '' : '<tr><td colspan="5" class="muted">Nobody yet.</td></tr>');

  var c = '<tr><th>Link</th><th class="num">Clicks</th><th class="num">People</th><th>Last click</th></tr>';
  for (var n = 0; n < d.codes.length; n++) {
    var l = d.codes[n];
    c += '<tr><td class="code" title="' + esc(l.code) + '">' + esc(l.code) + '</td><td class="num">' +
      num(l.clicks) + '</td><td class="num">' + num(l.users) + '</td><td class="mono">' + fmt(l.last) + '</td></tr>';
  }
  document.getElementById('codes').innerHTML = c +
    (d.codes.length ? '' : '<tr><td colspan="4" class="muted">No clicks yet.</td></tr>');

  var e = '<tr><th>Time</th><th>Person</th><th>User id</th><th>Chat id</th><th>Code</th></tr>';
  for (var q = 0; q < d.events.length; q++) {
    var z = d.events[q];
    e += '<tr><td class="mono">' + fmt(z.t) + '</td><td>' + who(z) + '</td><td class="mono">' + z.uid +
      '</td><td class="mono">' + z.ch + '</td><td class="code" title="' + esc(z.c) + '">' + esc(z.c) + '</td></tr>';
  }
  document.getElementById('events').innerHTML = e +
    (d.events.length ? '' : '<tr><td colspan="5" class="muted">No clicks on ' + d.day + '.</td></tr>');
  document.getElementById('evTitle').textContent = 'Clicks · ' + d.day + ' (' + d.events.length + ')';
}

document.getElementById('chart').addEventListener('click', function(ev){
  var col = ev.target.closest ? ev.target.closest('.col') : null;
  if (!col || !col.dataset.day) return;
  selDay = col.dataset.day === d.today ? null : col.dataset.day;
  load();
});
document.getElementById('today').addEventListener('click', function(){ selDay = null; load(); });
document.getElementById('csv').addEventListener('click', function(){
  var rows = [['time_ist','user_id','username','name','chat_id','code']];
  for (var i = 0; i < d.events.length; i++) {
    var z = d.events[i];
    rows.push([fmt(z.t), z.uid, z.un, z.n, z.ch, z.c]);
  }
  var csv = rows.map(function(r){
    return r.map(function(v){ return '"' + String(v == null ? '' : v).replace(/"/g, '""') + '"'; }).join(',');
  }).join(String.fromCharCode(13, 10));
  var a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([csv], { type: 'text/csv' }));
  a.download = 'leech-clicks-' + d.day + '.csv';
  a.click();
});
document.getElementById('refresh').addEventListener('click', function(){ load(); });
document.getElementById('open').addEventListener('click', function(){
  var v = document.getElementById('tok').value.trim();
  if (!v) { document.getElementById('err').textContent = 'Token required.'; return; }
  token = v; localStorage.setItem('leech_token', v); load();
});
document.getElementById('tok').addEventListener('keydown', function(e){ if (e.key === 'Enter') document.getElementById('open').click(); });

if (token) { document.getElementById('login').hidden = true; load(); } else { showLogin('Paste the admin token — it is in webhook_secret.txt.'); }
</script>
</body></html>`;

function sleep(ms) {
  return new Promise(function (res) { setTimeout(res, ms); });
}
