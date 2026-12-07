"""
jobs/budget.py — 单任务视频成本预算台账

提交前 reserve，完成后按实际秒数 settle，失败 release。
并发场景下用锁保证 reserved + spent 不会越过预算。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

import config
from core.errors import InsufficientBudgetError


def estimate_video_cost(seconds: int | float,
                        price_per_second: float | None = None) -> float:
    price = config.VIDEO_PRICE_PER_SECOND if price_per_second is None else price_per_second
    return round(float(seconds) * float(price), 4)


def estimate_job_cost(shot_count: int, shot_seconds: int,
                      max_attempts: int | None = None) -> float:
    """保守估算：按最大重试次数估算上限。"""
    attempts = max_attempts or config.VIDEO_MAX_ATTEMPTS
    return round(estimate_video_cost(shot_count * shot_seconds) * attempts, 4)


@dataclass
class BudgetEntry:
    item: str = ""
    reserved_usd: float = 0.0
    settled_usd: float = 0.0
    released: bool = False
    metadata: dict = field(default_factory=dict)


class BudgetLedger:
    def __init__(self, job_id: str = "", limit_usd: float | None = None):
        self.job_id = job_id
        self.limit_usd = float(config.MAX_JOB_COST_USD if limit_usd is None else limit_usd)
        self.reserved_usd = 0.0
        self.spent_usd = 0.0
        self.entries: list[BudgetEntry] = []
        self._lock = threading.Lock()

    # ---------------- 查询 ----------------
    @property
    def available_usd(self) -> float:
        return round(max(0.0, self.limit_usd - self.spent_usd - self.reserved_usd), 4)

    def can_reserve(self, amount: float) -> bool:
        return amount >= 0 and self.spent_usd + self.reserved_usd + amount <= self.limit_usd + 1e-9

    def summary(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "limit_usd": self.limit_usd,
            "reserved_usd": round(self.reserved_usd, 4),
            "spent_usd": round(self.spent_usd, 4),
            "available_usd": self.available_usd,
            "entries": len(self.entries),
        }

    # ---------------- 预留 / 结算 ----------------
    def reserve(self, amount: float, item: str = "", **metadata) -> BudgetEntry:
        amount = round(max(0.0, float(amount)), 4)
        with self._lock:
            if self.spent_usd + self.reserved_usd + amount > self.limit_usd + 1e-9:
                raise InsufficientBudgetError(
                    f"预算不足：需要 ${amount:.4f}，可用 ${self.available_usd:.4f}，"
                    f"上限 ${self.limit_usd:.2f}"
                )
            entry = BudgetEntry(item=item, reserved_usd=amount, metadata=metadata)
            self.entries.append(entry)
            self.reserved_usd = round(self.reserved_usd + amount, 4)
            return entry

    def settle(self, entry: BudgetEntry, actual_usd: float | None = None) -> float:
        actual = entry.reserved_usd if actual_usd is None else round(max(0.0, float(actual_usd)), 4)
        with self._lock:
            self.reserved_usd = round(max(0.0, self.reserved_usd - entry.reserved_usd), 4)
            self.spent_usd = round(self.spent_usd + actual, 4)
            entry.settled_usd = actual
            entry.reserved_usd = 0.0
            return actual

    def release(self, entry: BudgetEntry) -> None:
        with self._lock:
            if entry.reserved_usd:
                self.reserved_usd = round(max(0.0, self.reserved_usd - entry.reserved_usd), 4)
                entry.reserved_usd = 0.0
            entry.released = True

    def record_charge(self, amount: float, item: str = "", **metadata) -> None:
        with self._lock:
            self.spent_usd = round(self.spent_usd + max(0.0, float(amount)), 4)
            self.entries.append(BudgetEntry(item=item, settled_usd=amount, metadata=metadata))
