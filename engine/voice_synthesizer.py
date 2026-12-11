"""Edge-TTS voiceover synthesis with 2400-char chunking, auto-speed calibration, and ASS subtitles."""

from __future__ import annotations

import asyncio
import os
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
                # Hard wrap ultra-long sentence
                for idx in range(0, len(sent), max_chars):
                    chunks.append(sent[idx : idx + max_chars])
                current = ""
    if current:
        chunks.append(current)
    return chunks


def _format_rate(pct: int) -> str:
    pct = max(-18, min(22, pct))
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
    ) -> Dict[str, Any]:
        work_dir.mkdir(parents=True, exist_ok=True)
        ch = CHANNELS[lang]
        spec = FORMAT_SPECS[mode]
        chunks = _split_text_sentence_safe(full_text, max_chars=2400)
        voice = ch["voice"]
        fallback = ch["voice_fallback"]

        rate_pct = 0
        audio_path, words, duration_s = asyncio.run(
            self._synthesize_all_chunks(
                chunks, voice, fallback, _format_rate(rate_pct), work_dir, f"{lang}_{mode}"
            )
        )

        # Auto-calibrate speed (-18% to +22%) to hit target duration range
        if duration_s > 0:
            if duration_s > spec.max_duration:
                needed_pct = int(round(((duration_s / spec.max_duration) - 1.0) * 100.0)) + 2
                rate_pct = min(22, max(4, needed_pct))
                logger.info(
                    "[%s] Voiceover %.1fs > max %ds. Recalibrating rate to %s",
                    lang,
                    duration_s,
                    spec.max_duration,
                    _format_rate(rate_pct),
                )
                audio_path, words, duration_s = asyncio.run(
                    self._synthesize_all_chunks(
                        chunks, voice, fallback, _format_rate(rate_pct), work_dir, f"{lang}_{mode}_cal"
                    )
                )
            elif duration_s < spec.min_duration:
                needed_pct = -int(round((1.0 - (duration_s / spec.min_duration)) * 100.0)) - 2
                rate_pct = max(-18, min(-4, needed_pct))
                logger.info(
                    "[%s] Voiceover %.1fs < min %ds. Recalibrating rate to %s",
                    lang,
                    duration_s,
                    spec.min_duration,
                    _format_rate(rate_pct),
                )
                audio_path, words, duration_s = asyncio.run(
                    self._synthesize_all_chunks(
                        chunks, voice, fallback, _format_rate(rate_pct), work_dir, f"{lang}_{mode}_cal"
                    )
                )

        ass_path = work_dir / f"{lang}_{mode}.ass"
        self.build_ass_subtitles(words, full_text, duration_s, lang, mode, ass_path)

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
    ) -> None:
        spec = FORMAT_SPECS[mode]
        font_info = resolve_font_for_language(lang, weight="bold")
        font_name = font_info["font_name"]

        font_size = (52 if lang in ("ja", "ko") else 60) if spec.is_short else (46 if lang in ("ja", "ko") else 50)
        margin_v = 480 if spec.is_short else 72
        margin_l = 90 if spec.is_short else 60
        margin_r = 160 if spec.is_short else 60
        max_chars_per_line = (12 if lang in ("ja", "ko") else 20) if spec.is_short else (26 if lang in ("ja", "ko") else 46)
        max_words_per_line = 2 if (spec.is_short and lang not in ("ja", "ko")) else (3 if lang not in ("ja", "ko") else 1)

        header = f"""[Script Info]
Title: Psyche Archive Subtitles
ScriptType: v4.00+
PlayResX: {spec.width}
PlayResY: {spec.height}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},{font_size},&H00FFFFFF,&H0037AFD4,&H0007080B,&HAA07080B,-1,0,0,0,100,100,0,0,1,5,2,2,{margin_l},{margin_r},{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
        def _wrap_ass(txt: str) -> str:
            txt = txt.replace("\n", " ").replace("{", "(").replace("}", ")").strip()
            if len(txt) <= max_chars_per_line:
                return txt
            if lang in ("ja", "ko"):
                parts = [txt[i : i + max_chars_per_line] for i in range(0, len(txt), max_chars_per_line)]
                return r"\N".join(parts[:2])
            words_list = txt.split(" ")
            l1, l2 = [], []
            for wd in words_list:
                if len(" ".join(l1 + [wd])) <= max_chars_per_line:
                    l1.append(wd)
                else:
                    l2.append(wd)
            return (" ".join(l1) + (r"\N" + " ".join(l2) if l2 else "")).strip()

        events: List[str] = []
        if words:
            group: List[Dict[str, Any]] = []
            sep = "" if lang in ("ja", "ko") else " "
            for w in words:
                group.append(w)
                joined = sep.join(str(x["text"]).strip() for x in group).strip()
                if (
                    len(group) >= max_words_per_line
                    or len(joined) >= max_chars_per_line * 2
                    or str(w["text"]).endswith((".", "!", "?", "。", "！", "？"))
                ):
                    start = _ass_timestamp(group[0]["start_ms"])
                    end = _ass_timestamp(group[-1]["end_ms"] + 60.0)
                    line = _wrap_ass(joined)
                    if line:
                        events.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{line}")
                    group = []
            if group:
                start = _ass_timestamp(group[0]["start_ms"])
                end = _ass_timestamp(group[-1]["end_ms"] + 80.0)
                line = _wrap_ass(sep.join(str(x["text"]).strip() for x in group).strip())
                if line:
                    events.append(f"Dialogue: 0,{start},{end},Default,,0,0,0,,{line}")
        else:
            # Fallback when WordBoundary is absent: split into short punchy phrases proportional to length
            clean_fb = re.sub(r"\s+", " ", fallback_text).strip()
            max_chunk = max_chars_per_line * 2
            chunks: List[str] = []
            if lang in ("ja", "ko"):
                # Split on punctuation first, then fixed CJK character chunks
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
            total_ms = max(1000.0, duration_s * 1000.0)
            for c in chunks:
                dur_c = total_ms * (len(c) / total_chars)
                wrapped = _wrap_ass(c)
                if wrapped:
                    events.append(
                        f"Dialogue: 0,{_ass_timestamp(cur_ms)},{_ass_timestamp(cur_ms + dur_c)},Default,,0,0,0,,{wrapped}"
                    )
                cur_ms += dur_c

        with open(out_ass, "w", encoding="utf-8") as fh:
            fh.write(header + "\n".join(events) + "\n")
