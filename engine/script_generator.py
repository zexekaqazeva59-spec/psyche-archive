"""Gemini-powered Dark Psychology script generator with multi-chapter long-form engine."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from engine.config import CHANNELS, FORMAT_SPECS, logger


class ScriptGenerator:
    def __init__(self) -> None:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is missing in environment.")
        self.client = genai.Client(api_key=api_key)
        self.model_candidates = ["gemini-3.5-flash-lite", "gemini-3.5-flash"]

    def _call_json(self, prompt: str, temperature: float = 0.8) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        for model_name in self.model_candidates:
            for attempt in range(5):
                try:
                    time.sleep(1.2)
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=temperature,
                            response_mime_type="application/json",
                            max_output_tokens=8192,
                        ),
                    )
                    text = (resp.text or "").strip()
                    if text.startswith("```"):
                        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL)
                    return json.loads(text)
                except Exception as exc:
                    last_err = exc
                    msg = str(exc)
                    is_rate_or_busy = any(k in msg for k in ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE"))
                    wait_s = 20 * (attempt + 1) if is_rate_or_busy else (2 ** attempt)
                    logger.warning(
                        "Gemini %s attempt %d failed (%s); sleeping %ds",
                        model_name,
                        attempt + 1,
                        msg[:120],
                        wait_s,
                    )
                    time.sleep(wait_s)
        raise RuntimeError(f"Gemini generation failed: {last_err}")

    def pick_unique_topic(self, mode: str, forbidden_topics: List[str]) -> str:
        spec = FORMAT_SPECS[mode]
        forbidden_block = "\n".join(f"- {t}" for t in forbidden_topics[:150]) or "- (none yet)"
        prompt = f"""
You are the chief creative director for "Psyche Archive", a suspenseful documentary channel about:
Dark Psychology, Human Behavior, Subconscious Mind, Body Language Secrets, Cognitive Biases, and Manipulation Tactics.

Generate ONE completely original, high-retention video topic suitable for a {mode} ({spec.min_duration}-{spec.max_duration}s) documentary.
Rules:
1. Must be gripping, curiosity-inducing, and deeply psychological (not generic self-help fluff).
2. Must NOT overlap with or repeat any topic in the Forbidden List below.
3. Must work 100% faceless (abstract psychology, silhouettes, shadows, behavioral patterns).

Forbidden List (DO NOT USE OR PARAPHRASE):
{forbidden_block}

Return ONLY valid JSON:
{{"topic": "Your unique topic title in English"}}
"""
        data = self._call_json(prompt, temperature=0.9)
        topic = str(data.get("topic", "")).strip()
        if not topic:
            raise ValueError("Gemini returned empty topic.")
        return topic

    def _generate_short_master(self, topic: str) -> Dict[str, Any]:
        spec = FORMAT_SPECS["short"]
        prompt = f"""
You are writing for "Psyche Archive", a dark, cinematic, suspenseful documentary channel on Dark Psychology, Human Behavior, Subconscious Mind, Body Language Secrets, Cognitive Biases, and Manipulation Tactics.

Topic: "{topic}"
Format: short ({spec.min_duration}-{spec.max_duration} seconds)
Target total narration word count: {spec.target_words_min} to {spec.target_words_max} words.
Target scene count: {spec.scenes_min} to {spec.scenes_max} scenes.

STRICT VISUAL & STYLE RULES:
- 100% FACELESS: NEVER describe clear human faces, close-up eyes/mouths, real celebrities, or copyrighted movies.
- Use ONLY mysterious dark silhouettes, dramatic shadows, abstract psychological art, obsidian/gold minimalist geometry, chess/mirror/labyrinth/neural metaphors, misty corridors, or moody atmospheric scenes.
- Tone: Suspenseful, calm, authoritative, hypnotic documentary narration. For Shorts, the VERY FIRST sentence (first 2 seconds) MUST be an instant shocking psychological hook or pattern-interrupt question—NO slow greetings or intros. Keep every scene punchy for high retention until the final second.
- Each scene's "sfx_mood" must be one of: "space", "rain", "wind", "ocean", "whoosh".

Return ONLY valid JSON:
{{
  "topic": "{topic}",
  "title": "High-CTR curiosity title (max 75 chars)",
  "thumbnail_hook": "2-4 bold uppercase words for thumbnail",
  "description": "Engaging 2-paragraph SEO description with call to reflection",
  "hashtags": ["#DarkPsychology", "#PsycheArchive", "#HumanBehavior"],
  "tags": ["dark psychology", "human behavior", "subconscious mind", "cognitive bias"],
  "scenes": [
    {{
      "scene_number": 1,
      "narration": "Spoken narration text for this scene...",
      "visual_prompt": "Dark minimalist cinematic silhouette standing before a towering golden geometric monolith in obsidian fog, dramatic rim lighting, no face visible",
      "pixabay_query": "dark silhouette shadow mist",
      "sfx_mood": "space"
    }}
  ]
}}
"""
        data = self._call_json(prompt, temperature=0.75)
        if not data.get("scenes"):
            raise ValueError("Master short script returned zero scenes.")
        return data

    def _generate_chapter_scenes(
        self,
        topic: str,
        chapter_num: int,
        total_chapters: int,
        chapter_title: str,
        chapter_focus: str,
        scenes_per_chapter: int,
        words_per_scene: int,
        start_scene_num: int,
    ) -> List[Dict[str, Any]]:
        target_ch_words = scenes_per_chapter * words_per_scene
        intro_rule = (
            "Open with an unforgettable, chilling 20-second psychological hook that pulls the listener straight into the hidden truth."
            if chapter_num == 1
            else f"Seamlessly continue from the previous chapter into Chapter {chapter_num} without greeting or restarting."
        )
        outro_rule = (
            "End with a haunting, thought-provoking closing psychological insight."
            if chapter_num == total_chapters
            else "End with an open curiosity bridge pulling the viewer into the next chapter."
        )

        prompt = f"""
You are writing Chapter {chapter_num} of {total_chapters} for a long-form "Psyche Archive" Dark Psychology documentary.
Main Topic: "{topic}"
Chapter Title: "{chapter_title}"
Chapter Focus: {chapter_focus}

CRITICAL LENGTH REQUIREMENT:
- Write EXACTLY {scenes_per_chapter} scenes (scene_number {start_scene_num} to {start_scene_num + scenes_per_chapter - 1}).
- Each scene's "narration" MUST be {words_per_scene - 10} to {words_per_scene + 15} spoken words (about {target_ch_words} words total for this chapter). DO NOT write short 1-sentence summaries—write rich, deeply immersive, storytelling psychological analysis with vivid case-study examples, behavioral breakdowns, and suspenseful pacing.
- {intro_rule}
- {outro_rule}
- 100% FACELESS visual prompts: only silhouettes, shadows, obsidian/gold minimalist geometry, mirrors, chessboards, labyrinths, foggy architecture—NO real human faces.
- Each "sfx_mood" must be one of: "space", "rain", "wind", "ocean", "whoosh".

Return ONLY valid JSON:
{{
  "scenes": [
    {{
      "scene_number": {start_scene_num},
      "narration": "Detailed documentary narration ({words_per_scene} words)...",
      "visual_prompt": "Dark obsidian corridor with a solitary faceless silhouette and golden rim light...",
      "pixabay_query": "dark shadow silhouette mist",
      "sfx_mood": "space"
    }}
  ]
}}
"""
        data = self._call_json(prompt, temperature=0.75)
        scenes = data.get("scenes", [])
        for offset, sc in enumerate(scenes):
            sc["scene_number"] = start_scene_num + offset
        return scenes

    def generate_master_script(self, topic: str, mode: str) -> Dict[str, Any]:
        if mode == "short":
            return self._generate_short_master(topic)

        spec = FORMAT_SPECS[mode]
        num_chapters = 4 if mode == "medium" else 10
        scenes_per_ch = 6 if mode == "medium" else 5
        words_per_scene = 72 if mode == "medium" else 108  # ~1728 words (medium) / ~5400 words (deep_dive)

        outline_prompt = f"""
You are planning a {spec.min_duration // 60}-{spec.max_duration // 60} minute "Psyche Archive" Dark Psychology documentary on:
"{topic}"

Create high-CTR YouTube/Facebook metadata AND a {num_chapters}-chapter documentary outline.
Each chapter must cover a distinct psychological layer, cognitive mechanism, covert manipulation pattern, or real-world behavioral dynamic.

Return ONLY valid JSON:
{{
  "topic": "{topic}",
  "title": "High-CTR curiosity documentary title (max 75 chars)",
  "thumbnail_hook": "2-4 bold uppercase words for thumbnail",
  "description": "Engaging 2-paragraph SEO description with chapter curiosity hooks",
  "hashtags": ["#DarkPsychology", "#PsycheArchive", "#HumanBehavior"],
  "tags": ["dark psychology", "human behavior", "subconscious mind", "cognitive bias", "manipulation tactics"],
  "chapters": [
    {{"title": "Chapter 1 title", "focus": "Deep focus description..."}}
  ]
}}
"""
        meta = self._call_json(outline_prompt, temperature=0.75)
        chapters = meta.get("chapters") or []
        while len(chapters) < num_chapters:
            idx = len(chapters) + 1
            chapters.append({"title": f"Hidden Layer {idx}", "focus": f"Deep behavioral and subconscious dynamics of {topic} (Part {idx})."})
        chapters = chapters[:num_chapters]

        all_scenes: List[Dict[str, Any]] = []
        for idx, ch in enumerate(chapters, start=1):
            logger.info("[%s] Generating chapter %d/%d: %s", mode, idx, num_chapters, ch.get("title"))
            ch_scenes = self._generate_chapter_scenes(
                topic=topic,
                chapter_num=idx,
                total_chapters=num_chapters,
                chapter_title=str(ch.get("title", f"Part {idx}")),
                chapter_focus=str(ch.get("focus", topic)),
                scenes_per_chapter=scenes_per_ch,
                words_per_scene=words_per_scene,
                start_scene_num=len(all_scenes) + 1,
            )
            all_scenes.extend(ch_scenes)

        # Safety expansion loop if LLM still under-generated total words
        extra_idx = 0
        while sum(len(s.get("narration", "").split()) for s in all_scenes) < int(spec.target_words_min * 0.92) and extra_idx < 4:
            extra_idx += 1
            logger.info("[%s] Expanding script (word count below %d)...", mode, spec.target_words_min)
            extra_scenes = self._generate_chapter_scenes(
                topic=topic,
                chapter_num=num_chapters + extra_idx,
                total_chapters=num_chapters + extra_idx,
                chapter_title=f"Deep Behavioral Case Study {extra_idx}",
                chapter_focus=f"Advanced psychological patterns, subtle cues, and defense strategies related to {topic}.",
                scenes_per_chapter=scenes_per_ch,
                words_per_scene=words_per_scene,
                start_scene_num=len(all_scenes) + 1,
            )
            all_scenes.extend(extra_scenes)

        total_words = sum(len(s.get("narration", "").split()) for s in all_scenes)
        logger.info("[%s] Master script ready: %d scenes, %d words", mode, len(all_scenes), total_words)

        return {
            "topic": topic,
            "title": meta.get("title", topic[:75]),
            "thumbnail_hook": meta.get("thumbnail_hook", "THE HIDDEN TRUTH"),
            "description": meta.get("description", topic),
            "hashtags": meta.get("hashtags", ["#DarkPsychology", "#PsycheArchive", "#HumanBehavior"]),
            "tags": meta.get("tags", ["dark psychology", "human behavior", "subconscious mind"]),
            "scenes": all_scenes,
        }

    def localize_script(self, master: Dict[str, Any], lang: str, mode: str) -> Dict[str, Any]:
        if lang == "en":
            return master

        ch = CHANNELS[lang]
        spec = FORMAT_SPECS[mode]
        if mode == "short":
            prompt = f"""
You are a native {ch['name']} documentary writer for "{ch['brand_name']}" (Dark Psychology & Human Behavior).
Adapt (do NOT robotically translate) the following English script into natural, gripping, native {ch['name']}.

Requirements:
1. Keep the EXACT same number of scenes ({len(master['scenes'])}) and matching scene_number.
2. Keep the narration pacing suitable for {spec.min_duration}-{spec.max_duration} seconds in {ch['name']}.
3. Localize "title", "thumbnail_hook" (2-4 punchy words in {ch['name']}), "description", "hashtags", and "tags" for {ch['name']} YouTube/Facebook audiences.
4. Keep "visual_prompt", "pixabay_query", and "sfx_mood" in English.

Source JSON:
{json.dumps(master, ensure_ascii=False)}

Return ONLY valid JSON matching the exact same schema.
"""
            localized = self._call_json(prompt, temperature=0.65)
            if not localized.get("scenes"):
                raise ValueError(f"Localization to {lang} returned empty scenes.")
            return localized

        # Long-form localization: localize metadata once + scenes in batches of 6 so Gemini NEVER truncates
        meta_prompt = f"""
Localize the following YouTube/Facebook documentary metadata into natural, compelling, native {ch['name']} for "{ch['brand_name']}" (Dark Psychology & Human Behavior):
- title (max 75 chars)
- thumbnail_hook (2-4 punchy uppercase words in {ch['name']})
- description (2 engaging paragraphs in {ch['name']})
- hashtags (array of 3-5 hashtags)
- tags (array of 5-8 SEO tags in {ch['name']})

Source metadata:
{json.dumps({k: master[k] for k in ("title", "thumbnail_hook", "description", "hashtags", "tags")}, ensure_ascii=False)}

Return ONLY valid JSON with those 5 keys.
"""
        loc_meta = self._call_json(meta_prompt, temperature=0.65)

        localized_scenes: List[Dict[str, Any]] = []
        src_scenes = master["scenes"]
        batch_size = 6
        for start in range(0, len(src_scenes), batch_size):
            batch = src_scenes[start : start + batch_size]
            batch_payload = [{"scene_number": s["scene_number"], "narration": s["narration"]} for s in batch]
            batch_prompt = f"""
You are a native {ch['name']} documentary narrator for "{ch['brand_name']}".
Adapt every single scene below into rich, gripping, full-length native {ch['name']}.
CRITICAL RULE: Preserve 100% of the depth, detail, and speaking length of EVERY scene—DO NOT summarize, shorten, or skip any sentence!

Scenes to adapt:
{json.dumps(batch_payload, ensure_ascii=False)}

Return ONLY valid JSON:
{{"scenes": [{{"scene_number": 1, "narration": "Full native adaptation..."}}]}}
"""
            loc_batch = self._call_json(batch_prompt, temperature=0.6)
            by_num = {int(s["scene_number"]): s["narration"] for s in loc_batch.get("scenes", []) if "scene_number" in s}
            for orig in batch:
                copied = dict(orig)
                copied["narration"] = by_num.get(int(orig["scene_number"]), orig["narration"])
                localized_scenes.append(copied)

        return {
            "topic": master.get("topic", ""),
            "title": loc_meta.get("title", master["title"]),
            "thumbnail_hook": loc_meta.get("thumbnail_hook", master["thumbnail_hook"]),
            "description": loc_meta.get("description", master["description"]),
            "hashtags": loc_meta.get("hashtags", master["hashtags"]),
            "tags": loc_meta.get("tags", master["tags"]),
            "scenes": localized_scenes,
        }
