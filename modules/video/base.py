"""
modules/video/base.py — 视频生成 Provider 抽象

所有视频模型（Agnes / Mock / 降级）实现同一接口，编排层不感知具体厂商。
"""

from __future__ import annotations

import hashlib
import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import config
from core.errors import UnsupportedCapabilityError, ValidationError
from core.models import ShotSpec


@dataclass
class ProviderCapabilities:
    modes: tuple[str, ...] = ("text",)
    min_seconds: int = 4
    max_seconds: int = 12
    sizes: tuple[str, ...] = ("720P",)
    aspect_ratios: tuple[str, ...] = ("9:16",)
    max_reference_images: int = 0
    max_reference_audios: int = 0
    supports_seed: bool = True
    supports_last_frame: bool = False


@dataclass
class ProviderRef:
    provider: str = ""
    model: str = ""
    task_id: str = ""
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "task_id": self.task_id,
            "raw": self.raw,
        }


@dataclass
class ProviderStatus:
    state: str = "queued"            # queued | running | completed | failed
    progress: float = 0.0
    video_url: str = ""
    error: str = ""
    error_code: str = ""
    raw: dict = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        return self.state in {"completed", "failed"}


@dataclass
class VideoResult:
    video_path: str = ""
    source_url: str = ""
    provider: str = ""
    model: str = ""
    task_id: str = ""
    duration_s: float = 0.0
    cost_usd: float = 0.0
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "video_path": self.video_path,
            "source_url": self.source_url,
            "provider": self.provider,
            "model": self.model,
            "task_id": self.task_id,
            "duration_s": self.duration_s,
            "cost_usd": self.cost_usd,
            "raw": self.raw,
        }


@dataclass
class ProviderHealth:
    healthy: bool = True
    detail: str = ""
    checked_at: str = ""


class VideoProvider(ABC):
    """视频生成 Provider 接口。"""

    name: str = "base"
    model: str = "base"
    capabilities: ProviderCapabilities = ProviderCapabilities()

    # ---------------- 能力校验 ----------------
    def validate(self, spec: ShotSpec) -> None:
        caps = self.capabilities
        if spec.mode not in caps.modes:
            raise UnsupportedCapabilityError(
                f"{self.name} 不支持 mode={spec.mode}，可选: {caps.modes}"
            )
        if not (caps.min_seconds <= spec.seconds <= caps.max_seconds):
            raise ValidationError(
                f"seconds={spec.seconds} 超出 {self.name} 范围 "
                f"[{caps.min_seconds}, {caps.max_seconds}]"
            )
        if spec.size not in caps.sizes:
            raise UnsupportedCapabilityError(
                f"{self.name} 不支持 size={spec.size}，可选: {caps.sizes}"
            )
        if spec.aspect_ratio not in caps.aspect_ratios:
            raise UnsupportedCapabilityError(
                f"{self.name} 不支持 aspect_ratio={spec.aspect_ratio}"
            )
        if len(spec.reference_image_urls) > caps.max_reference_images:
            raise ValidationError(
                f"参考图数量 {len(spec.reference_image_urls)} 超过上限 "
                f"{caps.max_reference_images}"
            )
        if len(spec.reference_audio_urls) > caps.max_reference_audios:
            raise ValidationError(
                f"参考音频数量 {len(spec.reference_audio_urls)} 超过上限 "
                f"{caps.max_reference_audios}"
            )
        if spec.mode == "keyframe" and not (spec.first_frame_url or spec.last_frame_url):
            raise ValidationError("keyframe 模式至少需要 first_frame_url 或 last_frame_url")
        if spec.mode == "reference" and not spec.reference_image_urls:
            raise ValidationError("reference 模式至少需要一张参考图")
        if spec.last_frame_url and not caps.supports_last_frame:
            raise UnsupportedCapabilityError(f"{self.name} 不支持 last_frame")

    # ---------------- 成本与缓存 ----------------
    def estimate_cost(self, spec: ShotSpec) -> float:
        return round(float(spec.seconds) * config.VIDEO_PRICE_PER_SECOND, 4)

    def cache_key_material(self, spec: ShotSpec) -> dict[str, Any]:
        return {
            "provider": self.name,
            "model": self.model,
            "mode": spec.mode,
            "prompt": " ".join((spec.prompt or "").split()),
            "negative_prompt": " ".join((spec.negative_prompt or "").split()),
            "seconds": spec.seconds,
            "size": spec.size,
            "aspect_ratio": spec.aspect_ratio,
            "seed": spec.seed,
            "first_frame_url": spec.first_frame_url,
            "last_frame_url": spec.last_frame_url,
            "reference_image_urls": sorted(spec.reference_image_urls),
            "reference_audio_urls": sorted(spec.reference_audio_urls),
            "style_prompt_version": config.STYLE_PROMPT_VERSION,
        }

    def cache_key(self, spec: ShotSpec) -> str:
        material = json.dumps(
            self.cache_key_material(spec), ensure_ascii=False, sort_keys=True
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    # ---------------- 生命周期 ----------------
    @abstractmethod
    def submit(self, spec: ShotSpec) -> ProviderRef:
        ...

    @abstractmethod
    def poll(self, ref: ProviderRef) -> ProviderStatus:
        ...

    @abstractmethod
    def fetch_result(self, ref: ProviderRef, dest_path: str,
                     status: ProviderStatus | None = None) -> VideoResult:
        ...

    def cancel(self, ref: ProviderRef) -> None:
        """默认不支持取消，子类按需覆盖。"""
        return None

    def health(self) -> ProviderHealth:
        return ProviderHealth(healthy=True, detail="ok")
