"""
modules/video/cache.py — 内容寻址视频缓存

缓存键由 Provider + Prompt + seed + 参考图/首尾帧 + 时长等派生。
命中时直接复制到任务目录，成本记 0，并记录命中次数。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

import config
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone().isoformat(timespec="seconds")


@dataclass
class CacheEntry:
    key: str = ""
    local_path: str = ""
    sha256: str = ""
    size_bytes: int = 0
    duration_sec: float = 0.0
    provider: str = ""
    model: str = ""
    metadata: dict = field(default_factory=dict)
    created_at: str = ""
    last_used_at: str = ""
    hit_count: int = 0


class VideoCache:
    def __init__(self, root: str | None = None, ttl_days: int | None = None,
                 enabled: bool | None = None):
        self.root = root or config.VIDEO_CACHE_DIR
        self.ttl_days = config.CACHE_TTL_DAYS if ttl_days is None else ttl_days
        self.enabled = config.CACHE_ENABLED if enabled is None else enabled
        os.makedirs(self.root, exist_ok=True)
        self._lock = threading.Lock()

    def _paths(self, key: str) -> tuple[str, str]:
        return (
            os.path.join(self.root, f"{key}.mp4"),
            os.path.join(self.root, f"{key}.json"),
        )

    def _read_meta(self, key: str) -> CacheEntry | None:
        _, meta_path = self._paths(key)
        data = FileManager.read_json(meta_path, default=None)
        if not isinstance(data, dict):
            return None
        return CacheEntry(**{k: v for k, v in data.items() if k in CacheEntry.__dataclass_fields__})

    def _write_meta(self, entry: CacheEntry) -> None:
        _, meta_path = self._paths(entry.key)
        FileManager.atomic_write_json(meta_path, asdict(entry))

    # ---------------- 查询 ----------------
    def get(self, key: str) -> str | None:
        if not self.enabled or not key:
            return None
        video_path, _ = self._paths(key)
        with self._lock:
            entry = self._read_meta(key)
            if not entry or not os.path.isfile(video_path):
                return None
            if entry.size_bytes and os.path.getsize(video_path) < 10_000:
                self._delete(key)
                return None
            try:
                created = datetime.fromisoformat(entry.created_at)
                if created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)
                if self.ttl_days > 0 and _now() - created > timedelta(days=self.ttl_days):
                    self._delete(key)
                    return None
            except (TypeError, ValueError):
                pass
            entry.hit_count += 1
            entry.last_used_at = _iso(_now())
            self._write_meta(entry)
            return video_path

    # ---------------- 写入 ----------------
    def put(self, key: str, src_path: str, *, provider: str = "", model: str = "",
            duration_sec: float = 0.0, metadata: dict | None = None) -> str:
        if not key or not os.path.isfile(src_path):
            return ""
        video_path, _ = self._paths(key)
        with self._lock:
            existing = self._read_meta(key)
            if existing and os.path.isfile(video_path) and os.path.getsize(video_path) > 10_000:
                return video_path
            os.makedirs(self.root, exist_ok=True)
            tmp = video_path + ".tmp"
            shutil.copy2(src_path, tmp)
            os.replace(tmp, video_path)
            sha = self._sha256(video_path)
            entry = CacheEntry(
                key=key,
                local_path=video_path,
                sha256=sha,
                size_bytes=os.path.getsize(video_path),
                duration_sec=float(duration_sec or 0),
                provider=provider,
                model=model,
                metadata=metadata or {},
                created_at=_iso(_now()),
                last_used_at=_iso(_now()),
                hit_count=0,
            )
            self._write_meta(entry)
            return video_path

    def promote(self, key: str, dest_path: str) -> str:
        """把缓存文件复制到任务目录（原子替换）。"""
        cached = self.get(key)
        if not cached:
            return ""
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        tmp = dest_path + ".tmp"
        shutil.copy2(cached, tmp)
        os.replace(tmp, dest_path)
        return dest_path

    def _delete(self, key: str) -> None:
        for path in self._paths(key):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass

    @staticmethod
    def _sha256(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    # ---------------- 维护 ----------------
    def stats(self) -> dict:
        files = [f for f in os.listdir(self.root) if f.endswith(".mp4")]
        total = sum(os.path.getsize(os.path.join(self.root, f)) for f in files)
        return {"entries": len(files), "bytes": total, "root": self.root}

    def evict(self, max_size_gb: float | None = None) -> int:
        max_bytes = int((max_size_gb if max_size_gb is not None
                         else config.CACHE_MAX_SIZE_GB) * 1024 ** 3)
        entries = []
        for name in os.listdir(self.root):
            if not name.endswith(".json"):
                continue
            key = name[:-5]
            entry = self._read_meta(key)
            if entry:
                entries.append(entry)
        total = sum(e.size_bytes for e in entries)
        removed = 0
        for entry in sorted(entries, key=lambda e: e.last_used_at or e.created_at):
            if total <= max_bytes:
                break
            with self._lock:
                self._delete(entry.key)
            total -= entry.size_bytes
            removed += 1
        if removed:
            logger.info("缓存 LRU 清理 %d 项，剩余 %.2f GB", removed, total / 1024 ** 3)
        return removed
