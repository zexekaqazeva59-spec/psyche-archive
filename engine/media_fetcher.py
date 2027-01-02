"""Visual asset fetcher: Strict No-Human / No-Portrait Flux-1-Schnell + Pixabay/Pexels filter."""

from __future__ import annotations

import base64
import hashlib
import os
import re
from pathlib import Path
from typing import List, Set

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
    "woman",
    "women",
    "girl",
    "female",
    "lady",
    "man",
    "men",
    "boy",
    "male",
    "person",
    "people",
    "human",
    "face",
    "faces",
    "portrait",
    "model",
    "crowd",
    "selfie",
    "actor",
    "actress",
    "child",
    "kid",
    "baby",
    "couple",
    "eyes",
    "lips",
    "singer",
    "hoodie",
    "hand",
    "hands",
    "silhouette",
    "figure",
    "shadow of a man",
    "shadow of a woman",
    "shadow of a person",
]

BANNED_STOCK_WORDS = {
    "woman",
    "women",
    "girl",
    "female",
    "lady",
    "man",
    "men",
    "boy",
    "male",
    "person",
    "people",
    "human",
    "face",
    "faces",
    "portrait",
    "model",
    "crowd",
    "selfie",
    "actor",
    "actress",
    "child",
    "kid",
    "baby",
    "couple",
    "eyes",
    "lips",
    "singer",
    "hoodie",
    "hand",
    "hands",
    "watermark",
    "shutterstock",
    "gettyimages",
    "getty",
    "istock",
    "alamy",
    "adobe",
    "dreamstime",
    "depositphotos",
    "123rf",
    "natgeo",
    "trademark",
    # Off-theme stock (cars, locks, bright daylight buildings, everyday clutter)
    "car",
    "cars",
    "vehicle",
    "vehicles",
    "traffic",
    "highway",
    "sedan",
    "truck",
    "suv",
    "motorcycle",
    "automobile",
    "driving",
    "parking",
    "lock",
    "locks",
    "padlock",
    "keyhole",
    "keys",
    "daylight",
    "sunlight",
    "sunny",
    "sunshine",
    "bright",
    "office",
    "skyscraper",
    "apartment",
    "suburban",
    "shopping",
    "vacation",
    "beach",
    "coffee",
    "laptop",
    "smartphone",
    "selfie",
    "cartoon",
    "anime",
    "smiling",
    "happy",
    # Strict domain blocklist (alcohol/wine, glass, yacht, candles, church, bright/colorful)
    "wine",
    "bottle",
    "glass",
    "bar",
    "alcohol",
    "yacht",
    "sail",
    "candle",
    "birthday",
    "church",
    "colorful",
}

BANNED_STOCK_PHRASES = (
    "stained glass",
)

AMBIGUOUS_SINGLE_TERMS = {"web", "titan", "figure", "shadow", "dark", "mind"}

SAFE_INANIMATE_QUERIES = [
    "antique clockwork gears mechanism",
    "ancient stone ruins architecture night",
    "deep space galaxies cosmos nebula",
    "quantum physics fluid waves dark",
    "minimalist obsidian geometric monolith",
    "dark marble chess board shadow",
    "dark ancient library stone arch",
    "shattered mirror dark studio reflection",
    "pendulum brass compass dark wood",
    "gothic stone vault night shadow",
    "ink in dark water abstract macro",
    "hourglass sand falling dark background",
    "ancient labyrinth stone corridor fog",
    "celestial astrolabe brass dark",
    "vintage pocket watch dark shadow",
    "ancient parchment scroll library shadow",
    "misty stone archway night fog",
    "dark observatory telescope cosmos",
    "antique brass balance scale dark",
    "raindrops dark window night",
]


def contains_banned_human_term(metadata_text: str) -> bool:
    """Return True if any banned human/off-theme word or phrase appears in alt, tags, title, or url."""
    low = (metadata_text or "").lower()
    if any(phrase in low for phrase in BANNED_STOCK_PHRASES):
        return True
    tokens = set(re.findall(r"[a-z0-9]+", low))
    return bool(tokens & BANNED_STOCK_WORDS)


def sanitize_stock_query(raw_query: str, index: int = 0) -> str:
    """Ensure stock search queries target unambiguous inanimate environments & artifacts."""
    cleaned = re.sub(r"[^\w\s]", " ", (raw_query or "").lower())
    words = [w for w in cleaned.split() if w not in BANNED_STOCK_WORDS and w != "silhouette"]
    filtered = " ".join(words).strip()
    if not filtered or filtered in AMBIGUOUS_SINGLE_TERMS or len(words) < 2:
        return SAFE_INANIMATE_QUERIES[index % len(SAFE_INANIMATE_QUERIES)]
    return filtered[:90]


def sanitize_flux_prompt(raw_prompt: str) -> str:
    """Enforce strictly inanimate, faceless, human-free dark-gold minimalist visuals."""
    cleaned = raw_prompt or ""
    for term in sorted(BANNED_PROMPT_TERMS, key=len, reverse=True):
        cleaned = re.sub(rf"\b{re.escape(term)}\b", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ,.")
    if not cleaned:
        cleaned = "ancient obsidian stone labyrinth with golden clockwork monolith"
    return (
        f"{cleaned}, dark obsidian shadows, subtle warm gold rim lighting and cool slate accents, "
        "minimalist cinematic documentary art, high contrast, 8k, no text, no watermark, "
        "no third-party logos, no magazine borders, no stock watermarks, "
        "no cars, no padlocks, no wine, no bottles, no stained glass, no church, no candles, no yachts, "
        "no bright daylight buildings, no colorful scenes, "
        "strictly no humans, no people, no faces, no portraits, no women, no men, "
        "purely inanimate environment, architecture, artifacts, or cosmic scenery"
    )


class MediaFetcher:
    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self.cf_account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        self.cf_api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
        self.pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip()
        self.pexels_key = os.getenv("PEXELS_API_KEY", "").strip()
        self.flux_exhausted = False

    def _generate_flux_image(self, prompt: str, width: int, height: int, out_path: Path) -> bool:
        if self.flux_exhausted or not self.cf_account_id or not self.cf_api_token:
            return False

        url = f"https://api.cloudflare.com/client/v4/accounts/{self.cf_account_id}/ai/run/@cf/black-forest-labs/flux-1-schnell"
        headers = {
            "Authorization": f"Bearer {self.cf_api_token}",
            "Content-Type": "application/json",
        }
        payload = {
            "prompt": sanitize_flux_prompt(prompt),
            "steps": 4,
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
                logger.warning("Cloudflare Flux error 4006 (daily 10k neurons exhausted); switching to stock photos.")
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

    def _fetch_pixabay_photo(self, query: str, width: int, height: int, out_path: Path, index: int = 0) -> bool:
        if not self.pixabay_key:
            return False

        orientation = "vertical" if height > width else "horizontal"
        base_q = sanitize_stock_query(query, index)
        safe_queries = [
            base_q,
            SAFE_INANIMATE_QUERIES[index % len(SAFE_INANIMATE_QUERIES)],
            SAFE_INANIMATE_QUERIES[(index + 1) % len(SAFE_INANIMATE_QUERIES)],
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
                        "per_page": 25,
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
                    meta_blob = " ".join(
                        str(hit.get(k, "")) for k in ("tags", "pageURL", "largeImageURL", "user")
                    )
                    if contains_banned_human_term(meta_blob):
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

    def _fetch_pexels_photo(self, query: str, width: int, height: int, out_path: Path, index: int = 0) -> bool:
        if not self.pexels_key:
            return False

        orientation = "portrait" if height > width else "landscape"
        base_q = sanitize_stock_query(query, index)
        for q in (base_q, SAFE_INANIMATE_QUERIES[index % len(SAFE_INANIMATE_QUERIES)]):
            try:
                resp = requests.get(
                    "https://api.pexels.com/v1/search",
                    headers={"Authorization": self.pexels_key},
                    params={"query": q[:90], "orientation": orientation, "per_page": 20},
                    timeout=20,
                )
                if resp.status_code != 200:
                    continue
                for photo in resp.json().get("photos", []):
                    mid = f"pexels_{photo.get('id', '')}"
                    if not photo.get("id") or self.db.is_media_id_used(mid):
                        continue
                    meta_blob = " ".join(str(photo.get(k, "")) for k in ("alt", "url"))
                    if contains_banned_human_term(meta_blob):
                        continue
                    img_url = (photo.get("src") or {}).get("large2x") or (photo.get("src") or {}).get("original")
                    if not img_url:
                        continue
                    img_resp = requests.get(img_url, timeout=30)
                    if img_resp.status_code == 200 and len(img_resp.content) > 5000:
                        out_path.write_bytes(img_resp.content)
                        self._fit_image(out_path, width, height)
                        self.db.record_used_media_id(mid, source="pexels", query=q)
                        return True
            except Exception as exc:
                logger.warning("Pexels fetch error (%s): %s", q, exc)
        return False

    def _fetch_pexels_video(self, query: str, width: int, height: int, out_path: Path, index: int = 0) -> bool:
        if not self.pexels_key:
            return False
        orientation = "portrait" if height > width else "landscape"
        base_q = sanitize_stock_query(query, index)
        for q in (base_q, SAFE_INANIMATE_QUERIES[index % len(SAFE_INANIMATE_QUERIES)]):
            try:
                resp = requests.get(
                    "https://api.pexels.com/videos/search",
                    headers={"Authorization": self.pexels_key},
                    params={"query": q[:90], "orientation": orientation, "per_page": 15},
                    timeout=20,
                )
                if resp.status_code != 200:
                    continue
                for vid in resp.json().get("videos", []):
                    mid = f"pexels_vid_{vid.get('id', '')}"
                    if not vid.get("id") or self.db.is_media_id_used(mid):
                        continue
                    meta_blob = " ".join(
                        [str(vid.get("url", "")), str((vid.get("user") or {}).get("name", ""))]
                    )
                    if contains_banned_human_term(meta_blob):
                        continue
                    vfiles = [
                        f for f in (vid.get("video_files") or [])
                        if f.get("file_type") == "video/mp4" and int(f.get("width") or 0) >= 720
                    ]
                    if not vfiles:
                        continue
                    vfiles.sort(key=lambda f: abs(int(f.get("width") or 0) - width))
                    dl_url = vfiles[0].get("link")
                    if not dl_url:
                        continue
                    vr = requests.get(dl_url, timeout=45)
                    if vr.status_code == 200 and len(vr.content) > 50_000:
                        out_path.write_bytes(vr.content)
                        self.db.record_used_media_id(mid, source="pexels_video", query=q)
                        return True
            except Exception as exc:
                logger.warning("Pexels video fetch error (%s): %s", q, exc)
        return False

    def _fetch_pixabay_video(self, query: str, width: int, height: int, out_path: Path, index: int = 0) -> bool:
        if not self.pixabay_key:
            return False
        base_q = sanitize_stock_query(query, index)
        for q in (base_q, SAFE_INANIMATE_QUERIES[index % len(SAFE_INANIMATE_QUERIES)]):
            try:
                resp = requests.get(
                    "https://pixabay.com/api/videos/",
                    params={
                        "key": self.pixabay_key,
                        "q": q[:90],
                        "safesearch": "true",
                        "per_page": 15,
                    },
                    timeout=20,
                )
                if resp.status_code != 200:
                    continue
                for hit in resp.json().get("hits", []):
                    mid = f"pixabay_vid_{hit.get('id', '')}"
                    if not hit.get("id") or self.db.is_media_id_used(mid):
                        continue
                    meta_blob = " ".join(str(hit.get(k, "")) for k in ("tags", "pageURL", "user"))
                    if contains_banned_human_term(meta_blob):
                        continue
                    vids = hit.get("videos") or {}
                    cand = vids.get("medium") or vids.get("large") or vids.get("small") or {}
                    dl_url = cand.get("url")
                    if not dl_url:
                        continue
                    vr = requests.get(dl_url, timeout=45)
                    if vr.status_code == 200 and len(vr.content) > 50_000:
                        out_path.write_bytes(vr.content)
                        self.db.record_used_media_id(mid, source="pixabay_video", query=q)
                        return True
            except Exception as exc:
                logger.warning("Pixabay video fetch error (%s): %s", q, exc)
        return False

    def _create_fallback_plate(self, width: int, height: int, out_path: Path, index: int) -> None:
        """Atmospheric dark-archive radial spotlight plate (replaces repetitive circle/square/triangle/line loops)."""
        import random

        rng = random.Random(index * 7919 + width)
        palettes = [
            ((7, 8, 12), (28, 24, 16)),     # Obsidian + subtle warm amber mist
            ((6, 9, 14), (18, 28, 42)),     # Deep midnight slate
            ((9, 7, 11), (34, 22, 26)),     # Shadow plum archive
            ((6, 10, 10), (18, 32, 30)),    # Dark abyssal teal
        ]
        bg_col, glow_col = palettes[index % len(palettes)]
        img = Image.new("RGB", (width, height), bg_col)
        draw = ImageDraw.Draw(img)
        cx = int(width * (0.35 + 0.30 * ((index % 3) / 2.0)))
        cy = int(height * (0.35 + 0.30 * (((index // 2) % 3) / 2.0)))
        max_r = int(max(width, height) * 0.55)
        steps = 18
        for s in range(steps, 0, -1):
            t = 1.0 - (s / steps)
            r = int(max_r * (s / steps))
            col = tuple(int(bg_col[c] + (glow_col[c] - bg_col[c]) * (t * 0.85)) for c in range(3))
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=col)
        # Subtle archival dust specks (non-geometric)
        for _ in range(90):
            px = rng.randint(0, width - 1)
            py = rng.randint(0, height - 1)
            shade = rng.randint(45, 95)
            draw.point((px, py), fill=(shade, shade, int(shade * 0.85)))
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
        used_queries: Set[str] = set()
        used_hashes: Set[str] = set()

        def _is_unique_asset(file_path: Path) -> bool:
            if not file_path.exists() or file_path.stat().st_size == 0:
                return False
            digest = hashlib.sha256(file_path.read_bytes()).hexdigest()
            if digest in used_hashes:
                return False
            used_hashes.add(digest)
            return True

        for idx, scene in enumerate(scenes):
            out_img = visuals_dir / f"scene_{idx:03d}.jpg"
            out_vid = visuals_dir / f"scene_{idx:03d}.mp4"
            if out_vid.exists() and out_vid.stat().st_size > 50000 and _is_unique_asset(out_vid):
                paths.append(out_vid)
                continue
            if out_img.exists() and out_img.stat().st_size > 10000 and _is_unique_asset(out_img):
                paths.append(out_img)
                continue

            prompt = scene.get("visual_prompt", "ancient obsidian monolith in golden fog")
            query = sanitize_stock_query(
                scene.get("pixabay_query", SAFE_INANIMATE_QUERIES[idx % len(SAFE_INANIMATE_QUERIES)]),
                index=idx,
            )
            if query.lower().strip() in used_queries:
                query = SAFE_INANIMATE_QUERIES[(idx + len(used_queries)) % len(SAFE_INANIMATE_QUERIES)]
            used_queries.add(query.lower().strip())

            # Hybrid visual strategy: keep scene 0 as bespoke Flux/JPG (for thumbnail fallback),
            # and interleave real HD MP4 motion clips on odd scenes for viral kinetic energy.
            if idx > 0 and idx % 2 == 1:
                ok_vid = self._fetch_pexels_video(query, spec.width, spec.height, out_vid, index=idx)
                if not ok_vid:
                    ok_vid = self._fetch_pixabay_video(query, spec.width, spec.height, out_vid, index=idx)
                if ok_vid and _is_unique_asset(out_vid):
                    paths.append(out_vid)
                    continue
                out_vid.unlink(missing_ok=True)

            ok = self._generate_flux_image(prompt, spec.width, spec.height, out_img)
            if not (ok and _is_unique_asset(out_img)):
                out_img.unlink(missing_ok=True)
                alt_q = SAFE_INANIMATE_QUERIES[(idx + 3) % len(SAFE_INANIMATE_QUERIES)]
                ok = self._fetch_pixabay_photo(query, spec.width, spec.height, out_img, index=idx)
                if not (ok and _is_unique_asset(out_img)):
                    out_img.unlink(missing_ok=True)
                    ok = self._fetch_pexels_photo(alt_q, spec.width, spec.height, out_img, index=idx + 1)
            if not (ok and _is_unique_asset(out_img)):
                out_img.unlink(missing_ok=True)
                logger.warning("Using emergency dark-gold fallback plate for scene %d", idx)
                self._create_fallback_plate(spec.width, spec.height, out_img, idx)
                _is_unique_asset(out_img)
            paths.append(out_img)

        return paths
