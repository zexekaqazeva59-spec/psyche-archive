"""Multi-platform publisher: YouTube Data API v3 + Facebook Graph API v21.0 with quota & jitter guards."""

from __future__ import annotations

import os
import random
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from engine.config import CHANNELS, FORMAT_SPECS, format_yt_shorts_title, get_env_for_channel, logger

FB_GRAPH_BASE = "https://graph.facebook.com/v21.0"
FB_VIDEO_BASE = "https://graph-video.facebook.com/v21.0"


def sanitize_youtube_tags(tags: list[str], max_total_chars: int = 450) -> list[str]:
    """Strip invalid <> chars and enforce YouTube's 500-char total tags limit safely."""
    out: list[str] = []
    seen: set[str] = set()
    total = 0
    for raw in tags or []:
        t = re.sub(r"[<>]", "", str(raw or "")).strip()
        if not t:
            continue
        low = t.lower()
        if low in seen:
            continue
        cost = len(t) + (1 if out else 0)
        if total + cost > max_total_chars:
            break
        seen.add(low)
        out.append(t)
        total += cost
    return out[:25]


class Publisher:
    def __init__(self) -> None:
        self.yt_client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
        self.yt_client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()
        self.target_platform = os.getenv("TARGET_PLATFORM", "all").strip().lower()
        self.skip_jitter = os.getenv("SKIP_API_JITTER", "0").strip() == "1"

    def _apply_jitter(self, label: str) -> None:
        if self.skip_jitter:
            return
        delay_s = random.randint(20, 45)  # Lightweight anti-burst API jitter for 7-language batches
        logger.info("[%s] Applying API jitter delay: %ds", label, delay_s)
        time.sleep(delay_s)

    def should_publish_youtube(self) -> bool:
        return self.target_platform in ("all", "youtube")

    def should_publish_facebook(self) -> bool:
        return self.target_platform in ("all", "facebook")

    def publish_youtube(
        self,
        lang: str,
        mode: str,
        video_path: Path,
        thumbnail_path: Optional[Path],
        title: str,
        description: str,
        tags: list[str],
        publish_at_utc: datetime,
        stagger_index: int = 0,
        hashtags: Optional[list[str]] = None,
    ) -> Dict[str, Any]:
        if not self.should_publish_youtube():
            return {"skipped": True, "reason": f"TARGET_PLATFORM={self.target_platform}"}

        env = get_env_for_channel(lang)
        refresh_token = env["yt_refresh_token"]
        if not (self.yt_client_id and self.yt_client_secret and refresh_token):
            return {"skipped": True, "reason": f"Missing YouTube credentials for {lang}"}

        self._apply_jitter(f"YT:{lang}")

        try:
            creds = Credentials(
                token=None,
                refresh_token=refresh_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=self.yt_client_id,
                client_secret=self.yt_client_secret,
            )
            creds.refresh(Request())
            youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

            yt_lang = CHANNELS[lang]["yt_language"]
            spec = FORMAT_SPECS[mode]
            base_title = re.sub(r"https?://\S+|www\.\S+", "", title or "", flags=re.IGNORECASE)
            base_title = re.sub(r"[<>]", "", base_title)
            base_title = re.sub(r"\s+", " ", base_title).strip(" -|:")
            if spec.is_short:
                clean_title = format_yt_shorts_title(base_title, hashtags or [], max_len=100)
            else:
                clean_title = base_title[:70]
            clean_desc = re.sub(r"[<>]", "", description or "")[:4900]
            clean_tags = sanitize_youtube_tags(tags, max_total_chars=450)
            staggered_dt = publish_at_utc

            body = {
                "snippet": {
                    "title": clean_title,
                    "description": clean_desc,
                    "tags": clean_tags,
                    "categoryId": "27",  # Education / Psychology
                    "defaultLanguage": yt_lang,
                    "defaultAudioLanguage": yt_lang,
                },
                "status": {
                    "privacyStatus": "private",
                    "publishAt": staggered_dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "selfDeclaredMadeForKids": False,
                    "embeddable": True,
                    "publicStatsViewable": True,
                },
            }

            media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True)
            req = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

            response = None
            while response is None:
                _, response = req.next_chunk()

            vid_id = response["id"]
            if thumbnail_path and thumbnail_path.exists() and not spec.is_short:
                try:
                    youtube.thumbnails().set(
                        videoId=vid_id,
                        media_body=MediaFileUpload(str(thumbnail_path)),
                    ).execute()
                except Exception as exc:
                    logger.warning("[%s] YouTube thumbnail upload warning: %s", lang, exc)

            url = f"https://www.youtube.com/shorts/{vid_id}" if spec.is_short else f"https://youtu.be/{vid_id}"
            logger.info("[%s] YouTube scheduled (%s): %s", lang, body["status"]["publishAt"], url)
            return {"video_id": vid_id, "url": url, "scheduled_utc": staggered_dt.astimezone(timezone.utc).isoformat()}

        except HttpError as exc:
            err_str = str(exc)
            status_code = getattr(exc.resp, "status", None)
            if status_code == 403 or any(
                k in err_str for k in ("quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded")
            ):
                logger.warning("[%s] YouTube quota/upload limit hit (%s); continuing to Facebook!", lang, err_str[:180])
                return {"skipped": True, "quota_exceeded": True, "reason": "YouTube quota/upload limit reached"}
            raise
        except Exception as exc:
            err_str = str(exc)
            if "403" in err_str and ("quota" in err_str.lower() or "uploadlimit" in err_str.lower()):
                logger.warning("[%s] YouTube quota/upload limit hit (%s); continuing to Facebook!", lang, err_str[:180])
                return {"skipped": True, "quota_exceeded": True, "reason": "YouTube quota/upload limit reached"}
            raise

    def publish_facebook(
        self,
        lang: str,
        mode: str,
        video_path: Path,
        title: str,
        description: str,
        publish_at_utc: datetime,
        stagger_index: int = 0,
        hashtags: Optional[list[str]] = None,
        thumbnail_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        if not self.should_publish_facebook():
            return {"skipped": True, "reason": f"TARGET_PLATFORM={self.target_platform}"}

        env = get_env_for_channel(lang)
        page_id = env["fb_page_id"]
        page_token = env["fb_page_token"]
        if not (page_id and page_token):
            return {"skipped": True, "reason": f"Missing Facebook credentials for {lang}"}

        self._apply_jitter(f"FB:{lang}")

        spec = FORMAT_SPECS[mode]
        scheduled_dt = publish_at_utc
        min_allowed = datetime.now(timezone.utc) + timedelta(minutes=16)
        if scheduled_dt < min_allowed:
            scheduled_dt = min_allowed

        sched_ts = int(scheduled_dt.timestamp())

        # Strict aspect-ratio endpoint guard: 9:16 -> video_reels (with resumable fallback), 16:9 -> horizontal /videos only
        try:
            if spec.is_short:
                # Never include any URL/link or #Shorts in Facebook Reels captions
                clean_reel_caption = re.sub(r"https?://\S+|www\.\S+", "", description or title, flags=re.IGNORECASE)
                clean_reel_caption = re.sub(r"#shorts\b", "", clean_reel_caption, flags=re.IGNORECASE)
                clean_reel_caption = "\n".join(line.strip() for line in clean_reel_caption.splitlines() if line.strip())[:1000]
                res = self._upload_fb_reel(page_id, page_token, video_path, clean_reel_caption, sched_ts)
            else:
                res = self._upload_fb_resumable_video(
                    page_id, page_token, video_path, title, description, sched_ts, thumbnail_path=thumbnail_path
                )
            res.setdefault("scheduled_utc", scheduled_dt.astimezone(timezone.utc).isoformat())
            return res
        except Exception as exc:
            logger.error("[%s] Facebook upload failed (%s); preserving YouTube result.", lang, exc)
            return {"skipped": True, "reason": f"FB upload error: {str(exc)[:140]}"}

    def _upload_fb_reel(
        self, page_id: str, token: str, video_path: Path, caption: str, scheduled_ts: int
    ) -> Dict[str, Any]:
        file_size = video_path.stat().st_size
        last_err: Optional[Exception] = None

        for attempt in range(1, 4):
            try:
                start_resp = requests.post(
                    f"{FB_GRAPH_BASE}/{page_id}/video_reels",
                    data={"upload_phase": "start", "access_token": token},
                    timeout=30,
                )
                if start_resp.status_code != 200:
                    raise RuntimeError(f"FB Reel start HTTP {start_resp.status_code}: {start_resp.text[:200]}")
                start_data = start_resp.json()
                video_id = start_data["video_id"]
                upload_url = start_data["upload_url"]

                with open(video_path, "rb") as fh:
                    up_resp = requests.post(
                        upload_url,
                        headers={
                            "Authorization": f"OAuth {token}",
                            "offset": "0",
                            "file_size": str(file_size),
                            "Content-Type": "application/octet-stream",
                        },
                        data=fh.read(),
                        timeout=300,
                    )
                if up_resp.status_code != 200:
                    raise RuntimeError(f"FB Reel rupload HTTP {up_resp.status_code}: {up_resp.text[:250]}")

                fin_resp = requests.post(
                    f"{FB_GRAPH_BASE}/{page_id}/video_reels",
                    data={
                        "upload_phase": "finish",
                        "video_id": video_id,
                        "video_state": "SCHEDULED",
                        "scheduled_publish_time": str(scheduled_ts),
                        "description": caption[:2000],
                        "access_token": token,
                    },
                    timeout=60,
                )
                if fin_resp.status_code != 200:
                    logger.warning("FB Reel SCHEDULED failed (%s), falling back to PUBLISHED", fin_resp.text[:140])
                    fin_resp = requests.post(
                        f"{FB_GRAPH_BASE}/{page_id}/video_reels",
                        data={
                            "upload_phase": "finish",
                            "video_id": video_id,
                            "video_state": "PUBLISHED",
                            "description": caption[:2000],
                            "access_token": token,
                        },
                        timeout=60,
                    )
                if fin_resp.status_code != 200:
                    raise RuntimeError(f"FB Reel finish HTTP {fin_resp.status_code}: {fin_resp.text[:200]}")

                url = f"https://www.facebook.com/reel/{video_id}"
                return {"video_id": video_id, "url": url}
            except Exception as exc:
                last_err = exc
                logger.warning("FB Reel attempt %d/3 failed: %s", attempt, exc)
                if attempt < 3:
                    time.sleep(15 * attempt)

        logger.warning("FB Reel rupload failed after 3 attempts (%s); falling back to resumable /videos!", last_err)
        title_line = caption.splitlines()[0][:250] if caption else "Psyche Archive"
        return self._upload_fb_resumable_video(page_id, token, video_path, title_line, caption, scheduled_ts)

    def _upload_fb_resumable_video(
        self,
        page_id: str,
        token: str,
        video_path: Path,
        title: str,
        description: str,
        scheduled_ts: int,
        thumbnail_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        file_size = video_path.stat().st_size
        start_resp = requests.post(
            f"{FB_VIDEO_BASE}/{page_id}/videos",
            data={
                "upload_phase": "start",
                "file_size": str(file_size),
                "access_token": token,
            },
            timeout=30,
        )
        start_resp.raise_for_status()
        sdata = start_resp.json()
        session_id = sdata["upload_session_id"]
        video_id = sdata["video_id"]
        start_offset = int(sdata["start_offset"])
        end_offset = int(sdata["end_offset"])

        with open(video_path, "rb") as fh:
            while start_offset < file_size:
                chunk_len = end_offset - start_offset
                fh.seek(start_offset)
                chunk = fh.read(chunk_len)
                tr_resp = requests.post(
                    f"{FB_VIDEO_BASE}/{page_id}/videos",
                    data={
                        "upload_phase": "transfer",
                        "upload_session_id": session_id,
                        "start_offset": str(start_offset),
                        "access_token": token,
                    },
                    files={"video_file_chunk": ("chunk.mp4", chunk, "application/octet-stream")},
                    timeout=300,
                )
                tr_resp.raise_for_status()
                tdata = tr_resp.json()
                start_offset = int(tdata["start_offset"])
                end_offset = int(tdata["end_offset"])
                if start_offset == end_offset:
                    break

        fin_resp = requests.post(
            f"{FB_VIDEO_BASE}/{page_id}/videos",
            data={
                "upload_phase": "finish",
                "upload_session_id": session_id,
                "title": title[:250],
                "description": description[:4900],
                "published": "false",
                "scheduled_publish_time": str(scheduled_ts),
                "access_token": token,
            },
            timeout=60,
        )
        fin_resp.raise_for_status()
        if thumbnail_path and thumbnail_path.exists():
            try:
                with open(thumbnail_path, "rb") as tfh:
                    th_resp = requests.post(
                        f"{FB_GRAPH_BASE}/{video_id}/thumbnails",
                        data={"is_preferred": "true", "access_token": token},
                        files={"source": (thumbnail_path.name, tfh, "image/jpeg")},
                        timeout=60,
                    )
                if th_resp.status_code in (200, 201):
                    logger.info("Uploaded custom Facebook Long thumbnail for %s", video_id)
                else:
                    logger.warning("Facebook thumbnail upload skipped (%s): %s", th_resp.status_code, th_resp.text[:140])
            except Exception as th_exc:
                logger.warning("Facebook thumbnail upload error (non-blocking): %s", th_exc)
        url = f"https://www.facebook.com/{page_id}/videos/{video_id}"
        return {"video_id": video_id, "url": url}

    def fetch_facebook_video_insights(self, video_id: str, lang: str = "en") -> Dict[str, Any]:
        """Safely fetch Facebook Graph API video_insights metrics (requires `read_insights`)."""
        env = get_env_for_channel(lang)
        token = env.get("fb_page_token", "").strip()
        if not token or not video_id:
            return {"ok": False, "error": "missing_token_or_video_id", "metrics": {}}
        try:
            resp = requests.get(
                f"{FB_GRAPH_BASE}/{video_id}/video_insights",
                params={
                    "metric": "total_video_views,total_video_avg_time_watched,total_video_impressions",
                    "access_token": token,
                },
                timeout=20,
            )
            if resp.status_code != 200:
                return {"ok": False, "status_code": resp.status_code, "error": resp.text[:200], "metrics": {}}
            metrics: Dict[str, Any] = {}
            for item in resp.json().get("data", []):
                name = str(item.get("name", ""))
                vals = item.get("values") or []
                if name and vals:
                    metrics[name] = vals[-1].get("value", 0)
            return {"ok": True, "status_code": 200, "metrics": metrics}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200], "metrics": {}}
