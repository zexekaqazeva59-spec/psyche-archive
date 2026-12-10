"""Thumbnail generator: 1920x1080 Cloudflare Flux 16:9 + dark vignette + bold Pillow typography."""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Optional

from PIL import Image, ImageDraw, ImageFont

from engine.config import CHANNELS, logger, resolve_font_for_language
from engine.media_fetcher import MediaFetcher


class ThumbnailGenerator:
    def __init__(self, media_fetcher: MediaFetcher) -> None:
        self.media_fetcher = media_fetcher

    def _load_font(self, lang: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
        info = resolve_font_for_language(lang, weight="black")
        fpath = info.get("font_path", "")
        if fpath and Path(fpath).is_file():
            try:
                return ImageFont.truetype(fpath, size)
            except Exception as exc:
                logger.warning("Failed to load font %s: %s", fpath, exc)
        return ImageFont.load_default()

    def generate_thumbnail(
        self,
        hook_text: str,
        visual_prompt: str,
        lang: str,
        out_path: Path,
        fallback_image: Optional[Path] = None,
    ) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        w, h = 1920, 1080

        ok = self.media_fetcher._generate_flux_image(visual_prompt, w, h, out_path)
        if not ok:
            if fallback_image and fallback_image.exists():
                out_path.write_bytes(fallback_image.read_bytes())
                self.media_fetcher._fit_image(out_path, w, h)
            else:
                self.media_fetcher._create_fallback_plate(w, h, out_path, 99)

        with Image.open(out_path) as base:
            base = base.convert("RGBA")
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw_ov = ImageDraw.Draw(overlay)

            # Dark bottom & left gradient vignette for high-contrast typography
            for y in range(h):
                alpha = int(195 * (y / h) ** 1.6)
                draw_ov.line([(0, y), (w, y)], fill=(7, 8, 11, alpha))
            for x in range(w // 2):
                alpha = int(140 * (1.0 - (x / (w / 2))))
                draw_ov.line([(x, 0), (x, h)], fill=(7, 8, 11, alpha))

            composed = Image.alpha_composite(base, overlay)
            draw = ImageDraw.Draw(composed)

            # Gold accent bar
            draw.rectangle([(90, 120), (104, 960)], fill=(212, 175, 55, 255))

            # Brand tag
            brand_font = self._load_font(lang, 36)
            brand_label = CHANNELS[lang]["watermark"]
            draw.text((135, 130), brand_label, font=brand_font, fill=(212, 175, 55, 240))

            # Bold hook text
            hook_clean = (hook_text or "THE HIDDEN TRUTH").strip().upper()
            wrap_width = 12 if lang in ("ja", "ko") else 16
            lines = textwrap.wrap(hook_clean, width=wrap_width)[:3]
            hook_font = self._load_font(lang, 118 if len(lines) <= 2 else 96)

            y_cursor = 340 if len(lines) <= 2 else 280
            for line in lines:
                # Subtle shadow
                draw.text((140, y_cursor + 6), line, font=hook_font, fill=(0, 0, 0, 220))
                draw.text((135, y_cursor), line, font=hook_font, fill=(244, 241, 234, 255))
                y_cursor += 135

            composed.convert("RGB").save(out_path, format="JPEG", quality=94)
        return out_path
