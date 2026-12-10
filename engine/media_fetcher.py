"""Visual asset fetcher: Cloudflare Workers AI Flux-1-Schnell + Pixabay HD photo fallback + dark-gold plates."""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import List, Optional

import requests
from PIL import Image, ImageDraw

from engine.config import FORMAT_SPECS, logger
from engine.db import DatabaseManager

BANNED_PROMPT_TERMS = [
    "logo",
    "watermark",
    "text",
    "signature",
    "brand",
    "celebrity",
    "closeup face",
    "close-up face",
    "portrait of a person",
    "smiling face",
    "realistic human face",
    "facial features",
]


def sanitize_flux_prompt(raw_prompt: str) -> str:
    """Enforce 100% faceless, watermark-free dark-gold minimalist psychological aesthetic."""
    cleaned = raw_prompt
    for term in BANNED_PROMPT_TERMS:
        cleaned = re.sub(re.escape(term), "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.")
    return (
        f"{cleaned}, faceless mysterious silhouette, no visible face, dark obsidian shadows, "
        "subtle warm gold rim lighting and cool slate accents, minimalist cinematic documentary art, "
        "high contrast, 8k, no text, no watermark"
    )


class MediaFetcher:
    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.cf_account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        self.cf_api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
        self.pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
        self.flux_exhausted = False

    def _generate_flux_image(self, prompt: str, width: int, height: int, out_path: Path) -> bool:
        if self.flux_exhausted or not self.cf_account_id or not self.cf_api_token:
            return False

        url = f"https://api.cloudflare.com/client/v4/accounts/{self.cf_account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell"
        headers = {
            "Authorization": f"Bearer {self.cf_api_token}",
            "Content-Type": "application/json",
        }
        # Flux Schnell supports up to 1024px cleanly; we scale/crop in Pillow or FFmpeg
        gen_w = 576 if height > width else 1024
        gen_h = 1024 if height > width else 576
        payload = {
            "prompt": sanitize_flux_prompt(prompt),
            "steps": 4,
            "width": gen_w,
            "height": gen_h,
        }

        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=60)
            if resp.status_code == 429:
                logger.warning("Cloudflare Flux 429 quota reached; skipping Flux for remainder of run.")
                self.flux_exhausted = True
                return False

            if resp.headers.get("content-type", "").startswith("image/"):
                out_path.write_bytes(resp.content)
                self._fit_image(out_path, width, height)
                return True

            data = resp.json()
            errors = data.get("errors") or []
            if any(err.get("code") == 4006 for err in errors if isinstance(err, dict)):
                logger.warning("Cloudflare Flux error 4006 (daily 10k neurons exhausted); switching to Pixabay.")
                self.flux_exhausted = True
                return False

            img_b64 = (data.get("result") or {}).get("image")
            if img_b64:
                out_path.write_bytes(base64.b64decode(img_b64))
                self._fit_image(out_path, width, height)
                return True

            logger.warning("Cloudflare Flux unexpected response: %s", str(data)[:220])
            return False
        except Exception as exc:
            logger.warning("Cloudflare Flux request error: %s", exc)
            return False

    def _fetch_pixabay_photo(self, query: str, width: int, height: int, out_path: Path) -> bool:
        if not self.pixabay_key:
            return False

        orientation = "vertical" if height > width else "horizontal"
        safe_queries = [
            f"{query} silhouette dark shadow",
            "dark silhouette mystery fog",
            "abstract dark gold shadow architecture",
        ]
        for q in safe_queries:
            try:
                resp = requests.get(
                    "https://pixabay.com/api/",
                    params={
                        "key": self.pixabay_key,
                        "q": q[:90],
                        "image_type": "photo",
                        "orientation": orientation,
                        "safesearch": "true",
                        "per_page": 20,
                        "min_width": 1000,
                    },
                    timeout=20,
                )
                if resp.status_code != 200:
                    continue
                hits = resp.json().get("hits", [])
                for hit in hits:
                    mid = str(hit.get("id", ""))
                    if not mid or self.db.is_media_id_used(mid):
                        continue
                    img_url = hit.get("largeImageURL") or hit.get("webformatURL")
                    if not img_url:
                        continue
                    img_resp = requests.get(img_url, timeout=30)
                    if img_resp.status_code == 200 and len(img_resp.content) > 5000:
                        out_path.write_bytes(img_resp.content)
                        self._fit_image(out_path, width, height)
                        self.db.record_used_media_id(mid, source="pixabay", query=q)
                        return True
            except Exception as exc:
                logger.warning("Pixabay fetch error (%s): %s", q, exc)
        return False

    def _create_fallback_plate(self, width: int, height: int, out_path: Path, index: int) -> None:
        img = Image.new("RGB", (width, height), (7, 8, 11))
        draw = ImageDraw.Draw(img)
        cx, cy = width // 2, height // 2
        for r in range(min(width, height) // 2, 40, -45):
            shade = 12 + (r % 24)
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(212, 175, 55) if (r + index) % 2 == 0 else (40, 55, 80), width=2)
        draw.line([(0, cy), (width, cy)], fill=(35, 38, 48), width=2)
        img.save(out_path, format="JPEG", quality=92)

    def _fit_image(self, path: Path, target_w: int, target_h: int) -> None:
        with Image.open(path) as im:
            im = im.convert("RGB")
            src_ratio = im.width / im.height
            dst_ratio = target_w / target_h
            if src_ratio > dst_ratio:
                new_w = int(im.height * dst_ratio)
                left = (im.width - new_w) // 2
                im = im.crop((left, 0, left + new_w, im.height))
            else:
                new_h = int(im.width / dst_ratio)
                top = (im.height - new_h) // 2
                im = im.crop((0, top, im.width, top + new_h))
            im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)
            im.save(path, format="JPEG", quality=93)

    def fetch_scene_visuals(
        self, scenes: List[dict], mode: str, work_dir: Path
    ) -> List[Path]:
        spec = FORMAT_SPECS[mode]
        visuals_dir = work_dir / "visuals"
        visuals_dir.mkdir(parents=True, exist_ok=True)
        paths: List[Path] = []

        for idx, scene in enumerate(scenes):
            out_path = visuals_dir / f"scene_{idx:03d}.jpg"
            if out_path.exists() and out_path.stat().st_size > 10000:
                paths.append(out_path)
                continue

            prompt = scene.get("visual_prompt", "dark minimalist silhouette in fog")
            query = scene.get("pixabay_query", "dark silhouette shadow")

            ok = self._generate_flux_image(prompt, spec.width, spec.height, out_path)
            if not ok:
                ok = self._fetch_pixabay_photo(query, spec.width, spec.height, out_path)
            if not ok:
                logger.warning("Using emergency dark-gold fallback plate for scene %d", idx)
                self._create_fallback_plate(spec.width, spec.height, out_path, idx)
            paths.append(out_path)

        return paths
