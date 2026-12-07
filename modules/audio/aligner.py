"""
modules/audio/aligner.py — 字幕切分与 SRT/ASS 输出

优先使用 edge-tts 词级边界；gTTS/静音兜底时按字符比例分配。
每个镜头一个时间窗口，字幕不越过下一镜头的开始时间。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Iterable

import config
from core.models import AudioAsset, SubtitleCue, TimelineVideoEntry
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)

_CJK = re.compile(r"[一-鿿]")
_SENTENCE_END = "。！？!?；;"
_PUNCT = "，,、.。！？!?；;：: "


def _is_cjk(text: str) -> bool:
    return bool(_CJK.search(text or ""))


def max_chars(lang: str, text: str = "") -> int:
    return (config.SUBTITLE_MAX_CHARS_CJK if (_is_cjk(text) or lang in {"zh", "ja", "ko"})
            else config.SUBTITLE_MAX_CHARS_LATIN)


def split_text(text: str, limit: int | None = None) -> list[str]:
    """按标点与长度切分字幕文本。"""
    text = (text or "").strip()
    if not text:
        return []
    limit = limit or max_chars("zh", text)
    pieces: list[str] = []
    current = ""
    for ch in text:
        current += ch
        if ch in _PUNCT and len(current) >= max(4, limit // 3):
            pieces.append(current.strip())
            current = ""
        elif len(current) >= limit:
            # 优先在最后一个标点处断开
            idx = max(current.rfind(p) for p in _PUNCT)
            if idx >= max(2, limit // 2):
                pieces.append(current[:idx + 1].strip())
                current = current[idx + 1:]
            else:
                pieces.append(current.strip())
                current = ""
    if current.strip():
        pieces.append(current.strip())
    return [p for p in pieces if p]


def _cues_from_boundaries(asset: AudioAsset, shot_start: float, shot_end: float,
                          lang: str) -> list[SubtitleCue]:
    boundaries = [b for b in asset.word_boundaries if b.get("end_ms", 0) > b.get("start_ms", 0)]
    if not boundaries:
        return []
    cues: list[SubtitleCue] = []
    limit = max_chars(lang)
    current_text = ""
    current_start = 0.0
    current_end = 0.0

    def flush() -> None:
        nonlocal current_text, current_start, current_end
        text = current_text.strip()
        if text and current_end > current_start:
            start = max(shot_start, current_start)
            end = min(shot_end, current_end)
            if end - start < config.SUBTITLE_MIN_DURATION_S:
                end = min(shot_end, start + config.SUBTITLE_MIN_DURATION_S)
            if end > start:
                cues.append(SubtitleCue(start_s=round(start, 3), end_s=round(end, 3),
                                        text=text, lang=lang, shot_index=asset.shot_index))
        current_text, current_start, current_end = "", 0.0, 0.0

    for b in boundaries:
        word = str(b.get("text", "")).strip()
        if not word:
            continue
        start = shot_start + float(b.get("start_ms", 0)) / 1000.0
        end = shot_start + float(b.get("end_ms", 0)) / 1000.0
        if start >= shot_end:
            break
        if current_text and (
            len(current_text) + len(word) > limit
            or (current_start and start - current_start > 5.0)
            or (current_text and current_text[-1] in _SENTENCE_END)
        ):
            flush()
        if not current_text:
            current_start = start
        current_text += word
        current_end = max(current_end, end)
    flush()
    return cues


def _cues_from_text(asset: AudioAsset, text: str, shot_start: float,
                    shot_end: float, lang: str) -> list[SubtitleCue]:
    chunks = split_text(text, max_chars(lang, text))
    if not chunks:
        return []
    total_chars = sum(max(1, len(c)) for c in chunks)
    audio_duration = max(0.5, min(asset.duration_s or (shot_end - shot_start),
                                    shot_end - shot_start))
    cursor = shot_start
    cues: list[SubtitleCue] = []
    for chunk in chunks:
        share = audio_duration * max(1, len(chunk)) / total_chars
        start = cursor
        end = min(shot_end, cursor + max(config.SUBTITLE_MIN_DURATION_S, share))
        if end <= start:
            break
        cues.append(SubtitleCue(start_s=round(start, 3), end_s=round(end, 3),
                                text=chunk, lang=lang, shot_index=asset.shot_index))
        cursor = end
        if cursor >= shot_end:
            break
    return cues


def build_cues(audio_by_shot: dict[int, AudioAsset],
               video_entries: list[TimelineVideoEntry],
               lang: str) -> list[SubtitleCue]:
    entries = {e.shot_index: e for e in video_entries}
    ordered = sorted(video_entries, key=lambda e: e.start_s)
    next_start = {
        e.shot_index: (ordered[i + 1].start_s if i + 1 < len(ordered) else None)
        for i, e in enumerate(ordered)
    }

    all_cues: list[SubtitleCue] = []
    for entry in ordered:
        asset = audio_by_shot.get(entry.shot_index)
        if not asset:
            continue
        shot_start = entry.start_s
        shot_end = entry.start_s + entry.duration_s
        if next_start.get(entry.shot_index) is not None:
            shot_end = min(shot_end, next_start[entry.shot_index])

        # 获取该镜旁白原文：AudioAsset 不存文本，用 cue 文本从边界拼接；无边界时由调用方
        # 通过 text_by_shot 注入。这里优先用词级边界。
        cues = _cues_from_boundaries(asset, shot_start, shot_end, lang)
        if not cues and getattr(asset, "text", ""):
            cues = _cues_from_text(asset, asset.text, shot_start, shot_end, lang)
        all_cues.extend(cues)
    return all_cues


def build_cues_with_text(audio_by_shot: dict[int, AudioAsset],
                         text_by_shot: dict[int, str],
                         video_entries: list[TimelineVideoEntry],
                         lang: str) -> list[SubtitleCue]:
    """与 build_cues 相同，但显式提供每镜旁白文本，便于无词级边界时切分。"""
    entries = {e.shot_index: e for e in video_entries}
    ordered = sorted(video_entries, key=lambda e: e.start_s)
    next_start = {
        e.shot_index: (ordered[i + 1].start_s if i + 1 < len(ordered) else None)
        for i, e in enumerate(ordered)
    }

    all_cues: list[SubtitleCue] = []
    for entry in ordered:
        asset = audio_by_shot.get(entry.shot_index)
        if not asset:
            continue
        shot_start = entry.start_s
        shot_end = entry.start_s + entry.duration_s
        if next_start.get(entry.shot_index) is not None:
            shot_end = min(shot_end, next_start[entry.shot_index])
        text = text_by_shot.get(entry.shot_index, "")
        cues = _cues_from_boundaries(asset, shot_start, shot_end, lang)
        if not cues and text:
            cues = _cues_from_text(asset, text, shot_start, shot_end, lang)
        all_cues.extend(cues)
    return [c for c in all_cues if c.end_s > c.start_s]


# ---------------------------------------------------------------------------
# 文件输出
# ---------------------------------------------------------------------------

def _srt_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    ms = int(round(seconds * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    cs = int(round(seconds * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def write_srt(cues: Iterable[SubtitleCue], path: str) -> str:
    lines = []
    for i, cue in enumerate(cues, start=1):
        lines.extend([
            str(i),
            f"{_srt_time(cue.start_s)} --> {_srt_time(cue.end_s)}",
            cue.text,
            "",
        ])
    FileManager.atomic_write_text(path, "\n".join(lines))
    return path


def resolve_font() -> tuple[str, str]:
    """返回 (字体族名, 字体文件路径或空)。"""
    for path in config.SUBTITLE_FONT_CANDIDATES:
        if not os.path.isfile(path):
            continue
        name = os.path.basename(path).lower()
        if "notosanssc" in name:
            return "Noto Sans SC", path
        if name.startswith("msyh"):
            return "Microsoft YaHei", path
        if name.startswith("simhei"):
            return "SimHei", path
        return "Arial", path
    return "Arial", ""


def write_ass(cues: Iterable[SubtitleCue], path: str, lang: str = "zh",
              width: int = 1080, height: int = 1920) -> str:
    font_name, _ = resolve_font()
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,{font_name},54,&H00FFFFFF,&H000000FF,&H00000000,&H80000000,0,0,0,0,100,100,0,0,1,3,1,2,60,60,120,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    body = []
    for cue in cues:
        text = (cue.text or "").replace("\\", "\\\\").replace("{", "｛").replace("}", "｝")
        text = text.replace("\r", "").replace("\n", "\\N")
        body.append(
            f"Dialogue: 0,{_ass_time(cue.start_s)},{_ass_time(cue.end_s)},"
            f"Default,,0,0,0,,{text}"
        )
    FileManager.atomic_write_text(path, header + "\n".join(body) + "\n")
    return path
