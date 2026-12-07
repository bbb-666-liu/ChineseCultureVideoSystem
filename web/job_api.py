"""
web/job_api.py — 镜头级视频任务的 Web API

- POST /api/jobs                    创建任务（202 + job_id）
- GET  /api/jobs                    当前用户任务列表
- GET  /api/jobs/<id>               状态/镜头/成本/QC/videos
- GET  /api/jobs/<id>/events        SSE（按 seq 断线补发）
- POST /api/jobs/<id>/retry         重试失败镜头或断点续跑
- POST /api/jobs/<id>/cancel        取消任务
- GET  /api/jobs/<id>/artifacts     分镜/知识/QC/manifest
- GET  /api/jobs/<id>/storyboard    分镜
- POST /api/generate                兼容旧前端的 SSE 入口

JobManager 在首次请求时启动，任务在后台线程执行，不依赖 HTTP 连接。
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

from flask import Blueprint, Response, jsonify, request, send_file
from flask_login import current_user, login_required

import config
from core.errors import JobCancelledError
from core.models import JobOptions
from jobs.manager import JobManager
from jobs.store import JobStore
from utils.file_manager import FileManager

logger = logging.getLogger(__name__)

job_bp = Blueprint("jobs", __name__)

_TERMINAL = {"succeeded", "partially_succeeded", "failed", "cancelled"}
_LANG_RE = re.compile(r"_([a-z]{2})_[A-Za-z0-9]+\.mp4$")

_manager: JobManager | None = None
_manager_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Manager / 完成回调
# ---------------------------------------------------------------------------

def get_manager() -> JobManager:
    global _manager
    if _manager is None:
        with _manager_lock:
            if _manager is None:
                from web.admin_models import init_admin_db
                init_admin_db()
                _manager = JobManager(on_finish=_on_job_finished)
                _manager.start()
    return _manager


def init_job_manager() -> JobManager:
    """供 main.py / Flask 启动时显式初始化。"""
    return get_manager()


def _on_job_finished(job_id: str, result: dict) -> None:
    """任务完成后同步 tasks / reviews / videos（幂等）。"""
    try:
        from web.admin_models import TaskManager, ReviewManager, init_admin_db
        from web.models import Video, User

        init_admin_db()
        store = get_manager().store
        job = store.get_job(job_id)
        if not job:
            return
        task = TaskManager.get_by_job_id(job_id)
        if not task:
            return
        if task.get("status") == "success":
            return

        if job.status in {"succeeded", "partially_succeeded"}:
            outputs = [p for p in job.output_files if os.path.isfile(p)]
            duration = _timeline_duration(job.artifacts_dir)
            total_size = sum(os.path.getsize(p) for p in outputs) / (1024 * 1024)
            names = ", ".join(os.path.basename(p) for p in outputs)
            note = ""
            if job.degraded:
                note = "degraded: " + "; ".join(job.degradation_reasons[:6])
            TaskManager.finish(task["id"], "success", duration, total_size, names,
                               error_msg=note)
            review_id = ReviewManager.submit(
                task["id"], job.user_id, job.username, job.keyword,
                video_file=names,
            )
            for path in outputs:
                filename = os.path.basename(path)
                match = _LANG_RE.search(filename)
                Video.register(
                    job.user_id, job.username, filename, theme=job.keyword,
                    lang=match.group(1) if match else "",
                    size_mb=round(os.path.getsize(path) / (1024 * 1024), 1),
                    review_id=review_id, status="private", job_id=job.job_id,
                )
            try:
                User.increment_generations(job.user_id)
            except Exception:
                logger.debug("增加用户生成次数失败", exc_info=True)
        else:
            TaskManager.finish(task["id"], "failed",
                               error_msg=(job.error_msg or job.status)[:500])
    except Exception:
        logger.exception("任务完成回调失败: %s", job_id)


def _timeline_duration(artifacts_dir: str) -> float:
    if not artifacts_dir:
        return 0.0
    timeline_dir = os.path.join(artifacts_dir, "timeline")
    best = 0.0
    if os.path.isdir(timeline_dir):
        for name in os.listdir(timeline_dir):
            if not name.endswith(".timeline.json"):
                continue
            data = FileManager.read_json(os.path.join(timeline_dir, name), default={})
            try:
                best = max(best, float((data or {}).get("total_duration_s") or 0))
            except (TypeError, ValueError):
                pass
    return round(best, 2)


# ---------------------------------------------------------------------------
# 参数与权限
# ---------------------------------------------------------------------------

def _as_int(value, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def _as_float(value, default: float, lo: float, hi: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def _options_from_data(data: dict) -> JobOptions:
    langs = [lc for lc in (data.get("langs") or list(config.LANGUAGES))
             if lc in config.LANGUAGES]
    provider = (data.get("provider") or "").strip()
    if data.get("dry_run"):
        provider = "mock"
    shot_count = _as_int(data.get("shots"), config.SHOT_COUNT_DEFAULT,
                         config.SHOT_COUNT_MIN, config.SHOT_COUNT_MAX)
    shot_seconds = _as_int(data.get("seconds"), config.SHOT_SECONDS_DEFAULT,
                           config.SHOT_SECONDS_MIN, config.SHOT_SECONDS_MAX)
    options = JobOptions(
        shot_count=shot_count,
        shot_seconds=shot_seconds,
        target_total_s=_as_float(data.get("target_total_s"),
                                 float(shot_count * shot_seconds), 10.0, 60.0),
        languages=langs or ["zh"],
        consistency_mode=data.get("consistency_mode") or config.CONSISTENCY_MODE,
        allow_degraded_output=bool(data.get("allow_degraded", True)),
        allow_degraded_shot=bool(data.get("allow_degraded", True)),
        cache_enabled=bool(data.get("cache", config.CACHE_ENABLED)),
        budget_usd=_as_float(data.get("budget"), config.MAX_JOB_COST_USD,
                             0.0, config.MAX_JOB_COST_USD * 4),
        qc_strict=bool(data.get("qc_strict", config.QC_STRICT)),
        bgm_enabled=bool(data.get("bgm", config.BGM_ENABLED)),
        bgm_mode=data.get("bgm_mode") or "procedural",
        subtitle_enabled=bool(data.get("subtitle", True)),
        watermark_enabled=bool(data.get("watermark_enabled", False)),
        watermark_text=(data.get("watermark_text") or "")[:60],
        provider=provider or config.VIDEO_PROVIDER,
        tts_first=bool(data.get("tts_first", True)),
    )
    return options


def _create_job(data: dict):
    """返回 (job, task_id, error, status_code)。"""
    if not config.VIDEO_GENERATION_ENABLED:
        return None, None, "视频生成已临时关闭", 503

    can_gen, reason = current_user.can_generate()
    if not can_gen:
        return None, None, reason, 403

    theme = (data.get("theme") or "").strip()
    if not theme:
        return None, None, "请输入创作主题", 400

    from utils.sensitive_checker import check_theme
    ok, error = check_theme(theme)
    if not ok:
        return None, None, error, 403

    options = _options_from_data(data)
    from web.admin_models import TaskManager, init_admin_db
    init_admin_db()
    langs_str = " / ".join(config.LANGUAGES[lc] for lc in options.languages)
    task_id = TaskManager.create(current_user.id, current_user.username, theme,
                                 languages=langs_str)
    try:
        job = get_manager().submit(
            theme, user_id=current_user.id, username=current_user.username,
            options=options, topic=theme,
        )
    except Exception as exc:
        TaskManager.finish(task_id, "failed", error_msg=str(exc)[:500])
        logger.exception("创建任务失败")
        return None, task_id, f"创建任务失败: {exc}", 500
    TaskManager.set_job_id(task_id, job.job_id)
    return job, task_id, "", 202


def _authorized(job_raw: dict) -> bool:
    return bool(current_user.is_admin or job_raw.get("user_id") == current_user.id)


def _videos_for_job(job_raw: dict) -> list[dict]:
    videos = []
    for path in job_raw.get("output_files") or []:
        if not os.path.isfile(path):
            continue
        filename = os.path.basename(path)
        match = _LANG_RE.search(filename)
        videos.append({
            "filename": filename,
            "lang": match.group(1) if match else "",
            "size_mb": round(os.path.getsize(path) / (1024 * 1024), 1),
            "url": f"/api/video/{filename}",
            "status": "private",
            "degraded": bool(job_raw.get("degraded")),
        })
    return videos


def _public_job(job_raw: dict) -> dict:
    payload = dict(job_raw)
    for key in ("options_json", "config_snapshot_json", "output_files_json",
                "artifacts_dir"):
        payload.pop(key, None)
    payload["videos"] = _videos_for_job(job_raw)
    return payload


def _public_event(payload: dict) -> dict:
    clean = dict(payload or {})
    if isinstance(clean.get("outputs"), list):
        clean["outputs"] = [os.path.basename(p) for p in clean["outputs"]]
    if isinstance(clean.get("output"), str) and clean["output"]:
        clean["output"] = os.path.basename(clean["output"])
    if isinstance(clean.get("manifest"), str) and clean["manifest"]:
        clean["manifest"] = os.path.basename(clean["manifest"])
    clean.pop("artifacts_dir", None)
    return clean


# ---------------------------------------------------------------------------
# 公开签名资源（供视频 Provider 读取关键帧/参考图，无需登录）
# ---------------------------------------------------------------------------

@job_bp.route("/api/public/assets/<token>/<path:relpath>", methods=["GET"])
def public_asset(token: str, relpath: str):
    from modules.video.asset_publisher import AssetPublisher, resolve_local

    relpath = relpath.replace("\\", "/")
    if not AssetPublisher().verify(token, relpath):
        return jsonify({"error": "资源链接无效或已过期"}), 403
    path = resolve_local(relpath)
    if not path:
        return jsonify({"error": "资源不存在"}), 404
    return send_file(path, conditional=True, max_age=config.PUBLIC_ASSET_TTL)


# ---------------------------------------------------------------------------
# REST API
# ---------------------------------------------------------------------------

@job_bp.route("/api/jobs", methods=["POST"])
@login_required
def create_job():
    data = request.get_json(silent=True) or {}
    job, _, error, status = _create_job(data)
    if error:
        return jsonify({"error": error}), status
    return jsonify({
        "job_id": job.job_id,
        "status": job.status,
        "estimated_cost_usd": job.estimated_cost_usd,
        "events_url": f"/api/jobs/{job.job_id}/events",
    }), 202


@job_bp.route("/api/jobs", methods=["GET"])
@login_required
def list_jobs():
    store = get_manager().store
    status = request.args.get("status") or None
    limit = int(request.args.get("limit") or 30)
    offset = int(request.args.get("offset") or 0)
    rows = store.list_jobs(user_id=current_user.id, status=status,
                           limit=limit, offset=offset)
    items = []
    for row in rows:
        item = _public_job(row)
        item.pop("shots", None)
        items.append(item)
    return jsonify({"items": items, "count": len(items)})


@job_bp.route("/api/jobs/<job_id>", methods=["GET"])
@login_required
def get_job(job_id: str):
    store = get_manager().store
    raw = store.get_job_raw(job_id)
    if not raw:
        return jsonify({"error": "任务不存在"}), 404
    if not _authorized(raw):
        return jsonify({"error": "无权访问该任务"}), 403
    payload = _public_job(raw)
    payload["shots"] = store.list_shot_jobs(job_id)
    payload["costs"] = store.cost_summary(job_id)
    payload["last_event_seq"] = store.last_event_seq(job_id)
    if raw.get("qc_report_id"):
        payload["qc"] = store.get_qc(raw["qc_report_id"])
    return jsonify(payload)


@job_bp.route("/api/jobs/<job_id>/events", methods=["GET"])
@login_required
def job_events(job_id: str):
    store = get_manager().store
    raw = store.get_job_raw(job_id)
    if not raw:
        return jsonify({"error": "任务不存在"}), 404
    if not _authorized(raw):
        return jsonify({"error": "无权访问该任务"}), 403
    last_event_id = (request.args.get("after_seq")
                     or request.args.get("last_event_id")
                     or request.headers.get("Last-Event-ID") or 0)
    try:
        last = max(0, int(last_event_id))
    except (TypeError, ValueError):
        last = 0

    def generate():
        nonlocal last
        idle_since = time.monotonic()
        while True:
            events = store.get_events(job_id, after_seq=last, limit=200)
            if events:
                idle_since = time.monotonic()
                for event in events:
                    last = event["seq"]
                    payload = _public_event(event.get("payload") or {})
                    yield (f"id: {event['seq']}\nevent: {event['event_type']}\n"
                           f"data: {json.dumps(payload, ensure_ascii=False)}\n\n")
            current = store.get_job_raw(job_id)
            if not current:
                yield "event: error\ndata: {\"error\": \"任务不存在\"}\n\n"
                return
            if current.get("status") in _TERMINAL and not events:
                if time.monotonic() - idle_since >= 1.0:
                    payload = _public_job(current)
                    yield ("event: job\n"
                           f"data: {json.dumps(payload, ensure_ascii=False)}\n\n")
                    return
            elif current.get("status") in _TERMINAL and events:
                idle_since = time.monotonic()
            yield ": ping\n\n"
            time.sleep(1.0)

    return Response(generate(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    })


@job_bp.route("/api/jobs/<job_id>/retry", methods=["POST"])
@login_required
def retry_job(job_id: str):
    store = get_manager().store
    raw = store.get_job_raw(job_id)
    if not raw:
        return jsonify({"error": "任务不存在"}), 404
    if not _authorized(raw):
        return jsonify({"error": "无权访问该任务"}), 403
    data = request.get_json(silent=True) or {}
    indices = data.get("shot_indices") or data.get("shots")
    if indices is not None:
        try:
            indices = [int(x) for x in indices]
        except (TypeError, ValueError):
            return jsonify({"error": "shot_indices 必须是整数数组"}), 400
    ok = get_manager().retry(job_id, indices)
    if not ok:
        return jsonify({"error": "当前状态不可重试"}), 409
    return jsonify({"ok": True, "job_id": job_id}), 202


@job_bp.route("/api/jobs/<job_id>/cancel", methods=["POST"])
@login_required
def cancel_job(job_id: str):
    store = get_manager().store
    raw = store.get_job_raw(job_id)
    if not raw:
        return jsonify({"error": "任务不存在"}), 404
    if not _authorized(raw):
        return jsonify({"error": "无权访问该任务"}), 403
    ok = get_manager().cancel(job_id)
    return jsonify({"ok": ok}), 202 if ok else 409


def _load_artifact(job_id: str, name: str):
    raw = get_manager().store.get_job_raw(job_id)
    if not raw:
        return None, (jsonify({"error": "任务不存在"}), 404)
    if not _authorized(raw):
        return None, (jsonify({"error": "无权访问该任务"}), 403)
    path = FileManager.job_path(job_id, name)
    data = FileManager.read_json(path, default=None)
    if data is None:
        return None, (jsonify({"error": "产物不存在"}), 404)
    return data, None


@job_bp.route("/api/jobs/<job_id>/storyboard", methods=["GET"])
@login_required
def get_storyboard(job_id: str):
    data, error = _load_artifact(job_id, "storyboard.json")
    return error if error else jsonify(data)


@job_bp.route("/api/jobs/<job_id>/artifacts", methods=["GET"])
@login_required
def get_artifacts(job_id: str):
    raw = get_manager().store.get_job_raw(job_id)
    if not raw:
        return jsonify({"error": "任务不存在"}), 404
    if not _authorized(raw):
        return jsonify({"error": "无权访问该任务"}), 403
    result = {"job": _public_job(raw),
              "shots": get_manager().store.list_shot_jobs(job_id)}
    for name in ("storyboard.json", "knowledge.json", "manifest.json", "provenance.json"):
        path = FileManager.job_path(job_id, name)
        if os.path.isfile(path):
            result[name.replace(".json", "")] = FileManager.read_json(path, default={})
    qc_path = FileManager.job_path(job_id, "qc", "qc.json")
    if os.path.isfile(qc_path):
        result["qc"] = FileManager.read_json(qc_path, default={})
    return jsonify(result)


# ---------------------------------------------------------------------------
# 旧前端兼容：POST /api/generate 以 SSE 返回
# ---------------------------------------------------------------------------

_STAGE_MODULE = {
    "intake": "text", "knowledge": "text", "storyboard": "text",
    "prepare": "tts", "shots": "image",
    "timeline": "video", "compose": "video", "qc": "video",
    "publish": "video", "done": "video",
}

_STAGE_DETAIL = {
    "knowledge": "正在检索文化知识...",
    "storyboard": "正在生成结构化分镜...",
    "prepare": "正在逐镜合成配音...",
    "shots": "正在逐镜生成动态视频...",
    "timeline": "正在构建时间线...",
    "compose": "正在剪辑合成...",
    "qc": "正在质量检查...",
    "publish": "正在输出成片...",
}


def legacy_generate_response():
    data = request.get_json(silent=True) or {}
    job, task_id, error, status = _create_job(data)
    if error:
        return jsonify({"error": error}), status
    return Response(_legacy_stream(job.job_id), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache",
                             "Connection": "keep-alive",
                             "X-Accel-Buffering": "no"})


def _legacy_stream(job_id: str):
    store = get_manager().store
    last = 0
    start = time.monotonic()
    emitted_stage = ""
    terminal_sent = False
    idle_since = time.monotonic()

    def sse(event: str, payload: dict) -> str:
        return (f"event: {event}\n"
                f"data: {json.dumps(payload, ensure_ascii=False)}\n\n")

    while True:
        events = store.get_events(job_id, after_seq=last, limit=200)
        if events:
            idle_since = time.monotonic()
            for event in events:
                last = event["seq"]
                etype = event["event_type"]
                payload = event.get("payload") or {}
                if etype == "stage":
                    stage = payload.get("stage", "")
                    if stage and stage != emitted_stage:
                        emitted_stage = stage
                        module = _STAGE_MODULE.get(stage, "video")
                        yield sse("progress", {
                            "module": module, "status": "running",
                            "detail": _STAGE_DETAIL.get(stage, stage),
                        })
                elif etype == "tts":
                    yield sse("log", f"[配音] {payload.get('lang', '')} "
                                      f"{payload.get('shot_id', '')} "
                                      f"{payload.get('duration_s', 0)}s")
                elif etype == "shot":
                    status = payload.get("status")
                    if status in {"succeeded", "cached", "degraded", "failed"}:
                        tag = "WARN" if status == "degraded" else (
                            "ERROR" if status == "failed" else "INFO")
                        yield sse("log", f"[{tag}] 镜头 {payload.get('shot_id')} "
                                          f"→ {status}")
                elif etype in {"qc", "publish"}:
                    yield sse("log", f"[成片] {_STAGE_DETAIL.get(emitted_stage, emitted_stage)} 完成")
                elif etype == "failed":
                    yield sse("progress", {"module": "video", "status": "error",
                                           "detail": payload.get("message", "任务失败")})
                    yield sse("log", f"[错误] {payload.get('message', '任务失败')}")

        current = store.get_job_raw(job_id)
        if not current:
            yield sse("progress", {"module": "video", "status": "error",
                                   "detail": "任务不存在"})
            return

        if current.get("status") in _TERMINAL and not events:
            if time.monotonic() - idle_since >= 0.8 and not terminal_sent:
                terminal_sent = True
                videos = _videos_for_job(current)
                elapsed = round(time.monotonic() - start, 1)
                for module in ("text", "image", "tts", "video"):
                    yield sse("progress", {"module": module, "status": "done",
                                           "detail": ""})
                if current["status"] in {"succeeded", "partially_succeeded"}:
                    yield sse("log", f"[系统] 全部流程完成！耗时: {elapsed} 秒")
                    yield sse("finish", {
                        "theme": current.get("keyword", ""),
                        "languages": len({v["lang"] for v in videos if v["lang"]}),
                        "images": 0,
                        "audio": 0,
                        "videos": len(videos),
                        "elapsed": elapsed,
                        "degraded": bool(current.get("degraded")),
                        "cost_usd": current.get("cost_usd", 0),
                        "job_id": job_id,
                        "video_list": videos,
                    })
                else:
                    yield sse("log", f"[错误] {current.get('error_msg') or current['status']}")
                    yield sse("progress", {"module": "video", "status": "error",
                                           "detail": current.get("error_msg", "")})
                return

        yield ": ping\n\n"
        time.sleep(1.0)
