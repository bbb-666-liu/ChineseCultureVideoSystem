"""
================================================================================
  web/app.py — Flask Web 后端
  基于生成式AI实现多语种中国文化短视频创作系统
  版本: V3.0 (Web版 + 用户认证)
================================================================================

  提供 REST API + SSE 实时日志推送，驱动四大模块流水线。
  集成 Flask-Login 用户认证，保护敏感路由。

  启动方式:
    python web/app.py
    浏览器打开 http://127.0.0.1:5000
"""

import sys
import os
import json
import time
import threading
import queue
import logging
from io import StringIO

# 将项目根目录加入 Python 路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flask import Flask, render_template, request, Response, send_from_directory, jsonify
from flask_login import LoginManager, login_required, current_user
import config

app = Flask(__name__)
app.secret_key = config.SECRET_KEY
app.config['TEMPLATES_AUTO_RELOAD'] = True
app.jinja_env.auto_reload = True

# ---- Flask-Login 初始化 ----
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "auth.login"
login_manager.login_message = "请先登录"
login_manager.login_message_category = "info"

@login_manager.user_loader
def load_user(user_id):
    from web.models import User
    return User.find_by_id(int(user_id))

# ---- 注册认证蓝图 ----
from web.auth import auth_bp
app.register_blueprint(auth_bp)

# ---- 注册管理员蓝图 ----
from web.admin_api import admin_bp
app.register_blueprint(admin_bp)

# ---- 注册任务队列蓝图（镜头级视频生成） ----
from web.job_api import job_bp
app.register_blueprint(job_bp)

# ---- 初始化数据库 ----
from web.models import init_db
init_db()

# ============================================================
# 日志捕获器 — 拦截 logging 输出并通过队列转发给 SSE
# ============================================================
class QueueHandler(logging.Handler):
    """将日志记录放入队列，供 SSE 流读取。"""
    def __init__(self, log_queue):
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record):
        msg = self.format(record)
        self.log_queue.put(msg)


# ============================================================
# SSE 流式推送
# ============================================================
def sse_event(event_type: str, data: str) -> str:
    """构造一条 SSE 事件消息。"""
    return f"event: {event_type}\ndata: {data}\n\n"


# ============================================================
# 页面路由
# ============================================================
@app.route("/")
@login_required
def index():
    """主页 — 中国风 Web 客户端。"""

    # ★ 管理员直接进入后台
    if current_user.is_admin:
        from flask import redirect as _redirect, url_for as _url_for
        return _redirect(_url_for("admin.admin_panel"))

    # ★ 被封禁用户重定向到登录页
    if current_user.is_banned:
        from flask_login import logout_user
        logout_user()
        from flask import flash as f_flash
        f_flash(f"账号已被封禁: {current_user.ban_reason or '请联系管理员'}", "error")
        return redirect(url_for("auth.login"))
    return render_template("index.html")


# ============================================================
# API: 列出已生成的视频
# ============================================================
@app.route("/api/videos")
@login_required
def list_videos():
    """列出当前用户拥有的视频文件。"""
    from web.models import Video
    output_dir = config.OUTPUT_DIR
    user_files = Video.get_user_video_filenames(current_user.id)
    videos = []
    if os.path.exists(output_dir):
        for f in os.listdir(output_dir):
            if f.endswith(".mp4") and f in user_files:
                fpath = os.path.join(output_dir, f)
                size_mb = os.path.getsize(fpath) / (1024 * 1024)
                status = Video.get_status(f)
                videos.append({
                    "filename": f,
                    "size_mb": round(size_mb, 1),
                    "url": f"/api/video/{f}",
                    "status": status,
                })
    # ★ 按文件修改时间降序排列（最新生成的视频在顶部）
    videos.sort(key=lambda v: os.path.getmtime(os.path.join(output_dir, v["filename"])), reverse=True)
    return jsonify(videos)


# ============================================================
# API: 下载/预览视频
# ============================================================
def _can_serve_video(filename: str) -> bool:
    """仅允许本人、管理员或已公开（创作广场）的视频。"""
    if ".." in filename or "/" in filename or "\\" in filename:
        return False
    if current_user.is_admin:
        return True
    from web.models import Video
    if Video.get_status(filename) == "public":
        return True
    return filename in Video.get_user_video_filenames(current_user.id)


@app.route("/api/video/<filename>")
@login_required
def serve_video(filename):
    """提供视频文件的下载/流式播放（含归属校验）。"""
    if not _can_serve_video(filename):
        return jsonify({"error": "无权访问该视频"}), 403
    return send_from_directory(config.OUTPUT_DIR, filename, as_attachment=False)


# ============================================================
# API: 视频缩略图
# ============================================================
@app.route("/api/thumbnail/<filename>")
@login_required
def serve_thumbnail(filename):
    """返回视频对应的 JPG 封面缩略图；不存在则返回 404。"""
    # 路径遍历保护
    if ".." in filename or "/" in filename or "\\" in filename:
        return jsonify({"error": "非法文件名"}), 400
    if not _can_serve_video(filename):
        return jsonify({"error": "无权访问该缩略图"}), 403
    return send_from_directory(config.OUTPUT_DIR, filename, as_attachment=False)


# ============================================================
# API: 删除视频
# ============================================================
@app.route("/api/video/<filename>", methods=["DELETE"])
@login_required
def delete_video(filename):
    """删除指定视频文件（仅允许删除自己的视频）。"""
    # 路径遍历保护
    if ".." in filename or "/" in filename or "\\" in filename:
        return jsonify({"ok": False, "error": "非法文件名"}), 400
    filepath = os.path.join(config.OUTPUT_DIR, filename)
    if not os.path.exists(filepath):
        return jsonify({"ok": False, "error": "文件不存在"}), 404
    try:
        os.remove(filepath)
        # 同时删除数据库记录
        from web.models import Video
        Video.delete(filename)
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ============================================================
# API: 查看文案
# ============================================================
@app.route("/api/texts")
@login_required
def list_texts():
    """列出 text/ 目录下的所有文案文件及其内容。"""
    text_dir = config.TEXT_DIR
    texts = []
    if os.path.exists(text_dir):
        for f in sorted(os.listdir(text_dir)):
            if f.endswith(".txt"):
                fpath = os.path.join(text_dir, f)
                with open(fpath, "r", encoding="utf-8") as tf:
                    content = tf.read()
                # 从文件名解析语言代码
                # 格式: 主题_lang.txt
                parts = f.rsplit(".", 1)[0].rsplit("_", 1)
                lang_code = parts[-1] if len(parts) > 1 else "??"
                lang_name = config.LANGUAGES.get(lang_code, lang_code)
                texts.append({
                    "filename": f,
                    "lang_code": lang_code,
                    "lang_name": lang_name,
                    "content": content,
                    "char_count": len(content),
                })
    return jsonify(texts)


# ============================================================
# API: 任务历史
# ============================================================
@app.route("/api/history")
@login_required
def list_history():
    """从 output/ 目录扫描历史任务摘要。"""
    output_dir = config.OUTPUT_DIR
    tasks_map = {}  # key: theme, value: {videos, texts, images}

    if os.path.exists(output_dir):
        for f in os.listdir(output_dir):
            if not f.endswith(".mp4"):
                continue
            # 文件名: 主题_lang.mp4
            parts = f.rsplit(".", 1)[0].rsplit("_", 1)
            if len(parts) < 2:
                continue
            theme = parts[0]
            lang = parts[1]
            fpath = os.path.join(output_dir, f)
            size = os.path.getsize(fpath)
            mtime = os.path.getmtime(fpath)

            if theme not in tasks_map:
                tasks_map[theme] = {"theme": theme, "videos": [], "total_size": 0, "updated": mtime}
            tasks_map[theme]["videos"].append({"lang": lang, "filename": f, "size_mb": round(size/(1024*1024), 1)})
            tasks_map[theme]["total_size"] += size
            tasks_map[theme]["updated"] = max(tasks_map[theme]["updated"], mtime)

    # 补全语种信息
    history = []
    for t in tasks_map.values():
        t["count"] = len(t["videos"])
        t["success"] = sum(1 for v in t["videos"] if t.get("failed", False) is False)
        t["total_size_mb"] = round(t["total_size"] / (1024*1024), 1)
        t["updated_str"] = __import__("datetime").datetime.fromtimestamp(t["updated"]).strftime("%m-%d %H:%M")
        history.append(t)

    history.sort(key=lambda x: x["updated"], reverse=True)
    return jsonify(history)


# ============================================================
# API: 数据统计
# ============================================================
@app.route("/api/stats")
@login_required
def get_stats():
    """聚合 output/ 目录生成统计数据。"""
    output_dir = config.OUTPUT_DIR
    lang_count = {lc: 0 for lc in config.LANGUAGES}
    theme_count = {}
    total_videos = 0
    today_count = 0
    today_str = __import__("datetime").datetime.now().strftime("%Y-%m-%d")

    if os.path.exists(output_dir):
        for f in os.listdir(output_dir):
            if not f.endswith(".mp4"):
                continue
            total_videos += 1
            parts = f.rsplit(".", 1)[0].rsplit("_", 1)
            if len(parts) < 2:
                continue
            theme = parts[0]
            lang = parts[1]
            lang_count[lang] = lang_count.get(lang, 0) + 1
            theme_count[theme] = theme_count.get(theme, 0) + 1
            fpath = os.path.join(output_dir, f)
            mtime = os.path.getmtime(fpath)
            mdate = __import__("datetime").datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")
            if mdate == today_str:
                today_count += 1

    # 成功率 = 有产出视频的主题数 / 总主题数 × 100
    success_rate = round((len(theme_count) / max(len(theme_count), 1)) * 100) if theme_count else 0

    return jsonify({
        "total_tasks": len(theme_count),
        "total_videos": total_videos,
        "success_rate": success_rate,
        "today": today_count,
        "lang_dist": lang_count,
        "theme_dist": theme_count,
    })


# ============================================================
# API: 公告 — 用户端获取生效公告
# ============================================================
@app.route("/api/announcements/active")
@login_required
def active_announcements():
    """返回当前生效的公告列表，供普通用户登录后弹窗展示。"""
    from web.admin_models import get_admin_db
    conn = get_admin_db()
    rows = conn.execute(
        "SELECT * FROM announcements WHERE is_active=1 ORDER BY id DESC LIMIT 3"
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ============================================================
# API: 收藏夹
# ============================================================
@app.route("/api/favorites")
@login_required
def list_favorites():
    """获取当前用户的收藏列表。"""
    from web.models import Favorite
    favs = Favorite.list_by_user(current_user.id)
    return jsonify(favs)


@app.route("/api/favorites/filenames")
@login_required
def favorited_filenames():
    """获取当前用户已收藏的文件名集合（用于标记视频卡片）。"""
    from web.models import Favorite
    names = Favorite.get_favorited_filenames(current_user.id)
    return jsonify(list(names))


@app.route("/api/favorites", methods=["POST"])
@login_required
def add_favorite():
    """收藏一个视频。"""
    data = request.get_json() or {}
    filename = data.get("filename", "").strip()
    if not filename:
        return jsonify({"ok": False, "error": "缺少文件名"}), 400
    from web.models import Favorite
    ok = Favorite.add(
        current_user.id, filename,
        theme=data.get("theme", ""),
        lang=data.get("lang", ""),
        size_mb=data.get("size_mb", 0),
    )
    return jsonify({"ok": ok, "msg": "已收藏" if ok else "收藏失败（可能已存在）"})


@app.route("/api/favorites/<filename>", methods=["DELETE"])
@login_required
def remove_favorite(filename):
    """取消收藏一个视频。"""
    from web.models import Favorite
    Favorite.remove(current_user.id, filename)
    return jsonify({"ok": True, "msg": "已取消收藏"})


# ============================================================
# API: 创作广场
# ============================================================
@app.route("/api/square")
@login_required
def list_square():
    """创作广场 — 列出所有审核通过的公开视频。"""
    from web.models import Video
    page = request.args.get("page", 1, type=int)
    search = request.args.get("search", "").strip()
    result = Video.list_public(page=page, search=search)
    # 补充视频 URL
    for item in result["items"]:
        item["url"] = f"/api/video/{item['filename']}"
    return jsonify(result)


@app.route("/api/my-videos")
@login_required
def list_my_videos():
    """我的视频 — 列出当前用户的所有视频（含各状态）。"""
    from web.models import Video
    videos = Video.list_by_user(current_user.id)
    output_dir = config.OUTPUT_DIR
    for v in videos:
        fpath = os.path.join(output_dir, v["filename"])
        v["exists"] = os.path.exists(fpath)
        v["url"] = f"/api/video/{v['filename']}"
        if v["exists"]:
            v["size_mb"] = round(os.path.getsize(fpath) / (1024 * 1024), 1)
    return jsonify(videos)


@app.route("/api/square/submit", methods=["POST"])
@login_required
def submit_to_square():
    """用户将私密视频上传至创作广场（进入审核队列）。"""
    data = request.get_json() or {}
    filename = data.get("filename", "").strip()
    if not filename:
        return jsonify({"ok": False, "error": "缺少文件名"}), 400

    from web.models import Video
    status = Video.get_status(filename)
    if status not in ("private", "rejected"):
        return jsonify({"ok": False, "error": f"当前状态({status})不允许上传"}), 400

    # 创建审核记录
    from web.admin_models import ReviewManager, init_admin_db
    init_admin_db()
    theme = data.get("theme", "")
    lang = data.get("lang", "")
    review_id = ReviewManager.submit(
        0, current_user.id, current_user.username, theme or filename,
        video_file=filename, review_type="video")

    # 更新视频状态为 pending
    Video.set_status(filename, "pending")
    # 关联 review_id
    from web.models import get_db as _get_db
    conn = _get_db()
    conn.execute("UPDATE videos SET review_id=? WHERE filename=? AND user_id=?",
                 (review_id, filename, current_user.id))
    conn.commit()
    conn.close()

    return jsonify({"ok": True, "msg": "已提交审核，请等待管理员审核"})


@app.route("/api/square/delist", methods=["POST"])
@login_required
def delist_from_square():
    """用户将已公开的视频从创作广场下架。"""
    data = request.get_json() or {}
    filename = data.get("filename", "").strip()
    if not filename:
        return jsonify({"ok": False, "error": "缺少文件名"}), 400

    from web.models import Video
    status = Video.get_status(filename)
    if status != "public":
        return jsonify({"ok": False, "error": "只能下架已公开的视频"}), 400

    Video.set_status(filename, "private")
    return jsonify({"ok": True, "msg": "已下架，视频恢复为私密状态"})


# ============================================================
# API: 管理员 — 用户管理 (分页/搜索/封禁/限制)
# ============================================================
@app.route("/api/admin/users")
@login_required
def admin_list_users():
    """列出全部注册用户 (仅管理员, 支持分页和搜索)。"""
    if not current_user.is_admin:
        return jsonify({"error": "权限不足"}), 403
    from web.models import User
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 10, type=int)
    search = request.args.get("search", "", type=str)
    result = User.get_all_users(page=page, per_page=per_page, search=search)
    return jsonify(result)


@app.route("/api/admin/users/<int:user_id>/ban", methods=["POST"])
@login_required
def admin_ban_user(user_id):
    """封禁/解禁用户 (仅管理员)。"""
    if not current_user.is_admin:
        return jsonify({"error": "权限不足"}), 403
    if user_id == current_user.id:
        return jsonify({"ok": False, "error": "不能操作自己"}), 400
    from web.models import User
    data = request.get_json() or {}
    banned = data.get("banned", True)
    reason = data.get("reason", "")
    User.set_ban(user_id, banned, reason)
    action = "封禁" if banned else "解禁"
    return jsonify({"ok": True, "msg": f"已{action}该用户"})


@app.route("/api/admin/users/<int:user_id>/limit", methods=["POST"])
@login_required
def admin_set_limit(user_id):
    """设置用户生成次数限制 (仅管理员, -1 表示无限)。"""
    if not current_user.is_admin:
        return jsonify({"error": "权限不足"}), 403
    from web.models import User
    data = request.get_json() or {}
    max_gen = data.get("max_generations", -1)
    User.set_generation_limit(user_id, max_gen)
    msg = f"生成次数限制已设为 {max_gen} 次" if max_gen >= 0 else "已取消生成次数限制"
    return jsonify({"ok": True, "msg": msg})


@app.route("/api/admin/users/<int:user_id>", methods=["DELETE"])
@login_required
def admin_delete_user(user_id):
    """删除指定用户 (仅管理员, 不可删除自己)。"""
    if not current_user.is_admin:
        return jsonify({"error": "权限不足"}), 403
    if user_id == current_user.id:
        return jsonify({"ok": False, "error": "不能删除自己"}), 400
    from web.models import User
    User.delete_by_id(user_id)
    return jsonify({"ok": True})


@app.route("/api/admin/jobs")
@login_required
def admin_list_jobs():
    """镜头级任务监控（仅管理员）：状态、降级、QC、成本。"""
    if not current_user.is_admin:
        return jsonify({"error": "权限不足"}), 403
    from jobs.store import JobStore
    store = JobStore()
    limit = min(100, max(1, request.args.get("limit", 30, type=int)))
    offset = max(0, request.args.get("offset", 0, type=int))
    status = request.args.get("status") or None
    rows = store.list_jobs(status=status, limit=limit, offset=offset)
    items = []
    for row in rows:
        shots = store.list_shot_jobs(row["job_id"])
        qc = store.get_qc(row["qc_report_id"]) if row.get("qc_report_id") else None
        items.append({
            "job_id": row["job_id"],
            "user_id": row.get("user_id"),
            "username": row.get("username", ""),
            "keyword": row.get("keyword", ""),
            "status": row.get("status"),
            "stage": row.get("stage"),
            "progress": row.get("progress"),
            "degraded": bool(row.get("degraded")),
            "degradation_reasons": row.get("degradation_reasons") or [],
            "cost_usd": row.get("cost_usd"),
            "created_at": row.get("created_at"),
            "finished_at": row.get("finished_at"),
            "shot_total": len(shots),
            "shot_ok": sum(1 for s in shots if s.get("status") in
                           {"succeeded", "cached", "degraded"}),
            "shot_degraded": sum(1 for s in shots if s.get("degraded")),
            "shot_failed": sum(1 for s in shots if s.get("status") == "failed"),
            "qc_passed": None if qc is None else bool(qc.get("passed")),
            "qc_score": None if qc is None else qc.get("score"),
        })
    return jsonify({"items": items, "count": len(items), "limit": limit,
                    "offset": offset})


@app.route("/api/admin/costs")
@login_required
def admin_costs():
    """任务成本概览（仅管理员）。"""
    if not current_user.is_admin:
        return jsonify({"error": "权限不足"}), 403
    from jobs.store import JobStore
    days = request.args.get("days", 7, type=int)
    return jsonify(JobStore().cost_overview(days=days))


@app.route("/api/admin/providers")
@login_required
def admin_providers():
    """视频 Provider 健康与能力（仅管理员）。"""
    if not current_user.is_admin:
        return jsonify({"error": "权限不足"}), 403
    from modules.video.registry import get_provider
    items = []
    for name in ("agnes", "mock", "keyframe_motion"):
        try:
            provider = get_provider(name)
            health = provider.health()
            items.append({
                "name": name,
                "healthy": bool(health.healthy),
                "detail": health.detail,
                "capabilities": vars(provider.capabilities),
            })
        except Exception as exc:
            items.append({"name": name, "healthy": False,
                          "detail": str(exc), "capabilities": {}})
    return jsonify({"items": items, "default": config.VIDEO_PROVIDER,
                    "generation_enabled": bool(config.VIDEO_GENERATION_ENABLED)})


# ============================================================
# API: 生成视频流水线 (SSE 流式推送)
# ============================================================
@app.route("/api/generate", methods=["POST"])
@login_required
def generate_video():
    """兼容旧前端：创建镜头级任务，并以旧 SSE 格式转发进度。

    新前端应直接使用 POST /api/jobs + GET /api/jobs/<id>/events。
    """
    from web.job_api import legacy_generate_response
    return legacy_generate_response()


# ============================================================
# 启动入口
# ============================================================
if __name__ == "__main__":
    print("╔══════════════════════════════════════════════════════════════╗")
    print("║  基于生成式AI的多语种中国文化短视频创作系统  V2.0 (Web版) ║")
    print("╠══════════════════════════════════════════════════════════════╣")
    print("║  浏览器打开: http://127.0.0.1:5000                         ║")
    print("╚══════════════════════════════════════════════════════════════╝")
    app.run(host="0.0.0.0", port=5000, debug=False, threaded=True)
