"""
================================================================================
  utils/sensitive_checker.py — 敏感词检测工具
================================================================================

  从敏感词库加载词汇，对输入文本进行匹配检测。
  用于：用户主题校验 → 文案内容审核 → 违规自动标记
"""

import logging
from typing import List, Tuple

logger = logging.getLogger(__name__)

# 缓存：避免每次请求都查询数据库
_cached_words: List[str] = []
_cache_loaded: bool = False


def _load_words() -> List[str]:
    """从 admin.db 敏感词表加载全部敏感词（带缓存）。"""
    global _cached_words, _cache_loaded
    if _cache_loaded:
        return _cached_words

    try:
        from web.admin_models import get_admin_db
        conn = get_admin_db()
        rows = conn.execute("SELECT word FROM sensitive_words").fetchall()
        conn.close()
        _cached_words = [r["word"] for r in rows if r["word"] and r["word"].strip()]
        _cache_loaded = True
        logger.info("敏感词库已加载：共 %d 条", len(_cached_words))
    except Exception as e:
        logger.warning("加载敏感词库失败: %s", e)
        _cached_words = []
        _cache_loaded = True
    return _cached_words


def refresh_cache():
    """重新加载敏感词库（管理员增删敏感词后调用）。"""
    global _cached_words, _cache_loaded
    _cache_loaded = False
    _cached_words = []
    return _load_words()


def check(text: str) -> Tuple[bool, List[str]]:
    """检测文本是否包含敏感词。

    Args:
        text: 待检测文本

    Returns:
        (是否违规, 命中的敏感词列表)
    """
    words = _load_words()
    if not words or not text:
        return False, []

    hits = []
    text_lower = text.lower()
    for w in words:
        if w.lower() in text_lower:
            hits.append(w)

    return len(hits) > 0, hits


def check_theme(theme: str) -> Tuple[bool, str]:
    """检测用户输入的主题是否合规。

    Args:
        theme: 用户输入的主题关键词

    Returns:
        (是否通过, 失败原因)
    """
    if not theme or not theme.strip():
        return False, "主题不能为空"

    violated, hits = check(theme)
    if violated:
        reason = f"主题包含敏感内容，请修改后重试"
        logger.warning("主题被拦截: '%s' → 命中 %s", theme, hits)
        return False, reason

    return True, ""


def scan_texts(texts: dict) -> dict:
    """扫描多语种文案，返回每个语种的违规情况。

    Args:
        texts: {"zh": "中文文案", "en": "English text", ...}

    Returns:
        {"zh": ["敏感词1", "敏感词2"], ...}  — 仅包含有违规的语种
    """
    result = {}
    for lang_code, text in texts.items():
        violated, hits = check(text)
        if violated:
            result[lang_code] = hits
            logger.warning("文案敏感词命中 [%s]: %s", lang_code, hits)
    return result
