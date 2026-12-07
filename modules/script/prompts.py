"""
modules/script/prompts.py — 分镜生成 Prompt 与风格模板

原则：
  1. 只允许使用知识库提供的事实，禁止编造年代、人物、数字与典故。
  2. 输出严格 JSON，便于程序校验与修复。
  3. video_prompt 用英文描述可执行的镜头运动与画面，便于视频模型理解。
"""

from __future__ import annotations

import config
from core.models import CultureKnowledge, JobOptions

NEGATIVE_PROMPT_BASE = (
    "modern clothing, western fantasy armor, anime, manga, cartoon, "
    "Japanese kimono, Japanese torii gate, Korean hanbok, "
    "wrong dynasty clothing, left-lapel robe as formal wear, "
    "extra fingers, deformed hands, distorted face, duplicate limbs, "
    "text, subtitles, watermark, logo, signature, celebrity likeness, "
    "low resolution, blurry, jpeg artifacts, oversaturated, flicker"
)

SYSTEM_PROMPT = """你是一名资深的中国文化海外传播短视频导演、编剧与分镜师。

你的任务：根据给定的“策展文化知识”生成一个 9:16 竖屏、由多个动态镜头组成的短视频分镜脚本。

硬性规则：
1. 只输出一个 JSON 对象，不要输出 Markdown 代码块、解释或前后缀。
2. 只能使用用户提供的 key_facts 中的事实。禁止编造年代、人物、数字、典故、产地、奖项或来源。
3. 每个镜头必须是一个可独立生成的动态视频片段，画面中要有真实运动（人物动作、物体运动、镜头运动、光影变化、烟火/水汽/风等），不能是静态照片轮播。
4. 镜头之间要有叙事推进：开场建立场景 → 细节/工艺/人物 → 文化内涵 → 收束。避免每镜重复同一画面。
5. 所有镜头共享同一套 style_bible（时代、地域、色彩、光线、镜头语言、材质），保证视觉一致性。
6. 禁止出现文化禁忌与错误文化元素（见 forbidden_visuals）。不要把中国题材拍成日本、韩国或西方幻想风格。
7. 旁白要口语化、适合朗读，避免书面长句与堆砌形容词；每镜旁白长度应接近目标时长。
8. video_prompt 用英文撰写，包含：主体 + 动作 + 环境 + 景别 + 运镜 + 光线 + 风格；不要写“static image”“photo slideshow”“Ken Burns”。
9. transition 只能是 cut / fade / slide；duration_s 在 0.2~0.8 之间，且不超过相邻镜头时长的 1/4。
10. 输出必须覆盖用户要求的全部语言；narration 的键使用语言代码（如 zh/en/ja/ko/fr/es）。

JSON 结构：
{
  "style_bible": {
    "visual_style": "整体视觉风格（中英均可）",
    "palette": "主色与辅助色",
    "lighting": "光线方案",
    "lens": "镜头与焦段语言",
    "era": "时代/地域",
    "texture": "材质与质感",
    "negative_prompt": "英文负向提示词",
    "culture_constraints": ["文化约束1", "文化约束2"]
  },
  "shots": [
    {
      "index": 1,
      "duration_s": 5,
      "narration": {"zh": "中文旁白", "en": "English narration"},
      "visual_description": "中文画面描述",
      "video_prompt": "English cinematic prompt with subject, action, camera movement, lighting, style",
      "shot_size": "远景/全景/中景/近景/特写",
      "camera_move": "固定/缓慢推进/横移/跟拍/升降/环绕",
      "transition": {"type": "fade", "duration_s": 0.5},
      "bgm_sfx": "BGM/音效建议",
      "keyframe_prompt": "用于生成首帧的关键帧提示词（英文）",
      "reference_usage": "reference/keyframe/text 的建议",
      "fact_refs": ["使用的 fact id"],
      "scene_id": "scene_1",
      "continuity": "parallel 或 chain_prev"
    }
  ]
}"""


def narration_length_hint(lang: str, shot_seconds: float) -> int:
    rate = config.SPEECH_CHARS_PER_SECOND.get(lang, 10.0)
    # 留 15% 余量，避免 TTS 超出镜头时长
    return max(6, int(rate * shot_seconds * 0.85))


def build_user_prompt(theme: str, knowledge: CultureKnowledge,
                      options: JobOptions) -> str:
    facts_lines = []
    for fact in knowledge.key_facts:
        source_ids = ",".join(fact.source_ids)
        facts_lines.append(
            f"- [{fact.id}] (confidence={fact.confidence:.2f}; sources={source_ids}) {fact.claim_zh}"
        )
    if not facts_lines:
        facts_lines.append("- 无可用策展事实：只做通用美学表达，禁止具体历史断言。")

    source_lines = [
        f"- [{s.id}] {s.title} | {s.url} | license={s.license} | credibility={s.credibility}"
        for s in knowledge.sources
    ] or ["- 无"]

    term_lines = [
        f"- {t.term} ({t.pinyin}): {t.meaning}"
        for t in knowledge.terminology
    ] or ["- 无"]

    lang_lines = []
    for lang in options.languages:
        name = config.LANGUAGES.get(lang, lang)
        hint = narration_length_hint(lang, options.shot_seconds)
        lang_lines.append(f"- {lang} ({name})：每镜约 {hint} 个字符/字")

    return f"""主题：{theme}
策展主题：{knowledge.display_name}（topic_id={knowledge.topic_id}）
时代/地域：{knowledge.era} / {knowledge.region}
概述：{knowledge.summary}

可用事实（只能使用这些事实，fact_refs 必须引用对应 id）：
{chr(10).join(facts_lines)}

来源（仅用于事实核查，不要写进旁白）：
{chr(10).join(source_lines)}

术语（如使用，必须保持准确）：
{chr(10).join(term_lines)}

常见误区（必须避免）：
{chr(10).join("- " + m for m in knowledge.misconceptions) or "- 无"}

视觉母题（优先使用）：
{", ".join(knowledge.visual_motifs) or "无"}

禁止出现的视觉元素：
{", ".join(list(knowledge.forbidden_visuals) + knowledge.taboos) or "无"}

文化禁忌：
{chr(10).join("- " + t for t in knowledge.taboos) or "- 无"}

生成要求：
- 镜头数量：{options.shot_count}
- 单镜目标时长：{options.shot_seconds} 秒（允许 4~8 秒，旁白必须能在该时长内读完）
- 目标总时长：约 {options.target_total_s:.0f} 秒
- 画幅：{config.VIDEO_ASPECT_RATIO}，{config.OUTPUT_WIDTH}x{config.OUTPUT_HEIGHT}，{config.VIDEO_FPS}fps
- 语种与每镜旁白长度：
{chr(10).join(lang_lines)}
- 每个镜头都必须有真实运动与明确运镜，不能是静态图。
- 第一镜负责建立场景，最后一镜负责收束；相邻镜头避免重复构图。
- 转场优先使用 fade，节奏快的地方可用 cut。
- 若某镜没有可用事实支撑，就把该镜写成氛围/细节镜头，不要编造知识。
- style_bible.negative_prompt 必须包含文化禁忌与常见畸形描述。

只输出 JSON 对象。"""


REPAIR_PROMPT_TEMPLATE = """你上一次输出的 JSON 不合法或不符合要求。

校验错误：
{errors}

请严格修复并只输出完整 JSON 对象，不要输出解释或 Markdown。
必须保留原有叙事与事实引用，覆盖镜头数量 {shot_count}、语种 {languages}，
每个镜头都必须包含 index/duration_s/narration/visual_description/video_prompt/
shot_size/camera_move/transition/bgm_sfx/fact_refs。
原始输出（可能被截断）：
{raw}
"""


def build_repair_prompt(raw: str, errors: list[str], options: JobOptions,
                        knowledge: CultureKnowledge | None = None) -> str:
    prompt = REPAIR_PROMPT_TEMPLATE.format(
        errors="\n".join(f"- {e}" for e in errors) or "- JSON 解析失败",
        shot_count=options.shot_count,
        languages=",".join(options.languages),
        raw=(raw or "")[:12000],
    )
    if knowledge:
        facts = "\n".join(
            f"- [{f.id}] {f.claim_zh}" for f in knowledge.key_facts
        ) or "- 无策展事实"
        prompt += f"\n\n可用事实（fact_refs 只能引用这些 id）：\n{facts}"
    return prompt


FACT_CHECK_SYSTEM_PROMPT = """你是中国文化内容事实核查员。
给定一组“可支撑事实”和一段分镜旁白，逐条判断旁白中的可核查断言是否被事实支撑。
只输出 JSON：{"status":"pass|warn|fail","issues":[{"shot_index":1,"claim":"...","verdict":"supported|unsupported|uncertain","reason":"...","source_ids":["..."]}]}
不要输出解释或 Markdown。无法确认的断言标为 uncertain，不要臆断。"""


def build_fact_check_prompt(knowledge: CultureKnowledge, narration_blob: str) -> str:
    facts = "\n".join(
        f"- [{f.id}] {f.claim_zh} (sources={','.join(f.source_ids)})"
        for f in knowledge.key_facts
    ) or "- 无策展事实"
    return f"""可支撑事实：
{facts}

分镜旁白（按镜头）：
{narration_blob}

请核查旁白中的年代、人物、数字、产地、奖项、典故等可核查断言。"""
