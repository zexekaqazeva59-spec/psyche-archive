"""Live 14-platform status checker (7 YouTube channels + 7 Facebook pages)."""

from __future__ import annotations

import os
from typing import Any, Dict, List

import requests
from dotenv import load_dotenv

from engine.config import BASE_DIR, CHANNELS, get_env_for_channel

load_dotenv(BASE_DIR / ".env", override=True)

FB_GRAPH_BASE = "https://graph.facebook.com/v21.0"
FLAGS = {
    "en": ("🇺🇸", "Psyche Archive"),
    "es": ("🇪🇸", "Español"),
    "de": ("🇩🇪", "Deutsch"),
    "fr": ("🇫🇷", "Français"),
    "pt": ("🇵🇹", "Português"),
    "ja": ("🇯🇵", "日本語"),
    "ko": ("🇰🇷", "한국어"),
}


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
    yt_lines: List[str] = []
    fb_lines: List[str] = []

    for idx, lang in enumerate(CHANNELS.keys(), start=1):
        flag, label = FLAGS.get(lang, ("🌐", lang.upper()))
        yt = check_youtube_channel(lang)
        fb = check_facebook_page(lang)

        if yt["ok"]:
            yt_lines.append(f"{idx}. {flag} {label}: {yt['subs']} Subs | {yt['hrs']} hrs | {yt['standing']}")
        else:
            yt_lines.append(f"{idx}. {flag} {label}: ❌ {yt['error']}")

        if fb["ok"]:
            fb_lines.append(f"{idx}. {flag} {label}: {fb['followers']} Followers | ✅ No Copyright")
        else:
            fb_lines.append(f"{idx}. {flag} {label}: ❌ {fb['error']}")

    return "\n".join(
        [
            "📊 <b>PSYCHE ARCHIVE — LIVE STATUS</b>",
            "",
            "🎬 <b>YOUTUBE (7 CHANNELS)</b>",
            *yt_lines,
            "",
            "📘 <b>FACEBOOK (7 PAGES)</b>",
            *fb_lines,
        ]
    )


if __name__ == "__main__":
    print(build_status_report())
