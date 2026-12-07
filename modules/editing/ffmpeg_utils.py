"""
modules/editing/ffmpeg_utils.py — ffmpeg / ffprobe 发现、调用与媒体探测

设计要点（Windows）：
  - 不依赖系统 PATH；优先使用 imageio-ffmpeg 自带二进制。
  - 绝不使用 shell=True；参数以列表传递。
  - 滤镜图写入文件后用 -filter_complex_script，规避命令行长度与转义问题。
  - ffprobe 缺失时用 `ffmpeg -i` 的 stderr 解析作为兜底。

imageio-ffmpeg 只附带 ffmpeg（不带 ffprobe），因此本模块的探测必须有兜底。
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
from typing import Any, Sequence

import config
from core.errors import MediaError

logger = logging.getLogger(__name__)

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


# ---------------------------------------------------------------------------
# 二进制发现
# ---------------------------------------------------------------------------

def find_ffmpeg() -> str:
    """返回可执行的 ffmpeg 路径；找不到时抛出 MediaError。"""
    candidates: list[str] = []
    if config.FFMPEG_BINARY:
        candidates.append(config.FFMPEG_BINARY)
    env_path = os.getenv("FFMPEG_BINARY", "")
    if env_path:
        candidates.append(env_path)
    system = shutil.which("ffmpeg")
    if system:
        candidates.append(system)

    # moviepy 可能配置了二进制路径
    try:
        import moviepy.config as moviepy_config  # type: ignore
        candidate = getattr(moviepy_config, "FFMPEG_BINARY", "")
        if candidate and os.path.isfile(candidate):
            candidates.append(candidate)
    except Exception:
        pass

    # imageio-ffmpeg 自带二进制
    try:
        import imageio_ffmpeg  # type: ignore
        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    raise MediaError("未找到 ffmpeg。请设置 FFMPEG_BINARY 或安装 imageio-ffmpeg。")


def find_ffprobe() -> str | None:
    """返回 ffprobe 路径；不存在时返回 None（调用方走 ffmpeg 兜底）。"""
    candidates: list[str] = []
    if config.FFPROBE_BINARY:
        candidates.append(config.FFPROBE_BINARY)
    env_path = os.getenv("FFPROBE_BINARY", "")
    if env_path:
        candidates.append(env_path)
    system = shutil.which("ffprobe")
    if system:
        candidates.append(system)

    # 与 ffmpeg 同目录
    try:
        ffmpeg_dir = os.path.dirname(find_ffmpeg())
        for name in ("ffprobe.exe", "ffprobe"):
            candidates.append(os.path.join(ffmpeg_dir, name))
    except MediaError:
        pass

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def ffmpeg_version() -> str:
    try:
        proc = _run([find_ffmpeg(), "-version"], timeout=20)
        first = (proc.stdout or "").splitlines()
        return first[0] if first else "unknown"
    except Exception:
        return "unknown"


# ---------------------------------------------------------------------------
# 子进程调用
# ---------------------------------------------------------------------------

def _run(argv: Sequence[str], timeout: int = 60, cwd: str | None = None,
         log_path: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    try:
        proc = subprocess.run(
            list(argv),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            creationflags=_CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"命令超时 ({timeout}s): {argv[0]}") from exc
    except OSError as exc:
        raise MediaError(f"命令启动失败: {exc}") from exc

    if log_path:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n$ " + " ".join(argv) + "\n")
            f.write(proc.stdout or "")
            f.write(proc.stderr or "")
    return proc


def run_ffmpeg(args: Sequence[str], *, timeout: int = 300,
               cwd: str | None = None, log_path: str | None = None,
               check: bool = True) -> subprocess.CompletedProcess:
    """运行 ffmpeg；args 不包含 ffmpeg 本身。"""
    argv = [find_ffmpeg(), "-hide_banner", "-y", *args]
    proc = _run(argv, timeout=timeout, cwd=cwd, log_path=log_path)
    if check and proc.returncode != 0:
        tail = (proc.stderr or "")[-1200:]
        raise MediaError(f"ffmpeg 失败 (exit={proc.returncode}): {tail}")
    return proc


def run_ffprobe(args: Sequence[str], timeout: int = 60) -> subprocess.CompletedProcess:
    probe = find_ffprobe()
    if not probe:
        raise MediaError("ffprobe 不可用")
    return _run([probe, *args], timeout=timeout)


# ---------------------------------------------------------------------------
# 媒体探测
# ---------------------------------------------------------------------------

def _parse_ffmpeg_stderr(text: str) -> dict[str, Any]:
    """从 `ffmpeg -i` 输出解析基础媒体信息（ffprobe 缺失时的兜底）。"""
    info: dict[str, Any] = {"streams": [], "format": {}}

    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if m:
        h, mi, s = m.groups()
        info["format"]["duration"] = int(h) * 3600 + int(mi) * 60 + float(s)

    m = re.search(r"bitrate:\s*(\d+)\s*kb/s", text)
    if m:
        info["format"]["bit_rate"] = str(int(m.group(1)) * 1000)

    for line in text.splitlines():
        if "Stream #" not in line:
            continue
        if "Video:" in line:
            stream: dict[str, Any] = {"codec_type": "video"}
            cm = re.search(r"Video:\s*([A-Za-z0-9_]+)", line)
            if cm:
                stream["codec_name"] = cm.group(1)
            sm = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if sm:
                stream["width"] = int(sm.group(1))
                stream["height"] = int(sm.group(2))
            fm = re.search(r"([\d.]+)\s*fps", line)
            if fm:
                stream["r_frame_rate"] = f"{fm.group(1)}/1"
            info["streams"].append(stream)
        elif "Audio:" in line:
            stream = {"codec_type": "audio"}
            cm = re.search(r"Audio:\s*([A-Za-z0-9_]+)", line)
            if cm:
                stream["codec_name"] = cm.group(1)
            sm = re.search(r"(\d+)\s*Hz", line)
            if sm:
                stream["sample_rate"] = sm.group(1)
            info["streams"].append(stream)
    return info


def probe_media(path: str) -> dict[str, Any]:
    """返回 {streams: [...], format: {...}}；文件不可读时抛 MediaError。"""
    if not os.path.isfile(path):
        raise MediaError(f"媒体文件不存在: {path}")

    probe = find_ffprobe()
    if probe:
        proc = _run([
            probe, "-v", "error",
            "-show_streams", "-show_format", "-of", "json", path,
        ], timeout=60)
        if proc.returncode == 0 and proc.stdout.strip():
            try:
                return json.loads(proc.stdout)
            except ValueError:
                pass

    # 兜底：ffmpeg -i
    proc = _run([find_ffmpeg(), "-hide_banner", "-i", path], timeout=60)
    text = (proc.stderr or "") + (proc.stdout or "")
    if "Invalid data" in text or "No such file" in text:
        raise MediaError(f"无法解析媒体文件: {path}")
    info = _parse_ffmpeg_stderr(text)
    if not info["streams"] and "Duration:" not in text:
        raise MediaError(f"无法解析媒体文件: {path}")
    return info


def media_duration(path: str) -> float:
    info = probe_media(path)
    duration = info.get("format", {}).get("duration")
    if duration is not None:
        try:
            return float(duration)
        except (TypeError, ValueError):
            pass
    # 视频流时长兜底
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video" and stream.get("duration"):
            try:
                return float(stream["duration"])
            except (TypeError, ValueError):
                pass
    return 0.0


def stream_summary(path: str) -> dict[str, Any]:
    """返回宽/高/fps/时长/是否有音视频，供 QC 与归一化使用。"""
    info = probe_media(path)
    result: dict[str, Any] = {
        "path": path,
        "duration_s": media_duration(path),
        "width": 0,
        "height": 0,
        "fps": 0.0,
        "has_video": False,
        "has_audio": False,
        "video_codec": "",
        "audio_codec": "",
    }
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            result["has_video"] = True
            result["width"] = int(stream.get("width") or 0)
            result["height"] = int(stream.get("height") or 0)
            result["video_codec"] = stream.get("codec_name") or ""
            rate = stream.get("r_frame_rate") or stream.get("avg_frame_rate") or ""
            if isinstance(rate, str) and "/" in rate:
                num, den = rate.split("/", 1)
                try:
                    result["fps"] = round(float(num) / float(den), 3) if float(den) else 0.0
                except (ValueError, ZeroDivisionError):
                    pass
        elif stream.get("codec_type") == "audio":
            result["has_audio"] = True
            result["audio_codec"] = stream.get("codec_name") or ""
    return result


# ---------------------------------------------------------------------------
# 滤镜脚本与路径转义
# ---------------------------------------------------------------------------

def write_filter_script(path: str, graph: str) -> str:
    """写入 filter_complex 脚本并返回路径。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(graph.strip() + "\n")
    return path


def filter_path(path: str) -> str:
    """把路径转换为 ffmpeg 滤镜内可用的形式。

    优先使用相对路径（配合 cwd），避免 Windows 盘符冒号；其余字符按
    ffmpeg 规则转义反斜杠、冒号、单引号与逗号。
    """
    normalized = path.replace("\\", "/")
    normalized = normalized.replace(":", "\\:")
    normalized = normalized.replace("'", "\\'")
    normalized = normalized.replace(",", "\\,")
    return normalized


def extract_last_frame(video_path: str, out_path: str, timeout: int = 60) -> str:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    run_ffmpeg([
        "-sseof", "-0.1", "-i", video_path,
        "-frames:v", "1", "-q:v", "2", out_path,
    ], timeout=timeout)
    return out_path


def extract_frame(video_path: str, timestamp_s: float, out_path: str,
                  timeout: int = 60) -> str:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    run_ffmpeg([
        "-ss", f"{max(0.0, timestamp_s):.3f}", "-i", video_path,
        "-frames:v", "1", "-q:v", "2", out_path,
    ], timeout=timeout)
    return out_path


def make_thumbnail(video_path: str, out_path: str, timestamp_s: float = 0.5,
                   timeout: int = 60) -> str:
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    run_ffmpeg([
        "-ss", f"{max(0.0, timestamp_s):.3f}", "-i", video_path,
        "-frames:v", "1", "-vf", "scale=360:-2", "-q:v", "3", out_path,
    ], timeout=timeout)
    return out_path
