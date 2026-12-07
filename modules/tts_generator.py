"""
================================================================================
  modules/tts_generator.py — 模块三：多语种 TTS 语音合成
================================================================================

  对应需求文档 §5.2.3 "多语种语音合成模块"用例。

  功能:
    - 接收文案生成模块输出的多语种文本
    - 逐语种拆分文本，调用 edge-tts (微软免费 TTS) 生成 MP3 配音
    - 支持中/英/日/韩/法/西 6 种语言
    - 音频存入 ./res/audio 目录
    - edge-tts 不可用时回退至 gTTS

  技术依赖:
    - edge-tts (Microsoft Edge TTS) — 免费，国内网络可用
    - gTTS (Google TTS) — 免费公共接口，作为备用

  V2.0 性能优化:
    - asyncio.gather() 异步并行合成 6 语种 (~14s → ~3s)
"""

import asyncio
import logging
import os
import tempfile
from typing import Dict
from io import BytesIO

from gtts import gTTS
from gtts.lang import tts_langs

import config
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)


class TTSGenerator:
    """多语种 TTS 语音合成器 —— 将文案转为对应语种的 MP3 配音。"""

    def __init__(self):
        self.file_manager = FileManager()

    # ======================== 主流程 ========================
    def generate_all_audio(self, theme: str, texts: Dict[str, str]) -> Dict[str, str]:
        """为全部语种文案生成对应 MP3 配音 (异步并行)。

        Args:
            theme: 传统文化主题名称
            texts: 文案字典 {"zh": "中文文案", "en": "English text", ...}

        Returns:
            dict: {"zh": "/path/to/zh.mp3", "en": "/path/to/en.mp3", ...}
        """
        logger.info("=" * 50)
        logger.info("【模块三】多语种 TTS 语音合成 — 主题: %s", theme)
        logger.info("=" * 50)

        # ---- 异步并行合成全部语种 (性能优化) ----
        audio_paths = asyncio.run(self._generate_all_async(theme, texts))

        success_count = len(audio_paths)
        logger.info("【模块三】完成：共合成 %d 语种配音。", success_count)
        return audio_paths

    # ======================== 异步并行合成 ========================
    async def _generate_all_async(self, theme: str, texts: Dict[str, str]) -> Dict[str, str]:
        """用 asyncio.gather() 并发所有语种的 TTS 合成。

        Args:
            theme: 主题名称
            texts: 文案字典

        Returns:
            dict: 成功的音频路径字典
        """
        async def generate_one(lang_code: str, text: str) -> tuple:
            """单个语种的异步合成，返回 (lang_code, path)。"""
            lang_name = config.LANGUAGES.get(lang_code, lang_code)
            logger.info("正在合成 %s 语音...", lang_name)
            path = await self._generate_single_async(theme, lang_code, text)
            if path:
                logger.info("  ✓ %s 语音合成成功", lang_name)
            else:
                logger.error("  ✗ %s 语音合成失败", lang_name)
            return (lang_code, path)

        # 并发所有语种
        tasks = [
            generate_one(lang_code, text)
            for lang_code, text in texts.items()
        ]
        results = await asyncio.gather(*tasks)

        # 收集成功的结果
        audio_paths = {}
        for lang_code, path in results:
            if path:
                audio_paths[lang_code] = path

        return audio_paths

    # ======================== 单语种异步合成 ========================
    async def _generate_single_async(self, theme: str, lang_code: str, text: str) -> str:
        """异步生成单个语种的 MP3 配音。

        优先使用 edge-tts (微软 TTS)，国内网络可用；
        edge-tts 不可用时回退至 gTTS。

        Args:
            theme:     主题名称
            lang_code: 语言代码 (zh/en/ja/ko/fr/es)
            text:      待合成文本

        Returns:
            生成的 MP3 文件路径；失败返回空字符串
        """
        # ---- 方案一：edge-tts (微软免费 TTS，国内可用) ----
        try:
            return await self._edge_tts_generate(theme, lang_code, text)
        except Exception as e:
            logger.warning("edge-tts 合成失败 (%s): %s，尝试 gTTS 备用方案", lang_code, e)

        # ---- 方案二：gTTS (Google TTS，作为备用) ----
        # 注意：gTTS 是同步阻塞的网络调用，必须丢到线程里执行。
        # 若直接 await 之外的同步调用，会阻塞整个事件循环，
        # 导致其余语种的 edge-tts 协程全部卡死（曾使 6 语种合成耗时 2 分钟以上）。
        try:
            return await asyncio.to_thread(self._gtts_generate, theme, lang_code, text)
        except Exception as e:
            logger.error("gTTS 合成也失败 (%s): %s", lang_code, e)
            return ""

    # ======================== edge-tts 实现 ========================
    async def _edge_tts_generate(self, theme: str, lang_code: str, text: str) -> str:
        """使用 edge-tts 生成 MP3 配音。

        edge-tts 调用微软 Edge 浏览器的免费 TTS 接口，
        国内网络可直接访问，语音质量高。
        """
        import edge_tts

        voice = config.EDGE_TTS_LANG_CODE.get(lang_code, "en-US-JennyNeural")

        # 使用临时文件写入，然后读取
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            communicate = edge_tts.Communicate(text, voice)
            await communicate.save(tmp_path)

            # 读取生成的 MP3 数据
            with open(tmp_path, "rb") as f:
                mp3_data = f.read()

            # 保存到本地资源目录
            filepath = self.file_manager.save_audio(theme, lang_code, mp3_data)
            return filepath

        finally:
            # 清理临时文件
            if os.path.exists(tmp_path):
                os.remove(tmp_path)

    # ======================== gTTS 实现 (备用) ========================
    def _gtts_generate(self, theme: str, lang_code: str, text: str) -> str:
        """使用 gTTS 生成 MP3 配音（备用方案）。

        Args:
            theme:     主题名称
            lang_code: 语言代码 (zh/en/ja/ko/fr/es)
            text:      待合成文本

        Returns:
            生成的 MP3 文件路径；失败抛出异常
        """
        tts_lang = config.TTS_LANG_CODE.get(lang_code, lang_code)

        # 验证 gTTS 是否支持该语言
        supported = tts_langs()
        if tts_lang not in supported:
            logger.warning("gTTS 不支持语言代码 '%s'，尝试使用 '%s'", tts_lang, lang_code)
            tts_lang = lang_code

        # 调用 gTTS 合成语音
        tts = gTTS(text=text, lang=tts_lang, slow=False)

        # 写入内存缓冲区
        mp3_buffer = BytesIO()
        tts.write_to_fp(mp3_buffer)
        mp3_buffer.seek(0)

        # 保存到本地
        filepath = self.file_manager.save_audio(
            theme, lang_code, mp3_buffer.read()
        )
        return filepath
