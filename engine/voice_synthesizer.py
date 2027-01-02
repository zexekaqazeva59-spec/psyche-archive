"""Edge-TTS voiceover synthesis with 2400-char chunking, strict 80% safe-zone wrapping & dynamic down-scaling."""

from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Tuple

import edge_tts

from engine.config import CHANNELS, FORMAT_SPECS, logger, resolve_font_for_language


def _split_text_sentence_safe(text: str, max_chars: int = 2400) -> List[str]:
    """Split long narration into sentence-safe chunks <= max_chars."""
    clean = re.sub(r"\s+", " ", text).strip()
    if len(clean) <= max_chars:
        return [clean] if clean else []

    sentences = re.split(r"(?<=[.!?。！？])\s+", clean)
    chunks: List[str] = []
    current = ""
    for sent in sentences:
        if len(current) + len(sent) + 1 <= max_chars:
            current = f"{current} {sent}".strip()
        else:
            if current:
                chunks.append(current)
            if len(sent) <= max_chars:
                current = sent
            else:
                for idx in range(0, len(sent), max_chars):
                    chunks.append(sent[idx : idx + max_chars])
                current = ""
    if current:
        chunks.append(current)
    return chunks


def _format_rate(pct: int) -> str:
    pct = max(-20, min(8, pct))
    return f"+{pct}%" if pct >= 0 else f"{pct}%"


def _probe_duration(media_path: Path) -> float:
    try:
        res = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        val = float(res.stdout.strip())
        if val > 0:
            return val
    except Exception:
        pass
    return 0.0


def _ass_timestamp(ms: float) -> str:
    total_cs = max(0, int(round(ms / 10.0)))
    cs = total_cs % 100
    total_s = total_cs // 100
    s = total_s % 60
    total_m = total_s // 60
    m = total_m % 60
    h = total_m // 60
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _estimate_text_px(text: str, font_size: int, is_cjk: bool) -> float:
    """Conservative glyph advance width estimator so lines never exceed 80% frame width."""
    factor = 1.02 if is_cjk else 0.62
    return len(text) * font_size * factor


def _fit_text_and_scale(
    raw_text: str,
    base_font_size: int,
    max_width_px: float,
    is_cjk: bool,
) -> Tuple[str, Optional[int]]:
    """Wrap into <= 2 lines inside max_width_px and dynamically downscale if needed."""
    txt = re.sub(r"\s+", " ", raw_text).replace("{", "(").replace("}", ")").strip()
    if not txt:
        return "", None

    # Compute max chars per line for base font size
    char_px = base_font_size * (1.02 if is_cjk else 0.62)
    max_chars = max(8, int(max_width_px // max(1.0, char_px)))

    if len(txt) <= max_chars:
        lines = [txt]
    elif is_cjk:
        mid = min(max_chars, max(1, (len(txt) + 1) // 2))
        lines = [txt[:mid], txt[mid : mid * 2]]
        if len(txt) > mid * 2:
            # Wrap into 3 lines or shrink font
            chunk_len = max(8, (len(txt) + 2) // 3)
            lines = [txt[i : i + chunk_len] for i in range(0, len(txt), chunk_len)][:3]
    else:
        words = txt.split(" ")
        lines = []
        cur = ""
        for wd in words:
            cand = f"{cur} {wd}".strip()
            if len(cand) <= max_chars:
                cur = cand
            else:
                if cur:
                    lines.append(cur)
                cur = wd
        if cur:
            lines.append(cur)
        if len(lines) > 3:
            # Re-balance into 2-3 even lines and scale down
            avg = max(12, (len(txt) + 2) // 3)
            lines = []
            cur = ""
            for wd in words:
                cand = f"{cur} {wd}".strip()
                if len(cand) <= avg:
                    cur = cand
                else:
                    if cur:
                        lines.append(cur)
                    cur = wd
            if cur:
                lines.append(cur)

    longest = max(lines, key=len)
    est_px = _estimate_text_px(longest, base_font_size, is_cjk)
    scaled_size: Optional[int] = None
    if est_px > max_width_px:
        ratio = max_width_px / est_px
        scaled_size = max(26, int(base_font_size * ratio * 0.94))

    joined = r"\N".join(l for l in lines if l)
    return joined, scaled_size


class VoiceSynthesizer:
    async def _synthesize_chunk(
        self, text: str, voice: str, rate: str, out_mp3: Path
    ) -> Tuple[List[Dict[str, Any]], float]:
        communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate)
        words: List[Dict[str, Any]] = []
        with open(out_mp3, "wb") as audio_fh:
            async for event in communicate.stream():
                etype = event.get("type")
                if etype == "audio":
                    audio_fh.write(event["data"])
                elif etype == "WordBoundary":
                    offset_ms = event.get("offset", 0) / 10_000.0
                    dur_ms = event.get("duration", 0) / 10_000.0
                    words.append(
                        {
                            "text": event.get("text", ""),
                            "start_ms": offset_ms,
                            "end_ms": offset_ms + max(dur_ms, 80.0),
                        }
                    )
        dur_s = _probe_duration(out_mp3)
        if dur_s <= 0 and words:
            dur_s = (words[-1]["end_ms"] + 250.0) / 1000.0
        return words, dur_s

    async def _synthesize_all_chunks(
        self,
        chunks: List[str],
        voice: str,
        fallback_voice: str,
        rate: str,
        work_dir: Path,
        prefix: str,
    ) -> Tuple[Path, List[Dict[str, Any]], float]:
        chunk_files: List[Path] = []
        combined_words: List[Dict[str, Any]] = []
        cumulative_ms = 0.0

        for idx, chunk in enumerate(chunks):
            cpath = work_dir / f"{prefix}_chunk_{idx:03d}.mp3"
            try:
                words, dur_s = await self._synthesize_chunk(chunk, voice, rate, cpath)
            except Exception as exc:
                logger.warning("Primary voice %s failed (%s); trying fallback %s", voice, exc, fallback_voice)
                words, dur_s = await self._synthesize_chunk(chunk, fallback_voice, rate, cpath)

            for w in words:
                combined_words.append(
                    {
                        "text": w["text"],
                        "start_ms": w["start_ms"] + cumulative_ms,
                        "end_ms": w["end_ms"] + cumulative_ms,
                    }
                )
            cumulative_ms += dur_s * 1000.0
            chunk_files.append(cpath)

        final_mp3 = work_dir / f"{prefix}_voice.mp3"
        if len(chunk_files) == 1:
            chunk_files[0].replace(final_mp3)
        else:
            concat_txt = work_dir / f"{prefix}_concat.txt"
            with open(concat_txt, "w", encoding="utf-8") as fh:
                for cf in chunk_files:
                    fh.write(f"file '{cf.as_posix()}'\n")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(concat_txt),
                    "-c",
                    "copy",
                    str(final_mp3),
                ],
                capture_output=True,
                check=True,
            )
            for cf in chunk_files:
                cf.unlink(missing_ok=True)
            concat_txt.unlink(missing_ok=True)

        total_dur = _probe_duration(final_mp3) or (cumulative_ms / 1000.0)
        return final_mp3, combined_words, total_dur

    def synthesize_narration(
        self,
        full_text: str,
        lang: str,
        mode: str,
        work_dir: Path,
        series_badge: str = "",
    ) -> Dict[str, Any]:
        work_dir.mkdir(parents=True, exist_ok=True)
        ch = CHANNELS[lang]
        spec = FORMAT_SPECS[mode]
        chunks = _split_text_sentence_safe(full_text, max_chars=2400)
        voice = ch["voice"]
        fallback = ch["voice_fallback"]

        rate_pct = 4 if mode == "short" else 0
        audio_path, words, duration_s = asyncio.run(
            self._synthesize_all_chunks(
                chunks, voice, fallback, _format_rate(rate_pct), work_dir, f"{lang}_{mode}"
            )
        )

        # Up to 2 calibration passes within natural speed bounds (-20% .. +8%)
        for cal_pass in range(2):
            if duration_s <= 0:
                break
            prev_rate = rate_pct
            if duration_s > spec.max_duration:
                delta = int(round(((duration_s / spec.max_duration) - 1.0) * 100.0)) + 2
                rate_pct = min(8, rate_pct + max(2, delta))
            elif duration_s < spec.min_duration:
                delta = int(round((1.0 - (duration_s / spec.min_duration)) * 100.0)) + 2
                rate_pct = max(-20, rate_pct - max(3, delta))
            else:
                break

            if rate_pct == prev_rate:
                break

            logger.info(
                "[%s] Pass %d calibrating voiceover %.1fs -> rate %s",
                lang,
                cal_pass + 1,
                duration_s,
                _format_rate(rate_pct),
            )
            audio_path, words, duration_s = asyncio.run(
                self._synthesize_all_chunks(
                    chunks, voice, fallback, _format_rate(rate_pct), work_dir, f"{lang}_{mode}_c{cal_pass}"
                )
            )

        ass_path = work_dir / f"{lang}_{mode}.ass"
        self.build_ass_subtitles(
            words, full_text, duration_s, lang, mode, ass_path, series_badge=series_badge
        )

        return {
            "audio_path": audio_path,
            "ass_path": ass_path,
            "duration_seconds": duration_s,
            "word_count": len(words),
            "rate_used": _format_rate(rate_pct),
        }

    def build_ass_subtitles(
        self,
        words: List[Dict[str, Any]],
        fallback_text: str,
        duration_s: float,
        lang: str,
        mode: str,
        out_ass: Path,
        series_badge: str = "",
    ) -> None:
        spec = FORMAT_SPECS[mode]
        is_cjk = lang in ("ja", "ko")
        font_info = resolve_font_for_language(lang, weight="bold")
        font_name = font_info["font_name"]

        # Strict mobile safe-zone bounding box (clear of top header, right UI icons, and elevated waveform at H-445)
        safe_width_px = spec.width * 0.72 if spec.is_short else spec.width * 0.78
        margin_l = int(spec.width * 0.10) if spec.is_short else int(spec.width * 0.11)
        margin_r = max(int(spec.width * 0.16), 180) if spec.is_short else int(spec.width * 0.11)
        margin_v = 560 if spec.is_short else 115
        base_font_size = (56 if is_cjk else 64) if spec.is_short else (50 if is_cjk else 56)
        max_chars_per_line = (11 if is_cjk else 18) if spec.is_short else (24 if is_cjk else 42)
        if is_cjk:
            max_words_per_line = 5 if spec.is_short else 8
        else:
            max_words_per_line = 2 if spec.is_short else 3

        badge_size = 38 if spec.is_short else 32
        badge_margin_v = 145 if spec.is_short else 42

        header = f"""[Script Info]
Title: Psyche Archive Subtitles
ScriptType: v4.00+
PlayResX: {spec.width}
PlayResY: {spec.height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{base_font_size},&H00FFFFFF,&H0037AFD4,&H0007080B,&HBF07080B,-1,0,0,0,100,100,0,0,1,6,3,2,{margin_l},{margin_r},{margin_v},1
Style: Badge,{font_name},{badge_size},&H0037AFD4,&H00FFFFFF,&H0007080B,&HCC07080B,-1,0,0,0,100,100,1,0,3,6,0,7,{margin_l},{margin_r},{badge_margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        events: List[str] = []

        if series_badge:
            badge_clean = series_badge.replace("{", "(").replace("}", ")").strip()
            badge_end = _ass_timestamp(max(3600.0, duration_s * 1000.0 - 150.0))
            events.append(f"Dialogue: 1,0:00:00.00,{badge_end},Badge,,0,0,0,,{badge_clean}")

        def _highlight_impact_word(text_block: str) -> str:
            """Highlight the strongest keyword in Psyche Gold for Shorts retention."""
            if not spec.is_short or is_cjk:
                return text_block
            # Split by \N lines, find longest clean alpha word >= 5 chars
            parts = text_block.split(r"\N")
            best_word = ""
            for p in parts:
                for tok in p.split(" "):
                    alpha = re.sub(r"[^\w]", "", tok)
                    if len(alpha) > len(best_word) and len(alpha) >= 5:
                        best_word = tok
            if not best_word:
                return text_block
            return text_block.replace(best_word, f"{{\\c&H0037AFD4&}}{best_word}{{\\c&H00FFFFFF&}}", 1)

        def _emit_dialogue(start_ms: float, end_ms: float, raw_txt: str) -> None:
            wrapped, scaled_sz = _fit_text_and_scale(raw_txt, base_font_size, safe_width_px, is_cjk)
            if not wrapped:
                return
            styled = _highlight_impact_word(wrapped)
            pop_anim = r"\fscx92\fscy92\t(0,85,\fscx100\fscy100)" if spec.is_short else ""
            sz_tag = f"\\fs{scaled_sz}" if scaled_sz else ""
            prefix = f"{{{pop_anim}{sz_tag}}}" if (pop_anim or sz_tag) else ""
            events.append(
                f"Dialogue: 0,{_ass_timestamp(start_ms)},{_ass_timestamp(end_ms)},Default,,0,0,0,,{prefix}{styled}"
            )

        if words:
            group: List[Dict[str, Any]] = []
            sep = "" if is_cjk else " "
            for w in words:
                group.append(w)
                joined = sep.join(str(x["text"]).strip() for x in group).strip()
                if (
                    len(group) >= max_words_per_line
                    or len(joined) >= max_chars_per_line * 2
                    or str(w["text"]).endswith((".", "!", "?", "。", "！", "？"))
                ):
                    _emit_dialogue(group[0]["start_ms"], group[-1]["end_ms"] + 45.0, joined)
                    group = []
            if group:
                joined = sep.join(str(x["text"]).strip() for x in group).strip()
                last_end = min(group[-1]["end_ms"] + 30.0, max(group[0]["start_ms"] + 180.0, duration_s * 1000.0 - 80.0))
                _emit_dialogue(group[0]["start_ms"], last_end, joined)
        else:
            clean_fb = re.sub(r"\s+", " ", fallback_text).strip()
            max_chunk = max_chars_per_line * 2
            chunks: List[str] = []
            if is_cjk:
                raw_parts = re.split(r"(?<=[。！？.!?,、])\s*", clean_fb)
                for part in raw_parts:
                    part = part.strip()
                    if not part:
                        continue
                    for idx in range(0, len(part), max_chunk):
                        chunks.append(part[idx : idx + max_chunk])
            else:
                cur = ""
                for wd in clean_fb.split(" "):
                    if len(f"{cur} {wd}".strip()) <= max_chunk:
                        cur = f"{cur} {wd}".strip()
                    else:
                        if cur:
                            chunks.append(cur)
                        cur = wd
                if cur:
                    chunks.append(cur)

            total_chars = max(1, sum(len(c) for c in chunks))
            cur_ms = 0.0
            total_ms = max(1000.0, duration_s * 1000.0 - 120.0)
            for c in chunks:
                dur_c = total_ms * (len(c) / total_chars)
                _emit_dialogue(cur_ms, cur_ms + dur_c, c)
                cur_ms += dur_c

        with open(out_ass, "w", encoding="utf-8") as fh:
            fh.write(header + "\n".join(events) + "\n")
