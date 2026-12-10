/**
 * Psyche Archive - Serverless Cloudflare Worker Telegram Status Bot
 * Handles /check, /chack, /status, check, chack across all 14 platforms (7 YT + 7 FB).
 */

const CHANNELS = [
  { lang: "en", name: "Psyche Archive", ytEnv: "YOUTUBE_REFRESH_TOKEN", fbIdEnv: "FB_PAGE_ID", fbTokEnv: "FB_PAGE_ACCESS_TOKEN" },
  { lang: "es", name: "Psyche Archive Español", ytEnv: "YOUTUBE_REFRESH_TOKEN_ES", fbIdEnv: "FB_PAGE_ID_ES", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_ES" },
  { lang: "de", name: "Psyche Archive Deutsch", ytEnv: "YOUTUBE_REFRESH_TOKEN_DE", fbIdEnv: "FB_PAGE_ID_DE", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_DE" },
  { lang: "fr", name: "Psyche Archive Français", ytEnv: "YOUTUBE_REFRESH_TOKEN_FR", fbIdEnv: "FB_PAGE_ID_FR", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_FR" },
  { lang: "pt", name: "Psyche Archive Português", ytEnv: "YOUTUBE_REFRESH_TOKEN_PT", fbIdEnv: "FB_PAGE_ID_PT", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_PT" },
  { lang: "ja", name: "Psyche Archive 日本語", ytEnv: "YOUTUBE_REFRESH_TOKEN_JA", fbIdEnv: "FB_PAGE_ID_JA", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_JA" },
  { lang: "ko", name: "Psyche Archive 한국어", ytEnv: "YOUTUBE_REFRESH_TOKEN_KO", fbIdEnv: "FB_PAGE_ID_KO", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_KO" },
];

const COMMANDS = new Set(["/check", "/chack", "/status", "check", "chack"]);

async function getYouTubeAccessToken(clientId, clientSecret, refreshToken) {
  const res = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: clientId,
      client_secret: clientSecret,
      refresh_token: refreshToken,
      grant_type: "refresh_token",
    }),
  });
  const data = await res.json();
  if (!data.access_token) throw new Error("YT token refresh failed");
  return data.access_token;
}

async function fetchChannelStatus(ch, env) {
  let ytText = "YT: Not configured";
  const ytRefresh = env[ch.ytEnv];
  if (env.YOUTUBE_CLIENT_ID && env.YOUTUBE_CLIENT_SECRET && ytRefresh) {
    try {
      const accessToken = await getYouTubeAccessToken(
        env.YOUTUBE_CLIENT_ID,
        env.YOUTUBE_CLIENT_SECRET,
        ytRefresh
      );
      const ytRes = await fetch(
        "https://www.googleapis.com/youtube/v3/channels?part=statistics,status&mine=true",
        { headers: { Authorization: `Bearer ${accessToken}` } }
      );
      const ytData = await ytRes.json();
      const item = ytData.items?.[0];
      if (item) {
        const s = item.statistics || {};
        const ok = item.status?.longUploadsStatus !== "disallowed" ? "Good" : "Restricted";
        ytText = `YT: ${s.subscriberCount || 0} subs | ${s.viewCount || 0} views | ${s.videoCount || 0} vids (${ok})`;
      } else {
        ytText = "YT: Channel not found";
      }
    } catch (err) {
      ytText = `YT: ${err.message}`;
    }
  }

  let fbText = "FB: Not configured";
  const fbId = env[ch.fbIdEnv];
  const fbTok = env[ch.fbTokEnv];
  if (fbId && fbTok) {
    try {
      const fbRes = await fetch(
        `https://graph.facebook.com/v21.0/${fbId}?fields=name,followers_count,fan_count&access_token=${encodeURIComponent(fbTok)}`
      );
      const fbData = await fbRes.json();
      if (fbData.error) {
        fbText = `FB: ${fbData.error.message}`;
      } else {
        const followers = fbData.followers_count ?? fbData.fan_count ?? 0;
        fbText = `FB: ${followers} followers`;
      }
    } catch (err) {
      fbText = `FB: ${err.message}`;
    }
  }

  return `<b>${ch.lang.toUpperCase()} — ${ch.name}</b>\n  ${ytText}\n  ${fbText}`;
}

export default {
  async fetch(request, env) {
    if (request.method !== "POST") {
      return new Response("Psyche Archive Status Bot Active", { status: 200 });
    }

    const update = await request.json();
    const msg = update.message || {};
    const chatId = String(msg.chat?.id || "");
    const text = (msg.text || "").trim().toLowerCase();

    if (env.TELEGRAM_CHAT_ID && chatId !== String(env.TELEGRAM_CHAT_ID)) {
      return new Response("Unauthorized chat", { status: 200 });
    }

    if (COMMANDS.has(text)) {
      const rows = await Promise.all(CHANNELS.map((ch) => fetchChannelStatus(ch, env)));
      const report = `<b>Psyche Archive — 14-Platform Live Status</b>\n\n${rows.join("\n")}`;

      await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/sendMessage`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chat_id: chatId,
          text: report.slice(0, 4000),
          parse_mode: "HTML",
          disable_web_page_preview: true,
        }),
      });
    }

    return new Response("OK", { status: 200 });
  },
};
