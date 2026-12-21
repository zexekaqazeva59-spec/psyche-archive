"""High-CTR Thumbnail generator: 1920x1080 Flux 16:9 + bounding-box safe Pillow typography."""

from __future__ import annotations

import hashlib
import textwrap
from pathlib import Path
from typing import List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from engine.config import CHANNELS, logger, resolve_font_for_language
from engine.media_fetcher import MediaFetcher

LOCALIZED_MODE_LABELS = {
    "en": ("CASE STUDY", "FULL DOCUMENTARY"),
    "es": ("ESTUDIO DE CASO", "DOCUMENTAL COMPLETO"),
    "de": ("FALLSTUDIE", "VOLLE DOKUMENTATION"),
    "fr": ("ÉTUDE DE CAS", "DOCUMENTAIRE COMPLET"),
    "pt": ("ESTUDO DE CASO", "DOCUMENTÁRIO COMPLETO"),
    "ja": ("ケーススタディ", "完全ドキュメンタリー"),
    "ko": ("심층 사례", "풀 다큐멘터리"),
}

# 5 rotating high-CTR dark luxury palettes (bg_tint, accent, border_alpha, text_main)
THUMB_PALETTES = [
    ((7, 8, 12), (212, 175, 55, 255), (212, 175, 55, 130), (244, 241, 234, 255)),     # Obsidian & Gold
    ((14, 7, 9), (255, 196, 68, 255), (220, 75, 75, 140), (250, 244, 238, 255)),     # Crimson Charcoal & Amber
    ((6, 12, 18), (94, 214, 255, 255), (94, 214, 255, 125), (242, 248, 255, 255)),   # Midnight Navy & Ice Cyan
    ((7, 13, 10), (168, 230, 120, 255), (212, 175, 55, 125), (245, 248, 242, 255)),  # Deep Emerald & Gold
    ((12, 8, 18), (225, 180, 255, 255), (185, 130, 245, 130), (246, 242, 252, 255)), # Velvet Indigo & Silver-Violet
]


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

    def _fit_hook_lines(
        self,
        draw: ImageDraw.ImageDraw,
        hook_text: str,
        lang: str,
        max_width_px: int,
        max_height_px: int,
    ) -> Tuple[List[str], ImageFont.FreeTypeFont | ImageFont.ImageFont, int]:
        is_cjk = lang in ("ja", "ko")
        raw = (hook_text or "THE HIDDEN TRUTH").strip().upper()
        if not is_cjk:
            # Cap thumbnail overlay strictly to 2-4 high-CTR words
            words_only = raw.split()
            if len(words_only) > 4:
                raw = " ".join(words_only[:4])
        clean = raw
        wrap_w = 10 if is_cjk else 13
        lines = textwrap.wrap(clean, width=wrap_w)[:3] or [clean]

        for size in range(132, 48, -6):
            font = self._load_font(lang, size)
            widths = []
            heights = []
            for line in lines:
                bbox = draw.textbbox((0, 0), line, font=font)
                widths.append(bbox[2] - bbox[0])
                heights.append(bbox[3] - bbox[1])
            line_gap = int(size * 0.18)
            total_h = sum(heights) + line_gap * max(0, len(lines) - 1)
            if max(widths) <= max_width_px and total_h <= max_height_px:
                return lines, font, size + line_gap

        fallback_font = self._load_font(lang, 52)
        return lines, fallback_font, 64

    def generate_thumbnail(
        self,
        hook_text: str,
        visual_prompt: str,
        lang: str,
        out_path: Path,
        fallback_image: Optional[Path] = None,
        mode: str = "medium",
    ) -> Path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        w, h = 1920, 1080

        focal_prompt = (
            f"{visual_prompt}, single bold minimalist focal subject positioned on the right half, "
            "clean uncluttered dark negative space on the left for bold typography, "
            "dramatic chiaroscuro rim lighting, high contrast, no small scattered objects"
        )
        ok = self.media_fetcher._generate_flux_image(focal_prompt, w, h, out_path)
        if not ok:
            if fallback_image and fallback_image.exists():
                out_path.write_bytes(fallback_image.read_bytes())
                self.media_fetcher._fit_image(out_path, w, h)
            else:
                self.media_fetcher._create_fallback_plate(w, h, out_path, 99)

        pal_idx = int(hashlib.md5(f"{lang}:{hook_text}".encode("utf-8")).hexdigest()[:8], 16) % len(THUMB_PALETTES)
        bg_rgb, accent_color, border_color, main_text_color = THUMB_PALETTES[pal_idx]

        with Image.open(out_path) as base:
            base = base.convert("RGBA")
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw_ov = ImageDraw.Draw(overlay)

            for y in range(h):
                alpha = int(212 * (y / h) ** 1.45)
                draw_ov.line([(0, y), (w, y)], fill=(*bg_rgb, alpha))
            for x in range(int(w * 0.65)):
                alpha = int(195 * (1.0 - (x / (w * 0.65))))
                draw_ov.line([(x, 0), (x, h)], fill=(*bg_rgb, alpha))

            composed = Image.alpha_composite(base, overlay)
            draw = ImageDraw.Draw(composed)

            # Distinct border & accent framing for 8-12m vs 30-40m documentaries
            draw.rectangle([(24, 24), (w - 24, h - 24)], outline=border_color, width=4)
            draw.rectangle([(88, 120), (104, 960)], fill=accent_color)

            brand_font = self._load_font(lang, 34)
            brand_label = CHANNELS[lang]["watermark"]
            case_lbl, doc_lbl = LOCALIZED_MODE_LABELS.get(lang, LOCALIZED_MODE_LABELS["en"])
            if mode == "deep_dive":
                brand_label = f"{brand_label}  •  {doc_lbl}"
            elif mode == "medium":
                brand_label = f"{brand_label}  •  {case_lbl}"
            draw.text((138, 128), brand_label, font=brand_font, fill=accent_color, stroke_width=2, stroke_fill=(0, 0, 0, 220))

            # Strict bounding box inside 80% safe width (x=138..1674) with mobile-crisp stroke + shadow
            lines, hook_font, step_y = self._fit_hook_lines(
                draw, hook_text, lang, max_width_px=1500, max_height_px=640
            )
            y_cursor = 300 if len(lines) <= 2 else 240
            for idx, line in enumerate(lines):
                is_last = idx == len(lines) - 1 and len(lines) > 1
                text_color = accent_color if is_last else main_text_color
                draw.text((145, y_cursor + 8), line, font=hook_font, fill=(0, 0, 0, 240))
                draw.text(
                    (138, y_cursor),
                    line,
                    font=hook_font,
                    fill=text_color,
                    stroke_width=4,
                    stroke_fill=(0, 0, 0, 245),
                )
                y_cursor += step_y

            composed.convert("RGB").save(out_path, format="JPEG", quality=94)
        return out_path
