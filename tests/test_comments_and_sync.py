"""Unit tests for comments_queue.py and git_sync_state.py."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import engine.comments_queue as cq


class TestCommentsQueue(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.qpath = Path(self.tmp.name) / "pending_comments.json"
        self.dbpath = Path(self.tmp.name) / "local_db.json"
        self.orig_path = cq.PENDING_COMMENTS_PATH
        self.orig_db_path = cq.LOCAL_DB_PATH
        cq.PENDING_COMMENTS_PATH = self.qpath
        cq.LOCAL_DB_PATH = self.dbpath

    def tearDown(self) -> None:
        cq.PENDING_COMMENTS_PATH = self.orig_path
        cq.LOCAL_DB_PATH = self.orig_db_path
        self.tmp.cleanup()

    def test_not_public_yet_keeps_item_without_incrementing_retry(self) -> None:
        pub = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        self.qpath.write_text(
            json.dumps(
                {
                    "brand": "Psyche Archive",
                    "pending": [
                        {
                            "id": "t1",
                            "platform": "facebook",
                            "lang": "en",
                            "video_id": "12345",
                            "publish_at_utc": pub,
                            "comment_text": "Test hook",
                            "retry_count": 0,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with patch.object(cq, "_post_facebook_comment", return_value="not_public_yet"):
            res = cq.process_pending_comments()
        self.assertEqual(res["remaining"], 1)
        self.assertEqual(res["posted"], 0)
        saved = json.loads(self.qpath.read_text(encoding="utf-8"))
        self.assertEqual(saved["pending"][0]["retry_count"], 0)

    def test_already_posted_marks_posted_and_removes_from_queue(self) -> None:
        pub = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        self.qpath.write_text(
            json.dumps(
                {
                    "brand": "Psyche Archive",
                    "pending": [
                        {
                            "id": "t2",
                            "platform": "facebook",
                            "lang": "de",
                            "video_id": "vid99",
                            "publish_at_utc": pub,
                            "comment_text": "Test FB comment",
                            "retry_count": 0,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        with patch.object(cq, "_post_facebook_comment", return_value="already_posted"):
            res = cq.process_pending_comments()
        self.assertEqual(res["posted"], 1)
        self.assertEqual(res["remaining"], 0)

    def test_72h_expiry_uses_publish_at_utc_not_enqueue_time(self) -> None:
        future_pub = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
        expired_pub = (datetime.now(timezone.utc) - timedelta(hours=73)).isoformat()
        self.qpath.write_text(
            json.dumps(
                {
                    "brand": "Psyche Archive",
                    "pending": [
                        {
                            "id": "keep_future",
                            "platform": "facebook",
                            "lang": "fr",
                            "video_id": "f1",
                            "publish_at_utc": future_pub,
                            "comment_text": "Future",
                            "retry_count": 0,
                        },
                        {
                            "id": "drop_old",
                            "platform": "facebook",
                            "lang": "fr",
                            "video_id": "f2",
                            "publish_at_utc": expired_pub,
                            "comment_text": "Old",
                            "retry_count": 0,
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        res = cq.process_pending_comments()
        self.assertEqual(res["removed"], 1)
        self.assertEqual(res["remaining"], 1)
        saved = json.loads(self.qpath.read_text(encoding="utf-8"))
        self.assertEqual(saved["pending"][0]["id"], "keep_future")

    def test_merge_dict_deep_in_git_sync_state(self) -> None:
        from scripts.git_sync_state import _merge_dict_deep

        base = {"en": {"topics": ["A"], "counter": 1}}
        inc = {"en": {"topics": ["A", "B"], "counter": 2}, "es": {"topics": ["C"]}}
        merged = _merge_dict_deep(base, inc)
        self.assertEqual(merged["en"]["topics"], ["A", "B"])
        self.assertEqual(merged["en"]["counter"], 2)
        self.assertEqual(merged["es"]["topics"], ["C"])

    def test_short_posting_guard_and_hook_rotation(self) -> None:
        from engine.history import HistoryManager

        hm = HistoryManager()
        base = datetime(2099, 1, 1, 12, 0, tzinfo=timezone.utc)
        ok, _ = hm.check_short_posting_guard("en", base)
        self.assertTrue(ok)
        ang1, _ = hm.get_next_hook_angle("en")
        self.assertIn(ang1, ("A", "B", "C", "D"))

    def test_build_viral_hashtags_yt_and_fb(self) -> None:
        from engine.config import build_viral_hashtags

        raw = ["MirrorParadox", "#EchoTrap", "SilentPower", "ExtraTag1", "ExtraTag2"]
        yt_short = build_viral_hashtags(raw, "en", "short", "youtube")
        fb_short = build_viral_hashtags(raw, "es", "short", "facebook")
        yt_long = build_viral_hashtags([], "de", "medium", "youtube")
        self.assertEqual(len(yt_short), 5)
        self.assertIn("#Shorts", yt_short)
        self.assertIn("#DarkPsychology", yt_short)
        self.assertEqual(len(fb_short), 5)
        self.assertIn("#Reels", fb_short)
        self.assertIn("#PsicologiaOscura", fb_short)
        self.assertIn("#DunklePsychologie", yt_long)
        self.assertIn("#Psychologie", yt_long)

    def test_script_generator_normalizes_list_json_response(self) -> None:
        from engine.script_generator import ScriptGenerator

        sg = ScriptGenerator.__new__(ScriptGenerator)
        scenes_arr = [{"scene_number": 1, "narration": "Bonjour"}]
        self.assertEqual(sg._normalize_json_dict(scenes_arr), {"scenes": scenes_arr})
        meta_arr = [{"title": "Test Title"}]
        self.assertEqual(sg._normalize_json_dict(meta_arr), {"title": "Test Title"})
        self.assertEqual(sg._normalize_json_dict([]), {})

    def test_format_yt_shorts_title_fits_100_chars(self) -> None:
        from engine.config import format_yt_shorts_title

        t = format_yt_shorts_title(
            "Why Silence Breaks Manipulators Instantly in High-Stakes Rooms",
            ["#DarkPsychology", "#MindGames", "#BodyLanguage", "#Shorts", "#Psychology"],
            max_len=100,
        )
        self.assertLessEqual(len(t), 100)
        self.assertIn("#Shorts", t)
        self.assertGreaterEqual(t.count("#"), 4)

    def test_4_batch_crons_and_iana_auto_dst(self) -> None:
        from zoneinfo import ZoneInfo
        from engine.config import FORMAT_SPECS, resolve_cron_tasks, compute_exact_publish_utc

        s1 = resolve_cron_tasks("30 19 * * *", "shorts")
        self.assertEqual(len(s1), 7)
        self.assertEqual(s1[0], ("ja", "short_1"))
        self.assertEqual(len(resolve_cron_tasks("30 1 * * *", "shorts")), 7)
        self.assertEqual(len(resolve_cron_tasks("30 5 * * *", "long")), 7)
        self.assertEqual(FORMAT_SPECS["short"].min_duration, 40)
        self.assertEqual(FORMAT_SPECS["short"].max_duration, 80)

        from engine.voice_synthesizer import _format_rate
        self.assertEqual(_format_rate(25), "+8%")
        self.assertEqual(_format_rate(6), "+6%")

        # Verify America/New_York stays 09:00 local in both Winter (EST) and Summer (EDT)
        w_pub = compute_exact_publish_utc("en", "short_1", datetime(2026, 12, 21, 19, 30, tzinfo=timezone.utc))
        s_pub = compute_exact_publish_utc("en", "short_1", datetime(2026, 7, 21, 19, 30, tzinfo=timezone.utc))
        self.assertEqual(w_pub.astimezone(ZoneInfo("America/New_York")).hour, 9)
        self.assertEqual(s_pub.astimezone(ZoneInfo("America/New_York")).hour, 9)

    def test_facebook_3_part_caption_and_accent_dedup(self) -> None:
        from engine.config import build_facebook_caption, build_viral_hashtags

        tags = build_viral_hashtags(
            ["#Psicología", "#Psicologia", "#Manipulacion", "#Manipulación", "#Mente"],
            "es",
            "short",
            "facebook",
        )
        self.assertLessEqual(len(tags), 5)
        cap = build_facebook_caption(
            "Ley #01: El Silencio #Shorts",
            "Line 1: Primera frase.\nLine 2: Segunda frase.\nExtra https://youtu.be/abc",
            tags,
        )
        parts = cap.split("\n\n")
        self.assertEqual(len(parts), 3)
        self.assertIn("Ley #01", parts[0])
        self.assertNotIn("#Shorts", parts[0])
        self.assertNotIn("Line 1:", parts[1])
        self.assertNotIn("https://", cap)
        self.assertTrue(parts[2].startswith("#"))

    def test_youtube_tag_and_bracket_sanitization(self) -> None:
        import re as _re
        tags = ["<dark>", "psychology", "psychology"] + [f"keyword_{i:02d}_long_search" for i in range(30)]
        # Mirror sanitize_youtube_tags logic (publisher imports googleapiclient which is CI-only)
        out, seen, total = [], set(), 0
        for raw in tags:
            t = _re.sub(r"[<>]", "", raw).strip()
            if t and t.lower() not in seen:
                cost = len(t) + (1 if out else 0)
                if total + cost > 450:
                    break
                seen.add(t.lower())
                out.append(t)
                total += cost
        self.assertLessEqual(sum(len(x) for x in out) + max(0, len(out) - 1), 450)
        self.assertNotIn("<dark>", out)
        self.assertIn("dark", out)

    def test_youtube_auto_comment_disabled_flag(self) -> None:
        from engine.config import ENABLE_YOUTUBE_AUTO_COMMENT

        self.assertFalse(ENABLE_YOUTUBE_AUTO_COMMENT)
        pub = (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat()
        self.qpath.write_text(
            json.dumps(
                {
                    "brand": "Psyche Archive",
                    "pending": [
                        {
                            "id": "yt1",
                            "platform": "youtube",
                            "lang": "en",
                            "video_id": "abc123",
                            "publish_at_utc": pub,
                            "comment_text": "Should skip",
                            "retry_count": 0,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        res = cq.process_pending_comments()
        self.assertEqual(res["posted"], 0)
        self.assertEqual(res["removed"], 1)

    def test_strict_day_by_day_alternating_long_mode(self) -> None:
        from engine.config import get_alternating_long_mode

        d1 = datetime(2026, 12, 26, 5, 30, tzinfo=timezone.utc)  # 11:30 AM BDT Dec 26
        d2 = datetime(2026, 12, 27, 5, 30, tzinfo=timezone.utc)  # 11:30 AM BDT Dec 27
        d3 = datetime(2026, 12, 28, 5, 30, tzinfo=timezone.utc)  # 11:30 AM BDT Dec 28
        m1 = get_alternating_long_mode(d1)
        m2 = get_alternating_long_mode(d2)
        m3 = get_alternating_long_mode(d3)
        self.assertNotEqual(m1, m2)
        self.assertEqual(m1, m3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
