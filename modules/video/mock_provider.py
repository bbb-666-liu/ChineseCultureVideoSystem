"""
modules/video/mock_provider.py — 零成本测试 Provider

用 ffmpeg 的 testsrc2 生成真实动态视频片段（不是静态图），
用于 dry-run、单元测试和演示；不调用任何外部 API。

注意：该 Provider 仅用于工程验证，不代表最终视觉质量。
"""

from __future__ import annotations

import itertools
import os
import threading
import time

from core.errors import TransientProviderError
from modules.editing.ffmpeg_utils import run_ffmpeg
from modules.video.base import (
    ProviderCapabilities,
    ProviderHealth,
    ProviderRef,
    ProviderStatus,
    VideoProvider,
    VideoResult,
)
from core.models import ShotSpec


_SIZE_MAP = {
    "720P": (720, 1280),
    "1080P": (1080, 1920),
    "540P": (540, 960),
    "360P": (360, 640),
}


class MockVideoProvider(VideoProvider):
    name = "mock"
    model = "mock-testsrc-v1"
    capabilities = ProviderCapabilities(
        modes=("text", "keyframe", "reference"),
        min_seconds=1,
        max_seconds=12,
        sizes=("720P", "1080P", "540P", "360P"),
        aspect_ratios=("9:16", "16:9", "1:1"),
        max_reference_images=5,
        max_reference_audios=3,
        supports_seed=True,
        supports_last_frame=True,
    )

    def __init__(self, fail_first_n: int = 0, latency_s: float = 0.0):
        self._fail_remaining = max(0, int(fail_first_n))
        self._latency_s = max(0.0, float(latency_s))
        self._lock = threading.Lock()
        self._counter = itertools.count(1)

    def submit(self, spec: ShotSpec) -> ProviderRef:
        self.validate(spec)
        with self._lock:
            if self._fail_remaining > 0:
                self._fail_remaining -= 1
                raise TransientProviderError("mock: 注入的临时失败")
            task_id = f"mock-{next(self._counter):06d}"
        if self._latency_s:
            time.sleep(self._latency_s)
        return ProviderRef(provider=self.name, model=self.model, task_id=task_id,
                           raw={"spec": spec.to_dict()})

    def poll(self, ref: ProviderRef) -> ProviderStatus:
        return ProviderStatus(state="completed", progress=1.0,
                              video_url=f"mock://{ref.task_id}")

    def fetch_result(self, ref: ProviderRef, dest_path: str,
                     status: ProviderStatus | None = None) -> VideoResult:
        raw_spec = (ref.raw or {}).get("spec", {})
        width, height = _SIZE_MAP.get(raw_spec.get("size", "720P"), (720, 1280))
        seconds = int(raw_spec.get("seconds", 5))
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

        graph = (
            f"testsrc2=size={width}x{height}:rate=24:duration={seconds},"
            "format=yuv420p"
        )
        run_ffmpeg([
            "-f", "lavfi", "-i", graph,
            "-t", str(seconds),
            "-an",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
            "-movflags", "+faststart",
            dest_path,
        ], timeout=120)

        return VideoResult(
            video_path=dest_path,
            source_url=status.video_url if status else f"mock://{ref.task_id}",
            provider=self.name,
            model=self.model,
            task_id=ref.task_id,
            duration_s=float(seconds),
            cost_usd=0.0,
            raw={"note": "mock provider; testsrc2 dynamic pattern"},
        )

    def health(self) -> ProviderHealth:
        return ProviderHealth(healthy=True, detail="mock provider ready")
