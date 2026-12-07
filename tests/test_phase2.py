"""Phase 2: Agnes payload、缓存、预算、逐镜生成、重试与降级。"""

from __future__ import annotations

import os

import pytest

import config
from core.errors import ProviderQuotaError, RateLimitError
from core.models import JobOptions, Shot, ShotSpec, Storyboard, StyleBible, Transition
from jobs.budget import BudgetLedger
from modules.editing.ffmpeg_utils import run_ffmpeg, stream_summary
from modules.video.agnes_provider import AgnesVideoProvider
from modules.video.base import ProviderStatus
from modules.video.cache import VideoCache
from modules.video.generator import ShotVideoGenerator
from modules.video.keyframe_motion import KeyframeMotionProvider
from modules.video.mock_provider import MockVideoProvider


def _storyboard(shots=3, theme="中国茶文化"):
    return Storyboard(
        job_id="jtest",
        theme=theme,
        languages=["zh"],
        shot_count=shots,
        target_duration_s=shots * 2,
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
                duration_s=2,
                narration={"zh": f"第{i + 1}镜"},
                visual_description="tea steam",
                video_prompt="steam rises from a Chinese tea cup, camera slowly pushes in",
                transition=Transition(type="cut" if i == 0 else "fade", duration_s=0 if i == 0 else 0.3),
            )
            for i in range(shots)
        ],
    )


def test_agnes_provider_constructs_from_registry(monkeypatch):
    from modules.video.registry import get_provider
    monkeypatch.setattr(config, "AGNES_API_KEY", "test-key")
    monkeypatch.setattr(config, "AGNES_VIDEO_MODEL", "agnes-video-2.5-flash")
    provider = get_provider("agnes")
    assert provider.name == "agnes"
    assert provider.model == "agnes-video-2.5-flash"
    assert provider.api_key == "test-key"


def test_agnes_payload_contains_required_fields():
    provider = AgnesVideoProvider(api_key="test", model="agnes-video-2.5-flash")
    spec = ShotSpec(
        prompt="tea", mode="text", seconds=6, size="720P",
        aspect_ratio="9:16", seed=42, negative_prompt="bad",
    )
    payload = provider._payload(spec)
    assert payload["model"] == "agnes-video-2.5-flash"
    assert payload["seconds"] == "6"
    assert payload["size"] == "720P"
    assert payload["aspect_ratio"] == "9:16"
    assert payload["n"] == 1
    assert payload["seed"] == 42
    # Agnes 拒绝 negative_prompt 字段；负向约束必须并入 prompt。
    assert "negative_prompt" not in payload
    assert "bad" in payload["prompt"]
    assert set(payload) <= {
        "model", "prompt", "mode", "seconds", "size", "aspect_ratio", "n",
        "seed", "first_frame", "last_frame", "images", "audios",
    }


def test_agnes_requires_public_urls():
    provider = AgnesVideoProvider(api_key="test")
    spec = ShotSpec(prompt="tea", mode="keyframe", seconds=5, size="720P",
                    first_frame_url="C:/local/key.png")
    with pytest.raises(Exception):
        provider.validate(spec)


def test_agnes_queue_full_is_retryable_rate_limit():
    provider = AgnesVideoProvider(api_key="test")

    class FakeResponse:
        status_code = 500
        headers = {}

        @staticmethod
        def json():
            return {"error": {"message": "video queue is full, please retry later"}}

        text = ""

    error = provider._classify(FakeResponse(), "Agnes 提交")
    assert isinstance(error, RateLimitError)
    assert error.retryable
    assert error.retry_after_sec == 30.0


def test_agnes_insufficient_quota_is_permanent():
    provider = AgnesVideoProvider(api_key="test")

    class FakeResponse:
        status_code = 403
        headers = {}
        text = ""

        @staticmethod
        def json():
            return {
                "code": "insufficient_user_quota",
                "message": "Insufficient user quota, remaining: $0.000000",
            }

    error = provider._classify(FakeResponse(), "Agnes 提交")
    assert isinstance(error, ProviderQuotaError)
    assert not error.retryable
    assert "额度不足" in str(error)


def test_budget_ledger_reserve_settle_release():
    ledger = BudgetLedger(limit_usd=1.0)
    entry = ledger.reserve(0.3, item="s01")
    assert ledger.available_usd == pytest.approx(0.7)
    ledger.settle(entry, 0.25)
    assert ledger.spent_usd == pytest.approx(0.25)
    assert ledger.reserved_usd == 0

    entry2 = ledger.reserve(0.2, item="s02")
    ledger.release(entry2)
    assert ledger.reserved_usd == 0
    with pytest.raises(Exception):
        ledger.reserve(5.0, item="too_much")


def test_video_cache_put_get(tmp_path):
    cache = VideoCache(root=str(tmp_path), ttl_days=1)
    src = tmp_path / "src.mp4"
    run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=size=160x284:rate=24:duration=1",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", str(src)], timeout=60)
    key = "a" * 64
    assert cache.put(key, str(src), duration_sec=1.0)
    hit = cache.get(key)
    assert hit and os.path.getsize(hit) > 1000
    dest = tmp_path / "dest.mp4"
    assert cache.promote(key, str(dest))
    assert dest.exists()


def test_shot_generator_mock_end_to_end(tmp_path):
    job_dir = str(tmp_path / "job")
    os.makedirs(os.path.join(job_dir, "shots"), exist_ok=True)
    options = JobOptions(shot_count=3, shot_seconds=2, languages=["zh"],
                         cache_enabled=True, max_provider_attempts=2)
    ledger = BudgetLedger(limit_usd=1.0)
    generator = ShotVideoGenerator(
        MockVideoProvider(), cache=VideoCache(root=str(tmp_path / "cache")),
        ledger=ledger, concurrency=2,
    )
    assets = generator.generate(_storyboard(), options, job_dir)
    assert len(assets) == 3
    assert all(a.status == "succeeded" for a in assets)
    assert all(os.path.getsize(a.video_path) > 10_000 for a in assets)
    assert all(stream_summary(a.video_path)["has_video"] for a in assets)
    assert os.path.exists(os.path.join(job_dir, "shots", "s01.provider.json"))


def test_shot_generator_cache_hit_second_run(tmp_path):
    job_dir = str(tmp_path / "job")
    os.makedirs(os.path.join(job_dir, "shots"), exist_ok=True)
    options = JobOptions(shot_count=2, shot_seconds=2, languages=["zh"],
                         cache_enabled=True, max_provider_attempts=1)
    cache = VideoCache(root=str(tmp_path / "cache"))
    gen1 = ShotVideoGenerator(MockVideoProvider(), cache=cache,
                              ledger=BudgetLedger(limit_usd=1.0), concurrency=2)
    gen1.generate(_storyboard(shots=2), options, job_dir)

    gen2 = ShotVideoGenerator(MockVideoProvider(), cache=cache,
                              ledger=BudgetLedger(limit_usd=1.0), concurrency=2)
    assets = gen2.generate(_storyboard(shots=2), options, job_dir)
    assert all(a.cache_hit for a in assets)
    assert all(a.status == "cached" for a in assets)
    assert all(a.cost_usd == 0 for a in assets)


def test_shot_generator_retries_transient_failure(tmp_path):
    job_dir = str(tmp_path / "job")
    os.makedirs(os.path.join(job_dir, "shots"), exist_ok=True)
    options = JobOptions(shot_count=1, shot_seconds=1, languages=["zh"],
                         cache_enabled=False, max_provider_attempts=2)
    generator = ShotVideoGenerator(
        MockVideoProvider(fail_first_n=1), cache=VideoCache(root=str(tmp_path / "cache"), enabled=False),
        ledger=BudgetLedger(limit_usd=1.0), concurrency=1,
    )
    assets = generator.generate(_storyboard(shots=1), options, job_dir)
    assert assets[0].status == "succeeded"
    assert assets[0].attempts == 2


def test_shot_generator_resumes_existing_provider_task(tmp_path):
    from core.models import ShotAsset
    from modules.video.base import VideoResult

    class ResumeOnlyProvider(MockVideoProvider):
        def __init__(self):
            super().__init__()
            self.submit_calls = 0

        def submit(self, spec):
            self.submit_calls += 1
            raise AssertionError("恢复任务时不应重新提交")

        def poll(self, ref):
            assert ref.task_id == "remote-task-1"
            return ProviderStatus(state="completed", progress=1.0,
                                  video_url="mock://remote-task-1")

        def fetch_result(self, ref, dest_path, status=None):
            run_ffmpeg([
                "-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=24:duration=1",
                "-t", "1", "-an", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", dest_path,
            ], timeout=60)
            return VideoResult(
                video_path=dest_path, source_url="mock://remote-task-1",
                provider="mock", model=self.model, task_id=ref.task_id,
                duration_s=1.0, cost_usd=0.02, raw={"recovered": True},
            )

    job_dir = str(tmp_path / "job")
    os.makedirs(os.path.join(job_dir, "shots"), exist_ok=True)
    options = JobOptions(shot_count=1, shot_seconds=1, languages=["zh"],
                         cache_enabled=False, max_provider_attempts=1)
    provider = ResumeOnlyProvider()
    ledger = BudgetLedger(limit_usd=1.0)
    generator = ShotVideoGenerator(
        provider, cache=VideoCache(root=str(tmp_path / "cache"), enabled=False),
        ledger=ledger, concurrency=1,
    )
    asset = generator.generate(
        _storyboard(shots=1), options, job_dir,
        resumable={1: ShotAsset(shot_index=1, shot_id="s01", status="queued",
                                provider="mock", provider_task_id="remote-task-1")},
    )[0]
    assert provider.submit_calls == 0
    assert asset.status == "succeeded"
    assert asset.provider_task_id == "remote-task-1"
    assert ledger.spent_usd == pytest.approx(0.02)
    assert stream_summary(asset.video_path)["has_video"]


def test_keyframe_motion_provider_generates_degraded_clip(tmp_path):
    keyframe = str(tmp_path / "key.png")
    run_ffmpeg(["-f", "lavfi", "-i", "color=c=#335544:s=720x1280",
                "-frames:v", "1", keyframe], timeout=60)
    spec = ShotSpec(shot_id="s01", seconds=2, size="720P",
                    keyframe_local_path=keyframe)
    provider = KeyframeMotionProvider()
    ref = provider.submit(spec)
    status = provider.poll(ref)
    dest = str(tmp_path / "degraded.mp4")
    result = provider.fetch_result(ref, dest, status)
    assert os.path.exists(dest)
    assert stream_summary(dest)["has_video"]
    assert result.raw.get("degraded") is True
    assert result.cost_usd == 0.0
