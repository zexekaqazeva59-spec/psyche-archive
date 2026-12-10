"""Interactive helper to convert a short-lived User Token into Permanent Facebook Page Access Tokens."""

from __future__ import annotations

import os
import requests
from dotenv import load_dotenv

load_dotenv()
FB_GRAPH = "https://graph.facebook.com/v21.0"


def main() -> None:
    app_id = os.getenv("FB_APP_ID") or input("Enter FB_APP_ID: ").strip()
    app_secret = os.getenv("FB_APP_SECRET") or input("Enter FB_APP_SECRET: ").strip()
    short_token = input("Paste short-lived User Access Token from Graph API Explorer: ").strip()

    # 1. Exchange for long-lived user token
    res = requests.get(
        f"{FB_GRAPH}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": app_id,
            "client_secret": app_secret,
            "fb_exchange_token": short_token,
        },
        timeout=20,
    )
    res.raise_for_status()
    long_user_token = res.json()["access_token"]

    # 2. Fetch all pages managed by this user (their page tokens are permanent)
    pages_res = requests.get(
        f"{FB_GRAPH}/me/accounts",
        params={"access_token": long_user_token, "limit": 50},
        timeout=20,
    )
    pages_res.raise_for_status()
    pages = pages_res.json().get("data", [])

    print("\n=== Discovered Facebook Pages (Permanent Page Tokens) ===")
    for p in pages:
        print(f"Page: {p.get('name')} | ID: {p.get('id')}")
        print(f"  Token: {p.get('access_token')}\n")


if __name__ == "__main__":
    main()
