"""
jobs/manager.py — 后台任务调度器

- N 个 worker 线程从 SQLite 队列领取任务；
- 每任务独立心跳线程，worker 崩溃后由 recovery 线程重新排队；
- 任务级状态机与事件由 JobStore 持久化，HTTP 连接断开不影响执行。
"""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid

import config
from core.errors import JobCancelledError, PipelineError
from core.models import Job, JobOptions, now_iso
from jobs.budget import estimate_job_cost
from jobs.pipeline import Pipeline
from jobs.store import JobStore
from modules.video.registry import provider_names
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)


def normalize_options(options: JobOptions) -> JobOptions:
    options.shot_count = max(config.SHOT_COUNT_MIN,
                             min(config.SHOT_COUNT_MAX, int(options.shot_count or 6)))
    options.shot_seconds = max(config.SHOT_SECONDS_MIN,
                               min(config.SHOT_SECONDS_MAX,
                                   int(options.shot_seconds or 5)))
    langs = [lang for lang in (options.languages or ["zh"]) if lang in config.LANGUAGES]
    options.languages = langs or ["zh"]
    options.budget_usd = max(0.0, min(float(options.budget_usd or 0),
                                      config.MAX_JOB_COST_USD * 4))
    if options.provider not in provider_names():
        options.provider = config.VIDEO_PROVIDER
    if options.bgm_mode not in {"procedural", "library", "off"}:
        options.bgm_mode = "procedural"
    if options.consistency_mode not in {"text", "chain_last_frame"}:
        options.consistency_mode = "text"
    options.max_provider_attempts = max(1, min(5, int(options.max_provider_attempts or 3)))
    options.job_deadline_sec = max(60, min(6 * 3600, int(options.job_deadline_sec or 2700)))
    options.target_total_s = max(10.0, min(60.0, float(options.target_total_s or 30.0)))
    return options


class JobManager:
    def __init__(self, store: JobStore | None = None,
                 workers: int | None = None,
                 pipeline_factory=None,
                 on_finish=None):
        self.store = store or JobStore()
        self.workers = max(1, int(workers or config.JOB_WORKERS))
        self.pipeline_factory = pipeline_factory or (lambda job: Pipeline(self.store, job))
        self.on_finish = on_finish
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._recovery_thread: threading.Thread | None = None
        self._worker_ids: list[str] = []

    # ---------------- 生命周期 ----------------
    def start(self) -> None:
        if self._threads:
            return
        self._stop.clear()
        host = socket.gethostname()
        for i in range(self.workers):
            worker_id = f"w-{host}-{os.getpid()}-{i}-{uuid.uuid4().hex[:4]}"
            self._worker_ids.append(worker_id)
            self.store.register_worker(worker_id, host, os.getpid())
            thread = threading.Thread(target=self._worker_loop, args=(worker_id,),
                                      name=f"job-{worker_id}", daemon=True)
            thread.start()
            self._threads.append(thread)
        self._recovery_thread = threading.Thread(
            target=self._recovery_loop, name="job-recovery", daemon=True
        )
        self._recovery_thread.start()
        logger.info("JobManager 已启动：%d 个 worker", self.workers)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        for thread in self._threads:
            thread.join(timeout=timeout)
        if self._recovery_thread:
            self._recovery_thread.join(timeout=timeout)
        self._threads.clear()
        logger.info("JobManager 已停止")

    # ---------------- 提交 / 重试 / 取消 ----------------
    def submit(self, keyword: str, *, user_id: int = 0, username: str = "",
               options: JobOptions | None = None, topic: str = "") -> Job:
        keyword = (keyword or "").strip()
        if not keyword:
            raise ValueError("主题不能为空")
        options = normalize_options(options or JobOptions())
        job_id = FileManager.new_job_id()
        job_dir = FileManager.job_dir(job_id)
        estimated = estimate_job_cost(
            options.shot_count, options.shot_seconds, options.max_provider_attempts
        )
        job = Job(
            job_id=job_id, user_id=user_id, username=username,
            keyword=keyword, topic=topic or keyword, status="queued",
            stage="intake", progress=0, options=options,
            estimated_cost_usd=estimated, max_attempts=config.JOB_MAX_ATTEMPTS,
            artifacts_dir=job_dir, created_at=now_iso(),
        )
        self.store.create_job(job, options)
        self.store.append_event(job_id, "queued", {
            "job_id": job_id, "keyword": keyword,
            "options": options.to_dict(), "estimated_cost_usd": estimated,
        })
        self._wake.set()
        logger.info("任务已入队: %s (%s, %d 镜)", job_id, keyword, options.shot_count)
        return job

    def retry(self, job_id: str, shot_indices: list[int] | None = None) -> bool:
        job = self.store.get_job(job_id)
        if not job:
            return False
        if job.status in {"queued", "running"}:
            return False

        if shot_indices:
            for index in shot_indices:
                shot_id = f"s{int(index):02d}"
                self.store.update_shot_job(
                    job_id, shot_id, status="queued", attempts=0,
                    output_path="", error_code="", error_msg="", degraded=0,
                )
        else:
            self.store.reset_shots_for_retry(job_id)
        ok = self.store.requeue_job(job_id, reason="retry requested")
        if ok:
            self.store.append_event(job_id, "retry", {
                "shot_indices": shot_indices or "all"
            })
            self._wake.set()
        return ok

    def cancel(self, job_id: str) -> bool:
        job = self.store.get_job(job_id)
        if not job:
            return False
        self.store.request_cancel(job_id)
        if job.status == "queued":
            return self.store.cancel_job(job_id)
        self.store.append_event(job_id, "cancel_requested")
        return True

    # ---------------- Worker ----------------
    def _worker_loop(self, worker_id: str) -> None:
        while not self._stop.is_set():
            try:
                job = self.store.claim_next(worker_id)
            except Exception:
                logger.exception("领取任务失败")
                job = None
            if not job:
                self._wake.wait(timeout=1.5)
                self._wake.clear()
                continue
            self._run_job(job, worker_id)

    def _run_job(self, job: Job, worker_id: str) -> None:
        job = self.store.get_job(job.job_id) or job
        logger.info("开始执行任务 %s（worker=%s）", job.job_id, worker_id)
        self.store.update_worker(worker_id, status="running",
                                 current_job_id=job.job_id)
        self.store.append_event(job.job_id, "started", {"worker_id": worker_id})

        stop_heartbeat = threading.Event()
        heartbeat = threading.Thread(
            target=self._heartbeat_loop, args=(job.job_id, worker_id, stop_heartbeat),
            daemon=True, name=f"hb-{job.job_id}",
        )
        heartbeat.start()

        try:
            if self.store.is_cancel_requested(job.job_id):
                raise JobCancelledError("任务已取消")
            result = self.pipeline_factory(job).run()
            degraded = bool(result.get("degraded"))
            reasons = (result.get("manifest") or {}).get("degradation_reasons", [])
            shot_degraded = any(str(r).startswith("degraded:") for r in reasons)
            status = "partially_succeeded" if shot_degraded or degraded else "succeeded"
            self.store.finish_job(
                job.job_id, status,
                degraded=degraded,
                output_files=result.get("outputs") or [],
                cost_usd=(result.get("manifest") or {}).get("cost_usd", 0),
            )
            self.store.append_event(job.job_id, "finished", {
                "status": status, "degraded": degraded,
                "outputs": result.get("outputs") or [],
            })
            self._notify_finish(job.job_id, result)
            logger.info("任务完成 %s → %s", job.job_id, status)
        except JobCancelledError:
            self.store.cancel_job(job.job_id)
            self.store.append_event(job.job_id, "cancelled")
            self._notify_finish(job.job_id, None)
            logger.info("任务取消 %s", job.job_id)
        except PipelineError as exc:
            self.store.finish_job(job.job_id, "failed", error_code=exc.code,
                                  error_msg=str(exc)[:800])
            self.store.append_event(job.job_id, "failed", {
                "code": exc.code, "message": str(exc)[:800],
            })
            self._notify_finish(job.job_id, None)
            logger.error("任务失败 %s: %s", job.job_id, exc)
        except Exception as exc:
            logger.exception("任务异常 %s", job.job_id)
            self.store.finish_job(job.job_id, "failed",
                                  error_code="internal_error",
                                  error_msg=str(exc)[:800])
            self.store.append_event(job.job_id, "failed", {
                "code": "internal_error", "message": str(exc)[:800],
            })
            self._notify_finish(job.job_id, None)
        finally:
            stop_heartbeat.set()
            heartbeat.join(timeout=3)
            self.store.update_worker(worker_id, status="idle")

    def _notify_finish(self, job_id: str, result: dict | None) -> None:
        if not self.on_finish:
            return
        try:
            self.on_finish(job_id, result or {})
        except Exception:
            logger.exception("on_finish 回调失败: %s", job_id)

    def _heartbeat_loop(self, job_id: str, worker_id: str,
                        stop: threading.Event) -> None:
        interval = max(2, config.JOB_HEARTBEAT_SEC)
        while not stop.wait(timeout=interval):
            try:
                self.store.heartbeat(job_id, worker_id)
            except Exception:
                logger.debug("心跳写入失败", exc_info=True)

    # ---------------- 恢复 ----------------
    def _recovery_loop(self) -> None:
        interval = max(5, config.JOB_RECOVERY_SEC)
        while not self._stop.wait(timeout=interval):
            try:
                recovered = self.store.recover_stale_jobs(config.JOB_STALE_SEC)
                if recovered:
                    self._wake.set()
            except Exception:
                logger.exception("任务恢复扫描失败")

    # ---------------- 查询 ----------------
    def get_status(self, job_id: str) -> dict | None:
        job = self.store.get_job_raw(job_id)
        if not job:
            return None
        shots = self.store.list_shot_jobs(job_id)
        costs = self.store.cost_summary(job_id)
        payload = dict(job)
        payload.pop("options_json", None)
        payload.pop("config_snapshot_json", None)
        payload.pop("output_files_json", None)
        payload["shots"] = shots
        payload["costs"] = costs
        return payload

    def wait_idle(self, timeout: float = 60.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.store.active_job_count() == 0:
                return True
            time.sleep(0.2)
        return False
