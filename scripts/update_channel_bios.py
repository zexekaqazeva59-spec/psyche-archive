"""Update all 7 YouTube channel descriptions and 7 Facebook page bios with localized 5-part series copy."""

from __future__ import annotations

import argparse
import os

import requests
from dotenv import load_dotenv

from engine.config import BASE_DIR, CHANNELS, get_env_for_channel

load_dotenv(BASE_DIR / ".env", override=True)

FB_GRAPH = "https://graph.facebook.com/v21.0"


def _yt_access_token(lang: str) -> str:
    cid = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    csec = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
    rtok = get_env_for_channel(lang)["yt_refresh_token"]
    if not (cid and csec and rtok):
        return ""
    r = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": cid,
            "client_secret": csec,
            "refresh_token": rtok,
            "grant_type": "refresh_token",
        },
        timeout=15,
    ).json()
    return r.get("access_token", "")


def main() -> None:
    parser = argparse.ArgumentParser(description="Update all 14 Psyche Archive channel/page bios")
    parser.add_argument("--execute", action="store_true", help="Apply updates live (default is dry-run)")
    args = parser.parse_args()

    print(f"\n=== PSYCHE ARCHIVE BIO UPDATER [{'EXECUTE' if args.execute else 'DRY-RUN'}] ===\n")

    for lang, info in CHANNELS.items():
        bio = info["bio"]
        print(f"[{lang.upper()}] {info['brand_name']}")
        print(f"  Bio: {bio}")

        if not args.execute:
            continue

        # 1. YouTube Channel Bio
        atok = _yt_access_token(lang)
        if atok:
            headers = {"Authorization": f"Bearer {atok}", "Content-Type": "application/json"}
            ch_res = requests.get(
                "https://www.googleapis.com/youtube/v3/channels?part=id,brandingSettings&mine=true",
                headers=headers,
                timeout=15,
            ).json()
            items = ch_res.get("items") or []
            if items:
                ch = items[0]
                bs = ch.get("brandingSettings", {})
                bs.setdefault("channel", {})["description"] = bio
                up = requests.put(
                    "https://www.googleapis.com/youtube/v3/channels?part=brandingSettings",
                    headers=headers,
                    json={"id": ch["id"], "brandingSettings": bs},
                    timeout=15,
                )
                print(f"  -> YouTube bio update: HTTP {up.status_code}")
            else:
                print("  -> YouTube channel not found")
        else:
            print("  -> YouTube skipped (missing token)")

        # 2. Facebook Page Bio (about / description)
        env = get_env_for_channel(lang)
        pid = env["fb_page_id"]
        ptok = env["fb_page_token"]
        if pid and ptok:
            fb_up = requests.post(
                f"{FB_GRAPH}/{pid}",
                data={"about": bio[:255], "description": bio, "access_token": ptok},
                timeout=15,
            )
            print(f"  -> Facebook bio update: HTTP {fb_up.status_code} ({fb_up.text[:100]})")
        else:
            print("  -> Facebook skipped (missing token)")


if __name__ == "__main__":
    main()
