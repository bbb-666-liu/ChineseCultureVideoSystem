"""
================================================================================
  modules/__init__.py — 核心业务模块初始化
================================================================================

  V3.0 核心流程（镜头级文生视频）:
    script.storyboard_generator — 结构化分镜
    video.generator             — 逐镜文生视频
    audio.tts_generator         — 逐镜配音
    editing.composer            — 时间线合成
"""

from .text_generator import TextGenerator
from .tts_generator import TTSGenerator
from .video_composer import VideoComposer

__all__ = ["TextGenerator", "TTSGenerator", "VideoComposer"]
