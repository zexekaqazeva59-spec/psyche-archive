"""FFmpeg video composer with 4 Ken Burns motions, ASS subtitles, watermark, and 30fps output."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List

from engine.config import CHANNELS, FORMAT_SPECS, logger, resolve_font_for_language


class VideoComposer:
    def _ken_burns_expr(self, motion_idx: int, frames: int, w: int, h: int) -> str:
        """4 distinct smooth Ken Burns motions to avoid static slides."""
        m = motion_idx % 4
        if m == 0:  # Slow zoom in center
            return f"zoompan=z='min(zoom+0.0008,1.16)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=30"
        if m == 1:  # Slow zoom out
            return f"zoompan=z='if(lte(zoom,1.0),1.15,max(1.001,zoom-0.0008))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=30"
        if m == 2:  # Gentle pan left-to-right
            return f"zoompan=z='1.12':x='(iw-iw/zoom)*on/{max(1, frames)}':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=30"
        # Gentle pan right-to-left
        return f"zoompan=z='1.12':x='(iw-iw/zoom)*(1-on/{max(1, frames)})':y='ih/2-(ih/zoom/2)':d={frames}:s={w}x{h}:fps=30"

    def compose_video(
        self,
        image_paths: List[Path],
        audio_path: Path,
        ass_path: Path,
        duration_s: float,
        lang: str,
        mode: str,
        out_mp4: Path,
    ) -> Path:
        spec = FORMAT_SPECS[mode]
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        work_dir = out_mp4.parent
        clip_dir = work_dir / f"clips_{lang}"
        clip_dir.mkdir(parents=True, exist_ok=True)

        num_scenes = max(1, len(image_paths))
        scene_dur = duration_s / num_scenes
        frames_per_scene = max(30, int(round(scene_dur * spec.fps)))

        # Per-language motion offset so all 7 channels feel subtly distinct
        lang_offset = sum(ord(c) for c in lang) % 4

        clip_files: List[Path] = []
        fade_d = min(0.35, scene_dur * 0.15)
        fade_out_st = max(0.1, scene_dur - fade_d)
        for idx, img in enumerate(image_paths):
            clip_out = clip_dir / f"clip_{idx:03d}.mp4"
            zp = self._ken_burns_expr(idx + lang_offset, frames_per_scene, spec.width, spec.height)
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-loop",
                    "1",
                    "-i",
                    str(img),
                    "-vf",
                    f"scale={spec.width}:{spec.height}:force_original_aspect_ratio=increase,"
                    f"crop={spec.width}:{spec.height},{zp},"
                    f"eq=contrast=1.08:brightness=-0.02:saturation=1.06,"
                    f"vignette=PI/4.5,"
                    f"fade=t=in:st=0:d={fade_d:.2f},fade=t=out:st={fade_out_st:.2f}:d={fade_d:.2f},"
                    f"setsar=1",
                    "-t",
                    f"{scene_dur:.3f}",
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

        # Burn ASS subtitles + subtle watermark + attach -14 LUFS audio
        ass_escaped = ass_path.as_posix().replace(":", r"\:")
        watermark = CHANNELS[lang]["watermark"].replace("'", "")
        font_info = resolve_font_for_language(lang, weight="bold")
        font_file = font_info.get("font_path", "").replace("\\", "/").replace(":", r"\:")
        font_opt = f":fontfile='{font_file}'" if font_file else ""
        wm_y = "130" if spec.is_short else "36"

        vf_chain = (
            f"ass='{ass_escaped}',"
            f"drawtext=text='{watermark}'{font_opt}:fontsize=24:fontcolor=0xD4AF37@0.42:"
            f"x=w-tw-36:y={wm_y}:shadowcolor=0x000000@0.5:shadowx=1:shadowy=1"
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
                vf_chain,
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
            check=True,
        )

        # Cleanup intermediate clips
        for cf in clip_files:
            cf.unlink(missing_ok=True)
        raw_video.unlink(missing_ok=True)
        concat_txt.unlink(missing_ok=True)
        logger.info("[%s] Composed video: %s", lang, out_mp4)
        return out_mp4
