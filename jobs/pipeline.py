"""
jobs/pipeline.py — 九阶段镜头级视频流水线

知识检索 → 结构化分镜 → 逐镜 TTS 时长锁定 → 逐镜视频生成 →
字幕对齐 → 四轨时间线 → ffmpeg 三遍合成 → 基础 QC → 输出/清单。

任务通过 JobStore 持久化；本模块只负责执行一个 Job，不处理队列调度。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from typing import Any

import config
from core.errors import JobCancelledError, PipelineError
from core.models import (
    BGMTrack,
    Job,
    JobOptions,
    QCReport,
    QCCheck,
    ShotAsset,
    SubtitleCue,
    now_iso,
)
from modules.audio.aligner import build_cues_with_text, write_ass, write_srt
from modules.audio.bgm_generator import BGMGenerator
from modules.audio.tts_generator import ShotTTSGenerator
from modules.culture.knowledge_base import CultureKnowledgeBase
from modules.editing.composer import FFmpegComposer
from modules.editing.ffmpeg_utils import make_thumbnail
from modules.editing.timeline import TimelineBuilder
from modules.qc.quality_checker import QualityChecker, load_timeline
from modules.script.storyboard_generator import StoryboardGenerator
from modules.video.cache import VideoCache
from modules.video.generator import ShotVideoGenerator
from modules.video.registry import get_provider
from jobs.budget import BudgetLedger, estimate_job_cost
from jobs.store import JobStore
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)

STAGE_PROGRESS = {
    "intake": 0,
    "knowledge": 5,
    "storyboard": 15,
    "prepare": 25,
    "shots": 35,
    "timeline": 78,
    "compose": 85,
    "qc": 96,
    "publish": 99,
    "done": 100,
}


class Pipeline:
    def __init__(self, store: JobStore, job: Job):
        self.store = store
        self.job = job
        self.options: JobOptions = job.options
        self.job_dir = FileManager.job_dir(job.job_id)
        self.deadline = time.monotonic() + max(60, self.options.job_deadline_sec)
        self._stage = "intake"
        self._degraded_reasons: list[str] = []
        self._provenance: dict | None = None
        self._shot_total = max(1, self.options.shot_count)
        self._shots_done = 0

    # ---------------- 入口 ----------------
    def run(self) -> dict:
        try:
            knowledge = self._stage_knowledge()
            storyboard = self._stage_storyboard(knowledge)
            self._check_deadline()

            audio_by_lang = self._stage_tts(storyboard)
            ShotTTSGenerator.lock_durations(storyboard, audio_by_lang)
            self._save_storyboard(storyboard, knowledge)

            shot_assets = self._stage_shots(storyboard)
            self._check_deadline()

            outputs = self._stage_render(storyboard, shot_assets, audio_by_lang)
            qc = self._stage_qc(outputs, shot_assets, storyboard)
            manifest = self._stage_publish(storyboard, shot_assets, outputs, qc)

            self._emit("done", progress=100, **{
                "outputs": outputs,
                "degraded": bool(self._degraded_reasons),
                "cost_usd": round(self._cost_usd(), 4),
            })
            self.store.update_job(
                self.job.job_id,
                stage="done",
                progress=100,
                degraded=bool(self._degraded_reasons),
                degradation_reasons=self._degraded_reasons,
                cost_usd=self._cost_usd(),
                output_files=outputs,
                qc_report_id=qc.qc_report_id,
                artifacts_dir=self.job_dir,
                error_code="",
                error_msg="",
            )
            return {"outputs": outputs, "manifest": manifest, "qc": qc.to_dict(),
                    "degraded": bool(self._degraded_reasons)}
        except JobCancelledError:
            self.store.update_job(self.job.job_id, error_code="cancelled",
                                  error_msg="用户取消")
            self._emit("cancelled")
            raise
        except PipelineError as exc:
            self.store.update_job(self.job.job_id, error_code=exc.code,
                                  error_msg=str(exc))
            self._emit("error", code=exc.code, message=str(exc))
            raise
        except Exception as exc:  # 未知异常
            logger.exception("任务 %s 失败", self.job.job_id)
            self.store.update_job(self.job.job_id, error_code="internal_error",
                                  error_msg=str(exc)[:800])
            self._emit("error", code="internal_error", message=str(exc)[:800])
            raise

    # ---------------- 阶段 1：知识 ----------------
    def _stage_knowledge(self):
        self._enter("knowledge")
        knowledge = CultureKnowledgeBase().retrieve(self.job.keyword)
        FileManager.atomic_write_json(
            os.path.join(self.job_dir, "knowledge.json"), knowledge
        )
        self._emit("knowledge", progress=STAGE_PROGRESS["knowledge"],
                   matched=knowledge.matched, topic_id=knowledge.topic_id,
                   needs_review=knowledge.needs_review)
        if knowledge.needs_review:
            self._degraded_reasons.append("knowledge_needs_review")
        return knowledge

    # ---------------- 阶段 2：分镜 ----------------
    def _stage_storyboard(self, knowledge):
        self._enter("storyboard")
        existing = None
        if self.job.attempts > 1:
            existing, _ = StoryboardGenerator.load(self.job.job_id)
        if existing and existing.shots:
            logger.info("断点续跑：复用已有分镜 %s", self.job.job_id)
            storyboard = existing
        else:
            generator = StoryboardGenerator()
            storyboard = generator.generate(
                self.job.keyword, self.options, self.job.job_id, knowledge
            )

        fact_status = "not_run"
        if config.FACT_CHECK_ENABLED:
            from modules.culture.fact_checker import FactChecker
            fact = FactChecker().check(storyboard, knowledge)
            fact_status = fact.status
            if fact.status == "fail":
                raise PipelineError(
                    "事实核查未通过: " + "; ".join(
                        str(i.get("detail") or i.get("claim") or i)
                        for i in fact.issues[:5]
                    ),
                    code="fact_check_failed",
                )
            if fact.status == "warn":
                self._degraded_reasons.append("fact_check_warn")

        self._save_storyboard(storyboard, knowledge)
        self._emit("storyboard", progress=STAGE_PROGRESS["storyboard"],
                   shot_count=len(storyboard.shots),
                   needs_review=storyboard.needs_review,
                   fact_check=fact_status,
                   theme=storyboard.theme)
        if storyboard.needs_review:
            self._degraded_reasons.append("storyboard_needs_review")
        return storyboard

    def _save_storyboard(self, storyboard, knowledge) -> None:
        StoryboardGenerator.save(storyboard, knowledge, self.job.job_id)

    # ---------------- 阶段 3：TTS ----------------
    def _stage_tts(self, storyboard):
        self._enter("prepare")
        tts = ShotTTSGenerator()
        total = max(1, len(storyboard.shots) * max(1, len(storyboard.languages)))

        def on_tts(event: dict) -> None:
            done = int(event.get("done") or 0)
            progress = STAGE_PROGRESS["prepare"] + \
                (STAGE_PROGRESS["shots"] - STAGE_PROGRESS["prepare"]) * done / total
            self._emit("tts", progress=round(progress, 2), **{
                k: event.get(k) for k in
                ("lang", "shot_index", "shot_id", "duration_s", "alignment", "error")
            })

        audio_by_lang = tts.synthesize_all(storyboard, self.job_dir, on_tts)
        self._emit("tts_done", progress=STAGE_PROGRESS["shots"] - 1,
                   languages=list(audio_by_lang.keys()))
        return audio_by_lang

    # ---------------- 阶段 4：逐镜视频 ----------------
    def _stage_shots(self, storyboard) -> dict[int, ShotAsset]:
        self._enter("shots")
        provider_name = self.options.provider or config.VIDEO_PROVIDER
        provider = get_provider(provider_name)
        health = provider.health()
        if not health.healthy:
            raise PipelineError(f"视频 Provider 不可用: {health.detail}",
                                code="provider_unavailable")

        cache = VideoCache(config.VIDEO_CACHE_DIR, config.CACHE_TTL_DAYS,
                           bool(self.options.cache_enabled))
        ledger = BudgetLedger(self.job.job_id, self.options.budget_usd)

        # 先还原已完成镜头，避免把成功状态覆盖回 queued
        existing = self.store.existing_assets(self.job.job_id)
        if existing:
            self._shots_done = len(existing)

        # 纯文生视频：所有镜头直接走 mode=text，不再生成参考图/关键帧。
        # 记录镜头计划（mode/seed/seconds），便于 UI 与断点续跑。
        for shot in storyboard.ordered_shots():
            spec = ShotVideoGenerator(provider).build_spec(
                storyboard, shot, self.options, self.job_dir,
            )
            previous = existing.get(shot.index)
            self.store.upsert_shot_job(
                self.job.job_id, shot.shot_id,
                provider=provider_name, mode=spec.mode, seed=spec.seed,
                requested_seconds=spec.seconds,
                status=previous.status if previous else "queued",
                max_attempts=self.options.max_provider_attempts,
            )

        def on_shot(event: dict) -> None:
            status = event.get("status")
            shot_id = event.get("shot_id", "")
            if status in {"succeeded", "cached", "degraded", "failed"} and \
                    event.get("progress", 0) >= 1.0:
                self._shots_done = min(self._shot_total, self._shots_done + 1)
            span = STAGE_PROGRESS["timeline"] - STAGE_PROGRESS["shots"]
            progress = STAGE_PROGRESS["shots"] + span * min(
                self._shots_done, self._shot_total
            ) / self._shot_total
            self._emit("shot", progress=round(progress, 2), **{
                k: event.get(k) for k in
                ("shot_index", "shot_id", "status", "attempt", "degraded",
                 "cache_hit", "error")
            })
            if status in {"succeeded", "cached", "degraded", "failed", "running"}:
                extra = {}
                task_id = event.get("provider_task_id") or ""
                if task_id:
                    extra["provider_task_id"] = task_id
                self.store.update_shot_job(
                    self.job.job_id, shot_id, status=status,
                    attempts=int(event.get("attempt") or 0),
                    degraded=bool(event.get("degraded")),
                    error_msg=(event.get("error") or "")[:500], **extra,
                )

        generator = ShotVideoGenerator(
            provider, cache=cache, ledger=ledger,
            concurrency=config.VIDEO_CONCURRENCY,
            progress_cb=on_shot,
            cancel_cb=lambda: self.store.is_cancel_requested(self.job.job_id),
        )
        assets = generator.generate(
            storyboard, self.options, self.job_dir,
            existing=existing,
            resumable=self.store.resumable_shots(self.job.job_id),
        )
        by_index = {a.shot_index: a for a in assets}

        failed: list[str] = []
        degraded: list[str] = []
        for asset in assets:
            if asset.status in {"succeeded", "cached", "degraded"}:
                output_path = asset.video_path
            else:
                output_path = ""
            self.store.update_shot_job(
                self.job.job_id, asset.shot_id, status=asset.status,
                mode=asset.mode, provider=asset.provider,
                provider_task_id=asset.provider_task_id,
                seed=asset.seed, attempts=asset.attempts,
                degraded=asset.degraded, cost_usd=asset.cost_usd,
                output_path=output_path, error_msg=asset.error[:500],
            )
            if asset.status == "failed":
                failed.append(asset.shot_id)
            if asset.degraded:
                degraded.append(asset.shot_id)

        # 成本入库
        for entry in ledger.entries:
            self.store.record_cost(
                self.job.job_id, stage="shots", provider=provider_name,
                item=entry.item, units=entry.settled_usd / max(1e-9, config.VIDEO_PRICE_PER_SECOND),
                unit_price_usd=config.VIDEO_PRICE_PER_SECOND,
                amount_usd=entry.settled_usd or entry.reserved_usd,
                reserved=False,
            )
        self.store.update_job(self.job.job_id, cost_usd=self._cost_usd(),
                              estimated_cost_usd=estimate_job_cost(
                                  self.options.shot_count,
                                  self.options.shot_seconds,
                                  self.options.max_provider_attempts))

        if failed:
            raise PipelineError(
                f"镜头生成失败且无法降级: {', '.join(failed)}", code="shot_failed"
            )

        degraded_ratio = len(degraded) / max(1, len(assets))
        if degraded_ratio > config.MAX_DEGRADED_RATIO:
            raise PipelineError(
                f"降级镜头比例 {degraded_ratio:.0%} 超过上限 "
                f"{config.MAX_DEGRADED_RATIO:.0%}", code="degraded_ratio_exceeded"
            )
        if degraded:
            self._degraded_reasons.extend(f"degraded:{s}" for s in degraded)

        self._emit("shots_done", progress=STAGE_PROGRESS["timeline"] - 1,
                   total=len(assets), degraded=degraded)
        return by_index

    # ---------------- 阶段 5/6/7：字幕、时间线、合成 ----------------
    def _stage_render(self, storyboard, shot_assets: dict[int, ShotAsset],
                      audio_by_lang: dict[str, dict]) -> list[str]:
        self._enter("timeline")
        builder = TimelineBuilder()
        languages = list(storyboard.languages)

        # 先用首语种估算总时长，生成共享 BGM
        first_lang = languages[0]
        prelim = builder.build(
            first_lang, storyboard, shot_assets, audio_by_lang.get(first_lang, {}),
            [], None, "", self.job.job_id,
        )
        bgm = self._make_bgm(storyboard, prelim.total_duration_s)

        outputs: list[str] = []
        for i, lang in enumerate(languages):
            if self.store.is_cancel_requested(self.job.job_id):
                raise JobCancelledError("任务取消")
            audio = audio_by_lang.get(lang, {})
            output_path = FileManager.get_job_output_path(
                self.job.keyword, lang, self.job.job_id
            )
            prelim_lang = builder.build(
                lang, storyboard, shot_assets, audio, [], None,
                output_path, self.job.job_id,
            )
            text_by_shot = {
                s.index: s.narration_for(lang) for s in storyboard.ordered_shots()
            }
            cues = build_cues_with_text(
                audio, text_by_shot, prelim_lang.video_track, lang
            )
            self._write_subtitles(cues, lang)

            timeline = builder.build(
                lang, storyboard, shot_assets, audio, cues, bgm,
                output_path, self.job.job_id,
            )
            builder.save(timeline, self.job.job_id)
            self._emit("timeline", progress=STAGE_PROGRESS["timeline"],
                       lang=lang, total_duration_s=timeline.total_duration_s,
                       shots=len(timeline.video_track))

            self._enter("compose")
            final = FFmpegComposer().compose(timeline, storyboard, output_path)
            thumb = os.path.join(self.job_dir, "render", f"{lang}.thumb.jpg")
            try:
                make_thumbnail(final, thumb, timestamp_s=min(1.0, timeline.total_duration_s / 3))
            except Exception:
                logger.warning("缩略图生成失败: %s", final, exc_info=True)
            outputs.append(final)
            self._emit("compose", progress=STAGE_PROGRESS["compose"] +
                       (STAGE_PROGRESS["qc"] - STAGE_PROGRESS["compose"]) *
                       (i + 1) / len(languages),
                       lang=lang, output=final)

        return outputs

    def _make_bgm(self, storyboard, duration_s: float) -> BGMTrack | None:
        if not self.options.bgm_enabled or not config.BGM_ENABLED:
            return None
        try:
            return BGMGenerator().generate(
                storyboard.style_bible.palette or "宁静", duration_s,
                self.job_dir, mode=self.options.bgm_mode,
            )
        except Exception:
            logger.warning("BGM 生成失败，成片将不含 BGM", exc_info=True)
            return None

    def _write_subtitles(self, cues: list[SubtitleCue], lang: str) -> None:
        sub_dir = os.path.join(self.job_dir, "subtitles")
        width, height = self._output_size()
        write_srt(cues, os.path.join(sub_dir, f"{lang}.srt"))
        write_ass(cues, os.path.join(sub_dir, f"{lang}.ass"), lang,
                  width=width, height=height)

    @staticmethod
    def _output_size() -> tuple[int, int]:
        if config.OUTPUT_MODE == "native720":
            return 720, 1280
        return config.OUTPUT_WIDTH, config.OUTPUT_HEIGHT

    # ---------------- 阶段 8：质量检查 ----------------
    def _stage_qc(self, outputs: list[str], shot_assets: dict[int, ShotAsset],
                  storyboard) -> QCReport:
        self._enter("qc")
        report = QCReport(job_id=self.job.job_id)
        degraded = [a.shot_id for a in shot_assets.values() if a.degraded]
        report.degraded = bool(degraded)
        expected_w, expected_h = self._output_size()
        checker = QualityChecker()

        # provenance 在 QC 前生成，确保许可信息缺失能阻断发布。
        provenance = self._build_provenance(storyboard, shot_assets)
        self._provenance = provenance
        FileManager.atomic_write_json(
            os.path.join(self.job_dir, "provenance.json"), provenance
        )

        languages = list(storyboard.languages) or ["zh"]
        if not outputs:
            report.checks.append(QCCheck(
                check_id="outputs", name="成片输出", status="fail",
                severity="blocking", detail="没有输出文件",
            ))
            report.blocking_issues.append("没有输出文件")
        for index, output in enumerate(outputs):
            lang = languages[index] if index < len(languages) else ""
            timeline = load_timeline(self.job_dir, lang) if lang else None
            target_duration = float(storyboard.target_duration_s
                                    or self.options.target_total_s)
            padded = ([e.shot_id for e in timeline.video_track if e.padded_hold]
                      if timeline else [])
            try:
                summary = checker.check(
                    output, timeline,
                    expected_width=expected_w, expected_height=expected_h,
                    target_duration_s=target_duration,
                    expected_shots=len(storyboard.shots),
                    degraded_shots=degraded, padded_shots=padded,
                )
            except Exception as exc:
                logger.warning("QC 检查异常: %s", exc, exc_info=True)
                report.checks.append(QCCheck(
                    check_id=f"{lang}.qc_error", name="质量检查异常",
                    status="warn", severity="warn",
                    detail=f"{os.path.basename(output)}: {exc}",
                ))
                report.warnings.append(f"{os.path.basename(output)}: QC 检查异常")
                continue
            for check in summary.checks:
                check.check_id = f"{lang}.{check.check_id}" if lang else check.check_id
                report.checks.append(check)
            report.blocking_issues.extend(
                f"[{lang}] {msg}" if lang else msg for msg in summary.blocking
            )
            report.warnings.extend(
                f"[{lang}] {msg}" if lang else msg for msg in summary.warnings
            )
            report.metrics[lang or str(index)] = summary.metrics

        first_timeline = load_timeline(self.job_dir, languages[0])
        provenance_check = checker.check_provenance(provenance, first_timeline)
        report.checks.append(provenance_check)
        if provenance_check.status == "fail":
            report.blocking_issues.append(provenance_check.detail
                                          or "内容溯源或许可缺失")
        elif provenance_check.status == "warn":
            report.warnings.append(provenance_check.detail
                                   or "内容溯源或许可有待补充")

        degraded_check = QCCheck(
            check_id="degraded", name="镜头降级",
            status="warn" if degraded else "pass",
            severity="warn",
            detail=f"降级镜头: {', '.join(degraded)}" if degraded else "无降级镜头",
            metrics={"degraded_shots": degraded,
                     "ratio": round(len(degraded) / max(1, len(shot_assets)), 3)},
        )
        if degraded:
            report.warnings.append(degraded_check.detail)
        report.checks.append(degraded_check)

        if report.blocking_issues:
            report.passed = False
            report.score = max(0.0, 60.0 - 20.0 * len(report.blocking_issues))
        else:
            report.passed = True
            report.score = max(0.0, 100.0 - 5.0 * len(report.warnings))

        qc_id = self.store.save_qc(report)
        report.qc_report_id = qc_id
        FileManager.atomic_write_json(
            os.path.join(self.job_dir, "qc", "qc.json"), report
        )
        self._emit("qc", progress=STAGE_PROGRESS["qc"], passed=report.passed,
                   score=report.score, warnings=report.warnings,
                   blocking=report.blocking_issues)
        if not report.passed and self.options.qc_strict:
            raise PipelineError("QC 未通过: " + "; ".join(report.blocking_issues),
                                code="qc_failed")
        return report

    # ---------------- 阶段 9：清单 ----------------
    def _stage_publish(self, storyboard, shot_assets: dict[int, ShotAsset],
                       outputs: list[str], qc: QCReport) -> dict:
        self._enter("publish")
        provenance = self._provenance or self._build_provenance(storyboard, shot_assets)
        self._provenance = provenance
        FileManager.atomic_write_json(
            os.path.join(self.job_dir, "provenance.json"), provenance
        )

        thumbs = [
            os.path.join(self.job_dir, "render", f"{lang}.thumb.jpg")
            for lang in storyboard.languages
        ]
        manifest = {
            "job_id": self.job.job_id,
            "theme": storyboard.theme,
            "knowledge_id": storyboard.knowledge_id,
            "languages": storyboard.languages,
            "shot_count": len(storyboard.shots),
            "target_duration_s": storyboard.target_duration_s,
            "outputs": outputs,
            "thumbnails": [p for p in thumbs if os.path.isfile(p)],
            "qc_report_id": qc.qc_report_id,
            "degraded": bool(self._degraded_reasons),
            "degradation_reasons": self._degraded_reasons,
            "cost_usd": round(self._cost_usd(), 4),
            "created_at": now_iso(),
        }
        FileManager.atomic_write_json(
            os.path.join(self.job_dir, "manifest.json"), manifest
        )
        self._emit("publish", progress=STAGE_PROGRESS["publish"],
                   outputs=outputs, manifest=os.path.join(self.job_dir, "manifest.json"))
        return manifest

    def _build_provenance(self, storyboard, shot_assets: dict[int, ShotAsset]) -> dict:
        """镜头与 BGM 的生成溯源；QC 与 manifest 共用同一份。"""
        return {
            "job_id": self.job.job_id,
            "theme": self.job.keyword,
            "generated_at": now_iso(),
            "provider": self.options.provider,
            "model": config.AGNES_VIDEO_MODEL if self.options.provider == "agnes" else "mock",
            "shots": [
                {
                    "shot_id": a.shot_id, "provider": a.provider or self.options.provider,
                    "model": a.model,
                    "mode": a.mode, "seed": a.seed, "degraded": a.degraded,
                    "cache_hit": a.cache_hit, "cost_usd": a.cost_usd,
                    "source_url": a.source_url,
                    "source_type": "generated",
                    "license": "AI-generated; provider terms apply",
                    "attribution": f"{a.provider or self.options.provider} ({a.mode})",
                }
                for a in shot_assets.values()
            ],
            "bgm": self._bgm_info(storyboard.languages[0] if storyboard.languages else "zh"),
            "subtitles": "generated from TTS word boundaries or proportional fallback",
            "ai_disclosure": config.AI_DISCLOSURE_TEXT,
        }

    def _bgm_info(self, lang: str) -> dict:
        info_path = os.path.join(self.job_dir, "timeline", f"{lang}.timeline.json")
        data = FileManager.read_json(info_path, default={}) or {}
        bgm = data.get("bgm") or {}
        return {
            "source_type": bgm.get("source_type", ""),
            "license": bgm.get("license", ""),
            "attribution": bgm.get("attribution", ""),
        }

    # ---------------- 工具 ----------------
    def _stage_enter(self, stage: str) -> None:
        self._enter(stage)

    def _enter(self, stage: str) -> None:
        self._stage = stage
        self.store.update_job(
            self.job.job_id, stage=stage,
            progress=max(float(self.job.progress or 0),
                         float(STAGE_PROGRESS.get(stage, 0))),
            heartbeat_at=now_iso(),
        )
        self._emit("stage", stage=stage,
                   progress=STAGE_PROGRESS.get(stage, self.job.progress or 0))

    def _emit(self, event_type: str, **payload) -> None:
        payload.setdefault("stage", self._stage)
        try:
            self.store.append_event(self.job.job_id, event_type, payload)
        except Exception:
            logger.debug("写入任务事件失败", exc_info=True)
        if payload.get("progress") is not None:
            try:
                self.store.update_job(self.job.job_id,
                                      progress=float(payload["progress"]))
            except Exception:
                pass

    def _check_deadline(self) -> None:
        if time.monotonic() > self.deadline:
            raise PipelineError("任务超过截止时间", code="deadline_exceeded")
        if self.store.is_cancel_requested(self.job.job_id):
            raise JobCancelledError("任务取消")

    def _cost_usd(self) -> float:
        try:
            return float(self.store.cost_summary(self.job.job_id).get("spent_usd") or 0)
        except Exception:
            return 0.0
