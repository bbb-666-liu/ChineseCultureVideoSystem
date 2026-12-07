"""
modules/script/validators.py — 分镜 Schema 校验与归一化

把 LLM 的自由输出收敛为可执行的分镜：
  - 镜头数量、序号、时长、转场合法；
  - 每种目标语言都有旁白；
  - fact_refs 只能引用知识库中的事实；
  - 正向 Prompt 不得包含文化禁忌视觉；
  - 负向 Prompt 自动补充全局与文化约束。
"""

from __future__ import annotations

import re
from typing import Any

import config
from core.models import (
    CultureKnowledge,
    JobOptions,
    Shot,
    Storyboard,
    StyleBible,
    Transition,
)
from modules.script.prompts import NEGATIVE_PROMPT_BASE

_MOTION_NEGATIVE = re.compile(
    r"\b(static image|still image|slideshow|photo montage|ken burns|freeze frame)\b",
    re.IGNORECASE,
)


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _normalize_style(data: dict, knowledge: CultureKnowledge) -> StyleBible:
    style = StyleBible.from_dict(data or {})
    style.visual_style = style.visual_style or "cinematic Chinese cultural documentary, elegant and restrained"
    style.palette = style.palette or "低饱和青绿、朱砂、米白"
    style.lighting = style.lighting or "柔和自然光，层次分明"
    style.lens = style.lens or "35mm 与 50mm 电影镜头，浅景深"
    style.era = style.era or (knowledge.era or "中国传统语境")
    style.texture = style.texture or "真实材质，细腻颗粒"

    extras = list(knowledge.forbidden_visuals) + list(knowledge.taboos)
    negative = style.negative_prompt or ""
    for item in [NEGATIVE_PROMPT_BASE] + extras:
        if item and item.lower() not in negative.lower():
            negative = (negative + ", " + item).strip(", ")
    style.negative_prompt = negative

    constraints = list(style.culture_constraints)
    if knowledge.region:
        constraints.append(f"地域与时代：{knowledge.region}；{knowledge.era}")
    for taboo in knowledge.taboos:
        constraints.append(taboo)
    style.culture_constraints = list(dict.fromkeys([c for c in constraints if c]))
    style.version = config.STYLE_PROMPT_VERSION
    return style


def _normalize_transition(value: Any, default_type: str = "fade") -> Transition:
    if isinstance(value, str):
        ttype, duration = value, config.TRANSITION_DURATION
    elif isinstance(value, dict):
        ttype = value.get("type", default_type)
        duration = _as_float(value.get("duration_s"), config.TRANSITION_DURATION)
    else:
        ttype, duration = default_type, config.TRANSITION_DURATION
    if ttype not in {"cut", "fade", "slide"}:
        ttype = default_type
    if ttype == "cut":
        duration = 0.0
    else:
        duration = min(0.8, max(0.2, duration))
    return Transition(type=ttype, duration_s=round(duration, 2))


def _forbidden_hits(text: str, knowledge: CultureKnowledge) -> list[str]:
    haystack = (text or "").lower()
    hits = []
    for item in knowledge.forbidden_visuals:
        term = (item or "").strip().lower()
        if len(term) >= 3 and term in haystack:
            hits.append(item)
    return hits


def normalize_storyboard(
    data: dict,
    options: JobOptions,
    knowledge: CultureKnowledge,
    job_id: str,
    theme: str,
) -> tuple[Storyboard, list[str]]:
    """校验并归一化 LLM 输出；返回 (Storyboard, errors)。

    errors 非空表示需要交给 LLM 修复；函数仍会尽力返回一个可用结构。
    """
    errors: list[str] = []
    if not isinstance(data, dict):
        return _empty_storyboard(options, knowledge, job_id, theme), ["顶层不是 JSON 对象"]

    style = _normalize_style(data.get("style_bible") or {}, knowledge)

    raw_shots = data.get("shots")
    if not isinstance(raw_shots, list) or not raw_shots:
        return _empty_storyboard(options, knowledge, job_id, theme, style), ["shots 缺失或为空"]

    # 按 index 排序（若提供）
    def sort_key(item: Any) -> int:
        return _as_int(item.get("index"), 999) if isinstance(item, dict) else 999

    raw_shots = sorted(raw_shots, key=sort_key)

    if len(raw_shots) < options.shot_count:
        errors.append(f"镜头数量不足：需要 {options.shot_count}，实际 {len(raw_shots)}")
    if len(raw_shots) > options.shot_count:
        raw_shots = raw_shots[: options.shot_count]

    shots: list[Shot] = []
    known_fact_ids = knowledge.fact_id_set()

    for i, raw in enumerate(raw_shots, start=1):
        if not isinstance(raw, dict):
            errors.append(f"第 {i} 个镜头不是对象")
            raw = {}
        narration_raw = raw.get("narration")
        narration: dict[str, str] = {}
        if isinstance(narration_raw, dict):
            narration = {str(k): _clean(v) for k, v in narration_raw.items() if _clean(v)}
        if not narration:
            # 兼容 LLM 只给一个字符串
            single = _clean(raw.get("narration") or raw.get("text"))
            if single:
                narration[options.languages[0] if options.languages else "zh"] = single
        for lang in options.languages:
            if not narration.get(lang):
                errors.append(f"镜头 {i} 缺少 {lang} 旁白")
                narration.setdefault(lang, narration.get("zh", ""))

        duration = _as_float(raw.get("duration_s"), options.shot_seconds)
        duration = min(float(config.SHOT_SECONDS_MAX), max(float(config.SHOT_SECONDS_MIN), duration))

        video_prompt = _clean(raw.get("video_prompt"))
        visual = _clean(raw.get("visual_description"))
        if not video_prompt:
            errors.append(f"镜头 {i} 缺少 video_prompt")
        if _MOTION_NEGATIVE.search(video_prompt):
            errors.append(f"镜头 {i} 的 video_prompt 描述静态画面，必须写真实运动")
        if len(video_prompt) < 20:
            errors.append(f"镜头 {i} 的 video_prompt 过短，无法生成有效动态镜头")

        hits = _forbidden_hits(video_prompt + " " + visual, knowledge)
        if hits:
            errors.append(f"镜头 {i} 出现文化禁忌视觉: {', '.join(hits)}")

        fact_refs = raw.get("fact_refs") if isinstance(raw.get("fact_refs"), list) else []
        fact_refs = [str(x) for x in fact_refs]
        invalid_refs = [x for x in fact_refs if x not in known_fact_ids]
        if invalid_refs:
            errors.append(f"镜头 {i} 引用了不存在的 fact id: {invalid_refs}")
            fact_refs = [x for x in fact_refs if x in known_fact_ids]

        transition = _normalize_transition(raw.get("transition"), config.TRANSITION_DEFAULT)
        shot = Shot(
            index=i,
            duration_s=round(duration, 2),
            narration=narration,
            visual_description=visual or video_prompt,
            video_prompt=video_prompt,
            shot_size=_clean(raw.get("shot_size")) or "中景",
            camera_move=_clean(raw.get("camera_move")) or "缓慢推进",
            transition=transition,
            bgm_sfx=_clean(raw.get("bgm_sfx")) or (knowledge.bgm_mood or "环境氛围"),
            keyframe_prompt=_clean(raw.get("keyframe_prompt")) or video_prompt,
            reference_usage=_clean(raw.get("reference_usage")) or "text",
            fact_refs=fact_refs,
            scene_id=_clean(raw.get("scene_id")) or f"scene_{(i - 1) // 3 + 1}",
            continuity=_clean(raw.get("continuity")) if raw.get("continuity") in {"parallel", "chain_prev"} else "parallel",
            needs_review=(not fact_refs) or knowledge.needs_review,
        )
        shots.append(shot)

    # 补齐镜头数量（用最后一镜的视觉语言复制，标记复核），避免流程中断
    while len(shots) < options.shot_count:
        idx = len(shots) + 1
        template = shots[-1]
        shots.append(Shot(
            index=idx,
            duration_s=float(options.shot_seconds),
            narration={lang: template.narration_for(lang) for lang in options.languages},
            visual_description=template.visual_description,
            video_prompt=template.video_prompt,
            shot_size=template.shot_size,
            camera_move=template.camera_move,
            transition=Transition(type=config.TRANSITION_DEFAULT, duration_s=config.TRANSITION_DURATION),
            bgm_sfx=template.bgm_sfx,
            keyframe_prompt=template.keyframe_prompt,
            reference_usage=template.reference_usage,
            fact_refs=list(template.fact_refs),
            scene_id=template.scene_id,
            continuity="parallel",
            needs_review=True,
        ))

    # 转场时长不能超过相邻镜头时长的 1/4；首镜无入场转场
    for i, shot in enumerate(shots):
        if i == 0:
            shot.transition = Transition(type="cut", duration_s=0.0)
            continue
        max_d = 0.25 * min(shots[i - 1].duration_s, shot.duration_s)
        if shot.transition.type != "cut":
            shot.transition.duration_s = round(max(0.2, min(shot.transition.duration_s, max_d)), 2)

    # 总时长归一化到配置范围
    shots = _normalize_total_duration(shots, options)

    storyboard = Storyboard(
        version="3.0",
        job_id=job_id,
        theme=theme,
        knowledge_id=knowledge.topic_id,
        languages=list(options.languages),
        aspect_ratio=config.VIDEO_ASPECT_RATIO,
        fps=config.VIDEO_FPS,
        shot_count=options.shot_count,
        target_duration_s=float(options.target_total_s),
        style_bible=style,
        shots=shots,
        needs_review=knowledge.needs_review or any(s.needs_review for s in shots),
    )
    return storyboard, errors


def _normalize_total_duration(shots: list[Shot], options: JobOptions) -> list[Shot]:
    def total() -> float:
        trans = sum(s.transition.duration_s for s in shots[1:] if s.transition.type != "cut")
        return sum(s.duration_s for s in shots) - trans

    current = total()
    target = float(options.target_total_s)
    if current <= 0 or config.VIDEO_DURATION_MIN <= current <= config.VIDEO_DURATION_MAX:
        return shots

    factor = target / current
    for shot in shots:
        shot.duration_s = round(
            min(float(config.SHOT_SECONDS_MAX),
                max(float(config.SHOT_SECONDS_MIN), shot.duration_s * factor)),
            2,
        )
    return shots


def _empty_storyboard(options: JobOptions, knowledge: CultureKnowledge, job_id: str,
                      theme: str, style: StyleBible | None = None) -> Storyboard:
    return Storyboard(
        job_id=job_id,
        theme=theme,
        knowledge_id=knowledge.topic_id,
        languages=list(options.languages),
        shot_count=options.shot_count,
        target_duration_s=float(options.target_total_s),
        style_bible=style or _normalize_style({}, knowledge),
        shots=[],
        needs_review=True,
    )


def validate_shot_spec(spec) -> list[str]:
    """Provider 之外的第二层参数校验，返回错误列表。"""
    errors: list[str] = []
    if not (config.SHOT_SECONDS_MIN <= int(spec.seconds) <= 12):
        errors.append(f"seconds={spec.seconds} 超出 4~12")
    if spec.mode not in {"text", "keyframe", "reference"}:
        errors.append(f"未知 mode={spec.mode}")
    if spec.mode == "keyframe" and not (spec.first_frame_url or spec.last_frame_url):
        errors.append("keyframe 模式缺少首/尾帧 URL")
    if spec.mode == "reference" and not spec.reference_image_urls:
        errors.append("reference 模式缺少参考图 URL")
    for url in [spec.first_frame_url, spec.last_frame_url, *spec.reference_image_urls,
                *spec.reference_audio_urls]:
        if url and not re.match(r"^https?://", url, re.IGNORECASE):
            errors.append(f"媒体 URL 必须是公网 http(s): {url[:80]}")
    return errors
