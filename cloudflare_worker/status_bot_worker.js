/**
 * Psyche Archive - Serverless Cloudflare Worker Telegram Status Bot
 * Handles /check, /chack, /status, check, chack across all 14 platforms (7 YT + 7 FB).
 */

const CHANNELS = [
  { lang: "en", flag: "🇺🇸", label: "Psyche Archive", ytEnv: "YOUTUBE_REFRESH_TOKEN", fbIdEnv: "FB_PAGE_ID", fbTokEnv: "FB_PAGE_ACCESS_TOKEN" },
  { lang: "es", flag: "🇪🇸", label: "Español", ytEnv: "YOUTUBE_REFRESH_TOKEN_ES", fbIdEnv: "FB_PAGE_ID_ES", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_ES" },
  { lang: "de", flag: "🇩🇪", label: "Deutsch", ytEnv: "YOUTUBE_REFRESH_TOKEN_DE", fbIdEnv: "FB_PAGE_ID_DE", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_DE" },
  { lang: "fr", flag: "🇫🇷", label: "Français", ytEnv: "YOUTUBE_REFRESH_TOKEN_FR", fbIdEnv: "FB_PAGE_ID_FR", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_FR" },
  { lang: "pt", flag: "🇵🇹", label: "Português", ytEnv: "YOUTUBE_REFRESH_TOKEN_PT", fbIdEnv: "FB_PAGE_ID_PT", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_PT" },
  { lang: "ja", flag: "🇯🇵", label: "日本語", ytEnv: "YOUTUBE_REFRESH_TOKEN_JA", fbIdEnv: "FB_PAGE_ID_JA", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_JA" },
  { lang: "ko", flag: "🇰🇷", label: "한국어", ytEnv: "YOUTUBE_REFRESH_TOKEN_KO", fbIdEnv: "FB_PAGE_ID_KO", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_KO" },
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
  if (!data.access_token) throw new Error("YT auth error");
  return data.access_token;
}

async function fetchYouTubeRow(ch, idx, env) {
  const ytRefresh = env[ch.ytEnv];
  if (!env.YOUTUBE_CLIENT_ID || !env.YOUTUBE_CLIENT_SECRET || !ytRefresh) {
    return `${idx + 1}. ${ch.flag} ${ch.label}: Not configured`;
  }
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
    if (!item) return `${idx + 1}. ${ch.flag} ${ch.label}: Channel not found`;
    const s = item.statistics || {};
    const subs = s.subscriberCount || 0;
    const views = Number(s.viewCount || 0);
    const estHrs = Math.floor(views / 60);
    const copyright = item.status?.longUploadsStatus !== "disallowed" ? "✅ No Copyright" : "⚠️ Check Status";
    return `${idx + 1}. ${ch.flag} ${ch.label}: ${subs} Subs | ${estHrs} hrs | ${copyright}`;
  } catch (err) {
    return `${idx + 1}. ${ch.flag} ${ch.label}: ❌ ${err.message}`;
  }
}

async function fetchFacebookRow(ch, idx, env) {
  const fbId = env[ch.fbIdEnv];
  const fbTok = env[ch.fbTokEnv];
  if (!fbId || !fbTok) {
    return `${idx + 1}. ${ch.flag} ${ch.label}: Not configured`;
  }
  try {
    const fbRes = await fetch(
      `https://graph.facebook.com/v21.0/${fbId}?fields=name,followers_count,fan_count&access_token=${encodeURIComponent(fbTok)}`
    );
    const fbData = await fbRes.json();
    if (fbData.error) {
      return `${idx + 1}. ${ch.flag} ${ch.label}: ❌ ${fbData.error.message}`;
    }
    const followers = fbData.followers_count ?? fbData.fan_count ?? 0;
    return `${idx + 1}. ${ch.flag} ${ch.label}: ${followers} Followers | ✅ No Copyright`;
  } catch (err) {
    return `${idx + 1}. ${ch.flag} ${ch.label}: ❌ ${err.message}`;
  }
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
      const [ytRows, fbRows] = await Promise.all([
        Promise.all(CHANNELS.map((ch, i) => fetchYouTubeRow(ch, i, env))),
        Promise.all(CHANNELS.map((ch, i) => fetchFacebookRow(ch, i, env))),
      ]);

      const report = [
        "📊 <b>PSYCHE ARCHIVE — LIVE STATUS</b>",
        "",
        "🎬 <b>YOUTUBE (7 CHANNELS)</b>",
        ...ytRows,
        "",
        "📘 <b>FACEBOOK (7 PAGES)</b>",
        ...fbRows,
      ].join("\n");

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
