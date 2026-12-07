"""Phase 0: 配置、模型、ffmpeg、mock provider、任务目录。"""

from __future__ import annotations

import os

import pytest

import config
from core.models import (
    JobOptions,
    Shot,
    ShotSpec,
    Storyboard,
    StyleBible,
    stable_seed,
)
from modules.editing import ffmpeg_utils
from modules.video.mock_provider import MockVideoProvider
from utils.file_manager import FileManager


def test_config_defaults_are_sane():
    assert config.SHOT_COUNT_DEFAULT == 6
    assert config.SHOT_SECONDS_DEFAULT == 5
    assert config.SHOT_SECONDS_MIN <= config.SHOT_SECONDS_MAX
    assert config.VIDEO_ASPECT_RATIO == "9:16"
    assert config.OUTPUT_WIDTH == 1080 and config.OUTPUT_HEIGHT == 1920
    assert config.MAX_JOB_COST_USD > 0


def test_stable_seed_is_deterministic_and_bounded():
    a = stable_seed("中国茶文化", "v3", 1)
    b = stable_seed("中国茶文化", "v3", 1)
    c = stable_seed("中国茶文化", "v3", 2)
    assert a == b != c
    assert 0 <= a < 2**31


def test_storyboard_roundtrip():
    sb = Storyboard(
        theme="中国茶文化",
        style_bible=StyleBible(visual_style="ink wash", palette="青绿"),
        shots=[
            Shot(index=1, duration_s=5, narration={"zh": "茶"}, video_prompt="tea"),
            Shot(index=2, duration_s=5, narration={"zh": "山"}),
        ],
    )
    data = sb.to_dict()
    assert data["shots"][0]["transition"]["type"] == "fade"
    restored = Storyboard.from_dict(data)
    assert restored.shots[0].narration["zh"] == "茶"
    assert restored.style_bible.palette == "青绿"


def test_job_options_roundtrip():
    opts = JobOptions(languages=["zh", "en"], shot_count=4)
    restored = JobOptions.from_dict(opts.to_dict())
    assert restored.languages == ["zh", "en"]
    assert restored.shot_count == 4


def test_job_dir_rejects_traversal(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", str(tmp_path / "jobs"))
    with pytest.raises(ValueError):
        FileManager.job_dir("../evil")
    with pytest.raises(ValueError):
        FileManager.job_dir("C:\\evil")

    job_id = FileManager.new_job_id()
    path = FileManager.job_dir(job_id)
    for sub in ("shots", "audio", "render", "qc"):
        assert os.path.isdir(os.path.join(path, sub))


def test_ffmpeg_discovery_and_version():
    ffmpeg = ffmpeg_utils.find_ffmpeg()
    assert os.path.isfile(ffmpeg)
    assert "ffmpeg" in ffmpeg_utils.ffmpeg_version().lower()


def test_mock_provider_generates_dynamic_clip(tmp_path):
    provider = MockVideoProvider()
    spec = ShotSpec(
        job_id="jtest",
        shot_id="s01",
        prompt="test",
        mode="text",
        seconds=2,
        size="360P",
        aspect_ratio="9:16",
        seed=123,
    )
    provider.validate(spec)
    ref = provider.submit(spec)
    status = provider.poll(ref)
    assert status.state == "completed"

    dest = str(tmp_path / "s01.mp4")
    result = provider.fetch_result(ref, dest, status)
    assert os.path.getsize(dest) > 10_000
    summary = ffmpeg_utils.stream_summary(dest)
    assert summary["has_video"] is True
    assert summary["width"] == 360 and summary["height"] == 640
    assert summary["duration_s"] >= 1.0
    assert result.cost_usd == 0.0
    assert result.provider == "mock"


def test_mock_provider_failure_injection():
    provider = MockVideoProvider(fail_first_n=1)
    spec = ShotSpec(job_id="j", shot_id="s01", prompt="x", mode="text",
                    seconds=1, size="360P", seed=1)
    with pytest.raises(Exception):
        provider.submit(spec)
    ref = provider.submit(spec)
    assert ref.task_id


def test_provider_cache_key_is_stable_and_sensitive():
    provider = MockVideoProvider()
    spec = ShotSpec(prompt="a", mode="text", seconds=5, size="720P", seed=7)
    k1 = provider.cache_key(spec)
    k2 = provider.cache_key(spec)
    spec.seed = 8
    k3 = provider.cache_key(spec)
    assert k1 == k2 != k3
    assert len(k1) == 64
