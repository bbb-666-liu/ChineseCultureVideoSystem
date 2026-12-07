"""Phase 4: SQLite 任务队列、Worker、恢复与 Pipeline 编排。"""

from __future__ import annotations

import os
import time

import pytest

import config
import jobs.pipeline as pipeline_module
from core.models import (
    AudioAsset,
    Job,
    JobOptions,
    Shot,
    Storyboard,
    StyleBible,
    Transition,
    now_iso,
)
from jobs.manager import JobManager
from jobs.pipeline import Pipeline
from jobs.recovery import JobRecovery
from jobs.store import JobStore
from modules.audio.tts_generator import ShotTTSGenerator
from utils.file_manager import FileManager


JOB_ID = "j20260101_120000_def456"


@pytest.fixture()
def phase4_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setattr(config, "OUTPUT_DIR", str(tmp_path / "output"))
    monkeypatch.setattr(config, "BGM_DIR", str(tmp_path / "bgm"))
    monkeypatch.setattr(config, "FONTS_DIR", str(tmp_path / "fonts"))
    monkeypatch.setattr(config, "VIDEO_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(config, "OUTPUT_MODE", "native720")
    monkeypatch.setattr(config, "VIDEO_DURATION_MIN", 9)
    monkeypatch.setattr(config, "VIDEO_DURATION_MAX", 20)
    config_dir = tmp_path / "db"
    config_dir.mkdir()
    return str(config_dir / "jobs.db")


def _job(job_id: str = JOB_ID, **option_kwargs) -> Job:
    options = JobOptions(languages=["zh"], provider="mock",
                         cache_enabled=False, bgm_enabled=True, **option_kwargs)
    return Job(job_id=job_id, keyword="中国茶文化", topic="中国茶文化",
               user_id=1, username="tester", options=options,
               artifacts_dir=FileManager.job_dir(job_id))


def test_store_lifecycle_and_claim(tmp_path, phase4_env):
    store = JobStore(phase4_env)
    job = store.create_job(_job("j20260101_120001_aaa111"))
    claimed = store.claim_next("w-test")
    assert claimed and claimed.job_id == job.job_id
    assert claimed.status == "running"
    assert store.claim_next("w-test") is None

    seq = store.append_event(job.job_id, "stage", {"stage": "shots"})
    events = store.get_events(job.job_id, after_seq=seq - 1)
    assert events and events[0]["payload"]["stage"] == "shots"

    store.upsert_shot_job(job.job_id, "s01", status="succeeded",
                          output_path="x.mp4", seed=7, degraded=0)
    shots = store.list_shot_jobs(job.job_id)
    assert shots[0]["status"] == "succeeded" and shots[0]["seed"] == 7

    store.finish_job(job.job_id, "succeeded", progress=100)
    finished = store.get_job(job.job_id)
    assert finished.status == "succeeded" and finished.progress == 100


def test_store_recovery_requeues_stale_running(phase4_env):
    store = JobStore(phase4_env)
    job = store.create_job(_job("j20260101_120002_bbb222"))
    claimed = store.claim_next("w-dead")
    assert claimed
    # 把心跳改成很久以前
    store.update_job(job.job_id, heartbeat_at="2000-01-01T00:00:00+00:00")
    store.upsert_shot_job(job.job_id, "s01", status="running")
    recovered = JobRecovery(store).run_once(stale_sec=60)
    assert job.job_id in recovered
    assert store.get_job(job.job_id).status == "queued"
    assert store.list_shot_jobs(job.job_id)[0]["status"] == "queued"


def test_manager_runs_job_and_marks_degraded(phase4_env, monkeypatch):
    store = JobStore(phase4_env)

    def fake_pipeline(job):
        class Fake:
            def run(self):
                time.sleep(0.1)
                return {
                    "outputs": [],
                    "degraded": True,
                    "manifest": {"degradation_reasons": ["degraded:s02"]},
                }
        return Fake()

    manager = JobManager(store=store, workers=1, pipeline_factory=fake_pipeline)
    manager.start()
    try:
        job = manager.submit("中国茶文化", user_id=1, username="tester",
                             options=JobOptions(languages=["zh"], provider="mock"))
        assert manager.wait_idle(timeout=10)
        record = store.get_job(job.job_id)
        assert record.status == "partially_succeeded"
        assert record.degraded is True
        event_types = [e["event_type"] for e in store.get_events(job.job_id)]
        assert "started" in event_types and "finished" in event_types
    finally:
        manager.stop()


def test_manager_cancel_queued_job(phase4_env):
    store = JobStore(phase4_env)
    manager = JobManager(store=store, workers=1,
                         pipeline_factory=lambda job: None)
    job = manager.submit("中国茶文化", options=JobOptions(provider="mock"))
    # 未启动 worker，任务保持 queued
    assert manager.cancel(job.job_id)
    assert store.get_job(job.job_id).status == "cancelled"
    assert manager.retry(job.job_id) is True
    assert store.get_job(job.job_id).status == "queued"


def _fake_storyboard(job_id: str, count: int = 3) -> Storyboard:
    return Storyboard(
        job_id=job_id, theme="中国茶文化", languages=["zh"],
        shot_count=count, target_duration_s=count * 4,
        style_bible=StyleBible(
            visual_style="cinematic ink-wash documentary",
            palette="青绿米白", lighting="soft light", lens="50mm",
            era="traditional China", texture="authentic",
            negative_prompt="modern clothing, anime, text",
            culture_constraints=["no Japanese tea ceremony"],
        ),
        shots=[
            Shot(
                index=i + 1, duration_s=5,
                narration={"zh": "茶烟升起，一盏清茗见天地。"},
                visual_description="tea steam",
                video_prompt="steam rises from a Chinese tea cup, slow push in",
                transition=Transition(type="cut" if i == 0 else "fade",
                                      duration_s=0 if i == 0 else 0.5),
            )
            for i in range(count)
        ],
    )


def test_pipeline_end_to_end_with_mock_provider(phase4_env, monkeypatch):
    store = JobStore(phase4_env)
    job = _job("j20260101_120003_ccc333", shot_count=3, shot_seconds=4)
    store.create_job(job)
    job = store.claim_next("w-pipeline-test")

    storyboard = _fake_storyboard(job.job_id, 3)
    monkeypatch.setattr(pipeline_module.StoryboardGenerator, "generate",
                        lambda self, theme, options, job_id, knowledge=None: storyboard)
    monkeypatch.setattr(pipeline_module.StoryboardGenerator, "load",
                        staticmethod(lambda job_id: (None, None)))

    def fake_tts(self, storyboard, job_dir, progress_cb=None):
        result = {"zh": {}}
        for shot in storyboard.ordered_shots():
            path = os.path.join(job_dir, "audio", "zh", f"{shot.shot_id}.mp3")
            ShotTTSGenerator._silent_audio(path, 2.0)
            result["zh"][shot.index] = AudioAsset(
                shot_index=shot.index, shot_id=shot.shot_id, lang="zh",
                path=path, duration_s=2.0, alignment="silent",
            )
        if progress_cb:
            progress_cb({"done": 3, "total": 3, "lang": "zh", "shot_id": "s03"})
        return result

    monkeypatch.setattr(ShotTTSGenerator, "synthesize_all", fake_tts)

    pipeline = Pipeline(store, job)
    result = pipeline.run()
    assert result["outputs"] and os.path.isfile(result["outputs"][0])
    assert os.path.getsize(result["outputs"][0]) > 20_000

    record = store.get_job(job.job_id)
    assert record.status == "running"  # manager 负责置为最终状态
    assert record.progress == 100
    assert record.output_files
    assert record.qc_report_id
    qc = store.get_qc(record.qc_report_id)
    assert qc is not None
    assert qc["passed"] is True
    check_ids = {c["check_id"] for c in qc["checks"]}
    assert {"zh.container", "zh.spec", "zh.dynamic", "zh.loudness",
            "zh.av_sync", "zh.subtitles"} <= check_ids
    assert os.path.isfile(os.path.join(job.artifacts_dir, "manifest.json"))
    assert os.path.isfile(os.path.join(job.artifacts_dir, "provenance.json"))
    shot_rows = store.list_shot_jobs(job.job_id)
    assert len(shot_rows) == 3
    assert all(row["status"] in {"succeeded", "cached"} for row in shot_rows)
