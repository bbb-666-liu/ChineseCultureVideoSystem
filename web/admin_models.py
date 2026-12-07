"""
================================================================================
  web/admin_models.py — 管理员系统数据库模型
  包含: 任务记录、审核记录、违规库、角色权限、系统配置、操作日志
================================================================================
"""
import sqlite3, os, json
from datetime import datetime
import config


def get_admin_db() -> sqlite3.Connection:
    """获取管理数据库连接，自动创建目录。"""
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin.db")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_admin_db():
    """初始化所有管理相关数据表。"""
    conn = get_admin_db()
    c = conn.cursor()

    # ---- 任务记录表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS tasks (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        username    TEXT    NOT NULL,
        theme       TEXT    NOT NULL,
        category    TEXT    DEFAULT '',
        languages   TEXT    DEFAULT '',
        status      TEXT    DEFAULT 'queued',
        duration    REAL    DEFAULT 0,
        file_size   REAL    DEFAULT 0,
        video_files TEXT    DEFAULT '',
        error_msg   TEXT    DEFAULT '',
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL
    )""")

    # ---- 审核记录表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS reviews (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id     INTEGER,
        user_id     INTEGER NOT NULL,
        username    TEXT    NOT NULL,
        theme       TEXT    NOT NULL,
        video_file  TEXT    DEFAULT '',
        status      TEXT    DEFAULT 'pending',
        review_type TEXT    DEFAULT 'video',
        reason      TEXT    DEFAULT '',
        reviewer    TEXT    DEFAULT '',
        created_at  TEXT    NOT NULL,
        updated_at  TEXT    NOT NULL
    )""")

    # ---- 违规记录表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS violations (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     INTEGER NOT NULL,
        username    TEXT    NOT NULL,
        task_id     INTEGER,
        video_file  TEXT    DEFAULT '',
        reason      TEXT    NOT NULL,
        action      TEXT    DEFAULT 'removed',
        created_at  TEXT    NOT NULL
    )""")

    # ---- 敏感词库 ----
    c.execute("""CREATE TABLE IF NOT EXISTS sensitive_words (
        id   INTEGER PRIMARY KEY AUTOINCREMENT,
        word TEXT UNIQUE NOT NULL,
        category TEXT DEFAULT 'general',
        created_at TEXT NOT NULL
    )""")

    # ---- 角色权限表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS roles (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        name        TEXT UNIQUE NOT NULL,
        permissions TEXT    DEFAULT '',
        created_at  TEXT    NOT NULL
    )""")

    # ---- 系统配置表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS system_config (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        description TEXT DEFAULT ''
    )""")

    # ---- 操作日志表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS operation_logs (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER,
        username   TEXT    NOT NULL,
        action     TEXT    NOT NULL,
        detail     TEXT    DEFAULT '',
        ip         TEXT    DEFAULT '',
        created_at TEXT    NOT NULL
    )""")

    # ---- 公告表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS announcements (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        title      TEXT    NOT NULL,
        content    TEXT    NOT NULL,
        target     TEXT    DEFAULT 'all',
        is_active  INTEGER DEFAULT 1,
        created_at TEXT    NOT NULL
    )""")

    # ---- 通知表 ----
    c.execute("""CREATE TABLE IF NOT EXISTS notifications (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id    INTEGER NOT NULL,
        title      TEXT    NOT NULL,
        content    TEXT    NOT NULL,
        is_read    INTEGER DEFAULT 0,
        created_at TEXT    NOT NULL
    )""")

    # ---- 迁移：添加缺失列 ----
    migrations = [
        ("tasks", "category", "TEXT DEFAULT ''"),
        ("tasks", "error_msg", "TEXT DEFAULT ''"),
        ("tasks", "video_files", "TEXT DEFAULT ''"),
        ("tasks", "job_id", "TEXT DEFAULT ''"),
        ("reviews", "review_type", "TEXT DEFAULT 'video'"),
    ]
    for table, col, col_def in migrations:
        try:
            c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_def}")
        except sqlite3.OperationalError:
            pass

    # ---- 默认角色 ----
    default_roles = [
        ("超级管理员", "all"),
        ("运营管理员", "users,tasks,review,dashboard"),
        ("审核员", "review"),
        ("只读查看员", "dashboard"),
    ]
    for name, perms in default_roles:
        c.execute("SELECT id FROM roles WHERE name=?", (name,))
        if not c.fetchone():
            c.execute("INSERT INTO roles (name, permissions, created_at) VALUES (?,?,?)",
                      (name, perms, now()))

    # ---- 默认配置 ----
    defaults = [
        ("video_max_duration", "35", "视频最大时长(秒)"),
        ("daily_max_generations", "10", "单用户每日最大生成次数"),
        ("auto_review", "true", "AI自动预审开关"),
        ("storage_days", "30", "文件存储天数"),
        ("site_name", "中国文化短视频创作系统", "站点名称"),
        ("site_notice", "", "站点公告"),
        ("model_text", "deepseek-chat", "文案生成模型"),
        ("model_image", "agnes-image-2.0-flash", "图片生成模型"),
        ("model_tts", "edge-tts", "TTS引擎"),
    ]
    for key, val, desc in defaults:
        c.execute("INSERT OR IGNORE INTO system_config (key, value, description) VALUES (?,?,?)",
                  (key, val, desc))

    conn.commit()
    conn.close()


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ======================== 任务管理 ========================
class TaskManager:
    @staticmethod
    def create(user_id, username, theme, category="", languages="", job_id=""):
        conn = get_admin_db()
        conn.execute(
            "INSERT INTO tasks (user_id,username,theme,category,languages,status,job_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (user_id, username, theme, category, languages, "running", job_id, now(), now()))
        task_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()
        return task_id

    @staticmethod
    def set_job_id(task_id, job_id):
        conn = get_admin_db()
        conn.execute("UPDATE tasks SET job_id=?, updated_at=? WHERE id=?",
                     (job_id, now(), task_id))
        conn.commit()
        conn.close()

    @staticmethod
    def get(task_id):
        conn = get_admin_db()
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def get_by_job_id(job_id):
        conn = get_admin_db()
        row = conn.execute("SELECT * FROM tasks WHERE job_id=? ORDER BY id DESC LIMIT 1",
                           (job_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    @staticmethod
    def finish(task_id, status="success", duration=0, file_size=0, video_files="", error_msg=""):
        conn = get_admin_db()
        conn.execute(
            "UPDATE tasks SET status=?,duration=?,file_size=?,video_files=?,error_msg=?,updated_at=? WHERE id=?",
            (status, duration, file_size, video_files, error_msg, now(), task_id))
        conn.commit()
        conn.close()

    @staticmethod
    def list_all(page=1, per_page=15, search="", status="", category="", user_id=""):
        conn = get_admin_db()
        where = ["1=1"]
        params = []
        if search:
            where.append("(username LIKE ? OR theme LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        if status:
            where.append("status=?")
            params.append(status)
        if category:
            where.append("category=?")
            params.append(category)
        if user_id:
            where.append("user_id=?")
            params.append(int(user_id))

        wh = " AND ".join(where)
        count = conn.execute(f"SELECT COUNT(*) FROM tasks WHERE {wh}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM tasks WHERE {wh} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]).fetchall()
        conn.close()
        return {"items": [dict(r) for r in rows], "total": count, "page": page, "per_page": per_page}

    @staticmethod
    def delete(task_id):
        conn = get_admin_db()
        conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        conn.commit()
        conn.close()


# ======================== 审核管理 ========================
class ReviewManager:
    @staticmethod
    def submit(task_id, user_id, username, theme, video_file="", review_type="video"):
        conn = get_admin_db()
        conn.execute(
            "INSERT INTO reviews (task_id,user_id,username,theme,video_file,review_type,status,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (task_id, user_id, username, theme, video_file, review_type, "pending", now(), now()))
        rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.commit()
        conn.close()
        return rid

    @staticmethod
    def list_all(page=1, per_page=15, status="", search=""):
        conn = get_admin_db()
        where = ["1=1"]
        params = []
        if status:
            where.append("status=?")
            params.append(status)
        if search:
            where.append("(username LIKE ? OR theme LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        wh = " AND ".join(where)
        count = conn.execute(f"SELECT COUNT(*) FROM reviews WHERE {wh}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM reviews WHERE {wh} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]).fetchall()
        conn.close()
        return {"items": [dict(r) for r in rows], "total": count, "page": page, "per_page": per_page}

    @staticmethod
    def update(review_id, status, reason="", reviewer=""):
        conn = get_admin_db()
        conn.execute("UPDATE reviews SET status=?,reason=?,reviewer=?,updated_at=? WHERE id=?",
                     (status, reason, reviewer, now(), review_id))
        conn.commit()
        conn.close()


# ======================== 违规管理 ========================
class ViolationManager:
    @staticmethod
    def add(user_id, username, reason, task_id=None, video_file="", action="removed"):
        conn = get_admin_db()
        conn.execute(
            "INSERT INTO violations (user_id,username,task_id,video_file,reason,action,created_at) VALUES (?,?,?,?,?,?,?)",
            (user_id, username, task_id, video_file, reason, action, now()))
        conn.commit()
        conn.close()

    @staticmethod
    def list_all(page=1, per_page=15):
        conn = get_admin_db()
        count = conn.execute("SELECT COUNT(*) FROM violations").fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM violations ORDER BY id DESC LIMIT ? OFFSET ?",
            (per_page, (page - 1) * per_page)).fetchall()
        conn.close()
        return {"items": [dict(r) for r in rows], "total": count, "page": page, "per_page": per_page}


# ======================== 系统配置 ========================
class ConfigManager:
    @staticmethod
    def get_all():
        conn = get_admin_db()
        rows = conn.execute("SELECT * FROM system_config").fetchall()
        conn.close()
        return {r["key"]: r["value"] for r in rows}

    @staticmethod
    def set(key, value):
        conn = get_admin_db()
        conn.execute("INSERT OR REPLACE INTO system_config (key, value, description) VALUES (?,?,(SELECT description FROM system_config WHERE key=?))",
                     (key, value, key))
        conn.commit()
        conn.close()


# ======================== 操作日志 ========================
class LogManager:
    @staticmethod
    def add(user_id, username, action, detail="", ip=""):
        conn = get_admin_db()
        conn.execute("INSERT INTO operation_logs (user_id,username,action,detail,ip,created_at) VALUES (?,?,?,?,?,?)",
                     (user_id, username, action, detail, ip, now()))
        conn.commit()
        conn.close()

    @staticmethod
    def list_all(page=1, per_page=20):
        conn = get_admin_db()
        count = conn.execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM operation_logs ORDER BY id DESC LIMIT ? OFFSET ?",
            (per_page, (page - 1) * per_page)).fetchall()
        conn.close()
        return {"items": [dict(r) for r in rows], "total": count, "page": page, "per_page": per_page}


# ======================== 公告管理 ========================
class AnnouncementManager:
    @staticmethod
    def create(title, content, target="all"):
        conn = get_admin_db()
        conn.execute("INSERT INTO announcements (title,content,target,is_active,created_at) VALUES (?,?,?,1,?)",
                     (title, content, target, now()))
        conn.commit()
        conn.close()

    @staticmethod
    def list_all():
        conn = get_admin_db()
        rows = conn.execute("SELECT * FROM announcements ORDER BY id DESC LIMIT 20").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    @staticmethod
    def deactivate(aid):
        conn = get_admin_db()
        conn.execute("UPDATE announcements SET is_active=0 WHERE id=?", (aid,))
        conn.commit()
        conn.close()
