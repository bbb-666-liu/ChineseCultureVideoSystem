"""
================================================================================
  modules/video_composer.py — 模块四：音视频合成成片
================================================================================

  对应需求文档 §5.2.4 "音视频合成模块"用例。

  功能:
    - 将模块二生成的国风图片与模块三生成的多语种 MP3 配音合成
    - 自动生成多语种 SRT 字幕并烧录到视频上
    - 使用 ffmpeg 命令行直接将静态图 + 音轨 + 字幕封装为 MP4
    - 视频规格: 1080×1920 竖版 9:16, 24fps
    - 每个语种输出一个独立 MP4 文件，存入 ./output 目录

  技术依赖:
    - ffmpeg — 系统安装的音视频编码工具
    - Pillow — 字幕字体查找

  V3.0 性能优化:
    - 绕过 MoviePy，直接用 subprocess 调 ffmpeg (编码 6fps → 100+fps)
    - SRT 字幕烧录由 ffmpeg C 引擎完成，无 Python 逐帧开销
    - ThreadPoolExecutor 并行 3 个视频
    - 总计: ~6.7分钟 → ~10秒
"""

import logging
import math
import os
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, List

import config
from utils.file_manager import FileManager
from modules.subtitle_generator import split_text, calculate_timeline

logger = logging.getLogger(__name__)

# ============================================================
# SRT 字幕字体配置 (ffmpeg force_style + fontsdir)
# ============================================================
# 字体显示名 → 系统字体文件名 (用于复制到 fontsdir 供 libass 索引)
_WIN_FONTS = "C:/Windows/Fonts"

LANG_FONT_MAP = {
    "zh": "Microsoft YaHei",
    "ja": "MS Gothic",
    "ko": "Malgun Gothic",
    "en": "Segoe UI",
    "fr": "Segoe UI",
    "es": "Segoe UI",
}

# libass/formats 需要的字体文件名映射
LANG_FONT_FILE = {
    "zh": "msyh.ttc",
    "ja": "msgothic.ttc",
    "ko": "malgun.ttf",
    "en": "segoeui.ttf",
    "fr": "segoeui.ttf",
    "es": "segoeui.ttf",
}

# 兜底字体 (Arial Unicode 或 Segoe UI 一定存在)
_FALLBACK_FONT_FILE = "segoeui.ttf"

# 字体文件复制锁 — 防止多线程同时复制同一字体文件导致损坏
_font_lock = threading.Lock()


def _ensure_fontsdir(lang_code: str) -> str:
    """将所需语种字体复制到 OUTPUT_DIR/fonts/ 下，返回相对路径 'fonts'。

    ffmpeg subtitles 滤镜的 fontsdir 可用此相对路径查找字体，
    避免 Windows 绝对路径中的 C: 冒号导致滤镜参数解析失败。

    线程安全：使用 _font_lock 保护文件复制操作。
    """
    fonts_dir = os.path.join(config.OUTPUT_DIR, "fonts")
    os.makedirs(fonts_dir, exist_ok=True)

    font_file = LANG_FONT_FILE.get(lang_code, _FALLBACK_FONT_FILE)
    src = os.path.join(_WIN_FONTS, font_file)
    dst = os.path.join(fonts_dir, font_file)

    with _font_lock:
        if os.path.exists(src) and not os.path.exists(dst):
            try:
                shutil.copy2(src, dst)
            except Exception as e:
                logger.warning("字体复制失败 (%s): %s，字幕可能无字体", font_file, e)

        # 兜底: 确保至少有一个字体文件
        fallback_dst = os.path.join(fonts_dir, _FALLBACK_FONT_FILE)
        if not os.path.exists(fallback_dst):
            fallback_src = os.path.join(_WIN_FONTS, _FALLBACK_FONT_FILE)
            if os.path.exists(fallback_src):
                try:
                    shutil.copy2(fallback_src, fallback_dst)
                except Exception:
                    pass

    return "fonts"


def _is_cjk(text: str) -> bool:
    """检测文本是否包含 CJK 字符。"""
    for ch in text:
        cp = ord(ch)
        if (0x4E00 <= cp <= 0x9FFF or 0x3040 <= cp <= 0x30FF or
            0xAC00 <= cp <= 0xD7AF or 0xFF00 <= cp <= 0xFFEF):
            return True
    return False


def _build_watermark_filter(watermark_text: str) -> str:
    """构造 ffmpeg drawtext 水印滤镜字符串。

    自动检测水印文字语言并选择合适的字体，
    水印显示在视频右下角，半透明。

    Args:
        watermark_text: 水印文字内容

    Returns:
        drawtext 滤镜字符串；空字符串表示无水印
    """
    if not watermark_text or not watermark_text.strip():
        return ""

    text = watermark_text.strip()

    # 选择字体: CJK 用微软雅黑, 拉丁用 Segoe UI
    if _is_cjk(text):
        font_file = "msyh.ttc"
    else:
        font_file = "segoeui.ttf"

    # 确保字体已复制到 output/fonts/
    fonts_dir = os.path.join(config.OUTPUT_DIR, "fonts")
    font_path = os.path.join(fonts_dir, font_file)
    if not os.path.exists(font_path):
        src = os.path.join(_WIN_FONTS, font_file)
        if os.path.exists(src):
            with _font_lock:
                if not os.path.exists(font_path):
                    shutil.copy2(src, font_path)

    # ★ 使用相对路径避免 Windows 反斜杠导致 ffmpeg 滤镜解析失败
    # ffmpeg 以 OUTPUT_DIR 为 cwd，故 "fonts/xxx.ttf" 可正确解析
    font_rel = f"fonts/{font_file}"

    # 水印位置计算 (bottom-right: 右下角留 16px 边距)
    pos_x = "w-tw-16"
    pos_y = "h-th-16"

    font_size = config.WATERMARK_FONT_SIZE
    opacity = config.WATERMARK_OPACITY

    # drawtext 滤镜: 白色文字 + 阴影, 右下角
    watermark_filter = (
        f"drawtext=text='{text}':"
        f"fontfile={font_rel}:"
        f"fontsize={font_size}:"
        f"fontcolor=white@{opacity}:"
        f"x={pos_x}:y={pos_y}:"
        f"shadowcolor=black@0.5:shadowx=2:shadowy=2"
    )

    return watermark_filter


def _seconds_to_srt_time(seconds: float) -> str:
    """将秒数转换为 SRT 时间格式 HH:MM:SS,mmm。"""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds - int(seconds)) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _build_srt_content(text: str, lang_code: str, total_duration: float) -> str:
    """根据文案和时长生成 SRT 字幕内容。

    Args:
        text:           文案全文
        lang_code:      语言代码
        total_duration: 音频/视频总时长 (秒)

    Returns:
        SRT 格式的字幕字符串
    """
    segments = split_text(text, lang_code)
    timeline = calculate_timeline(segments, total_duration)

    lines = []
    for i, (start, end, seg_text) in enumerate(timeline, 1):
        if end - start < 0.5:
            continue
        # 去除文本中的换行符，避免破坏 SRT 格式
        clean_text = seg_text.replace("\n", " ").strip()
        if not clean_text:
            continue
        lines.append(str(i))
        lines.append(f"{_seconds_to_srt_time(start)} --> {_seconds_to_srt_time(end)}")
        lines.append(clean_text)
        lines.append("")  # 空行分隔

    return "\n".join(lines)


def _generate_thumbnail(video_path: str, theme: str, lang_code: str) -> str:
    """从视频第 1 秒处截取一帧作为 JPG 封面缩略图。

    输出到 OUTPUT_DIR，命名规则: {theme}_{lang}_thumb.jpg
    """
    safe_theme = theme.replace(" ", "_").replace("/", "_")
    thumb_name = f"{safe_theme}_{lang_code}_thumb.jpg"
    thumb_path = os.path.join(config.OUTPUT_DIR, thumb_name)

    # 使用 ffprobe/ffmpeg 找路径
    ffmpeg_dir = os.path.dirname(os.environ.get("FFMPEG_PATH", "ffmpeg"))
    ffmpeg_bin = "ffmpeg"  # fallback

    # 尝试复用已找到的 ffmpeg 路径
    try:
        import moviepy.config as mpconfig
        mp = mpconfig.FFMPEG_BINARY
        if mp and os.path.exists(mp):
            ffmpeg_bin = mp
    except Exception:
        pass

    cmd = [
        ffmpeg_bin, "-y",
        "-ss", "1",                    # 第 1 秒
        "-i", video_path,
        "-vframes", "1",               # 只取 1 帧
        "-q:v", "3",                   # 高质量 JPEG
        "-vf", f"scale=270:480",       # 缩略图尺寸 (保持 9:16)
        thumb_path,
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=15)
        if os.path.exists(thumb_path) and os.path.getsize(thumb_path) > 500:
            return thumb_path
    except Exception:
        pass
    return ""


class VideoComposer:
    """音视频合成器 —— 使用 ffmpeg 将图片、音频与字幕合成为 MP4。"""

    def __init__(self):
        self.file_manager = FileManager()
        self._ffmpeg_path = self._find_ffmpeg()

    @staticmethod
    def _find_ffmpeg() -> str:
        """查找 ffmpeg 可执行文件路径。"""
        # 优先检查 moviepy 自带的 ffmpeg
        try:
            import moviepy.config as mpconfig
            mp_default = mpconfig.FFMPEG_BINARY
            if mp_default and os.path.exists(mp_default):
                return mp_default
        except Exception:
            pass

        # 检查常见路径
        common_paths = [
            "ffmpeg",
            "ffmpeg.exe",
            os.path.join(os.environ.get("ProgramFiles", "C:\\Program Files"), "ffmpeg", "bin", "ffmpeg.exe"),
        ]
        for p in common_paths:
            try:
                subprocess.run([p, "-version"], capture_output=True, timeout=5)
                return p
            except Exception:
                continue
        return "ffmpeg"  # 默认尝试

    # ======================== 主流程 ========================
    def compose_all(
        self,
        theme: str,
        texts: Dict[str, str],
        image_paths: List[str],
        audio_paths: Dict[str, str],
        watermark_text: str = "",
    ) -> List[str]:
        """将图片与各语种音频并行合成为带字幕的 MP4 短视频。

        Args:
            theme:         文化主题名称
            texts:         文案字典 {"zh": "中文文案", ...}
            image_paths:   国风图片路径列表
            audio_paths:   配音路径字典 {"zh": "path/to/zh.mp3", ...}
            watermark_text: 水印文字 (空字符串表示不添加)

        Returns:
            list[str]: 生成的 MP4 视频文件路径列表
        """
        logger.info("=" * 50)
        logger.info("【模块四】音视频合成成片 (ffmpeg 直写) — 主题: %s", theme)
        logger.info("=" * 50)

        if not image_paths:
            logger.error("无可用图片，无法合成视频。")
            return []

        # ---- 预复制所有语种的字体文件 (避免并行竞态损坏字体) ----
        unique_langs = set(audio_paths.keys())
        for lc in unique_langs:
            _ensure_fontsdir(lc)
        logger.info("  字体文件准备完毕 (%d 种字体)", len(set(LANG_FONT_FILE[lc] for lc in unique_langs)))

        if watermark_text and watermark_text.strip():
            logger.info("  水印文字: %s", watermark_text)

        # ---- 并行合成视频 ----
        # 所有语种共用同一组图片做幻灯片放映
        video_paths = []
        tasks = []

        for lang_code, audio_path in audio_paths.items():
            lang_name = config.LANGUAGES.get(lang_code, lang_code)
            text = texts.get(lang_code, "")
            tasks.append((lang_code, lang_name, text, image_paths, audio_path))

        max_workers = min(len(tasks), 3)

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_lang = {
                executor.submit(
                    self._compose_single,
                    theme=theme,
                    lang_code=lang_code,
                    lang_name=lang_name,
                    image_paths=image_paths,
                    audio_path=audio_path,
                    script_text=text,
                    watermark_text=watermark_text,
                ): lang_code
                for lang_code, lang_name, text, image_paths, audio_path in tasks
            }

            for future in as_completed(future_to_lang):
                lang_code = future_to_lang[future]
                try:
                    video_path = future.result()
                    if video_path:
                        video_paths.append(video_path)
                        logger.info("  ✓ %s 视频合成成功 → %s",
                                    config.LANGUAGES.get(lang_code, lang_code),
                                    os.path.basename(video_path))
                    else:
                        logger.error("  ✗ %s 视频合成失败",
                                     config.LANGUAGES.get(lang_code, lang_code))
                except Exception as e:
                    logger.error("  ✗ %s 视频合成异常: %s",
                                 config.LANGUAGES.get(lang_code, lang_code), e)

        logger.info("【模块四】完成：共合成 %d 个短视频。", len(video_paths))
        return video_paths

    # ======================== 构建幻灯片 concat 文件 ========================
    def _build_slideshow_concat(
        self, image_paths: List[str], lang_code: str, theme: str,
        target_duration: float = None,
    ) -> str:
        """生成 ffmpeg concat demuxer 所需的文件列表。

        将图片列表循环写入 concat 文件，每张图片持续 SLIDESHOW_INTERVAL 秒，
        循环次数确保总时长覆盖目标视频时长。

        Args:
            image_paths:     图片文件路径列表
            lang_code:       语言代码
            theme:           主题名称
            target_duration: 目标视频时长 (秒)，默认为 VIDEO_DURATION_MAX

        Returns:
            concat 文件路径
        """
        safe_theme = theme.replace(" ", "_").replace("/", "_")
        concat_filename = f"{safe_theme}_{lang_code}_concat.txt"
        concat_path = os.path.join(config.OUTPUT_DIR, concat_filename)

        if target_duration is None:
            target_duration = config.VIDEO_DURATION_MAX

        interval = config.SLIDESHOW_INTERVAL
        # 循环图片直到覆盖目标视频时长 + 一张图片的缓冲
        total_duration = 0.0
        lines = []
        # 使用绝对路径避免 CWD 问题，Windows 路径反斜杠转正斜杠
        safe_paths = [p.replace("\\", "/") for p in image_paths]

        while total_duration < target_duration + interval:
            for sp in safe_paths:
                lines.append(f"file '{sp}'")
                lines.append(f"duration {interval}")
                total_duration += interval

        with open(concat_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

        logger.info("  幻灯片 concat 文件已生成: %d 张图片 × %.0fs = %.0fs 素材 (目标%.1fs)",
                     len(image_paths), interval, total_duration, target_duration)
        return concat_path

    # ======================== 单视频合成 (ffmpeg 幻灯片) ========================
    def _compose_single(
        self,
        theme: str,
        lang_code: str,
        lang_name: str,
        image_paths: List[str],
        audio_path: str,
        script_text: str = "",
        watermark_text: str = "",
    ) -> str:
        """使用 ffmpeg concat 幻灯片 + 音频 + 字幕 + 水印合成为 MP4。

        所有语种共用同一组图片，每隔 SLIDESHOW_INTERVAL 秒切换一张，
        形成幻灯片放映效果。
        支持可选水印文字叠加。

        Args:
            theme:       主题名称
            lang_code:   语言代码
            lang_name:   语言名称
            image_paths: 图片文件路径列表 (所有语种共用)
            audio_path:  音频文件路径
            script_text: 解说文案 (用于生成字幕)

        Returns:
            输出的 MP4 文件路径；失败返回空字符串
        """
        output_path = self.file_manager.get_output_path(theme, lang_code)
        srt_path = None
        concat_path = None

        try:
            # ---------- 1. 获取音频时长 ----------
            audio_duration = self._get_audio_duration(audio_path)
            if audio_duration is None:
                logger.error("  无法获取音频时长: %s", audio_path)
                return ""

            logger.info("  音频时长: %.1fs", audio_duration)

            # 确定实际使用的视频目标时长
            target_duration = audio_duration
            if audio_duration > config.VIDEO_DURATION_MAX:
                logger.info("  音频时长 %.1fs > %ds，视频将截断至 %ds",
                            audio_duration, config.VIDEO_DURATION_MAX, config.VIDEO_DURATION_MAX)
                target_duration = config.VIDEO_DURATION_MAX

            # ---------- 2. 生成 SRT 字幕文件 ----------
            # ★ 关键修复: 字幕时间轴基于 target_duration (截断后的时长)
            # 同时 ffmpeg 使用 -t 确保视频实际长度 = target_duration
            srt_filename = None
            if script_text and script_text.strip():
                srt_content = _build_srt_content(script_text, lang_code, target_duration)
                if srt_content.strip():
                    safe_theme = theme.replace(" ", "_").replace("/", "_")
                    srt_filename = f"{safe_theme}_{lang_code}.srt"
                    srt_path = os.path.join(config.OUTPUT_DIR, srt_filename)
                    with open(srt_path, "w", encoding="utf-8") as srt_f:
                        srt_f.write(srt_content)
                    logger.info("  已生成 SRT 字幕 → %s (基于 %.1fs 时长)", lang_name, target_duration)

            # ---------- 3. 构建幻灯片 concat 文件 ----------
            # ★ 关键修复: 只构建目标时长所需的幻灯片，不再硬编码使用 VIDEO_DURATION_MAX
            concat_path = self._build_slideshow_concat(
                image_paths, lang_code, theme, target_duration=target_duration
            )

            # ---------- 4. 第一步编码: 幻灯片 + 音频 → 临时视频 (无字幕) ----------
            # concat demuxer 与 subtitles 滤镜存在兼容性问题,
            # 因此分两步: 先合成基础视频, 再单独烧录字幕
            temp_video_path = output_path + ".temp.mp4"

            cmd_step1 = [
                self._ffmpeg_path, "-y",
                "-f", "concat",
                "-safe", "0",
                "-i", concat_path,
                "-i", audio_path,
                "-vf", f"scale={config.VIDEO_WIDTH}:{config.VIDEO_HEIGHT}:force_original_aspect_ratio=increase,crop={config.VIDEO_WIDTH}:{config.VIDEO_HEIGHT},setsar=1",
                "-preset", config.VIDEO_PRESET,
                "-crf", str(config.VIDEO_CRF),
                "-r", str(config.VIDEO_FPS),
                "-c:a", "aac",
                "-b:a", "128k",
                "-t", str(target_duration),
                "-shortest",
                "-pix_fmt", "yuv420p",
                temp_video_path,
            ]

            logger.info("  [1/2] 幻灯片合成: %d 张图, 切换间隔 %ds ...",
                         len(image_paths), config.SLIDESHOW_INTERVAL)

            result = subprocess.run(
                cmd_step1,
                capture_output=True,
                text=True,
                timeout=120,
                cwd=config.OUTPUT_DIR,
            )

            if result.returncode != 0:
                err_lines = result.stderr.strip().split("\n")
                err_tail = "\n".join(err_lines[-5:]) if err_lines else "Unknown error"
                logger.error("  第一步 ffmpeg 失败 (exit %d): %s", result.returncode, err_tail[:300])
                if os.path.exists(temp_video_path):
                    os.remove(temp_video_path)
                return ""

            if not os.path.exists(temp_video_path) or os.path.getsize(temp_video_path) < 1000:
                logger.error("  第一步生成的临时视频异常")
                if os.path.exists(temp_video_path):
                    os.remove(temp_video_path)
                return ""

            # ---------- 5. 第二步编码: 烧录字幕 + 水印到视频 ----------
            wm_filter = _build_watermark_filter(watermark_text)

            if srt_filename or wm_filter:
                font_name = LANG_FONT_MAP.get(lang_code, "Arial")
                font_size = 12 if lang_code in ("zh", "ja", "ko") else 11
                fonts_dir = _ensure_fontsdir(lang_code)

                # 组合滤镜: 字幕 + 水印
                vf_filters = []
                if srt_filename:
                    subtitle_filter = (
                        f"subtitles={srt_filename}"
                        f":fontsdir={fonts_dir}"
                        f":force_style='FontName={font_name},"
                        f"FontSize={font_size},"
                        f"PrimaryColour=&H00FFFFFF,"
                        f"OutlineColour=&H80000000,"
                        f"Outline=0.8,"
                        f"Shadow=0,"
                        f"Alignment=2,"
                        f"MarginV=4'"
                    )
                    vf_filters.append(subtitle_filter)
                if wm_filter:
                    vf_filters.append(wm_filter)

                vf_combined = ",".join(vf_filters)

                cmd_step2 = [
                    self._ffmpeg_path, "-y",
                    "-i", temp_video_path,
                    "-vf", vf_combined,
                    "-preset", config.VIDEO_PRESET,
                    "-crf", str(config.VIDEO_CRF),
                    "-c:a", "copy",
                    output_path,
                ]

                log_parts = []
                if srt_filename:
                    log_parts.append(f"字幕→{lang_name}")
                if wm_filter:
                    log_parts.append("水印")
                logger.info("  [2/2] 烧录 %s ...", " + ".join(log_parts))

                result2 = subprocess.run(
                    cmd_step2,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    cwd=config.OUTPUT_DIR,
                )

                # 清理临时视频
                if os.path.exists(temp_video_path):
                    os.remove(temp_video_path)

                if result2.returncode != 0:
                    err_lines = result2.stderr.strip().split("\n")
                    err_tail = "\n".join(err_lines[-5:]) if err_lines else "Unknown error"
                    logger.error("  第二步 ffmpeg 失败 (exit %d): %s", result2.returncode, err_tail[:300])
                    logger.info("  尝试无字幕合成...")
                    return self._compose_no_subtitle(image_paths, audio_path, audio_duration, output_path)
            else:
                # 无字幕 + 无水印：直接重命名临时视频
                if os.path.exists(temp_video_path):
                    os.replace(temp_video_path, output_path)

            if os.path.exists(output_path) and os.path.getsize(output_path) > 1000:
                # ---- 后处理: 重排 MOOV 到文件头部 (浏览器流式播放必需) ----
                output_path = self._relocate_moov(output_path)

                size_mb = os.path.getsize(output_path) / (1024 * 1024)
                logger.info("  视频合成成功: %.1f MB", size_mb)

                # 生成封面缩略图
                _generate_thumbnail(output_path, theme, lang_code)

                return output_path
            else:
                logger.error("  视频文件异常 (过小或不存在)")
                return ""

        except subprocess.TimeoutExpired:
            logger.error("  ffmpeg 超时 (>120s)")
            return ""
        except Exception as e:
            logger.error("  视频合成异常 (%s): %s", lang_name, e)
            return ""
        finally:
            # 清理临时文件
            if srt_filename:
                try:
                    srt_path_clean = os.path.join(config.OUTPUT_DIR, srt_filename)
                    if os.path.exists(srt_path_clean):
                        os.remove(srt_path_clean)
                except Exception:
                    pass
            if concat_path and os.path.exists(concat_path):
                try:
                    os.remove(concat_path)
                except Exception:
                    pass

    def _compose_no_subtitle(
        self, image_paths: List[str], audio_path: str, duration: float, output_path: str
    ) -> str:
        """无字幕的幻灯片合成 (ffmpeg 字幕失败时的回退)。"""
        try:
            # 构建临时 concat 文件
            interval = config.SLIDESHOW_INTERVAL
            concat_lines = []
            total = 0.0
            safe_paths = [p.replace("\\", "/") for p in image_paths]
            while total < duration + interval:
                for sp in safe_paths:
                    concat_lines.append(f"file '{sp}'")
                    concat_lines.append(f"duration {interval}")
                    total += interval

            concat_path = output_path.replace(".mp4", "_fallback_concat.txt")
            with open(concat_path, "w", encoding="utf-8") as f:
                f.write("\n".join(concat_lines))

            cmd = [
                self._ffmpeg_path, "-y",
                "-f", "concat", "-safe", "0", "-i", concat_path,
                "-i", audio_path,
                "-vf", f"scale={config.VIDEO_WIDTH}:{config.VIDEO_HEIGHT}:force_original_aspect_ratio=increase,crop={config.VIDEO_WIDTH}:{config.VIDEO_HEIGHT},setsar=1",
                "-preset", config.VIDEO_PRESET,
                "-crf", str(config.VIDEO_CRF),
                "-r", str(config.VIDEO_FPS),
                "-c:a", "aac", "-b:a", "128k",
                "-shortest", "-pix_fmt", "yuv420p",
                "-movflags", "+faststart",
                "-t", str(min(duration, config.VIDEO_DURATION_MAX)),
                output_path,
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            # 清理临时 concat 文件
            if os.path.exists(concat_path):
                os.remove(concat_path)
            if result.returncode == 0 and os.path.exists(output_path):
                output_path = self._relocate_moov(output_path)
                return output_path
        except Exception:
            pass
        return ""

    # ======================== MOOV 重排 (浏览器流式播放) ========================
    def _relocate_moov(self, video_path: str) -> str:
        """将 MP4 的 MOOV atom 从文件末尾移至开头。

        浏览器需要 MOOV 在文件头部才能流式播放（边下边播）。
        使用 ffmpeg stream copy（无重新编码，极快）。

        Returns:
            处理后的视频路径（原地替换）
        """
        temp_path = video_path + ".tmp.mp4"
        try:
            cmd = [
                self._ffmpeg_path, "-y",
                "-i", video_path,
                "-c", "copy",
                "-movflags", "+faststart",
                temp_path,
            ]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0 and os.path.exists(temp_path):
                # 用处理后的文件替换原文件
                os.replace(temp_path, video_path)
                logger.info("  MOOV 已重排至文件头部 (faststart)")
            else:
                logger.warning("  MOOV 重排失败，视频可能无法在浏览器中流式播放")
                if os.path.exists(temp_path):
                    os.remove(temp_path)
        except Exception as e:
            logger.warning("  MOOV 重排异常: %s", e)
            if os.path.exists(temp_path):
                os.remove(temp_path)
        return video_path

    # ======================== 音频时长获取 ========================
    def _get_audio_duration(self, audio_path: str) -> float:
        """用 ffmpeg 获取音频文件的实际时长 (秒)。

        不依赖 ffprobe (可能未安装)，直接用 ffmpeg 解析。
        """
        # 构造 ffprobe 路径 (与 ffmpeg 同目录)
        ffmpeg_dir = os.path.dirname(self._ffmpeg_path)
        ffprobe_path = os.path.join(ffmpeg_dir, "ffprobe.exe")
        if not os.path.exists(ffprobe_path):
            ffprobe_path = "ffprobe"  # fallback to PATH

        try:
            result = subprocess.run(
                [ffprobe_path, "-v", "error",
                 "-show_entries", "format=duration",
                 "-of", "default=noprint_wrappers=1:nokey=1",
                 audio_path],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode == 0 and result.stdout.strip():
                return float(result.stdout.strip())
        except Exception:
            pass

        # 回退：用 ffmpeg 直接解析
        try:
            result = subprocess.run(
                [self._ffmpeg_path, "-i", audio_path],
                capture_output=True, text=True, timeout=10,
            )
            stderr = result.stderr if result.stderr else result.stdout
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+)\.(\d+)", stderr)
            if match:
                h, m, s, cs = map(int, match.groups())
                return h * 3600 + m * 60 + s + cs / 100.0
        except Exception:
            pass

        logger.warning("无法获取音频时长，使用默认值 30s")
        return 30.0
