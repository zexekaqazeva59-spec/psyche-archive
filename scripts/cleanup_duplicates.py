"""Scan all 7 YouTube channels and 7 Facebook pages for duplicate videos (dry-run by default)."""

from __future__ import annotations

import argparse
import os
import re
from datetime import datetime
from typing import Any, Dict, List, Tuple

import requests
from dotenv import load_dotenv

from engine.config import BASE_DIR, CHANNELS, get_env_for_channel

load_dotenv(BASE_DIR / ".env", override=True)

FB_GRAPH = "https://graph.facebook.com/v21.0"


def _norm(text: str) -> str:
    cleaned = re.sub(r"#shorts\b", "", text or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"[^\w\s]", " ", cleaned.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _parse_iso_dur_seconds(iso_dur: str) -> int:
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso_dur or "")
    if not m:
        return 0
    h = int(m.group(1) or 0)
    mn = int(m.group(2) or 0)
    s = int(m.group(3) or 0)
    return h * 3600 + mn * 60 + s


def _parse_dt(ts_str: str) -> float:
    if not ts_str:
        return 0.0
    try:
        clean = ts_str.replace("Z", "+00:00")
        if re.search(r"[+-]\d{4}$", clean):
            clean = clean[:-2] + ":" + clean[-2:]
        return datetime.fromisoformat(clean).timestamp()
    except Exception:
        return 0.0


def _yt_access_token(lang: str) -> str:
    cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    csec = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    rtok = get_env_for_channel(lang)["yt_refresh_token"]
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
    ).json()
    return r.get("access_token", "")


def _fetch_yt_videos(lang: str, atok: str) -> List[Dict[str, Any]]:
    headers = {"Authorization": f"Bearer {atok}"}
    ch_res = requests.get(
        "https://www.googleapis.com/youtube/v3/channels?part=contentDetails&mine=true",
        headers=headers,
        timeout=15,
    ).json()
    items = ch_res.get("items") or []
    if not items:
        return []
    uploads_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]

    video_ids: List[str] = []
    page_tok = None
    while len(video_ids) < 200:
        params = {"part": "contentDetails", "playlistId": uploads_id, "maxResults": 50}
        if page_tok:
            params["pageToken"] = page_tok
        pl = requests.get(
            "https://www.googleapis.com/youtube/v3/playlistItems",
            headers=headers,
            params=params,
            timeout=15,
        ).json()
        for it in pl.get("items", []):
            video_ids.append(it["contentDetails"]["videoId"])
        page_tok = pl.get("nextPageToken")
        if not page_tok:
            break

    videos: List[Dict[str, Any]] = []
    for i in range(0, len(video_ids), 50):
        chunk = ",".join(video_ids[i : i + 50])
        vr = requests.get(
            "https://www.googleapis.com/youtube/v3/videos",
            headers=headers,
            params={"part": "snippet,contentDetails,statistics", "id": chunk},
            timeout=15,
        ).json()
        for v in vr.get("items", []):
            sn = v.get("snippet", {})
            st = v.get("statistics", {})
            cd = v.get("contentDetails", {})
            videos.append(
                {
                    "id": v["id"],
                    "title": sn.get("title", ""),
                    "description": sn.get("description", ""),
                    "duration": _parse_iso_dur_seconds(cd.get("duration", "")),
                    "views": int(st.get("viewCount", 0)),
                    "ts": _parse_dt(sn.get("publishedAt", "")),
                    "published_at": sn.get("publishedAt", ""),
                    "url": f"https://youtu.be/{v['id']}",
                }
            )
    return videos


def _fetch_fb_videos(lang: str) -> Tuple[str, str, List[Dict[str, Any]]]:
    env = get_env_for_channel(lang)
    pid = env["fb_page_id"]
    ptok = env["fb_page_token"]
    if not (pid and ptok):
        return pid, ptok, []

    r = requests.get(
        f"{FB_GRAPH}/{pid}/videos",
        params={
            "fields": "id,title,description,length,created_time,permalink_url,views",
            "limit": 100,
            "access_token": ptok,
        },
        timeout=20,
    ).json()
    videos: List[Dict[str, Any]] = []
    for v in r.get("data", []):
        perm = v.get("permalink_url") or ""
        full_url = f"https://www.facebook.com{perm}" if perm.startswith("/") else (perm or f"https://www.facebook.com/{pid}/videos/{v['id']}")
        videos.append(
            {
                "id": v["id"],
                "title": v.get("title") or (v.get("description") or "").splitlines()[0] if v.get("description") else "",
                "description": v.get("description", ""),
                "duration": int(round(float(v.get("length") or 0))),
                "views": int(v.get("views") or 0),
                "ts": _parse_dt(v.get("created_time", "")),
                "published_at": v.get("created_time", ""),
                "url": full_url,
            }
        )
    return pid, ptok, videos


def _find_duplicate_deletions(videos: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Dict[str, Any], str]]:
    """Return list of (duplicate_to_delete, kept_copy, match_reason)."""
    if len(videos) < 2:
        return []

    # Union-find grouping by duplicate criteria
    n = len(videos)
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    reasons: Dict[Tuple[int, int], str] = {}
    for i in range(n):
        ti = _norm(videos[i]["title"])
        di = _norm(videos[i]["description"])[:200]
        duri = videos[i]["duration"]
        tsi = videos[i]["ts"]
        for j in range(i + 1, n):
            tj = _norm(videos[j]["title"])
            dj = _norm(videos[j]["description"])[:200]
            durj = videos[j]["duration"]
            tsj = videos[j]["ts"]

            reason = ""
            if ti and tj and ti == tj:
                reason = "identical normalized title"
            elif di and dj and len(di) > 30 and di == dj:
                reason = "identical description"
            elif duri > 0 and durj > 0 and abs(duri - durj) <= 1 and abs(tsi - tsj) <= 600:
                reason = f"identical duration ({duri}s vs {durj}s) within 10m"

            if reason:
                union(i, j)
                reasons[(i, j)] = reason

    groups: Dict[int, List[int]] = {}
    for idx in range(n):
        groups.setdefault(find(idx), []).append(idx)

    deletions: List[Tuple[Dict[str, Any], Dict[str, Any], str]] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        # Keep highest views; tie-break by oldest timestamp
        keeper_idx = sorted(members, key=lambda idx: (-videos[idx]["views"], videos[idx]["ts"]))[0]
        keeper = videos[keeper_idx]
        for idx in members:
            if idx == keeper_idx:
                continue
            pair = (min(idx, keeper_idx), max(idx, keeper_idx))
            r_str = reasons.get(pair, "duplicate group")
            deletions.append((videos[idx], keeper, r_str))
    return deletions


def main() -> None:
    parser = argparse.ArgumentParser(description="Psyche Archive Duplicate Cleanup across all 14 platforms")
    parser.add_argument("--execute", action="store_true", help="Actually delete duplicates (default is dry-run)")
    args = parser.parse_args()

    mode_str = "EXECUTE (DELETING)" if args.execute else "DRY-RUN (PREVIEW ONLY)"
    print(f"\n=== PSYCHE ARCHIVE DUPLICATE SCAN [{mode_str}] ===\n")

    total_yt_dups = 0
    total_fb_dups = 0
    manual_fb_urls: List[str] = []

    for lang, info in CHANNELS.items():
        print(f"--- [{lang.upper()}] {info['brand_name']} ---")
        atok = _yt_access_token(lang)
        if atok:
            yt_vids = _fetch_yt_videos(lang, atok)
            yt_dups = _find_duplicate_deletions(yt_vids)
            print(f"  YouTube scanned: {len(yt_vids)} videos | duplicates found: {len(yt_dups)}")
            for dup, keep, reason in yt_dups:
                total_yt_dups += 1
                print(
                    f"    [YT DUP] DELETE {dup['id']} ({dup['views']} views, {dup['duration']}s) '{dup['title'][:45]}'\n"
                    f"             KEEP   {keep['id']} ({keep['views']} views, {keep['duration']}s) | Reason: {reason}"
                )
                if args.execute:
                    dr = requests.delete(
                        f"https://www.googleapis.com/youtube/v3/videos?id={dup['id']}",
                        headers={"Authorization": f"Bearer {atok}"},
                        timeout=15,
                    )
                    print(f"             -> Delete HTTP {dr.status_code}")
        else:
            print("  YouTube skipped (missing token)")

        pid, ptok, fb_vids = _fetch_fb_videos(lang)
        if pid and ptok:
            fb_dups = _find_duplicate_deletions(fb_vids)
            print(f"  Facebook scanned: {len(fb_vids)} videos | duplicates found: {len(fb_dups)}")
            for dup, keep, reason in fb_dups:
                total_fb_dups += 1
                print(
                    f"    [FB DUP] DELETE {dup['id']} ({dup['views']} views, {dup['duration']}s) | URL: {dup['url']}\n"
                    f"             KEEP   {keep['id']} ({keep['views']} views, {keep['duration']}s) | Reason: {reason}"
                )
                if args.execute:
                    dr = requests.delete(
                        f"{FB_GRAPH}/{dup['id']}",
                        params={"access_token": ptok},
                        timeout=15,
                    )
                    if dr.status_code in (200, 204):
                        print(f"             -> Deleted OK ({dr.status_code})")
                    else:
                        print(f"             -> API delete blocked ({dr.status_code}): manual URL -> {dup['url']}")
                        manual_fb_urls.append(dup["url"])
                else:
                    manual_fb_urls.append(dup["url"])
        else:
            print("  Facebook skipped (missing token)")

    print(f"\n=== SUMMARY: YouTube duplicates={total_yt_dups} | Facebook duplicates={total_fb_dups} ===")
    if manual_fb_urls:
        print("\nFacebook duplicate URLs (for review / manual delete if API restricts deletion):")
        for u in manual_fb_urls:
            print(f"  - {u}")


if __name__ == "__main__":
    main()
