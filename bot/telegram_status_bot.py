"""Local/server Python Telegram polling bot for Psyche Archive (/check, /chack, /status)."""

from __future__ import annotations

import os
import time

import requests
from dotenv import load_dotenv

from scripts.live_status_checker import build_status_report

load_dotenv()

CHECK_COMMANDS = {"/check", "/chack", "/status", "check", "chack"}


def run_bot() -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    allowed_chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing.")

    api = f"https://api.telegram.org/bot{token}"
    offset = 0
    print("Psyche Archive Telegram Status Bot listening...")

    while True:
        try:
            resp = requests.get(
                f"{api}/getUpdates",
                params={"timeout": 30, "offset": offset},
                timeout=40,
            )
            data = resp.json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message") or {}
                chat_id = str(msg.get("chat", {}).get("id", ""))
                text = (msg.get("text") or "").strip().lower()

                if allowed_chat and chat_id != allowed_chat:
                    continue

                if text in CHECK_COMMANDS:
                    requests.post(
                        f"{api}/sendMessage",
                        json={"chat_id": chat_id, "text": "Checking all 14 Psyche Archive platforms..."},
                        timeout=10,
                    )
                    report = build_status_report()
                    requests.post(
                        f"{api}/sendMessage",
                        json={
                            "chat_id": chat_id,
                            "text": report[:4000],
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        },
                        timeout=20,
                    )
        except Exception as exc:
            print(f"Polling error: {exc}")
            time.sleep(5)


if __name__ == "__main__":
    run_bot()
