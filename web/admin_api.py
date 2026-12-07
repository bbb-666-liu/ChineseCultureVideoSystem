"""
================================================================================
  web/admin_api.py — 管理员系统 API 蓝图 (V2)
  所有路由使用 @api_login_required (未登录返回JSON而非HTML重定向)
================================================================================
"""
import json, os, io, csv, re
from datetime import datetime
from functools import wraps
from flask import Blueprint, request, jsonify, render_template, Response
from flask_login import current_user

from web.models import User, get_db as get_user_db
from web.admin_models import (
    init_admin_db, TaskManager, ReviewManager, ViolationManager,
    ConfigManager, LogManager, AnnouncementManager,
)
import config

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def api_login_required(f):
    """登录+管理员权限检查 —— 始终返回 JSON。"""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated:
            return jsonify({"error": "请先登录"}), 401
        if not current_user.is_admin:
            return jsonify({"error": "权限不足"}), 403
        return f(*args, **kwargs)
    return decorated


def log_action(action, detail=""):
    try:
        LogManager.add(current_user.id, current_user.username, action, detail)
    except Exception:
        pass


# ============================================================
# 页面入口
# ============================================================
@admin_bp.route("/")
@api_login_required
def admin_panel():
    init_admin_db()
    return render_template("admin.html")


# ============================================================
# 用户管理
# ============================================================
@admin_bp.route("/api/users")
@api_login_required
def api_users():
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 15, type=int)
    search = request.args.get("search", "").strip()
    role = request.args.get("role", "")
    status = request.args.get("status", "")

    result = User.get_all_users(page=page, per_page=per_page, search=search,
                                role=role, status=status)
    return jsonify({"items": result["users"], "total": result["total"],
                    "page": page, "per_page": per_page})


@admin_bp.route("/api/users", methods=["POST"])
@api_login_required
def api_create_user():
    data = request.get_json() or {}
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()
    phone = data.get("phone", "").strip()
    is_admin = data.get("is_admin", False)
    max_gen = data.get("max_generations", -1)

    if not username or len(username) < 2:
        return jsonify({"ok": False, "error": "用户名至少2个字符"}), 400
    if not password or len(password) < 6:
        return jsonify({"ok": False, "error": "密码至少6位"}), 400
    if phone and not re.match(r"^\d{11}$", phone):
        return jsonify({"ok": False, "error": "手机号必须为11位数字"}), 400

    user, error = User.create(username, password, phone)
    if error:
        return jsonify({"ok": False, "error": error}), 400

    if is_admin or max_gen >= 0:
        conn = get_user_db()
        if is_admin:
            conn.execute("UPDATE users SET is_admin=1 WHERE id=?", (user.id,))
        if max_gen >= 0:
            conn.execute("UPDATE users SET max_generations=? WHERE id=?", (max_gen, user.id))
        conn.commit()
        conn.close()

    log_action("创建用户", f"username={username}")
    return jsonify({"ok": True, "msg": f"用户 {username} 创建成功"})


@admin_bp.route("/api/users/batch", methods=["POST"])
@api_login_required
def api_batch_users():
    if "file" in request.files:
        file = request.files["file"]
        try:
            import openpyxl
            wb = openpyxl.load_workbook(file)
            ws = wb.active
            created = 0
            for row in ws.iter_rows(min_row=2, values_only=True):
                if not row or not row[0]: continue
                username = str(row[0]).strip()
                password = str(row[1]).strip() if len(row) > 1 and row[1] else "123456"
                phone = str(row[2]).strip() if len(row) > 2 and row[2] else ""
                user, _ = User.create(username, password, phone)
                if user: created += 1
            log_action("批量导入用户", f"创建{created}个")
            return jsonify({"ok": True, "msg": f"成功创建 {created} 个用户"})
        except ImportError:
            return jsonify({"ok": False, "error": "需安装 openpyxl: pip install openpyxl"}), 400
        except Exception as e:
            return jsonify({"ok": False, "error": f"文件解析失败: {e}"}), 400

    data = request.get_json() or {}
    users_data = data.get("users", [])
    created = 0
    for u in users_data:
        user, _ = User.create(u.get("username", ""), u.get("password", "123456"), u.get("phone", ""))
        if user: created += 1
    log_action("批量导入用户", f"创建{created}个")
    return jsonify({"ok": True, "msg": f"成功创建 {created} 个用户"})


@admin_bp.route("/api/users/export")
@api_login_required
def api_export_users():
    users = User.get_all_users(page=1, per_page=10000)["users"]
    si = io.StringIO()
    cw = csv.writer(si)
    cw.writerow(["ID", "用户名", "手机号", "角色", "封禁", "封禁原因", "已用/最大生成次数", "注册时间"])
    for u in users:
        cw.writerow([u["id"], u["username"], u["phone"],
                      "管理员" if u["is_admin"] else "普通用户",
                      "是" if u["is_banned"] else "否", u["ban_reason"],
                      f"{u['generations_used']}/{u['max_generations']}", u["created_at"]])
    output = si.getvalue(); si.close()
    return Response(output, mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment;filename=users_{datetime.now().strftime('%Y%m%d')}.csv"})


@admin_bp.route("/api/users/<int:user_id>", methods=["PUT"])
@api_login_required
def api_update_user(user_id):
    data = request.get_json() or {}
    phone = data.get("phone", "").strip()

    # 手机号校验
    if phone and not re.match(r"^\d{11}$", phone):
        return jsonify({"ok": False, "error": "手机号必须为11位数字"}), 400

    # 密码长度校验
    if "password" in data and data["password"]:
        if len(data["password"]) < 6:
            return jsonify({"ok": False, "error": "密码至少6位"}), 400

    conn = get_user_db()
    if "phone" in data:
        conn.execute("UPDATE users SET phone=? WHERE id=?", (phone, user_id))
    if "password" in data and data["password"]:
        from werkzeug.security import generate_password_hash
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(data["password"]), user_id))
    if "is_admin" in data:
        conn.execute("UPDATE users SET is_admin=? WHERE id=?", (1 if data["is_admin"] else 0, user_id))
    if "max_generations" in data:
        conn.execute("UPDATE users SET max_generations=? WHERE id=?", (data["max_generations"], user_id))
    if "generations_used" in data:
        conn.execute("UPDATE users SET generations_used=? WHERE id=?", (data["generations_used"], user_id))
    conn.commit(); conn.close()
    log_action("编辑用户", f"user_id={user_id}")
    return jsonify({"ok": True, "msg": "用户信息已更新"})


@admin_bp.route("/api/users/<int:user_id>/ban", methods=["POST"])
@api_login_required
def api_ban_user(user_id):
    if user_id == current_user.id:
        return jsonify({"ok": False, "error": "不能操作自己"}), 400
    data = request.get_json() or {}
    banned = data.get("banned", True)
    reason = data.get("reason", "")
    User.set_ban(user_id, banned, reason)
    log_action("封禁" if banned else "解禁", f"user_id={user_id}")
    return jsonify({"ok": True, "msg": f"已{'封禁' if banned else '解禁'}该用户"})


@admin_bp.route("/api/users/<int:user_id>/limit", methods=["POST"])
@api_login_required
def api_set_limit(user_id):
    data = request.get_json() or {}
    max_gen = data.get("max_generations", -1)
    User.set_generation_limit(user_id, max_gen)
    log_action("设置额度", f"user_id={user_id} max={max_gen}")
    return jsonify({"ok": True, "msg": f"生成次数限制已设为 {max_gen}" if max_gen >= 0 else "已取消限制"})


@admin_bp.route("/api/users/<int:user_id>", methods=["DELETE"])
@api_login_required
def api_delete_user(user_id):
    if user_id == current_user.id:
        return jsonify({"ok": False, "error": "不能删除自己"}), 400
    User.delete_by_id(user_id)
    log_action("删除用户", f"user_id={user_id}")
    return jsonify({"ok": True, "msg": "用户已删除"})


# ============================================================
# 任务管理
# ============================================================
@admin_bp.route("/api/tasks")
@api_login_required
def api_tasks():
    page = request.args.get("page", 1, type=int)
    search = request.args.get("search", "").strip()
    status = request.args.get("status", "").strip()
    return jsonify(TaskManager.list_all(page=page, search=search, status=status))


@admin_bp.route("/api/tasks/<int:task_id>", methods=["DELETE"])
@api_login_required
def api_delete_task(task_id):
    TaskManager.delete(task_id)
    log_action("删除任务", f"task_id={task_id}")
    return jsonify({"ok": True})


# ============================================================
# 审核管理
# ============================================================
@admin_bp.route("/api/reviews")
@api_login_required
def api_reviews():
    page = request.args.get("page", 1, type=int)
    status = request.args.get("status", "").strip()
    search = request.args.get("search", "").strip()
    return jsonify(ReviewManager.list_all(page=page, status=status, search=search))


@admin_bp.route("/api/reviews/<int:review_id>", methods=["PUT"])
@api_login_required
def api_update_review(review_id):
    data = request.get_json() or {}
    status = data.get("status", "")
    reason = data.get("reason", "")
    ReviewManager.update(review_id, status, reason, reviewer=current_user.username)

    # ★ 审核结果联动视频可见性
    from web.models import Video
    if status == "approved":
        Video.set_status_by_review(review_id, "public")
    elif status == "rejected":
        Video.set_status_by_review(review_id, "rejected")

    if status == "rejected":
        from web.admin_models import get_admin_db
        conn = get_admin_db()
        row = conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        conn.close()
        if row:
            ViolationManager.add(row["user_id"], row["username"], reason or "审核驳回",
                                 task_id=row["task_id"], video_file=row["video_file"])
    log_action("审核", f"review_id={review_id} status={status}")
    return jsonify({"ok": True})


# ============================================================
# 创作广场管理 (管理员)
# ============================================================
@admin_bp.route("/api/square")
@api_login_required
def admin_list_square():
    """管理员浏览创作广场全部内容（含所有状态）。"""
    from web.models import Video, get_db
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 15, type=int)
    search = request.args.get("search", "").strip()
    status = request.args.get("status", "").strip()

    conn = get_db()
    where = ["1=1"]
    params = []
    if search:
        where.append("(theme LIKE ? OR username LIKE ? OR filename LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%", f"%{search}%"])
    if status:
        where.append("status=?")
        params.append(status)

    wh = " AND ".join(where)
    count = conn.execute(f"SELECT COUNT(*) FROM videos WHERE {wh}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT * FROM videos WHERE {wh} ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [per_page, (page - 1) * per_page]
    ).fetchall()
    conn.close()

    items = []
    for r in rows:
        item = dict(r)
        item["url"] = f"/api/video/{item['filename']}"
        items.append(item)

    return jsonify({"items": items, "total": count, "page": page, "per_page": per_page})


@admin_bp.route("/api/square/<filename>/delist", methods=["POST"])
@api_login_required
def admin_delist_video(filename):
    """管理员下架创作广场中的视频（public → rejected）。"""
    from web.models import Video
    status = Video.get_status(filename)
    if status != "public":
        return jsonify({"ok": False, "error": "该视频不在创作广场中"}), 400
    Video.set_status(filename, "rejected")
    log_action("下架视频", f"filename={filename}")
    return jsonify({"ok": True, "msg": "已下架"})


# ============================================================
# 违规 & 敏感词
# ============================================================
@admin_bp.route("/api/violations")
@api_login_required
def api_violations():
    return jsonify(ViolationManager.list_all())


@admin_bp.route("/api/sensitive-words")
@api_login_required
def api_sensitive_words():
    from web.admin_models import get_admin_db
    conn = get_admin_db()
    rows = conn.execute("SELECT * FROM sensitive_words ORDER BY id DESC").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@admin_bp.route("/api/sensitive-words", methods=["POST"])
@api_login_required
def api_add_sensitive_word():
    data = request.get_json() or {}
    word = data.get("word", "").strip()
    if not word: return jsonify({"ok": False, "error": "请输入敏感词"}), 400
    from web.admin_models import get_admin_db, now
    conn = get_admin_db()
    try:
        conn.execute("INSERT INTO sensitive_words (word, category, created_at) VALUES (?,?,?)",
                     (word, data.get("category", "general"), now()))
        conn.commit()
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    finally:
        conn.close()
    # ★ 刷新敏感词缓存
    from utils.sensitive_checker import refresh_cache
    refresh_cache()
    return jsonify({"ok": True})


@admin_bp.route("/api/sensitive-words/<int:word_id>", methods=["DELETE"])
@api_login_required
def api_delete_sensitive_word(word_id):
    from web.admin_models import get_admin_db
    conn = get_admin_db()
    conn.execute("DELETE FROM sensitive_words WHERE id=?", (word_id,))
    conn.commit(); conn.close()
    # ★ 刷新敏感词缓存
    from utils.sensitive_checker import refresh_cache
    refresh_cache()
    return jsonify({"ok": True})


# ============================================================
# 数据看板
# ============================================================
@admin_bp.route("/api/dashboard")
@api_login_required
def api_dashboard():
    conn = get_user_db()
    total_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    today_users = conn.execute("SELECT COUNT(*) FROM users WHERE created_at >= ?",
                               (datetime.now().strftime("%Y-%m-%d"),)).fetchone()[0]
    conn.close()

    from web.admin_models import get_admin_db
    admin_conn = get_admin_db()
    total_tasks = admin_conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
    today_tasks = admin_conn.execute("SELECT COUNT(*) FROM tasks WHERE created_at >= ?",
                                     (datetime.now().strftime("%Y-%m-%d"),)).fetchone()[0]
    success_tasks = admin_conn.execute("SELECT COUNT(*) FROM tasks WHERE status='success'").fetchone()[0]
    pending_reviews = admin_conn.execute("SELECT COUNT(*) FROM reviews WHERE status='pending'").fetchone()[0]
    admin_conn.close()

    lang_count = {"zh": 0, "en": 0, "ja": 0, "ko": 0, "fr": 0, "es": 0}
    if os.path.exists(config.OUTPUT_DIR):
        for f in os.listdir(config.OUTPUT_DIR):
            if f.endswith(".mp4"):
                parts = f.rsplit(".", 1)[0].rsplit("_", 1)
                if len(parts) >= 2 and parts[-1] in lang_count:
                    lang_count[parts[-1]] += 1

    return jsonify({
        "total_users": total_users, "today_users": today_users,
        "total_tasks": total_tasks, "today_tasks": today_tasks,
        "success_tasks": success_tasks, "pending_reviews": pending_reviews,
        "lang_dist": lang_count,
    })


# ============================================================
# 系统配置
# ============================================================
@admin_bp.route("/api/config")
@api_login_required
def api_config():
    return jsonify(ConfigManager.get_all())


@admin_bp.route("/api/config", methods=["POST"])
@api_login_required
def api_set_config():
    data = request.get_json() or {}
    for key, value in data.items():
        ConfigManager.set(key, str(value))
    log_action("修改配置", str(list(data.keys())))
    return jsonify({"ok": True, "msg": "配置已保存"})


# ============================================================
# 公告
# ============================================================
@admin_bp.route("/api/announcements")
@api_login_required
def api_announcements():
    return jsonify(AnnouncementManager.list_all())


@admin_bp.route("/api/announcements", methods=["POST"])
@api_login_required
def api_create_announcement():
    data = request.get_json() or {}
    title = data.get("title", "").strip()
    content = data.get("content", "").strip()
    if not title or not content:
        return jsonify({"ok": False, "error": "标题和内容不能为空"}), 400
    AnnouncementManager.create(title, content, data.get("target", "all"))
    log_action("发布公告", title)
    return jsonify({"ok": True, "msg": "公告已发布"})


@admin_bp.route("/api/announcements/<int:aid>/deactivate", methods=["POST"])
@api_login_required
def api_deactivate_announcement(aid):
    AnnouncementManager.deactivate(aid)
    return jsonify({"ok": True})


# ============================================================
# 操作日志
# ============================================================
@admin_bp.route("/api/logs")
@api_login_required
def api_logs():
    return jsonify(LogManager.list_all())
