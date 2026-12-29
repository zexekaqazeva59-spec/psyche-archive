"""Full-archive dual-source audit (7 FB Pages + 7 YT Channels) with local cache, 48h filter,
70/30 blended independent ranking, rule-based 75/25 topic weights, and compact report.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.config import BATCH_LANG_ORDER, CHANNELS, get_env_for_channel, logger
from engine.publisher import FB_GRAPH_BASE, Publisher

CACHE_PATH = ROOT / "data" / "topic_audit_cache.json"
WEIGHTS_PATH = ROOT / "config" / "topic_weights.json"
REPORT_PATH = ROOT / "reports" / "topic_audit_latest.md"

MIN_AGE_HOURS = 48.0
MOMENTUM_WINDOW_DAYS = 14.0
EXPLOITATION_RATIO = 0.75
EXPLORATION_RATIO = 0.25

# Psyche Archive niche topic buckets (multilingual keywords across EN/ES/DE/FR/PT/JA/KO)
ANGLE_KEYWORDS: Dict[str, List[str]] = {
    "series_part_law": [
        "law #", "part ", "ley #", "parte ", "gesetz #", "teil ",
        "loi #", "partie ", "lei #", "法則", "話", "법칙", "부",
    ],
    "reverse_psychology": [
        "reverse", "mirror", "agree", "trap", "turn", "manipulat",
        "espejo", "obediencia", "abusador", "presa", "gehorsam", "lähm",
        "piège", "détruire", "全肯定", "逆転", "操る", "역발상", "허무",
    ],
    "silent_gaze_dominance": [
        "silence", "silent", "eye", "gaze", "blink", "stillness", "pause",
        "silencio", "mirada", "stille", "blick", "immobilité", "silêncio",
        "無言", "まばたき", "目", "침묵", "시선",
    ],
    "exact_stat_timeframe": [
        "%", "second", "sec", "0.", "2s", "92%", "instant", "segundos",
        "sekunden", "secondes", "秒", "초",
    ],
    "linguistic_autonomy_trap": [
        "phrase", "word", "sentence", "question", "choice", "free will", "autonomy",
        "pensamientos", "frase", "volonté", "tamis", "二項対立", "選択肢", "자백",
    ],
    "micro_tell_body_language": [
        "body", "shrug", "pupil", "twitch", "hand", "posture", "face",
        "cuerpo", "körpersprache", "geste", "몸", "표정",
    ],
    "spatial_acoustic_control": [
        "acoustic", "echo", "voice", "tone", "spatial", "void", "room",
        "vácuo", "acústico", "トーン", "声", "공간", "목소리",
    ],
}


def _parse_iso_dt(raw: str) -> Optional[datetime]:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    # Facebook often returns +0000 without colon
    if re.search(r"[+-]\d{4}$", s):
        s = s[:-2] + ":" + s[-2:]
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _parse_yt_duration_seconds(iso_dur: str) -> float:
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", iso_dur or "")
    if not m:
        return 0.0
    h = int(m.group(1) or 0)
    mi = int(m.group(2) or 0)
    s = int(m.group(3) or 0)
    return float(h * 3600 + mi * 60 + s)


def classify_angle(title: str) -> str:
    low = (title or "").lower()
    scores: Dict[str, int] = {}
    for bucket, kws in ANGLE_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in low)
        if hits > 0:
            scores[bucket] = hits
    if not scores:
        return "cognitive_bias_general"
    # Prefer specific psychological mechanism over generic series label when tied, unless only series matched
    non_series = {k: v for k, v in scores.items() if k != "series_part_law"}
    if non_series:
        return max(non_series.items(), key=lambda kv: kv[1])[0]
    return "series_part_law"


def classify_hook_style(title: str) -> str:
    t = title or ""
    low = t.lower()
    if any(k in low for k in ["law #", "ley #", "gesetz #", "loi #", "lei #", "part ", "parte ", "teil ", "partie ", "法則", "법칙"]):
        return "part_series"
    if re.search(r"\d+%|\b\d+(\.\d+)?\s*(s|sec|second|seconds|segundos|sekunden|secondes|秒|초)\b", low):
        return "number_stat"
    if "?" in t or "¿" in t or "？" in t:
        return "curiosity_question"
    return "paradox_reversal"


def load_cache() -> Dict[str, Any]:
    if CACHE_PATH.exists():
        try:
            data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("items"), dict):
                return data
        except Exception:
            pass
    return {"brand": "Psyche Archive", "updated_at": None, "items": {}}


def save_cache(cache: Dict[str, Any]) -> None:
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(cache, indent=2, ensure_ascii=False), encoding="utf-8")


def _should_fetch_fb_insights(existing: Optional[Dict[str, Any]], published_at: Optional[datetime], now: datetime) -> bool:
    if not existing:
        return True
    last_ins = _parse_iso_dt(str(existing.get("insights_fetched_at") or ""))
    if not last_ins:
        return True
    age_days = (now - published_at).total_seconds() / 86400.0 if published_at else 999.0
    since_ins_days = (now - last_ins).total_seconds() / 86400.0
    if age_days <= 30.0:
        return since_ins_days >= 1.0
    return since_ins_days >= 7.0


def fetch_all_fb_pages(cache_items: Dict[str, Any], now: datetime) -> Tuple[int, int]:
    pub = Publisher()
    total_seen = 0
    insights_calls = 0

    for lang in BATCH_LANG_ORDER:
        env = get_env_for_channel(lang)
        pid = env.get("fb_page_id", "")
        tok = env.get("fb_page_token", "")
        if not pid or not tok:
            logger.warning("[FB:%s] Missing page_id or token; skipping.", lang)
            continue

        url = f"{FB_GRAPH_BASE}/{pid}/videos"
        params: Optional[Dict[str, Any]] = {
            "fields": "id,title,description,created_time,length,views,likes.summary(true),comments.summary(true)",
            "limit": 100,
            "access_token": tok,
        }
        page_count = 0
        while url:
            try:
                resp = requests.get(url, params=params, timeout=30)
                if resp.status_code != 200:
                    logger.warning("[FB:%s] Videos fetch HTTP %s", lang, resp.status_code)
                    break
                payload = resp.json()
            except Exception as exc:
                logger.warning("[FB:%s] Videos fetch error: %s", lang, exc)
                break

            for v in payload.get("data", []):
                vid = str(v.get("id") or "")
                if not vid:
                    continue
                total_seen += 1
                page_count += 1
                key = f"facebook:{lang}:{vid}"
                prev = cache_items.get(key)
                pub_dt = _parse_iso_dt(str(v.get("created_time") or ""))
                desc_lines = (v.get("description") or "").strip().splitlines()
                title = (v.get("title") or "").strip() or (desc_lines[0][:120] if desc_lines else "")
                duration_s = float(v.get("length") or 0.0)
                views = int(v.get("views") or 0)
                likes = int(((v.get("likes") or {}).get("summary") or {}).get("total_count") or 0)
                comments = int(((v.get("comments") or {}).get("summary") or {}).get("total_count") or 0)

                avg_watch_ms = float((prev or {}).get("avg_watch_ms") or 0.0)
                impressions = int((prev or {}).get("impressions") or 0)
                ins_views = int((prev or {}).get("insights_views") or 0)
                insights_fetched_at = (prev or {}).get("insights_fetched_at")

                if _should_fetch_fb_insights(prev, pub_dt, now):
                    ins = pub.fetch_facebook_video_insights(vid, lang=lang)
                    insights_calls += 1
                    if ins.get("ok"):
                        m = ins.get("metrics") or {}
                        avg_watch_ms = float(m.get("total_video_avg_time_watched") or avg_watch_ms or 0.0)
                        impressions = int(m.get("total_video_impressions") or impressions or 0)
                        ins_views = int(m.get("total_video_views") or ins_views or 0)
                        insights_fetched_at = now.isoformat()

                effective_views = max(views, ins_views)
                prev_views = int((prev or {}).get("views") or 0)
                prev_fetched = _parse_iso_dt(str((prev or {}).get("last_fetched_at") or ""))
                recent_delta = max(0, effective_views - prev_views) if prev_fetched else 0

                cache_items[key] = {
                    "platform": "facebook",
                    "lang": lang,
                    "video_id": vid,
                    "title": title[:220],
                    "published_at": pub_dt.isoformat() if pub_dt else "",
                    "duration_s": round(duration_s, 2),
                    "views": effective_views,
                    "likes": likes,
                    "comments": comments,
                    "avg_watch_ms": round(avg_watch_ms, 2),
                    "impressions": impressions,
                    "insights_views": ins_views,
                    "insights_fetched_at": insights_fetched_at,
                    "angle": classify_angle(title),
                    "hook_style": classify_hook_style(title),
                    "prev_views": prev_views if prev else effective_views,
                    "recent_delta_views": recent_delta,
                    "last_fetched_at": now.isoformat(),
                }

            next_url = (payload.get("paging") or {}).get("next")
            url = next_url
            params = None

        logger.info("[FB:%s] Audited %d total archived videos", lang, page_count)

    return total_seen, insights_calls


def fetch_all_yt_channels(cache_items: Dict[str, Any], now: datetime) -> int:
    yt_cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    yt_csec = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    if not (yt_cid and yt_csec):
        logger.warning("[YT] Missing YOUTUBE_CLIENT_ID or YOUTUBE_CLIENT_SECRET; skipping YouTube audit.")
        return 0

    total_seen = 0
    for lang in BATCH_LANG_ORDER:
        env = get_env_for_channel(lang)
        rtok = env.get("yt_refresh_token", "")
        if not rtok:
            logger.warning("[YT:%s] Missing refresh token; skipping.", lang)
            continue

        try:
            creds = Credentials(
                token=None,
                refresh_token=rtok,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=yt_cid,
                client_secret=yt_csec,
            )
            youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
            ch_res = youtube.channels().list(part="contentDetails", mine=True).execute()
            items = ch_res.get("items") or []
            if not items:
                continue
            uploads_id = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]

            video_ids: List[str] = []
            page_token: Optional[str] = None
            while True:
                pl_res = youtube.playlistItems().list(
                    part="contentDetails",
                    playlistId=uploads_id,
                    maxResults=50,
                    pageToken=page_token,
                ).execute()
                for it in pl_res.get("items", []):
                    vid = (it.get("contentDetails") or {}).get("videoId")
                    if vid:
                        video_ids.append(vid)
                page_token = pl_res.get("nextPageToken")
                if not page_token:
                    break

            lang_count = 0
            for i in range(0, len(video_ids), 50):
                batch = video_ids[i : i + 50]
                v_res = youtube.videos().list(
                    part="snippet,contentDetails,statistics,status",
                    id=",".join(batch),
                ).execute()
                for v in v_res.get("items", []):
                    status = v.get("status") or {}
                    if status.get("privacyStatus") != "public":
                        continue
                    vid = str(v.get("id") or "")
                    snippet = v.get("snippet") or {}
                    stats = v.get("statistics") or {}
                    cdet = v.get("contentDetails") or {}
                    pub_dt = _parse_iso_dt(str(snippet.get("publishedAt") or ""))
                    title = str(snippet.get("title") or "").strip()
                    duration_s = _parse_yt_duration_seconds(str(cdet.get("duration") or ""))
                    views = int(stats.get("viewCount") or 0)
                    likes = int(stats.get("likeCount") or 0)
                    comments = int(stats.get("commentCount") or 0)

                    key = f"youtube:{lang}:{vid}"
                    prev = cache_items.get(key)
                    prev_views = int((prev or {}).get("views") or 0)
                    prev_fetched = _parse_iso_dt(str((prev or {}).get("last_fetched_at") or ""))
                    recent_delta = max(0, views - prev_views) if prev_fetched else 0

                    cache_items[key] = {
                        "platform": "youtube",
                        "lang": lang,
                        "video_id": vid,
                        "title": title[:220],
                        "published_at": pub_dt.isoformat() if pub_dt else "",
                        "duration_s": round(duration_s, 2),
                        "views": views,
                        "likes": likes,
                        "comments": comments,
                        "avg_watch_ms": 0.0,
                        "impressions": 0,
                        "angle": classify_angle(title),
                        "hook_style": classify_hook_style(title),
                        "prev_views": prev_views if prev else views,
                        "recent_delta_views": recent_delta,
                        "last_fetched_at": now.isoformat(),
                    }
                    total_seen += 1
                    lang_count += 1

            logger.info("[YT:%s] Audited %d public archived videos", lang, lang_count)
        except Exception as exc:
            logger.warning("[YT:%s] Channel audit failed: %s", lang, exc)

    return total_seen


def score_platform_group(
    records: List[Dict[str, Any]],
    now: datetime,
) -> Dict[str, Any]:
    """Score and rank one independent platform ('facebook' pages or 'youtube' channels)."""
    eligible: List[Dict[str, Any]] = []
    skipped_young = 0

    for rec in records:
        pub_dt = _parse_iso_dt(str(rec.get("published_at") or ""))
        if not pub_dt:
            continue
        age_hours = (now - pub_dt).total_seconds() / 3600.0
        if age_hours < MIN_AGE_HOURS:
            skipped_young += 1
            continue
        age_days = max(age_hours / 24.0, 2.0)
        views = float(rec.get("views") or 0)
        likes = float(rec.get("likes") or 0)
        comments = float(rec.get("comments") or 0)
        dur_s = float(rec.get("duration_s") or 0)
        avg_ms = float(rec.get("avg_watch_ms") or 0)

        retention_proxy = min(1.0, (avg_ms / (dur_s * 1000.0))) if (avg_ms > 0 and dur_s > 0) else 0.0
        eng_rate = min(0.25, (likes + 2.0 * comments) / max(views, 1.0)) if views > 0 else 0.0
        quality_proxy = retention_proxy if retention_proxy > 0 else (eng_rate * 4.0)

        # Recent 7-14d momentum: velocity for recent videos, or recent view delta for older archive
        if age_days <= MOMENTUM_WINDOW_DAYS:
            momentum_raw = views / age_days
        else:
            momentum_raw = float(rec.get("recent_delta_views") or 0) / 7.0

        eligible.append({
            **rec,
            "age_hours": round(age_hours, 1),
            "all_time_raw": math.log1p(views) * (0.75 + 0.25 * quality_proxy),
            "momentum_raw": math.log1p(momentum_raw),
        })

    # Normalize within each language so high-volume and low-volume languages contribute fairly
    by_lang: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in eligible:
        by_lang[r["lang"]].append(r)

    scored: List[Dict[str, Any]] = []
    for lang, items in by_lang.items():
        max_all = max((x["all_time_raw"] for x in items), default=1.0) or 1.0
        max_mom = max((x["momentum_raw"] for x in items), default=1.0) or 1.0
        for x in items:
            all_norm = x["all_time_raw"] / max_all
            mom_norm = x["momentum_raw"] / max_mom
            blended = round(0.70 * all_norm + 0.30 * mom_norm, 4)
            scored.append({**x, "blended_score": blended})

    # Aggregate by angle & hook_style with 75% exploitation / 25% exploration weights
    def _build_weights(group_key: str, items: List[Dict[str, Any]]) -> Dict[str, float]:
        buckets: Dict[str, List[float]] = defaultdict(list)
        for it in items:
            buckets[str(it.get(group_key) or "other")].append(float(it["blended_score"]))
        if not buckets:
            return {}
        means = {k: (sum(v) / len(v)) for k, v in buckets.items()}
        total_mean = sum(means.values()) or 1.0
        n = len(means)
        uniform = 1.0 / n
        weights = {
            k: round(EXPLOITATION_RATIO * (m / total_mean) + EXPLORATION_RATIO * uniform, 4)
            for k, m in sorted(means.items(), key=lambda kv: kv[1], reverse=True)
        }
        return weights

    per_lang_summary: Dict[str, Any] = {}
    for lang in BATCH_LANG_ORDER:
        l_items = [x for x in scored if x["lang"] == lang]
        l_sorted = sorted(l_items, key=lambda x: (x["blended_score"], x["views"]), reverse=True)
        top_video = l_sorted[0] if l_sorted else None
        per_lang_summary[lang] = {
            "eligible_videos": len(l_items),
            "angle_weights": _build_weights("angle", l_items),
            "hook_weights": _build_weights("hook_style", l_items),
            "top_video": {
                "video_id": top_video["video_id"],
                "title": top_video["title"],
                "views": top_video["views"],
                "blended_score": top_video["blended_score"],
                "angle": top_video["angle"],
                "hook_style": top_video["hook_style"],
            } if top_video else None,
        }

    return {
        "total_cached": len(records),
        "eligible_ge_48h": len(eligible),
        "filtered_lt_48h": skipped_young,
        "global_angle_weights": _build_weights("angle", scored),
        "global_hook_weights": _build_weights("hook_style", scored),
        "by_language": per_lang_summary,
    }


def write_markdown_report(weights_doc: Dict[str, Any], fb_seen: int, yt_seen: int, insights_calls: int) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    pages = weights_doc["pages"]
    channels = weights_doc["channels"]

    lines = [
        "# Psyche Archive — Dual-Source Topic & Hook Audit Report",
        "",
        f"- **Generated (UTC):** `{weights_doc['generated_at']}`",
        f"- **Archive Scanned:** `{fb_seen}` Facebook Page videos (`{insights_calls}` `video_insights` calls) | `{yt_seen}` YouTube Channel videos",
        f"- **Eligibility Cutoff:** `>= {int(MIN_AGE_HOURS)}h` old (younger videos cached but excluded from scoring)",
        f"- **Scoring Blend:** `70%` all-time views/retention + `30%` recent 7–14d momentum",
        f"- **Rule-Based Allocation:** `{int(EXPLOITATION_RATIO*100)}%` top performers / `{int(EXPLORATION_RATIO*100)}%` exploration",
        "",
        "## 1. Facebook Pages (Independent Ranking)",
        f"- Eligible (`>=48h`): **{pages['eligible_ge_48h']}** / {pages['total_cached']} (filtered `<48h`: {pages['filtered_lt_48h']})",
        f"- **Top Angles:** `{json.dumps(pages['global_angle_weights'], ensure_ascii=False)}`",
        f"- **Top Hook Styles:** `{json.dumps(pages['global_hook_weights'], ensure_ascii=False)}`",
        "",
        "| Lang | Eligible | Top Video | Views | Score | Angle |",
        "| :--- | ---: | :--- | ---: | ---: | :--- |",
    ]
    for lang in BATCH_LANG_ORDER:
        info = pages["by_language"].get(lang, {})
        tv = info.get("top_video") or {}
        title_short = (tv.get("title") or "-")[:48].replace("|", "/")
        lines.append(
            f"| `{lang.upper()}` | {info.get('eligible_videos', 0)} | {title_short} | {tv.get('views', 0)} | {tv.get('blended_score', 0)} | `{tv.get('angle', '-')}` |"
        )

    lines.extend([
        "",
        "## 2. YouTube Channels (Independent Ranking)",
        f"- Eligible (`>=48h`): **{channels['eligible_ge_48h']}** / {channels['total_cached']} (filtered `<48h`: {channels['filtered_lt_48h']})",
        f"- **Top Angles:** `{json.dumps(channels['global_angle_weights'], ensure_ascii=False)}`",
        f"- **Top Hook Styles:** `{json.dumps(channels['global_hook_weights'], ensure_ascii=False)}`",
        "",
        "| Lang | Eligible | Top Video | Views | Score | Angle |",
        "| :--- | ---: | :--- | ---: | ---: | :--- |",
    ])
    for lang in BATCH_LANG_ORDER:
        info = channels["by_language"].get(lang, {})
        tv = info.get("top_video") or {}
        title_short = (tv.get("title") or "-")[:48].replace("|", "/")
        lines.append(
            f"| `{lang.upper()}` | {info.get('eligible_videos', 0)} | {title_short} | {tv.get('views', 0)} | {tv.get('blended_score', 0)} | `{tv.get('angle', '-')}` |"
        )

    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    now = datetime.now(timezone.utc)
    cache = load_cache()
    cache_items = cache["items"]

    fb_seen, insights_calls = fetch_all_fb_pages(cache_items, now)
    yt_seen = fetch_all_yt_channels(cache_items, now)

    cache["updated_at"] = now.isoformat()
    save_cache(cache)

    fb_records = [v for v in cache_items.values() if v.get("platform") == "facebook"]
    yt_records = [v for v in cache_items.values() if v.get("platform") == "youtube"]

    weights_doc = {
        "brand": "Psyche Archive",
        "generated_at": now.isoformat(),
        "policy": {
            "min_age_hours": MIN_AGE_HOURS,
            "all_time_weight": 0.70,
            "recent_momentum_weight": 0.30,
            "exploitation_ratio": EXPLOITATION_RATIO,
            "exploration_ratio": EXPLORATION_RATIO,
        },
        "pages": score_platform_group(fb_records, now),
        "channels": score_platform_group(yt_records, now),
    }

    WEIGHTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    WEIGHTS_PATH.write_text(json.dumps(weights_doc, indent=2, ensure_ascii=False), encoding="utf-8")
    write_markdown_report(weights_doc, fb_seen, yt_seen, insights_calls)

    logger.info(
        "Audit complete: FB=%d (insights=%d), YT=%d | Eligible FB=%d, YT=%d",
        fb_seen,
        insights_calls,
        yt_seen,
        weights_doc["pages"]["eligible_ge_48h"],
        weights_doc["channels"]["eligible_ge_48h"],
    )


if __name__ == "__main__":
    main()
