/**
 * Video Leech Bot — Cloudflare Worker (always online)
 *
 * Responsibilities:
 *  1. User clicks t.me/samvidsbot?start=CODE  -> send ALL stored videos for that code
 *  2. Storage channel posts (video + caption=CODE) -> record code -> [file_id] in KV
 *  3. /health -> quick status page
 */

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    if (url.pathname === "/health") {
      return new Response("video-leech worker alive", { status: 200 });
    }

    if (url.pathname === "/stats") {
      const keys = [];
      let cursor = undefined;
      do {
        const page = await env.KV.list(cursor ? { cursor } : {});
        keys.push(...page.keys.map(k => k.name));
        cursor = page.list_complete ? undefined : page.cursor;
      } while (cursor);
      return new Response(JSON.stringify({ codes: keys.length, keys }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }

    // one-shot maintenance: wipe every code -> files mapping
    if (url.pathname === "/admin/purge") {
      if (env.WEBHOOK_SECRET && request.headers.get("X-Admin-Token") !== env.WEBHOOK_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const names = [];
      let cursor = undefined;
      do {
        const page = await env.KV.list(cursor ? { cursor } : {});
        names.push(...page.keys.map(k => k.name));
        cursor = page.list_complete ? undefined : page.cursor;
      } while (cursor);
      for (const name of names) await env.KV.delete(name);
      return new Response(JSON.stringify({ deleted: names.length }), {
        status: 200, headers: { "Content-Type": "application/json" },
      });
    }

    // inspect what the bot will send for a code (admin only)
    if (url.pathname === "/admin/code") {
      if (env.WEBHOOK_SECRET && request.headers.get("X-Admin-Token") !== env.WEBHOOK_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const code = url.searchParams.get("c") || "";
      const data = await env.KV.get(`code:${code}`, "json");
      return new Response(JSON.stringify(data || { files: [] }), {
        status: 200, headers: { "Content-Type": "application/json" },
      });
    }

    if (url.pathname === "/webhook" && request.method === "POST") {
      // verify secret header
      if (env.WEBHOOK_SECRET &&
          request.headers.get("X-Telegram-Bot-Api-Secret-Token") !== env.WEBHOOK_SECRET) {
        return new Response("forbidden", { status: 403 });
      }
      const update = await request.json();
      ctx.waitUntil(handleUpdate(update, env));
      return new Response("ok", { status: 200 });
    }

    return new Response("not found", { status: 404 });
  }
};

function tg(env, method, payload) {
  return fetch(`https://api.telegram.org/bot${env.BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

function storageChatId(env) {
  return Number(env.STORAGE_CHAT_ID);
}

async function handleUpdate(update, env) {
  try {
    // ---- 1. channel_post from the STORAGE channel: record file_ids ----
    const cp = update.channel_post;
    if (cp && cp.chat && Number(cp.chat.id) === storageChatId(env)) {
      const media = cp.video || cp.document;
      const code = (cp.caption || "").trim();
      if (media && code) {
        const type = cp.video ? "video" : "document";
        const existing = await env.KV.get(`code:${code}`, "json") || { files: [] };
        // avoid duplicates
        if (!existing.files.some(f => f.id === media.file_id)) {
          existing.files.push({ id: media.file_id, type });
        }
        existing.updated_at = new Date().toISOString();
        await env.KV.put(`code:${code}`, JSON.stringify(existing));
        console.log(`stored code=${code} total_files=${existing.files.length}`);
      }
      return;
    }

    // ---- 2. user clicks: /start CODE in private chat ----
    const msg = update.message;
    if (msg && msg.text && msg.text.startsWith("/start")) {
      const parts = msg.text.split(" ");
      const payload = parts[1] || "";
      const chatId = msg.chat.id;

      if (!payload) {
        // plain START without a code — welcome message
        await tg(env, "sendMessage", {
          chat_id: chatId,
          text: "👋 Send me a video link from our channel, or tap a link in the channel!",
        });
        return;
      }

      const data = await env.KV.get(`code:${payload}`, "json");
      if (!data || !data.files || data.files.length === 0) {
        await tg(env, "sendMessage", {
          chat_id: chatId,
          text: "⏳ This video is still being prepared. Please try again in a few minutes!",
        });
        return;
      }

      // send ALL files of the bundle, small delay between each
      let sent = 0;
      for (const f of data.files) {
        const method = f.type === "video" ? "sendVideo" : "sendDocument";
        const body = { chat_id: chatId };
        body[f.type] = f.id;
        const r = await tg(env, method, body);
        const j = await r.json();
        if (j.ok) sent++;
        await new Promise(res => setTimeout(res, 700));
      }
      // failure count (silent repair for caller)
      if (sent === 0) {
        await tg(env, "sendMessage", {
          chat_id: chatId,
          text: "⚠️ Video file issue — it will be restored soon. Try again later.",
        });
      }
    }
  } catch (e) {
    console.error("handleUpdate error:", e.message);
  }
}
