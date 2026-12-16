"""Quota-safe duplicate comment cleanup for all 7 YouTube channels and 7 Facebook pages."""

from __future__ import annotations

import os
from typing import Any, Dict, List, Set

import requests
from dotenv import load_dotenv

from engine.config import BASE_DIR, CHANNELS, get_env_for_channel

load_dotenv(BASE_DIR / ".env", override=True)

YT_API_BASE = "https://www.googleapis.com/youtube/v3"
FB_GRAPH_BASE = "https://graph.facebook.com/v21.0"


def _get_yt_token(lang: str) -> str:
    cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    csec = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    rtok = get_env_for_channel(lang).get("yt_refresh_token", "").strip()
    if not (cid and csec and rtok):
        return ""
    r = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": rtok,
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    if r.status_code != 200:
        return ""
    return r.json().get("access_token", "")


def cleanup_youtube_comments(dry_run: bool = False) -> Dict[str, int]:
    results: Dict[str, int] = {}
    for lang in CHANNELS.keys():
        deleted_count = 0
        atok = _get_yt_token(lang)
        if not atok:
            print(f"[YT {lang.upper()}] SKIP: missing token")
            results[lang] = 0
            continue
        headers = {"Authorization": f"Bearer {atok}"}

        ch_res = requests.get(
            f"{YT_API_BASE}/channels",
            headers=headers,
            params={"part": "id,contentDetails", "mine": "true"},
            timeout=15,
        )
        if ch_res.status_code != 200 or not (ch_res.json().get("items") or []):
            print(f"[YT {lang.upper()}] ERROR channels.list: {ch_res.status_code}")
            results[lang] = 0
            continue
        ch_item = ch_res.json()["items"][0]
        my_cid = ch_item["id"]
        uploads_pid = (
            ch_item.get("contentDetails", {})
            .get("relatedPlaylists", {})
            .get("uploads", "")
        )
        if not uploads_pid:
            uploads_pid = "UU" + my_cid[2:] if my_cid.startswith("UC") else ""

        video_ids: List[str] = []
        page_token = None
        while len(video_ids) < 200:
            params: Dict[str, Any] = {
                "part": "contentDetails",
                "playlistId": uploads_pid,
                "maxResults": 50,
            }
            if page_token:
                params["pageToken"] = page_token
            pl_res = requests.get(f"{YT_API_BASE}/playlistItems", headers=headers, params=params, timeout=15)
            if pl_res.status_code != 200:
                break
            pl_data = pl_res.json()
            for it in pl_data.get("items") or []:
                vid = it.get("contentDetails", {}).get("videoId")
                if vid:
                    video_ids.append(vid)
            page_token = pl_data.get("nextPageToken")
            if not page_token:
                break

        for vid in video_ids:
            cm_res = requests.get(
                f"{YT_API_BASE}/commentThreads",
                headers=headers,
                params={"part": "snippet", "videoId": vid, "maxResults": 100},
                timeout=15,
            )
            if cm_res.status_code != 200:
                continue
            own_comments: List[Dict[str, str]] = []
            for th in cm_res.json().get("items") or []:
                top = th.get("snippet", {}).get("topLevelComment", {})
                snip = top.get("snippet", {})
                author_id = (snip.get("authorChannelId") or {}).get("value", "")
                if author_id == my_cid:
                    own_comments.append(
                        {
                            "id": top.get("id", ""),
                            "publishedAt": snip.get("publishedAt", ""),
                        }
                    )
            if len(own_comments) > 1:
                own_comments.sort(key=lambda x: x["publishedAt"])
                for dup in own_comments[1:]:
                    if dry_run:
                        deleted_count += 1
                    else:
                        d_res = requests.delete(
                            f"{YT_API_BASE}/comments",
                            headers=headers,
                            params={"id": dup["id"]},
                            timeout=15,
                        )
                        if d_res.status_code in (200, 204):
                            deleted_count += 1
                        else:
                            print(f"[YT {lang.upper()}] Delete failed {dup['id']}: {d_res.status_code}")

        print(f"[YT {lang.upper()}] Scanned {len(video_ids)} videos | Deleted {deleted_count} duplicate comments")
        results[lang] = deleted_count
    return results


def cleanup_facebook_comments(dry_run: bool = False) -> Dict[str, int]:
    results: Dict[str, int] = {}
    for lang in CHANNELS.keys():
        deleted_count = 0
        env = get_env_for_channel(lang)
        page_id = env.get("fb_page_id", "").strip()
        ptok = env.get("fb_page_token", "").strip()
        if not (page_id and ptok):
            print(f"[FB {lang.upper()}] SKIP: missing token")
            results[lang] = 0
            continue

        target_ids: Set[str] = set()
        for edge in ("posts", "videos"):
            r = requests.get(
                f"{FB_GRAPH_BASE}/{page_id}/{edge}",
                params={"fields": "id,created_time", "limit": 50, "access_token": ptok},
                timeout=20,
            )
            if r.status_code == 200:
                for item in r.json().get("data") or []:
                    if item.get("id"):
                        target_ids.add(str(item["id"]))

        for pid in target_ids:
            c_res = requests.get(
                f"{FB_GRAPH_BASE}/{pid}/comments",
                params={"fields": "id,from,message,created_time", "limit": 100, "access_token": ptok},
                timeout=15,
            )
            if c_res.status_code != 200:
                continue
            own_comments: List[Dict[str, str]] = []
            for cm in c_res.json().get("data") or []:
                if str((cm.get("from") or {}).get("id", "")) == str(page_id):
                    own_comments.append(
                        {
                            "id": str(cm.get("id", "")),
                            "created_time": str(cm.get("created_time", "")),
                            "message": str(cm.get("message", "")),
                        }
                    )
            if len(own_comments) > 1:
                own_comments.sort(key=lambda x: x["created_time"])
                for dup in own_comments[1:]:
                    if dry_run:
                        deleted_count += 1
                    else:
                        d_res = requests.delete(
                            f"{FB_GRAPH_BASE}/{dup['id']}",
                            params={"access_token": ptok},
                            timeout=15,
                        )
                        if d_res.status_code == 200 and d_res.json().get("success", True):
                            deleted_count += 1
                        else:
                            print(f"[FB {lang.upper()}] Delete failed {dup['id']}: {d_res.status_code}")

        print(f"[FB {lang.upper()}] Scanned {len(target_ids)} posts/videos | Deleted {deleted_count} duplicate comments")
        results[lang] = deleted_count
    return results


if __name__ == "__main__":
    print("=== YOUTUBE DUPLICATE COMMENT CLEANUP ===")
    yt_res = cleanup_youtube_comments(dry_run=False)
    print("\n=== FACEBOOK DUPLICATE COMMENT CLEANUP ===")
    fb_res = cleanup_facebook_comments(dry_run=False)
    print("\nSUMMARY:")
    print("YouTube deleted total:", sum(yt_res.values()), yt_res)
    print("Facebook deleted total:", sum(fb_res.values()), fb_res)
