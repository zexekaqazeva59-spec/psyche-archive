"""Persistent smart first-comment queue & processor for live scheduled YouTube Long & Facebook videos."""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import requests

from engine.config import BASE_DIR, ENABLE_YOUTUBE_AUTO_COMMENT, PENDING_COMMENTS_PATH, get_env_for_channel, logger

LOCAL_DB_PATH = BASE_DIR / "data" / "local_db.json"

FB_GRAPH_BASE = "https://graph.facebook.com/v21.0"
YT_API_BASE = "https://www.googleapis.com/youtube/v3"
_LOCK = threading.Lock()
_YT_CHANNEL_IDS: Dict[str, str] = {}

PERMISSION_ERROR_MARKERS = (
    "insufficientpermissions",
    "youtube.force-ssl",
    "oauthexception",
    "(#200)",
    "pages_manage_engagement",
    "permissions error",
)


def _read_queue() -> Dict[str, Any]:
    with _LOCK:
        if not PENDING_COMMENTS_PATH.exists():
            return {"brand": "Psyche Archive", "pending": []}
        try:
            return json.loads(PENDING_COMMENTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {"brand": "Psyche Archive", "pending": []}


def _write_queue(data: Dict[str, Any]) -> None:
    with _LOCK:
        PENDING_COMMENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
        PENDING_COMMENTS_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_commented_ids() -> set[str]:
    if not LOCAL_DB_PATH.exists():
        return set()
    try:
        db = json.loads(LOCAL_DB_PATH.read_text(encoding="utf-8"))
        return {str(x) for x in (db.get("commented_ids") or [])}
    except Exception:
        return set()


def _record_commented_id(platform: str, vid: str) -> None:
    if not LOCAL_DB_PATH.exists():
        return
    try:
        with _LOCK:
            db = json.loads(LOCAL_DB_PATH.read_text(encoding="utf-8"))
            cids = db.setdefault("commented_ids", [])
            sig = f"{platform}:{vid}"
            if sig not in cids:
                cids.insert(0, sig)
                db["commented_ids"] = cids[:1000]
                LOCAL_DB_PATH.write_text(json.dumps(db, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _send_telegram_alert(text: str) -> None:
    try:
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        if not (token and chat_id):
            return
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text[:3500],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
    except Exception as exc:
        logger.warning("Comment alert Telegram send failed: %s", exc)


def enqueue_comment(
    platform: str,
    lang: str,
    video_id: str,
    publish_at_utc: datetime,
    comment_text: str,
) -> None:
    """Safely append a public-only comment job to data/pending_comments.json (no tokens stored)."""
    if not (platform and lang and video_id and comment_text):
        return
    try:
        data = _read_queue()
        pending = data.setdefault("pending", [])
        if any(it.get("platform") == platform and it.get("video_id") == video_id for it in pending):
            return
        pending.append(
            {
                "id": uuid.uuid4().hex[:10],
                "platform": platform,
                "lang": lang,
                "video_id": str(video_id),
                "publish_at_utc": publish_at_utc.astimezone(timezone.utc).isoformat(),
                "comment_text": comment_text.strip(),
                "retry_count": 0,
            }
        )
        _write_queue(data)
        logger.info("[%s] Queued first comment for %s video %s", lang, platform, video_id)
    except Exception as exc:
        logger.warning("[%s] Enqueue comment failed (non-blocking): %s", lang, exc)


def _post_youtube_comment(lang: str, video_id: str, comment_text: str) -> str:
    """Returns 'ok', 'deleted', 'not_public_yet', 'perm:<err>', or raises transient error."""
    cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    csec = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    rtok = get_env_for_channel(lang).get("yt_refresh_token", "").strip()
    if not (cid and csec and rtok):
        return "perm:Missing YouTube credentials"

    tok_r = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": rtok,
            "grant_type": "refresh_token",
        },
        timeout=15,
    )
    if tok_r.status_code != 200:
        return f"perm:OAuth refresh HTTP {tok_r.status_code}"
    atok = tok_r.json().get("access_token", "")
    if not atok:
        return "perm:Empty YouTube access_token"

    headers = {"Authorization": f"Bearer {atok}", "Content-Type": "application/json"}
    v_res = requests.get(
        f"{YT_API_BASE}/videos",
        headers=headers,
        params={"part": "status", "id": video_id},
        timeout=15,
    )
    if v_res.status_code == 404:
        return "deleted"
    if v_res.status_code != 200:
        body = v_res.text.lower()
        if any(m in body for m in PERMISSION_ERROR_MARKERS) or v_res.status_code in (401, 403):
            return f"perm:HTTP {v_res.status_code} ({v_res.text[:120]})"
        raise RuntimeError(f"YT videos.list HTTP {v_res.status_code}: {v_res.text[:140]}")

    items = v_res.json().get("items") or []
    if not items:
        return "deleted"
    v_status = items[0].get("status", {})
    if v_status.get("privacyStatus") != "public" or v_status.get("uploadStatus") == "uploaded":
        return "not_public_yet"

    # Pre-post duplicate check: skip if our own channel already commented on this video
    my_cid = _YT_CHANNEL_IDS.get(lang, "")
    if not my_cid:
        ch_res = requests.get(
            f"{YT_API_BASE}/channels",
            headers=headers,
            params={"part": "id", "mine": "true"},
            timeout=15,
        )
        if ch_res.status_code == 200:
            ch_items = ch_res.json().get("items") or []
            if ch_items:
                my_cid = ch_items[0].get("id", "")
                _YT_CHANNEL_IDS[lang] = my_cid

    if my_cid:
        existing_res = requests.get(
            f"{YT_API_BASE}/commentThreads",
            headers=headers,
            params={"part": "snippet", "videoId": video_id, "maxResults": 100},
            timeout=15,
        )
        if existing_res.status_code == 200:
            for th in existing_res.json().get("items") or []:
                author_id = (
                    th.get("snippet", {})
                    .get("topLevelComment", {})
                    .get("snippet", {})
                    .get("authorChannelId", {})
                    .get("value", "")
                )
                if author_id == my_cid:
                    return "already_posted"

    cm_res = requests.post(
        f"{YT_API_BASE}/commentThreads",
        headers=headers,
        params={"part": "snippet"},
        json={
            "snippet": {
                "videoId": video_id,
                "topLevelComment": {"snippet": {"textOriginal": comment_text}},
            }
        },
        timeout=20,
    )
    if cm_res.status_code in (200, 201):
        return "ok"
    body = cm_res.text.lower()
    if any(m in body for m in PERMISSION_ERROR_MARKERS) or cm_res.status_code in (401, 403):
        return f"perm:HTTP {cm_res.status_code} ({cm_res.text[:120]})"
    raise RuntimeError(f"YT commentThreads HTTP {cm_res.status_code}: {cm_res.text[:160]}")


def _post_facebook_comment(lang: str, video_id: str, comment_text: str) -> str:
    """Returns 'ok', 'already_posted', 'not_public_yet', 'deleted', 'perm:<err>', or raises transient error."""
    env = get_env_for_channel(lang)
    ptok = env.get("fb_page_token", "").strip()
    page_id = env.get("fb_page_id", "").strip()
    if not ptok:
        return "perm:Missing Facebook Page token"

    # Check if Facebook video/reel is still scheduled/unpublished or processing
    st_res = requests.get(
        f"{FB_GRAPH_BASE}/{video_id}",
        params={"fields": "id,published,status", "access_token": ptok},
        timeout=15,
    )
    if st_res.status_code == 200:
        st_data = st_res.json()
        if st_data.get("published") is False:
            return "not_public_yet"
        v_status = str((st_data.get("status") or {}).get("video_status", "")).lower()
        if v_status in ("processing", "uploading", "encoded"):
            return "not_public_yet"

    # Pre-post duplicate check: skip if our own page already commented on this post/video
    if page_id:
        chk = requests.get(
            f"{FB_GRAPH_BASE}/{video_id}/comments",
            params={"fields": "id,from", "limit": 100, "access_token": ptok},
            timeout=15,
        )
        if chk.status_code == 200:
            for cm in chk.json().get("data") or []:
                if str((cm.get("from") or {}).get("id", "")) == str(page_id):
                    return "already_posted"

    r = requests.post(
        f"{FB_GRAPH_BASE}/{video_id}/comments",
        data={"message": comment_text, "access_token": ptok},
        timeout=20,
    )
    if r.status_code in (200, 201):
        return "ok"
    body = r.text.lower()
    if r.status_code == 404 or "does not exist" in body or "unsupported post request" in body:
        return "deleted"
    if any(m in body for m in PERMISSION_ERROR_MARKERS) or r.status_code in (401, 403):
        return f"perm:HTTP {r.status_code} ({r.text[:120]})"
    raise RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")


def process_pending_comments() -> Dict[str, int]:
    """Process due scheduled comments (>= 2m after publish_at_utc, <= 24h expiry)."""
    stats = {"posted": 0, "removed": 0, "alerted": 0, "remaining": 0}
    try:
        data = _read_queue()
        pending: List[Dict[str, Any]] = data.get("pending", [])
        if not pending:
            return stats

        now = datetime.now(timezone.utc)
        kept: List[Dict[str, Any]] = []
        alerted_map: Dict[str, str] = data.setdefault("perm_alerted_at", {})
        commented_ids = _load_commented_ids()

        def _maybe_perm_alert(platform: str, lang: str, vid: str, err_detail: str) -> None:
            key = f"{platform}:{lang}"
            last_iso = alerted_map.get(key)
            if last_iso:
                try:
                    last_dt = datetime.fromisoformat(last_iso.replace("Z", "+00:00"))
                    if now < last_dt + timedelta(hours=24):
                        return
                except Exception:
                    pass
            alerted_map[key] = now.isoformat()
            _send_telegram_alert(
                f"⚠️ <b>First Comment Permission Needed (24h cooldown)</b>\n"
                f"Platform: <code>{platform.upper()}</code> | Lang: <code>{lang.upper()}</code>\n"
                f"Video ID: <code>{vid}</code>\n"
                f"Error: {err_detail}"
            )
            stats["alerted"] += 1

        for item in pending:
            platform = item.get("platform", "")
            lang = item.get("lang", "")
            vid = item.get("video_id", "")
            text = item.get("comment_text", "")
            retries = int(item.get("retry_count", 0))

            try:
                pub_dt = datetime.fromisoformat(str(item.get("publish_at_utc", "")).replace("Z", "+00:00"))
            except Exception:
                stats["removed"] += 1
                continue

            if now >= pub_dt + timedelta(hours=72):
                logger.info("[%s] Dropping expired comment job (>72h) for %s %s", lang, platform, vid)
                stats["removed"] += 1
                continue

            if now < pub_dt + timedelta(minutes=1):
                kept.append(item)
                continue

            if platform == "youtube" and not ENABLE_YOUTUBE_AUTO_COMMENT:
                logger.info("[%s] YouTube auto-comment disabled; skipping queued item %s", lang, vid)
                stats["removed"] += 1
                continue

            if f"{platform}:{vid}" in commented_ids:
                logger.info("[%s] Zero-duplicate DB lock skipped %s %s (already commented)", lang, platform, vid)
                stats["removed"] += 1
                continue

            try:
                if platform == "youtube":
                    outcome = _post_youtube_comment(lang, vid, text)
                elif platform == "facebook":
                    outcome = _post_facebook_comment(lang, vid, text)
                else:
                    stats["removed"] += 1
                    continue

                if outcome in ("ok", "already_posted"):
                    if outcome == "ok":
                        logger.info("[%s] Posted first comment on %s %s", lang, platform, vid)
                    else:
                        logger.info("[%s] Comment already exists on %s %s; marking posted", lang, platform, vid)
                    _record_commented_id(platform, vid)
                    commented_ids.add(f"{platform}:{vid}")
                    alerted_map.pop(f"{platform}:{lang}", None)
                    stats["posted"] += 1
                    continue
                if outcome == "deleted":
                    logger.info("[%s] Video %s %s deleted/missing; removing from queue", lang, platform, vid)
                    stats["removed"] += 1
                    continue
                if outcome == "not_public_yet":
                    kept.append(item)
                    continue
                if outcome.startswith("perm:"):
                    err_detail = outcome[5:]
                    _maybe_perm_alert(platform, lang, vid, err_detail)
                    stats["removed"] += 1
                    continue

            except Exception as exc:
                err_str = str(exc)
                err_low = err_str.lower()
                if any(m in err_low for m in PERMISSION_ERROR_MARKERS):
                    _maybe_perm_alert(platform, lang, vid, err_str[:180])
                    stats["removed"] += 1
                    continue

                retries += 1
                item["retry_count"] = retries
                if retries >= 3:
                    _send_telegram_alert(
                        f"⚠️ <b>First Comment Failed (3 retries)</b>\n"
                        f"Platform: <code>{platform.upper()}</code> | Lang: <code>{lang.upper()}</code>\n"
                        f"Video ID: <code>{vid}</code>\n"
                        f"Error: {err_str[:180]}"
                    )
                    stats["alerted"] += 1
                    stats["removed"] += 1
                else:
                    kept.append(item)

        data["pending"] = kept
        _write_queue(data)
        stats["remaining"] = len(kept)
    except Exception as exc:
        logger.warning("Queue processor top-level warning: %s", exc)
    return stats


if __name__ == "__main__":
    res = process_pending_comments()
    print("Comment Queue Processor:", res)
