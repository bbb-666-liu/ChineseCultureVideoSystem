"""
================================================================================
  modules/subtitle_generator.py — 字幕生成模块
================================================================================

  功能:
    - 将解说文案按句子拆分为字幕片段
    - 根据音频时长计算每条字幕的出现时间轴
    - 使用 Pillow 渲染字幕图像 (支持 CJK 多语种)
    - 返回 MoviePy 可用的 ImageClip 列表

  字幕样式:
    - 半透明深色背景条 (底部居中)
    - 白色文字 + 淡金描边
    - 自适应字体大小
"""

import logging
import re
import os
from typing import List, Tuple
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

import config

logger = logging.getLogger(__name__)

# ============================================================
# 各语种字体配置
# ============================================================
# Windows 系统自带字体路径
_FONT_DIR = "C:/Windows/Fonts"

LANG_FONTS = {
    "zh": os.path.join(_FONT_DIR, "msyh.ttc"),       # 微软雅黑
    "ja": os.path.join(_FONT_DIR, "msgothic.ttc"),    # MS Gothic
    "ko": os.path.join(_FONT_DIR, "malgun.ttf"),      # Malgun Gothic
    "en": os.path.join(_FONT_DIR, "segoeui.ttf"),     # Segoe UI
    "fr": os.path.join(_FONT_DIR, "segoeui.ttf"),
    "es": os.path.join(_FONT_DIR, "segoeui.ttf"),
}

# 回退字体列表
_FALLBACK_FONTS = [
    os.path.join(_FONT_DIR, "msyh.ttc"),
    os.path.join(_FONT_DIR, "simsun.ttc"),
    os.path.join(_FONT_DIR, "arial.ttf"),
]


def _find_font(lang_code: str, font_size: int) -> ImageFont.FreeTypeFont:
    """为指定语言查找合适的字体，失败则回退到默认字体。"""
    # 尝试语言对应字体
    font_path = LANG_FONTS.get(lang_code)
    if font_path and os.path.exists(font_path):
        try:
            return ImageFont.truetype(font_path, font_size)
        except Exception:
            pass

    # 尝试回退字体
    for fp in _FALLBACK_FONTS:
        if os.path.exists(fp):
            try:
                return ImageFont.truetype(fp, font_size)
            except Exception:
                continue

    # 最终用 PIL 默认字体
    return ImageFont.load_default()


# ============================================================
# 文案拆分
# ============================================================
def split_text(text: str, lang_code: str) -> List[str]:
    """将长文本拆分为适合字幕显示的多段短句。

    每段控制在 1~2 行 (CJK: ~25字/行, Latin: ~50字符/行)。

    Args:
        text:     原始文案全文
        lang_code: 语言代码

    Returns:
        字幕片段列表
    """
    if not text or not text.strip():
        return [""]

    # CJK 语言：按句号、问号、感叹号等拆分
    if lang_code in ("zh", "ja", "ko"):
        # 先按标点拆分
        sentences = re.split(r'(?<=[。！？!?\n])', text)
        sentences = [s.strip() for s in sentences if s.strip()]
    else:
        # 拉丁语系：按句子标点拆分
        sentences = re.split(r'(?<=[.!?\n])\s+', text)
        sentences = [s.strip() for s in sentences if s.strip()]

    # 如果拆分后为空，返回原文
    if not sentences:
        return [text.strip()]

    # 合并过短的句子，拆分过长的句子 (确保每段 1~2 行内显示)
    segments = []
    buffer = ""
    max_chars = 36 if lang_code in ("zh", "ja", "ko") else 70

    for sent in sentences:
        combined = (buffer + sent).strip()
        if len(combined) <= max_chars:
            buffer = combined
        else:
            if buffer:
                segments.append(buffer)
                buffer = sent
            else:
                # 单句太长，强制切分
                if len(sent) <= max_chars:
                    segments.append(sent)
                else:
                    # 按逗号进一步切分
                    sub_parts = re.split(r'(?<=[，,、])', sent)
                    sub_buf = ""
                    for part in sub_parts:
                        if len(sub_buf + part) <= max_chars:
                            sub_buf += part
                        else:
                            if sub_buf:
                                segments.append(sub_buf.strip())
                            sub_buf = part
                    if sub_buf:
                        segments.append(sub_buf.strip())

    if buffer:
        segments.append(buffer.strip())

    # 确保没有空段
    segments = [s for s in segments if s.strip()]
    if not segments:
        segments = [text.strip()]

    return segments


# ============================================================
# 时间轴计算
# ============================================================
def calculate_timeline(
    segments: List[str],
    total_duration: float,
    fade_ms: int = 150,
) -> List[Tuple[float, float, str]]:
    """为每段字幕自适应分配时间区间。

    根据文案总字符数和视频时长动态计算阅读速度，
    每个语种的字幕滚动速度与当前视频长度自动匹配。

    Args:
        segments:       字幕文本片段列表
        total_duration: 音频总时长 (秒)
        fade_ms:        字幕间过渡间隔 (毫秒)

    Returns:
        [(start_time, end_time, text), ...] 时间轴列表
    """
    if not segments:
        return []

    n = len(segments)
    # 紧凑边距，最大化字幕显示时间
    margin_start = 0.15
    margin_end = 0.2
    usable = total_duration - margin_start - margin_end
    if usable <= 0:
        usable = total_duration

    fade_sec = fade_ms / 1000.0

    # 按字符数比例分配时长
    char_counts = [max(len(s), 1) for s in segments]
    total_chars = sum(char_counts)

    # 自适应阅读速度: 每秒应显示多少字符
    reading_speed = total_chars / usable if usable > 0 else total_chars / total_duration

    timeline = []
    current = margin_start

    for i, (seg, cc) in enumerate(zip(segments, char_counts)):
        # 按字符比例 + 阅读速度 计算本段时长
        ideal_duration = cc / reading_speed if reading_speed > 0 else 1.5
        # 限制范围: 最少 0.8s, 最多 5s
        seg_duration = max(0.8, min(5.0, ideal_duration))

        # 确保不超出视频末尾
        if i == n - 1:
            end = total_duration - margin_end
        else:
            end = min(current + seg_duration, total_duration - margin_end)

        # 如果剩余时间不够，压缩当前段
        remaining = total_duration - margin_end - current
        if remaining < 0.5:
            break

        timeline.append((current, end, seg))
        current = end + fade_sec * 0.5

    return timeline


# ============================================================
# 字幕图像渲染 (Pillow)
# ============================================================
def render_subtitle_image(
    text: str,
    lang_code: str,
    video_width: int = config.VIDEO_WIDTH,
) -> bytes:
    """使用 Pillow 渲染单条字幕为带背景的 PNG 图像。

    样式: 半透明深色背景 + 白色文字 + 淡金描边

    Args:
        text:        字幕文本
        lang_code:   语言代码
        video_width: 视频宽度 (1080)

    Returns:
        PNG 格式图片的二进制数据
    """
    font_size = 46 if lang_code in ("zh", "ja", "ko") else 38
    padding_x = 40
    padding_y = 24
    max_text_width = video_width - 120  # 左右各留 60px 边距

    font = _find_font(lang_code, font_size)
    draw_test = ImageDraw.Draw(Image.new("RGBA", (1, 1)))

    # ---- 文本自动换行 ----
    lines = _wrap_text(text, font, draw_test, max_text_width)

    # ---- 计算尺寸 ----
    line_heights = []
    total_height = padding_y * 2
    for line in lines:
        bbox = draw_test.textbbox((0, 0), line, font=font)
        lh = bbox[3] - bbox[1] + 8  # 行间距
        line_heights.append(lh)
        total_height += lh

    img_width = video_width
    img_height = total_height + 20  # 底部额外留白

    # ---- 绘制背景 ----
    img = Image.new("RGBA", (img_width, img_height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 半透明深色背景 (渐变: 上方透明 → 下方不透明)
    for y in range(img_height):
        alpha = int(min(200, (y / (img_height * 0.6)) * 200))
        draw.line([(0, y), (img_width, y)], fill=(10, 8, 6, alpha))

    # 底部加一条金色细线
    draw.line([(60, img_height - 3), (img_width - 60, img_height - 3)],
              fill=(201, 169, 110, 180), width=2)

    # ---- 绘制文字 (带描边效果) ----
    y_offset = padding_y
    for i, (line, lh) in enumerate(zip(lines, line_heights)):
        bbox = draw.textbbox((0, 0), line, font=font)
        text_w = bbox[2] - bbox[0]
        x = (img_width - text_w) // 2

        # 阴影/描边
        for dx, dy in [(-1, -1), (1, -1), (-1, 1), (1, 1)]:
            draw.text((x + dx, y_offset + dy), line, font=font, fill=(0, 0, 0, 180))

        # 主文字 (白色)
        draw.text((x, y_offset), line, font=font, fill=(255, 255, 255, 255))

        y_offset += lh

    # ---- 导出 PNG bytes ----
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _wrap_text(
    text: str,
    font: ImageFont.FreeTypeFont,
    draw: ImageDraw.Draw,
    max_width: int,
) -> List[str]:
    """将文本按最大宽度自动换行。

    CJK 语言按字符换行，Latin 语言按单词换行。
    """
    # 检测是否 CJK
    is_cjk = any('一' <= c <= '鿿' or '぀' <= c <= 'ヿ' or
                 '가' <= c <= '힯' for c in text)

    if is_cjk:
        # 逐字符换行
        lines = []
        current = ""
        for ch in text:
            trial = current + ch
            bbox = draw.textbbox((0, 0), trial, font=font)
            if bbox[2] - bbox[0] > max_width and current:
                lines.append(current)
                current = ch
            else:
                current = trial
        if current:
            lines.append(current)
        return lines
    else:
        # 按单词换行
        words = text.split()
        lines = []
        current = ""
        for word in words:
            trial = (current + " " + word).strip() if current else word
            bbox = draw.textbbox((0, 0), trial, font=font)
            if bbox[2] - bbox[0] > max_width and current:
                lines.append(current)
                current = word
            else:
                current = trial
        if current:
            lines.append(current)
        return lines
