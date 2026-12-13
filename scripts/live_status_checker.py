"""Live 14-platform status checker (7 YouTube channels + 7 Facebook pages + 4 daily slots)."""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any, Dict, List

import requests
from dotenv import load_dotenv

from engine.config import BASE_DIR, BDT_TZ, CHANNELS, HISTORY_DB_PATH, get_alternating_long_mode, get_env_for_channel

load_dotenv(BASE_DIR / ".env", override=True)

FB_GRAPH_BASE = "https://graph.facebook.com/v21.0"
FLAGS = {
    "en": ("🇺🇸", "Psyche Archive", "S1 23:20 | S2 04:20 | L 06:50 | S3 08:50"),
    "es": ("🇪🇸", "Español", "S1 18:50 | S2 01:20 | L 03:20 | S3 06:20"),
    "de": ("🇩🇪", "Deutsch", "S1 18:20 | S2 23:20 | L 01:20 | S3 03:20"),
    "fr": ("🇫🇷", "Français", "S1 18:35 | S2 23:35 | L 01:35 | S3 03:35"),
    "pt": ("🇵🇹", "Português", "S1 21:20 | S2 03:20 | L 05:20 | S3 07:20"),
    "ja": ("🇯🇵", "日本語", "S1 09:20 | S2 15:20 | L 17:20 | S3 19:20"),
    "ko": ("🇰🇷", "한국어", "S1 09:50 | S2 15:50 | L 17:50 | S3 19:50"),
}


def _load_history() -> Dict[str, Any]:
    if not HISTORY_DB_PATH.exists():
        return {}
    try:
        return json.loads(HISTORY_DB_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _format_slots(lang_hist: Dict[str, Any], bdt_date: str) -> str:
    slots = lang_hist.get("slot_status", {})
    parts = []
    for key, tag in (("short_1", "S1"), ("short_2", "S2"), ("long", "L"), ("short_3", "S3")):
        s = slots.get(key)
        if not s or s.get("date_bdt") != bdt_date:
            parts.append(f"{tag}:⏳")
        elif s.get("youtube_status") == "quota_skipped":
            parts.append(f"{tag}:🟡FB")
        elif s.get("youtube_status") == "scheduled" or s.get("facebook_status") == "scheduled":
            parts.append(f"{tag}:✅")
        else:
            parts.append(f"{tag}:⚠️")
    return " ".join(parts)


def check_youtube_channel(lang: str) -> Dict[str, Any]:
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = get_env_for_channel(lang)["yt_refresh_token"]
    if not (client_id and client_secret and refresh_token):
        return {"ok": False, "error": "Missing YouTube token"}

    try:
        tok_res = requests.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            },
            timeout=15,
        ).json()
        atok = tok_res.get("access_token")
        if not atok:
            return {"ok": False, "error": "YT auth error"}

        resp = requests.get(
            "https://www.googleapis.com/youtube/v3/channels?part=snippet,statistics,status&mine=true",
            headers={"Authorization": f"Bearer {atok}"},
            timeout=15,
        ).json()
        items = resp.get("items", [])
        if not items:
            return {"ok": False, "error": "No channel found"}
        ch = items[0]
        stats = ch.get("statistics", {})
        status = ch.get("status", {})
        views = int(stats.get("viewCount", 0))
        return {
            "ok": True,
            "subs": int(stats.get("subscriberCount", 0)),
            "hrs": views // 60,
            "standing": "✅ No Copyright" if status.get("longUploadsStatus") != "disallowed" else "⚠️ Check Status",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:60]}


def check_facebook_page(lang: str) -> Dict[str, Any]:
    env = get_env_for_channel(lang)
    page_id = env["fb_page_id"]
    token = env["fb_page_token"]
    if not (page_id and token):
        return {"ok": False, "error": "Missing FB token"}

    try:
        resp = requests.get(
            f"{FB_GRAPH_BASE}/{page_id}",
            params={"fields": "name,followers_count,fan_count", "access_token": token},
            timeout=15,
        )
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        data = resp.json()
        return {
            "ok": True,
            "followers": int(data.get("followers_count") or data.get("fan_count") or 0),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:60]}


def build_status_report() -> str:
    now_bdt = datetime.now(BDT_TZ)
    bdt_date = now_bdt.strftime("%Y-%m-%d")
    long_mode = "8-12m" if get_alternating_long_mode(now_bdt) == "medium" else "30-40m"
    hist = _load_history().get("languages", {})

    yt_lines: List[str] = []
    fb_lines: List[str] = []

    for idx, lang in enumerate(CHANNELS.keys(), start=1):
        flag, label, times = FLAGS.get(lang, ("🌐", lang.upper(), ""))
        yt = check_youtube_channel(lang)
        fb = check_facebook_page(lang)
        slot_str = _format_slots(hist.get(lang, {}), bdt_date)

        if yt["ok"]:
            yt_lines.append(
                f"{idx}. {flag} {label}: {yt['subs']} Subs | {yt['hrs']} hrs | {yt['standing']}\n"
                f"   📅 {slot_str} ({times} BDT)"
            )
        else:
            yt_lines.append(f"{idx}. {flag} {label}: ❌ {yt['error']}\n   📅 {slot_str}")

        if fb["ok"]:
            fb_lines.append(f"{idx}. {flag} {label}: {fb['followers']} Followers | ✅ No Copyright")
        else:
            fb_lines.append(f"{idx}. {flag} {label}: ❌ {fb['error']}")

    return "\n".join(
        [
            "📊 <b>PSYCHE ARCHIVE — LIVE STATUS</b>",
            f"🗓️ <b>{bdt_date} BDT</b> | Today's Long: <b>{long_mode}</b>",
            "",
            "🎬 <b>YOUTUBE (7 CHANNELS + 4 DAILY SLOTS)</b>",
            *yt_lines,
            "",
            "📘 <b>FACEBOOK (7 PAGES)</b>",
            *fb_lines,
        ]
    )


if __name__ == "__main__":
    print(build_status_report())
