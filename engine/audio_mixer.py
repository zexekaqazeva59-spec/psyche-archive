"""100% copyright-free ambient SFX mixer (STRICTLY ZERO MUSIC / ZERO INSTRUMENTS, -14 LUFS)."""

from __future__ import annotations

import random
import subprocess
from pathlib import Path
from typing import List

from engine.config import CHANNELS, SFX_DIR, logger


class AudioMixer:
    def _find_sfx_files(self, categories: List[str]) -> List[Path]:
        files: List[Path] = []
        for cat in categories:
            cat_dir = SFX_DIR / cat
            if cat_dir.exists():
                files.extend(sorted(cat_dir.glob("*.wav")))
                files.extend(sorted(cat_dir.glob("*.mp3")))
        if not files and SFX_DIR.exists():
            files.extend(sorted(SFX_DIR.rglob("*.wav")))
        return files

    def _synthesize_ambient_fallback(self, duration_s: float, out_wav: Path) -> Path:
        """Generate pure atmospheric brown noise + smooth 8s sub-bass pulse (zero music, FFmpeg 8 safe)."""
        dur = max(10.0, duration_s + 2.0)
        fade_out_st = max(0.5, dur - 2.0)
        pulse_cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=d={dur:.2f}:c=brown:r=44100:a=0.18",
            "-f",
            "lavfi",
            "-i",
            f"sine=f=58:d={dur:.2f}:r=44100",
            "-filter_complex",
            "[0:a]lowpass=f=420,highpass=f=45[n];"
            "[1:a]volume=0.05,tremolo=f=0.125:d=0.92[p];"
            f"[n][p]amix=inputs=2:duration=first,afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_st:.2f}:d=2",
            str(out_wav),
        ]
        try:
            subprocess.run(pulse_cmd, capture_output=True, text=True, check=True)
            return out_wav
        except subprocess.CalledProcessError as exc:
            logger.warning(
                "Sub-bass pulse synth failed (exit %s): %s; falling back to pure brown noise.",
                exc.returncode,
                (exc.stderr or "")[-240:].strip(),
            )
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    f"anoisesrc=d={dur:.2f}:c=brown:r=44100:a=0.18",
                    "-af",
                    f"lowpass=f=420,highpass=f=45,afade=t=in:st=0:d=1.5,afade=t=out:st={fade_out_st:.2f}:d=2",
                    str(out_wav),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            return out_wav

    def mix_voice_and_ambient(
        self,
        voice_path: Path,
        duration_s: float,
        lang: str,
        work_dir: Path,
    ) -> Path:
        ch = CHANNELS[lang]
        prefs = ch.get("sfx_preference", ["space", "rain", "wind"])
        sfx_files = self._find_sfx_files(prefs)

        out_audio = work_dir / f"{lang}_mixed_14lufs.m4a"
        fade_out_start = max(0.5, duration_s - 1.5)

        if sfx_files:
            chosen = random.choice(sfx_files)
            ss_offset = random.randint(0, 12)
            logger.info("[%s] Mixing ambient SFX %s (offset %ds)", lang, chosen.name, ss_offset)
            filter_complex = (
                f"[1:a]aloop=loop=-1:size=2e+09,atrim=0:{duration_s + 1.0:.2f},"
                f"volume=0.11,afade=t=in:st=0:d=1.2,afade=t=out:st={fade_out_start:.2f}:d=1.5[amb];"
                f"[0:a]apad=pad_dur=0.5[vox];"
                f"[vox][amb]amix=inputs=2:duration=first:dropout_transition=2,"
                f"loudnorm=I=-14:TP=-1.5:LRA=11[outa]"
            )
            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(voice_path),
                "-ss",
                str(ss_offset),
                "-i",
                str(chosen),
                "-filter_complex",
                filter_complex,
                "-map",
                "[outa]",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-t",
                f"{duration_s:.2f}",
                str(out_audio),
            ]
        else:
            ambient_wav = work_dir / f"{lang}_ambient_fallback.wav"
            self._synthesize_ambient_fallback(duration_s, ambient_wav)
            logger.info("[%s] Using synthesized pure atmospheric ambient SFX", lang)
            filter_complex = (
                f"[1:a]volume=0.14[amb];"
                f"[0:a]apad=pad_dur=0.5[vox];"
                f"[vox][amb]amix=inputs=2:duration=first:dropout_transition=2,"
                f"loudnorm=I=-14:TP=-1.5:LRA=11[outa]"
            )
            cmd = [
                "ffmpeg",
                "-y",
                "-i",
                str(voice_path),
                "-i",
                str(ambient_wav),
                "-filter_complex",
                filter_complex,
                "-map",
                "[outa]",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-t",
                f"{duration_s:.2f}",
                str(out_audio),
            ]

        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True)
        except subprocess.CalledProcessError as exc:
            logger.error("Audio mix failed (exit %s): %s", exc.returncode, (exc.stderr or "")[-300:].strip())
            raise
        return out_audio
