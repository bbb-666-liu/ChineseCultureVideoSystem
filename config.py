"""
================================================================================
  config.py — 项目全局配置
  基于生成式AI实现多语种中国文化短视频创作系统
  版本: V1.0
  作者: 刘逸斌小组
  日期: 2026.06.05
================================================================================

  本文件集中管理所有可调参数，修改配置无需改动业务代码。
"""

import os

# ======================== 项目根路径 ========================
ROOT_DIR = os.path.dirname(os.path.abspath(__file__))


# ======================== .env 加载（零依赖） ========================
def _load_dotenv(path: str) -> None:
    """从项目根目录的 .env 读取配置，不覆盖已存在的环境变量。"""
    if not os.path.isfile(path):
        return
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except OSError:
        pass


_load_dotenv(os.path.join(ROOT_DIR, ".env"))


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}

# ======================== 资源存储路径 ========================
RES_DIR          = os.path.join(ROOT_DIR, "res")          # 资源根目录
TEXT_DIR         = os.path.join(RES_DIR, "text")          # 文案存储目录
IMAGE_DIR        = os.path.join(RES_DIR, "images")        # 国风图片存储目录
AUDIO_DIR        = os.path.join(RES_DIR, "audio")         # 配音存储目录
OUTPUT_DIR       = os.path.join(ROOT_DIR, "output")       # 成品视频输出目录

# ======================== 短视频参数 ========================
VIDEO_WIDTH      = 1080        # 视频宽度 (px)
VIDEO_HEIGHT     = 1920        # 视频高度 (px) —— 竖屏 9:16
VIDEO_FPS        = 24          # 帧率
VIDEO_DURATION_MIN = 25        # 单个短视频最短时长 (秒)
VIDEO_DURATION_MAX = 35        # 单个短视频最长时长 (秒)
SLIDESHOW_INTERVAL = 4         # 幻灯片切换间隔 (秒)

# ======================== 多语种支持 ========================
# 语言代码 → 语言名称 (用于 AI 提示词与文件命名)
LANGUAGES = {
    "zh": "中文",
    "en": "英文",
    "ja": "日文",
    "ko": "韩文",
    "fr": "法文",
    "es": "西班牙文",
}

# gTTS 库对应的语言代码映射 (部分与通用代码不同)
TTS_LANG_CODE = {
    "zh": "zh-CN",
    "en": "en",
    "ja": "ja",
    "ko": "ko",
    "fr": "fr",
    "es": "es",
}

# edge-tts 语言代码映射 (微软免费 TTS，国内可用)
EDGE_TTS_LANG_CODE = {
    "zh": "zh-CN-XiaoxiaoNeural",
    "en": "en-US-JennyNeural",
    "ja": "ja-JP-NanamiNeural",
    "ko": "ko-KR-SunHiNeural",
    "fr": "fr-FR-DeniseNeural",
    "es": "es-ES-ElviraNeural",
}

# ======================== AI 接口配置 ========================
# 文案生成 API (兼容 OpenAI Chat 格式的接口)
# DeepSeek API: https://platform.deepseek.com/api-docs
TEXT_API_URL      = os.getenv("TEXT_API_URL", "https://api.deepseek.com/v1/chat/completions")
# 密钥优先从环境变量 / .env 读取；下方旧值为兼容保留，请尽快轮换。
TEXT_API_KEY       = os.getenv("DEEPSEEK_API_KEY", "")
TEXT_MODEL         = os.getenv("TEXT_MODEL", "deepseek-chat")   # DeepSeek-V3 对话模型

# 说明：本项目已改为纯文生视频（Agnes Video 2.5 Flash），
# 不再调用文生图接口，也不再生成风格参考图/关键帧图片。

# API 请求超时 (秒)
API_TIMEOUT        = 60            # 文生图较慢，统一 60s
MAX_RETRIES        = 2

# ======================== 性能优化配置 ========================
VIDEO_PRESET       = "ultrafast"   # ffmpeg 编码预设 (ultrafast 比默认 medium 快 5-10x)
VIDEO_CRF          = 28            # 画质参数 (默认23, 28文件更小编码更快)
PARALLEL_WORKERS   = 6             # 并行线程数 (图片/TTS/视频合成)

# ======================== 水印配置 ========================
WATERMARK_ENABLED  = False             # 默认关闭水印
WATERMARK_TEXT     = ""                # 水印文字 (空字符串表示不添加)
WATERMARK_FONT_SIZE = 22               # 水印字体大小
WATERMARK_OPACITY  = "0.6"             # 水印透明度 (0.0~1.0)
WATERMARK_POSITION = "bottom-right"    # 水印位置

# ======================== 内置备用内容 ========================
# 当 API 不可用时启用内置示例文案与图片关键词，确保系统不崩溃
FALLBACK_THEME = "中国茶文化"
FALLBACK_TEXTS = {
    "zh": "中国是茶的故乡，数千年来，茶文化深深融入了中国人的日常生活。从采摘、炒制到冲泡，每一道工序都凝聚着匠心与智慧。一杯清茶，品的是人生百味，悟的是天地自然。",
    "en": "China is the birthplace of tea. For thousands of years, tea culture has been deeply integrated into the daily life of Chinese people. From picking and roasting to brewing, every step embodies craftsmanship and wisdom.",
    "ja": "中国は茶の故郷です。数千年にわたり、茶文化は中国人の日常生活に深く溶け込んできました。摘み取りから焙煎、抽出まで、すべての工程に匠の心と知恵が込められています。",
    "ko": "중국은 차의 고향입니다. 수천 년 동안 차 문화는 중국인의 일상생활에 깊이 스며들어 있습니다. 찻잎을 따서 덖고 우리는 모든 과정에 장인의 정신과 지혜가 담겨 있습니다.",
    "fr": "La Chine est le berceau du thé. Depuis des milliers d'années, la culture du thé est profondément intégrée à la vie quotidienne des Chinois. De la cueillette à la torréfaction en passant par l'infusion, chaque étape incarne l'artisanat et la sagesse.",
    "es": "China es la cuna del té. Durante miles de años, la cultura del té se ha integrado profundamente en la vida diaria del pueblo chino. Desde la recolección y el tostado hasta la preparación, cada paso encarna la artesanía y la sabiduría.",
}

# ======================== 短信验证码配置 (国阳云) ========================
SMS_APPCODE          = os.getenv("SMS_APPCODE", "a1f726655cbb4f4daed5a43aff16421e")
SMS_SIGN_ID          = os.getenv("SMS_SIGN_ID", "2e65b1bb3d054466b82f0c9d125465e2")
SMS_TEMPLATE_ID      = os.getenv("SMS_TEMPLATE_ID", "908e94ccf08b4476ba6c876d13f084ad")
SMS_API_URL          = os.getenv("SMS_API_URL", "https://gyytz.market.alicloudapi.com/sms/smsSend")
SMS_CODE_EXPIRE_MINUTES = 5    # 验证码有效期（分钟）

# ======================== Web 认证配置 ========================
SECRET_KEY         = os.getenv("SECRET_KEY", "chinese-culture-video-system-2026-secret-key")  # Flask session 加密密钥
DB_PATH            = os.path.join(ROOT_DIR, "web", "users.db")       # SQLite 用户数据库

# ======================== 日志配置 ========================
LOG_FORMAT = "[%(asctime)s] [%(levelname)s] %(message)s"
LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

# ================================================================================
#  V3.0 镜头级生成视频流水线配置
# ================================================================================

# ---------- 新增存储路径 ----------
JOBS_DIR         = os.path.join(RES_DIR, "jobs")       # 每个任务独立目录
CACHE_DIR        = os.path.join(ROOT_DIR, "cache")     # 内容寻址缓存
VIDEO_CACHE_DIR  = os.path.join(CACHE_DIR, "videos")
IMAGE_CACHE_DIR  = os.path.join(CACHE_DIR, "keyframes")
KNOWLEDGE_DIR    = os.path.join(ROOT_DIR, "knowledge")
ASSETS_DIR       = os.path.join(ROOT_DIR, "assets")
BGM_DIR          = os.path.join(ASSETS_DIR, "bgm")
FONTS_DIR        = os.path.join(ASSETS_DIR, "fonts")
RENDER_TMP_DIR   = os.path.join(CACHE_DIR, "render")
JOBS_DB_PATH     = os.path.join(ROOT_DIR, "web", "jobs.db")

# ---------- 镜头与分镜 ----------
SHOT_COUNT_DEFAULT   = _env_int("SHOT_COUNT_DEFAULT", 6)
SHOT_COUNT_MIN       = 3
SHOT_COUNT_MAX       = 8
SHOT_SECONDS_MIN     = 4
SHOT_SECONDS_MAX     = 12          # Provider 上限；UI 默认目标 4~8s
SHOT_SECONDS_DEFAULT = _env_int("SHOT_SECONDS_DEFAULT", 5)
SHOT_SECONDS_PADDING = 0.4         # TTS 时长之外的安全余量

# ---------- 视频生成 Provider ----------
VIDEO_PROVIDER       = os.getenv("VIDEO_PROVIDER", "agnes")   # agnes | mock
# Agnes Video 2.5 Flash 密钥；优先读取环境变量 / .env。
AGNES_API_KEY        = os.getenv("AGNES_API_KEY", "")
AGNES_VIDEO_API_URL  = os.getenv("AGNES_VIDEO_API_URL", "https://apihub.agnes-ai.com/v1/videos")
AGNES_VIDEO_POLL_URL = os.getenv("AGNES_VIDEO_POLL_URL", "https://apihub.agnes-ai.com/agnesapi")
AGNES_VIDEO_MODEL    = os.getenv("AGNES_VIDEO_MODEL", "agnes-video-2.5-flash")
AGNES_VIDEO_SIZE     = os.getenv("AGNES_VIDEO_SIZE", "720P")
VIDEO_ASPECT_RATIO   = os.getenv("VIDEO_ASPECT_RATIO", "9:16")
VIDEO_SIZE_W         = 720         # 9:16 + 720P 对应 720x1280
VIDEO_SIZE_H         = 1280

VIDEO_CONCURRENCY      = _env_int("VIDEO_CONCURRENCY", 3)
VIDEO_POLL_INTERVAL    = _env_float("VIDEO_POLL_INTERVAL", 2.0)
VIDEO_POLL_INTERVAL_MAX = 3.0
VIDEO_POLL_TIMEOUT     = _env_int("VIDEO_POLL_TIMEOUT", 900)
VIDEO_MAX_ATTEMPTS     = _env_int("VIDEO_MAX_ATTEMPTS", 3)
VIDEO_REQUEST_TIMEOUT  = _env_int("VIDEO_REQUEST_TIMEOUT", 90)
VIDEO_DOWNLOAD_RETRIES = 2

# 成本控制（美元；刊例价 $0.025/秒，当前体验价可能为 0）
VIDEO_PRICE_PER_SECOND   = _env_float("VIDEO_PRICE_PER_SECOND", 0.025)
MAX_JOB_VIDEO_SECONDS    = _env_int("MAX_JOB_VIDEO_SECONDS", 60)
MAX_JOB_COST_USD         = _env_float("MAX_JOB_COST_USD", 3.0)
DAILY_USER_BUDGET_USD    = _env_float("DAILY_USER_BUDGET_USD", 6.0)
DAILY_GLOBAL_BUDGET_USD  = _env_float("DAILY_GLOBAL_BUDGET_USD", 30.0)
VIDEO_GENERATION_ENABLED = _env_bool("VIDEO_GENERATION_ENABLED", True)

# 失败降级
ALLOW_DEGRADED_SHOT      = _env_bool("ALLOW_DEGRADED_SHOT", True)
MAX_DEGRADED_RATIO       = _env_float("MAX_DEGRADED_RATIO", 1.0 / 3.0)
KEYFRAME_MOTION_SECONDS  = _env_int("KEYFRAME_MOTION_SECONDS", 5)

# 一致性
# text：所有镜头直接文生视频（默认，零图片依赖）
# chain_last_frame：抽取上一镜尾帧作为下一镜首帧（需要 ASSET_PUBLISH_MODE=local_http）
CONSISTENCY_MODE = os.getenv("CONSISTENCY_MODE", "text")  # text | chain_last_frame
STYLE_PROMPT_VERSION = os.getenv("STYLE_PROMPT_VERSION", "v3")
MAX_REFERENCE_IMAGES = 5
MAX_REFERENCE_AUDIOS = 3

# 缓存
CACHE_ENABLED        = _env_bool("CACHE_ENABLED", True)
CACHE_TTL_DAYS       = _env_int("CACHE_TTL_DAYS", 30)
CACHE_MAX_SIZE_GB    = _env_float("CACHE_MAX_SIZE_GB", 10.0)

# 公开资源发布（关键帧/参考图给视频 API 访问）
ASSET_PUBLISH_MODE = os.getenv("ASSET_PUBLISH_MODE", "none")  # none | local_http | oss
PUBLIC_BASE_URL    = os.getenv("PUBLIC_BASE_URL", "")
PUBLIC_ASSET_TTL   = _env_int("PUBLIC_ASSET_TTL", 3600)

# ---------- TTS / 字幕 / 对齐 ----------
TTS_FIRST            = _env_bool("TTS_FIRST", True)
TTS_MAX_SHOT_SECONDS = _env_float("TTS_MAX_SHOT_SECONDS", 11.6)
SUBTITLE_ENABLED     = _env_bool("SUBTITLE_ENABLED", True)
SUBTITLE_MAX_CHARS_CJK   = 20
SUBTITLE_MAX_CHARS_LATIN = 42
SUBTITLE_MIN_DURATION_S  = 0.8
SUBTITLE_MAX_LINES       = 2

# ---------- 剪辑 / 转场 / BGM ----------
TRANSITION_DEFAULT   = os.getenv("TRANSITION_DEFAULT", "fade")
TRANSITION_DURATION  = _env_float("TRANSITION_DURATION", 0.5)
OUTPUT_MODE          = os.getenv("OUTPUT_MODE", "1080x1920")  # 1080x1920 | native720
OUTPUT_WIDTH         = _env_int("OUTPUT_WIDTH", 1080)
OUTPUT_HEIGHT        = _env_int("OUTPUT_HEIGHT", 1920)
NORMALIZE_CRF        = _env_int("NORMALIZE_CRF", 18)
FINAL_CRF            = _env_int("FINAL_CRF", 20)
FINAL_AUDIO_BITRATE  = os.getenv("FINAL_AUDIO_BITRATE", "192k")
LOUDNESS_TARGET_LUFS = _env_float("LOUDNESS_TARGET_LUFS", -16.0)
LOUDNESS_TRUE_PEAK   = _env_float("LOUDNESS_TRUE_PEAK", -1.5)

BGM_ENABLED          = _env_bool("BGM_ENABLED", True)
BGM_MODE             = os.getenv("BGM_MODE", "procedural")  # procedural | library | off
BGM_GAIN_DB          = _env_float("BGM_GAIN_DB", -22.0)
BGM_FADE_IN_S        = _env_float("BGM_FADE_IN_S", 1.5)
BGM_FADE_OUT_S       = _env_float("BGM_FADE_OUT_S", 2.0)
BGM_SAMPLE_RATE      = _env_int("BGM_SAMPLE_RATE", 48000)

# ---------- 质量检查 ----------
QC_ENABLED           = _env_bool("QC_ENABLED", True)
QC_STRICT            = _env_bool("QC_STRICT", False)
QC_FREEZE_NOISE      = _env_float("QC_FREEZE_NOISE", 0.003)
QC_FREEZE_DURATION   = _env_float("QC_FREEZE_DURATION", 0.5)
QC_BLACK_DURATION    = _env_float("QC_BLACK_DURATION", 0.5)
QC_AV_SYNC_TOLERANCE = _env_float("QC_AV_SYNC_TOLERANCE", 0.1)

# ---------- 文化准确性与版权 ----------
CULTURE_STRICT       = _env_bool("CULTURE_STRICT", False)
REQUIRE_HUMAN_REVIEW = _env_bool("REQUIRE_HUMAN_REVIEW", True)
AI_DISCLOSURE_TEXT   = os.getenv("AI_DISCLOSURE_TEXT", "AI 生成内容 / AI-generated content")
PROVENANCE_REQUIRED  = _env_bool("PROVENANCE_REQUIRED", True)
RETENTION_DAYS       = _env_int("RETENTION_DAYS", 7)

# ---------- 任务队列 ----------
JOB_WORKERS          = _env_int("JOB_WORKERS", 2)
JOB_HEARTBEAT_SEC    = _env_int("JOB_HEARTBEAT_SEC", 5)
JOB_STALE_SEC        = _env_int("JOB_STALE_SEC", 60)
JOB_RECOVERY_SEC     = _env_int("JOB_RECOVERY_SEC", 15)
JOB_DEADLINE_SEC     = _env_int("JOB_DEADLINE_SEC", 2700)
JOB_MAX_ATTEMPTS     = _env_int("JOB_MAX_ATTEMPTS", 2)

# ---------- ffmpeg ----------
FFMPEG_BINARY = os.getenv("FFMPEG_BINARY", "")
FFPROBE_BINARY = os.getenv("FFPROBE_BINARY", "")
FFMPEG_PASS0_TIMEOUT = _env_int("FFMPEG_PASS0_TIMEOUT", 120)
FFMPEG_PASS1_TIMEOUT = _env_int("FFMPEG_PASS1_TIMEOUT", 600)
FFMPEG_PASS2_TIMEOUT = _env_int("FFMPEG_PASS2_TIMEOUT", 300)

# ---------- 字幕字体 ----------
# 优先使用随项目分发的 OFL 字体；找不到时回退到系统字体（仅本地运行）。
SUBTITLE_FONT_CANDIDATES = [
    os.path.join(FONTS_DIR, "NotoSansSC-Regular.otf"),
    os.path.join(FONTS_DIR, "NotoSansSC-Regular.ttf"),
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/simhei.ttf",
]

# 语种估算朗读速率（字符/秒），仅作为 TTS 失败时的兜底
SPEECH_CHARS_PER_SECOND = {
    "zh": 4.5,
    "ja": 5.0,
    "ko": 4.5,
    "en": 13.5,
    "fr": 13.0,
    "es": 13.5,
}

# ---- 事实核查（Phase 5） ----
FACT_CHECK_ENABLED = _env_bool("FACT_CHECK_ENABLED", True)
FACT_CHECK_LLM     = _env_bool("FACT_CHECK_LLM", False)
