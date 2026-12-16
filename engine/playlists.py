"""YouTube Auto Master Playlist manager for Long Videos (8-12m & 30-40m; excludes Shorts)."""

from __future__ import annotations

import json
import os
import threading
from typing import Any, Dict, Optional

import requests

from engine.config import CHANNELS, PLAYLISTS_CACHE_PATH, get_env_for_channel, logger

_LOCK = threading.Lock()
YT_API_BASE = "https://www.googleapis.com/youtube/v3"


def _read_cache() -> Dict[str, Any]:
    with _LOCK:
        if not PLAYLISTS_CACHE_PATH.exists():
            return {"brand": "Psyche Archive", "playlists": {}}
        try:
            return json.loads(PLAYLISTS_CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {"brand": "Psyche Archive", "playlists": {}}


def _write_cache(data: Dict[str, Any]) -> None:
    with _LOCK:
        PLAYLISTS_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        PLAYLISTS_CACHE_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _get_youtube_access_token(lang: str) -> str:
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
    r.raise_for_status()
    return r.json().get("access_token", "")


def get_cached_playlist_url(lang: str) -> str:
    cache = _read_cache()
    entry = (cache.get("playlists") or {}).get(lang) or {}
    return str(entry.get("url", ""))


def ensure_master_playlist(lang: str, access_token: str = "") -> Optional[Dict[str, str]]:
    """Return {playlist_id, title, url} from cache/YouTube, creating once if absent."""
    ch = CHANNELS[lang]
    target_title = ch.get("master_playlist_title", f"Full Documentaries — {ch['brand_name']}")
    target_desc = ch.get("master_playlist_desc", ch.get("bio", ""))

    cache = _read_cache()
    cached = (cache.get("playlists") or {}).get(lang)
    if cached and cached.get("playlist_id"):
        return cached

    env_key = "YOUTUBE_MASTER_PLAYLIST_ID" if lang == "en" else f"YOUTUBE_MASTER_PLAYLIST_ID_{lang.upper()}"
    env_pid = os.getenv(env_key, "").strip()
    if env_pid:
        info = {
            "playlist_id": env_pid,
            "title": target_title,
            "url": f"https://www.youtube.com/playlist?list={env_pid}",
        }
        cache.setdefault("playlists", {})[lang] = info
        _write_cache(cache)
        return info

    atok = access_token or _get_youtube_access_token(lang)
    if not atok:
        return None
    headers = {"Authorization": f"Bearer {atok}", "Content-Type": "application/json"}

    # Check existing playlists on channel to prevent duplicates
    page_token = None
    while True:
        params: Dict[str, Any] = {"part": "snippet", "mine": "true", "maxResults": 50}
        if page_token:
            params["pageToken"] = page_token
        res = requests.get(f"{YT_API_BASE}/playlists", headers=headers, params=params, timeout=15)
        res.raise_for_status()
        payload = res.json()
        for item in payload.get("items", []):
            if item.get("snippet", {}).get("title", "").strip().lower() == target_title.strip().lower():
                pid = item["id"]
                info = {
                    "playlist_id": pid,
                    "title": target_title,
                    "url": f"https://www.youtube.com/playlist?list={pid}",
                }
                cache.setdefault("playlists", {})[lang] = info
                _write_cache(cache)
                return info
        page_token = payload.get("nextPageToken")
        if not page_token:
            break

    # Create master playlist once (public)
    created_resp = requests.post(
        f"{YT_API_BASE}/playlists",
        headers=headers,
        params={"part": "snippet,status"},
        json={
            "snippet": {"title": target_title, "description": target_desc},
            "status": {"privacyStatus": "public"},
        },
        timeout=20,
    )
    created_resp.raise_for_status()
    pid = created_resp.json()["id"]
    info = {
        "playlist_id": pid,
        "title": target_title,
        "url": f"https://www.youtube.com/playlist?list={pid}",
    }
    cache.setdefault("playlists", {})[lang] = info
    _write_cache(cache)
    logger.info("[%s] Created YouTube Master Playlist: %s", lang, info["url"])
    return info


def add_long_video_to_master_playlist(lang: str, mode: str, video_id: str) -> Optional[str]:
    """Add a scheduled/uploaded YouTube Long video (medium or deep_dive) to its Master Playlist."""
    if mode not in ("medium", "deep_dive") or not video_id:
        return None
    try:
        atok = _get_youtube_access_token(lang)
        if not atok:
            return None
        info = ensure_master_playlist(lang, access_token=atok)
        if not info or not info.get("playlist_id"):
            return None
        headers = {"Authorization": f"Bearer {atok}", "Content-Type": "application/json"}
        chk = requests.get(
            f"{YT_API_BASE}/playlistItems",
            headers=headers,
            params={"part": "id", "playlistId": info["playlist_id"], "videoId": video_id, "maxResults": 1},
            timeout=15,
        )
        if chk.status_code == 200 and (chk.json().get("items") or []):
            logger.info("[%s] Long video %s already in Master Playlist %s", lang, video_id, info["playlist_id"])
            return info["url"]

        resp = requests.post(
            f"{YT_API_BASE}/playlistItems",
            headers=headers,
            params={"part": "snippet"},
            json={
                "snippet": {
                    "playlistId": info["playlist_id"],
                    "resourceId": {"kind": "youtube#video", "videoId": video_id},
                }
            },
            timeout=20,
        )
        resp.raise_for_status()
        logger.info("[%s] Added Long video %s to Master Playlist %s", lang, video_id, info["playlist_id"])
        return info["url"]
    except Exception as exc:
        logger.warning("[%s] Master Playlist insertion skipped (non-blocking): %s", lang, str(exc)[:180])
        return get_cached_playlist_url(lang) or None
