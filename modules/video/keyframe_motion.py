"""
modules/video/keyframe_motion.py — 失败降级 Provider（显式标记 degraded）

当真实视频模型在重试后仍失败时，用关键帧 + 轻微推拉/位移动画生成片段。
这不是默认路径，也**不是**“图生视频”：它只是让成片不至于完全静态，
调用方必须把 degraded=True 写入数据库、QC 报告与 UI。
"""

from __future__ import annotations

import logging
import os

from core.errors import PermanentProviderError
from core.models import ShotSpec
from modules.editing.ffmpeg_utils import run_ffmpeg, stream_summary
from modules.video.base import (
    ProviderCapabilities,
    ProviderHealth,
    ProviderRef,
    ProviderStatus,
    VideoProvider,
    VideoResult,
)

logger = logging.getLogger(__name__)

_SIZE_MAP = {
    "720P": (720, 1280),
    "1080P": (1080, 1920),
    "540P": (540, 960),
    "360P": (360, 640),
}


class KeyframeMotionProvider(VideoProvider):
    name = "keyframe_motion"
    model = "ffmpeg-keyframe-motion-degraded"
    capabilities = ProviderCapabilities(
        modes=("text", "keyframe", "reference"),
        min_seconds=1,
        max_seconds=12,
        sizes=("720P", "1080P", "540P", "360P"),
        aspect_ratios=("9:16", "16:9", "1:1"),
        max_reference_images=5,
        max_reference_audios=0,
        supports_seed=False,
        supports_last_frame=False,
    )

    def submit(self, spec: ShotSpec) -> ProviderRef:
        if not spec.keyframe_local_path or not os.path.isfile(spec.keyframe_local_path):
            raise PermanentProviderError("降级 Provider 需要本地关键帧文件")
        return ProviderRef(provider=self.name, model=self.model,
                           task_id=f"degraded-{spec.shot_id}",
                           raw={"spec": spec.to_dict()})

    def poll(self, ref: ProviderRef) -> ProviderStatus:
        return ProviderStatus(state="completed", progress=1.0,
                              video_url=f"local://{ref.task_id}")

    def fetch_result(self, ref: ProviderRef, dest_path: str,
                     status: ProviderStatus | None = None) -> VideoResult:
        raw_spec = (ref.raw or {}).get("spec", {})
        keyframe = raw_spec.get("keyframe_local_path", "")
        if not keyframe or not os.path.isfile(keyframe):
            raise PermanentProviderError("降级关键帧不存在")
        width, height = _SIZE_MAP.get(raw_spec.get("size", "720P"), (720, 1280))
        seconds = int(raw_spec.get("seconds", 5))
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)

        # 轻微推进 + 正弦横移；最长边覆盖画布后居中裁剪。
        vf = (
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},"
            f"zoompan=z='min(zoom+0.0012,1.10)':"
            f"x='iw/2-(iw/zoom/2)+sin(on/45)*8':"
            f"y='ih/2-(ih/zoom/2)+cos(on/60)*6':"
            f"d=1:s={width}x{height}:fps=24,"
            "format=yuv420p"
        )
        run_ffmpeg([
            "-loop", "1", "-framerate", "24", "-i", keyframe,
            "-vf", vf, "-t", str(seconds), "-an",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-movflags", "+faststart",
            dest_path,
        ], timeout=120)

        summary = stream_summary(dest_path)
        logger.warning("镜头 %s 使用降级动态（degraded=True）", raw_spec.get("shot_id"))
        return VideoResult(
            video_path=dest_path,
            source_url=f"local://{ref.task_id}",
            provider=self.name,
            model=self.model,
            task_id=ref.task_id,
            duration_s=summary.get("duration_s", float(seconds)),
            cost_usd=0.0,
            raw={"degraded": True,
                 "reason": "real video provider failed after retries; "
                           "fallback keyframe motion is not generative video"},
        )

    def health(self) -> ProviderHealth:
        return ProviderHealth(healthy=True, detail="degraded fallback available")
