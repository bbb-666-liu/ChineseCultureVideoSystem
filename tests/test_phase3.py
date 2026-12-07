"""Phase 3: 逐镜 TTS 时长锁定、字幕对齐、BGM、时间线与 ffmpeg 三遍合成。"""

from __future__ import annotations

import os

import pytest

import config
from core.models import (
    AudioAsset,
    BGMTrack,
    JobOptions,
    Shot,
    ShotAsset,
    ShotSpec,
    Storyboard,
    StyleBible,
    Timeline,
    Transition,
)
from modules.audio.aligner import build_cues_with_text, write_ass, write_srt
from modules.audio.bgm_generator import BGMGenerator
from modules.audio.tts_generator import ShotTTSGenerator
from modules.editing.composer import FFmpegComposer
from modules.editing.ffmpeg_utils import media_duration, stream_summary
from modules.editing.timeline import TimelineBuilder
from modules.video.mock_provider import MockVideoProvider
from utils.file_manager import FileManager


JOB_ID = "j20260101_000000_abc123"


@pytest.fixture()
def job_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setattr(config, "BGM_DIR", str(tmp_path / "bgm"))
    monkeypatch.setattr(config, "FONTS_DIR", str(tmp_path / "fonts"))
    monkeypatch.setattr(config, "VIDEO_DURATION_MIN", 7)
    monkeypatch.setattr(config, "VIDEO_DURATION_MAX", 15)
    monkeypatch.setattr(config, "OUTPUT_MODE", "native720")
    monkeypatch.setattr(config, "BGM_ENABLED", True)
    monkeypatch.setattr(config, "SUBTITLE_ENABLED", True)
    job_dir = FileManager.job_dir(JOB_ID)
    return job_dir


def _storyboard(shots: int = 3, duration: float = 3.0) -> Storyboard:
    return Storyboard(
        job_id=JOB_ID,
        theme="中国茶文化",
        languages=["zh"],
        shot_count=shots,
        target_duration_s=shots * duration,
        style_bible=StyleBible(
            visual_style="cinematic ink-wash documentary",
            palette="青绿米白",
            lighting="soft side light",
            lens="50mm",
            era="traditional China",
            texture="authentic",
            negative_prompt="modern clothing, anime, text",
            culture_constraints=["no Japanese tea ceremony"],
        ),
        shots=[
            Shot(
                index=i + 1,
                duration_s=duration,
                narration={"zh": f"第{i + 1}镜：茶烟升起，山水入画。"},
                visual_description="tea steam rising",
                video_prompt="steam rises from a Chinese tea cup, camera slowly pushes in",
                transition=Transition(type="cut" if i == 0 else "fade",
                                      duration_s=0 if i == 0 else 0.5),
            )
            for i in range(shots)
        ],
    )


def _mock_shot_assets(job_dir: str, count: int, seconds: int = 3) -> dict[int, ShotAsset]:
    provider = MockVideoProvider()
    assets: dict[int, ShotAsset] = {}
    for i in range(1, count + 1):
        out = os.path.join(job_dir, "shots", f"s{i:02d}.mp4")
        spec = ShotSpec(
            job_id=JOB_ID, shot_id=f"s{i:02d}", prompt="tea steam",
            mode="text", seconds=seconds, size="720P", aspect_ratio="9:16",
        )
        ref = provider.submit(spec)
        status = provider.poll(ref)
        provider.fetch_result(ref, out, status)
        assets[i] = ShotAsset(
            shot_index=i, shot_id=f"s{i:02d}", status="succeeded",
            provider="mock", model=provider.model, video_path=out,
            duration_s=media_duration(out),
        )
    return assets


def test_bgm_procedural_generates_audio(job_env):
    gen = BGMGenerator()
    track = gen.generate("宁静", 9.0, job_env, mode="procedural", seed=7)
    assert track.path and os.path.isfile(track.path)
    assert track.source_type == "procedural"
    assert media_duration(track.path) >= 8.0


def test_lock_durations_uses_longest_language():
    storyboard = _storyboard(3, 3.0)
    audio = {
        "zh": {1: AudioAsset(shot_index=1, duration_s=2.1),
               2: AudioAsset(shot_index=2, duration_s=3.7),
               3: AudioAsset(shot_index=3, duration_s=1.0)},
        "en": {1: AudioAsset(shot_index=1, duration_s=2.8),
               2: AudioAsset(shot_index=2, duration_s=2.0),
               3: AudioAsset(shot_index=3, duration_s=1.2)},
    }
    warnings = ShotTTSGenerator.lock_durations(storyboard, audio)
    assert warnings == []
    assert [s.duration_s for s in storyboard.ordered_shots()] == [4.0, 5.0, 4.0]


def test_aligner_cues_stay_inside_shot_window(job_env):
    storyboards = _storyboard(2, 4.0)
    entries = [
        type("E", (), {"shot_index": 1, "start_s": 0.0, "duration_s": 4.0})(),
        type("E", (), {"shot_index": 2, "start_s": 3.5, "duration_s": 4.0})(),
    ]
    audio = {
        1: AudioAsset(shot_index=1, path="a", duration_s=3.2),
        2: AudioAsset(shot_index=2, path="b", duration_s=3.0),
    }
    text = {
        1: "茶烟升起，山水入画，一盏清茗见天地。",
        2: "青瓷映月，松风入盏，千年茶道在指尖流转。",
    }
    cues = build_cues_with_text(audio, text, entries, "zh")
    assert cues
    for cue in cues:
        entry = next(e for e in entries if e.shot_index == cue.shot_index)
        assert entry.start_s - 1e-6 <= cue.start_s < cue.end_s <= entry.start_s + entry.duration_s + 1e-6
    srt = write_srt(cues, os.path.join(job_env, "subtitles", "zh.srt"))
    ass = write_ass(cues, os.path.join(job_env, "subtitles", "zh.ass"), "zh")
    assert os.path.getsize(srt) > 0 and os.path.getsize(ass) > 0


def test_timeline_computes_xfade_overlap(job_env):
    storyboard = _storyboard(3, 3.0)
    assets = _mock_shot_assets(job_env, 3)
    timeline = TimelineBuilder().build(
        "zh", storyboard, assets, {}, [], None,
        os.path.join(job_env, "out.mp4"), JOB_ID,
    )
    assert timeline.total_duration_s == pytest.approx(8.0, abs=1e-6)
    assert [e.start_s for e in timeline.video_track] == [0.0, 2.5, 5.0]
    assert timeline.video_track[0].transition_in == "cut"
    assert timeline.video_track[1].transition_duration_s == pytest.approx(0.5)


def test_composer_end_to_end(job_env):
    storyboard = _storyboard(3, 3.0)
    assets = _mock_shot_assets(job_env, 3)

    audio_by_shot: dict[int, AudioAsset] = {}
    for i in range(1, 4):
        path = os.path.join(job_env, "audio", "zh", f"s{i:02d}.mp3")
        ShotTTSGenerator._silent_audio(path, 2.2)
        audio_by_shot[i] = AudioAsset(
            shot_index=i, shot_id=f"s{i:02d}", lang="zh", path=path,
            duration_s=media_duration(path), alignment="silent",
        )

    builder = TimelineBuilder()
    prelim = builder.build("zh", storyboard, assets, audio_by_shot, [], None,
                           os.path.join(config.OUTPUT_DIR, "t.mp4"), JOB_ID)
    text_by_shot = {s.index: s.narration_for("zh") for s in storyboard.ordered_shots()}
    cues = build_cues_with_text(audio_by_shot, text_by_shot,
                                prelim.video_track, "zh")
    write_ass(cues, os.path.join(job_env, "subtitles", "zh.ass"), "zh")
    write_srt(cues, os.path.join(job_env, "subtitles", "zh.srt"))

    bgm = BGMGenerator().generate("宁静", prelim.total_duration_s, job_env,
                                  mode="procedural", seed=11)
    timeline = builder.build("zh", storyboard, assets, audio_by_shot, cues, bgm,
                             os.path.join(config.OUTPUT_DIR, "中国茶文化_zh_test.mp4"),
                             JOB_ID)
    builder.save(timeline, JOB_ID)

    out = FFmpegComposer().compose(timeline, storyboard, timeline.output_path)
    assert os.path.isfile(out) and os.path.getsize(out) > 20_000

    summary = stream_summary(out)
    assert summary["has_video"] and summary["has_audio"]
    assert (summary["width"], summary["height"]) == (720, 1280)
    assert summary["fps"] == pytest.approx(24, abs=0.1)
    assert summary["duration_s"] == pytest.approx(8.0, abs=0.25)
    assert os.path.isfile(os.path.join(job_env, "timeline", "zh.timeline.json"))


def test_composer_without_voice_or_bgm_still_has_audio(job_env):
    storyboard = _storyboard(2, 3.0)
    assets = _mock_shot_assets(job_env, 2)
    timeline = TimelineBuilder().build(
        "zh", storyboard, assets, {}, [], None,
        os.path.join(config.OUTPUT_DIR, "silent_zh.mp4"), JOB_ID,
    )
    # 2 镜 × 3s - 0.5s 转场 = 5.5s，低于下限 7s：只告警，不冻结末帧凑时长
    assert timeline.total_duration_s == pytest.approx(5.5, abs=1e-6)
    assert not any(e.padded_hold for e in timeline.video_track)
    out = FFmpegComposer().compose(timeline, storyboard, timeline.output_path)
    summary = stream_summary(out)
    assert summary["has_video"] and summary["has_audio"]
    assert summary["duration_s"] == pytest.approx(timeline.total_duration_s, abs=0.25)
