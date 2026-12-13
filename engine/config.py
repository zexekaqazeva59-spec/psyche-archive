"""Centralized configuration, schedule logic, and cross-platform font resolution."""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

CONFIG_PATH = BASE_DIR / "config" / "channels.json"
TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"
SFX_DIR = BASE_DIR / "sfx"
FONTS_DIR = BASE_DIR / "fonts"
LOCAL_DB_PATH = BASE_DIR / "data" / "local_db.json"

for _dir in (TEMP_DIR, OUTPUT_DIR, LOCAL_DB_PATH.parent):
    _dir.mkdir(parents=True, exist_ok=True)


def setup_logging() -> logging.Logger:
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    return logging.getLogger("psyche_archive")


logger = setup_logging()


@dataclass(frozen=True)
class FormatSpec:
    mode: str
    width: int
    height: int
    fps: int
    min_duration: int
    max_duration: int
    target_words_min: int
    target_words_max: int
    scenes_min: int
    scenes_max: int
    is_short: bool
    aspect_ratio: str


FORMAT_SPECS: Dict[str, FormatSpec] = {
    "short": FormatSpec(
        mode="short",
        width=1080,
        height=1920,
        fps=30,
        min_duration=28,
        max_duration=42,
        target_words_min=85,
        target_words_max=105,
        scenes_min=10,
        scenes_max=12,
        is_short=True,
        aspect_ratio="9:16",
    ),
    "medium": FormatSpec(
        mode="medium",
        width=1920,
        height=1080,
        fps=30,
        min_duration=480,
        max_duration=720,
        target_words_min=1350,
        target_words_max=1750,
        scenes_min=24,
        scenes_max=32,
        is_short=False,
        aspect_ratio="16:9",
    ),
    "deep_dive": FormatSpec(
        mode="deep_dive",
        width=1920,
        height=1080,
        fps=30,
        min_duration=1800,
        max_duration=2400,
        target_words_min=4800,
        target_words_max=6200,
        scenes_min=45,
        scenes_max=65,
        is_short=False,
        aspect_ratio="16:9",
    ),
}


def load_channels_config() -> Dict[str, Any]:
    with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
        return json.load(fh)


CHANNELS_CONFIG = load_channels_config()
CHANNELS: Dict[str, Dict[str, Any]] = CHANNELS_CONFIG["channels"]


def get_languages_for_region(region: str) -> List[str]:
    region_norm = (region or "all").strip().lower()
    if region_norm == "all":
        return list(CHANNELS.keys())
    return [
        code for code, info in CHANNELS.items() if info.get("region") == region_norm
    ]


def determine_auto_mode_and_region(now_utc: Optional[datetime] = None) -> tuple[str, str]:
    """Resolve mode & region for our 3 non-conflicting daily UTC slots:
    - Slot 1 (06:17 UTC): Asia Shorts (ja, ko) -> publish 11:30 UTC
    - Slot 2 (14:17 UTC): West Shorts (en, es, de, fr, pt) -> publish 19:30 UTC
    - Slot 3 (21:17 UTC): Night Mega Slot -> publish 02:30 UTC (+1 day):
        Tue (1) & Thu (3): Medium (8-12m) all 7 languages
        Sat (5): Deep-Dive (30-40m) all 7 languages
        Sun (6), Mon (0), Wed (2), Fri (4): 2nd Shorts all 7 languages
    """
    now = now_utc or datetime.now(timezone.utc)
    hour = now.hour
    weekday = now.weekday()  # Mon=0 .. Sun=6

    if 4 <= hour < 12:
        return "short", "asia"
    if 12 <= hour < 19:
        return "short", "west"

    # Night Mega Slot (19:00 - 03:59 UTC): map post-midnight jitter back to the evening slot day
    effective_weekday = weekday if hour >= 19 else (now - timedelta(days=1)).weekday()
    if effective_weekday in (1, 3):  # Tuesday, Thursday
        return "medium", "all"
    if effective_weekday == 5:  # Saturday
        return "deep_dive", "all"
    return "short", "all"


def compute_publish_at_utc(
    region: str,
    mode: str,
    now_utc: Optional[datetime] = None,
) -> datetime:
    """Compute scheduled publish UTC timestamp with a 5+ hour safety buffer."""
    now = now_utc or datetime.now(timezone.utc)
    reg = (region or "all").lower()

    if reg == "asia" and mode == "short" and 4 <= now.hour < 12:
        target = now.replace(hour=11, minute=30, second=0, microsecond=0)
    elif reg == "west" and mode == "short" and 12 <= now.hour < 19:
        target = now.replace(hour=19, minute=30, second=0, microsecond=0)
    else:
        # Night Mega Slot publishes at 02:30 UTC next day (or today if after midnight)
        if now.hour >= 19:
            target = (now + timedelta(days=1)).replace(
                hour=2, minute=30, second=0, microsecond=0
            )
        else:
            target = now.replace(hour=2, minute=30, second=0, microsecond=0)

    # Guarantee at least 30 minutes lead time for manual/late runs
    if target <= now + timedelta(minutes=30):
        target = now + timedelta(hours=5, minutes=15)
    return target


def _fc_match(pattern: str) -> Optional[str]:
    if not shutil.which("fc-match"):
        return None
    try:
        res = subprocess.run(
            ["fc-match", "-f", "%{file}", pattern],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        path = res.stdout.strip()
        if path and Path(path).is_file():
            return path
    except Exception:
        pass
    return None


def resolve_font_for_language(lang: str, weight: str = "bold") -> Dict[str, str]:
    """Return both font_name (for ASS/libass) and font_path (for Pillow) on Linux & Windows."""
    is_cjk = lang in ("ja", "ko")
    is_windows = platform.system().lower() == "windows"

    # 1. Check bundled fonts directory first
    if FONTS_DIR.exists():
        for ext in ("*.ttf", "*.otf", "*.ttc"):
            for fp in FONTS_DIR.glob(ext):
                name_low = fp.name.lower()
                if is_cjk and ("noto" in name_low or "cjk" in name_low):
                    return {
                        "font_name": "Noto Sans CJK JP" if lang == "ja" else "Noto Sans CJK KR",
                        "font_path": str(fp),
                    }
                if not is_cjk and "montserrat" in name_low:
                    return {"font_name": "Montserrat", "font_path": str(fp)}

    if is_cjk:
        if is_windows:
            candidates = (
                [
                    ("Yu Gothic", r"C:\Windows\Fonts\YuGothB.ttc"),
                    ("Meiryo", r"C:\Windows\Fonts\meiryob.ttc"),
                    ("MS Gothic", r"C:\Windows\Fonts\msgothic.ttc"),
                ]
                if lang == "ja"
                else [
                    ("Malgun Gothic", r"C:\Windows\Fonts\malgunbd.ttf"),
                    ("Malgun Gothic", r"C:\Windows\Fonts\malgun.ttf"),
                ]
            )
            for fname, fpath in candidates:
                if Path(fpath).is_file():
                    return {"font_name": fname, "font_path": fpath}
        else:
            cjk_pattern = (
                "Noto Sans CJK JP:bold" if lang == "ja" else "Noto Sans CJK KR:bold"
            )
            matched = _fc_match(cjk_pattern) or _fc_match("Noto Sans CJK")
            linux_paths = [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
            ]
            chosen = matched or next((p for p in linux_paths if Path(p).is_file()), "")
            return {
                "font_name": "Noto Sans CJK JP" if lang == "ja" else "Noto Sans CJK KR",
                "font_path": chosen,
            }

    # Latin languages (en, es, de, fr, pt)
    if is_windows:
        win_candidates = [
            ("Montserrat", r"C:\Windows\Fonts\Montserrat-Black.ttf"),
            ("Montserrat", r"C:\Windows\Fonts\Montserrat-Bold.ttf"),
            ("Segoe UI", r"C:\Windows\Fonts\seguibl.ttf"),
            ("Arial", r"C:\Windows\Fonts\arialbd.ttf"),
        ]
        for fname, fpath in win_candidates:
            if Path(fpath).is_file():
                return {"font_name": fname, "font_path": fpath}
        return {"font_name": "Arial", "font_path": r"C:\Windows\Fonts\arial.ttf"}

    # Linux (ubuntu-latest with fonts-montserrat / fonts-dejavu-core)
    pattern = "Montserrat:black" if weight == "black" else "Montserrat:bold"
    matched = _fc_match(pattern) or _fc_match("Montserrat") or _fc_match("DejaVu Sans:bold")
    linux_fallbacks = [
        "/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf",
        "/usr/share/fonts/truetype/montserrat/Montserrat-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    ]
    chosen = matched or next((p for p in linux_fallbacks if Path(p).is_file()), "")
    font_name = "Montserrat" if chosen and "montserrat" in chosen.lower() else "DejaVu Sans"
    return {"font_name": font_name, "font_path": chosen}


def get_env_for_channel(lang: str) -> Dict[str, str]:
    ch = CHANNELS[lang]
    return {
        "yt_refresh_token": os.getenv(ch["yt_token_env"], "").strip(),
        "fb_page_id": os.getenv(ch["fb_page_id_env"], "").strip(),
        "fb_page_token": os.getenv(ch["fb_token_env"], "").strip(),
    }
