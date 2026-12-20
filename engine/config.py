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


# Exact Country Prime-Time Schedule (BDT = UTC+6, Render 6h early, +20m offset from Horizon Archive)
# Format: (lang, slot_type): {"publish_bdt": (HH, MM), "render_utc": (HH, MM), "publish_utc": (HH, MM)}
COUNTRY_SCHEDULE: Dict[Tuple[str, str], Dict[str, Tuple[int, int]]] = {
    # Japanese (Tokyo)
    ("ja", "short_1"): {"publish_bdt": (9, 20), "render_utc": (21, 20), "publish_utc": (3, 20)},
    ("ja", "short_2"): {"publish_bdt": (15, 20), "render_utc": (3, 20), "publish_utc": (9, 20)},
    ("ja", "long"): {"publish_bdt": (17, 20), "render_utc": (5, 20), "publish_utc": (11, 20)},
    ("ja", "short_3"): {"publish_bdt": (19, 20), "render_utc": (7, 20), "publish_utc": (13, 20)},
    # Korean (Seoul)
    ("ko", "short_1"): {"publish_bdt": (9, 50), "render_utc": (21, 50), "publish_utc": (3, 50)},
    ("ko", "short_2"): {"publish_bdt": (15, 50), "render_utc": (3, 50), "publish_utc": (9, 50)},
    ("ko", "long"): {"publish_bdt": (17, 50), "render_utc": (5, 50), "publish_utc": (11, 50)},
    ("ko", "short_3"): {"publish_bdt": (19, 50), "render_utc": (7, 50), "publish_utc": (13, 50)},
    # German (Berlin)
    ("de", "short_1"): {"publish_bdt": (18, 20), "render_utc": (6, 20), "publish_utc": (12, 20)},
    ("de", "short_2"): {"publish_bdt": (23, 20), "render_utc": (11, 20), "publish_utc": (17, 20)},
    ("de", "long"): {"publish_bdt": (1, 20), "render_utc": (13, 20), "publish_utc": (19, 20)},
    ("de", "short_3"): {"publish_bdt": (3, 20), "render_utc": (15, 20), "publish_utc": (21, 20)},
    # French (Paris)
    ("fr", "short_1"): {"publish_bdt": (18, 35), "render_utc": (6, 35), "publish_utc": (12, 35)},
    ("fr", "short_2"): {"publish_bdt": (23, 35), "render_utc": (11, 35), "publish_utc": (17, 35)},
    ("fr", "long"): {"publish_bdt": (1, 35), "render_utc": (13, 35), "publish_utc": (19, 35)},
    ("fr", "short_3"): {"publish_bdt": (3, 35), "render_utc": (15, 35), "publish_utc": (21, 35)},
    # Spanish (Spain / LatAm)
    ("es", "short_1"): {"publish_bdt": (18, 50), "render_utc": (6, 50), "publish_utc": (12, 50)},
    ("es", "short_2"): {"publish_bdt": (1, 20), "render_utc": (13, 20), "publish_utc": (19, 20)},
    ("es", "long"): {"publish_bdt": (3, 20), "render_utc": (15, 20), "publish_utc": (21, 20)},
    ("es", "short_3"): {"publish_bdt": (6, 20), "render_utc": (18, 20), "publish_utc": (0, 20)},
    # Portuguese (Brazil)
    ("pt", "short_1"): {"publish_bdt": (21, 20), "render_utc": (9, 20), "publish_utc": (15, 20)},
    ("pt", "short_2"): {"publish_bdt": (3, 20), "render_utc": (15, 20), "publish_utc": (21, 20)},
    ("pt", "long"): {"publish_bdt": (5, 20), "render_utc": (17, 20), "publish_utc": (23, 20)},
    ("pt", "short_3"): {"publish_bdt": (7, 20), "render_utc": (19, 20), "publish_utc": (1, 20)},
    # English (US / UK)
    ("en", "short_1"): {"publish_bdt": (23, 20), "render_utc": (11, 20), "publish_utc": (17, 20)},
    ("en", "short_2"): {"publish_bdt": (4, 20), "render_utc": (16, 20), "publish_utc": (22, 20)},
    ("en", "long"): {"publish_bdt": (6, 50), "render_utc": (18, 50), "publish_utc": (0, 50)},
    ("en", "short_3"): {"publish_bdt": (8, 50), "render_utc": (20, 50), "publish_utc": (2, 50)},
}


def resolve_cron_tasks(cron_expr: str, pipeline_kind: str = "all") -> List[Tuple[str, str]]:
    """Map exact GitHub Actions cron expression (e.g. '20 11 * * *') to (lang, slot_type) list."""
    parts = (cron_expr or "").strip().split()
    if len(parts) < 2:
        return []
    try:
        minute = int(parts[0])
        hour = int(parts[1])
    except ValueError:
        return []

    matches: List[Tuple[str, str]] = []
    for (lang, slot_type), times in COUNTRY_SCHEDULE.items():
        if pipeline_kind == "shorts" and not slot_type.startswith("short_"):
            continue
        if pipeline_kind == "long" and slot_type != "long":
            continue
        r_h, r_m = times["render_utc"]
        if r_h == hour and r_m == minute:
            matches.append((lang, slot_type))
    return sorted(matches)


def compute_exact_publish_utc(
    lang: str,
    slot_type: str,
    now_utc: Optional[datetime] = None,
) -> datetime:
    """Compute exact target UTC publish datetime (~6h after render, always >= 20m in the future)."""
    now = now_utc or datetime.now(timezone.utc)
    entry = COUNTRY_SCHEDULE.get((lang, slot_type))
    if not entry:
        return now + timedelta(hours=6)

    p_h, p_m = entry["publish_utc"]
    candidate = now.replace(hour=p_h, minute=p_m, second=0, microsecond=0)
    if candidate <= now + timedelta(minutes=20):
        candidate = candidate + timedelta(days=1)
    return candidate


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
