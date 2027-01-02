"""FFmpeg video composer with 0.0s bright opening frames, 4 Ken Burns motions, and 9:16 Reel repurposer."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path
from typing import List

from engine.config import CHANNELS, FORMAT_SPECS, logger, resolve_font_for_language


class VideoComposer:
    def _ken_burns_expr(self, motion_idx: int, frames: int, w: int, h: int, fps: int = 30) -> str:
        """4 distinct smooth Ken Burns motions to avoid static slides."""
        m = motion_idx % 4
        if m == 0:  # Slow zoom in center
            return f"zoompan=z='min(zoom+0.0009,1.16)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={fps}"
        if m == 1:  # Slow zoom out
            return f"zoompan=z='if(lte(zoom,1.0),1.15,max(1.001,zoom-0.0009))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={fps}"
        if m == 2:  # Gentle pan left-to-right
            return f"zoompan=z='1.12':x='(iw-iw/zoom)*on/{max(1, frames)}':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={fps}"
        # Gentle pan right-to-left
        return f"zoompan=z='1.12':x='(iw-iw/zoom)*(1-on/{max(1, frames)})':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps={fps}"

    def compose_video(
        self,
        image_paths: List[Path],
        audio_path: Path,
        ass_path: Path,
        duration_s: float,
        lang: str,
        mode: str,
        out_mp4: Path,
        hook_text: str = "",
    ) -> Path:
        spec = FORMAT_SPECS[mode]
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        work_dir = out_mp4.parent
        clip_dir = work_dir / f"clips_{lang}"
        clip_dir.mkdir(parents=True, exist_ok=True)

        num_scenes = max(1, len(image_paths))
        scene_dur = duration_s / num_scenes
        if spec.is_short:
            sub_splits = max(1, math.ceil(scene_dur / 3.5)) if scene_dur > 3.5 else 1
        else:
            sub_splits = max(1, min(3, math.ceil(scene_dur / 8.0))) if scene_dur > 8.0 else 1
        seg_dur = scene_dur / sub_splits
        frames_per_seg = max(30, int(round(seg_dur * spec.fps)))
        lang_offset = sum(ord(c) for c in lang) % 4

        clip_files: List[Path] = []
        # NO fade-from-black at 0.0s or between scenes so frame 1 is immediately bright and high-contrast
        seg_counter = 0
        for idx, media in enumerate(image_paths):
            for split_idx in range(sub_splits):
                clip_out = clip_dir / f"clip_{seg_counter:03d}.mp4"
                seg_counter += 1
                if media.suffix.lower() == ".mp4":
                    vf_vid = (
                        f"scale={spec.width}:{spec.height}:force_original_aspect_ratio=increase,"
                        f"crop={spec.width}:{spec.height},"
                        f"eq=contrast=1.08:brightness=0.01:saturation=1.10,"
                        f"vignette=PI/5,"
                        f"setsar=1"
                    )
                    if split_idx > 0:
                        vf_vid = (
                            f"scale=iw*1.12:ih*1.12,crop=iw/1.12:ih/1.12:(iw-iw/1.12)/2:(ih-ih/1.12)/2,"
                            + vf_vid
                        )
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-y",
                            "-stream_loop",
                            "-1",
                            "-ss",
                            f"{split_idx * seg_dur:.3f}",
                            "-i",
                            str(media),
                            "-vf",
                            vf_vid,
                            "-t",
                            f"{seg_dur:.3f}",
                            "-r",
                            str(spec.fps),
                            "-an",
                            "-c:v",
                            "libx264",
                            "-preset",
                            "ultrafast",
                            "-pix_fmt",
                            "yuv420p",
                            str(clip_out),
                        ],
                        capture_output=True,
                        check=True,
                    )
                else:
                    zp = self._ken_burns_expr(idx + split_idx + lang_offset, frames_per_seg, spec.width, spec.height, fps=spec.fps)
                    subprocess.run(
                        [
                            "ffmpeg",
                            "-y",
                            "-loop",
                            "1",
                            "-i",
                            str(media),
                            "-vf",
                            f"scale={spec.width}:{spec.height}:force_original_aspect_ratio=increase,"
                            f"crop={spec.width}:{spec.height},{zp},"
                            f"eq=contrast=1.08:brightness=0.01:saturation=1.08,"
                            f"vignette=PI/5,"
                            f"setsar=1",
                            "-t",
                            f"{seg_dur:.3f}",
                            "-r",
                            str(spec.fps),
                            "-c:v",
                            "libx264",
                            "-preset",
                            "ultrafast",
                            "-pix_fmt",
                            "yuv420p",
                            str(clip_out),
                        ],
                        capture_output=True,
                        check=True,
                    )
                clip_files.append(clip_out)

        concat_txt = work_dir / f"concat_{lang}.txt"
        with open(concat_txt, "w", encoding="utf-8") as fh:
            for cf in clip_files:
                fh.write(f"file '{cf.as_posix()}'\n")

        raw_video = work_dir / f"raw_{lang}.mp4"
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
                str(raw_video),
            ],
            capture_output=True,
            check=True,
        )

        ass_escaped = ass_path.as_posix().replace(":", r"\:")
        watermark = CHANNELS[lang]["watermark"].replace("'", "")
        font_info = resolve_font_for_language(lang, weight="bold")
        font_file = font_info.get("font_path", "").replace("\\", "/").replace(":", r"\:")
        font_opt = f":fontfile='{font_file}'" if font_file else ""
        wm_y = "145" if spec.is_short else "36"
        wm_x = "w-tw-48" if spec.is_short else "w-tw-36"

        hook_filter = ""
        clean_hook = "".join(
            ch if ch not in "'\":;%,[]{}()\\" else " "
            for ch in (hook_text or "")
        )
        clean_hook = " ".join(clean_hook.split())[:34]
        if clean_hook:
            hook_fs = 52 if spec.is_short else 58
            hook_y = "270" if spec.is_short else "95"
            hook_filter = (
                f",drawtext=text='{clean_hook}'{font_opt}:fontsize={hook_fs}:fontcolor=0xF4F1EA:"
                f"box=1:boxcolor=0x0B0D12@0.82:boxborderw=18:"
                f"x=(w-text_w)/2:y={hook_y}:enable='between(t,0,3.0)'"
            )

        safe_dur = max(1.0, duration_s)
        hud_x = "48" if spec.is_short else "36"
        hud_y = "102" if spec.is_short else "36"
        hud_timer = (
            f",drawtext=text='REC  %{{pts\\:hms}}'{font_opt}:fontsize=20:fontcolor=0xD4AF37@0.82:"
            f"box=1:boxcolor=0x07080B@0.58:boxborderw=8:"
            f"x={hud_x}:y={hud_y}:enable='lt(mod(t,7.0),3.5)':"
            f"shadowcolor=0x000000@0.7:shadowx=1:shadowy=1"
        )
        base_vf_chain = (
            f"ass='{ass_escaped}',"
            f"drawtext=text='{watermark}'{font_opt}:fontsize=22:fontcolor=0xD4AF37@0.78:"
            f"box=1:boxcolor=0x07080B@0.58:boxborderw=8:"
            f"x={wm_x}:y={wm_y}:shadowcolor=0x000000@0.6:shadowx=1:shadowy=1"
            f"{hook_filter}"
        )

        wave_w, wave_h = (440, 52) if spec.is_short else (360, 42)
        wave_x = "(W-w)/2" if spec.is_short else "W-w-36"
        # Place Shorts waveform cleanly above bottom Reels/Shorts UI (H-445 -> y=1475..1527) and below subtitles (margin_v=560 -> y<=1360)
        wave_y = "H-445" if spec.is_short else "H-88"
        filter_complex = (
            f"color=c=0xD4AF37@0.88:s={spec.width}x6:r={spec.fps}[pbar];"
            f"[1:a]asplit=2[aout][awave];"
            f"[awave]showwaves=s={wave_w}x{wave_h}:mode=cline:colors=0xD4AF37@0.72:rate={spec.fps},format=rgba[wave];"
            f"[0:v]{base_vf_chain}{hud_timer}[vbase];"
            f"[vbase][pbar]overlay=x='-W+W*t/{safe_dur:.3f}':y=0:shortest=1[vbar];"
            f"[vbar][wave]overlay={wave_x}:{wave_y}:shortest=1[vout]"
        )

        render_cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(raw_video),
            "-i",
            str(audio_path),
            "-filter_complex",
            filter_complex,
            "-map",
            "[vout]",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            "-shortest",
            str(out_mp4),
        ]
        try:
            subprocess.run(render_cmd, capture_output=True, text=True, check=True)
        except subprocess.CalledProcessError as exc:
            logger.warning(
                "[%s] HUD filter_complex failed (exit %s): %s; retrying with safe core render.",
                lang,
                exc.returncode,
                (exc.stderr or "")[-260:].strip(),
            )
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(raw_video),
                    "-i",
                    str(audio_path),
                    "-vf",
                    base_vf_chain,
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "21",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "192k",
                    "-movflags",
                    "+faststart",
                    "-shortest",
                    str(out_mp4),
                ],
                capture_output=True,
                text=True,
                check=True,
            )

        for cf in clip_files:
            cf.unlink(missing_ok=True)
        raw_video.unlink(missing_ok=True)
        concat_txt.unlink(missing_ok=True)
        logger.info("[%s] Composed %s (%s): %s", lang, spec.aspect_ratio, mode, out_mp4)
        return out_mp4

    def compose_repurposed_reel(
        self,
        source_16_9_mp4: Path,
        top_hook: str,
        bottom_cta: str,
        lang: str,
        out_9_16_mp4: Path,
        max_duration_s: float = 38.0,
    ) -> Path:
        """Render a dedicated 9:16 Reel from a 16:9 video (blurred bg + centered 16:9 frame + safe-zone text)."""
        out_9_16_mp4.parent.mkdir(parents=True, exist_ok=True)
        font_info = resolve_font_for_language(lang, weight="black")
        font_file = font_info.get("font_path", "").replace("\\", "/").replace(":", r"\:")
        font_opt = f":fontfile='{font_file}'" if font_file else ""
        top_clean = top_hook.replace("'", "").replace(":", " ")[:36]
        bot_clean = bottom_cta.replace("'", "").replace(":", " ")[:40]

        filter_complex = (
            "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=25:5,eq=brightness=-0.22[bg];"
            "[0:v]scale=1080:-2:force_original_aspect_ratio=decrease[fg];"
            f"[bg][fg]overlay=(W-w)/2:(H-h)/2,"
            f"drawtext=text='{top_clean}'{font_opt}:fontsize=48:fontcolor=0xD4AF37:x=(w-text_w)/2:y=260:shadowcolor=0x000000@0.8:shadowx=2:shadowy=2,"
            f"drawtext=text='{bot_clean}'{font_opt}:fontsize=40:fontcolor=0xF4F1EA:x=(w-text_w)/2:y=h-380:shadowcolor=0x000000@0.8:shadowx=2:shadowy=2[v]"
        )

        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-i",
                str(source_16_9_mp4),
                "-t",
                f"{max_duration_s:.2f}",
                "-filter_complex",
                filter_complex,
                "-map",
                "[v]",
                "-map",
                "0:a?",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "21",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                str(out_9_16_mp4),
            ],
            capture_output=True,
            check=True,
        )
        return out_9_16_mp4
