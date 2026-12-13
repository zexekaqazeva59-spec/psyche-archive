"""Main Psyche Archive multi-language pipeline with recovery, cleanup, and Telegram summary."""

from __future__ import annotations

import argparse
import os
import shutil
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List

import requests

from engine.audio_mixer import AudioMixer
from engine.config import (
    CHANNELS,
    OUTPUT_DIR,
    TEMP_DIR,
    compute_publish_at_utc,
    determine_auto_mode_and_region,
    get_languages_for_region,
    logger,
)
from engine.db import DatabaseManager
from engine.media_fetcher import MediaFetcher
from engine.publisher import Publisher
from engine.script_generator import ScriptGenerator
from engine.thumbnail_generator import ThumbnailGenerator
from engine.video_composer import VideoComposer
from engine.voice_synthesizer import VoiceSynthesizer


def send_telegram_summary(message: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not (token and chat_id):
        logger.info("Telegram credentials not set; skipping notification.")
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={
                "chat_id": chat_id,
                "text": message[:4000],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
    except Exception as exc:
        logger.warning("Telegram notification failed: %s", exc)


def process_language(
    lang: str,
    stagger_idx: int,
    mode: str,
    master_script: Dict[str, Any],
    scene_visuals: List[Path],
    publish_at_utc: datetime,
    script_gen: ScriptGenerator,
    voice_synth: VoiceSynthesizer,
    audio_mixer: AudioMixer,
    video_composer: VideoComposer,
    thumb_gen: ThumbnailGenerator,
    publisher: Publisher,
    db: DatabaseManager,
    run_id: str,
) -> Dict[str, Any]:
    work_dir = TEMP_DIR / run_id / lang
    work_dir.mkdir(parents=True, exist_ok=True)
    result: Dict[str, Any] = {"language": lang, "brand": CHANNELS[lang]["brand_name"], "status": "failed"}

    try:
        localized = script_gen.localize_script(master_script, lang, mode)
        full_narration = " ".join(s.get("narration", "") for s in localized["scenes"]).strip()

        voice_res = voice_synth.synthesize_narration(full_narration, lang, mode, work_dir)
        mixed_audio = audio_mixer.mix_voice_and_ambient(
            voice_res["audio_path"], voice_res["duration_seconds"], lang, work_dir
        )

        out_mp4 = OUTPUT_DIR / f"psyche_{mode}_{lang}_{run_id}.mp4"
        video_composer.compose_video(
            image_paths=scene_visuals,
            audio_path=mixed_audio,
            ass_path=voice_res["ass_path"],
            duration_s=voice_res["duration_seconds"],
            lang=lang,
            mode=mode,
            out_mp4=out_mp4,
        )

        thumb_path = OUTPUT_DIR / f"psyche_{mode}_{lang}_{run_id}_thumb.jpg"
        thumb_gen.generate_thumbnail(
            hook_text=localized.get("thumbnail_hook", localized["title"]),
            visual_prompt=localized["scenes"][0].get("visual_prompt", "dark obsidian silhouette"),
            lang=lang,
            out_path=thumb_path,
            fallback_image=scene_visuals[0] if scene_visuals else None,
        )

        hashtags_str = " ".join(localized.get("hashtags", ["#PsycheArchive", "#DarkPsychology"]))
        full_desc = f"{localized.get('description', '')}\n\n{hashtags_str}".strip()

        yt_res = publisher.publish_youtube(
            lang=lang,
            mode=mode,
            video_path=out_mp4,
            thumbnail_path=thumb_path,
            title=localized["title"],
            description=full_desc,
            tags=localized.get("tags", []),
            publish_at_utc=publish_at_utc,
            stagger_index=stagger_idx,
        )

        fb_res = publisher.publish_facebook(
            lang=lang,
            mode=mode,
            video_path=out_mp4,
            title=localized["title"],
            description=full_desc,
            publish_at_utc=publish_at_utc,
            stagger_index=stagger_idx,
        )

        db.record_video(
            {
                "topic": master_script.get("topic", ""),
                "language": lang,
                "mode": mode,
                "title": localized["title"],
                "description": full_desc,
                "tags": localized.get("tags", []),
                "duration_seconds": voice_res["duration_seconds"],
                "youtube_video_id": yt_res.get("video_id"),
                "youtube_url": yt_res.get("url"),
                "facebook_video_id": fb_res.get("video_id"),
                "facebook_url": fb_res.get("url"),
                "publish_at": publish_at_utc.isoformat(),
                "status": "scheduled",
            }
        )

        result.update(
            {
                "status": "ok",
                "title": localized["title"],
                "duration": round(voice_res["duration_seconds"], 1),
                "youtube": yt_res,
                "facebook": fb_res,
            }
        )
    except Exception as exc:
        logger.exception("[%s] Pipeline error: %s", lang, exc)
        result["error"] = str(exc)
    finally:
        # Cleanup per-language artifacts to protect runner disk space
        shutil.rmtree(work_dir, ignore_errors=True)
        for f in OUTPUT_DIR.glob(f"psyche_{mode}_{lang}_{run_id}*"):
            f.unlink(missing_ok=True)

    return result


def run_pipeline(mode: str = "auto", region: str = "all", forced_topic: str = "") -> None:
    run_id = uuid.uuid4().hex[:8]
    if mode == "auto":
        auto_mode, auto_region = determine_auto_mode_and_region()
        mode = auto_mode
        if region == "all":
            region = auto_region

    languages = get_languages_for_region(region)
    publish_at_utc = compute_publish_at_utc(region, mode)

    logger.info(
        "Starting Psyche Archive run=%s | mode=%s | region=%s | langs=%s | publish_at=%s",
        run_id,
        mode,
        region,
        languages,
        publish_at_utc.isoformat(),
    )

    db = DatabaseManager()
    lock_key = f"psyche_{mode}_{region}_{datetime.now(timezone.utc).strftime('%Y%m%d_%H')}"
    if not db.acquire_lock(lock_key, run_id):
        logger.warning("Another run holds lock %s; exiting cleanly.", lock_key)
        return

    run_temp = TEMP_DIR / run_id
    run_temp.mkdir(parents=True, exist_ok=True)

    try:
        script_gen = ScriptGenerator()
        media_fetcher = MediaFetcher(db)
        voice_synth = VoiceSynthesizer()
        audio_mixer = AudioMixer()
        video_composer = VideoComposer()
        thumb_gen = ThumbnailGenerator(media_fetcher)
        publisher = Publisher()

        forbidden = db.get_used_topics(limit=300)
        topic = forced_topic.strip() or script_gen.pick_unique_topic(mode, forbidden)
        logger.info("Selected unique topic: %s", topic)

        master_script = script_gen.generate_master_script(topic, mode)
        scene_visuals = media_fetcher.fetch_scene_visuals(master_script["scenes"], mode, run_temp)

        results: List[Dict[str, Any]] = []
        max_workers = 2 if mode == "deep_dive" else 3
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {
                pool.submit(
                    process_language,
                    lang,
                    idx,
                    mode,
                    master_script,
                    scene_visuals,
                    publish_at_utc,
                    script_gen,
                    voice_synth,
                    audio_mixer,
                    video_composer,
                    thumb_gen,
                    publisher,
                    db,
                    run_id,
                ): lang
                for idx, lang in enumerate(languages)
            }
            for fut in as_completed(futures):
                results.append(fut.result())

        db.record_used_topic(topic, mode)
        db.log_activity("pipeline", f"Completed {mode} run {run_id}", meta={"topic": topic, "count": len(results)})

        bst_dt = publish_at_utc.astimezone(timezone(timedelta(hours=6)))
        ok_results = [r for r in results if r["status"] == "ok"]
        en_title = next((r.get("title") for r in ok_results if r["language"] == "en"), None) or master_script.get("title", topic)
        avg_dur = round(sum(r.get("duration", 0) for r in ok_results) / max(1, len(ok_results)), 1)
        if avg_dur >= 60:
            dur_display = f"{int(avg_dur // 60)} min {int(avg_dur % 60):02d}s"
        else:
            dur_display = f"{avg_dur}s"

        mode_label = {"short": "SHORTS", "medium": "MEDIUM (8-12m)", "deep_dive": "DEEP-DIVE (30-40m)"}.get(mode, mode.upper())

        lines = [
            f"⏰ <b>PRE-SCHEDULED ({region.upper()} | {mode_label}) READY!</b>",
            f"🎯 Launch: {bst_dt.strftime('%I:%M %p BST')} ({publish_at_utc.strftime('%H:%M UTC')}) [+5m stagger]",
            f"✨ {len(ok_results)} Channels Locked & Subtitled!",
            "",
            f"📌 Title: {en_title}",
            f"⏱️ Duration: {dur_display}",
            f"🏷️ Topic: {topic}",
            "",
        ]
        for r in sorted(results, key=lambda x: x["language"]):
            if r["status"] == "ok":
                yt_link = r["youtube"].get("url") or r["youtube"].get("reason", "-")
                fb_link = r["facebook"].get("url") or r["facebook"].get("reason", "-")
                lines.append(
                    f"🌐 <b>[{r['language'].upper()}]:</b>\n"
                    f"   🔴 YouTube: {yt_link}\n"
                    f"   🔵 Facebook: {fb_link}"
                )
            else:
                lines.append(f"❌ <b>[{r['language'].upper()}]:</b> {r.get('error', 'unknown')}")

        send_telegram_summary("\n".join(lines))
    finally:
        shutil.rmtree(run_temp, ignore_errors=True)
        db.release_lock(lock_key)


def main() -> None:
    parser = argparse.ArgumentParser(description="Psyche Archive Automated Video Factory")
    parser.add_argument("--mode", default=os.getenv("RUN_MODE", "auto"), choices=["auto", "short", "medium", "deep_dive"])
    parser.add_argument("--region", default=os.getenv("RUN_REGION", "all"), choices=["all", "asia", "west"])
    parser.add_argument("--topic", default=os.getenv("FORCE_TOPIC", ""))
    args = parser.parse_args()
    run_pipeline(mode=args.mode, region=args.region, forced_topic=args.topic)


if __name__ == "__main__":
    main()
