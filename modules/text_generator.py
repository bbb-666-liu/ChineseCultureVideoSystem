"""
================================================================================
  modules/text_generator.py — 模块一：多语种文案自动生成
================================================================================

  对应需求文档 §5.2.1 "多语种文案生成"用例。

  功能:
    - 接收用户输入的传统文化主题
    - 封装 Prompt 发送至大模型 API
    - 一次性生成中/英/日/韩/法/西 6 语种短视频解说文案
    - 每种语言文案单独保存为 TXT，存入 ./res/text 目录
    - API 超时/失败时自动加载内置备用文案

  约束:
    - API 请求不超过 15s 超时
    - 每种语言文案朗读时长控制在 25~35 秒

  V2.0 性能优化:
    - 单次 API 调用生成全部 6 语种 (6 次 → 1 次)
"""

import json
import logging
from typing import Dict, Optional

import config
from utils.api_client import APIClient, APIError
from utils.file_manager import FileManager
from utils.fallback import FallbackProvider

logger = logging.getLogger(__name__)


class TextGenerator:
    """多语种文案生成器 —— 系统的核心起点模块。

    调用大模型 API，根据用户输入的文化主题，
    一次性生成 6 种语言的短视频解说文案。
    """

    def __init__(self):
        self.api_client = APIClient()
        self.file_manager = FileManager()

    # ======================== 主流程 ========================
    def generate_all(self, theme: str, langs: list = None) -> Dict[str, str]:
        """为指定主题生成指定语种的短视频解说文案。

        Args:
            theme: 中国传统文化主题
            langs: 目标语言代码列表，None 表示全部 6 种

        Returns:
            dict: {"zh": "中文文案", ...}
        """
        if langs is None:
            langs = list(config.LANGUAGES.keys())
        active_langs = {lc: config.LANGUAGES[lc] for lc in langs if lc in config.LANGUAGES}
        if not active_langs:
            active_langs = dict(config.LANGUAGES)

        lang_count = len(active_langs)
        lang_names = " / ".join(active_langs.values())

        logger.info("=" * 50)
        logger.info("【模块一】多语种文案生成 — 主题: %s (%d语种: %s)", theme, lang_count, lang_names)
        logger.info("=" * 50)

        # ---- 策略一：单次 API 调用 ----
        texts = self._generate_all_in_one(theme, active_langs)
        if texts:
            self._save_all(theme, texts)
            logger.info("【模块一】完成：共生成 %d 语种文案。", len(texts))
            return texts

        # ---- 策略二：逐个语种调用 ----
        logger.warning("单次批量生成失败，回退到逐个语种调用...")
        texts = self._generate_fallback_sequential(theme, active_langs)
        return texts

    # ======================== 批量生成 (性能优化) ========================
    def _generate_all_in_one(self, theme: str, active_langs: dict) -> Optional[Dict[str, str]]:
        """单次 API 调用生成指定语种文案。

        Args:
            theme:       传统文化主题
            active_langs: 目标语种 {lc: name, ...}

        Returns:
            文案字典；失败返回 None
        """
        lang_count = len(active_langs)
        lang_pairs = "、".join(f"{lc}({ln})" for lc, ln in active_langs.items())
        # 构造 JSON 示例
        json_example = "{" + ", ".join(f'"{lc}": "{ln}文案"' for lc, ln in active_langs.items()) + "}"

        system_prompt = (
            "你是一名专业的中国文化海外传播内容创作者。"
            "请根据用户提供的中国传统文化主题，生成多语种短视频旁白解说文案。"
            "每种语言朗读时长控制在25~35秒（约80~150字），语言优美流畅，"
            "内容包含该文化主题的核心知识点与美学意境。"
            "你必须严格按照 JSON 格式输出，不要包含任何解释或前缀。"
        )

        user_prompt = (
            f"主题：{theme}\n"
            f"请分别用以下{lang_count}种语言撰写中国传统文化短视频解说文案：{lang_pairs}\n"
            f"每种语言时长控制在25~35秒。\n"
            f"请严格按照以下 JSON 格式返回，key 为语言代码，value 为文案正文：\n"
            f"{json_example}"
        )

        try:
            resp = self.api_client._request_with_retry(
                "POST",
                config.TEXT_API_URL,
                json={
                    "model": config.TEXT_MODEL,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.8,
                    "max_tokens": 3000,
                    "response_format": {"type": "json_object"},
                },
                headers={
                    "Authorization": f"Bearer {config.TEXT_API_KEY}",
                    "Content-Type": "application/json",
                },
            )
            data = resp.json()
            raw_text = data["choices"][0]["message"]["content"].strip()
            texts = json.loads(raw_text)

            # 验证目标语种
            valid = {}
            for lang_code in active_langs:
                if lang_code in texts and texts[lang_code] and len(texts[lang_code].strip()) > 10:
                    valid[lang_code] = texts[lang_code].strip()
                    logger.info("  ✓ %s 文案生成成功 (%d 字)",
                                active_langs[lang_code], len(valid[lang_code]))

            min_ok = max(1, lang_count // 2)  # 至少一半语种成功
            if len(valid) >= min_ok:
                fallback_texts = FallbackProvider.get_texts()
                for lang_code in active_langs:
                    if lang_code not in valid:
                        valid[lang_code] = fallback_texts.get(lang_code, "")
                        logger.warning("  → %s 文案缺失，使用备用文案", active_langs[lang_code])
                return valid
            else:
                logger.warning("批量生成仅成功 %d/%d 语种，视为失败", len(valid), lang_count)
                return None

        except (json.JSONDecodeError, KeyError) as e:
            logger.warning("批量生成 JSON 解析失败: %s", e)
            return None
        except APIError as e:
            logger.warning("批量生成 API 调用失败: %s", e)
            return None
        except Exception as e:
            logger.warning("批量生成未知异常: %s", e)
            return None

    # ======================== 逐个语种生成 (兼容回退) ========================
    def _generate_fallback_sequential(self, theme: str, active_langs: dict) -> Dict[str, str]:
        """逐个语种调用 API 生成文案。

        Returns:
            dict: 文案字典
        """
        texts = {}
        fallback_texts = FallbackProvider.get_texts()
        api_failed = False

        for lang_code, lang_name in active_langs.items():
            logger.info("正在生成 %s 文案...", lang_name)

            if not api_failed:
                text = self._generate_single(theme, lang_code, lang_name)
                if text is None:
                    logger.warning("→ %s 文案 API 生成失败，后续语种使用备用方案", lang_name)
                    api_failed = True
                    text = fallback_texts.get(lang_code, "")
            else:
                text = fallback_texts.get(lang_code, "")

            if text:
                texts[lang_code] = text

        if not texts:
            logger.warning("所有语种文案生成失败，全部使用内置备用文案")
            texts = {lc: fallback_texts.get(lc, "") for lc in active_langs}

        self._save_all(theme, texts)
        logger.info("【模块一】完成：文案生成完毕。")
        return texts

    def _save_all(self, theme: str, texts: Dict[str, str]):
        """保存所有语种文案到磁盘。"""
        for lang_code, content in texts.items():
            self.file_manager.save_text(theme, lang_code, content)

    # ======================== 单语种生成 ========================
    def _generate_single(self, theme: str, lang_code: str, lang_name: str) -> Optional[str]:
        """调用 AI 生成单个语种的解说文案。

        内部封装 Prompt → API 请求 → 结果提取全流程。

        Args:
            theme:      传统文化主题
            lang_code:  语言代码
            lang_name:  语言中文名称

        Returns:
            生成的文案文本；失败返回 None
        """
        try:
            text = self.api_client.generate_text(theme, lang_code, lang_name)
            if text:
                logger.info("  ✓ %s 文案生成成功 (%d 字)", lang_name, len(text))
            return text
        except APIError as e:
            logger.error("  ✗ %s 文案生成异常: %s", lang_name, e)
            return None
