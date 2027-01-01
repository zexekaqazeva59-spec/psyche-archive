"""Gemini-powered Dark Psychology script generator with 5-part series, funnel, and uniqueness engine."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types
import requests

from engine.config import CHANNELS, FORMAT_SPECS, logger
from engine.history import HistoryManager, compute_text_similarity, hash_script

SHORT_ANGLES = [
    "paradoxical reverse-psychology counter-move ('agreeing completely until the manipulator panics')",
    "micro-second eye-contact / unblinking gaze or silent pause dominance (0.8s-2s tell)",
    "covert linguistic trap & false-dilemma framing that hijacks free will",
    "everyday social-compliance blind-spot backed by a bold behavioral stat (e.g., 92%)",
    "numbered Part X/5 authority law revealing how predators lose control when mirrored",
    "story-driven psychological cliffhanger exposing an invisible environmental control cue",
]


def clean_no_url_title(title: str, max_len: int = 70) -> str:
    """Strip any URLs from titles and enforce <= max_len characters cleanly."""
    no_url = re.sub(r"https?://\S+|www\.\S+", "", title or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", no_url).strip(" -|:")
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[: max_len - 1].rstrip(" ,;:-") + "…"


class ScriptGenerator:
    def __init__(self) -> None:
        api_key = os.getenv("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is missing in environment.")
        self.client = genai.Client(api_key=api_key)
        self.model_candidates = [
            "gemini-3.5-flash-lite",
            "gemini-3.1-flash-lite",
            "gemini-flash-lite-latest",
            "gemini-3-flash-preview",
            "gemini-3.5-flash",
        ]
        self.disabled_models: set[str] = set()
        self._recent_comments: Dict[str, List[str]] = {}
        self.cf_account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
        self.cf_api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()

    def _normalize_json_dict(self, parsed: Any) -> Dict[str, Any]:
        """Ensure LLM JSON output is always a dict, even if the model returns a JSON array."""
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            dict_items = [x for x in parsed if isinstance(x, dict)]
            if not dict_items:
                return {}
            if any("scene_number" in x or "narration" in x for x in dict_items):
                return {"scenes": dict_items}
            return dict_items[0]
        return {}

    def _call_cloudflare_llm_fallback(self, prompt: str) -> Optional[Dict[str, Any]]:
        if not (self.cf_account_id and self.cf_api_token):
            return None
        try:
            r = requests.post(
                f"https://api.cloudflare.com/client/v4/accounts/{self.cf_account_id}/ai/run/@cf/meta/llama-3.3-70b-instruct-fp8-fast",
                headers={"Authorization": f"Bearer {self.cf_api_token}"},
                json={
                    "messages": [
                        {"role": "system", "content": "Respond ONLY with valid raw JSON matching the user's schema. No markdown."},
                        {"role": "user", "content": prompt},
                    ],
                    "max_tokens": 4096,
                },
                timeout=60,
            )
            if r.status_code != 200:
                return None
            raw = ((r.json().get("result") or {}).get("response") or "").strip()
            if raw.startswith("```"):
                raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.DOTALL)
            return self._normalize_json_dict(json.loads(raw))
        except Exception as exc:
            logger.warning("Cloudflare LLM fallback failed: %s", str(exc)[:120])
            return None

    def _call_json(self, prompt: str, temperature: float = 0.8) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        wave_waits = [15, 30, 60, 90]

        for wave_idx, wave_sleep in enumerate(wave_waits):
            active_models = [m for m in self.model_candidates if m not in self.disabled_models]
            if not active_models:
                active_models = list(self.model_candidates)

            for model_name in active_models:
                try:
                    time.sleep(1.0)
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
                    return self._normalize_json_dict(json.loads(text))
                except Exception as exc:
                    last_err = exc
                    msg = str(exc)
                    if "404" in msg or "NOT_FOUND" in msg:
                        logger.warning("Disabling unavailable Gemini model %s for this run.", model_name)
                        self.disabled_models.add(model_name)
                        continue
                    logger.warning(
                        "Gemini %s failed on wave %d (%s); switching to next model...",
                        model_name,
                        wave_idx + 1,
                        msg[:120],
                    )
                    time.sleep(2.0)

            logger.warning("All Gemini models busy on wave %d/%d; waiting %ds...", wave_idx + 1, len(wave_waits), wave_sleep)
            time.sleep(wave_sleep)

        cf_data = self._call_cloudflare_llm_fallback(prompt)
        if cf_data is not None:
            logger.info("Recovered using Cloudflare Workers AI LLM emergency fallback!")
            return cf_data

        raise RuntimeError(f"Gemini generation failed: {last_err}")

    def pick_unique_topic(
        self,
        mode: str,
        forbidden_topics: List[str],
        history: Optional[HistoryManager] = None,
        lang: str = "en",
        series_context: str = "",
        exclude_topic: str = "",
        angle_hint: str = "",
    ) -> str:
        spec = FORMAT_SPECS[mode]
        forbidden_block = "\n".join(f"- {t}" for t in forbidden_topics[:180]) or "- (none yet)"
        series_hint = f"\nSeries Context: {series_context}" if series_context else ""
        angle_line = f"\nMandatory Fresh Angle: Focus specifically on {angle_hint}." if angle_hint else ""

        last_topic = ""
        for attempt in range(4):
            prompt = f"""
You are the chief creative director for "Psyche Archive", a suspenseful documentary channel about:
Dark Psychology, Subconscious Behavior, Cognitive Biases, Body Language Secrets, and Social Influence.

Generate ONE completely original, high-retention video topic suitable for a {mode} ({spec.min_duration}-{spec.max_duration}s) documentary.{series_hint}{angle_line}
Rules:
1. Must be gripping, curiosity-inducing, and deeply psychological (not generic self-help fluff).
2. Must use fresh wording and a distinct angle from ANY topic in the Forbidden List below.
3. Must work 100% with INANIMATE visuals only (ancient architecture, museum artifacts, antique clockwork gears, cosmic nebulae, labyrinths, mirrors—NO humans, NO faces, NO portraits).

Forbidden List (DO NOT REPEAT OR CLOSELY PARAPHRASE):
{forbidden_block}

Return ONLY valid JSON:
{{"topic": "Your unique topic title in English"}}
"""
            data = self._call_json(prompt, temperature=0.95)
            topic = str(data.get("topic", "")).strip()
            if not topic:
                continue
            last_topic = topic
            if history is not None:
                ok, reason = history.check_uniqueness(
                    lang, topic, topic, "", [], exclude_topic=exclude_topic
                )
                if not ok:
                    logger.warning("[%s] Rejected candidate topic (%s); regenerating...", lang, reason)
                    forbidden_block += f"\n- {topic}"
                    continue
            return topic
        if last_topic:
            logger.warning("[%s] Using best fresh-angle topic candidate after 4 attempts: %s", lang, last_topic)
            return last_topic
        raise ValueError("Failed to generate a unique topic after retries.")

    def _build_dynamic_hashtags_rule(self, used_sets: List[List[str]], lang_name: str) -> str:
        banned_examples = ", ".join(" ".join(s[:4]) for s in used_sets[:8]) or "none"
        return (
            f"Generate 5 fresh, high-volume searchable hashtags 100% in native {lang_name} script/language "
            f"(NEVER English words for non-English channels): 3 tied directly to this exact topic/bias/law "
            f"plus 2 broad psychology/behavior hashtags viewers in that country actually search. "
            f"NEVER copy these recent sets: [{banned_examples}]."
        )

    def _generate_short_script(
        self,
        topic: str,
        lang: str,
        slot_type: str,
        history: HistoryManager,
        long_video_info: Optional[Dict[str, Any]] = None,
        angle_hint: str = "",
    ) -> Dict[str, Any]:
        ch = CHANNELS[lang]
        spec = FORMAT_SPECS["short"]
        part, theme = history.get_series_state(lang)
        next_part = 1 if part >= 5 else part + 1
        badge_fmt = ch.get("series_badge_fmt", "PART {part}/5")
        badge_text = badge_fmt.format(part=part)
        series_title_tag = ch.get("series_title_fmt", "Law #{part:02d} (Part {part}/5)").format(part=part)
        used_tags = history.get_used_hashtag_sets(lang)
        hashtag_rule = self._build_dynamic_hashtags_rule(used_tags, ch["name"])
        hook_code, hook_style = history.get_next_hook_angle(lang)
        recent_titles = " | ".join(history._read()["languages"][lang].get("titles", [])[:5]) or "none"

        if slot_type == "short_3" and long_video_info:
            long_title = long_video_info.get("title", topic)
            long_mode_label = "30-40 minute deep-dive documentary" if long_video_info.get("mode") == "deep_dive" else "8-12 minute psychological case study"
            series_badge = badge_fmt.format(part=part)
            funnel_instructions = f"""
ROLE: This is Daily Short #3 — a HIGH-TENSION CLIFFHANGER TEASER Funnel leading into TODAY'S FULL VIDEO:
Full Video Title: "{long_title}" ({long_mode_label})
Angle for THIS Short: {angle_hint or 'an unexpected hidden defense blind-spot and real-life micro-scenario'}

STRUCTURE:
- CRITICAL UNIQUENESS: DO NOT reuse the full video's title, wording, or phrasing! Approach it from a completely fresh, specific micro-scenario or paradoxical moment.
- First 3 seconds: Shocking psychological pattern-interrupt or bold truth from this specific fresh angle.
- Middle (10-12 fast visual cuts, ~2.5-3.5s per scene): Reveal the disturbing surface clue, escalating suspense.
- Final 3-5 seconds: End on a sharp, unresolved curiosity cliffhanger + comment-trigger question tied to Episode {part}/5, telling the viewer that the full psychological breakdown / defense protocol is waiting in today's full episode ("{long_title}") and teasing Episode {next_part}/5 (NEVER say generic "like and subscribe"!).
- Title MUST be a completely original native {ch['name']} curiosity-gap hook (max 70 chars) distinct from "{long_title}".
"""
        else:
            series_badge = badge_text
            funnel_instructions = f"""
ROLE: This is Episode {part}/5 of a numbered 5-part mini-series ("{theme}") in native {ch['name']}.
SERIES BADGE: "{badge_text}" | SERIES TAG FOR TITLE: "{series_title_tag}"
ANGLE FOR THIS EPISODE: {angle_hint or 'a razor-sharp behavioral psychological tactic'}

STRUCTURE:
- Title MUST natively integrate "{series_title_tag}" (max 75 chars total) with completely original phrasing.
- First 3 seconds (Scene 1): Open IMMEDIATELY with a razor-sharp Pattern Interrupt matching HOOK ANGLE ({hook_code}: {hook_style}). STRICTLY BAN slow intros ("Welcome back", "Today we will talk about", "In this video", "Have you ever wondered").
- Middle (12-16 fast, high-contrast visual scenes, 2.5-3.8s each): Unpack this exact psychological law/reversal/linguistic trap with concrete real-world tension.
- Final 3-5 seconds (Last scene): Deliver a strong episode-matched CTA tied directly to Law #{part:02d} (ask a sharp psychological reflection question for comments + urge viewers to follow/save for Episode {next_part}/5 of "{theme}", teasing the next psychological twist). STRICTLY BAN generic phrases like "like and subscribe", "smash the like button", or "follow for more".
"""

        if lang == "ja":
            length_rule = "STRICTLY 225-265 Japanese characters total across all scenes (~17-21 chars per scene) so voiceover stays 42-55s!"
        elif lang == "ko":
            length_rule = "STRICTLY 235-275 Korean characters (~70-85 words) total across all scenes (~18-22 chars per scene) so voiceover stays 42-55s!"
        else:
            length_rule = "STRICTLY 112-135 spoken words total so voiceover stays 42-55s!"

        prompt = f"""
You are a native {ch['name']} master documentary writer for "{ch['brand_name']}" (Dark Psychology, Subconscious Behavior, Cognitive Biases, Body Language Secrets, Social Influence).
Target Language: {ch['name']} (write 100% natively in {ch['name']}, EXCEPT visual_prompt and pixabay_query which must be in English).

Topic: "{topic}"
Format: Short ({spec.min_duration}-{spec.max_duration} seconds, {length_rule}).
Scene count: 12 to 15 fast-paced scenes (~3.0-4.0s each).

{funnel_instructions}

STRICT RULES:
- HOOK ANGLE ({hook_code}): Use this exact opening/title angle: "{hook_style}". Do NOT repeat verbs, phrasing, or templates from recent titles: [{recent_titles}].
- OPENING FRAME (First 1.5s): Scene 1's visual_prompt & pixabay_query MUST depict ONE clear, high-contrast focal metaphor of "{topic}" (no cluttered multi-object scenes).
- COMPLEMENTARY THUMBNAIL HOOK: "thumbnail_hook" MUST be strictly 2 to 4 bold uppercase words in {ch['name']} that COMPLEMENT the title with a curiosity gap — NEVER copy the title verbatim!
- NATIVE COLLOQUIAL FLOW: Write in natural spoken {ch['name']} idioms that stop native speakers mid-scroll (never stiff textbook translation).
- ORIGINAL PACING & VISUAL VARIETY: Every scene must have a distinct visual_prompt and pixabay_query (never repeat the same scene query back-to-back).
- STRICTLY NO HUMANS / NO PORTRAITS / NO OFF-THEME CLUTTER: visual_prompt and pixabay_query MUST ONLY describe dark moody inanimate environments, ancient architecture, museum artifacts, antique clockwork gears, deep space nebulae, obsidian mirrors, or geometric labyrinths. NEVER mention humans, people, men, women, faces, eyes, hands, cars, vehicles, padlocks, keys, wine, bottles, stained glass, churches, candles, yachts, or bright daylight/colorful scenes.
- {hashtag_rule}
- Title MUST be <= 70 characters in {ch['name']}, Curiosity Gap style, and NEVER contain any URL/link.
- "thumbnail_hook" MUST be strictly 2 to 4 bold uppercase words in {ch['name']}.
- "fb_reel_caption": Write a clean 2-line curiosity hook in {ch['name']} with ZERO URLs or links.
- Write a unique 2-paragraph SEO description in {ch['name']} specific to this exact story (NO timestamps/chapters).
- Each scene's "sfx_mood" must be one of: "space", "rain", "wind", "ocean", "whoosh".

Return ONLY valid JSON:
{{
  "topic": "{topic}",
  "series_badge": "{series_badge}",
  "series_part": {part},
  "title": "Native localized Curiosity Gap title (<=70 chars, no URLs)",
  "thumbnail_hook": "2-4 BOLD WORDS",
  "fb_reel_caption": "Line 1 shocking hook\nLine 2 unresolved curiosity question",
  "description": "Unique 2-paragraph native description...",
  "hashtags": ["#SpecificTag1", "#SpecificTag2", "#SpecificTag3", "#SpecificTag4", "#SpecificTag5"],
  "tags": ["15 native trending SEO search keywords in {ch['name']} ONLY (no English if non-English)"],
  "scenes": [
    {{
      "scene_number": 1,
      "narration": "Cold-open hook narration in {ch['name']}...",
      "visual_prompt": "Dark obsidian corridor with an antique golden astrolabe and shattered mirror, dramatic rim lighting, inanimate architecture",
      "pixabay_query": "antique clockwork gears dark shadow",
      "sfx_mood": "whoosh"
    }}
  ]
}}
"""
        data = self._call_json(prompt, temperature=0.78)
        if not data.get("scenes"):
            raise ValueError(f"Short script for {lang}/{slot_type} returned zero scenes.")
        data["title"] = clean_no_url_title(data.get("title", topic), max_len=70)
        if data.get("fb_reel_caption"):
            data["fb_reel_caption"] = "\n".join(
                re.sub(r"^\s*(?:Line\s*\d+|Hook\s*\d*)\s*:\s*", "", ln, flags=re.IGNORECASE).strip()
                for ln in str(data["fb_reel_caption"]).splitlines()
                if ln.strip()
            )
        data.setdefault("series_badge", series_badge)
        data.setdefault("series_part", part)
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
        mode: str,
    ) -> List[Dict[str, Any]]:
        target_ch_words = scenes_per_chapter * words_per_scene
        mid_chapter = 2 if total_chapters <= 5 else 4
        if chapter_num == 1:
            intro_rule = (
                "COLD-OPEN PATTERN INTERRUPT (First 1.5-3 seconds): ZERO welcome, ZERO 'Today we will talk about', ZERO 'In this video'! "
                "Drop the listener straight into a shocking psychological paradox, unbelievable real fact, or unsettling question."
            )
        elif mode == "deep_dive":
            intro_rule = f"Start Chapter {chapter_num} with a psychological RE-HOOK (an unsettling question or paradox resetting attention at this 4-5 minute milestone) and continue seamlessly without greetings."
        else:
            intro_rule = f"Seamlessly continue into Chapter {chapter_num} with a fresh tension hook."

        if chapter_num == mid_chapter:
            intro_rule += " NATURAL MID-ROLL CTA (~35-40% mark): Naturally weave 1 organic sentence into the middle of this chapter inviting the listener to subscribe/follow the archive to uncover future hidden laws."

        outro_rule = (
            "End with a haunting closing insight, a natural thought-provoking question for viewers to reflect/comment on (no spammy bait), AND a 1-line teaser hinting at the next documentary coming up in the archive."
            if chapter_num == total_chapters
            else "End with an open curiosity cliffhanger pulling the viewer into the next chapter."
        )

        prompt = f"""
You are writing Chapter {chapter_num} of {total_chapters} for a "{mode}" "Psyche Archive" Dark Psychology documentary.
Main Topic: "{topic}"
Chapter Title: "{chapter_title}"
Chapter Focus: {chapter_focus}

CRITICAL LENGTH & RETENTION REQUIREMENTS:
- Write EXACTLY {scenes_per_chapter} scenes (scene_number {start_scene_num} to {start_scene_num + scenes_per_chapter - 1}).
- Each scene's "narration" MUST be {words_per_scene - 10} to {words_per_scene + 15} spoken words (about {target_ch_words} words total for this chapter). Write deeply immersive storytelling psychological analysis, case-study dynamics, and behavioral breakdowns.
- {intro_rule}
- {outro_rule}
- STRICTLY NO HUMANS / NO PORTRAITS in visual_prompt & pixabay_query: ONLY inanimate environments, ancient stone architecture, museum artifacts, antique clockwork gears, obsidian labyrinths, mirrors, chessboards, deep space nebulae—NEVER humans, people, faces, women, men, children, hands, or silhouettes of people.
- Each "sfx_mood" must be one of: "space", "rain", "wind", "ocean", "whoosh".

Return ONLY valid JSON:
{{
  "scenes": [
    {{
      "scene_number": {start_scene_num},
      "narration": "Detailed documentary narration ({words_per_scene} words)...",
      "visual_prompt": "Dark obsidian vaulted hall with golden pendulum and ancient stone archway, inanimate architecture...",
      "pixabay_query": "antique clockwork gears dark stone",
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

    def generate_long_master(self, topic: str, mode: str, history: HistoryManager, lang: str = "en") -> Dict[str, Any]:
        spec = FORMAT_SPECS[mode]
        num_chapters = 4 if mode == "medium" else 10
        scenes_per_ch = 6 if mode == "medium" else 5
        words_per_scene = 72 if mode == "medium" else 108

        style_hint = (
            "an 8-12 minute high-retention psychological case-study video"
            if mode == "medium"
            else "a 30-40 minute mega deep-dive psychological documentary with re-hooks every 4-5 minutes"
        )
        used_tags = history.get_used_hashtag_sets(lang)
        hashtag_rule = self._build_dynamic_hashtags_rule(used_tags, "English")
        hook_code, hook_style = history.get_next_hook_angle(lang)

        outline_prompt = f"""
You are planning {style_hint} for "Psyche Archive" on:
"{topic}"

Create high-CTR curiosity-gap YouTube/Facebook metadata AND a {num_chapters}-chapter documentary outline.
Each chapter must explore a distinct psychological mechanism, hidden behavioral tell, cognitive bias, or covert influence pattern.
- HOOK ANGLE ({hook_code}): Frame the title & opening using "{hook_style}".
- "title": High-CTR curiosity-gap title (STRICTLY <= 70 chars, NEVER include any URLs)
- "thumbnail_hook": strictly 2-4 high-contrast uppercase words complementing (NOT copying) the title with an irresistible curiosity gap
- "description": 2 engaging SEO paragraphs (STRICTLY NO Video Chapters, NO timestamps like 00:00)
- {hashtag_rule}

Return ONLY valid JSON:
{{
  "topic": "{topic}",
  "title": "High-CTR curiosity-gap title...",
  "thumbnail_hook": "2-4 BOLD WORDS",
  "description": "Engaging 2-paragraph SEO description with chapter curiosity hooks",
  "hashtags": ["#Tag1", "#Tag2", "#Tag3", "#Tag4", "#Tag5"],
  "tags": ["dark psychology", "human behavior", "subconscious mind", "cognitive bias", "social influence"],
  "chapters": [
    {{"title": "Chapter 1 title", "focus": "Deep focus description..."}}
  ]
}}
"""
        meta = self._call_json(outline_prompt, temperature=0.75)
        chapters = meta.get("chapters") or []
        while len(chapters) < num_chapters:
            idx = len(chapters) + 1
            chapters.append({"title": f"Hidden Layer {idx}", "focus": f"Deep behavioral dynamics of {topic} (Part {idx})."})
        chapters = chapters[:num_chapters]

        all_scenes: List[Dict[str, Any]] = []
        for idx, ch_item in enumerate(chapters, start=1):
            logger.info("[%s] Generating chapter %d/%d: %s", mode, idx, num_chapters, ch_item.get("title"))
            ch_scenes = self._generate_chapter_scenes(
                topic=topic,
                chapter_num=idx,
                total_chapters=num_chapters,
                chapter_title=str(ch_item.get("title", f"Part {idx}")),
                chapter_focus=str(ch_item.get("focus", topic)),
                scenes_per_chapter=scenes_per_ch,
                words_per_scene=words_per_scene,
                start_scene_num=len(all_scenes) + 1,
                mode=mode,
            )
            all_scenes.extend(ch_scenes)

        extra_idx = 0
        while sum(len(s.get("narration", "").split()) for s in all_scenes) < int(spec.target_words_min * 0.92) and extra_idx < 4:
            extra_idx += 1
            logger.info("[%s] Expanding script (word count below %d)...", mode, spec.target_words_min)
            extra_scenes = self._generate_chapter_scenes(
                topic=topic,
                chapter_num=num_chapters + extra_idx,
                total_chapters=num_chapters + extra_idx,
                chapter_title=f"Deep Behavioral Case Study {extra_idx}",
                chapter_focus=f"Advanced psychological patterns, subtle tells, and defense strategies related to {topic}.",
                scenes_per_chapter=scenes_per_ch,
                words_per_scene=words_per_scene,
                start_scene_num=len(all_scenes) + 1,
                mode=mode,
            )
            all_scenes.extend(extra_scenes)

        return {
            "topic": topic,
            "title": clean_no_url_title(meta.get("title", topic), max_len=70),
            "thumbnail_hook": meta.get("thumbnail_hook", "THE HIDDEN TRUTH"),
            "description": meta.get("description", topic),
            "hashtags": meta.get("hashtags", ["#DarkPsychology", "#SubconsciousMind", "#BehavioralAnalysis"]),
            "tags": meta.get("tags", ["dark psychology", "human behavior", "subconscious mind"]),
            "scenes": all_scenes,
        }

    def localize_long_script(
        self,
        master: Dict[str, Any],
        lang: str,
        mode: str,
        history: HistoryManager,
    ) -> Dict[str, Any]:
        if lang == "en":
            return master

        ch = CHANNELS[lang]
        used_tags = history.get_used_hashtag_sets(lang)
        hashtag_rule = self._build_dynamic_hashtags_rule(used_tags, ch["name"])
        hook_code, hook_style = history.get_next_hook_angle(lang)
        recent_titles = " | ".join(history._read()["languages"][lang].get("titles", [])[:5]) or "none"

        meta_prompt = f"""
Localize the following YouTube/Facebook documentary metadata into natural, high-CTR, native {ch['name']} for "{ch['brand_name']}":
- title (STRICTLY <= 70 chars, curiosity-gap hook, NEVER include URLs)
- thumbnail_hook (strictly 2-4 punchy uppercase words in natural {ch['name']} that complement — NEVER copy — the title)
- description (2 unique engaging paragraphs in {ch['name']}; STRICTLY NO timestamps or video chapters)
- hashtags ({hashtag_rule})
- tags (array of 15 trending local SEO search keywords strictly in native {ch['name']} script/language — NO English words so local algorithms boost reach)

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
Adapt every single scene below into natural, spoken, gripping native {ch['name']} (avoid stiff literal translation; use punchy native phrasing for hooks).
CRITICAL RULE: Preserve 100% of the depth, pattern-interrupt hooks, detail, and speaking length of EVERY scene—DO NOT summarize or shorten!

Scenes to adapt:
{json.dumps(batch_payload, ensure_ascii=False)}

Return ONLY valid JSON:
{{"scenes": [{{"scene_number": 1, "narration": "Full native adaptation..."}}]}}
"""
            loc_batch = self._call_json(batch_prompt, temperature=0.6)
            scenes_list = loc_batch if isinstance(loc_batch, list) else (loc_batch.get("scenes", []) if isinstance(loc_batch, dict) else [])
            by_num = {
                int(s["scene_number"]): s["narration"]
                for s in scenes_list
                if isinstance(s, dict) and "scene_number" in s and "narration" in s
            }
            for orig in batch:
                copied = dict(orig)
                copied["narration"] = by_num.get(int(orig["scene_number"]), orig["narration"])
                localized_scenes.append(copied)

        return {
            "topic": master.get("topic", ""),
            "title": clean_no_url_title(loc_meta.get("title", master["title"]), max_len=70),
            "thumbnail_hook": loc_meta.get("thumbnail_hook", master["thumbnail_hook"]),
            "description": loc_meta.get("description", master["description"]),
            "hashtags": loc_meta.get("hashtags", master["hashtags"]),
            "tags": loc_meta.get("tags", master["tags"]),
            "scenes": localized_scenes,
        }

    def generate_first_comment(
        self,
        lang: str,
        topic: str,
        title: str,
        platform: str,
        playlist_url: str = "",
    ) -> str:
        """Generate a natural, curiosity-sparking native first comment without external cross-platform links."""
        ch = CHANNELS[lang]
        recent = self._recent_comments.setdefault(lang, [])
        avoid_block = (
            f"\nDO NOT repeat or closely imitate these recent comments: {json.dumps(recent[-4:], ensure_ascii=False)}"
            if recent
            else ""
        )
        if platform == "youtube":
            rule = (
                "Write a 2-sentence natural, thought-provoking first comment in native "
                f"{ch['name']} referencing the exact psychological insight of '{title}' and inviting viewers to share their reflection. "
                "Do NOT include any external links."
            )
        else:
            rule = (
                "Write a 2-sentence natural first comment in native "
                f"{ch['name']} asking viewers a specific question about '{title}' and gently inviting them to follow the page for the next part. "
                "NEVER include YouTube or any external URLs."
            )

        text = ""
        for attempt in range(2):
            try:
                lang_guard = (
                    f"\nCRITICAL: Write 100% in natural {ch['name']}. Do NOT leave any English topic name or English words untranslated; "
                    f"translate and adapt the topic concept naturally into {ch['name']}."
                    if lang != "en"
                    else ""
                )
                extra_guard = "\nUse a completely different opening phrase and question angle from attempt 1." if attempt > 0 else ""
                data = self._call_json(
                    f"""Write a unique, respectful, high-engagement pinned/first comment for "{ch['brand_name']}" in {ch['name']}.
Topic concept (adapt into {ch['name']}): "{topic}"
Localized Title: "{title}"
{rule}{lang_guard}{avoid_block}{extra_guard}
Return ONLY JSON: {{"comment": "Your native comment text"}}""",
                    temperature=0.88 if attempt > 0 else 0.80,
                )
                cand = re.sub(r"https?://\S+", "", str(data.get("comment", ""))).strip()
                if cand and all(compute_text_similarity(cand, prev) < 0.65 for prev in recent[-5:]):
                    text = cand
                    break
                if cand and not text:
                    text = cand
            except Exception:
                pass

        if not text:
            clean_t = clean_no_url_title(title, max_len=55)
            fallbacks = {
                "en": f"What stood out to you most about \"{clean_t}\"? Share your perspective below and stay tuned for the next analysis.",
                "es": f"¿Qué detalle te llamó más la atención sobre \"{clean_t}\"? Comparte tu opinión abajo y síguenos para el próximo análisis.",
                "de": f"Welcher Punkt bei \"{clean_t}\" hat dich am meisten überrascht? Schreib deine Gedanken unten und folge uns für den nächsten Teil.",
                "fr": f"Quel aspect de \"{clean_t}\" vous a le plus marqué ? Partagez votre réflexion ci-dessous et abonnez-vous pour la suite.",
                "pt": f"O que mais chamou sua atenção em \"{clean_t}\"? Conte sua visão nos comentários e siga a página para o próximo capítulo.",
                "ja": f"「{clean_t}」の中で最も印象に残ったポイントは何ですか？ぜひコメントでご意見をお聞かせください。",
                "ko": f"「{clean_t}」에서 가장 인상 깊었던 부분은 무엇인가요? 댓글로 생각을 나누고 다음 편도 기대해 주세요.",
            }
            text = fallbacks.get(lang, fallbacks["en"])

        recent.append(text)
        if len(recent) > 8:
            del recent[0]

        if platform == "youtube" and playlist_url:
            text = f"{text}\n\n{playlist_url}"
        return text.strip()

    def generate_for_language_slot(
        self,
        lang: str,
        slot_type: str,
        mode: str,
        history: HistoryManager,
        forced_topic: str = "",
        long_video_info: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Generate a unique, localized script for one (lang, slot_type) with relaxed similarity & fresh angles."""
        forbidden = history.get_forbidden_topics(lang)
        part, theme = history.get_series_state(lang)
        long_topic = (long_video_info or {}).get("topic", "")
        series_ctx = f"Episode {part}/5 of '{theme}'" if slot_type in ("short_1", "short_2") else ""
        if slot_type == "short_3" and long_video_info:
            series_ctx = (
                f"Teaser funnel leading into today's full documentary '{long_video_info.get('title', '')}' "
                "— pick a fresh, specific behavioral blind-spot or surprising everyday scenario rather than repeating its wording"
            )

        best_unique_script: Optional[Dict[str, Any]] = None
        slot_offset = {"short_1": 0, "short_2": 2, "short_3": 4}.get(slot_type, 1)

        for attempt in range(4):
            angle_hint = SHORT_ANGLES[(slot_offset + attempt) % len(SHORT_ANGLES)] if mode == "short" else ""
            topic = forced_topic.strip() or self.pick_unique_topic(
                "short" if mode == "short" else mode,
                forbidden,
                history=history,
                lang=lang,
                series_context=series_ctx,
                exclude_topic=long_topic if slot_type == "short_3" else "",
                angle_hint=angle_hint,
            )
            if mode == "short":
                script = self._generate_short_script(
                    topic,
                    lang,
                    slot_type,
                    history,
                    long_video_info=long_video_info,
                    angle_hint=angle_hint,
                )
            else:
                master = self.generate_long_master(topic, mode, history, lang=lang)
                script = self.localize_long_script(master, lang, mode, history)

            narration = " ".join(s.get("narration", "") for s in script["scenes"]).strip()
            existing_hashes = set(history._read()["languages"][lang].get("script_hashes", []))
            if hash_script(narration) not in existing_hashes:
                best_unique_script = script

            ok, reason = history.check_uniqueness(
                lang=lang,
                topic=topic,
                title=script.get("title", ""),
                description=script.get("description", ""),
                hashtags=script.get("hashtags", []),
                narration=narration,
                exclude_topic=long_topic if slot_type == "short_3" else "",
            )
            if ok or forced_topic.strip():
                return script
            logger.warning("[%s/%s] Uniqueness check rejected script (%s); retrying attempt %d/4", lang, slot_type, reason, attempt + 1)
            forbidden.append(topic)

        if best_unique_script is not None:
            logger.warning("[%s/%s] Returning fresh-angle script with unique narration hash after 4 similarity checks.", lang, slot_type)
            return best_unique_script

        raise RuntimeError(f"[{lang}] Could not generate a sufficiently unique script after 4 attempts.")
