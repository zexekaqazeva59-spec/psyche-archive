"""Main Psyche Archive pipeline: country prime-time slots, 6h early pre-render, uniqueness & funnel engine."""

from __future__ import annotations

import argparse
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import requests

from engine.audio_mixer import AudioMixer
from engine.config import (
    BDT_TZ,
    CHANNELS,
    OUTPUT_DIR,
    TEMP_DIR,
    compute_exact_publish_utc,
    compute_publish_at_utc,
    determine_auto_mode_and_region,
    get_alternating_long_mode,
    get_languages_for_region,
    logger,
    resolve_cron_tasks,
)
from engine.db import DatabaseManager
from engine.history import HistoryManager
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


def _format_duration_display(seconds: float) -> str:
    if seconds >= 60:
        return f"{int(seconds // 60)} min {int(seconds % 60):02d}s"
    return f"{round(seconds, 1)}s"


def process_language_slot(
    lang: str,
    slot_type: str,
    mode: str,
    publish_at_utc: datetime,
    stagger_idx: int,
    forced_topic: str,
    script_gen: ScriptGenerator,
    media_fetcher: MediaFetcher,
    voice_synth: VoiceSynthesizer,
    audio_mixer: AudioMixer,
    video_composer: VideoComposer,
    thumb_gen: ThumbnailGenerator,
    publisher: Publisher,
    db: DatabaseManager,
    history: HistoryManager,
    run_id: str,
) -> Dict[str, Any]:
    work_dir = TEMP_DIR / run_id / f"{lang}_{slot_type}"
    work_dir.mkdir(parents=True, exist_ok=True)
    result: Dict[str, Any] = {
        "language": lang,
        "slot_type": slot_type,
        "mode": mode,
        "brand": CHANNELS[lang]["brand_name"],
        "status": "failed",
    }

    try:
        bdt_date = publish_at_utc.astimezone(BDT_TZ).strftime("%Y-%m-%d")
        long_info = history.get_todays_long_video(lang, bdt_date) if slot_type == "short_3" else None

        localized = script_gen.generate_for_language_slot(
            lang=lang,
            slot_type=slot_type,
            mode=mode,
            history=history,
            forced_topic=forced_topic,
            long_video_info=long_info,
        )
        topic = localized.get("topic", forced_topic or localized["title"])
        full_narration = " ".join(s.get("narration", "") for s in localized["scenes"]).strip()

        scene_visuals = media_fetcher.fetch_scene_visuals(localized["scenes"], mode, work_dir)
        series_badge = localized.get("series_badge", "") if mode == "short" else ""

        voice_res = voice_synth.synthesize_narration(
            full_narration, lang, mode, work_dir, series_badge=series_badge
        )
        mixed_audio = audio_mixer.mix_voice_and_ambient(
            voice_res["audio_path"], voice_res["duration_seconds"], lang, work_dir
        )

        out_mp4 = OUTPUT_DIR / f"psyche_{mode}_{lang}_{slot_type}_{run_id}.mp4"
        video_composer.compose_video(
            image_paths=scene_visuals,
            audio_path=mixed_audio,
            ass_path=voice_res["ass_path"],
            duration_s=voice_res["duration_seconds"],
            lang=lang,
            mode=mode,
            out_mp4=out_mp4,
        )

        thumb_path = OUTPUT_DIR / f"psyche_{mode}_{lang}_{slot_type}_{run_id}_thumb.jpg"
        thumb_gen.generate_thumbnail(
            hook_text=localized.get("thumbnail_hook", localized["title"]),
            visual_prompt=localized["scenes"][0].get("visual_prompt", "dark obsidian silhouette"),
            lang=lang,
            out_path=thumb_path,
            fallback_image=scene_visuals[0] if scene_visuals else None,
            mode=mode,
        )

        hashtags_list = localized.get("hashtags", [])
        hashtags_str = " ".join(hashtags_list)
        base_desc = f"{localized.get('description', '')}\n\n{hashtags_str}".strip()

        # Short #3 Funnel: prepend today's Long Video CTA link at top of YT description & FB caption
        yt_desc = base_desc
        fb_desc = base_desc
        if slot_type == "short_3" and long_info:
            prefix = CHANNELS[lang].get("funnel_cta_prefix", "Watch the full breakdown:")
            if long_info.get("youtube_url"):
                yt_desc = f"{prefix} {long_info['youtube_url']}\n\n{base_desc}"
            if long_info.get("facebook_url"):
                fb_desc = f"{prefix} {long_info['facebook_url']}\n\n{base_desc}"
            elif long_info.get("youtube_url"):
                fb_desc = f"{prefix} {long_info['youtube_url']}\n\n{base_desc}"

        yt_res = publisher.publish_youtube(
            lang=lang,
            mode=mode,
            video_path=out_mp4,
            thumbnail_path=thumb_path,
            title=localized["title"],
            description=yt_desc,
            tags=localized.get("tags", []),
            publish_at_utc=publish_at_utc,
            stagger_index=stagger_idx,
        )

        fb_res = publisher.publish_facebook(
            lang=lang,
            mode=mode,
            video_path=out_mp4,
            title=localized["title"],
            description=fb_desc,
            publish_at_utc=publish_at_utc,
            stagger_index=stagger_idx,
        )

        history.record_entry(
            lang=lang,
            slot_type=slot_type,
            mode=mode,
            topic=topic,
            title=localized["title"],
            description=base_desc,
            hashtags=hashtags_list,
            narration=full_narration,
            youtube_res=yt_res,
            facebook_res=fb_res,
            publish_utc=publish_at_utc,
            advance_series=(slot_type in ("short_1", "short_2")),
        )

        db.record_used_topic(topic, mode)
        db.record_video(
            {
                "topic": topic,
                "language": lang,
                "mode": mode,
                "title": localized["title"],
                "description": yt_desc,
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
                "topic": topic,
                "title": localized["title"],
                "duration": round(voice_res["duration_seconds"], 1),
                "publish_utc": publish_at_utc,
                "youtube": yt_res,
                "facebook": fb_res,
                "long_link": (long_info or {}).get("youtube_url") if slot_type == "short_3" else None,
            }
        )
    except Exception as exc:
        logger.exception("[%s/%s] Pipeline error: %s", lang, slot_type, exc)
        result["error"] = str(exc)
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
        for f in OUTPUT_DIR.glob(f"psyche_{mode}_{lang}_{slot_type}_{run_id}*"):
            f.unlink(missing_ok=True)

    return result


def _build_task_list(
    cron_expr: str,
    kind: str,
    lang_arg: str,
    slot_arg: str,
    mode_arg: str,
    region_arg: str,
) -> List[Tuple[str, str, str, datetime]]:
    """Return list of (lang, slot_type, mode, publish_utc)."""
    now = datetime.now(timezone.utc)
    tasks: List[Tuple[str, str, str, datetime]] = []

    if cron_expr:
        matched = resolve_cron_tasks(cron_expr, pipeline_kind=kind)
        for lang, slot_type in matched:
            if lang_arg != "all" and lang != lang_arg:
                continue
            pub_utc = compute_exact_publish_utc(lang, slot_type, now)
            resolved_mode = get_alternating_long_mode(pub_utc) if slot_type == "long" else "short"
            tasks.append((lang, slot_type, resolved_mode, pub_utc))
        if tasks:
            return tasks

    # Manual workflow_dispatch / CLI fallback
    target_langs = [lang_arg] if lang_arg != "all" and lang_arg in CHANNELS else get_languages_for_region(region_arg)
    for lang in target_langs:
        slot = slot_arg
        if slot == "auto":
            slot = "long" if kind == "long" or mode_arg in ("medium", "deep_dive") else "short_1"
        pub_utc = compute_exact_publish_utc(lang, slot, now) if slot in ("short_1", "short_2", "short_3", "long") else compute_publish_at_utc(region_arg, mode_arg, now)
        if mode_arg == "auto":
            if slot == "long":
                resolved_mode = get_alternating_long_mode(pub_utc)
            elif slot.startswith("short_"):
                resolved_mode = "short"
            else:
                resolved_mode, _ = determine_auto_mode_and_region(now)
        else:
            resolved_mode = mode_arg
        tasks.append((lang, slot, resolved_mode, pub_utc))
    return tasks


def run_pipeline(
    cron_expr: str = "",
    kind: str = "all",
    lang_arg: str = "all",
    slot_arg: str = "auto",
    mode_arg: str = "auto",
    region_arg: str = "all",
    forced_topic: str = "",
) -> None:
    run_id = uuid.uuid4().hex[:8]
    tasks = _build_task_list(cron_expr, kind, lang_arg, slot_arg, mode_arg, region_arg)
    if not tasks:
        logger.warning("No matching schedule tasks found for cron='%s' kind='%s'.", cron_expr, kind)
        return

    db = DatabaseManager()
    history = HistoryManager()
    script_gen = ScriptGenerator()
    media_fetcher = MediaFetcher(db)
    voice_synth = VoiceSynthesizer()
    audio_mixer = AudioMixer()
    video_composer = VideoComposer()
    thumb_gen = ThumbnailGenerator(media_fetcher)
    publisher = Publisher()

    results: List[Dict[str, Any]] = []
    for idx, (lang, slot_type, mode, pub_utc) in enumerate(tasks):
        lock_key = f"psyche_{lang}_{slot_type}_{pub_utc.strftime('%Y%m%d_%H%M')}"
        if not db.acquire_lock(lock_key, run_id, ttl_minutes=240):
            logger.warning("Lock already held for %s; skipping.", lock_key)
            continue
        try:
            logger.info(
                "Running slot=%s | lang=%s | mode=%s | publish_utc=%s",
                slot_type,
                lang,
                mode,
                pub_utc.isoformat(),
            )
            res = process_language_slot(
                lang=lang,
                slot_type=slot_type,
                mode=mode,
                publish_at_utc=pub_utc,
                stagger_idx=idx,
                forced_topic=forced_topic,
                script_gen=script_gen,
                media_fetcher=media_fetcher,
                voice_synth=voice_synth,
                audio_mixer=audio_mixer,
                video_composer=video_composer,
                thumb_gen=thumb_gen,
                publisher=publisher,
                db=db,
                history=history,
                run_id=run_id,
            )
            results.append(res)
        finally:
            db.release_lock(lock_key)

    if not results:
        return

    # Build Horizon-matched Telegram notification (NO pin alerts)
    lines: List[str] = []
    ok_results = [r for r in results if r["status"] == "ok"]
    if ok_results:
        first = ok_results[0]
        pub_utc = first["publish_utc"]
        bst_dt = pub_utc.astimezone(BDT_TZ)
        mode_label = {
            "short": "SHORT",
            "medium": "MEDIUM 8-12m",
            "deep_dive": "DEEP-DIVE 30-40m",
        }.get(first["mode"], first["mode"].upper())
        scope_label = first["slot_type"].upper() if len(ok_results) == 1 else f"ALL | {mode_label}"

        lines.extend(
            [
                f"⏰ <b>PRE-SCHEDULED ({scope_label}) READY!</b>",
                f"🎯 Launch: {bst_dt.strftime('%I:%M %p BST')} ({pub_utc.strftime('%H:%M UTC')})",
                f"✨ {len(ok_results)} Channel{'s' if len(ok_results) > 1 else ''} Locked & Subtitled!",
                "",
                f"📌 Title: {first['title']}",
                f"⏱️ Duration: {_format_duration_display(first['duration'])}",
                f"🏷️ Topic: {first.get('topic', '-')}",
                "",
            ]
        )

    for r in results:
        if r["status"] == "ok":
            yt_val = r["youtube"].get("url") or r["youtube"].get("reason", "-")
            fb_val = r["facebook"].get("url") or r["facebook"].get("reason", "-")
            lines.append(
                f"🌐 <b>[{r['language'].upper()}]:</b>\n"
                f"   🔴 YouTube: {yt_val}\n"
                f"   🔵 Facebook: {fb_val}"
            )
            if r.get("long_link"):
                lines.append(f"   🔗 Long Video: {r['long_link']}")
            lines.append("")
        else:
            lines.append(f"❌ <b>[{r['language'].upper()} | {r['slot_type'].upper()}]:</b> {r.get('error', 'unknown')}\n")

    send_telegram_summary("\n".join(lines).strip())
    db.log_activity("pipeline", f"Completed {len(results)} tasks in run {run_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Psyche Archive Automated Video Factory")
    parser.add_argument("--cron", default=os.getenv("CRON_SCHEDULE", ""))
    parser.add_argument("--kind", default=os.getenv("PIPELINE_KIND", "all"), choices=["all", "shorts", "long"])
    parser.add_argument("--lang", default=os.getenv("TARGET_LANG", "all"))
    parser.add_argument("--slot", default=os.getenv("TARGET_SLOT", "auto"))
    parser.add_argument("--mode", default=os.getenv("RUN_MODE", "auto"), choices=["auto", "short", "medium", "deep_dive"])
    parser.add_argument("--region", default=os.getenv("RUN_REGION", "all"), choices=["all", "asia", "west"])
    parser.add_argument("--topic", default=os.getenv("FORCE_TOPIC", ""))
    args = parser.parse_args()

    run_pipeline(
        cron_expr=args.cron,
        kind=args.kind,
        lang_arg=args.lang,
        slot_arg=args.slot,
        mode_arg=args.mode,
        region_arg=args.region,
        forced_topic=args.topic,
    )


if __name__ == "__main__":
    main()
