"""
jobs/recovery.py — 崩溃恢复

把心跳超时的 running 任务重新排队，并把其 running 镜头重置为 queued。
已成功镜头保留，Pipeline 会通过 JobStore.existing_assets() 复用，避免重复扣费。
"""

from __future__ import annotations

import logging

import config
from jobs.store import JobStore

logger = logging.getLogger(__name__)


class JobRecovery:
    def __init__(self, store: JobStore | None = None):
        self.store = store or JobStore()

    def run_once(self, stale_sec: int | None = None) -> list[str]:
        stale = config.JOB_STALE_SEC if stale_sec is None else stale_sec
        recovered = self.store.recover_stale_jobs(stale)
        for worker in self.store.stale_workers(stale):
            logger.warning("发现失联 worker: %s (job=%s)",
                           worker.get("worker_id"), worker.get("current_job_id"))
        return recovered
