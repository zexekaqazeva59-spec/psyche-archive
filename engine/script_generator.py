"""Gemini-powered Dark Psychology script generator with anti-duplicate & native localization."""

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
            for attempt in range(3):
                try:
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=temperature,
                            response_mime_type="application/json",
                        ),
                    )
                    text = (resp.text or "").strip()
                    if text.startswith("```"):
                        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.DOTALL)
                    return json.loads(text)
                except Exception as exc:
                    last_err = exc
                    logger.warning(
                        "Gemini %s attempt %d failed: %s", model_name, attempt + 1, exc
                    )
                    time.sleep(2 ** attempt)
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

    def generate_master_script(self, topic: str, mode: str) -> Dict[str, Any]:
        spec = FORMAT_SPECS[mode]
        prompt = f"""
You are writing for "Psyche Archive", a dark, cinematic, suspenseful documentary channel on Dark Psychology, Human Behavior, Subconscious Mind, Body Language Secrets, Cognitive Biases, and Manipulation Tactics.

Topic: "{topic}"
Format: {mode} ({spec.min_duration}-{spec.max_duration} seconds)
Target total narration word count: {spec.target_words_min} to {spec.target_words_max} words.
Target scene count: {spec.scenes_min} to {spec.scenes_max} scenes.

STRICT VISUAL & STYLE RULES:
- 100% FACELESS: NEVER describe clear human faces, close-up eyes/mouths, real celebrities, or copyrighted movies.
- Use ONLY mysterious dark silhouettes, dramatic shadows, abstract psychological art, obsidian/gold minimalist geometry, chess/mirror/labyrinth/neural metaphors, misty corridors, or moody atmospheric scenes.
- Tone: Suspenseful, calm, authoritative, hypnotic documentary narration. For Shorts, the VERY FIRST sentence (first 2 seconds) MUST be an instant shocking psychological hook or pattern-interrupt question—NO slow greetings or intros. Keep every scene punchy for high retention until the final second.
- Each scene's "sfx_mood" must be one of: "space", "rain", "wind", "ocean", "whoosh".

Return ONLY valid JSON with this exact schema:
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
        scenes = data.get("scenes", [])
        if not scenes:
            raise ValueError("Master script returned zero scenes.")
        return data

    def localize_script(self, master: Dict[str, Any], lang: str, mode: str) -> Dict[str, Any]:
        if lang == "en":
            return master

        ch = CHANNELS[lang]
        spec = FORMAT_SPECS[mode]
        prompt = f"""
You are a native {ch['name']} documentary writer for "{ch['brand_name']}" (Dark Psychology & Human Behavior).
Adapt (do NOT robotically translate) the following English script into natural, gripping, native {ch['name']}.

Requirements:
1. Keep the EXACT same number of scenes ({len(master['scenes'])}) and matching scene_number.
2. Keep the narration pacing suitable for {spec.min_duration}-{spec.max_duration} seconds in {ch['name']}.
3. Localize "title", "thumbnail_hook" (2-4 punchy words in {ch['name']}), "description", "hashtags", and "tags" for {ch['name']} YouTube/Facebook audiences.
4. Keep "visual_prompt", "pixabay_query", and "sfx_mood" in English (unchanged or lightly refined, 100% faceless).

Source JSON:
{json.dumps(master, ensure_ascii=False)}

Return ONLY valid JSON matching the exact same schema.
"""
        localized = self._call_json(prompt, temperature=0.65)
        if not localized.get("scenes"):
            raise ValueError(f"Localization to {lang} returned empty scenes.")
        return localized
