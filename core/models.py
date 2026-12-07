"""
core/models.py — 镜头级视频流水线的核心数据结构

全部使用 dataclass，避免引入额外运行时依赖；提供 to_dict()/from_dict()
以便写入 JSON、SQLite 与 API 返回。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Any


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------

def now_iso() -> str:
    """本地时区的 ISO 时间字符串。"""
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def stable_seed(*parts: Any) -> int:
    """由业务字段派生稳定 seed（0 ~ 2^31-1）。"""
    material = "::".join(str(p) for p in parts)
    digest = hashlib.sha256(material.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _filtered(cls, data: dict) -> dict:
    names = {f.name for f in fields(cls)}
    return {k: v for k, v in (data or {}).items() if k in names}


def _jsonable(value: Any) -> Any:
    """递归转成可 JSON 序列化的结构。"""
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    if isinstance(value, tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return value


class ModelMixin:
    def to_dict(self) -> dict:
        return _jsonable(asdict(self))

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    @classmethod
    def from_dict(cls, data: dict):
        return cls(**_filtered(cls, data or {}))


# ---------------------------------------------------------------------------
# 任务选项
# ---------------------------------------------------------------------------

@dataclass
class JobOptions(ModelMixin):
    shot_count: int = 6
    shot_seconds: int = 5
    target_total_s: float = 30.0
    languages: list[str] = field(default_factory=lambda: ["zh"])
    consistency_mode: str = "text"
    allow_degraded_output: bool = True
    allow_degraded_shot: bool = True
    cache_enabled: bool = True
    max_provider_attempts: int = 3
    job_deadline_sec: int = 2700
    budget_usd: float = 3.0
    qc_strict: bool = False
    bgm_enabled: bool = True
    bgm_mode: str = "procedural"
    subtitle_enabled: bool = True
    watermark_enabled: bool = False
    watermark_text: str = ""
    output_mode: str = "1080x1920"
    provider: str = "agnes"
    tts_first: bool = True


# ---------------------------------------------------------------------------
# 文化知识
# ---------------------------------------------------------------------------

@dataclass
class KnowledgeSource(ModelMixin):
    id: str = ""
    title: str = ""
    url: str = ""
    license: str = ""
    credibility: str = "B"


@dataclass
class KeyFact(ModelMixin):
    id: str = ""
    claim_zh: str = ""
    source_ids: list[str] = field(default_factory=list)
    confidence: float = 0.5


@dataclass
class Terminology(ModelMixin):
    term: str = ""
    pinyin: str = ""
    meaning: str = ""
    avoid: list[str] = field(default_factory=list)


@dataclass
class CultureKnowledge(ModelMixin):
    topic_id: str = "generic"
    display_name: str = ""
    aliases: list[str] = field(default_factory=list)
    era: str = ""
    region: str = ""
    summary: str = ""
    key_facts: list[KeyFact] = field(default_factory=list)
    sources: list[KnowledgeSource] = field(default_factory=list)
    terminology: list[Terminology] = field(default_factory=list)
    misconceptions: list[str] = field(default_factory=list)
    visual_motifs: list[str] = field(default_factory=list)
    forbidden_visuals: list[str] = field(default_factory=list)
    taboos: list[str] = field(default_factory=list)
    bgm_mood: str = ""
    review_status: str = "unreviewed"
    matched: bool = False
    needs_review: bool = True

    def fact_id_set(self) -> set[str]:
        return {f.id for f in self.key_facts if f.id}

    @classmethod
    def from_dict(cls, data: dict):
        data = data or {}
        obj = cls(**_filtered(cls, data))
        obj.key_facts = [KeyFact.from_dict(x) for x in data.get("key_facts", [])]
        obj.sources = [KnowledgeSource.from_dict(x) for x in data.get("sources", [])]
        obj.terminology = [Terminology.from_dict(x) for x in data.get("terminology", [])]
        return obj


# ---------------------------------------------------------------------------
# 分镜脚本
# ---------------------------------------------------------------------------

@dataclass
class StyleBible(ModelMixin):
    visual_style: str = ""
    palette: str = ""
    lighting: str = ""
    lens: str = ""
    era: str = ""
    texture: str = ""
    negative_prompt: str = ""
    culture_constraints: list[str] = field(default_factory=list)
    version: str = "v3"


@dataclass
class Transition(ModelMixin):
    type: str = "fade"          # cut | fade | slide
    duration_s: float = 0.5


@dataclass
class Shot(ModelMixin):
    index: int = 1
    duration_s: float = 5.0
    narration: dict[str, str] = field(default_factory=dict)
    visual_description: str = ""
    video_prompt: str = ""
    shot_size: str = "中景"
    camera_move: str = "缓慢推进"
    transition: Transition = field(default_factory=Transition)
    bgm_sfx: str = ""
    keyframe_prompt: str = ""
    reference_usage: str = ""
    fact_refs: list[str] = field(default_factory=list)
    scene_id: str = "scene_1"
    continuity: str = "parallel"      # parallel | chain_prev
    needs_review: bool = False

    @property
    def shot_id(self) -> str:
        return f"s{self.index:02d}"

    def narration_for(self, lang: str) -> str:
        if lang in self.narration and self.narration[lang]:
            return self.narration[lang]
        if "zh" in self.narration and self.narration["zh"]:
            return self.narration["zh"]
        for value in self.narration.values():
            if value:
                return value
        return ""

    @classmethod
    def from_dict(cls, data: dict):
        data = data or {}
        obj = cls(**_filtered(cls, data))
        transition = data.get("transition")
        if isinstance(transition, dict):
            obj.transition = Transition.from_dict(transition)
        obj.narration = {str(k): str(v) for k, v in (data.get("narration") or {}).items()}
        return obj


@dataclass
class FactCheckResult(ModelMixin):
    status: str = "not_run"          # pass | warn | fail | not_run
    issues: list[dict] = field(default_factory=list)
    checked_at: str = ""


@dataclass
class Storyboard(ModelMixin):
    version: str = "3.0"
    job_id: str = ""
    theme: str = ""
    knowledge_id: str = "generic"
    languages: list[str] = field(default_factory=lambda: ["zh"])
    aspect_ratio: str = "9:16"
    fps: int = 24
    shot_count: int = 6
    target_duration_s: float = 30.0
    style_bible: StyleBible = field(default_factory=StyleBible)
    shots: list[Shot] = field(default_factory=list)
    fact_check: FactCheckResult = field(default_factory=FactCheckResult)
    needs_review: bool = False

    def ordered_shots(self) -> list[Shot]:
        return sorted(self.shots, key=lambda s: s.index)

    @classmethod
    def from_dict(cls, data: dict):
        data = data or {}
        obj = cls(**_filtered(cls, data))
        obj.style_bible = StyleBible.from_dict(data.get("style_bible") or {})
        obj.shots = [Shot.from_dict(x) for x in data.get("shots", [])]
        obj.fact_check = FactCheckResult.from_dict(data.get("fact_check") or {})
        return obj


# ---------------------------------------------------------------------------
# 镜头生成
# ---------------------------------------------------------------------------

@dataclass
class ShotSpec(ModelMixin):
    job_id: str = ""
    shot_id: str = ""
    prompt: str = ""
    negative_prompt: str = ""
    mode: str = "text"               # text | keyframe | reference
    seconds: int = 5
    size: str = "720P"
    aspect_ratio: str = "9:16"
    seed: int = 0
    first_frame_url: str = ""
    last_frame_url: str = ""
    reference_image_urls: list[str] = field(default_factory=list)
    reference_audio_urls: list[str] = field(default_factory=list)
    prompt_ref_tokens: list[str] = field(default_factory=list)
    keyframe_local_path: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class ShotAsset(ModelMixin):
    shot_index: int = 0
    shot_id: str = ""
    status: str = "queued"           # queued | running | succeeded | failed | cached | degraded
    mode: str = "text"
    provider: str = ""
    model: str = ""
    provider_task_id: str = ""
    seed: int = 0
    video_path: str = ""
    keyframe_path: str = ""
    keyframe_url: str = ""
    source_url: str = ""
    duration_s: float = 0.0
    attempts: int = 0
    degraded: bool = False
    cache_hit: bool = False
    cost_usd: float = 0.0
    error: str = ""
    chained_from: str = ""
    metadata: dict = field(default_factory=dict)


@dataclass
class AudioAsset(ModelMixin):
    shot_index: int = 0
    shot_id: str = ""
    lang: str = "zh"
    path: str = ""
    duration_s: float = 0.0
    word_boundaries: list[dict] = field(default_factory=list)
    alignment: str = "word"          # word | estimated | silent
    voice: str = ""
    error: str = ""


@dataclass
class SubtitleCue(ModelMixin):
    start_s: float = 0.0
    end_s: float = 0.0
    text: str = ""
    lang: str = ""
    shot_index: int = 0


# ---------------------------------------------------------------------------
# 时间线
# ---------------------------------------------------------------------------

@dataclass
class TimelineVideoEntry(ModelMixin):
    shot_index: int = 0
    shot_id: str = ""
    path: str = ""
    start_s: float = 0.0
    duration_s: float = 0.0
    source_duration_s: float = 0.0
    trim_in_s: float = 0.0
    transition_in: str = "cut"
    transition_duration_s: float = 0.0
    degraded: bool = False
    padded_hold: bool = False


@dataclass
class TimelineVoiceEntry(ModelMixin):
    shot_index: int = 0
    shot_id: str = ""
    path: str = ""
    start_s: float = 0.0
    duration_s: float = 0.0
    pad_to_s: float = 0.0


@dataclass
class BGMTrack(ModelMixin):
    path: str = ""
    gain_db: float = -22.0
    mood: str = ""
    source_type: str = "procedural"   # procedural | licensed
    license: str = ""
    attribution: str = ""


@dataclass
class Timeline(ModelMixin):
    language: str = "zh"
    width: int = 1080
    height: int = 1920
    fps: int = 24
    total_duration_s: float = 0.0
    video_track: list[TimelineVideoEntry] = field(default_factory=list)
    voice_track: list[TimelineVoiceEntry] = field(default_factory=list)
    subtitle_track: list[SubtitleCue] = field(default_factory=list)
    bgm: BGMTrack | None = None
    output_path: str = ""
    metadata: dict = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict):
        data = data or {}
        obj = cls(**_filtered(cls, data))
        obj.video_track = [TimelineVideoEntry.from_dict(x) for x in data.get("video_track", [])]
        obj.voice_track = [TimelineVoiceEntry.from_dict(x) for x in data.get("voice_track", [])]
        obj.subtitle_track = [SubtitleCue.from_dict(x) for x in data.get("subtitle_track", [])]
        if isinstance(data.get("bgm"), dict):
            obj.bgm = BGMTrack.from_dict(data["bgm"])
        return obj


# ---------------------------------------------------------------------------
# 质量检查
# ---------------------------------------------------------------------------

@dataclass
class QCCheck(ModelMixin):
    check_id: str = ""
    name: str = ""
    status: str = "pass"             # pass | warn | fail | skip
    severity: str = "info"           # info | warn | blocking
    detail: str = ""
    metrics: dict = field(default_factory=dict)


@dataclass
class QCReport(ModelMixin):
    qc_report_id: str = ""
    job_id: str = ""
    passed: bool = True
    degraded: bool = False
    score: float = 100.0
    checks: list[QCCheck] = field(default_factory=list)
    blocking_issues: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    created_at: str = field(default_factory=now_iso)

    @classmethod
    def from_dict(cls, data: dict):
        data = data or {}
        obj = cls(**_filtered(cls, data))
        obj.checks = [QCCheck.from_dict(x) for x in data.get("checks", [])]
        return obj


# ---------------------------------------------------------------------------
# 任务
# ---------------------------------------------------------------------------

@dataclass
class Job(ModelMixin):
    job_id: str = ""
    user_id: int = 0
    username: str = ""
    keyword: str = ""
    topic: str = ""
    status: str = "queued"           # queued | running | succeeded | partially_succeeded | failed | cancelled
    stage: str = "intake"
    progress: float = 0.0
    degraded: bool = False
    degradation_reasons: list[str] = field(default_factory=list)
    options: JobOptions = field(default_factory=JobOptions)
    estimated_cost_usd: float = 0.0
    cost_usd: float = 0.0
    error_code: str = ""
    error_msg: str = ""
    worker_id: str = ""
    attempts: int = 0
    max_attempts: int = 2
    artifacts_dir: str = ""
    output_files: list[str] = field(default_factory=list)
    qc_report_id: str = ""
    cancel_requested: bool = False
    created_at: str = field(default_factory=now_iso)
    started_at: str = ""
    finished_at: str = ""
    heartbeat_at: str = ""

    @classmethod
    def from_dict(cls, data: dict):
        data = data or {}
        obj = cls(**_filtered(cls, data))
        obj.options = JobOptions.from_dict(data.get("options") or {})
        return obj


@dataclass
class ShotJob(ModelMixin):
    shot_job_id: int = 0
    job_id: str = ""
    shot_id: str = ""
    provider: str = ""
    mode: str = "text"
    cache_key: str = ""
    seed: int = 0
    requested_seconds: int = 5
    status: str = "queued"           # queued | running | succeeded | failed | cached | degraded
    attempts: int = 0
    max_attempts: int = 3
    next_attempt_at: str = ""
    provider_task_id: str = ""
    error_code: str = ""
    error_msg: str = ""
    cost_usd: float = 0.0
    output_path: str = ""
    asset_id: str = ""
    degraded: bool = False
    qc_json: str = ""
    created_at: str = field(default_factory=now_iso)
    started_at: str = ""
    finished_at: str = ""
    updated_at: str = field(default_factory=now_iso)


@dataclass
class ProvenanceRecord(ModelMixin):
    asset_path: str = ""
    asset_type: str = "video"        # video | image | audio | bgm | font | knowledge
    source_type: str = "generated"   # generated | licensed | procedural
    provider: str = ""
    model: str = ""
    prompt_hash: str = ""
    seed: int = 0
    license: str = ""
    attribution: str = ""
    terms_url: str = ""
    created_at: str = field(default_factory=now_iso)
    metadata: dict = field(default_factory=dict)
