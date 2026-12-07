"""
jobs/store.py — SQLite 任务持久化（web/jobs.db）

设计：
  - 独立数据库 + WAL + busy_timeout=5000；
  - 每次操作短连接、短事务；
  - 队列领取使用 BEGIN IMMEDIATE，避免多 worker 重复领取；
  - 所有对外字段使用白名单，杜绝 SQL 注入。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import uuid
from typing import Any, Iterable

import config
from core.models import Job, JobOptions, QCReport, ShotAsset, now_iso

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
  job_id TEXT PRIMARY KEY,
  user_id INTEGER DEFAULT 0,
  username TEXT DEFAULT '',
  keyword TEXT DEFAULT '',
  topic TEXT DEFAULT '',
  status TEXT DEFAULT 'queued',
  stage TEXT DEFAULT 'intake',
  progress REAL DEFAULT 0,
  degraded INTEGER DEFAULT 0,
  degradation_reasons TEXT DEFAULT '[]',
  options_json TEXT DEFAULT '{}',
  config_snapshot_json TEXT DEFAULT '{}',
  estimated_cost_usd REAL DEFAULT 0,
  cost_usd REAL DEFAULT 0,
  error_code TEXT DEFAULT '',
  error_msg TEXT DEFAULT '',
  worker_id TEXT DEFAULT '',
  attempts INTEGER DEFAULT 0,
  max_attempts INTEGER DEFAULT 2,
  artifacts_dir TEXT DEFAULT '',
  output_files_json TEXT DEFAULT '[]',
  qc_report_id TEXT DEFAULT '',
  cancel_requested INTEGER DEFAULT 0,
  created_at TEXT,
  started_at TEXT DEFAULT '',
  finished_at TEXT DEFAULT '',
  heartbeat_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_jobs_status_created ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_user_created ON jobs(user_id, created_at);

CREATE TABLE IF NOT EXISTS shot_jobs (
  shot_job_id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL,
  shot_id TEXT NOT NULL,
  provider TEXT DEFAULT '',
  mode TEXT DEFAULT '',
  cache_key TEXT DEFAULT '',
  seed INTEGER DEFAULT 0,
  requested_seconds INTEGER DEFAULT 0,
  status TEXT DEFAULT 'queued',
  attempts INTEGER DEFAULT 0,
  max_attempts INTEGER DEFAULT 3,
  next_attempt_at TEXT DEFAULT '',
  provider_task_id TEXT DEFAULT '',
  provider_video_id TEXT DEFAULT '',
  error_code TEXT DEFAULT '',
  error_msg TEXT DEFAULT '',
  cost_usd REAL DEFAULT 0,
  output_path TEXT DEFAULT '',
  asset_id TEXT DEFAULT '',
  degraded INTEGER DEFAULT 0,
  created_at TEXT,
  started_at TEXT DEFAULT '',
  finished_at TEXT DEFAULT '',
  updated_at TEXT DEFAULT '',
  UNIQUE(job_id, shot_id)
);
CREATE INDEX IF NOT EXISTS idx_shot_jobs_job ON shot_jobs(job_id);

CREATE TABLE IF NOT EXISTS job_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL,
  ts TEXT,
  event_type TEXT,
  payload_json TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_job_events_job_seq ON job_events(job_id, seq);

CREATE TABLE IF NOT EXISTS asset_cache (
  cache_key TEXT PRIMARY KEY,
  provider TEXT DEFAULT '',
  model TEXT DEFAULT '',
  kind TEXT DEFAULT 'video',
  local_path TEXT DEFAULT '',
  sha256 TEXT DEFAULT '',
  size_bytes INTEGER DEFAULT 0,
  duration_sec REAL DEFAULT 0,
  metadata_json TEXT DEFAULT '{}',
  created_at TEXT,
  last_used_at TEXT,
  hit_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS job_costs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  job_id TEXT NOT NULL,
  stage TEXT DEFAULT '',
  provider TEXT DEFAULT '',
  item TEXT DEFAULT '',
  units REAL DEFAULT 0,
  unit_price_usd REAL DEFAULT 0,
  amount_usd REAL DEFAULT 0,
  reserved INTEGER DEFAULT 0,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_job_costs_job ON job_costs(job_id);

CREATE TABLE IF NOT EXISTS qc_reports (
  qc_report_id TEXT PRIMARY KEY,
  job_id TEXT NOT NULL,
  passed INTEGER DEFAULT 1,
  degraded INTEGER DEFAULT 0,
  score REAL DEFAULT 100,
  report_json TEXT DEFAULT '{}',
  created_at TEXT
);

CREATE TABLE IF NOT EXISTS workers (
  worker_id TEXT PRIMARY KEY,
  hostname TEXT DEFAULT '',
  pid INTEGER DEFAULT 0,
  started_at TEXT DEFAULT '',
  heartbeat_at TEXT DEFAULT '',
  current_job_id TEXT DEFAULT '',
  status TEXT DEFAULT 'idle'
);
"""

_JOB_FIELDS = {
    "user_id", "username", "keyword", "topic", "status", "stage", "progress",
    "degraded", "degradation_reasons", "options_json", "estimated_cost_usd",
    "cost_usd", "error_code", "error_msg", "worker_id", "attempts",
    "max_attempts", "artifacts_dir", "output_files_json", "qc_report_id",
    "cancel_requested", "created_at", "started_at", "finished_at", "heartbeat_at",
}

_SHOT_FIELDS = {
    "provider", "mode", "cache_key", "seed", "requested_seconds", "status",
    "attempts", "max_attempts", "next_attempt_at", "provider_task_id",
    "provider_video_id", "error_code", "error_msg", "cost_usd", "output_path",
    "asset_id", "degraded", "created_at", "started_at", "finished_at", "updated_at",
}


def _json(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class JobStore:
    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or config.JOBS_DB_PATH
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._init_lock = threading.Lock()
        self.init_db()

    # ---------------- 基础 ----------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def init_db(self) -> None:
        with self._init_lock:
            conn = self._connect()
            try:
                conn.executescript(_SCHEMA)
                conn.commit()
            finally:
                conn.close()

    # ---------------- 任务 ----------------
    def create_job(self, job: Job, options: JobOptions | None = None) -> Job:
        options = options or job.options
        job.options = options
        job.created_at = job.created_at or now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO jobs
                   (job_id, user_id, username, keyword, topic, status, stage, progress,
                    degraded, degradation_reasons, options_json, estimated_cost_usd,
                    cost_usd, error_code, error_msg, max_attempts, artifacts_dir,
                    output_files_json, created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job.job_id, job.user_id, job.username, job.keyword, job.topic,
                    job.status, job.stage, job.progress, int(job.degraded),
                    _dumps(job.degradation_reasons or []), _dumps(options.to_dict()),
                    job.estimated_cost_usd, job.cost_usd, job.error_code,
                    job.error_msg, job.max_attempts, job.artifacts_dir,
                    _dumps(job.output_files or []), job.created_at,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return job

    def get_job(self, job_id: str) -> Job | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        finally:
            conn.close()
        return self._row_to_job(row) if row else None

    def get_job_raw(self, job_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        finally:
            conn.close()
        return self._row_to_dict(row) if row else None

    def list_jobs(self, user_id: int | None = None, status: str | None = None,
                  limit: int = 50, offset: int = 0) -> list[dict]:
        sql = "SELECT * FROM jobs"
        clauses: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            clauses.append("user_id=?")
            params.append(user_id)
        if status:
            clauses.append("status=?")
            params.append(status)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY created_at DESC LIMIT ? OFFSET ?"
        params.extend([max(1, min(200, limit)), max(0, offset)])
        conn = self._connect()
        try:
            rows = conn.execute(sql, params).fetchall()
        finally:
            conn.close()
        return [self._row_to_dict(r) for r in rows]

    def update_job(self, job_id: str, **fields) -> bool:
        if "output_files" in fields:
            fields["output_files_json"] = _dumps(fields.pop("output_files") or [])
        if "options" in fields:
            fields["options_json"] = _dumps(fields.pop("options"))
        clean = {k: v for k, v in fields.items() if k in _JOB_FIELDS}
        if not clean:
            return False
        for key in ("degradation_reasons", "output_files_json"):
            if key in clean and not isinstance(clean[key], str):
                clean[key] = _dumps(clean[key])
        if "degraded" in clean:
            clean["degraded"] = int(bool(clean["degraded"]))
        if "cancel_requested" in clean:
            clean["cancel_requested"] = int(bool(clean["cancel_requested"]))
        sets = ", ".join(f"{k}=?" for k in clean)
        conn = self._connect()
        try:
            cur = conn.execute(f"UPDATE jobs SET {sets} WHERE job_id=?",
                               (*clean.values(), job_id))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def update_options(self, job_id: str, options: JobOptions) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute("UPDATE jobs SET options_json=? WHERE job_id=?",
                               (_dumps(options.to_dict()), job_id))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def finish_job(self, job_id: str, status: str, **fields) -> bool:
        fields.setdefault("finished_at", now_iso())
        fields.setdefault("progress", 100.0 if status in {"succeeded", "partially_succeeded"} else None)
        fields = {k: v for k, v in fields.items() if v is not None}
        return self.update_job(job_id, status=status, **fields)

    def claim_next(self, worker_id: str) -> Job | None:
        """原子领取最早的 queued 任务。"""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT job_id FROM jobs WHERE status='queued' "
                "ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
            if not row:
                conn.commit()
                return None
            job_id = row["job_id"]
            ts = now_iso()
            cur = conn.execute(
                """UPDATE jobs SET status='running', stage='knowledge', progress=1,
                          worker_id=?, attempts=attempts+1, heartbeat_at=?,
                          started_at=CASE WHEN started_at='' THEN ? ELSE started_at END,
                          error_code='', error_msg=''
                   WHERE job_id=? AND status='queued'""",
                (worker_id, ts, ts, job_id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
        finally:
            conn.close()
        return self.get_job(job_id)

    def requeue_job(self, job_id: str, *, reason: str = "",
                    increment_attempt: bool = False) -> bool:
        conn = self._connect()
        try:
            sql = ("UPDATE jobs SET status='queued', worker_id='', "
                   "heartbeat_at='', error_msg=?")
            params: list[Any] = [reason]
            if increment_attempt:
                sql += ", attempts=attempts+1"
            sql += (" WHERE job_id=? AND status IN "
                    "('running','failed','partially_succeeded','cancelled')")
            params.append(job_id)
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def heartbeat(self, job_id: str, worker_id: str = "") -> None:
        conn = self._connect()
        try:
            if worker_id:
                conn.execute("UPDATE jobs SET heartbeat_at=? WHERE job_id=? AND worker_id=?",
                             (now_iso(), job_id, worker_id))
                conn.execute("UPDATE workers SET heartbeat_at=? WHERE worker_id=?",
                             (now_iso(), worker_id))
            else:
                conn.execute("UPDATE jobs SET heartbeat_at=? WHERE job_id=?",
                             (now_iso(), job_id))
            conn.commit()
        finally:
            conn.close()

    def request_cancel(self, job_id: str) -> bool:
        return self.update_job(job_id, cancel_requested=1)

    def is_cancel_requested(self, job_id: str) -> bool:
        conn = self._connect()
        try:
            row = conn.execute("SELECT cancel_requested FROM jobs WHERE job_id=?",
                               (job_id,)).fetchone()
            return bool(row and row["cancel_requested"])
        finally:
            conn.close()

    def cancel_job(self, job_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE jobs SET status='cancelled', finished_at=?, progress=0 "
                "WHERE job_id=? AND status IN ('queued','running')",
                (now_iso(), job_id),
            )
            conn.execute("UPDATE shot_jobs SET status='cancelled', updated_at=? "
                         "WHERE job_id=? AND status IN ('queued','running')",
                         (now_iso(), job_id))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    # ---------------- 镜头 ----------------
    def upsert_shot_job(self, job_id: str, shot_id: str, **fields) -> None:
        clean = {k: v for k, v in fields.items() if k in _SHOT_FIELDS}
        ts = now_iso()
        clean.setdefault("created_at", ts)
        clean["updated_at"] = ts
        if "degraded" in clean:
            clean["degraded"] = int(bool(clean["degraded"]))
        columns = ["job_id", "shot_id", *clean.keys()]
        placeholders = ",".join("?" for _ in columns)
        updates = ", ".join(f"{k}=excluded.{k}" for k in clean)
        conn = self._connect()
        try:
            conn.execute(
                f"INSERT INTO shot_jobs ({','.join(columns)}) VALUES ({placeholders}) "
                f"ON CONFLICT(job_id, shot_id) DO UPDATE SET {updates}",
                (job_id, shot_id, *clean.values()),
            )
            conn.commit()
        finally:
            conn.close()

    def update_shot_job(self, job_id: str, shot_id: str, **fields) -> bool:
        clean = {k: v for k, v in fields.items() if k in _SHOT_FIELDS}
        if not clean:
            return False
        clean["updated_at"] = now_iso()
        if "degraded" in clean:
            clean["degraded"] = int(bool(clean["degraded"]))
        sets = ", ".join(f"{k}=?" for k in clean)
        conn = self._connect()
        try:
            cur = conn.execute(
                f"UPDATE shot_jobs SET {sets} WHERE job_id=? AND shot_id=?",
                (*clean.values(), job_id, shot_id),
            )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def list_shot_jobs(self, job_id: str) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM shot_jobs WHERE job_id=? ORDER BY shot_id", (job_id,)
            ).fetchall()
        finally:
            conn.close()
        result = []
        for row in rows:
            item = dict(row)
            item["degraded"] = bool(item.get("degraded"))
            result.append(item)
        return result

    def reset_shots_for_retry(self, job_id: str) -> int:
        """重试整条任务：保留成功/缓存镜头，重置失败、降级与中断镜头。"""
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE shot_jobs SET status='queued', error_msg='', degraded=0, "
                "updated_at=? WHERE job_id=? AND status IN "
                "('failed','degraded','running','queued')",
                (now_iso(), job_id),
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def reset_running_shots(self, job_id: str, *, reason: str = "") -> int:
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE shot_jobs SET status='queued', error_msg=?, updated_at=? "
                "WHERE job_id=? AND status='running'",
                (reason, now_iso(), job_id),
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def resumable_shots(self, job_id: str) -> dict[int, ShotAsset]:
        """还原仍有 Provider 任务 ID、但尚未产出文件的镜头。

        服务重启后优先轮询这些远端任务，避免重复提交和重复扣费；
        若任务已失效，生成器会回退到重新提交。
        """
        assets: dict[int, ShotAsset] = {}
        for item in self.list_shot_jobs(job_id):
            if item.get("status") in {"succeeded", "cached", "degraded"}:
                continue
            task_id = str(item.get("provider_task_id") or "")
            if not task_id:
                continue
            try:
                index = int(str(item["shot_id"]).lstrip("s"))
            except (TypeError, ValueError):
                continue
            assets[index] = ShotAsset(
                shot_index=index, shot_id=item["shot_id"],
                status=item.get("status", "queued"),
                mode=item.get("mode", ""),
                provider=item.get("provider", ""),
                provider_task_id=task_id,
                seed=int(item.get("seed") or 0),
                attempts=int(item.get("attempts") or 0),
                degraded=bool(item.get("degraded")),
                error=item.get("error_msg", ""),
            )
        return assets

    def existing_assets(self, job_id: str) -> dict[int, ShotAsset]:
        """从 shot_jobs 还原已成功镜头，用于断点续跑。"""
        assets: dict[int, ShotAsset] = {}
        for item in self.list_shot_jobs(job_id):
            if item.get("status") not in {"succeeded", "cached", "degraded"}:
                continue
            path = item.get("output_path") or ""
            if not path or not os.path.isfile(path):
                continue
            try:
                index = int(str(item["shot_id"]).lstrip("s"))
            except (TypeError, ValueError):
                continue
            assets[index] = ShotAsset(
                shot_index=index, shot_id=item["shot_id"], status=item["status"],
                mode=item.get("mode", ""), provider=item.get("provider", ""),
                provider_task_id=item.get("provider_task_id", ""),
                seed=int(item.get("seed") or 0), video_path=path,
                attempts=int(item.get("attempts") or 0),
                degraded=bool(item.get("degraded")),
                cost_usd=float(item.get("cost_usd") or 0),
                error=item.get("error_msg", ""),
            )
        return assets

    # ---------------- 事件 ----------------
    def append_event(self, job_id: str, event_type: str,
                     payload: dict | None = None) -> int:
        conn = self._connect()
        try:
            cur = conn.execute(
                "INSERT INTO job_events (job_id, ts, event_type, payload_json) "
                "VALUES (?,?,?,?)",
                (job_id, now_iso(), event_type, _dumps(payload or {})),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            conn.close()

    def last_event_seq(self, job_id: str) -> int:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COALESCE(MAX(seq), 0) AS seq FROM job_events WHERE job_id=?",
                (job_id,),
            ).fetchone()
        finally:
            conn.close()
        return int(row["seq"] if row else 0)

    def get_events(self, job_id: str, after_seq: int = 0,
                   limit: int = 200) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT seq, ts, event_type, payload_json FROM job_events "
                "WHERE job_id=? AND seq>? ORDER BY seq ASC LIMIT ?",
                (job_id, max(0, after_seq), max(1, min(1000, limit))),
            ).fetchall()
        finally:
            conn.close()
        events = []
        for row in rows:
            item = dict(row)
            item["payload"] = _json(item.pop("payload_json", "{}"), {})
            events.append(item)
        return events

    # ---------------- 成本 / QC ----------------
    def record_cost(self, job_id: str, *, stage: str = "", provider: str = "",
                    item: str = "", units: float = 0, unit_price_usd: float = 0,
                    amount_usd: float = 0, reserved: bool = False) -> None:
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO job_costs (job_id, stage, provider, item, units, "
                "unit_price_usd, amount_usd, reserved, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (job_id, stage, provider, item, units, unit_price_usd,
                 amount_usd, int(reserved), now_iso()),
            )
            conn.commit()
        finally:
            conn.close()

    def cost_summary(self, job_id: str) -> dict:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN reserved=0 THEN amount_usd ELSE 0 END),0) "
                "AS spent, COALESCE(SUM(CASE WHEN reserved=1 THEN amount_usd ELSE 0 END),0) "
                "AS reserved FROM job_costs WHERE job_id=?",
                (job_id,),
            ).fetchone()
            rows = conn.execute(
                "SELECT stage, provider, item, units, unit_price_usd, amount_usd, reserved "
                "FROM job_costs WHERE job_id=? ORDER BY id ASC", (job_id,)
            ).fetchall()
        finally:
            conn.close()
        return {
            "spent_usd": round(float(row["spent"] or 0), 4),
            "reserved_usd": round(float(row["reserved"] or 0), 4),
            "entries": [dict(r) for r in rows],
        }

    def cost_overview(self, days: int = 7) -> dict:
        """管理后台成本概览：按 Provider、按天、Top 任务。"""
        conn = self._connect()
        try:
            by_provider = conn.execute(
                "SELECT provider, ROUND(SUM(amount_usd), 4) AS amount_usd, "
                "COUNT(*) AS entries FROM job_costs WHERE reserved=0 "
                "GROUP BY provider ORDER BY amount_usd DESC"
            ).fetchall()
            daily = conn.execute(
                "SELECT substr(created_at, 1, 10) AS day, "
                "ROUND(SUM(amount_usd), 4) AS amount_usd FROM job_costs "
                "WHERE reserved=0 AND datetime(created_at) >= datetime('now', ?) "
                "GROUP BY day ORDER BY day DESC",
                (f"-{max(1, int(days))} days",),
            ).fetchall()
            top_jobs = conn.execute(
                "SELECT job_id, ROUND(SUM(amount_usd), 4) AS amount_usd FROM job_costs "
                "WHERE reserved=0 GROUP BY job_id ORDER BY amount_usd DESC LIMIT 20"
            ).fetchall()
            totals = conn.execute(
                "SELECT COALESCE(SUM(CASE WHEN reserved=0 THEN amount_usd ELSE 0 END),0) "
                "AS spent, COALESCE(SUM(CASE WHEN reserved=1 THEN amount_usd ELSE 0 END),0) "
                "AS reserved FROM job_costs"
            ).fetchone()
        finally:
            conn.close()
        return {
            "spent_usd": round(float(totals["spent"] or 0), 4),
            "reserved_usd": round(float(totals["reserved"] or 0), 4),
            "by_provider": [dict(r) for r in by_provider],
            "daily": [dict(r) for r in daily],
            "top_jobs": [dict(r) for r in top_jobs],
        }

    def save_qc(self, report: QCReport) -> str:
        if not report.qc_report_id:
            report.qc_report_id = "qc_" + uuid.uuid4().hex[:16]
        conn = self._connect()
        try:
            conn.execute(
                "INSERT OR REPLACE INTO qc_reports "
                "(qc_report_id, job_id, passed, degraded, score, report_json, created_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (report.qc_report_id, report.job_id, int(bool(report.passed)),
                 int(bool(report.degraded)), report.score, _dumps(report.to_dict()),
                 report.created_at or now_iso()),
            )
            conn.commit()
        finally:
            conn.close()
        return report.qc_report_id

    def get_qc(self, qc_report_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT report_json FROM qc_reports WHERE qc_report_id=?",
                               (qc_report_id,)).fetchone()
        finally:
            conn.close()
        return _json(row["report_json"], {}) if row else None

    # ---------------- Worker / 恢复 ----------------
    def register_worker(self, worker_id: str, hostname: str = "", pid: int = 0) -> None:
        ts = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO workers (worker_id, hostname, pid, started_at, "
                "heartbeat_at, status) VALUES (?,?,?,?,?, 'idle') "
                "ON CONFLICT(worker_id) DO UPDATE SET heartbeat_at=excluded.heartbeat_at, "
                "status='idle', current_job_id=''",
                (worker_id, hostname, pid, ts, ts),
            )
            conn.commit()
        finally:
            conn.close()

    def update_worker(self, worker_id: str, *, status: str,
                      current_job_id: str = "") -> None:
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE workers SET status=?, current_job_id=?, heartbeat_at=? "
                "WHERE worker_id=?",
                (status, current_job_id, now_iso(), worker_id),
            )
            conn.commit()
        finally:
            conn.close()

    def active_job_count(self) -> int:
        """queued + running 数量（单条 SQL，避免两次查询之间的状态竞态）。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM jobs WHERE status IN ('queued','running')"
            ).fetchone()
            return int(row["n"] if row else 0)
        finally:
            conn.close()

    def stale_workers(self, stale_sec: int) -> list[dict]:
        cutoff = _iso_before(stale_sec)
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM workers WHERE heartbeat_at<? OR heartbeat_at IS NULL",
                (cutoff,),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def recover_stale_jobs(self, stale_sec: int) -> list[str]:
        """心跳过期的 running 任务重新排队，保留已成功镜头。"""
        cutoff = _iso_before(stale_sec)
        conn = self._connect()
        recovered: list[str] = []
        try:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT job_id FROM jobs WHERE status='running' "
                "AND (heartbeat_at='' OR heartbeat_at<?)", (cutoff,),
            ).fetchall()
            for row in rows:
                job_id = row["job_id"]
                conn.execute(
                    "UPDATE jobs SET status='queued', worker_id='', heartbeat_at='', "
                    "error_msg='worker heartbeat expired; requeued' WHERE job_id=?",
                    (job_id,),
                )
                conn.execute(
                    "UPDATE shot_jobs SET status='queued', updated_at=? "
                    "WHERE job_id=? AND status='running'",
                    (now_iso(), job_id),
                )
                recovered.append(job_id)
            conn.commit()
        finally:
            conn.close()
        if recovered:
            logger.warning("恢复心跳过期任务: %s", recovered)
        return recovered

    # ---------------- 行转换 ----------------
    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict:
        item = dict(row)
        item["degraded"] = bool(item.get("degraded"))
        item["cancel_requested"] = bool(item.get("cancel_requested"))
        item["degradation_reasons"] = _json(item.get("degradation_reasons"), [])
        item["options"] = _json(item.get("options_json"), {})
        item["config_snapshot"] = _json(item.get("config_snapshot_json"), {})
        item["output_files"] = _json(item.get("output_files_json"), [])
        return item

    @classmethod
    def _row_to_job(cls, row: sqlite3.Row) -> Job:
        item = cls._row_to_dict(row)
        options = JobOptions.from_dict(item.get("options") or {})
        job = Job(
            job_id=item["job_id"], user_id=item.get("user_id") or 0,
            username=item.get("username") or "", keyword=item.get("keyword") or "",
            topic=item.get("topic") or "", status=item.get("status") or "queued",
            stage=item.get("stage") or "intake", progress=float(item.get("progress") or 0),
            degraded=bool(item.get("degraded")),
            degradation_reasons=item.get("degradation_reasons") or [],
            options=options,
            estimated_cost_usd=float(item.get("estimated_cost_usd") or 0),
            cost_usd=float(item.get("cost_usd") or 0),
            error_code=item.get("error_code") or "", error_msg=item.get("error_msg") or "",
            worker_id=item.get("worker_id") or "",
            attempts=int(item.get("attempts") or 0),
            max_attempts=int(item.get("max_attempts") or 2),
            artifacts_dir=item.get("artifacts_dir") or "",
            output_files=item.get("output_files") or [],
            qc_report_id=item.get("qc_report_id") or "",
            cancel_requested=bool(item.get("cancel_requested")),
            created_at=item.get("created_at") or "", started_at=item.get("started_at") or "",
            finished_at=item.get("finished_at") or "",
            heartbeat_at=item.get("heartbeat_at") or "",
        )
        return job


def _iso_before(seconds: int) -> str:
    from datetime import datetime, timedelta, timezone
    dt = datetime.now(timezone.utc).astimezone() - timedelta(seconds=max(0, seconds))
    return dt.isoformat(timespec="seconds")
