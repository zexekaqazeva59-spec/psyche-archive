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
                alpha = int(210 * (y / h) ** 1.45)
                draw_ov.line([(0, y), (w, y)], fill=(7, 8, 11, alpha))
            for x in range(int(w * 0.62)):
                alpha = int(175 * (1.0 - (x / (w * 0.62))))
                draw_ov.line([(x, 0), (x, h)], fill=(7, 8, 11, alpha))

            composed = Image.alpha_composite(base, overlay)
            draw = ImageDraw.Draw(composed)

            # Subtle golden cinema frame & left accent bar
            draw.rectangle([(24, 24), (w - 24, h - 24)], outline=(212, 175, 55, 110), width=3)
            draw.rectangle([(88, 130), (104, 950)], fill=(212, 175, 55, 255))

            # Brand tag
            brand_font = self._load_font(lang, 36)
            brand_label = CHANNELS[lang]["watermark"]
            draw.text((138, 135), brand_label, font=brand_font, fill=(212, 175, 55, 245))

            # Bold high-CTR hook text (last line highlighted in gold for instant eye-catch)
            hook_clean = (hook_text or "THE HIDDEN TRUTH").strip().upper()
            wrap_width = 11 if lang in ("ja", "ko") else 14
            lines = textwrap.wrap(hook_clean, width=wrap_width)[:3]
            hook_font = self._load_font(lang, 128 if len(lines) <= 2 else 104)

            y_cursor = 320 if len(lines) <= 2 else 260
            for idx, line in enumerate(lines):
                is_last = idx == len(lines) - 1 and len(lines) > 1
                text_color = (212, 175, 55, 255) if is_last else (244, 241, 234, 255)
                draw.text((144, y_cursor + 7), line, font=hook_font, fill=(0, 0, 0, 235))
                draw.text((138, y_cursor), line, font=hook_font, fill=text_color)
                y_cursor += 145

            composed.convert("RGB").save(out_path, format="JPEG", quality=94)
        return out_path
