"""
modules/editing/timeline.py — 四轨时间线构建

时间线 = 视频轨（镜头片段 + 转场） + 配音轨 + 字幕轨 + BGM。
镜头 i 的视觉起点 = 上一镜结束 - 本镜入场转场时长（xfade 语义）。
"""

from __future__ import annotations

import logging
import os

import config
from core.models import (
    BGMTrack,
    ShotAsset,
    Storyboard,
    Timeline,
    TimelineVideoEntry,
    TimelineVoiceEntry,
    AudioAsset,
    SubtitleCue,
)
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)


class TimelineBuilder:
    def build(self, lang: str, storyboard: Storyboard,
              shot_assets: dict[int, ShotAsset],
              audio_by_shot: dict[int, AudioAsset],
              cues: list[SubtitleCue], bgm: BGMTrack | None,
              output_path: str, job_id: str) -> Timeline:
        shots = storyboard.ordered_shots()
        video_track: list[TimelineVideoEntry] = []
        voice_track: list[TimelineVoiceEntry] = []

        cursor = 0.0
        prev_end = 0.0
        for i, shot in enumerate(shots):
            if i == 0:
                start = 0.0
                transition_type = "cut"
                transition_d = 0.0
            else:
                transition_type = shot.transition.type if shot.transition.type != "cut" else "cut"
                transition_d = shot.transition.duration_s if transition_type != "cut" else 0.0
                start = max(0.0, prev_end - transition_d)

            duration = float(shot.duration_s)
            end = start + duration
            asset = shot_assets.get(shot.index)
            video_track.append(TimelineVideoEntry(
                shot_index=shot.index,
                shot_id=shot.shot_id,
                path=asset.video_path if asset else "",
                start_s=round(start, 3),
                duration_s=round(duration, 3),
                source_duration_s=round(asset.duration_s if asset else 0.0, 3),
                trim_in_s=0.0,
                transition_in=transition_type,
                transition_duration_s=round(transition_d, 3),
                degraded=bool(asset.degraded) if asset else False,
                padded_hold=bool(asset and asset.duration_s + 0.05 < duration),
            ))

            audio = audio_by_shot.get(shot.index)
            if audio and audio.path:
                if audio.duration_s > duration + 0.05:
                    logger.warning("%s/%s 配音 %.2fs 超过镜头 %.2fs，剪辑时保留完整配音",
                                   lang, shot.shot_id, audio.duration_s, duration)
                voice_track.append(TimelineVoiceEntry(
                    shot_index=shot.index,
                    shot_id=shot.shot_id,
                    path=audio.path,
                    start_s=round(start, 3),
                    duration_s=round(audio.duration_s, 3),
                    pad_to_s=round(duration, 3),
                ))

            prev_end = end
            cursor = end

        # 总时长不足时只告警，不用冻结末帧强行凑时长：
        # 静态 hold 会被 QC 判定为“伪动态”，也违背镜头必须有真实运动的要求。
        # 需要更长成片时应增加镜头数或单镜时长。
        total = cursor
        if total < config.VIDEO_DURATION_MIN:
            logger.warning(
                "成片时长 %.1fs 低于配置下限 %ds；请增加镜头数或单镜时长"
                "（不会通过冻结画面凑时长）", total, config.VIDEO_DURATION_MIN
            )

        # 字幕裁到总时长
        cues = [c for c in cues if c.start_s < total]
        for cue in cues:
            cue.end_s = min(cue.end_s, total)

        if bgm and bgm.path:
            bgm.gain_db = config.BGM_GAIN_DB

        timeline = Timeline(
            language=lang,
            width=config.OUTPUT_WIDTH,
            height=config.OUTPUT_HEIGHT,
            fps=config.VIDEO_FPS,
            total_duration_s=round(total, 3),
            video_track=video_track,
            voice_track=voice_track,
            subtitle_track=cues,
            bgm=bgm if (bgm and bgm.path) else None,
            output_path=output_path,
            metadata={
                "job_id": job_id,
                "shot_count": len(video_track),
                "degraded_shots": [e.shot_id for e in video_track if e.degraded],
                "within_duration_range": config.VIDEO_DURATION_MIN <= total <= config.VIDEO_DURATION_MAX,
            },
        )
        return timeline

    def save(self, timeline: Timeline, job_id: str) -> str:
        path = os.path.join(FileManager.job_dir(job_id), "timeline",
                            f"{timeline.language}.timeline.json")
        FileManager.atomic_write_json(path, timeline)
        return path
