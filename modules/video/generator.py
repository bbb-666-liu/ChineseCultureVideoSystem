"""
modules/video/generator.py — 逐镜视频生成编排

职责：
  - 把 Storyboard/Shot 转为 Provider 的 ShotSpec（统一风格、seed、模式）；
  - 并发提交、轮询、下载，遵守单镜/全局预算；
  - 内容寻址缓存命中；
  - 错误分类后的重试矩阵；
  - 最终失败时按配置降级并显式标记 degraded。
"""

from __future__ import annotations

import logging
import os
import random
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

import config
from core.errors import (
    AuthError,
    ContentPolicyError,
    InsufficientBudgetError,
    JobCancelledError,
    PermanentProviderError,
    ProviderQuotaError,
    ProviderTaskFailedError,
    RateLimitError,
    TransientProviderError,
    UnsupportedCapabilityError,
    ValidationError,
)
from core.models import JobOptions, Shot, ShotAsset, ShotSpec, Storyboard, stable_seed
from jobs.budget import BudgetLedger
from modules.video.asset_publisher import AssetPublisher
from modules.video.base import ProviderRef, ProviderStatus, VideoProvider, VideoResult
from modules.video.cache import VideoCache
from modules.video.registry import get_provider
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)


class ShotVideoGenerator:
    def __init__(self, provider: VideoProvider, *, cache: VideoCache | None = None,
                 ledger: BudgetLedger | None = None,
                 concurrency: int | None = None,
                 progress_cb: Callable[[dict], None] | None = None,
                 cancel_cb: Callable[[], bool] | None = None,
                 degraded_provider: VideoProvider | None = None):
        self.provider = provider
        self.cache = cache or VideoCache()
        self.ledger = ledger or BudgetLedger()
        self.concurrency = max(1, int(concurrency or config.VIDEO_CONCURRENCY))
        self.progress_cb = progress_cb or (lambda event: None)
        self.cancel_cb = cancel_cb or (lambda: False)
        self.degraded_provider = degraded_provider or get_provider("keyframe_motion")

    # ---------------- 对外入口 ----------------
    def generate(self, storyboard: Storyboard, options: JobOptions, job_dir: str,
                 existing: dict[int, ShotAsset] | None = None,
                 resumable: dict[int, ShotAsset] | None = None) -> list[ShotAsset]:
        existing = existing or {}
        resumable = resumable or {}
        shots = storyboard.ordered_shots()
        assets: dict[int, ShotAsset] = {}

        # 已成功的镜头直接复用（断点续跑）
        pending: list[tuple[Shot, ShotSpec]] = []
        for shot in shots:
            previous = existing.get(shot.index)
            if previous and previous.status in {"succeeded", "cached", "degraded"} and \
                    os.path.isfile(previous.video_path):
                assets[shot.index] = previous
                continue
            spec = self.build_spec(storyboard, shot, options, job_dir)
            pending.append((shot, spec))

        if options.consistency_mode == "chain_last_frame" and \
                AssetPublisher().available and pending:
            return self._generate_chain(storyboard, options, job_dir,
                                        assets, pending, resumable)

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            futures = {
                pool.submit(self._generate_one, storyboard, shot, spec, options,
                            job_dir, resumable.get(shot.index)): shot
                for shot, spec in pending
            }
            for future in as_completed(futures):
                shot = futures[future]
                try:
                    asset = future.result()
                except InsufficientBudgetError as exc:
                    asset = ShotAsset(shot_index=shot.index, shot_id=shot.shot_id,
                                      status="failed", provider=self.provider.name,
                                      error=str(exc))
                except Exception as exc:  # 防御：单镜异常不拖垮整批
                    logger.exception("镜头 %s 生成异常", shot.shot_id)
                    asset = ShotAsset(shot_index=shot.index, shot_id=shot.shot_id,
                                      status="failed", provider=self.provider.name,
                                      error=str(exc))
                assets[shot.index] = asset

        ordered = [assets[s.index] for s in shots if s.index in assets]
        logger.info("镜头生成完成：%d/%d 成功（含降级）",
                    sum(1 for a in ordered if a.status in {"succeeded", "cached", "degraded"}),
                    len(shots))
        return ordered

    # ---------------- 上一镜尾帧衔接 ----------------
    def _generate_chain(self, storyboard: Storyboard, options: JobOptions,
                        job_dir: str, assets: dict[int, ShotAsset],
                        pending: list[tuple[Shot, ShotSpec]],
                        resumable: dict[int, ShotAsset] | None = None) -> list[ShotAsset]:
        shots = storyboard.ordered_shots()
        pending_idx = {shot.index for shot, _ in pending}
        publisher = AssetPublisher()
        previous_url = ""
        logger.info("chain_last_frame：串行生成，使用上一镜尾帧作为下一镜首帧")

        for shot in shots:
            if shot.index not in pending_idx:
                previous_url = self._last_frame_url(
                    assets.get(shot.index), shot, job_dir, publisher
                ) or ""
                continue

            plan = {}
            if previous_url:
                plan = {"mode": "keyframe", "first_frame_url": previous_url}
            spec = self.build_spec(storyboard, shot, options, job_dir, plan)
            try:
                asset = self._generate_one(storyboard, shot, spec, options, job_dir,
                                           (resumable or {}).get(shot.index))
            except InsufficientBudgetError as exc:
                asset = ShotAsset(shot_index=shot.index, shot_id=shot.shot_id,
                                  status="failed", provider=self.provider.name,
                                  error=str(exc))
            except Exception as exc:
                logger.exception("镜头 %s 链式生成异常", shot.shot_id)
                asset = ShotAsset(shot_index=shot.index, shot_id=shot.shot_id,
                                  status="failed", provider=self.provider.name,
                                  error=str(exc))
            assets[shot.index] = asset
            if asset.status in {"succeeded", "cached", "degraded"}:
                previous_url = self._last_frame_url(
                    asset, shot, job_dir, publisher
                ) or ""
            else:
                previous_url = ""

        ordered = [assets[s.index] for s in shots if s.index in assets]
        logger.info("镜头生成完成（链式）：%d/%d 成功（含降级）",
                    sum(1 for a in ordered if a.status in {"succeeded", "cached", "degraded"}),
                    len(shots))
        return ordered

    def _last_frame_url(self, asset: ShotAsset | None, shot: Shot,
                        job_dir: str, publisher: AssetPublisher) -> str:
        if not asset or not asset.video_path or not os.path.isfile(asset.video_path):
            return ""
        dest = os.path.join(job_dir, "shots", f"{shot.shot_id}.last.png")
        try:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            from modules.editing.ffmpeg_utils import run_ffmpeg
            run_ffmpeg([
                "-sseof", "-0.2", "-i", os.path.abspath(asset.video_path),
                "-frames:v", "1", "-q:v", "2", "-y", os.path.abspath(dest),
            ], timeout=60)
        except Exception:
            logger.warning("抽取尾帧失败: %s", shot.shot_id, exc_info=True)
            return ""
        return publisher.publish(dest, "")

    # ---------------- 规格构建 ----------------
    def build_spec(self, storyboard: Storyboard, shot: Shot, options: JobOptions,
                   job_dir: str, plan: dict | None = None) -> ShotSpec:
        plan = plan or {}
        style = storyboard.style_bible
        prompt = self._compose_prompt(storyboard, shot, options)
        negative = style.negative_prompt or ""

        mode = plan.get("mode", "text")
        first_frame_url = plan.get("first_frame_url", "")
        last_frame_url = plan.get("last_frame_url", "")
        refs = list(plan.get("reference_image_urls", []))
        audios = list(plan.get("reference_audio_urls", []))
        keyframe_local = plan.get("keyframe_local_path", "")

        caps = self.provider.capabilities
        if mode not in caps.modes:
            logger.warning("Provider %s 不支持 mode=%s，回退 text", self.provider.name, mode)
            mode = "text"
        if mode == "keyframe" and not (first_frame_url or last_frame_url):
            mode = "text"
        if mode == "reference" and not refs:
            mode = "text"

        seconds = int(round(shot.duration_s))
        seconds = max(caps.min_seconds, min(caps.max_seconds, seconds,
                                           config.SHOT_SECONDS_MAX))

        return ShotSpec(
            job_id=storyboard.job_id,
            shot_id=shot.shot_id,
            prompt=prompt,
            negative_prompt=negative,
            mode=mode,
            seconds=seconds,
            size=config.AGNES_VIDEO_SIZE if self.provider.name != "mock" else "720P",
            aspect_ratio=config.VIDEO_ASPECT_RATIO,
            seed=stable_seed(storyboard.theme, style.version, shot.index),
            first_frame_url=first_frame_url,
            last_frame_url=last_frame_url,
            reference_image_urls=refs,
            reference_audio_urls=audios,
            keyframe_local_path=keyframe_local,
            metadata={"shot_id": shot.shot_id, "scene_id": shot.scene_id,
                      "fact_refs": shot.fact_refs},
        )

    @staticmethod
    def _compose_prompt(storyboard: Storyboard, shot: Shot, options: JobOptions) -> str:
        style = storyboard.style_bible
        constraints = "；".join(style.culture_constraints[:6])
        parts = [
            style.visual_style,
            shot.video_prompt,
            f"Palette: {style.palette}." if style.palette else "",
            f"Lighting: {style.lighting}." if style.lighting else "",
            f"Lens: {style.lens}." if style.lens else "",
            f"Era and region: {style.era}." if style.era else "",
            f"Texture: {style.texture}." if style.texture else "",
            f"Cultural constraints: {constraints}." if constraints else "",
            "Vertical 9:16 composition, cinematic motion, natural continuous movement, "
            "no static image, no slideshow, no text or watermark.",
        ]
        return " ".join(p for p in parts if p).strip()

    # ---------------- 单镜生成 ----------------
    def _generate_one(self, storyboard: Storyboard, shot: Shot, spec: ShotSpec,
                      options: JobOptions, job_dir: str,
                      resume: ShotAsset | None = None) -> ShotAsset:
        if self.cancel_cb():
            raise JobCancelledError("任务已取消")

        cache_key = self.provider.cache_key(spec)
        asset = ShotAsset(
            shot_index=shot.index,
            shot_id=shot.shot_id,
            status="running",
            mode=spec.mode,
            provider=self.provider.name,
            model=self.provider.model,
            seed=spec.seed,
            keyframe_path=spec.keyframe_local_path,
            keyframe_url=spec.first_frame_url or "",
        )
        dest = os.path.join(job_dir, "shots", f"{shot.shot_id}.mp4")
        provider_json_path = os.path.join(job_dir, "shots", f"{shot.shot_id}.provider.json")
        os.makedirs(os.path.dirname(dest), exist_ok=True)

        # ---- 缓存命中 ----
        if options.cache_enabled and self.cache.enabled:
            if self.cache.promote(cache_key, dest):
                asset.status = "cached"
                asset.cache_hit = True
                asset.video_path = dest
                asset.duration_s = shot.duration_s
                self._emit("shot", asset, progress=1.0)
                self._write_provider_json(provider_json_path, spec, asset, cache_key)
                return asset

        # ---- 恢复：优先轮询上次已提交的远端任务，避免重复扣费 ----
        if resume and resume.provider == self.provider.name and \
                resume.provider_task_id:
            resumed = self._resume_task(
                resume, shot, spec, dest, provider_json_path, cache_key
            )
            if resumed:
                return resumed

        estimate = self.provider.estimate_cost(spec)
        entry = None
        last_error: Exception | None = None
        effective_spec = spec

        for attempt in range(1, max(1, options.max_provider_attempts) + 1):
            if self.cancel_cb():
                raise JobCancelledError("任务已取消")
            asset.attempts = attempt
            self._emit("shot", asset, progress=0.02)
            try:
                entry = self.ledger.reserve(estimate, item=shot.shot_id,
                                            provider=self.provider.name,
                                            seconds=spec.seconds)
                ref = self.provider.submit(effective_spec)
                asset.provider_task_id = ref.task_id
                # 立即上报 task_id，服务崩溃后可从 DB 恢复轮询。
                self._emit("shot", asset, progress=0.02)
                status = self._poll_until_done(ref, asset)
                result = self.provider.fetch_result(ref, dest, status)
                actual = self.ledger.settle(entry, result.cost_usd or estimate)
                entry = None

                asset.status = "succeeded"
                asset.video_path = dest
                asset.source_url = result.source_url
                asset.duration_s = result.duration_s or float(spec.seconds)
                asset.cost_usd = actual
                self._cache_result(cache_key, dest, result, effective_spec)
                self._emit("shot", asset, progress=1.0)
                self._write_provider_json(provider_json_path, effective_spec, asset, cache_key)
                return asset

            except JobCancelledError:
                if entry:
                    self.ledger.release(entry)
                raise
            except InsufficientBudgetError:
                if entry:
                    self.ledger.release(entry)
                raise
            except ProviderQuotaError as exc:
                if entry:
                    self.ledger.release(entry)
                last_error = exc
                logger.error("Provider 账户额度不足，停止重试: %s", exc)
                break
            except AuthError as exc:
                if entry:
                    self.ledger.release(entry)
                last_error = exc
                logger.error("Provider 鉴权失败，停止重试: %s", exc)
                break
            except ContentPolicyError as exc:
                if entry:
                    self.ledger.release(entry)
                last_error = exc
                effective_spec = self._sanitize_spec(effective_spec)
                logger.warning("镜头 %s 内容审核拒绝，已改写 Prompt 后重试", shot.shot_id)
            except UnsupportedCapabilityError as exc:
                if entry:
                    self.ledger.release(entry)
                last_error = exc
                effective_spec.mode = "text"
                effective_spec.first_frame_url = ""
                effective_spec.last_frame_url = ""
                effective_spec.reference_image_urls = []
                logger.warning("镜头 %s 能力不支持，回退 text 模式: %s", shot.shot_id, exc)
            except (RateLimitError, TransientProviderError, ProviderTaskFailedError) as exc:
                if entry:
                    self.ledger.release(entry)
                last_error = exc
                wait = self._backoff(attempt, exc)
                logger.warning("镜头 %s 第 %d 次失败（可重试），%.1fs 后重试: %s",
                               shot.shot_id, attempt, wait, exc)
                if isinstance(exc, ProviderTaskFailedError) and attempt >= 2:
                    effective_spec.seed = (effective_spec.seed + 104729) % (2 ** 31)
                time.sleep(wait)
            except (ValidationError, PermanentProviderError) as exc:
                if entry:
                    self.ledger.release(entry)
                last_error = exc
                logger.error("镜头 %s 永久失败: %s", shot.shot_id, exc)
                break
            except Exception as exc:  # 下载/解析等未知错误
                if entry:
                    self.ledger.release(entry)
                last_error = exc
                logger.warning("镜头 %s 生成异常（第 %d 次）: %s", shot.shot_id, attempt, exc)
                time.sleep(self._backoff(attempt, exc))

        # ---- 降级 ----
        asset.error = str(last_error or "unknown error")
        if options.allow_degraded_shot and spec.keyframe_local_path and \
                os.path.isfile(spec.keyframe_local_path):
            degraded = self._degrade(shot, spec, dest)
            if degraded:
                asset.status = "degraded"
                asset.degraded = True
                asset.video_path = dest
                asset.duration_s = degraded.duration_s or float(spec.seconds)
                asset.provider = degraded.provider
                asset.model = degraded.model
                asset.cost_usd = 0.0
                asset.provider_task_id = degraded.task_id
                self._emit("shot", asset, progress=1.0)
                self._write_provider_json(provider_json_path, spec, asset, cache_key)
                return asset

        asset.status = "failed"
        self._emit("shot", asset, progress=1.0)
        self._write_provider_json(provider_json_path, spec, asset, cache_key)
        return asset

    # ---------------- 断点恢复 ----------------
    def _resume_task(self, previous: ShotAsset, shot: Shot, spec: ShotSpec,
                     dest: str, provider_json_path: str,
                     cache_key: str) -> ShotAsset | None:
        ref = ProviderRef(provider=self.provider.name,
                          model=self.provider.model,
                          task_id=previous.provider_task_id,
                          raw={"spec": spec.to_dict(),
                               "request": {"seconds": spec.seconds}})
        asset = ShotAsset(
            shot_index=shot.index, shot_id=shot.shot_id, status="running",
            mode=spec.mode, provider=self.provider.name,
            model=self.provider.model, seed=spec.seed,
            provider_task_id=previous.provider_task_id,
            attempts=previous.attempts,
        )
        logger.info("恢复轮询已有 Provider 任务: %s / %s",
                    shot.shot_id, previous.provider_task_id)
        try:
            status = self._poll_until_done(ref, asset)
            result = self.provider.fetch_result(ref, dest, status)
        except JobCancelledError:
            raise
        except Exception as exc:
            logger.warning("恢复任务失败，将重新提交镜头 %s: %s",
                           shot.shot_id, exc)
            return None

        asset.status = "succeeded"
        asset.video_path = dest
        asset.source_url = result.source_url
        asset.duration_s = result.duration_s or float(spec.seconds)
        asset.cost_usd = float(result.cost_usd or 0.0)
        if asset.cost_usd > 0:
            # 恢复任务没有本地 reservation，直接记实际支出。
            self.ledger.record_charge(asset.cost_usd, item=shot.shot_id,
                                      provider=self.provider.name,
                                      recovered=True)
        self._cache_result(cache_key, dest, result, spec)
        self._emit("shot", asset, progress=1.0)
        self._write_provider_json(provider_json_path, spec, asset, cache_key)
        return asset

    # ---------------- 轮询 ----------------
    def _poll_until_done(self, ref, asset: ShotAsset) -> ProviderStatus:
        deadline = time.time() + config.VIDEO_POLL_TIMEOUT
        interval = config.VIDEO_POLL_INTERVAL
        while time.time() < deadline:
            if self.cancel_cb():
                self.provider.cancel(ref)
                raise JobCancelledError("任务已取消")
            try:
                status = self.provider.poll(ref)
            except RateLimitError as exc:
                wait = exc.retry_after_sec or max(2.0, interval)
                time.sleep(wait)
                continue
            except TransientProviderError:
                time.sleep(min(interval * 2, 10))
                continue
            if status.state == "completed":
                return status
            if status.state == "failed":
                raise ProviderTaskFailedError(status.error or "provider task failed")
            self._emit("shot", asset, progress=0.05)
            time.sleep(interval)
            interval = min(interval * 1.2, config.VIDEO_POLL_INTERVAL_MAX)
        raise TransientProviderError(f"轮询超时: {ref.task_id}")

    # ---------------- 辅助 ----------------
    def _cache_result(self, key: str, dest: str, result: VideoResult,
                      spec: ShotSpec) -> None:
        if not self.cache.enabled:
            return
        try:
            self.cache.put(
                key, dest, provider=result.provider, model=result.model,
                duration_sec=result.duration_s,
                metadata={"shot_id": spec.shot_id, "seconds": spec.seconds,
                          "seed": spec.seed, "mode": spec.mode},
            )
        except OSError as exc:
            logger.warning("写入视频缓存失败: %s", exc)

    def _degrade(self, shot: Shot, spec: ShotSpec, dest: str) -> VideoResult | None:
        try:
            ref = self.degraded_provider.submit(spec)
            status = self.degraded_provider.poll(ref)
            return self.degraded_provider.fetch_result(ref, dest, status)
        except Exception as exc:
            logger.error("镜头 %s 降级也失败: %s", shot.shot_id, exc)
            return None

    @staticmethod
    def _backoff(attempt: int, exc: Exception) -> float:
        retry_after = getattr(exc, "retry_after_sec", None)
        base = retry_after or min(2 * 2 ** (attempt - 1), 30)
        return float(base) + random.uniform(0, 0.5)

    @staticmethod
    def _sanitize_spec(spec: ShotSpec) -> ShotSpec:
        replacements = {
            r"\bblood\b": "red pigment",
            r"\bweapon\b": "ceremonial object",
            r"\bviolence\b": "dramatic gesture",
            r"\bcorpse\b": "historical figure",
        }
        prompt = spec.prompt
        for pattern, repl in replacements.items():
            prompt = re.sub(pattern, repl, prompt, flags=re.IGNORECASE)
        spec.prompt = prompt
        return spec

    def _write_provider_json(self, path: str, spec: ShotSpec, asset: ShotAsset,
                             cache_key: str) -> None:
        payload = {
            "spec": spec.to_dict(),
            "cache_key": cache_key,
            "asset": asset.to_dict(),
        }
        try:
            FileManager.atomic_write_json(path, payload)
        except OSError as exc:
            logger.warning("写入 provider.json 失败: %s", exc)

    def _emit(self, event_type: str, asset: ShotAsset, progress: float = 0.0) -> None:
        try:
            self.progress_cb({
                "type": event_type,
                "shot_index": asset.shot_index,
                "shot_id": asset.shot_id,
                "status": asset.status,
                "attempt": asset.attempts,
                "progress": progress,
                "degraded": asset.degraded,
                "cache_hit": asset.cache_hit,
                "provider_task_id": asset.provider_task_id,
                "error": asset.error,
            })
        except Exception:
            logger.debug("progress callback 异常", exc_info=True)


class GenerationCancelled(Exception):
    pass
