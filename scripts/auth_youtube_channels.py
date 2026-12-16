"""Interactive helper to generate OAuth2 Refresh Tokens for all 7 Psyche Archive YouTube channels."""

from __future__ import annotations

import os
from dotenv import load_dotenv
from google_auth_oauthlib.flow import InstalledAppFlow

from engine.config import CHANNELS

load_dotenv()

SCOPES = [
    "https://www.googleapis.com/auth/youtube",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]


def main() -> None:
    client_id = os.getenv("YOUTUBE_CLIENT_ID") or input("Enter YOUTUBE_CLIENT_ID: ").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET") or input("Enter YOUTUBE_CLIENT_SECRET: ").strip()

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }

    print("\n=== Psyche Archive: 7-Channel YouTube OAuth2 Setup ===")
    results = {}
    for lang, info in CHANNELS.items():
        env_key = info["yt_token_env"]
        ans = input(f"\nAuthorize {info['brand_name']} ({lang}) -> {env_key}? [Y/n]: ").strip().lower()
        if ans == "n":
            continue
        flow = InstalledAppFlow.from_client_config(client_config, SCOPES)
        creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
        results[env_key] = creds.refresh_token
        print(f"Obtained {env_key}!")

    print("\n=== Copy these into your .env and GitHub Repository Secrets ===")
    for k, v in results.items():
        print(f"{k}={v}")


if __name__ == "__main__":
    main()
