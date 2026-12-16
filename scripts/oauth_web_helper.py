"""One-click local web UI for authorizing all 7 Psyche Archive YouTube channels and setting Country/Keywords."""

from __future__ import annotations

import html
import os
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import requests
from dotenv import load_dotenv

from engine.config import BASE_DIR, CHANNELS

load_dotenv(BASE_DIR / ".env")

PORT = 8765
REDIRECT_URI = f"http://127.0.0.1:{PORT}/callback"
SCOPES = "https://www.googleapis.com/auth/youtube https://www.googleapis.com/auth/youtube.force-ssl https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
ENV_PATH = BASE_DIR / ".env"

CHANNEL_SEO = {
    "en": {
        "country": "US",
        "keywords": '"dark psychology" "human behavior" "subconscious mind" "body language secrets" "cognitive biases" "manipulation tactics" "psychology documentary" "psyche archive"',
    },
    "es": {
        "country": "ES",
        "keywords": '"psicología oscura" "comportamiento humano" "mente subconsciente" "lenguaje corporal" "sesgos cognitivos" "manipulación" "documental psicología" "psyche archive"',
    },
    "de": {
        "country": "DE",
        "keywords": '"dunkle psychologie" "menschliches verhalten" "unterbewusstsein" "körpersprache" "kognitive verzerrungen" "manipulation" "psychologie doku" "psyche archive"',
    },
    "fr": {
        "country": "FR",
        "keywords": '"psychologie sombre" "comportement humain" "subconscient" "langage corporel" "biais cognitifs" "manipulation mentale" "documentaire psychologie" "psyche archive"',
    },
    "pt": {
        "country": "BR",
        "keywords": '"psicologia sombria" "comportamento humano" "mente subconsciente" "linguagem corporal" "vieses cognitivos" "manipulação" "documentário psicologia" "psyche archive"',
    },
    "ja": {
        "country": "JP",
        "keywords": '"ダーク心理学" "人間心理" "潜在意識" "ボディランゲージ" "認知バイアス" "心理操作" "心理学ドキュメンタリー" "psyche archive"',
    },
    "ko": {
        "country": "KR",
        "keywords": '"다크 심리학" "인간 행동" "잠재의식" "바디랭귀지" "인지 편향" "심리 조작" "심리학 다큐" "psyche archive"',
    },
}


def _save_env_var(key: str, value: str) -> None:
    lines = ENV_PATH.read_text(encoding="utf-8").splitlines() if ENV_PATH.exists() else []
    updated = False
    new_lines = []
    for line in lines:
        if line.startswith(f"{key}="):
            new_lines.append(f"{key}={value}")
            updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(f"{key}={value}")
    ENV_PATH.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.environ[key] = value


def _apply_channel_seo(access_token: str, lang: str) -> str:
    seo = CHANNEL_SEO[lang]
    headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}
    ch_res = requests.get(
        "https://www.googleapis.com/youtube/v3/channels?part=id,brandingSettings&mine=true",
        headers=headers,
        timeout=15,
    ).json()
    items = ch_res.get("items") or []
    if not items:
        return "Channel not found"
    ch = items[0]
    bs = ch.get("brandingSettings", {})
    ch_settings = bs.setdefault("channel", {})
    ch_settings["country"] = seo["country"]
    ch_settings["keywords"] = seo["keywords"]
    ch_settings["defaultLanguage"] = CHANNELS[lang]["yt_language"]

    up = requests.put(
        "https://www.googleapis.com/youtube/v3/channels?part=brandingSettings",
        headers=headers,
        json={"id": ch["id"], "brandingSettings": bs},
        timeout=15,
    )
    return "SEO Applied" if up.status_code == 200 else f"SEO HTTP {up.status_code}"


class OAuthHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        pass

    def _send_html(self, body: str, status: int = 200) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/":
            load_dotenv(ENV_PATH, override=True)
            rows = []
            client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
            for lang, info in CHANNELS.items():
                env_key = info["yt_token_env"]
                done = bool(os.getenv(env_key, "").strip())
                status_badge = f"✅ Ready ({CHANNEL_SEO[lang]['country']})" if done else "⏳ Pending"
                auth_params = urllib.parse.urlencode(
                    {
                        "client_id": client_id,
                        "redirect_uri": REDIRECT_URI,
                        "response_type": "code",
                        "scope": SCOPES,
                        "access_type": "offline",
                        "prompt": "consent select_account",
                        "state": lang,
                    }
                )
                auth_url = f"https://accounts.google.com/o/oauth2/v2/auth?{auth_params}"
                rows.append(
                    f"<tr><td><b>{lang.upper()}</b></td><td>{html.escape(info['brand_name'])}</td>"
                    f"<td>{status_badge}</td>"
                    f"<td><a class='btn' href='{html.escape(auth_url)}'>Apply Country &amp; Keywords</a></td></tr>"
                )
            page = f"""<!doctype html><html><head><meta charset='utf-8'><title>Psyche Archive YouTube SEO Setup</title>
<style>body{{font-family:sans-serif;background:#0b0d12;color:#f4f1ea;padding:32px}}
table{{border-collapse:collapse;width:100%;max-width:820px;background:#131722}}
th,td{{padding:12px 16px;border-bottom:1px solid #252b3b;text-align:left}}
.btn{{background:#d4af37;color:#0b0d12;padding:8px 14px;border-radius:6px;text-decoration:none;font-weight:bold}}</style>
</head><body><h2>Psyche Archive — Channel Country &amp; Keywords Auto-Setup</h2>
<p>Click each button, choose the matching YouTube channel, and click Allow.</p>
<table><tr><th>Lang</th><th>Channel</th><th>Target</th><th>Action</th></tr>{''.join(rows)}</table>
</body></html>"""
            self._send_html(page)
            return

        if parsed.path == "/callback":
            qs = urllib.parse.parse_qs(parsed.query)
            if "error" in qs:
                self._send_html(f"<h3>OAuth Error: {html.escape(qs['error'][0])}</h3><a href='/'>Back</a>", 400)
                return
            code = (qs.get("code") or [""])[0]
            lang = (qs.get("state") or ["en"])[0]
            if not code or lang not in CHANNELS:
                self._send_html("<h3>Invalid callback</h3><a href='/'>Back</a>", 400)
                return

            resp = requests.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "code": code,
                    "client_id": os.getenv("YOUTUBE_CLIENT_ID", "").strip(),
                    "client_secret": os.getenv("YOUTUBE_CLIENT_SECRET", "").strip(),
                    "redirect_uri": REDIRECT_URI,
                    "grant_type": "authorization_code",
                },
                timeout=20,
            ).json()

            rtok = resp.get("refresh_token")
            atok = resp.get("access_token")
            if not rtok or not atok:
                self._send_html(f"<h3>Auth failed: {html.escape(str(resp))}</h3><a href='/'>Back</a>", 400)
                return

            _save_env_var(CHANNELS[lang]["yt_token_env"], rtok)
            seo_status = _apply_channel_seo(atok, lang)
            self._send_html(
                f"<script>setTimeout(()=>window.location.href='/', 900);</script>"
                f"<h3>{lang.upper()}: {html.escape(seo_status)}! Redirecting...</h3>"
            )
            return

        self._send_html("Not found", 404)


if __name__ == "__main__":
    print(f"OAuth SEO Web Helper running at http://127.0.0.1:{PORT}/")
    HTTPServer(("127.0.0.1", PORT), OAuthHandler).serve_forever()
