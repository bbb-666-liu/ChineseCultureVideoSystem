"""
modules/editing/composer.py — ffmpeg 三遍合成

Pass 0: 每个镜头归一化（分辨率/帧率/SAR/裁剪/补齐/裁剪到 slot）
Pass 1: 无声视频轨拼接（cut 用 concat，fade/slide 用 xfade）
Pass 2: 配音 + BGM ducking + 响度归一 + ASS 字幕 + faststart

Windows 安全：
  - 参数列表，绝不 shell=True；
  - 滤镜图写文件，`-filter_complex_script`；
  - Pass 1/2 的输入与滤镜路径使用相对文件名，cwd=render/。
"""

from __future__ import annotations

import logging
import os
import shutil

import config
from core.errors import MediaError
from core.models import Storyboard, Timeline
from modules.audio.aligner import resolve_font
from modules.editing.ffmpeg_utils import run_ffmpeg, stream_summary, write_filter_script
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)

_XFADE_MAP = {"fade": "fade", "slide": "slideleft", "cut": "fade"}


def _safe_filter_name(value: str) -> str:
    return "".join(c if c.isalnum() or c in "._-" else "_" for c in value)


class FFmpegComposer:
    def __init__(self, width: int | None = None, height: int | None = None):
        if config.OUTPUT_MODE == "native720":
            self.width, self.height = 720, 1280
        else:
            self.width = width or config.OUTPUT_WIDTH
            self.height = height or config.OUTPUT_HEIGHT

    # ---------------- 对外入口 ----------------
    def compose(self, timeline: Timeline, storyboard: Storyboard,
                output_path: str) -> str:
        job_id = timeline.metadata.get("job_id") or storyboard.job_id
        job_dir = FileManager.job_dir(job_id)
        render_dir = os.path.join(job_dir, "render")
        os.makedirs(render_dir, exist_ok=True)

        if not timeline.video_track:
            raise MediaError("时间线没有视频片段")

        normalized = self._pass0_normalize(timeline, render_dir)
        pass1, video_duration = self._pass1_concat(timeline, normalized, render_dir)
        # 以实际拼接时长为准，避免帧级转场误差导致音轨比画面长。
        timeline.total_duration_s = video_duration
        self._prepare_fonts(render_dir)
        ass_path = self._prepare_ass(timeline, job_dir, render_dir)

        final_local = os.path.join(render_dir, f"{_safe_filter_name(timeline.language)}.final.mp4")
        self._pass2_mix(timeline, pass1, ass_path, final_local, render_dir)

        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        tmp = output_path + ".tmp"
        shutil.copy2(final_local, tmp)
        os.replace(tmp, output_path)
        logger.info("成片输出: %s (%.2fs)", output_path, timeline.total_duration_s)
        return output_path

    # ---------------- Pass 0 ----------------
    def _pass0_normalize(self, timeline: Timeline, render_dir: str) -> list[str]:
        outputs: list[str] = []
        lang = _safe_filter_name(timeline.language)
        for entry in timeline.video_track:
            if not entry.path or not os.path.isfile(entry.path):
                raise MediaError(f"镜头文件缺失: {entry.shot_id} {entry.path}")
            name = f"norm_{lang}_{entry.shot_id}.mp4"
            out_path = os.path.join(render_dir, name)
            duration = max(0.5, float(entry.duration_s))
            vf = (
                "tpad=stop_mode=clone:stop_duration=20,"
                f"scale={self.width}:{self.height}:force_original_aspect_ratio=increase:"
                "flags=lanczos,"
                f"crop={self.width}:{self.height},setsar=1,fps={config.VIDEO_FPS},"
                f"trim=duration={duration:.3f},setpts=PTS-STARTPTS,format=yuv420p"
            )
            run_ffmpeg([
                "-i", os.path.abspath(entry.path),
                "-vf", vf, "-an", "-t", f"{duration:.3f}",
                "-c:v", "libx264", "-preset", "fast", "-crf", str(config.NORMALIZE_CRF),
                "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                name,
            ], timeout=config.FFMPEG_PASS0_TIMEOUT, cwd=render_dir,
                log_path=os.path.join(render_dir, f"{lang}.ffmpeg.log"))
            summary = stream_summary(out_path)
            if not summary["has_video"]:
                raise MediaError(f"镜头归一化失败: {entry.shot_id}")
            outputs.append(name)
        return outputs

    # ---------------- Pass 1 ----------------
    def _pass1_concat(self, timeline: Timeline, normalized: list[str],
                      render_dir: str) -> tuple[str, float]:
        lang = _safe_filter_name(timeline.language)
        graph: list[str] = []

        # 统一时间基与 CFR：xfade 要求两路输入 timebase/帧率完全一致。
        # Pass 0 产物的 timebase 可能因编码器和源片段而异（1/12288 等），
        # 统一转为 AVTB（1/1000000）后再拼接，避免
        # "First input link main timebase ... do not match"。
        for i in range(len(normalized)):
            # 顺序很重要：settb 放在 fps 之后会清掉帧率元数据，
            # 导致 xfade 报 1/0。
            graph.append(
                f"[{i}:v]settb=AVTB,setpts=PTS-STARTPTS,"
                f"fps={config.VIDEO_FPS}[pre{i}];"
            )

        # 注意：不要在 xfade 链中混用 concat —— concat 输出会丢失 CFR 帧率
        # 元数据，后续 xfade 报 "current rate of 1/0 is invalid"。
        # 因此所有衔接统一走 xfade；cut 用 1 帧极短淡化，视觉上等同硬切。
        cut_duration = 1.0 / config.VIDEO_FPS
        current = "[pre0]"
        current_duration = float(timeline.video_track[0].duration_s)

        for i in range(1, len(normalized)):
            entry = timeline.video_track[i]
            if entry.transition_in == "cut":
                d = cut_duration
            else:
                d = float(entry.transition_duration_s or config.TRANSITION_DURATION)
            d = min(d, max(0.0, 0.25 * min(current_duration, entry.duration_s)))
            transition = _XFADE_MAP.get(entry.transition_in, "fade")
            offset = max(0.0, current_duration - d)
            raw = f"[vxr{i}]"
            label = f"[vx{i}]"
            graph.append(
                f"{current}[pre{i}]xfade=transition={transition}:"
                f"duration={d:.3f}:offset={offset:.3f}{raw};"
            )
            # xfade 输出本身不携带明确帧率元数据；链式 xfade 前补回 CFR，
            # 否则下一级报 "current rate of 1/0 is invalid"。
            graph.append(
                f"{raw}settb=AVTB,fps={config.VIDEO_FPS}{label};"
            )
            current_duration = current_duration + entry.duration_s - d
            current = label

        graph.append(f"{current}null[vout]")
        graph_path = write_filter_script(
            os.path.join(render_dir, f"{lang}.video.graph.txt"), "\n".join(graph)
        )

        args: list[str] = []
        for name in normalized:
            args += ["-i", name]
        args += [
            "-filter_complex_script", os.path.basename(graph_path),
            "-map", "[vout]", "-an", "-t", f"{current_duration:.3f}",
            "-c:v", "libx264", "-preset", "fast", "-crf", str(config.NORMALIZE_CRF),
            "-pix_fmt", "yuv420p", "-r", str(config.VIDEO_FPS),
            f"pass1_{lang}.mp4",
        ]
        run_ffmpeg(args, timeout=config.FFMPEG_PASS1_TIMEOUT, cwd=render_dir,
                   log_path=os.path.join(render_dir, f"{lang}.ffmpeg.log"))
        return f"pass1_{lang}.mp4", current_duration

    # ---------------- Pass 2 ----------------
    def _pass2_mix(self, timeline: Timeline, pass1: str, ass_name: str,
                   final_path: str, render_dir: str) -> None:
        lang = _safe_filter_name(timeline.language)
        total = max(0.5, float(timeline.total_duration_s))
        graph: list[str] = []

        # 视频：字幕 + 可选水印
        video_input = "[0:v]"
        if ass_name:
            graph.append(f"{video_input}ass={ass_name}:fontsdir=fonts[vsub];")
            video_input = "[vsub]"
        if config.WATERMARK_ENABLED and config.WATERMARK_TEXT:
            wm = self._watermark_filter()
            if wm:
                graph.append(f"{video_input}{wm}[vout];")
                video_input = "[vout]"
        if video_input != "[vout]":
            graph.append(f"{video_input}null[vout];")

        # 音频输入：1..N 为配音，之后为 BGM；若都没有则追加 anullsrc
        next_input = 1
        voice_labels: list[str] = []
        for voice in timeline.voice_track:
            delay = int(round(voice.start_s * 1000))
            label = f"[va{next_input}]"
            graph.append(
                f"[{next_input}:a]adelay={delay}|{delay},"
                f"apad=whole_dur={total:.3f}[va{next_input}_pad];"
            )
            graph.append(f"[va{next_input}_pad]atrim=duration={total:.3f}{label};")
            voice_labels.append(label)
            next_input += 1

        has_bgm = bool(timeline.bgm and timeline.bgm.path)
        bgm_index = next_input if has_bgm else None

        if voice_labels:
            if len(voice_labels) == 1:
                graph.append(f"{voice_labels[0]}anull[voice];")
            else:
                graph.append(
                    f"{''.join(voice_labels)}amix=inputs={len(voice_labels)}:"
                    f"duration=longest:normalize=0,apad=whole_dur={total:.3f}[voice];"
                )
        else:
            # 无配音：追加静音输入
            silent_index = next_input
            next_input += 1
            graph.append(
                f"[{silent_index}:a]apad=whole_dur={total:.3f},"
                f"atrim=duration={total:.3f}[voice];"
            )
        silent_added = not bool(voice_labels)

        if has_bgm:
            bgm = timeline.bgm
            fade_out_start = max(0.0, total - config.BGM_FADE_OUT_S)
            graph.append(
                f"[{bgm_index}:a]volume={bgm.gain_db:.1f}dB,"
                f"afade=t=in:st=0:d={config.BGM_FADE_IN_S:.2f},"
                f"afade=t=out:st={fade_out_start:.2f}:d={config.BGM_FADE_OUT_S:.2f},"
                f"atrim=duration={total:.3f},apad=whole_dur={total:.3f}[bgmraw];"
            )
            graph.append("[voice]asplit=2[voice1][voice2];")
            graph.append(
                "[bgmraw][voice2]sidechaincompress=threshold=0.05:ratio=8:"
                "attack=20:release=300[bgmduck];"
            )
            graph.append(
                "[voice1][bgmduck]amix=inputs=2:duration=first:normalize=0,"
                "alimiter=limit=0.95,"
                f"loudnorm=I={config.LOUDNESS_TARGET_LUFS}:TP={config.LOUDNESS_TRUE_PEAK}:"
                f"LRA=11,atrim=duration={total:.3f}[aout];"
            )
        else:
            graph.append(
                "[voice]alimiter=limit=0.95,"
                f"loudnorm=I={config.LOUDNESS_TARGET_LUFS}:TP={config.LOUDNESS_TRUE_PEAK}:"
                f"LRA=11,atrim=duration={total:.3f}[aout];"
            )

        graph_path = write_filter_script(
            os.path.join(render_dir, f"{lang}.av.graph.txt"),
            "\n".join(graph),
        )

        args = ["-i", pass1]
        for voice in timeline.voice_track:
            args += ["-i", os.path.abspath(voice.path)]
        if has_bgm:
            args += ["-stream_loop", "-1", "-i", os.path.abspath(timeline.bgm.path)]
        if silent_added:
            args += ["-f", "lavfi", "-i",
                     f"anullsrc=channel_layout=stereo:sample_rate={config.BGM_SAMPLE_RATE}"]
        args += [
            "-filter_complex_script", os.path.basename(graph_path),
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "medium", "-crf", str(config.FINAL_CRF),
            "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
            "-r", str(config.VIDEO_FPS), "-g", "48",
            "-c:a", "aac", "-b:a", config.FINAL_AUDIO_BITRATE,
            "-ar", str(config.BGM_SAMPLE_RATE),
            "-t", f"{total:.3f}", "-movflags", "+faststart",
            os.path.abspath(final_path),
        ]
        run_ffmpeg(args, timeout=config.FFMPEG_PASS2_TIMEOUT, cwd=render_dir,
                   log_path=os.path.join(render_dir, f"{lang}.ffmpeg.log"))

    # ---------------- 资源准备 ----------------
    @staticmethod
    def _prepare_fonts(render_dir: str) -> None:
        fonts_dir = os.path.join(render_dir, "fonts")
        os.makedirs(fonts_dir, exist_ok=True)
        _, font_path = resolve_font()
        if font_path and os.path.isfile(font_path):
            dest = os.path.join(fonts_dir, os.path.basename(font_path))
            if not os.path.exists(dest):
                shutil.copy2(font_path, dest)

    @staticmethod
    def _prepare_ass(timeline: Timeline, job_dir: str, render_dir: str) -> str:
        if not config.SUBTITLE_ENABLED:
            return ""
        src = os.path.join(job_dir, "subtitles", f"{timeline.language}.ass")
        if not os.path.isfile(src):
            logger.warning("ASS 字幕不存在: %s", src)
            return ""
        dest_name = f"subs_{_safe_filter_name(timeline.language)}.ass"
        shutil.copy2(src, os.path.join(render_dir, dest_name))
        return dest_name

    @staticmethod
    def _watermark_filter() -> str:
        text = config.WATERMARK_TEXT or ""
        if not text:
            return ""
        text = text.replace("\\", "\\\\").replace("'", "\\'").replace(":", "\\:")
        text = text.replace("%", "\\%")
        _, font_path = resolve_font()
        font_arg = ""
        if font_path and os.path.isfile(font_path):
            font_arg = f"fontfile='fonts/{os.path.basename(font_path)}':"
        return (
            f"drawtext={font_arg}text='{text}':fontcolor=white@0.6:"
            f"fontsize={config.WATERMARK_FONT_SIZE}:x=w-tw-24:y=h-th-24"
        )
