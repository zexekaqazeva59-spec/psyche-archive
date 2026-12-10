"""Database layer with Supabase primary + local_db.json offline resilience."""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from engine.config import LOCAL_DB_PATH, logger

try:
    from supabase import Client, create_client
except Exception:
    Client = Any  # type: ignore
    create_client = None  # type: ignore


def _normalize_topic(topic: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", "", topic.lower())).strip()


class DatabaseManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._supabase: Optional[Any] = None
        url = os.getenv("SUPABASE_URL", "").strip()
        key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
        if url and key and create_client is not None:
            try:
                self._supabase = create_client(url, key)
                logger.info("Supabase client initialized.")
            except Exception as exc:
                logger.warning("Supabase init failed, using local_db.json fallback: %s", exc)
        else:
            logger.info("Supabase credentials not set; operating with local_db.json.")

    def _read_local(self) -> Dict[str, Any]:
        with self._lock:
            if not LOCAL_DB_PATH.exists():
                return {
                    "brand": "Psyche Archive",
                    "used_topics": [],
                    "used_media_ids": [],
                    "videos": [],
                    "activity_logs": [],
                    "dashboard_settings": {},
                }
            with open(LOCAL_DB_PATH, "r", encoding="utf-8") as fh:
                return json.load(fh)

    def _write_local(self, data: Dict[str, Any]) -> None:
        with self._lock:
            LOCAL_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(LOCAL_DB_PATH, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)

    def get_used_topics(self, limit: int = 300) -> List[str]:
        topics: List[str] = []
        if self._supabase is not None:
            try:
                res = (
                    self._supabase.table("used_topics")
                    .select("topic")
                    .order("created_at", desc=True)
                    .limit(limit)
                    .execute()
                )
                topics = [row["topic"] for row in (res.data or []) if row.get("topic")]
            except Exception as exc:
                logger.warning("Supabase get_used_topics failed: %s", exc)

        local = self._read_local()
        for entry in local.get("used_topics", []):
            t = entry["topic"] if isinstance(entry, dict) else str(entry)
            if t and t not in topics:
                topics.append(t)
        return topics[:limit]

    def record_used_topic(self, topic: str, mode: str) -> None:
        norm = _normalize_topic(topic)
        now_iso = datetime.now(timezone.utc).isoformat()
        if self._supabase is not None:
            try:
                self._supabase.table("used_topics").upsert(
                    {
                        "topic": topic,
                        "normalized_topic": norm,
                        "mode": mode,
                    },
                    on_conflict="normalized_topic",
                ).execute()
            except Exception as exc:
                logger.warning("Supabase record_used_topic failed: %s", exc)

        local = self._read_local()
        existing = {
            _normalize_topic(e["topic"] if isinstance(e, dict) else str(e))
            for e in local.get("used_topics", [])
        }
        if norm not in existing:
            local.setdefault("used_topics", []).insert(
                0, {"topic": topic, "normalized_topic": norm, "mode": mode, "created_at": now_iso}
            )
            local["used_topics"] = local["used_topics"][:1000]
            self._write_local(local)

    def is_media_id_used(self, media_id: str) -> bool:
        mid = str(media_id)
        local = self._read_local()
        if mid in set(local.get("used_media_ids", [])):
            return True
        if self._supabase is not None:
            try:
                res = (
                    self._supabase.table("used_media_ids")
                    .select("media_id")
                    .eq("media_id", mid)
                    .limit(1)
                    .execute()
                )
                return bool(res.data)
            except Exception:
                pass
        return False

    def record_used_media_id(self, media_id: str, source: str = "pixabay", query: str = "") -> None:
        mid = str(media_id)
        if self._supabase is not None:
            try:
                self._supabase.table("used_media_ids").upsert(
                    {"media_id": mid, "source": source, "query": query},
                    on_conflict="media_id",
                ).execute()
            except Exception as exc:
                logger.warning("Supabase record_used_media_id failed: %s", exc)

        local = self._read_local()
        ids = local.setdefault("used_media_ids", [])
        if mid not in ids:
            ids.append(mid)
            local["used_media_ids"] = ids[-5000:]
            self._write_local(local)

    def record_video(self, record: Dict[str, Any]) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "topic": record.get("topic", ""),
            "language": record.get("language", "en"),
            "mode": record.get("mode", "short"),
            "title": record.get("title", ""),
            "description": record.get("description", ""),
            "tags": record.get("tags", []),
            "duration_seconds": round(float(record.get("duration_seconds", 0)), 2),
            "youtube_video_id": record.get("youtube_video_id"),
            "youtube_url": record.get("youtube_url"),
            "facebook_video_id": record.get("facebook_video_id"),
            "facebook_url": record.get("facebook_url"),
            "publish_at": record.get("publish_at"),
            "status": record.get("status", "generated"),
            "error_message": record.get("error_message"),
        }
        if self._supabase is not None:
            try:
                self._supabase.table("videos").insert(payload).execute()
            except Exception as exc:
                logger.warning("Supabase record_video failed: %s", exc)

        local = self._read_local()
        payload["created_at"] = now_iso
        local.setdefault("videos", []).insert(0, payload)
        local["videos"] = local["videos"][:500]
        self._write_local(local)

    def log_activity(self, component: str, message: str, level: str = "INFO", meta: Optional[Dict[str, Any]] = None) -> None:
        if self._supabase is not None:
            try:
                self._supabase.table("activity_logs").insert(
                    {
                        "level": level,
                        "component": component,
                        "message": message,
                        "meta": meta or {},
                    }
                ).execute()
            except Exception:
                pass

    def acquire_lock(self, lock_key: str, owner: str, ttl_minutes: int = 180) -> bool:
        if self._supabase is None:
            return True
        now = datetime.now(timezone.utc)
        expires = (now + timedelta(minutes=ttl_minutes)).isoformat()
        try:
            res = (
                self._supabase.table("job_locks")
                .select("*")
                .eq("lock_key", lock_key)
                .limit(1)
                .execute()
            )
            if res.data:
                exp_str = res.data[0].get("expires_at", "")
                if exp_str and datetime.fromisoformat(exp_str.replace("Z", "+00:00")) > now:
                    return False
            self._supabase.table("job_locks").upsert(
                {"lock_key": lock_key, "owner": owner, "expires_at": expires},
                on_conflict="lock_key",
            ).execute()
            return True
        except Exception:
            return True

    def release_lock(self, lock_key: str) -> None:
        if self._supabase is None:
            return
        try:
            self._supabase.table("job_locks").delete().eq("lock_key", lock_key).execute()
        except Exception:
            pass
