"""
modules/culture/knowledge_base.py — 策展文化知识库检索

当前使用别名/关键词匹配，不引入向量数据库，保证离线可用与可解释。
未命中主题时返回通用知识包，并强制人工复核。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

import config
from core.models import CultureKnowledge, KeyFact, KnowledgeSource, Terminology
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)

GENERIC_FORBIDDEN_VISUALS = [
    "modern clothing",
    "western fantasy armor",
    "anime style",
    "Japanese kimono",
    "Korean hanbok",
    "extra fingers",
    "deformed hands",
    "text watermark",
    "logo",
    "celebrity likeness",
]


class CultureKnowledgeBase:
    def __init__(self, index_path: str | None = None):
        self.index_path = index_path or os.path.join(config.KNOWLEDGE_DIR, "culture_kb.json")
        self._index = FileManager.read_json(self.index_path, default={}) or {}
        self._cache: dict[str, CultureKnowledge] = {}

    # ---------------- 索引 ----------------
    def topics(self) -> list[dict[str, Any]]:
        return list(self._index.get("topics", []))

    def topic_ids(self) -> list[str]:
        return [t.get("topic_id", "") for t in self.topics()]

    def _match_entry(self, theme: str) -> dict | None:
        text = (theme or "").strip().lower()
        if not text:
            return None

        best: tuple[int, dict] | None = None
        for entry in self.topics():
            candidates = [entry.get("display_name", ""), *entry.get("aliases", [])]
            for candidate in candidates:
                cand = (candidate or "").strip().lower()
                if not cand:
                    continue
                if text == cand:
                    return entry
                if len(cand) >= 2 and (cand in text or text in cand):
                    score = len(cand)
                    if best is None or score > best[0]:
                        best = (score, entry)
        return best[1] if best else None

    # ---------------- 读取主题 ----------------
    def get_topic(self, topic_id: str) -> CultureKnowledge | None:
        if topic_id in self._cache:
            return self._cache[topic_id]
        entry = next((t for t in self.topics() if t.get("topic_id") == topic_id), None)
        if not entry:
            return None
        data_file = entry.get("data_file", "")
        path = os.path.abspath(os.path.join(config.KNOWLEDGE_DIR, data_file))
        if os.path.commonpath([os.path.abspath(config.KNOWLEDGE_DIR), path]) != os.path.abspath(config.KNOWLEDGE_DIR):
            logger.error("知识库路径越界: %s", data_file)
            return None
        data = FileManager.read_json(path, default=None)
        if not data:
            logger.warning("知识库文件缺失或损坏: %s", path)
            return None
        knowledge = self._build(data)
        knowledge.display_name = data.get("canonical_topic") or entry.get("display_name", "")
        knowledge.matched = True
        knowledge.needs_review = data.get("review_status") != "curated"
        self._cache[topic_id] = knowledge
        return knowledge

    @staticmethod
    def _build(data: dict) -> CultureKnowledge:
        knowledge = CultureKnowledge(
            topic_id=data.get("topic_id", "generic"),
            display_name=data.get("canonical_topic", "") or data.get("display_name", ""),
            aliases=list(data.get("aliases", [])),
            era=data.get("dynasty_or_period", ""),
            region=data.get("region", ""),
            summary=data.get("summary", ""),
            misconceptions=list(data.get("misconceptions", [])),
            visual_motifs=list(data.get("visual_motifs", [])),
            forbidden_visuals=list(data.get("forbidden_visuals", [])),
            taboos=list(data.get("taboos", [])),
            bgm_mood=data.get("bgm_mood", ""),
            review_status=data.get("review_status", "unreviewed"),
        )
        knowledge.key_facts = [
            KeyFact(
                id=str(item.get("id") or item.get("fact_id") or f"{knowledge.topic_id}_f{i + 1}"),
                claim_zh=item.get("statement") or item.get("claim_zh", ""),
                source_ids=list(item.get("source_ids", [])),
                confidence=float(item.get("confidence", 0.5)),
            )
            for i, item in enumerate(data.get("facts", []))
        ]
        knowledge.sources = [
            KnowledgeSource(
                id=str(item.get("id", "")),
                title=item.get("title", ""),
                url=item.get("url", ""),
                license=item.get("license", ""),
                credibility=item.get("credibility", "B"),
            )
            for item in data.get("sources", [])
        ]
        knowledge.terminology = [
            Terminology(
                term=item.get("term", ""),
                pinyin=item.get("pinyin", ""),
                meaning=item.get("meaning", ""),
                avoid=list(item.get("avoid", [])),
            )
            for item in data.get("terminology", [])
        ]
        return knowledge

    # ---------------- 检索 ----------------
    def retrieve(self, theme: str) -> CultureKnowledge:
        entry = self._match_entry(theme)
        if entry:
            knowledge = self.get_topic(entry.get("topic_id", ""))
            if knowledge:
                logger.info("命中文化知识库: %s (%s)", theme, knowledge.topic_id)
                return knowledge

        logger.warning("未命中策展知识库，使用通用模板并要求人工复核: %s", theme)
        return CultureKnowledge(
            topic_id="generic",
            display_name=theme.strip() or "中国文化",
            aliases=[],
            era="",
            region="中国",
            summary="该主题暂无策展知识条目，生成内容必须人工复核，避免编造年代、人物与数字。",
            visual_motifs=["中国传统美学", "自然意境", "手工艺细节"],
            forbidden_visuals=list(GENERIC_FORBIDDEN_VISUALS),
            taboos=["不得编造历史年代、人物关系、具体数字与典故出处"],
            bgm_mood="含蓄、东方",
            review_status="unreviewed",
            matched=False,
            needs_review=True,
        )

    # ---------------- 合规扫描 ----------------
    @staticmethod
    def check_taboos(text: str, knowledge: CultureKnowledge) -> list[str]:
        """返回文本中命中的禁忌词（简单包含匹配，供 Prompt/字幕预检）。"""
        hits: list[str] = []
        if not text:
            return hits
        for taboo in knowledge.taboos:
            # 禁忌条目通常是整句规范，提取其中较长的关键词过于复杂；
            # 这里仅对短词（<= 8 字）做包含检查，长句交给 LLM 事实核查。
            if 2 <= len(taboo) <= 8 and taboo in text:
                hits.append(taboo)
        return hits

    @staticmethod
    def is_probably_cjk(text: str) -> bool:
        return bool(re.search(r"[一-鿿]", text or ""))
