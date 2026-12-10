"""Live 14-platform status checker (7 YouTube channels + 7 Facebook pages)."""

from __future__ import annotations

import os
from typing import Any, Dict, List

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from engine.config import CHANNELS, get_env_for_channel

FB_GRAPH_BASE = "https://graph.facebook.com/v21.0"


def check_youtube_channel(lang: str) -> Dict[str, Any]:
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = get_env_for_channel(lang)["yt_refresh_token"]
    if not (client_id and client_secret and refresh_token):
        return {"ok": False, "error": "Missing YouTube token"}

    try:
        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=client_id,
            client_secret=client_secret,
        )
        creds.refresh(Request())
        yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
        resp = yt.channels().list(part="snippet,statistics,status", mine=True).execute()
        items = resp.get("items", [])
        if not items:
            return {"ok": False, "error": "No channel found"}
        ch = items[0]
        stats = ch.get("statistics", {})
        status = ch.get("status", {})
        return {
            "ok": True,
            "title": ch.get("snippet", {}).get("title", CHANNELS[lang]["brand_name"]),
            "subs": int(stats.get("subscriberCount", 0)),
            "views": int(stats.get("viewCount", 0)),
            "videos": int(stats.get("videoCount", 0)),
            "standing": "Good" if status.get("longUploadsStatus") != "disallowed" else "Restricted",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:80]}


def check_facebook_page(lang: str) -> Dict[str, Any]:
    env = get_env_for_channel(lang)
    page_id = env["fb_page_id"]
    token = env["fb_page_token"]
    if not (page_id and token):
        return {"ok": False, "error": "Missing FB token"}

    try:
        resp = requests.get(
            f"{FB_GRAPH_BASE}/{page_id}",
            params={
                "fields": "name,followers_count,fan_count",
                "access_token": token,
            },
            timeout=15,
        )
        if resp.status_code != 200:
            return {"ok": False, "error": f"HTTP {resp.status_code}"}
        data = resp.json()
        return {
            "ok": True,
            "name": data.get("name", CHANNELS[lang]["brand_name"]),
            "followers": int(data.get("followers_count") or data.get("fan_count") or 0),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:80]}


def build_status_report() -> str:
    lines: List[str] = ["<b>Psyche Archive — 14-Platform Live Status</b>", ""]
    total_yt_subs = 0
    total_yt_views = 0
    total_fb_followers = 0

    for lang, info in CHANNELS.items():
        yt = check_youtube_channel(lang)
        fb = check_facebook_page(lang)

        yt_str = (
            f"YT: {yt['subs']} subs | {yt['views']} views | {yt['videos']} vids ({yt['standing']})"
            if yt["ok"]
            else f"YT: {yt['error']}"
        )
        fb_str = (
            f"FB: {fb['followers']} followers"
            if fb["ok"]
            else f"FB: {fb['error']}"
        )
        if yt["ok"]:
            total_yt_subs += yt["subs"]
            total_yt_views += yt["views"]
        if fb["ok"]:
            total_fb_followers += fb["followers"]

        lines.append(f"<b>{lang.upper()} — {info['brand_name']}</b>\n  {yt_str}\n  {fb_str}")

    lines.extend(
        [
            "",
            f"<b>Totals:</b> YT {total_yt_subs} subs ({total_yt_views} views) | FB {total_fb_followers} followers",
        ]
    )
    return "\n".join(lines)


if __name__ == "__main__":
    print(build_status_report())
