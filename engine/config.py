"""Centralized configuration, 28-slot BDT->UTC prime-time schedule, and cross-platform font resolution."""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

CONFIG_PATH = BASE_DIR / "config" / "channels.json"
TEMP_DIR = BASE_DIR / "temp"
OUTPUT_DIR = BASE_DIR / "output"
SFX_DIR = BASE_DIR / "sfx"
FONTS_DIR = BASE_DIR / "fonts"
LOCAL_DB_PATH = BASE_DIR / "data" / "local_db.json"
HISTORY_DB_PATH = BASE_DIR / "data" / "history_db.json"
PLAYLISTS_CACHE_PATH = BASE_DIR / "data" / "playlists_cache.json"
PENDING_COMMENTS_PATH = BASE_DIR / "data" / "pending_comments.json"

BDT_TZ = timezone(timedelta(hours=6))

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
        fps=60,
        min_duration=28,
        max_duration=42,
        target_words_min=85,
        target_words_max=105,
        scenes_min=10,
        scenes_max=14,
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


# Auto-DST IANA Native Country Schedule + 4 Daily Render Batches (BDT = UTC+6)
BATCH_LANG_ORDER: List[str] = ["ja", "ko", "de", "fr", "es", "pt", "en"]

BATCH_CRONS: Dict[str, Tuple[str, str]] = {
    "0 17 * * *": ("shorts", "short_1"),   # Batch 1: 11:00 PM BST
    "40 23 * * *": ("shorts", "short_2"),  # Batch 2: 05:40 AM BST
    "0 4 * * *": ("long", "long"),         # Batch 3: 10:00 AM BST
    "30 8 * * *": ("shorts", "short_3"),   # Batch 4: 02:30 PM BST
}

COUNTRY_SCHEDULE: Dict[Tuple[str, str], Dict[str, Any]] = {
    # Japanese (Asia/Tokyo)
    ("ja", "short_1"): {"iana_tz": "Asia/Tokyo", "local_hm": (8, 0), "publish_bdt": (5, 0), "publish_utc": (23, 0)},
    ("ja", "short_2"): {"iana_tz": "Asia/Tokyo", "local_hm": (12, 30), "publish_bdt": (9, 30), "publish_utc": (3, 30)},
    ("ja", "long"): {"iana_tz": "Asia/Tokyo", "local_hm": (18, 0), "publish_bdt": (15, 0), "publish_utc": (9, 0)},
    ("ja", "short_3"): {"iana_tz": "Asia/Tokyo", "local_hm": (21, 0), "publish_bdt": (18, 0), "publish_utc": (12, 0)},
    # Korean (Asia/Seoul)
    ("ko", "short_1"): {"iana_tz": "Asia/Seoul", "local_hm": (8, 30), "publish_bdt": (5, 30), "publish_utc": (23, 30)},
    ("ko", "short_2"): {"iana_tz": "Asia/Seoul", "local_hm": (13, 0), "publish_bdt": (10, 0), "publish_utc": (4, 0)},
    ("ko", "long"): {"iana_tz": "Asia/Seoul", "local_hm": (18, 30), "publish_bdt": (15, 30), "publish_utc": (9, 30)},
    ("ko", "short_3"): {"iana_tz": "Asia/Seoul", "local_hm": (21, 30), "publish_bdt": (18, 30), "publish_utc": (12, 30)},
    # German (Europe/Berlin)
    ("de", "short_1"): {"iana_tz": "Europe/Berlin", "local_hm": (9, 0), "publish_bdt": (14, 0), "publish_utc": (8, 0)},
    ("de", "short_2"): {"iana_tz": "Europe/Berlin", "local_hm": (13, 0), "publish_bdt": (18, 0), "publish_utc": (12, 0)},
    ("de", "long"): {"iana_tz": "Europe/Berlin", "local_hm": (17, 0), "publish_bdt": (22, 0), "publish_utc": (16, 0)},
    ("de", "short_3"): {"iana_tz": "Europe/Berlin", "local_hm": (21, 0), "publish_bdt": (2, 0), "publish_utc": (20, 0)},
    # French (Europe/Paris)
    ("fr", "short_1"): {"iana_tz": "Europe/Paris", "local_hm": (9, 30), "publish_bdt": (14, 30), "publish_utc": (8, 30)},
    ("fr", "short_2"): {"iana_tz": "Europe/Paris", "local_hm": (13, 30), "publish_bdt": (18, 30), "publish_utc": (12, 30)},
    ("fr", "long"): {"iana_tz": "Europe/Paris", "local_hm": (17, 30), "publish_bdt": (22, 30), "publish_utc": (16, 30)},
    ("fr", "short_3"): {"iana_tz": "Europe/Paris", "local_hm": (21, 30), "publish_bdt": (2, 30), "publish_utc": (20, 30)},
    # Spanish (America/Mexico_City — LatAm + Spain overlap)
    ("es", "short_1"): {"iana_tz": "America/Mexico_City", "local_hm": (6, 30), "publish_bdt": (18, 30), "publish_utc": (12, 30)},
    ("es", "short_2"): {"iana_tz": "America/Mexico_City", "local_hm": (11, 30), "publish_bdt": (23, 30), "publish_utc": (17, 30)},
    ("es", "long"): {"iana_tz": "America/Mexico_City", "local_hm": (14, 30), "publish_bdt": (2, 30), "publish_utc": (20, 30)},
    ("es", "short_3"): {"iana_tz": "America/Mexico_City", "local_hm": (18, 30), "publish_bdt": (6, 30), "publish_utc": (0, 30)},
    # Portuguese (America/Sao_Paulo — Brazil + Portugal overlap)
    ("pt", "short_1"): {"iana_tz": "America/Sao_Paulo", "local_hm": (10, 0), "publish_bdt": (19, 0), "publish_utc": (13, 0)},
    ("pt", "short_2"): {"iana_tz": "America/Sao_Paulo", "local_hm": (15, 0), "publish_bdt": (0, 0), "publish_utc": (18, 0)},
    ("pt", "long"): {"iana_tz": "America/Sao_Paulo", "local_hm": (18, 0), "publish_bdt": (3, 0), "publish_utc": (21, 0)},
    ("pt", "short_3"): {"iana_tz": "America/Sao_Paulo", "local_hm": (21, 30), "publish_bdt": (6, 30), "publish_utc": (0, 30)},
    # English (America/New_York)
    ("en", "short_1"): {"iana_tz": "America/New_York", "local_hm": (9, 0), "publish_bdt": (20, 0), "publish_utc": (14, 0)},
    ("en", "short_2"): {"iana_tz": "America/New_York", "local_hm": (14, 0), "publish_bdt": (1, 0), "publish_utc": (19, 0)},
    ("en", "long"): {"iana_tz": "America/New_York", "local_hm": (18, 0), "publish_bdt": (5, 0), "publish_utc": (23, 0)},
    ("en", "short_3"): {"iana_tz": "America/New_York", "local_hm": (21, 0), "publish_bdt": (8, 0), "publish_utc": (2, 0)},
}


def resolve_cron_tasks(cron_expr: str, pipeline_kind: str = "all") -> List[Tuple[str, str]]:
    """Map exact 4-batch GitHub Actions cron expression to all 7 languages in priority order."""
    norm = " ".join((cron_expr or "").strip().split())
    batch = BATCH_CRONS.get(norm)
    if batch:
        b_kind, slot_type = batch
        if pipeline_kind in ("all", b_kind):
            return [(lang, slot_type) for lang in BATCH_LANG_ORDER]
    return []


def compute_exact_publish_utc(
    lang: str,
    slot_type: str,
    now_utc: Optional[datetime] = None,
) -> datetime:
    """Compute exact auto-DST target UTC publish datetime from the country's IANA timezone (>= 20m in future)."""
    now = now_utc or datetime.now(timezone.utc)
    entry = COUNTRY_SCHEDULE.get((lang, slot_type))
    if not entry:
        return now + timedelta(hours=6)

    tz = ZoneInfo(entry["iana_tz"])
    l_h, l_m = entry["local_hm"]
    local_now = now.astimezone(tz)
    candidate_local = local_now.replace(hour=l_h, minute=l_m, second=0, microsecond=0)
    if candidate_local.astimezone(timezone.utc) <= now + timedelta(minutes=20):
        candidate_local = (local_now + timedelta(days=1)).replace(hour=l_h, minute=l_m, second=0, microsecond=0)
    return candidate_local.astimezone(timezone.utc)


def get_alternating_long_mode(publish_utc: datetime) -> str:
    """Alternate Long Video mode by target publish day of week (BDT):
    - Sat (5), Mon (0), Wed (2), Fri (4): 8-12 min case-study ('medium')
    - Sun (6), Tue (1), Thu (3): 30-40 min mega deep-dive ('deep_dive')
    """
    publish_bdt = publish_utc.astimezone(BDT_TZ)
    if publish_bdt.weekday() in (5, 0, 2, 4):
        return "medium"
    return "deep_dive"


def get_languages_for_region(region: str) -> List[str]:
    region_norm = (region or "all").strip().lower()
    if region_norm == "all":
        return list(CHANNELS.keys())
    return [
        code for code, info in CHANNELS.items() if info.get("region") == region_norm
    ]


def determine_auto_mode_and_region(now_utc: Optional[datetime] = None) -> tuple[str, str]:
    """Legacy fallback auto-resolver when triggered manually without a cron slot."""
    now = now_utc or datetime.now(timezone.utc)
    return get_alternating_long_mode(now + timedelta(hours=6)), "all"


def compute_publish_at_utc(
    region: str,
    mode: str,
    now_utc: Optional[datetime] = None,
) -> datetime:
    """Fallback publish timestamp (~6 hours ahead) when not triggered by a country slot."""
    now = now_utc or datetime.now(timezone.utc)
    return now + timedelta(hours=6)


CORE_VIRAL_HASHTAGS: Dict[str, List[str]] = {
    "en": ["#DarkPsychology", "#Psychology"],
    "es": ["#PsicologiaOscura", "#Psicologia"],
    "de": ["#DunklePsychologie", "#Psychologie"],
    "fr": ["#PsychologieSombre", "#Psychologie"],
    "pt": ["#PsicologiaSombria", "#Psicologia"],
    "ja": ["#ダーク心理学", "#心理学"],
    "ko": ["#다크심리학", "#심리학"],
}


def build_viral_hashtags(raw_tags: List[str], lang: str, mode: str, platform: str) -> List[str]:
    """Build 5 clean, high-discovery hashtags: 3 fresh topic tags + 2 high-volume core/format tags."""
    cleaned: List[str] = []
    seen: set[str] = set()
    for t in raw_tags or []:
        s = str(t).strip().replace("#", "").replace(" ", "")
        if not s:
            continue
        low = s.lower()
        if low in seen or low in ("shorts", "reels", "fyp", "viral"):
            continue
        seen.add(low)
        cleaned.append(f"#{s}")

    final_tags = cleaned[:3]
    core_pool = list(CORE_VIRAL_HASHTAGS.get(lang, CORE_VIRAL_HASHTAGS["en"]))
    if mode == "short":
        fmt_tag = "#Shorts" if platform == "youtube" else "#Reels"
        mandatory = [fmt_tag, core_pool[0]]
    else:
        mandatory = core_pool[:2]

    for mtag in mandatory:
        if mtag.lower().lstrip("#") not in {x.lower().lstrip("#") for x in final_tags}:
            final_tags.append(mtag)

    for extra in cleaned[3:] + core_pool:
        if len(final_tags) >= 5:
            break
        if extra.lower().lstrip("#") not in {x.lower().lstrip("#") for x in final_tags}:
            final_tags.append(extra)
    return final_tags[:5]


def format_yt_shorts_title(base_title: str, hashtags: List[str], max_len: int = 100) -> str:
    """Fit <Hook Title> #Shorts #<Tag1> ... #<Tag4> cleanly inside 100 chars without cutting words."""
    clean = re.sub(r"https?://\S+|www\.\S+", "", base_title or "", flags=re.IGNORECASE)
    clean = re.sub(r"\s+", " ", clean).strip(" -|:")
    # Strip any trailing hashtags already in title to rebuild cleanly
    clean = re.sub(r"(?:\s+#\S+)+$", "", clean).strip()

    ordered_tags: List[str] = ["#Shorts"]
    for ht in hashtags or []:
        h = ht if str(ht).startswith("#") else f"#{ht}"
        h = re.sub(r"\s+", "", h)
        if h and h.lower() != "#shorts" and h.lower() not in {x.lower() for x in ordered_tags}:
            ordered_tags.append(h)
        if len(ordered_tags) >= 5:
            break

    # Reserve room for #Shorts + at least 3 tags if title is long, smart-trimming at word boundary
    min_tag_block = " " + " ".join(ordered_tags[:4])
    max_title_budget = max(30, max_len - len(min_tag_block))
    if len(clean) > max_title_budget:
        trimmed = clean[:max_title_budget].rsplit(" ", 1)[0].rstrip(" ,;:-")
        clean = trimmed if len(trimmed) >= 18 else clean[:max_title_budget].rstrip(" ,;:-")

    result = f"{clean} #Shorts"
    for ht in ordered_tags[1:]:
        cand = f"{result} {ht}"
        if len(cand) <= max_len:
            result = cand
    return result[:max_len]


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
