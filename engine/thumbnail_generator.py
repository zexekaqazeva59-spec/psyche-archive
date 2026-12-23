"""High-CTR Thumbnail generator: 1920x1080 Flux 16:9 + bounding-box safe Pillow typography."""

from __future__ import annotations

import hashlib
import json
import re
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

from engine.config import CHANNELS, RECENT_THUMBNAILS_PATH, logger, resolve_font_for_language
from engine.media_fetcher import MediaFetcher, SAFE_INANIMATE_QUERIES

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


LOCALIZED_ALT_HOOK_PREFIX = {
    "en": "TRUTH:",
    "es": "VERDAD:",
    "de": "FAKT:",
    "fr": "VÉRITÉ:",
    "pt": "VERDADE:",
    "ja": "真実：",
    "ko": "진실:",
}


class ThumbnailGenerator:
    def __init__(self, media_fetcher: MediaFetcher) -> None:
        self.media_fetcher = media_fetcher

    def _load_recent(self) -> List[Dict[str, Any]]:
        if not RECENT_THUMBNAILS_PATH.exists():
            return []
        try:
            data = json.loads(RECENT_THUMBNAILS_PATH.read_text(encoding="utf-8"))
            items = data.get("recent", []) if isinstance(data, dict) else []
            cutoff = datetime.now(timezone.utc) - timedelta(days=10)
            kept: List[Dict[str, Any]] = []
            for it in items:
                try:
                    dt = datetime.fromisoformat(str(it.get("ts", "")).replace("Z", "+00:00"))
                    if dt >= cutoff:
                        kept.append(it)
                except Exception:
                    kept.append(it)
            return kept[:30]
        except Exception:
            return []

    def _save_recent(self, items: List[Dict[str, Any]]) -> None:
        try:
            RECENT_THUMBNAILS_PATH.parent.mkdir(parents=True, exist_ok=True)
            RECENT_THUMBNAILS_PATH.write_text(
                json.dumps({"brand": "Psyche Archive", "recent": items[:30]}, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed to save recent_thumbnails.json: %s", exc)

    @staticmethod
    def _norm_hook(text: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", (text or "").lower())).strip()

    @staticmethod
    def _file_sha256(path: Path) -> str:
        try:
            return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
        except Exception:
            return ""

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

        recent_items = self._load_recent()
        last_10 = recent_items[:10]
        recent_hooks = {str(it.get("hook_norm", "")) for it in last_10 if it.get("hook_norm")}
        recent_bg_hashes = {str(it.get("bg_hash", "")) for it in last_10 if it.get("bg_hash")}

        # Anti-repetition guard for hook text (never repeat any of last 10 hooks)
        effective_hook = (hook_text or "THE HIDDEN TRUTH").strip()
        if self._norm_hook(effective_hook) in recent_hooks:
            prefix = LOCALIZED_ALT_HOOK_PREFIX.get(lang, "TRUTH:")
            words = effective_hook.split()
            effective_hook = f"{prefix} {' '.join(words[:3])}" if len(words) > 1 else f"{prefix} {effective_hook}"
            logger.info("[%s] Varied repeated thumbnail hook -> '%s'", lang, effective_hook)

        focal_prompt = (
            f"{visual_prompt}, single bold minimalist focal subject, "
            "dramatic chiaroscuro rim lighting, high contrast, no small scattered objects, "
            "strictly no third-party logos, no watermarks, no magazine frames"
        )
        ok = self.media_fetcher._generate_flux_image(focal_prompt, w, h, out_path)
        if not ok:
            if fallback_image and fallback_image.exists():
                out_path.write_bytes(fallback_image.read_bytes())
                self.media_fetcher._fit_image(out_path, w, h)
            else:
                self.media_fetcher._create_fallback_plate(w, h, out_path, len(recent_items) + 1)

        bg_hash = self._file_sha256(out_path)
        if bg_hash and bg_hash in recent_bg_hashes:
            alt_idx = (len(recent_items) + 3) % len(SAFE_INANIMATE_QUERIES)
            alt_prompt = f"{SAFE_INANIMATE_QUERIES[alt_idx]}, single central dark luxury artifact, dramatic rim light"
            if not self.media_fetcher._generate_flux_image(alt_prompt, w, h, out_path):
                self.media_fetcher._create_fallback_plate(w, h, out_path, alt_idx + 17)
            bg_hash = self._file_sha256(out_path)

        pal_idx = int(hashlib.md5(f"{lang}:{effective_hook}".encode("utf-8")).hexdigest()[:8], 16) % len(THUMB_PALETTES)
        bg_rgb, accent_color, border_color, main_text_color = THUMB_PALETTES[pal_idx]

        with Image.open(out_path) as base:
            base = base.convert("RGBA")
            overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            draw_ov = ImageDraw.Draw(overlay)

            # Balanced center + edge vignette so text pops inside central safe-zone on both YT (16:9) and FB (1:1 / 4:5)
            for y in range(h):
                dist_y = abs(y - h / 2) / (h / 2)
                alpha = int(168 + 62 * (dist_y ** 1.3))
                draw_ov.line([(0, y), (w, y)], fill=(*bg_rgb, min(235, alpha)))

            composed = Image.alpha_composite(base, overlay)
            draw = ImageDraw.Draw(composed)

            # Subtle inner safe-zone framing (central 64% width: x=345..1575 works cleanly in 16:9 & 1:1/4:5 FB crops)
            safe_w = int(w * 0.64)
            safe_left = (w - safe_w) // 2
            safe_right = safe_left + safe_w
            draw.rectangle([(24, 24), (w - 24, h - 24)], outline=border_color, width=4)
            draw.rectangle([(safe_left + 140, 185), (safe_right - 140, 193)], fill=accent_color)

            brand_font = self._load_font(lang, 34)
            brand_label = CHANNELS[lang]["watermark"]
            case_lbl, doc_lbl = LOCALIZED_MODE_LABELS.get(lang, LOCALIZED_MODE_LABELS["en"])
            if mode == "deep_dive":
                brand_label = f"{brand_label}  •  {doc_lbl}"
            elif mode == "medium":
                brand_label = f"{brand_label}  •  {case_lbl}"
            b_box = draw.textbbox((0, 0), brand_label, font=brand_font)
            b_w = b_box[2] - b_box[0]
            draw.text(
                ((w - b_w) // 2, 125),
                brand_label,
                font=brand_font,
                fill=accent_color,
                stroke_width=2,
                stroke_fill=(0, 0, 0, 220),
            )

            # Center-aligned hook text strictly inside central ~64% safe-zone (x=345..1575)
            lines, hook_font, step_y = self._fit_hook_lines(
                draw, effective_hook, lang, max_width_px=safe_w - 60, max_height_px=620
            )
            total_text_h = step_y * len(lines)
            y_cursor = max(240, (h - total_text_h) // 2 + 20)
            for idx, line in enumerate(lines):
                is_last = idx == len(lines) - 1 and len(lines) > 1
                text_color = accent_color if is_last else main_text_color
                l_box = draw.textbbox((0, 0), line, font=hook_font)
                l_w = l_box[2] - l_box[0]
                x_pos = (w - l_w) // 2
                draw.text((x_pos + 7, y_cursor + 8), line, font=hook_font, fill=(0, 0, 0, 240))
                draw.text(
                    (x_pos, y_cursor),
                    line,
                    font=hook_font,
                    fill=text_color,
                    stroke_width=5,
                    stroke_fill=(0, 0, 0, 245),
                )
                y_cursor += step_y

            composed.convert("RGB").save(out_path, format="JPEG", quality=94)

        recent_items.insert(
            0,
            {
                "lang": lang,
                "bg_hash": bg_hash,
                "hook_norm": self._norm_hook(effective_hook),
                "ts": datetime.now(timezone.utc).isoformat(),
            },
        )
        self._save_recent(recent_items)
        return out_path
