"""Main Psyche Archive pipeline: country prime-time slots, 6h early pre-render, uniqueness & funnel engine."""

from __future__ import annotations

import argparse
import html
import os
import re
import shutil
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Tuple

import requests

from engine.audio_mixer import AudioMixer
from engine.comments_queue import enqueue_comment, process_pending_comments
from engine.config import (
    BDT_TZ,
    CHANNELS,
    ENABLE_YOUTUBE_AUTO_COMMENT,
    OUTPUT_DIR,
    TEMP_DIR,
    build_facebook_caption,
    build_viral_hashtags,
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
from engine.playlists import add_long_video_to_master_playlist, get_cached_playlist_url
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
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={
                "chat_id": chat_id,
                "text": message[:4000],
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
            timeout=15,
        )
        if resp.status_code != 200:
            logger.warning("Telegram HTML send HTTP %s (%s); retrying plain text.", resp.status_code, resp.text[:120])
            plain = re.sub(r"</?(?:b|i|code|pre|a)[^>]*>", "", message)[:4000]
            requests.post(
                url,
                json={
                    "chat_id": chat_id,
                    "text": plain,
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
            hook_text=localized.get("thumbnail_hook", ""),
        )

        if not out_mp4.exists() or out_mp4.stat().st_size < 10_240:
            raise RuntimeError(f"Pre-upload validation failed: {out_mp4} missing or empty")

        if mode == "short" and voice_res["duration_seconds"] > 80.0:
            tempo = min(1.5, max(1.02, voice_res["duration_seconds"] / 74.0))
            new_dur = round(voice_res["duration_seconds"] / tempo, 2)
            logger.warning(
                "[%s] Short duration %.1fs > 80s; applying gentle atempo=%.3f -> %.1fs (no hard cut-off)",
                lang,
                voice_res["duration_seconds"],
                tempo,
                new_dur,
            )
            sped_mp4 = work_dir / f"atempo_{lang}_{run_id}.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(out_mp4),
                    "-vf",
                    f"setpts=PTS/{tempo:.6f}",
                    "-af",
                    f"atempo={tempo:.6f}",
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
                    str(sped_mp4),
                ],
                capture_output=True,
                check=True,
            )
            sped_mp4.replace(out_mp4)
            voice_res["duration_seconds"] = new_dur
        elif mode == "short" and voice_res["duration_seconds"] < 40.0:
            pad_s = round(40.5 - voice_res["duration_seconds"], 2)
            logger.warning("[%s] Short duration %.1fs < 40s; padding %.2fs tail to reach 40.5s", lang, voice_res["duration_seconds"], pad_s)
            padded_mp4 = work_dir / f"padded_{lang}_{run_id}.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-i",
                    str(out_mp4),
                    "-vf",
                    f"tpad=stop_mode=clone:stop_duration={pad_s}",
                    "-af",
                    f"apad=pad_dur={pad_s}",
                    "-t",
                    "40.5",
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
                    str(padded_mp4),
                ],
                capture_output=True,
                check=True,
            )
            padded_mp4.replace(out_mp4)
            voice_res["duration_seconds"] = 40.5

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
        yt_hashtags = build_viral_hashtags(hashtags_list, lang, mode, "youtube")
        fb_hashtags = build_viral_hashtags(hashtags_list, lang, mode, "facebook")
        yt_hashtags_str = " ".join(yt_hashtags)
        fb_hashtags_str = " ".join(fb_hashtags)
        raw_desc_text = str(localized.get("description", "")).strip()
        base_desc = f"{raw_desc_text}\n\n{yt_hashtags_str}".strip()

        # YouTube description: prepend today's Long Video URL ONLY for Short #3 (no chapters/timestamps)
        yt_desc = base_desc
        if slot_type == "short_3" and long_info and long_info.get("youtube_url"):
            prefix = CHANNELS[lang].get("funnel_cta_prefix", "Watch the full breakdown:")
            yt_desc = f"{prefix} {long_info['youtube_url']}\n\n{base_desc}"

        # Merge sanitized hashtags (without #) into YouTube Studio keyword tags (up to 25)
        yt_tags: List[str] = list(localized.get("tags", []))
        seen_kw = {t.lower().strip() for t in yt_tags}
        for ht in yt_hashtags:
            kw = ht.lstrip("#").strip()
            if kw and kw.lower() not in seen_kw:
                yt_tags.append(kw)
                seen_kw.add(kw.lower())

        # Facebook caption: strictly 3 parts (1-line clean title, 1 short paragraph, 1 bottom hashtag block)
        fb_clean_title = re.sub(r"#(?!\d+\b)\S+", "", str(localized.get("title") or "")).strip()
        fb_hook = str(localized.get("fb_reel_caption") or "").strip() if mode == "short" else ""
        fb_desc = build_facebook_caption(
            title=fb_clean_title,
            description=raw_desc_text,
            hashtags=fb_hashtags,
            hook_text=fb_hook,
        )

        yt_res = publisher.publish_youtube(
            lang=lang,
            mode=mode,
            video_path=out_mp4,
            thumbnail_path=thumb_path,
            title=localized["title"],
            description=yt_desc,
            tags=yt_tags[:25],
            publish_at_utc=publish_at_utc,
            stagger_index=stagger_idx,
            hashtags=yt_hashtags,
        )

        # Auto Master Playlist + Smart First Comment for YouTube Long Videos (never Shorts)
        if yt_res.get("video_id") and mode in ("medium", "deep_dive"):
            playlist_url = ""
            try:
                playlist_url = add_long_video_to_master_playlist(lang, mode, yt_res["video_id"]) or ""
            except Exception as pl_exc:
                logger.warning("[%s] Playlist hook error (non-blocking): %s", lang, pl_exc)
                playlist_url = get_cached_playlist_url(lang)

            if ENABLE_YOUTUBE_AUTO_COMMENT:
                try:
                    yt_sched_str = yt_res.get("scheduled_utc") or publish_at_utc.isoformat()
                    yt_sched_dt = datetime.fromisoformat(yt_sched_str.replace("Z", "+00:00"))
                    yt_comment = script_gen.generate_first_comment(
                        lang=lang,
                        topic=topic,
                        title=localized["title"],
                        platform="youtube",
                        playlist_url=playlist_url,
                    )
                    enqueue_comment("youtube", lang, yt_res["video_id"], yt_sched_dt, yt_comment)
                except Exception as cm_exc:
                    logger.warning("[%s] YouTube comment enqueue error (non-blocking): %s", lang, cm_exc)

        fb_res = publisher.publish_facebook(
            lang=lang,
            mode=mode,
            video_path=out_mp4,
            title=fb_clean_title,
            description=fb_desc,
            publish_at_utc=publish_at_utc,
            stagger_index=stagger_idx,
            thumbnail_path=thumb_path if mode != "short" else None,
        )

        # Smart First Comment for Facebook Reels AND Long Videos (no external links)
        if fb_res.get("video_id"):
            try:
                fb_sched_str = fb_res.get("scheduled_utc") or publish_at_utc.isoformat()
                fb_sched_dt = datetime.fromisoformat(fb_sched_str.replace("Z", "+00:00"))
                fb_comment = script_gen.generate_first_comment(
                    lang=lang,
                    topic=topic,
                    title=localized["title"],
                    platform="facebook",
                )
                enqueue_comment("facebook", lang, fb_res["video_id"], fb_sched_dt, fb_comment)
            except Exception as fb_cm_exc:
                logger.warning("[%s] Facebook comment enqueue error (non-blocking): %s", lang, fb_cm_exc)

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
    try:
        process_pending_comments()
    except Exception as exc:
        logger.warning("Pre-run comment queue check failed (non-blocking): %s", exc)
    script_gen = ScriptGenerator()
    media_fetcher = MediaFetcher(db)
    voice_synth = VoiceSynthesizer()
    audio_mixer = AudioMixer()
    video_composer = VideoComposer()
    thumb_gen = ThumbnailGenerator(media_fetcher)
    publisher = Publisher()

    results: List[Dict[str, Any]] = []
    for idx, (lang, slot_type, mode, pub_utc) in enumerate(tasks):
        if mode == "short":
            allowed, guard_reason = history.check_short_posting_guard(lang, pub_utc)
            if not allowed:
                logger.warning("Short posting guard blocked %s/%s: %s", lang, slot_type, guard_reason)
                continue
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

    # Clean HTML Telegram batch summary (only Asia/Dhaka আজ/কাল, clickable YT • FB, no foreign TZs or Long link)
    lines: List[str] = []
    ok_results = [r for r in results if r["status"] == "ok"]
    now_bdt_date = datetime.now(BDT_TZ).date()
    if ok_results:
        first = ok_results[0]
        batch_label = {
            "short": f"SHORT #{first['slot_type'].split('_')[-1]}" if "_" in first["slot_type"] else "SHORT",
            "medium": "LONG (8-12m)",
            "deep_dive": "LONG (30-40m)",
        }.get(first["mode"], first["mode"].upper())
        dur_str = _format_duration_display(first["duration"])
        lines.extend(
            [
                f"🧠 <b>Psyche Archive</b> • <b>{batch_label}</b> • ⏱️ {dur_str} • <b>{len(ok_results)}/{len(results)} OK</b>",
                f"🏷️ {html.escape(str(first.get('topic', '-')))}",
                "",
            ]
        )

    for r in results:
        if r["status"] == "ok":
            lang_code = r["language"].upper()
            pub_bdt = r["publish_utc"].astimezone(BDT_TZ)
            day_word = "আজ" if pub_bdt.date() == now_bdt_date else "কাল"
            time_str = pub_bdt.strftime("%I:%M %p").lstrip("0")
            yt_url = r["youtube"].get("url")
            fb_url = r["facebook"].get("url")
            yt_err = r["youtube"].get("reason", "") if not yt_url else ""
            fb_err = r["facebook"].get("reason", "") if not fb_url else ""
            yt_link = f'<a href="{html.escape(yt_url, quote=True)}">YT</a>' if yt_url else f"YT({html.escape(yt_err[:24] or 'skip')})"
            fb_link = f'<a href="{html.escape(fb_url, quote=True)}">FB</a>' if fb_url else f"FB({html.escape(fb_err[:24] or 'skip')})"
            lines.append(f"🌐 <b>{lang_code}</b> — {day_word} {time_str} | {yt_link} • {fb_link}")
        else:
            lines.append(f"❌ <b>{r['language'].upper()}</b> — {html.escape(str(r.get('error', 'unknown'))[:100])}")

    send_telegram_summary("\n".join(lines).strip())
    db.log_activity("pipeline", f"Completed {len(results)} tasks in run {run_id}")
    try:
        process_pending_comments()
    except Exception as exc:
        logger.warning("Post-run comment queue check failed (non-blocking): %s", exc)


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
