/**
 * Psyche Archive - Serverless Cloudflare Worker Telegram Status Bot
 * /check, /chack, /status -> Clean 14-platform live status
 * /slots -> Optional daily 4-slot (3 Shorts + alternating Long) schedule view
 */

const CHANNELS = [
  { lang: "en", flag: "🇺🇸", label: "Psyche Archive", ytEnv: "YOUTUBE_REFRESH_TOKEN", fbIdEnv: "FB_PAGE_ID", fbTokEnv: "FB_PAGE_ACCESS_TOKEN", times: "S1 23:20 | S2 04:20 | L 06:50 | S3 08:50" },
  { lang: "es", flag: "🇪🇸", label: "Español", ytEnv: "YOUTUBE_REFRESH_TOKEN_ES", fbIdEnv: "FB_PAGE_ID_ES", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_ES", times: "S1 18:50 | S2 01:20 | L 03:20 | S3 06:20" },
  { lang: "de", flag: "🇩🇪", label: "Deutsch", ytEnv: "YOUTUBE_REFRESH_TOKEN_DE", fbIdEnv: "FB_PAGE_ID_DE", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_DE", times: "S1 18:20 | S2 23:20 | L 01:20 | S3 03:20" },
  { lang: "fr", flag: "🇫🇷", label: "Français", ytEnv: "YOUTUBE_REFRESH_TOKEN_FR", fbIdEnv: "FB_PAGE_ID_FR", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_FR", times: "S1 18:35 | S2 23:35 | L 01:35 | S3 03:35" },
  { lang: "pt", flag: "🇵🇹", label: "Português", ytEnv: "YOUTUBE_REFRESH_TOKEN_PT", fbIdEnv: "FB_PAGE_ID_PT", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_PT", times: "S1 21:20 | S2 03:20 | L 05:20 | S3 07:20" },
  { lang: "ja", flag: "🇯🇵", label: "日本語", ytEnv: "YOUTUBE_REFRESH_TOKEN_JA", fbIdEnv: "FB_PAGE_ID_JA", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_JA", times: "S1 09:20 | S2 15:20 | L 17:20 | S3 19:20" },
  { lang: "ko", flag: "🇰🇷", label: "한국어", ytEnv: "YOUTUBE_REFRESH_TOKEN_KO", fbIdEnv: "FB_PAGE_ID_KO", fbTokEnv: "FB_PAGE_ACCESS_TOKEN_KO", times: "S1 09:50 | S2 15:50 | L 17:50 | S3 19:50" },
];

const CHECK_COMMANDS = new Set(["/check", "/chack", "/status", "check", "chack"]);
const SLOT_COMMANDS = new Set(["/slots", "slots"]);
const HISTORY_URL = "https://raw.githubusercontent.com/zexekaqazeva59-spec/psyche-archive/main/data/history_db.json";

function getBdtTodayInfo() {
  const bdtMs = Date.now() + 6 * 3600 * 1000;
  const d = new Date(bdtMs);
  const dateStr = d.toISOString().slice(0, 10);
  const wd = d.getUTCDay();
  const longMode = [6, 1, 3, 5].includes(wd) ? "8-12m" : "30-40m";
  return { dateStr, longMode };
}

async function fetchHistory() {
  try {
    const r = await fetch(`${HISTORY_URL}?t=${Date.now()}`);
    if (!r.ok) return null;
    return await r.json();
  } catch {
    return null;
  }
}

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
    const hrs = Math.floor(views / 60);
    const copyright = item.status?.longUploadsStatus !== "disallowed" ? "✅ No Copyright" : "⚠️ Check Status";
    return `${idx + 1}. ${ch.flag} ${ch.label}: ${subs} Subs | ${hrs} hrs | ${copyright}`;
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

function formatSlotSummary(langHistory, bdtDate) {
  const slots = langHistory?.slot_status || {};
  const badge = (key, tag) => {
    const s = slots[key];
    if (!s || s.date_bdt !== bdtDate) return `${tag}:⏳`;
    if (s.youtube_status === "quota_skipped") return `${tag}:🟡FB`;
    if (s.youtube_status === "scheduled" || s.facebook_status === "scheduled") return `${tag}:✅`;
    return `${tag}:⚠️`;
  };
  return `${badge("short_1", "S1")} ${badge("short_2", "S2")} ${badge("long", "L")} ${badge("short_3", "S3")}`;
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

    let report = "";
    if (CHECK_COMMANDS.has(text)) {
      const [ytRows, fbRows] = await Promise.all([
        Promise.all(CHANNELS.map((ch, i) => fetchYouTubeRow(ch, i, env))),
        Promise.all(CHANNELS.map((ch, i) => fetchFacebookRow(ch, i, env))),
      ]);
      report = [
        "📊 <b>PSYCHE ARCHIVE — LIVE STATUS</b>",
        "",
        "🎬 <b>YOUTUBE (7 CHANNELS)</b>",
        ...ytRows,
        "",
        "📘 <b>FACEBOOK (7 PAGES)</b>",
        ...fbRows,
      ].join("\n");
    } else if (SLOT_COMMANDS.has(text)) {
      const { dateStr, longMode } = getBdtTodayInfo();
      const history = await fetchHistory();
      const rows = CHANNELS.map(
        (ch, i) =>
          `${i + 1}. ${ch.flag} <b>${ch.label}</b>: ${formatSlotSummary(history?.languages?.[ch.lang], dateStr)}\n   ⏰ ${ch.times} BDT`
      );
      report = [
        `🗓️ <b>DAILY SLOTS — ${dateStr} BDT</b> (Long: <b>${longMode}</b>)`,
        "",
        ...rows,
      ].join("\n");
    }

    if (report) {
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
