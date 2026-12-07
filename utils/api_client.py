"""
================================================================================
  utils/api_client.py — HTTP API 请求客户端
================================================================================

  封装所有对外部 AI 接口的 HTTP 调用，统一处理超时、重试与异常。
  所有外部接口均通过 TCP/IP 协议传输数据。
"""

import time
import logging
from typing import Optional

import requests

import config

logger = logging.getLogger(__name__)


class APIError(Exception):
    """API 调用异常基类。"""
    pass


class APITimeoutError(APIError):
    """API 超时异常。"""
    pass


class APIClient:
    """API 请求客户端 —— 统一封装超时、重试、错误处理。"""

    def __init__(self, timeout: int = config.API_TIMEOUT, max_retries: int = config.MAX_RETRIES):
        self.timeout = timeout
        self.max_retries = max_retries
        self._session = requests.Session()

    # ======================== 通用请求方法 ========================
    def _request_with_retry(self, method: str, url: str, **kwargs) -> requests.Response:
        """带自动重试的 HTTP 请求。

        Args:
            method: HTTP 方法 (GET/POST)
            url:    请求地址
            **kwargs: 传递给 requests 的其他参数

        Returns:
            requests.Response 对象

        Raises:
            APITimeoutError: 全部重试后仍超时
            APIError:        其他请求异常
        """
        kwargs.setdefault("timeout", self.timeout)

        last_exception = None
        for attempt in range(1, self.max_retries + 2):
            try:
                logger.info("API 请求 [%s] %s (第 %d 次)", method, url[:120], attempt)
                resp = self._session.request(method, url, **kwargs)
                resp.raise_for_status()
                return resp
            except requests.exceptions.Timeout as e:
                last_exception = APITimeoutError(f"请求超时 ({self.timeout}s): {url}")
                logger.warning("请求超时 (尝试 %d/%d)", attempt, self.max_retries + 1)
            except requests.exceptions.ConnectionError as e:
                last_exception = APIError(f"网络连接失败: {e}")
                logger.warning("连接失败 (尝试 %d/%d)", attempt, self.max_retries + 1)
            except requests.exceptions.HTTPError as e:
                last_exception = APIError(f"HTTP 错误: {e}")
                logger.error("HTTP 错误: %s", e)
                break  # HTTP 4xx/5xx 不重试
            except requests.exceptions.RequestException as e:
                last_exception = APIError(f"请求异常: {e}")
                logger.warning("请求异常 (尝试 %d/%d): %s", attempt, self.max_retries + 1, e)

            if attempt <= self.max_retries:
                time.sleep(1 * attempt)  # 递增等待

        raise last_exception  # type: ignore

    # ======================== 文案生成 API ========================
    def generate_text(self, theme: str, target_lang: str, lang_name: str) -> Optional[str]:
        """调用大模型生成单语种短视频解说文案。

        Args:
            theme:      传统文化主题
            target_lang: 目标语言代码
            lang_name:   目标语言中文名称

        Returns:
            生成的文案字符串；失败时返回 None
        """
        system_prompt = (
            "你是一名专业的中国文化海外传播内容创作者。"
            "请根据用户提供的中国传统文化主题，生成一段适合短视频旁白的解说文案。"
            "要求：朗读时长控制在25~35秒（约80~150字），语言优美流畅，"
            "内容包含该文化主题的核心知识点与美学意境。"
        )

        user_prompt = (
            f"主题：{theme}\n"
            f"请用{lang_name}撰写一段中国传统文化短视频解说文案，"
            f"时长控制在25~35秒。只输出文案正文，不要包含任何解释或前缀。"
        )

        try:
            resp = self._request_with_retry(
                "POST",
                config.TEXT_API_URL,
                json={
                    "model": config.TEXT_MODEL,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                    "temperature": 0.8,
                    "max_tokens": 600,
                },
                headers={
                    "Authorization": f"Bearer {config.TEXT_API_KEY}",
                    "Content-Type": "application/json",
                },
            )
            data = resp.json()
            text = data["choices"][0]["message"]["content"].strip()
            logger.info("文案生成成功 → %s (%s)", theme, lang_name)
            return text

        except APIError as e:
            logger.warning("文案生成失败 (%s/%s): %s", theme, lang_name, e)
            return None

    # ======================== 结构化 JSON 生成（分镜 / 事实核查） ========================
    def chat_json(self, system_prompt: str, user_prompt: str, *,
                  temperature: float = 0.7, max_tokens: int = 4096,
                  model: str | None = None) -> Optional[str]:
        """调用兼容 OpenAI Chat 的接口，要求返回 JSON 对象文本。

        Returns:
            模型返回的原始文本；失败时返回 None。
        """
        payload = {
            "model": model or config.TEXT_MODEL,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        try:
            resp = self._request_with_retry(
                "POST",
                config.TEXT_API_URL,
                json=payload,
                headers={
                    "Authorization": f"Bearer {config.TEXT_API_KEY}",
                    "Content-Type": "application/json",
                },
                timeout=max(self.timeout, 120),
            )
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            logger.info("JSON 生成成功，长度 %d 字符", len(content or ""))
            return content
        except (APIError, KeyError, IndexError, ValueError) as e:
            logger.warning("JSON 生成失败: %s", e)
            return None

