"""Phase 1: 文化知识库、分镜校验、JSON 修复与模板兜底。"""

from __future__ import annotations

import json

from core.models import JobOptions
from modules.culture.knowledge_base import CultureKnowledgeBase
from modules.script.storyboard_generator import StoryboardGenerator, parse_json_response
from modules.script.validators import normalize_storyboard


class FakeAPI:
    def __init__(self, payload: str):
        self.payload = payload
        self.calls = []

    def chat_json(self, system_prompt, user_prompt, **kwargs):
        self.calls.append(user_prompt)
        return self.payload


def _valid_payload(theme="中国茶文化", shots=6):
    facts = ["tea_f1", "tea_f2", "tea_f3", "tea_f4", "tea_f5", "tea_f2"]
    return {
        "style_bible": {
            "visual_style": "cinematic ink-wash documentary",
            "palette": "青绿与米白",
            "lighting": "柔和侧光",
            "lens": "50mm",
            "era": "中国传统语境",
            "texture": "真实材质",
            "negative_prompt": "modern clothing, anime",
            "culture_constraints": ["不要出现日本茶道元素"],
        },
        "shots": [
            {
                "index": i + 1,
                "duration_s": 5,
                "narration": {"zh": f"第{i + 1}镜中文旁白", "en": f"Shot {i + 1} English narration"},
                "visual_description": f"第{i + 1}镜画面",
                "video_prompt": (
                    f"Cinematic shot {i + 1} of a Chinese tea ceremony, steam rising, "
                    "camera slowly pushes in, natural window light, 9:16 vertical"
                ),
                "shot_size": "中景",
                "camera_move": "缓慢推进",
                "transition": {"type": "fade", "duration_s": 0.5},
                "bgm_sfx": "古琴与流水",
                "keyframe_prompt": "Chinese tea ceremony, first frame",
                "reference_usage": "text",
                "fact_refs": [facts[i]],
                "scene_id": f"scene_{(i // 3) + 1}",
                "continuity": "parallel",
            }
            for i in range(shots)
        ],
    }


def test_knowledge_base_matches_aliases():
    kb = CultureKnowledgeBase()
    tea = kb.retrieve("茶道")
    assert tea.matched is True
    assert tea.topic_id == "tea"
    assert len(tea.key_facts) >= 4
    assert any(s.id == "tea_s1" for s in tea.sources)


def test_knowledge_base_generic_fallback():
    kb = CultureKnowledgeBase()
    unknown = kb.retrieve("量子纠缠")
    assert unknown.matched is False
    assert unknown.needs_review is True
    assert unknown.topic_id == "generic"
    assert unknown.forbidden_visuals


def test_parse_json_response_handles_code_fences():
    payload = _valid_payload()
    raw = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    parsed = parse_json_response(raw)
    assert parsed is not None and len(parsed["shots"]) == 6


def test_storyboard_valid_payload_has_no_errors():
    kb = CultureKnowledgeBase()
    knowledge = kb.retrieve("中国茶文化")
    options = JobOptions(languages=["zh", "en"], shot_count=6)
    storyboard, errors = normalize_storyboard(
        _valid_payload(), options, knowledge, "jtest", "中国茶文化"
    )
    assert errors == []
    assert len(storyboard.shots) == 6
    assert storyboard.shots[0].transition.type == "cut"
    assert "modern clothing" in storyboard.style_bible.negative_prompt.lower()
    assert 20 <= sum(s.duration_s for s in storyboard.shots) <= 40


def test_storyboard_rejects_static_prompt():
    kb = CultureKnowledgeBase()
    knowledge = kb.retrieve("中国茶文化")
    options = JobOptions(languages=["zh"], shot_count=6)
    payload = _valid_payload()
    payload["shots"][0]["video_prompt"] = "static image of tea, photo slideshow"
    _, errors = normalize_storyboard(payload, options, knowledge, "jtest", "中国茶文化")
    assert any("静态画面" in e for e in errors)


def test_storyboard_rejects_unknown_fact_refs():
    kb = CultureKnowledgeBase()
    knowledge = kb.retrieve("中国茶文化")
    options = JobOptions(languages=["zh"], shot_count=6)
    payload = _valid_payload()
    payload["shots"][0]["fact_refs"] = ["made_up_fact"]
    _, errors = normalize_storyboard(payload, options, knowledge, "jtest", "中国茶文化")
    assert any("不存在的 fact id" in e for e in errors)


def test_generator_uses_llm_payload():
    kb = CultureKnowledgeBase()
    api = FakeAPI(json.dumps(_valid_payload(), ensure_ascii=False))
    generator = StoryboardGenerator(api_client=api, knowledge_base=kb)
    options = JobOptions(languages=["zh", "en"], shot_count=6)
    storyboard = generator.generate("中国茶文化", options, "jtest")
    assert len(storyboard.shots) == 6
    assert storyboard.needs_review is False
    assert api.calls


def test_generator_falls_back_on_invalid_json():
    kb = CultureKnowledgeBase()
    api = FakeAPI("not json at all")
    generator = StoryboardGenerator(api_client=api, knowledge_base=kb)
    options = JobOptions(languages=["zh", "en"], shot_count=4)
    storyboard = generator.generate("中国茶文化", options, "jtest")
    assert len(storyboard.shots) == 4
    assert storyboard.needs_review is True
    assert all(s.video_prompt for s in storyboard.shots)
