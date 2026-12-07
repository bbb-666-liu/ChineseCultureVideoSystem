"""
================================================================================
  utils/fallback.py — 内置备用文案
================================================================================

  当文案大模型不可用时，使用内置示例文案，保证分镜/配音流程仍可演示。
  项目已改为纯文生视频，不再提供本地占位图片生成。
"""

from __future__ import annotations

import config


class FallbackProvider:
    """备用内容提供器 —— 仅保留内置文案与默认主题。"""

    @staticmethod
    def get_texts() -> dict:
        """获取内置示例文案 (6 语种)。"""
        return config.FALLBACK_TEXTS.copy()

    @staticmethod
    def get_theme() -> str:
        """获取默认主题名称。"""
        return config.FALLBACK_THEME
