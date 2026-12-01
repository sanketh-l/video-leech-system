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

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return new Response("video-leech worker alive", { status: 200 });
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
    const last = parseInt(await env.KV.get("meta:last_dispatch"), 10) || 0;
    if (now - last < 6 * 60 * 1000) {
      return { skipped: "dispatched-recently" };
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
      await env.KV.put("meta:last_dispatch", String(now));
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

      if (!payload) {
        await tg(env, "sendMessage", {
          chat_id: chatId,
          text: "👋 Tap a link on our channel to get the videos.",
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
// meta:next_due is the earliest wake-up time, capped to a 10-minute heartbeat
// so a missed pointer can never leave files up forever.
const CLEANUP_HEARTBEAT = 600;
const MAX_JOBS_PER_TICK = 3;   // ~11 subrequests per job keeps us under 50

async function runCleanup(env, force) {
  const now = Math.floor(Date.now() / 1000);
  if (!force) {
    const nextDue = parseInt(await env.KV.get("meta:next_due"), 10) || 0;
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
  await env.KV.put("meta:next_due", String(wake));
  if (cleaned) console.log("cleanup: processed " + cleaned + " job(s)");
  return cleaned;
}

function sleep(ms) {
  return new Promise(function (res) { setTimeout(res, ms); });
}
