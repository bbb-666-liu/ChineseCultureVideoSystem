"""
modules/script/storyboard_generator.py — 结构化分镜生成

流程：文化知识包 → LLM JSON → 校验/归一化 → 失败修复（最多 2 次）
      → 仍失败则模板兜底（标记 needs_review）。
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

import config
from core.models import CultureKnowledge, JobOptions, Shot, Storyboard, StyleBible, Transition
from modules.culture.knowledge_base import CultureKnowledgeBase
from modules.script import prompts, validators
from modules.script.prompts import NEGATIVE_PROMPT_BASE
from utils.api_client import APIClient
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)

_MAX_REPAIR = 2


def parse_json_response(raw: str) -> dict | None:
    """从模型输出中提取 JSON 对象，兼容 Markdown 代码块与前后缀。"""
    if not raw:
        return None
    text = raw.strip().lstrip("﻿")
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    candidate = text[start:end + 1]
    for attempt in (candidate, re.sub(r",\s*([}\]])", r"\1", candidate)):
        try:
            data = json.loads(attempt)
        except ValueError:
            continue
        if isinstance(data, dict):
            # 兼容 {"storyboard": {...}} / {"data": {...}}
            for key in ("storyboard", "data", "result"):
                if isinstance(data.get(key), dict) and "shots" in data[key]:
                    return data[key]
            return data
    return None


class StoryboardGenerator:
    def __init__(self, api_client: APIClient | None = None,
                 knowledge_base: CultureKnowledgeBase | None = None):
        self.api = api_client or APIClient()
        self.kb = knowledge_base or CultureKnowledgeBase()

    # ---------------- 主流程 ----------------
    def generate(self, theme: str, options: JobOptions, job_id: str,
                 knowledge: CultureKnowledge | None = None) -> Storyboard:
        knowledge = knowledge or self.kb.retrieve(theme)
        user_prompt = prompts.build_user_prompt(theme, knowledge, options)

        raw = self.api.chat_json(
            prompts.SYSTEM_PROMPT,
            user_prompt,
            temperature=0.7,
            max_tokens=6000,
        )
        storyboard, errors = self._parse_and_normalize(raw, options, knowledge, job_id, theme)
        logger.info("分镜初稿：%d 镜，%d 个问题", len(storyboard.shots), len(errors))

        current_raw = raw or ""
        best = (storyboard, errors)
        for attempt in range(1, _MAX_REPAIR + 1):
            if not errors:
                break
            logger.warning("分镜校验失败，开始第 %d 次修复：%s", attempt, errors[:5])
            repair_prompt = prompts.build_repair_prompt(
                current_raw, errors, options, knowledge
            )
            repaired_raw = self.api.chat_json(
                prompts.SYSTEM_PROMPT,
                repair_prompt,
                temperature=0.2,
                max_tokens=6000,
            )
            if not repaired_raw:
                continue
            storyboard, errors = self._parse_and_normalize(
                repaired_raw, options, knowledge, job_id, theme
            )
            current_raw = repaired_raw
            if not best[0].shots or len(storyboard.shots) >= len(best[0].shots):
                best = (storyboard, errors)

        storyboard, errors = best
        if not storyboard.shots:
            logger.error("分镜生成与修复均失败，使用模板兜底。")
            storyboard = self._fallback_storyboard(theme, options, knowledge, job_id)
            storyboard.needs_review = True
        elif errors:
            logger.warning("分镜仍存在 %d 个问题，已标记人工复核。", len(errors))
            storyboard.needs_review = True

        storyboard.needs_review = storyboard.needs_review or knowledge.needs_review
        return storyboard

    def _parse_and_normalize(self, raw: str | None, options: JobOptions,
                             knowledge: CultureKnowledge, job_id: str,
                             theme: str) -> tuple[Storyboard, list[str]]:
        data = parse_json_response(raw or "")
        if data is None:
            empty, _ = validators.normalize_storyboard(
                {"shots": []}, options, knowledge, job_id, theme
            )
            return empty, ["JSON 解析失败"]
        return validators.normalize_storyboard(data, options, knowledge, job_id, theme)

    # ---------------- 持久化 ----------------
    @staticmethod
    def save(storyboard: Storyboard, knowledge: CultureKnowledge,
             job_id: str) -> tuple[str, str]:
        job_dir = FileManager.job_dir(job_id)
        knowledge_path = os.path.join(job_dir, "knowledge.json")
        storyboard_path = os.path.join(job_dir, "storyboard.json")
        FileManager.atomic_write_json(knowledge_path, knowledge)
        FileManager.atomic_write_json(storyboard_path, storyboard)
        return knowledge_path, storyboard_path

    @staticmethod
    def load(job_id: str) -> tuple[Storyboard | None, CultureKnowledge | None]:
        job_dir = FileManager.job_dir(job_id, create=False)
        sb_data = FileManager.read_json(os.path.join(job_dir, "storyboard.json"))
        kn_data = FileManager.read_json(os.path.join(job_dir, "knowledge.json"))
        return (
            Storyboard.from_dict(sb_data) if sb_data else None,
            CultureKnowledge.from_dict(kn_data) if kn_data else None,
        )

    # ---------------- 模板兜底 ----------------
    def _fallback_storyboard(self, theme: str, options: JobOptions,
                             knowledge: CultureKnowledge, job_id: str) -> Storyboard:
        count = max(1, options.shot_count)
        style = StyleBible(
            visual_style="cinematic Chinese cultural documentary, ink-wash inspired, restrained and elegant",
            palette="低饱和青绿、朱砂、米白、墨色",
            lighting="柔和自然光与侧逆光，层次分明",
            lens="35mm/50mm 电影镜头，浅景深",
            era=knowledge.era or "中国传统语境",
            texture="真实材质，细腻颗粒，轻微胶片质感",
            negative_prompt=", ".join([NEGATIVE_PROMPT_BASE] + knowledge.forbidden_visuals),
            culture_constraints=list(knowledge.taboos),
            version=config.STYLE_PROMPT_VERSION,
        )

        # 中文优先使用策展事实；其他语言使用内置兜底文案切分
        zh_segments = self._fallback_segments(
            "。".join(f.claim_zh for f in knowledge.key_facts) or
            config.FALLBACK_TEXTS.get("zh", theme),
            count,
        )
        lang_segments: dict[str, list[str]] = {}
        for lang in options.languages:
            text = config.FALLBACK_TEXTS.get(lang) or config.FALLBACK_TEXTS.get("zh", theme)
            lang_segments[lang] = self._fallback_segments(text, count)

        motifs = knowledge.visual_motifs or ["Chinese cultural detail", "traditional craftsmanship"]
        shots: list[Shot] = []
        for i in range(count):
            motif = motifs[i % len(motifs)]
            narration = {
                lang: (zh_segments[i] if lang == "zh" else lang_segments.get(lang, zh_segments)[i])
                for lang in options.languages
            }
            prompt = (
                f"Cinematic medium shot of {motif} in a traditional Chinese setting, "
                f"subtle continuous camera movement, natural light, gentle wind or steam, "
                f"authentic materials, ink-wash inspired color grading, 9:16 vertical, "
                f"no text, no logo, high detail"
            )
            shots.append(Shot(
                index=i + 1,
                duration_s=float(options.shot_seconds),
                narration=narration,
                visual_description=f"{motif} 的动态特写，画面有真实运动与光影变化",
                video_prompt=prompt,
                shot_size="中景",
                camera_move="缓慢推进",
                transition=Transition(type="cut" if i == 0 else config.TRANSITION_DEFAULT,
                                      duration_s=0.0 if i == 0 else config.TRANSITION_DURATION),
                bgm_sfx=knowledge.bgm_mood or "环境氛围",
                keyframe_prompt=prompt,
                reference_usage="text",
                fact_refs=[knowledge.key_facts[i].id] if i < len(knowledge.key_facts) else [],
                scene_id=f"scene_{(i // 3) + 1}",
                continuity="parallel",
                needs_review=True,
            ))

        return Storyboard(
            version="3.0-fallback",
            job_id=job_id,
            theme=theme,
            knowledge_id=knowledge.topic_id,
            languages=list(options.languages),
            aspect_ratio=config.VIDEO_ASPECT_RATIO,
            fps=config.VIDEO_FPS,
            shot_count=count,
            target_duration_s=float(options.target_total_s),
            style_bible=style,
            shots=shots,
            needs_review=True,
        )

    @staticmethod
    def _fallback_segments(text: str, count: int) -> list[str]:
        text = (text or "").strip()
        if not text:
            return [""] * count
        parts = [p.strip() for p in re.split(r"[。！？!?；;\n]+", text) if p.strip()]
        if len(parts) < count:
            # 再按逗号切分
            expanded: list[str] = []
            for part in parts:
                pieces = [p.strip() for p in re.split(r"[，,、]+", part) if p.strip()]
                expanded.extend(pieces or [part])
            parts = expanded
        if len(parts) < count:
            # 按字符等分
            size = max(1, len(text) // count)
            parts = [text[i * size:(i + 1) * size] for i in range(count)]
        if len(parts) > count:
            # 合并相邻片段，保持顺序
            merged = []
            per = len(parts) / count
            for i in range(count):
                chunk = parts[int(i * per):int((i + 1) * per)]
                merged.append("，".join(chunk))
            parts = merged
        return parts[:count]
