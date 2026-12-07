"""
modules/culture/fact_checker.py — 文化事实核查

默认规则核查（零额外 API 成本）：
  - 旁白中的具体年份/数字是否出现在策展知识事实中；
  - 未策展主题标记 needs_review；
  - 术语误用（知识库 terminology.avoid）扫描。

可选 LLM 核查（FACT_CHECK_LLM=true）：
  对每条旁白判断 supported / unsupported，并返回 fact_ids。
"""

from __future__ import annotations

import logging
import re

import config
from core.models import CultureKnowledge, FactCheckResult, Storyboard, now_iso

logger = logging.getLogger(__name__)

_YEAR_RE = re.compile(r"(?:公元)?\s*(\d{3,4})\s*年")


class FactChecker:
    def __init__(self, use_llm: bool | None = None):
        self.use_llm = config.FACT_CHECK_LLM if use_llm is None else use_llm

    def check(self, storyboard: Storyboard,
              knowledge: CultureKnowledge) -> FactCheckResult:
        result = FactCheckResult(status="pass", checked_at=now_iso())

        if not knowledge.matched:
            result.status = "warn"
            result.issues.append({
                "type": "uncatalogued_topic",
                "detail": "主题未命中策展知识库，建议人工复核",
            })

        fact_text = " ".join(
            f"{f.claim_zh} {' '.join(f.source_ids)}" for f in knowledge.key_facts
        )
        known_years = set(_YEAR_RE.findall(fact_text))

        for shot in storyboard.ordered_shots():
            for lang, text in (shot.narration or {}).items():
                if not text:
                    continue
                for year in _YEAR_RE.findall(text):
                    if year not in known_years:
                        result.issues.append({
                            "type": "unsupported_year",
                            "shot_index": shot.index,
                            "lang": lang,
                            "claim": year,
                            "detail": f"年份 {year} 不在策展事实中",
                        })
                for term in knowledge.terminology:
                    for wrong in term.avoid or []:
                        if wrong and wrong in text:
                            result.issues.append({
                                "type": "terminology",
                                "shot_index": shot.index,
                                "lang": lang,
                                "claim": wrong,
                                "detail": f"建议改用「{term.term}」",
                            })
            if shot.fact_refs:
                valid = knowledge.fact_id_set()
                bad = [f for f in shot.fact_refs if f not in valid]
                if bad:
                    result.issues.append({
                        "type": "unknown_fact_ref",
                        "shot_index": shot.index,
                        "detail": f"无效事实引用: {', '.join(bad)}",
                    })

        if self.use_llm:
            try:
                result.issues.extend(self._llm_check(storyboard, knowledge))
            except Exception:
                logger.warning("LLM 事实核查失败，保留规则核查结果", exc_info=True)

        if any(i.get("type") in {"unsupported_year", "terminology"} for i in result.issues):
            result.status = "warn" if not config.CULTURE_STRICT else "fail"
        elif result.issues:
            result.status = "warn" if result.status == "pass" else result.status
        storyboard.fact_check = result
        if result.status in {"warn", "fail"}:
            storyboard.needs_review = True
        return result

    def _llm_check(self, storyboard: Storyboard,
                   knowledge: CultureKnowledge) -> list[dict]:
        from modules.script.storyboard_generator import parse_json_response
        from utils.api_client import APIClient

        facts = [
            {"id": f.id, "claim": f.claim_zh, "sources": f.source_ids}
            for f in knowledge.key_facts
        ]
        narrations = [
            {"shot_index": s.index, "lang": lang, "text": text}
            for s in storyboard.ordered_shots()
            for lang, text in (s.narration or {}).items() if text
        ]
        system = ("你是中国文化事实核查员。只根据给定事实列表判断旁白中的具体断言，"
                  "输出 JSON：{\"issues\":[{\"shot_index\":1,\"lang\":\"zh\","
                  "\"claim\":\"...\",\"supported\":false,\"fact_ids\":[],"
                  "\"reason\":\"...\"}]}。没有问题时 issues 为空数组。")
        user = (f"主题：{storyboard.theme}\n事实：{facts}\n"
                f"旁白：{narrations}\n请严格输出 JSON。")
        raw = APIClient().chat_json(system, user, temperature=0.1, max_tokens=2500)
        data = parse_json_response(raw or "") or {}
        issues = []
        for item in data.get("issues") or []:
            if item.get("supported") is False:
                issues.append({
                    "type": "llm_unsupported",
                    "shot_index": item.get("shot_index"),
                    "lang": item.get("lang"),
                    "claim": item.get("claim"),
                    "detail": item.get("reason", "LLM 判定无事实支撑"),
                    "fact_ids": item.get("fact_ids") or [],
                })
        return issues
