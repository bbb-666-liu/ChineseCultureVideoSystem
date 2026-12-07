"""
core/errors.py — 流水线错误分类

将外部 Provider、ffmpeg、预算、配置等错误收敛为带语义的类型，
供重试/降级/熔断逻辑判断，避免上层用字符串猜错误。
"""

from __future__ import annotations


class PipelineError(Exception):
    """流水线错误基类。"""

    code = "pipeline_error"
    retryable = False

    def __init__(self, message: str = "", *, code: str | None = None,
                 http_status: int | None = None,
                 retry_after_sec: float | None = None, raw: dict | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        self.http_status = http_status
        self.retry_after_sec = retry_after_sec
        self.raw = raw or {}

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"[{self.code}] {self.message}"


class ConfigError(PipelineError):
    code = "config_error"


class ValidationError(PipelineError):
    code = "validation_error"


class TransientProviderError(PipelineError):
    """网络抖动、5xx、超时等可重试错误。"""

    code = "provider_transient"
    retryable = True


class RateLimitError(TransientProviderError):
    code = "provider_rate_limit"


class ProviderTimeoutError(TransientProviderError):
    code = "provider_timeout"


class ProviderTaskFailedError(TransientProviderError):
    """Provider 任务最终失败；允许换 seed/简化 prompt 后重试。"""

    code = "provider_task_failed"


class ProviderUnavailableError(TransientProviderError):
    code = "provider_unavailable"


class PermanentProviderError(PipelineError):
    """参数错误、鉴权错误等不可重试错误。"""

    code = "provider_permanent"


class AuthError(PermanentProviderError):
    code = "provider_auth"


class ProviderQuotaError(PermanentProviderError):
    """Provider 账户余额/配额不足；重试无意义，需要充值或换 Key。"""

    code = "provider_quota_exceeded"


class ContentPolicyError(PermanentProviderError):
    """内容审核拒绝；可通过改写 prompt 再尝试。"""

    code = "content_policy"
    retryable = True  # 允许一次“改写后重试”，由重试矩阵控制


class UnsupportedCapabilityError(PermanentProviderError):
    code = "unsupported_capability"


class InsufficientBudgetError(PipelineError):
    code = "budget_exceeded"


class JobCancelledError(PipelineError):
    code = "job_cancelled"


class MediaError(PipelineError):
    code = "media_error"


class QCError(PipelineError):
    code = "qc_failed"
