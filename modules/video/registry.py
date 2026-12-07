"""Provider 注册表：按配置创建视频生成 Provider。"""

from __future__ import annotations

import logging
from typing import Callable

from core.errors import ConfigError
from modules.video.base import VideoProvider

logger = logging.getLogger(__name__)

_FACTORIES: dict[str, Callable[..., VideoProvider]] = {}


def register(name: str, factory: Callable[..., VideoProvider]) -> None:
    _FACTORIES[name] = factory


def provider_names() -> list[str]:
    return sorted(_FACTORIES)


def get_provider(name: str | None = None, **kwargs) -> VideoProvider:
    key = (name or "").strip().lower()
    if key not in _FACTORIES:
        raise ConfigError(f"未知视频 Provider: {name}; 可选: {provider_names()}")
    return _FACTORIES[key](**kwargs)


def _agnes(**kwargs) -> VideoProvider:
    from modules.video.agnes_provider import AgnesVideoProvider
    return AgnesVideoProvider(**kwargs)


def _mock(**kwargs) -> VideoProvider:
    from modules.video.mock_provider import MockVideoProvider
    return MockVideoProvider(**kwargs)


def _keyframe_motion(**kwargs) -> VideoProvider:
    from modules.video.keyframe_motion import KeyframeMotionProvider
    return KeyframeMotionProvider(**kwargs)


register("agnes", _agnes)
register("mock", _mock)
register("keyframe_motion", _keyframe_motion)
