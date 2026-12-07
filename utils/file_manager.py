"""
================================================================================
  utils/file_manager.py — 文件与目录管理工具
================================================================================

  负责项目全部本地文件的创建、存储与路径管理。
  所有文案、图片、音频、视频均通过本模块统一写入磁盘。
"""

import os
import re
import logging
import secrets
import tempfile
from datetime import datetime

import config

logger = logging.getLogger(__name__)

_SAFE_JOB_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")

# 每个任务目录下的标准子目录
JOB_SUBDIRS = [
    "shots",
    "audio",
    "subtitles",
    "timeline",
    "render",
    "render/fonts",
    "qc",
    "logs",
]


class FileManager:
    """文件管理器 —— 统一管理项目中所有本地文件的读写与目录维护。"""

    # ---------- 目录初始化 ----------
    @staticmethod
    def init_directories():
        """创建所有必需的资源目录（若不存在则自动创建）。"""
        dirs = [
            config.TEXT_DIR,
            config.IMAGE_DIR,
            config.AUDIO_DIR,
            config.OUTPUT_DIR,
            config.JOBS_DIR,
            config.VIDEO_CACHE_DIR,
            config.IMAGE_CACHE_DIR,
            config.BGM_DIR,
            config.FONTS_DIR,
            config.RENDER_TMP_DIR,
        ]
        for d in dirs:
            os.makedirs(d, exist_ok=True)
        logger.info("资源目录初始化完成。")

    # ---------- 通用安全路径 ----------
    @staticmethod
    def safe_slug(value: str, max_len: int = 80) -> str:
        """把主题等用户输入转换为可安全用于文件名的 ASCII 片段。

        中文等非 ASCII 字符会被替换为下划线；为空时回退到 'topic'。
        """
        slug = re.sub(r"[^0-9A-Za-z_-]+", "_", value or "").strip("_")
        slug = slug[:max_len]
        return slug or "topic"

    @staticmethod
    def new_job_id() -> str:
        """生成仅含 ASCII 的任务 ID，例如 j20261110_193000_ab12cd。"""
        return datetime.now().strftime("j%Y%m%d_%H%M%S_") + secrets.token_hex(3)

    @staticmethod
    def validate_job_id(job_id: str) -> str:
        if not job_id or not _SAFE_JOB_ID.match(job_id):
            raise ValueError(f"非法 job_id: {job_id!r}")
        return job_id

    @staticmethod
    def job_dir(job_id: str, create: bool = True) -> str:
        """返回任务目录，并按需创建标准子目录。"""
        FileManager.validate_job_id(job_id)
        path = os.path.join(config.JOBS_DIR, job_id)
        if create:
            os.makedirs(path, exist_ok=True)
            for sub in JOB_SUBDIRS:
                os.makedirs(os.path.join(path, sub), exist_ok=True)
        return path

    @staticmethod
    def job_path(job_id: str, *parts: str) -> str:
        """安全拼接任务内路径，拒绝绝对路径与 '..'。"""
        root = FileManager.job_dir(job_id, create=False)
        target = os.path.abspath(os.path.join(root, *parts))
        if os.path.commonpath([os.path.abspath(root), target]) != os.path.abspath(root):
            raise ValueError("任务路径越界")
        return target

    @staticmethod
    def cache_path(kind: str, key: str, suffix: str) -> str:
        """内容寻址缓存路径；kind 仅允许 videos / keyframes。"""
        if kind not in {"videos", "keyframes"}:
            raise ValueError(f"未知缓存类型: {kind}")
        if not re.match(r"^[A-Fa-f0-9]{8,64}$", key):
            raise ValueError("非法缓存键")
        base = config.VIDEO_CACHE_DIR if kind == "videos" else config.IMAGE_CACHE_DIR
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, f"{key}{suffix}")

    # ---------- 原子写入 ----------
    @staticmethod
    def atomic_write_bytes(filepath: str, data: bytes) -> str:
        directory = os.path.dirname(filepath)
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp_", dir=directory)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, filepath)
        finally:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        return filepath

    @staticmethod
    def atomic_write_text(filepath: str, text: str, encoding: str = "utf-8") -> str:
        return FileManager.atomic_write_bytes(filepath, text.encode(encoding))

    @staticmethod
    def atomic_write_json(filepath: str, obj, indent: int = 2) -> str:
        import json
        if hasattr(obj, "to_dict"):
            obj = obj.to_dict()
        return FileManager.atomic_write_text(
            filepath, json.dumps(obj, ensure_ascii=False, indent=indent)
        )

    @staticmethod
    def read_json(filepath: str, default=None):
        import json
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    # ---------- 文案文件 ----------
    @staticmethod
    def save_text(theme: str, lang_code: str, content: str) -> str:
        """保存单个语种的文案为 TXT 文件。

        Args:
            theme:    传统文化主题名称（如 "茶文化"）
            lang_code: 语言代码（如 "zh", "en"）
            content:   文案文本内容

        Returns:
            保存后的文件绝对路径
        """
        safe_theme = theme.replace(" ", "_").replace("/", "_")
        filename = f"{safe_theme}_{lang_code}.txt"
        filepath = os.path.join(config.TEXT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(content)
        logger.info("文案已保存 → %s", filepath)
        return filepath

    @staticmethod
    def load_text(filepath: str) -> str:
        """读取文案文件内容。"""
        with open(filepath, "r", encoding="utf-8") as f:
            return f.read()

    # ---------- 图片文件 ----------
    @staticmethod
    def save_image(theme: str, index: int, image_bytes: bytes) -> str:
        """将图片二进制数据保存为 PNG 文件。

        Args:
            theme:      主题名称
            index:      图片序号
            image_bytes: 图片二进制数据

        Returns:
            保存后的文件绝对路径
        """
        safe_theme = theme.replace(" ", "_").replace("/", "_")
        filename = f"{safe_theme}_img_{index:02d}.png"
        filepath = os.path.join(config.IMAGE_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(image_bytes)
        logger.info("图片已保存 → %s", filepath)
        return filepath

    # ---------- 音频文件 ----------
    @staticmethod
    def save_audio(theme: str, lang_code: str, audio_bytes: bytes) -> str:
        """保存 TTS 生成的 MP3 音频文件。

        Args:
            theme:     主题名称
            lang_code: 语言代码
            audio_bytes: 音频二进制数据

        Returns:
            保存后的文件绝对路径
        """
        safe_theme = theme.replace(" ", "_").replace("/", "_")
        filename = f"{safe_theme}_{lang_code}.mp3"
        filepath = os.path.join(config.AUDIO_DIR, filename)
        with open(filepath, "wb") as f:
            f.write(audio_bytes)
        logger.info("音频已保存 → %s", filepath)
        return filepath

    # ---------- 视频文件 ----------
    @staticmethod
    def get_output_path(theme: str, lang_code: str) -> str:
        """生成成品视频的输出路径。

        Args:
            theme:     主题名称
            lang_code: 语言代码

        Returns:
            视频文件输出路径
        """
        safe_theme = theme.replace(" ", "_").replace("/", "_")
        filename = f"{safe_theme}_{lang_code}.mp4"
        return os.path.join(config.OUTPUT_DIR, filename)

    @staticmethod
    def get_job_output_path(theme: str, lang_code: str, job_id: str) -> str:
        """V3.0 成品路径：output/{主题}_{语种}_{job6}.mp4（避免覆盖）。"""
        FileManager.validate_job_id(job_id)
        safe_theme = FileManager.safe_slug(theme) if not re.search(r"[一-鿿]", theme or "") else theme.replace(" ", "_").replace("/", "_")
        safe_theme = re.sub(r'[<>:"/\\|?*]', "_", safe_theme)[:60] or "topic"
        # job_id 形如 j20261110_204921_ab12cd，取末尾 6 位十六进制后缀
        suffix = job_id.rsplit("_", 1)[-1]
        filename = f"{safe_theme}_{lang_code}_{suffix}.mp4"
        os.makedirs(config.OUTPUT_DIR, exist_ok=True)
        return os.path.join(config.OUTPUT_DIR, filename)
