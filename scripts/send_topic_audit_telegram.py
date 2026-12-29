"""Send a compact plain-text weekly topic audit summary (or failure alert) to Telegram."""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import requests

ROOT = Path(__file__).resolve().parent.parent
CACHE_PATH = ROOT / "data" / "topic_audit_cache.json"
WEIGHTS_PATH = ROOT / "config" / "topic_weights.json"


def _strip_md(text: str) -> str:
    cleaned = re.sub(r"\|[-:\s|]+\|", " ", text or "")
    cleaned = re.sub(r"[*_`#~>]+", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _clean_angle(angle: str) -> str:
    return _strip_md((angle or "general").replace("_", " ").title())


def _summarize_platform(
    grp: Dict[str, Any],
    cache_items: Dict[str, Any],
    platform: str,
) -> Tuple[int, int, str, List[str]]:
    eligible = int(grp.get("eligible_ge_48h") or 0)
    total_views = sum(
        int(it.get("views") or 0)
        for it in cache_items.values()
        if it.get("platform") == platform
    )

    by_lang = grp.get("by_language") or {}
    ranked: List[Tuple[int, float, str, str]] = []
    zero_langs: List[str] = []
    for lang, info in by_lang.items():
        tv = info.get("top_video") or {}
        v = int(tv.get("views") or 0)
        sc = float(tv.get("blended_score") or 0.0)
        ang = _clean_angle(str(tv.get("angle") or ""))
        if not tv or v == 0:
            zero_langs.append(lang.upper())
        ranked.append((v, sc, lang.upper(), ang))

    ranked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    top_parts = [f"{lang} {ang} ({v}v)" for v, _, lang, ang in ranked[:2] if v > 0]
    if not top_parts:
        top_angles = sorted(
            (grp.get("global_angle_weights") or {}).items(),
            key=lambda kv: float(kv[1]),
            reverse=True,
        )[:2]
        top_parts = [_clean_angle(k) for k, _ in top_angles] or ["None"]

    return eligible, total_views, ", ".join(top_parts), zero_langs


def build_message(status: str) -> str:
    weights: Dict[str, Any] = {}
    if WEIGHTS_PATH.exists():
        try:
            weights = json.loads(WEIGHTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            weights = {}

    cache_items: Dict[str, Any] = {}
    if CACHE_PATH.exists():
        try:
            cache_items = (json.loads(CACHE_PATH.read_text(encoding="utf-8"))).get("items") or {}
        except Exception:
            cache_items = {}

    ok = status.strip().lower() == "success"
    gen_raw = str(weights.get("generated_at") or "")
    date_str = gen_raw[:10] if len(gen_raw) >= 10 else datetime.now(timezone.utc).strftime("%Y-%m-%d")

    yt_elig, yt_views, yt_top, yt_zero = _summarize_platform(weights.get("channels") or {}, cache_items, "youtube")
    fb_elig, fb_views, fb_top, fb_zero = _summarize_platform(weights.get("pages") or {}, cache_items, "facebook")

    lines = [
        f"[Psyche] Audit {'OK' if ok else 'FAIL'} | {date_str}",
        f"YT: {yt_elig} elig, {yt_views}v | Top: {yt_top}",
        f"FB: {fb_elig} elig, {fb_views}v | Top: {fb_top}",
    ]

    notes: List[str] = []
    if not ok:
        notes.append("workflow step failed")
    if not weights:
        notes.append("missing topic_weights.json")
    if yt_zero:
        notes.append(f"0v YT ({','.join(yt_zero)})")
    if fb_zero:
        notes.append(f"0v FB ({','.join(fb_zero)})")
    if notes:
        lines.append("Note: " + "; ".join(notes))

    msg = "\n".join(_strip_md(ln) for ln in lines)
    if len(msg) > 550:
        msg = msg[:547] + "..."
    return msg


def main() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram credentials not configured; skipping notification.")
        return

    status = os.getenv("AUDIT_STATUS", "unknown").strip() or "unknown"
    text = build_message(status)

    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": text,
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        print(f"Telegram notification HTTP {resp.status_code}")
    except Exception as exc:
        print(f"Telegram notification warning: {type(exc).__name__}")


if __name__ == "__main__":
    main()
