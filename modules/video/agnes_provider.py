"""
modules/video/agnes_provider.py — Agnes Video 2.5 Flash Provider

官方接口要点：
  POST https://apihub.agnes-ai.com/v1/videos
    model=agnes-video-2.5-flash
    mode=text|keyframe|reference
    seconds="4".."12"
    size="720P"
    aspect_ratio="9:16"（720x1280）
    seed, n=1
    first_frame / last_frame / images[](<=5) / audios[](<=3)
  轮询 GET https://apihub.agnes-ai.com/agnesapi?video_id=...&model_name=...
    状态 queued | in_progress | completed | failed，完成后取顶层 url。

所有媒体 URL 必须是公网可访问的 http(s) 地址；本模块不会把本地路径传给 API。
"""

from __future__ import annotations

import logging
import os
import random
import time
from typing import Any

import requests

import config
from core.errors import (
    AuthError,
    ContentPolicyError,
    PermanentProviderError,
    ProviderQuotaError,
    ProviderTaskFailedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
    TransientProviderError,
    ValidationError,
)
from core.models import ShotSpec
from modules.editing.ffmpeg_utils import stream_summary
from modules.video.base import (
    ProviderCapabilities,
    ProviderHealth,
    ProviderRef,
    ProviderStatus,
    VideoProvider,
    VideoResult,
)
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)


class AgnesVideoProvider(VideoProvider):
    name = "agnes"
    model = "agnes-video-2.5-flash"
    capabilities = ProviderCapabilities(
        modes=("text", "keyframe", "reference"),
        min_seconds=4,
        max_seconds=12,
        sizes=("720P",),
        aspect_ratios=("9:16", "16:9", "1:1"),
        max_reference_images=5,
        max_reference_audios=3,
        supports_seed=True,
        supports_last_frame=True,
    )

    def __init__(self, api_key: str | None = None, *, submit_url: str | None = None,
                 poll_url: str | None = None, model: str | None = None,
                 timeout: int | None = None):
        self.api_key = api_key or config.AGNES_API_KEY
        self.model = model or config.AGNES_VIDEO_MODEL
        self.submit_url = submit_url or config.AGNES_VIDEO_API_URL
        self.poll_url = poll_url or config.AGNES_VIDEO_POLL_URL
        self.timeout = timeout or config.VIDEO_REQUEST_TIMEOUT
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        })

    # ---------------- 请求与错误 ----------------
    def _error_message(self, resp: requests.Response) -> str:
        try:
            data = resp.json()
        except ValueError:
            return (resp.text or "")[:500]
        if isinstance(data.get("error"), dict):
            return str(data["error"].get("message") or data["error"])
        if isinstance(data.get("error"), str):
            return data["error"]
        for key in ("message", "msg", "detail"):
            if data.get(key):
                return str(data[key])
        return str(data)[:500]

    def _classify(self, resp: requests.Response, context: str) -> Exception:
        message = self._error_message(resp)
        status = resp.status_code
        lower = message.lower()
        # 账户余额/配额不足返回 403（不是 Key 错误，也不应重试）。
        if status in (401, 402, 403) and any(
            word in lower for word in
            ("insufficient user quota", "insufficient quota", "quota",
             "balance", "remaining")
        ):
            return ProviderQuotaError(
                f"{context} 账户额度不足，请充值或更换 API Key: {message}",
                http_status=status,
            )
        if status in (401, 403):
            return AuthError(f"{context} 鉴权失败: {message}", http_status=status)
        if status == 429:
            retry_after = None
            try:
                retry_after = float(resp.headers.get("Retry-After", "0")) or None
            except (TypeError, ValueError):
                pass
            return RateLimitError(f"{context} 限流: {message}", http_status=status,
                                  retry_after_sec=retry_after)
        # Agnes 队列满时会返回 5xx + "video queue is full, please retry later"。
        # 这不是永久错误，按限流处理并给足退避时间。
        if any(word in lower for word in
               ("queue is full", "queue full", "please retry later", "server busy")):
            return RateLimitError(f"{context} 服务繁忙: {message}",
                                  http_status=status, retry_after_sec=30.0)
        if status >= 500:
            return TransientProviderError(f"{context} 服务端错误: {message}",
                                          http_status=status)
        if any(word in lower for word in
               ("moderation", "content policy", "sensitive", "violation", "审核", "违规")):
            return ContentPolicyError(f"{context} 内容审核拒绝: {message}", http_status=status)
        if status == 408:
            return ProviderTimeoutError(f"{context} 超时: {message}", http_status=status)
        return PermanentProviderError(f"{context} 请求失败: {message}", http_status=status)

    def validate(self, spec: ShotSpec) -> None:
        super().validate(spec)
        for url in [spec.first_frame_url, spec.last_frame_url,
                    *spec.reference_image_urls, *spec.reference_audio_urls]:
            if url and not url.lower().startswith(("http://", "https://")):
                raise ValidationError(f"Agnes 要求公网 http(s) 媒体 URL: {url[:100]}")
        if spec.mode == "reference" and len(spec.reference_image_urls) > 5:
            raise ValidationError("reference 模式最多 5 张参考图")
        if len(spec.reference_audio_urls) > 3:
            raise ValidationError("参考音频最多 3 条")

    # ---------------- 提交 ----------------
    def _payload(self, spec: ShotSpec) -> dict[str, Any]:
        # Agnes Video 只接受白名单字段；negative_prompt 不是合法字段，
        # 因此把负向约束并入 prompt 文本，而不是作为独立参数发送。
        prompt = spec.prompt
        if spec.negative_prompt:
            prompt = f"{prompt}\nAvoid: {spec.negative_prompt}."
        payload: dict[str, Any] = {
            "model": self.model,
            "prompt": prompt,
            "mode": spec.mode,
            "seconds": str(int(spec.seconds)),
            "size": spec.size,
            "aspect_ratio": spec.aspect_ratio,
            "n": 1,
        }
        if spec.seed:
            payload["seed"] = int(spec.seed)
        if spec.mode == "keyframe":
            if spec.first_frame_url:
                payload["first_frame"] = spec.first_frame_url
            if spec.last_frame_url:
                payload["last_frame"] = spec.last_frame_url
        if spec.mode == "reference":
            payload["images"] = list(spec.reference_image_urls[:5])
        if spec.reference_audio_urls:
            payload["audios"] = list(spec.reference_audio_urls[:3])
        return payload

    def submit(self, spec: ShotSpec) -> ProviderRef:
        self.validate(spec)
        payload = self._payload(spec)
        last_error: Exception | None = None
        for attempt in range(1, 4):
            try:
                resp = self._session.post(self.submit_url, json=payload,
                                          timeout=self.timeout)
            except requests.exceptions.Timeout as exc:
                last_error = ProviderTimeoutError(f"提交超时: {exc}")
            except requests.exceptions.RequestException as exc:
                last_error = ProviderUnavailableError(f"提交网络错误: {exc}")
            else:
                if resp.status_code < 400:
                    data = resp.json()
                    video_id = self._pick_video_id(data)
                    if not video_id:
                        raise PermanentProviderError(
                            f"Agnes 响应缺少 video_id: {str(data)[:300]}"
                        )
                    logger.info("Agnes 任务已提交: %s (attempt=%d)", video_id, attempt)
                    return ProviderRef(provider=self.name, model=self.model,
                                       task_id=str(video_id),
                                       raw={"request": payload, "response": data})
                err = self._classify(resp, "Agnes 提交")
                if not isinstance(err, (TransientProviderError, RateLimitError)):
                    raise err
                last_error = err
                wait = getattr(err, "retry_after_sec", None) or min(2 * 2 ** (attempt - 1), 30)
                time.sleep(wait + random.uniform(0, 0.5))
                continue

            if attempt < 3:
                time.sleep(min(2 * 2 ** (attempt - 1), 30) + random.uniform(0, 0.5))

        raise last_error or ProviderUnavailableError("Agnes 提交失败")

    @staticmethod
    def _pick_video_id(data: dict) -> str:
        if not isinstance(data, dict):
            return ""
        for key in ("video_id", "id", "task_id"):
            if data.get(key):
                return str(data[key])
        for container in ("data", "result", "output"):
            nested = data.get(container)
            if isinstance(nested, dict):
                for key in ("video_id", "id", "task_id"):
                    if nested.get(key):
                        return str(nested[key])
        return ""

    # ---------------- 轮询 ----------------
    def poll(self, ref: ProviderRef) -> ProviderStatus:
        params = {"video_id": ref.task_id, "model_name": self.model}
        try:
            resp = self._session.get(self.poll_url, params=params, timeout=self.timeout)
        except requests.exceptions.Timeout:
            return ProviderStatus(state="running", progress=0.0,
                                  error="poll timeout", error_code="poll_timeout")
        except requests.exceptions.RequestException as exc:
            raise ProviderUnavailableError(f"轮询网络错误: {exc}") from exc

        if resp.status_code == 404:
            raise PermanentProviderError(f"任务不存在: {ref.task_id}", http_status=404)
        if resp.status_code >= 400:
            raise self._classify(resp, "Agnes 轮询")

        try:
            data = resp.json()
        except ValueError as exc:
            raise TransientProviderError(f"轮询响应不是 JSON: {resp.text[:200]}") from exc

        node = data
        for container in ("data", "result", "output"):
            if isinstance(data.get(container), dict):
                node = data[container]
                break

        raw_status = str(node.get("status") or data.get("status") or "").lower()
        mapping = {
            "queued": "queued", "pending": "queued", "created": "queued",
            "in_progress": "running", "processing": "running", "running": "running",
            "completed": "completed", "succeeded": "completed", "success": "completed",
            "failed": "failed", "error": "failed", "cancelled": "failed",
        }
        state = mapping.get(raw_status, "running")

        video_url = (
            node.get("url") or node.get("video_url") or data.get("url")
            or data.get("video_url") or ""
        )
        if not video_url:
            output = node.get("output") or data.get("output")
            if isinstance(output, dict):
                video_url = output.get("url") or output.get("video_url") or ""
            elif isinstance(output, list) and output:
                first = output[0]
                if isinstance(first, dict):
                    video_url = first.get("url", "")

        error = ""
        err_node = node.get("error") or data.get("error")
        if isinstance(err_node, dict):
            error = str(err_node.get("message") or err_node.get("code") or err_node)
        elif err_node:
            error = str(err_node)

        if state == "failed":
            lower = error.lower()
            if any(w in lower for w in ("moderation", "policy", "sensitive", "violation", "审核")):
                raise ContentPolicyError(f"Agnes 任务被内容审核拒绝: {error}")
            raise ProviderTaskFailedError(f"Agnes 任务失败: {error or raw_status}")

        if state == "completed" and not video_url:
            raise TransientProviderError("Agnes 任务已完成但缺少视频 URL")

        return ProviderStatus(state=state, video_url=video_url, raw=data)

    # ---------------- 下载 ----------------
    def fetch_result(self, ref: ProviderRef, dest_path: str,
                     status: ProviderStatus | None = None) -> VideoResult:
        status = status or self.poll(ref)
        if not status.video_url:
            raise TransientProviderError("没有可下载的视频 URL")

        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        last_error: Exception | None = None
        for attempt in range(1, config.VIDEO_DOWNLOAD_RETRIES + 2):
            try:
                with self._session.get(status.video_url, timeout=max(self.timeout, 120),
                                       stream=True) as resp:
                    if resp.status_code >= 400:
                        raise TransientProviderError(
                            f"下载失败 HTTP {resp.status_code}: {status.video_url[:120]}"
                        )
                    tmp = dest_path + ".part"
                    with open(tmp, "wb") as f:
                        for chunk in resp.iter_content(chunk_size=1024 * 256):
                            if chunk:
                                f.write(chunk)
                    if os.path.getsize(tmp) < 10_000:
                        os.remove(tmp)
                        raise TransientProviderError("下载文件过小，疑似失败")
                    os.replace(tmp, dest_path)
                summary = stream_summary(dest_path)
                if not summary["has_video"]:
                    raise TransientProviderError("下载文件不是有效视频")
                return VideoResult(
                    video_path=dest_path,
                    source_url=status.video_url,
                    provider=self.name,
                    model=self.model,
                    task_id=ref.task_id,
                    duration_s=summary.get("duration_s", 0.0),
                    cost_usd=self.estimate_cost_from_ref(ref),
                    raw=status.raw,
                )
            except (requests.exceptions.RequestException, TransientProviderError) as exc:
                last_error = exc
                if attempt <= config.VIDEO_DOWNLOAD_RETRIES:
                    time.sleep(2 * attempt)
                    continue
                raise

        raise last_error or TransientProviderError("下载失败")

    def estimate_cost_from_ref(self, ref: ProviderRef) -> float:
        spec = (ref.raw or {}).get("request") or {}
        try:
            return round(float(spec.get("seconds", 0)) * config.VIDEO_PRICE_PER_SECOND, 4)
        except (TypeError, ValueError):
            return 0.0

    def cancel(self, ref: ProviderRef) -> None:
        # Flash 文档未提供稳定的取消接口；这里只记录，避免误调用。
        logger.info("Agnes 任务取消请求（当前接口不支持服务端取消）: %s", ref.task_id)

    def health(self) -> ProviderHealth:
        if not self.api_key:
            return ProviderHealth(healthy=False, detail="AGNES_API_KEY 为空")
        return ProviderHealth(healthy=True, detail="configured (remote check skipped)")
