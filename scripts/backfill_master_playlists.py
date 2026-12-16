"""Backfill all existing Long videos into each language's YouTube Master Playlist and sync IDs."""

from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Set

import requests
from dotenv import load_dotenv

from engine.config import BASE_DIR, CHANNELS, PLAYLISTS_CACHE_PATH, get_env_for_channel
from engine.playlists import _get_youtube_access_token, ensure_master_playlist

load_dotenv(BASE_DIR / ".env", override=True)

YT_API_BASE = "https://www.googleapis.com/youtube/v3"


def _parse_iso8601_seconds(dur: str) -> int:
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", dur or "")
    if not m:
        return 0
    h = int(m.group(1) or 0)
    mins = int(m.group(2) or 0)
    s = int(m.group(3) or 0)
    return h * 3600 + mins * 60 + s


def _update_env_file(updates: Dict[str, str]) -> None:
    env_path = BASE_DIR / ".env"
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    seen: Set[str] = set()
    out: List[str] = []
    for line in lines:
        if "=" in line and not line.strip().startswith("#"):
            k = line.split("=", 1)[0].strip()
            if k in updates:
                out.append(f"{k}={updates[k]}")
                seen.add(k)
                continue
        out.append(line)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={v}")
    env_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _sync_github_secrets(updates: Dict[str, str]) -> None:
    gh_token = os.getenv("GITHUB_PAT", "").strip()
    if not gh_token:
        print("SKIP GitHub secret sync: GITHUB_PAT not set")
        return
    repo = "zexekaqazeva59-spec/psyche-archive"
    from nacl import encoding, public

    headers = {"Authorization": f"token {gh_token}", "Accept": "application/vnd.github+json"}
    pk = requests.get(f"https://api.github.com/repos/{repo}/actions/secrets/public-key", headers=headers, timeout=20)
    pk.raise_for_status()
    pk_data = pk.json()
    pub_key = public.PublicKey(pk_data["key"].encode("utf-8"), encoding.Base64Encoder())
    sealed = public.SealedBox(pub_key)

    ok = 0
    for k, v in updates.items():
        enc = base64.b64encode(sealed.encrypt(v.encode("utf-8"))).decode("utf-8")
        r = requests.put(
            f"https://api.github.com/repos/{repo}/actions/secrets/{k}",
            headers=headers,
            json={"encrypted_value": enc, "key_id": pk_data["key_id"]},
            timeout=20,
        )
        if r.status_code in (201, 204):
            ok += 1
        else:
            print(f"GH secret fail {k}: {r.status_code}")
    print(f"GitHub Playlist Secrets synced: {ok}/{len(updates)}")


def main() -> None:
    # Reset stale cache entries so we verify live playlist IDs on all 7 channels
    if PLAYLISTS_CACHE_PATH.exists():
        PLAYLISTS_CACHE_PATH.write_text(
            json.dumps({"brand": "Psyche Archive", "playlists": {}}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    env_updates: Dict[str, str] = {}
    summary: Dict[str, Dict[str, Any]] = {}

    for lang in CHANNELS.keys():
        atok = _get_youtube_access_token(lang)
        if not atok:
            print(f"[{lang.upper()}] SKIP: missing token")
            continue
        headers = {"Authorization": f"Bearer {atok}", "Content-Type": "application/json"}

        info = ensure_master_playlist(lang, access_token=atok)
        if not info:
            print(f"[{lang.upper()}] ERROR: could not ensure master playlist")
            continue
        pid = info["playlist_id"]
        env_key = "YOUTUBE_MASTER_PLAYLIST_ID" if lang == "en" else f"YOUTUBE_MASTER_PLAYLIST_ID_{lang.upper()}"
        env_updates[env_key] = pid

        # Get existing items in master playlist
        existing_vids: Set[str] = set()
        pt = None
        while True:
            params: Dict[str, Any] = {"part": "contentDetails", "playlistId": pid, "maxResults": 50}
            if pt:
                params["pageToken"] = pt
            r = requests.get(f"{YT_API_BASE}/playlistItems", headers=headers, params=params, timeout=15)
            r.raise_for_status()
            d = r.json()
            for it in d.get("items") or []:
                vid = it.get("contentDetails", {}).get("videoId")
                if vid:
                    existing_vids.add(vid)
            pt = d.get("nextPageToken")
            if not pt:
                break

        # Get uploads playlist
        ch_res = requests.get(
            f"{YT_API_BASE}/channels",
            headers=headers,
            params={"part": "id,contentDetails", "mine": "true"},
            timeout=15,
        )
        ch_res.raise_for_status()
        ch_item = ch_res.json()["items"][0]
        uploads_pid = ch_item.get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads", "")
        if not uploads_pid and ch_item["id"].startswith("UC"):
            uploads_pid = "UU" + ch_item["id"][2:]

        upload_vids: List[str] = []
        pt = None
        while len(upload_vids) < 200:
            params = {"part": "contentDetails", "playlistId": uploads_pid, "maxResults": 50}
            if pt:
                params["pageToken"] = pt
            r = requests.get(f"{YT_API_BASE}/playlistItems", headers=headers, params=params, timeout=15)
            if r.status_code != 200:
                break
            d = r.json()
            for it in d.get("items") or []:
                vid = it.get("contentDetails", {}).get("videoId")
                if vid:
                    upload_vids.append(vid)
            pt = d.get("nextPageToken")
            if not pt:
                break

        # Check durations in batches of 50; Long videos (> 180s) only
        long_vids: List[str] = []
        for i in range(0, len(upload_vids), 50):
            batch = upload_vids[i : i + 50]
            vr = requests.get(
                f"{YT_API_BASE}/videos",
                headers=headers,
                params={"part": "contentDetails", "id": ",".join(batch)},
                timeout=15,
            )
            if vr.status_code != 200:
                continue
            for v in vr.json().get("items") or []:
                sec = _parse_iso8601_seconds(v.get("contentDetails", {}).get("duration", ""))
                if sec > 180:
                    long_vids.append(v["id"])

        added = 0
        for vid in reversed(long_vids):
            if vid in existing_vids:
                continue
            ir = requests.post(
                f"{YT_API_BASE}/playlistItems",
                headers=headers,
                params={"part": "snippet"},
                json={
                    "snippet": {
                        "playlistId": pid,
                        "resourceId": {"kind": "youtube#video", "videoId": vid},
                    }
                },
                timeout=20,
            )
            if ir.status_code in (200, 201):
                existing_vids.add(vid)
                added += 1
            else:
                print(f"[{lang.upper()}] Add {vid} failed: {ir.status_code} {ir.text[:100]}")

        summary[lang] = {"playlist_id": pid, "added": added, "total": len(existing_vids)}
        print(f"[{lang.upper()}] Playlist {pid} | Added: {added} | Total videos: {len(existing_vids)}")

    _update_env_file(env_updates)
    _sync_github_secrets(env_updates)
    print("\nFINAL PLAYLIST SUMMARY:", json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
