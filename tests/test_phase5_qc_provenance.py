"""Phase 5 QC：provenance / license 可追溯性检查。"""

from __future__ import annotations

from core.models import BGMTrack, Timeline, TimelineVideoEntry
from modules.qc.quality_checker import QualityChecker


def _timeline(with_bgm: bool = True) -> Timeline:
    return Timeline(
        language="zh",
        video_track=[
            TimelineVideoEntry(shot_index=1, shot_id="s01", path="s01.mp4",
                               start_s=0.0, duration_s=4.0),
        ],
        bgm=(BGMTrack(path="bgm.wav", source_type="procedural",
                      license="procedural (no third-party rights)")
             if with_bgm else None),
    )


def _provenance(bgm_license: str = "procedural (no third-party rights)") -> dict:
    return {
        "job_id": "j20260101_120000_abc123",
        "theme": "中国茶文化",
        "generated_at": "2026-01-01T12:00:00",
        "provider": "mock",
        "model": "mock",
        "shots": [{
            "shot_id": "s01", "provider": "mock", "mode": "text",
            "source_type": "generated", "license": "AI-generated; provider terms apply",
        }],
        "bgm": {"source_type": "procedural", "license": bgm_license,
                "attribution": ""},
        "ai_disclosure": "本视频由 AI 生成",
    }


def test_provenance_complete_passes():
    check = QualityChecker().check_provenance(_provenance(), _timeline())
    assert check.status == "pass", check.detail
    assert check.metrics["shot_count"] == 1


def test_missing_bgm_license_blocks():
    check = QualityChecker().check_provenance(
        _provenance("none"), _timeline()
    )
    assert check.status == "fail"
    assert check.severity == "blocking"
    assert "license" in check.detail


def test_missing_provenance_blocks():
    check = QualityChecker().check_provenance(None, _timeline())
    assert check.status == "fail"
    assert check.severity == "blocking"


def test_missing_ai_disclosure_warns():
    data = _provenance()
    data["ai_disclosure"] = ""
    check = QualityChecker().check_provenance(data, _timeline())
    assert check.status == "warn"
    assert "AI" in check.detail


def test_no_bgm_is_warning_not_blocking():
    data = _provenance()
    data["bgm"] = {}
    check = QualityChecker().check_provenance(data, _timeline(with_bgm=False))
    assert check.status == "warn"
