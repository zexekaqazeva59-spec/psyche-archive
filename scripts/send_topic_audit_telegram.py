"""Send a concise non-secret weekly topic audit summary (or failure alert) to Telegram."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List

import requests

ROOT = Path(__file__).resolve().parent.parent
REPORT_CANDIDATES = [
    ROOT / "reports" / "topic_audit_latest.md",
    ROOT / "reports" / "topic_audit_summary.md",
]
WEIGHTS_PATH = ROOT / "config" / "topic_weights.json"


def _top_keys(mapping: Dict[str, Any], limit: int = 3) -> str:
    if not isinstance(mapping, dict) or not mapping:
        return "none"
    items = sorted(mapping.items(), key=lambda kv: float(kv[1]), reverse=True)[:limit]
    return ", ".join(f"{k} ({v})" for k, v in items)


def build_message(status: str) -> str:
    report_path = next((p for p in REPORT_CANDIDATES if p.exists()), None)
    weights: Dict[str, Any] = {}
    if WEIGHTS_PATH.exists():
        try:
            weights = json.loads(WEIGHTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            weights = {}

    lines: List[str] = [
        f"[Psyche Archive] Weekly Topic Audit ({status.upper()})",
    ]

    if status.lower() != "success":
        lines.append("Audit step did not succeed. Check GitHub Actions logs for details.")

    pages = weights.get("pages") or {}
    channels = weights.get("channels") or {}
    if pages or channels:
        lines.append(
            f"FB Pages: {pages.get('eligible_ge_48h', 0)}/{pages.get('total_cached', 0)} eligible | "
            f"Top Angles: {_top_keys(pages.get('global_angle_weights', {}))}"
        )
        lines.append(f"FB Top Hooks: {_top_keys(pages.get('global_hook_weights', {}))}")
        lines.append(
            f"YT Channels: {channels.get('eligible_ge_48h', 0)}/{channels.get('total_cached', 0)} eligible | "
            f"Top Angles: {_top_keys(channels.get('global_angle_weights', {}))}"
        )
        lines.append(f"YT Top Hooks: {_top_keys(channels.get('global_hook_weights', {}))}")

        # Count any 0-view top videos or missing language data
        zero_notes: List[str] = []
        for group_name, grp in (("FB", pages), ("YT", channels)):
            for lang, info in (grp.get("by_language") or {}).items():
                tv = info.get("top_video") or {}
                if not tv or int(tv.get("views") or 0) == 0:
                    zero_notes.append(f"{group_name}:{lang}")
        if zero_notes:
            lines.append(f"0-view/empty top notes: {', '.join(zero_notes)}")

    if report_path:
        report_lines = [
            ln.strip()
            for ln in report_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        if report_lines:
            lines.append("")
            lines.append(f"Report ({report_path.name}):")
            lines.extend(report_lines[:10])
    else:
        lines.append("No report file found under reports/.")

    msg = "\n".join(lines)
    if len(msg) > 3800:
        msg = msg[:3797] + "..."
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
