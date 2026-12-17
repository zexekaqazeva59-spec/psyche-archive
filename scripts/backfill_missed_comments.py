"""Post 1 localized first comment (duplicate-safe) on already-public YouTube/Facebook videos missing one."""

from __future__ import annotations

import os
import re
from typing import Dict, List

import requests
from dotenv import load_dotenv

from engine.comments_queue import _post_facebook_comment, _post_youtube_comment
from engine.config import BASE_DIR, CHANNELS, get_env_for_channel
from engine.playlists import get_cached_playlist_url
from engine.script_generator import ScriptGenerator

load_dotenv(BASE_DIR / ".env", override=True)

YT_API = "https://www.googleapis.com/youtube/v3"
FB_API = "https://graph.facebook.com/v21.0"


def _parse_dur(d: str) -> int:
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", d or "")
    if not m:
        return 0
    return int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + int(m.group(3) or 0)


def main() -> None:
    sg = ScriptGenerator()
    yt_posted: List[str] = []
    fb_posted: List[str] = []
    skipped_private: List[str] = []

    for lang in CHANNELS.keys():
        cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
        csec = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
        rtok = get_env_for_channel(lang).get("yt_refresh_token", "").strip()
        tok = requests.post(
            "https://oauth2.googleapis.com/token",
            data={"client_id": cid, "client_secret": csec, "refresh_token": rtok, "grant_type": "refresh_token"},
            timeout=15,
        ).json().get("access_token", "")
        if tok:
            hdr = {"Authorization": f"Bearer {tok}"}
            ch = requests.get(f"{YT_API}/channels", headers=hdr, params={"part": "id,contentDetails", "mine": "true"}, timeout=15).json()["items"][0]
            my_cid = ch["id"]
            up_id = ch["contentDetails"]["relatedPlaylists"]["uploads"]
            pl = requests.get(f"{YT_API}/playlistItems", headers=hdr, params={"part": "contentDetails", "playlistId": up_id, "maxResults": 8}, timeout=15).json()
            vids = [x["contentDetails"]["videoId"] for x in pl.get("items", [])]
            vdet = requests.get(f"{YT_API}/videos", headers=hdr, params={"part": "snippet,contentDetails,status", "id": ",".join(vids)}, timeout=15).json().get("items", [])
            pl_url = get_cached_playlist_url(lang)
            for v in vdet[:6]:
                vid = v["id"]
                priv = v["status"].get("privacyStatus")
                if priv != "public":
                    skipped_private.append(f"YT:{lang}:{vid}({priv})")
                    continue
                ct = requests.get(f"{YT_API}/commentThreads", headers=hdr, params={"part": "snippet", "videoId": vid, "maxResults": 50}, timeout=15)
                if ct.status_code != 200:
                    continue
                own_c = sum(
                    1 for th in ct.json().get("items", [])
                    if th["snippet"]["topLevelComment"]["snippet"].get("authorChannelId", {}).get("value", "") == my_cid
                )
                if own_c > 0:
                    continue
                dur = _parse_dur(v["contentDetails"].get("duration", ""))
                title = v["snippet"].get("title", "")
                comment = sg.generate_first_comment(
                    lang=lang,
                    topic=title,
                    title=title,
                    platform="youtube",
                    playlist_url=pl_url if dur > 180 else "",
                )
                res = _post_youtube_comment(lang, vid, comment)
                if res == "ok":
                    yt_posted.append(f"{lang.upper()}:{vid}")
                    print(f"[YT {lang.upper()}] Posted missed comment on {vid} ({'LONG' if dur > 180 else 'SHORT'})")

        # Facebook
        env = get_env_for_channel(lang)
        pid = env["fb_page_id"]
        ptok = env["fb_page_token"]
        if pid and ptok:
            vids = requests.get(f"{FB_API}/{pid}/videos", params={"fields": "id,title,description,published", "limit": 6, "access_token": ptok}, timeout=15).json().get("data", [])
            for v in vids:
                vid = str(v["id"])
                if v.get("published") is False:
                    skipped_private.append(f"FB:{lang}:{vid}(scheduled)")
                    continue
                cm = requests.get(f"{FB_API}/{vid}/comments", params={"fields": "id,from", "limit": 50, "access_token": ptok}, timeout=15).json().get("data", [])
                own_c = sum(1 for c in cm if str((c.get("from") or {}).get("id", "")) == str(pid))
                if own_c > 0:
                    continue
                title = (v.get("title") or v.get("description") or "Psyche Archive")[:100]
                comment = sg.generate_first_comment(lang=lang, topic=title, title=title, platform="facebook")
                res = _post_facebook_comment(lang, vid, comment)
                if res == "ok":
                    fb_posted.append(f"{lang.upper()}:{vid}")
                    print(f"[FB {lang.upper()}] Posted missed comment on {vid}")

    print(f"\nDONE | YT posted: {len(yt_posted)} | FB posted: {len(fb_posted)} | Skipped non-public: {len(skipped_private)}")
    print("YT:", yt_posted)
    print("FB:", fb_posted)
    print("Skipped:", skipped_private)


if __name__ == "__main__":
    main()
