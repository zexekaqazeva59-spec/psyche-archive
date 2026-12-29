"""Persistent history & >65% text-similarity uniqueness engine (data/history_db.json)."""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

from engine.config import BDT_TZ, CHANNELS, HISTORY_DB_PATH, logger


def normalize_text(text: str) -> str:
    """Normalize multilingual text for similarity comparisons."""
    cleaned = re.sub(r"https?://\S+", "", text or "")
    cleaned = re.sub(r"[^\w\s]", " ", cleaned.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def compute_text_similarity(a: str, b: str) -> float:
    """Return max of character SequenceMatcher ratio and token Jaccard overlap (0.0 .. 1.0)."""
    na = normalize_text(a)
    nb = normalize_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0

    seq_ratio = SequenceMatcher(None, na, nb).ratio()
    ta = set(na.split())
    tb = set(nb.split())
    jaccard = len(ta & tb) / max(1, len(ta | tb))
    return max(seq_ratio, jaccard)


def hash_script(narration_text: str) -> str:
    return hashlib.sha256(normalize_text(narration_text).encode("utf-8")).hexdigest()


class HistoryManager:
    SIMILARITY_THRESHOLD = 0.78
    DESCRIPTION_THRESHOLD = 0.80
    HASHTAG_THRESHOLD = 0.80
    HOOK_ANGLES_4 = [
        ("A", "Bold Fact / Exact Number or Stat (e.g., '92% of manipulators collapse when...', 'In 0.8 seconds...')"),
        ("B", "Curiosity Gap / Direct Second-Person Question (e.g., 'Are they dictating your thoughts?', 'Why do you finish their sentence?')"),
        ("C", "Story / Paradoxical Reversal Cliffhanger (e.g., 'What if total compliance turns the manipulator into your prey?')"),
        ("D", "Part X/Y Series Authority Law exposing a concrete micro-tell or linguistic trap"),
    ]

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ensure_initialized()

    def _default_lang_bucket(self, lang: str) -> Dict[str, Any]:
        return {
            "topics": [],
            "script_hashes": [],
            "titles": [],
            "description_sigs": [],
            "hashtag_sets": [],
            "series_counter": 1,
            "series_theme": f"{CHANNELS[lang]['brand_name']} 5-Part Series",
            "daily_long_videos": {},
            "slot_status": {},
            "short_publish_history": [],
            "hook_angle_idx": 0,
        }

    def _ensure_initialized(self) -> None:
        with self._lock:
            if not HISTORY_DB_PATH.exists():
                data = {
                    "brand": "Psyche Archive",
                    "version": 2,
                    "languages": {lang: self._default_lang_bucket(lang) for lang in CHANNELS},
                }
                HISTORY_DB_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def _read(self) -> Dict[str, Any]:
        with self._lock:
            data = json.loads(HISTORY_DB_PATH.read_text(encoding="utf-8"))
            langs = data.setdefault("languages", {})
            for lang in CHANNELS:
                if lang not in langs:
                    langs[lang] = self._default_lang_bucket(lang)
            return data

    def _write(self, data: Dict[str, Any]) -> None:
        with self._lock:
            HISTORY_DB_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def get_forbidden_topics(self, lang: str, limit: int = 250) -> List[str]:
        data = self._read()
        bucket = data["languages"][lang]
        topics = [t for t in bucket.get("topics", [])]
        # Also include English topics to prevent cross-run duplicates
        if lang != "en":
            for t in data["languages"].get("en", {}).get("topics", []):
                if t not in topics:
                    topics.append(t)
        return topics[:limit]

    def get_used_hashtag_sets(self, lang: str, limit: int = 40) -> List[List[str]]:
        data = self._read()
        return data["languages"][lang].get("hashtag_sets", [])[:limit]

    def get_next_hook_angle(self, lang: str) -> Tuple[str, str]:
        """Rotate across 4 distinct title/hook angles so consecutive posts never repeat the same pattern."""
        data = self._read()
        b = data["languages"][lang]
        idx = int(b.get("hook_angle_idx", 0)) % len(self.HOOK_ANGLES_4)
        return self.HOOK_ANGLES_4[idx]

    def check_short_posting_guard(
        self,
        lang: str,
        target_publish_utc: datetime,
        max_per_24h: int = 3,
        min_gap_hours: float = 3.8,
    ) -> Tuple[bool, str]:
        """Prevent rolling-24h cap violations (>3 Shorts/Reels) or clustering (<4h apart)."""
        data = self._read()
        b = data["languages"][lang]
        raw_hist = b.get("short_publish_history", [])
        # Also include slot_status short_1..short_3 timestamps if short_publish_history is empty
        if not raw_hist:
            for sk in ("short_1", "short_2", "short_3"):
                pub_iso = (b.get("slot_status") or {}).get(sk, {}).get("publish_utc")
                if pub_iso:
                    raw_hist.append(pub_iso)

        recent_dts: List[datetime] = []
        for iso in raw_hist:
            try:
                dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
                recent_dts.append(dt)
            except Exception:
                continue

        window_cnt = 0
        for dt in recent_dts:
            diff_h = abs((target_publish_utc - dt).total_seconds()) / 3600.0
            if diff_h < 0.25:
                return False, f"Duplicate slot within 15m of {dt.isoformat()}"
            if diff_h < min_gap_hours:
                return False, f"Clustering guard: only {diff_h:.2f}h gap from {dt.isoformat()} (<{min_gap_hours}h)"
            if 0 <= (target_publish_utc - dt).total_seconds() < 86400:
                window_cnt += 1

        if window_cnt >= max_per_24h:
            return False, f"Rolling 24h cap reached ({window_cnt}/{max_per_24h} Shorts/Reels)"
        return True, "OK"

    def get_series_state(self, lang: str) -> Tuple[int, str]:
        data = self._read()
        b = data["languages"][lang]
        part = int(b.get("series_counter", 1))
        if part < 1 or part > 5:
            part = 1
        theme = str(b.get("series_theme", "Dark Persuasion Laws"))
        return part, theme

    def check_uniqueness(
        self,
        lang: str,
        topic: str,
        title: str,
        description: str,
        hashtags: List[str],
        narration: str = "",
        exclude_topic: str = "",
    ) -> Tuple[bool, str]:
        """Reject exact script hashes and items exceeding relaxed similarity thresholds."""
        data = self._read()
        b = data["languages"][lang]

        if narration:
            sh = hash_script(narration)
            if sh in b.get("script_hashes", []):
                return False, "Exact script hash duplicate"

        excl_norm = normalize_text(exclude_topic) if exclude_topic else ""

        for old_topic in b.get("topics", [])[:200]:
            if excl_norm and normalize_text(old_topic) == excl_norm:
                continue
            sim = compute_text_similarity(topic, old_topic)
            if sim > self.SIMILARITY_THRESHOLD:
                return False, f"Topic similarity {sim:.2f} > {self.SIMILARITY_THRESHOLD} with '{old_topic[:50]}'"

        for old_title in b.get("titles", [])[:200]:
            sim = compute_text_similarity(title, old_title)
            if sim > self.SIMILARITY_THRESHOLD:
                return False, f"Title similarity {sim:.2f} > {self.SIMILARITY_THRESHOLD} with '{old_title[:50]}'"

        desc_sig = normalize_text(description)[:400]
        for old_desc in b.get("description_sigs", [])[:150]:
            sim = compute_text_similarity(desc_sig, old_desc)
            if sim > self.DESCRIPTION_THRESHOLD:
                return False, f"Description similarity {sim:.2f} > {self.DESCRIPTION_THRESHOLD}"

        if hashtags:
            new_tags = {t.lower().strip() for t in hashtags if t.strip()}
            for old_set in b.get("hashtag_sets", [])[:100]:
                old_tags = {t.lower().strip() for t in old_set if t.strip()}
                if new_tags and old_tags:
                    overlap = len(new_tags & old_tags) / max(1, len(new_tags | old_tags))
                    if overlap > self.HASHTAG_THRESHOLD:
                        return False, f"Hashtag overlap {overlap:.2f} > {self.HASHTAG_THRESHOLD}"

        return True, "Unique"

    def record_entry(
        self,
        lang: str,
        slot_type: str,
        mode: str,
        topic: str,
        title: str,
        description: str,
        hashtags: List[str],
        narration: str,
        youtube_res: Dict[str, Any],
        facebook_res: Dict[str, Any],
        publish_utc: datetime,
        advance_series: bool = False,
    ) -> None:
        data = self._read()
        b = data["languages"][lang]

        if topic and topic not in b["topics"]:
            b["topics"].insert(0, topic)
            b["topics"] = b["topics"][:500]

        sh = hash_script(narration)
        if sh not in b["script_hashes"]:
            b["script_hashes"].insert(0, sh)
            b["script_hashes"] = b["script_hashes"][:500]

        if title:
            b["titles"].insert(0, title)
            b["titles"] = b["titles"][:500]

        desc_sig = normalize_text(description)[:400]
        if desc_sig:
            b["description_sigs"].insert(0, desc_sig)
            b["description_sigs"] = b["description_sigs"][:300]

        if hashtags:
            b["hashtag_sets"].insert(0, hashtags)
            b["hashtag_sets"] = b["hashtag_sets"][:300]

        if advance_series:
            cur = int(b.get("series_counter", 1))
            b["series_counter"] = 1 if cur >= 5 else cur + 1

        b["hook_angle_idx"] = (int(b.get("hook_angle_idx", 0)) + 1) % len(self.HOOK_ANGLES_4)
        if mode == "short" or slot_type.startswith("short_"):
            sph = b.setdefault("short_publish_history", [])
            pub_iso = publish_utc.isoformat()
            if pub_iso not in sph:
                sph.insert(0, pub_iso)
                b["short_publish_history"] = sph[:30]

        bdt_date = publish_utc.astimezone(BDT_TZ).strftime("%Y-%m-%d")
        if slot_type == "long" or mode in ("medium", "deep_dive"):
            b.setdefault("daily_long_videos", {})[bdt_date] = {
                "mode": mode,
                "title": title,
                "topic": topic,
                "youtube_video_id": youtube_res.get("video_id"),
                "youtube_url": youtube_res.get("url"),
                "facebook_video_id": facebook_res.get("video_id"),
                "facebook_url": facebook_res.get("url"),
                "publish_utc": publish_utc.isoformat(),
            }
            # Retain only last 14 days of daily_long_videos
            keys = sorted(b["daily_long_videos"].keys(), reverse=True)[:14]
            b["daily_long_videos"] = {k: b["daily_long_videos"][k] for k in keys}

        slot_key = slot_type if slot_type in ("short_1", "short_2", "short_3", "long") else mode
        b.setdefault("slot_status", {})[slot_key] = {
            "date_bdt": bdt_date,
            "mode": mode,
            "title": title,
            "publish_utc": publish_utc.isoformat(),
            "youtube_url": youtube_res.get("url"),
            "youtube_status": "quota_skipped" if youtube_res.get("quota_exceeded") else ("scheduled" if youtube_res.get("video_id") else "skipped"),
            "facebook_url": facebook_res.get("url"),
            "facebook_status": "scheduled" if facebook_res.get("video_id") else "skipped",
        }

        self._write(data)
        logger.info("[%s] Recorded history_db entry for slot=%s", lang, slot_key)

    def get_todays_long_video(self, lang: str, target_date_bdt: Optional[str] = None) -> Optional[Dict[str, Any]]:
        data = self._read()
        daily = data["languages"][lang].get("daily_long_videos", {})
        if not daily:
            return None
        if target_date_bdt and target_date_bdt in daily:
            return daily[target_date_bdt]
        # Fallback to most recent recorded long video
        latest_key = sorted(daily.keys(), reverse=True)[0]
        return daily[latest_key]
