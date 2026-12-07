"""
================================================================================
  main.py — 项目主入口
  基于生成式AI实现多语种中国文化短视频创作系统
  版本: V3.0（镜头级动态视频）
================================================================================

  使用方式:
    python main.py              默认启动 Web 客户端 (推荐)
    python main.py --cli 主题    命令行模式: 指定主题直接跑流水线

  依赖库:
    pip install -r requirements.txt
"""

import logging
import sys
import time
import threading
import webbrowser

# ---- 配置日志 ----
import config

logging.basicConfig(
    level=logging.INFO,
    format=config.LOG_FORMAT,
    datefmt=config.LOG_DATE_FORMAT,
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("pipeline.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("Main")

# ---- V3.0 镜头级文生视频模块 ----
from modules.culture.knowledge_base import CultureKnowledgeBase
from modules.script.storyboard_generator import StoryboardGenerator
from core.models import JobOptions
from utils.file_manager import FileManager


# ============================================================================
#  V3.0 CLI 参数解析
# ============================================================================

def _arg_value(argv: list[str], name: str, default=None):
    """读取 --name value 或 --name=value。"""
    for i, token in enumerate(argv):
        if token == name and i + 1 < len(argv) and not argv[i + 1].startswith("--"):
            return argv[i + 1]
        if token.startswith(name + "="):
            return token.split("=", 1)[1]
    return default


def _flag(argv: list[str], name: str) -> bool:
    return name in argv


def parse_job_options(argv: list[str]) -> JobOptions:
    langs_raw = _arg_value(argv, "--langs", "zh")
    languages = [x.strip() for x in str(langs_raw).split(",") if x.strip()]
    languages = [x for x in languages if x in config.LANGUAGES] or ["zh"]

    shots = int(_arg_value(argv, "--shots", config.SHOT_COUNT_DEFAULT))
    shots = max(config.SHOT_COUNT_MIN, min(config.SHOT_COUNT_MAX, shots))
    seconds = int(_arg_value(argv, "--seconds", config.SHOT_SECONDS_DEFAULT))
    seconds = max(config.SHOT_SECONDS_MIN, min(config.SHOT_SECONDS_MAX, seconds))
    budget = float(_arg_value(argv, "--budget", config.MAX_JOB_COST_USD))

    return JobOptions(
        shot_count=shots,
        shot_seconds=seconds,
        target_total_s=float(shots * seconds),
        languages=languages,
        consistency_mode=_arg_value(argv, "--consistency", config.CONSISTENCY_MODE),
        allow_degraded_output=not _flag(argv, "--no-degrade"),
        allow_degraded_shot=not _flag(argv, "--no-degrade"),
        cache_enabled=not _flag(argv, "--no-cache"),
        max_provider_attempts=config.VIDEO_MAX_ATTEMPTS,
        job_deadline_sec=config.JOB_DEADLINE_SEC,
        budget_usd=budget,
        qc_strict=_flag(argv, "--strict-qc"),
        bgm_enabled=not _flag(argv, "--no-bgm"),
        bgm_mode=config.BGM_MODE,
        subtitle_enabled=not _flag(argv, "--no-subtitle"),
        watermark_enabled=config.WATERMARK_ENABLED,
        watermark_text=config.WATERMARK_TEXT if config.WATERMARK_ENABLED else "",
        output_mode=config.OUTPUT_MODE,
        provider="mock" if _flag(argv, "--dry-run") else config.VIDEO_PROVIDER,
    )


def run_plan_only(theme: str, options: JobOptions):
    """只生成文化知识 + 结构化分镜，不调用视频/图片生成。"""
    FileManager.init_directories()
    job_id = FileManager.new_job_id()
    logger.info("═" * 60)
    logger.info("Plan Only：%s  job_id=%s  镜头=%d  语种=%s",
                theme, job_id, options.shot_count, ",".join(options.languages))
    logger.info("═" * 60)

    kb = CultureKnowledgeBase()
    knowledge = kb.retrieve(theme)
    logger.info("文化知识：%s (matched=%s, facts=%d)",
                knowledge.display_name, knowledge.matched, len(knowledge.key_facts))

    generator = StoryboardGenerator(knowledge_base=kb)
    storyboard = generator.generate(theme, options, job_id, knowledge)
    knowledge_path, storyboard_path = generator.save(storyboard, knowledge, job_id)

    logger.info("分镜生成完成：%d 镜，目标 %.1fs，needs_review=%s",
                len(storyboard.shots), storyboard.target_duration_s, storyboard.needs_review)
    logger.info("知识 → %s", knowledge_path)
    logger.info("分镜 → %s", storyboard_path)
    for shot in storyboard.shots:
        logger.info("  %s  %.1fs  %s  | %s", shot.shot_id, shot.duration_s,
                    shot.shot_size, shot.video_prompt[:80])
    return storyboard


def run_pipeline(theme: str, options: JobOptions | None = None):
    """使用镜头级 JobManager/Pipeline 生成动态镜头短片。

    等价于 Web 端创建任务并等待完成，便于在服务器上做验收/压测。
    """
    from jobs.manager import JobManager
    from jobs.store import JobStore

    options = options or parse_job_options(sys.argv)
    FileManager.init_directories()
    store = JobStore()
    manager = JobManager(store=store, workers=1)
    manager.start()
    try:
        job = manager.submit(theme, options=options, topic=theme)
        logger.info("任务已入队: %s", job.job_id)
        logger.info("  镜头: %d × %ds  语种: %s  Provider: %s",
                    options.shot_count, options.shot_seconds,
                    ",".join(options.languages), options.provider)
        terminal = {"succeeded", "partially_succeeded", "failed", "cancelled"}
        last_stage = ""
        while True:
            record = store.get_job(job.job_id)
            if record is None:
                logger.error("任务记录丢失: %s", job.job_id)
                return []
            if record.stage != last_stage:
                last_stage = record.stage
                logger.info("  [%s] %s  %.0f%%", record.stage,
                            record.status, record.progress)
            if record.status in terminal:
                break
            time.sleep(1)

        if record.status in {"succeeded", "partially_succeeded"}:
            logger.info("成片完成: %s（degraded=%s，成本 $%.2f）",
                        record.status, record.degraded, record.cost_usd)
            for path in record.output_files:
                logger.info("  ▶ %s", path)
            if record.degraded:
                logger.warning("降级原因: %s", "; ".join(record.degradation_reasons))
        else:
            logger.error("任务未完成: %s - %s", record.status, record.error_msg)
        return list(record.output_files)
    finally:
        manager.stop()


def start_web_server():
    """启动 Flask Web 服务器并在浏览器中打开结果页面。"""
    import os

    web_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
    if web_dir not in sys.path:
        sys.path.insert(0, web_dir)

    from web.app import app as flask_app
    from web.job_api import init_job_manager

    # 启动即恢复上次残留的 queued/running 任务
    init_job_manager()

    host = "127.0.0.1"
    port = 5000

    def run_server():
        flask_app.run(host=host, port=port, debug=False, use_reloader=False)

    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    # 等待服务器就绪
    import requests
    for _ in range(10):
        try:
            requests.get(f"http://{host}:{port}/", timeout=1)
            break
        except Exception:
            time.sleep(0.5)

    url = f"http://{host}:{port}"
    logger.info("")
    logger.info("╔══════════════════════════════════════════════════════════════╗")
    logger.info("║  🌐 Web 客户端已启动: %s", url)
    logger.info("║  浏览器将自动打开，如未打开请手动访问上方地址")
    logger.info("╚══════════════════════════════════════════════════════════════╝")
    logger.info("按 Ctrl+C 退出服务器")

    webbrowser.open(url)

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logger.info("服务器已停止。")


def main():
    """入口：默认启动 Web 客户端；--cli 模式直接跑流水线。"""
    print("╔══════════════════════════════════════════════════════════════╗")
    print("║  基于生成式AI的多语种中国文化短视频创作系统  V3.0          ║")
    print("╚══════════════════════════════════════════════════════════════╝")
    print()

    # ---- 解析命令行 ----
    if "--plan-only" in sys.argv:
        theme = (_arg_value(sys.argv, "--cli") or _arg_value(sys.argv, "--theme")
                 or config.FALLBACK_THEME)
        print(f"  ▶ Plan Only 模式，主题: {theme}")
        run_plan_only(theme, parse_job_options(sys.argv))
        return

    if "--cli" in sys.argv:
        # 命令行模式: python main.py --cli 嫦娥
        idx = sys.argv.index("--cli")
        theme = sys.argv[idx + 1] if idx + 1 < len(sys.argv) else "中国茶文化"
        print(f"  ▶ 命令行模式，主题: {theme}")
        run_pipeline(theme, parse_job_options(sys.argv))
        # 跑完后也启动 Web，方便查看结果
        if "--no-web" not in sys.argv:
            start_web_server()
        return

    # ---- 默认：直接启动 Web 客户端 ----
    print("  ▶ Web 客户端模式")
    print("  ▶ 浏览器打开后，在页面中输入主题即可开始创作")
    print()
    start_web_server()


if __name__ == "__main__":
    main()
