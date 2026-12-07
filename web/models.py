"""
================================================================================
  web/models.py — 用户模型与数据库初始化
================================================================================

  使用 SQLite 存储用户信息，Flask-Login 的 UserMixin 提供会话支持。
"""

import os
import re
import sqlite3
from datetime import datetime
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin

import config


# ============================================================
# 数据库路径
# ============================================================
DB_PATH = config.DB_PATH


def get_db() -> sqlite3.Connection:
    """获取数据库连接 (自动创建目录和文件)。"""
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """初始化数据库：创建 users 表，插入默认管理员账号。"""
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id               INTEGER PRIMARY KEY AUTOINCREMENT,
            username         TEXT    UNIQUE NOT NULL,
            password_hash    TEXT    NOT NULL,
            phone            TEXT    DEFAULT '',
            is_admin         INTEGER DEFAULT 0,
            is_banned        INTEGER DEFAULT 0,
            ban_reason       TEXT    DEFAULT '',
            max_generations  INTEGER DEFAULT -1,
            generations_used INTEGER DEFAULT 0,
            created_at       TEXT    NOT NULL
        )
    """)

    # 兼容旧表：逐步添加缺失的列
    migrations = [
        ("phone",            "TEXT DEFAULT ''"),
        ("is_admin",         "INTEGER DEFAULT 0"),
        ("is_banned",        "INTEGER DEFAULT 0"),
        ("ban_reason",       "TEXT DEFAULT ''"),
        ("max_generations",  "INTEGER DEFAULT -1"),
        ("generations_used", "INTEGER DEFAULT 0"),
    ]
    for col, col_def in migrations:
        try:
            cursor.execute(f"ALTER TABLE users ADD COLUMN {col} {col_def}")
        except sqlite3.OperationalError:
            pass

    # 确保 admin 用户有管理员权限
    cursor.execute("UPDATE users SET is_admin = 1 WHERE username = 'admin'")

    # 创建默认管理员账号 (admin / admin123)
    cursor.execute("SELECT id FROM users WHERE username = ?", ("admin",))
    if cursor.fetchone() is None:
        pw_hash = generate_password_hash("admin123")
        cursor.execute(
            "INSERT INTO users (username, password_hash, phone, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
            ("admin", pw_hash, "", 1, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )

    # ★ 收藏夹表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS favorites (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            filename   TEXT    NOT NULL,
            theme      TEXT    DEFAULT '',
            lang       TEXT    DEFAULT '',
            size_mb    REAL    DEFAULT 0,
            created_at TEXT    NOT NULL,
            UNIQUE(user_id, filename)
        )
    """)

    # ★ 视频表 — 追踪视频所有权和可见性状态
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS videos (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id    INTEGER NOT NULL,
            username   TEXT    DEFAULT '',
            filename   TEXT    NOT NULL,
            theme      TEXT    DEFAULT '',
            lang       TEXT    DEFAULT '',
            size_mb    REAL    DEFAULT 0,
            status     TEXT    DEFAULT 'private',
            review_id  INTEGER DEFAULT 0,
            job_id     TEXT    DEFAULT '',
            created_at TEXT    NOT NULL,
            UNIQUE(user_id, filename)
        )
    """)

    # 兼容旧 videos 表
    for col, col_def in [
        ("status", "TEXT DEFAULT 'private'"),
        ("review_id", "INTEGER DEFAULT 0"),
        ("job_id", "TEXT DEFAULT ''"),
    ]:
        try:
            cursor.execute(f"ALTER TABLE videos ADD COLUMN {col} {col_def}")
        except sqlite3.OperationalError:
            pass

    conn.commit()
    conn.close()

    # ★ 迁移：将已有的 MP4 文件注册到 videos 表（归入 admin 用户，标记为 public）
    _migrate_existing_videos()


def _migrate_existing_videos():
    """将 output/ 目录中已有的 MP4 文件注册到 videos 表。

    已有视频归入第一个管理员用户（user_id=1），状态设为 public，
    确保不会因新建 videos 表导致已有视频不可见。
    """
    import os
    output_dir = config.OUTPUT_DIR
    if not os.path.exists(output_dir):
        return

    conn = get_db()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 获取已注册的文件名
    registered = set()
    rows = conn.execute("SELECT filename FROM videos").fetchall()
    for r in rows:
        registered.add(r["filename"])

    # 获取管理员用户名
    admin_row = conn.execute("SELECT username FROM users WHERE id=1").fetchone()
    admin_name = admin_row["username"] if admin_row else "admin"

    inserted = 0
    for f in os.listdir(output_dir):
        if f.endswith(".mp4") and f not in registered:
            fpath = os.path.join(output_dir, f)
            size_mb = os.path.getsize(fpath) / (1024 * 1024)
            # 解析主题和语种
            parts = f.rsplit(".", 1)[0].rsplit("_", 1)
            theme = parts[0] if len(parts) >= 1 else ""
            lang = parts[1] if len(parts) >= 2 else ""
            try:
                conn.execute(
                    "INSERT OR IGNORE INTO videos (user_id, username, filename, theme, lang, size_mb, status, review_id, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (1, admin_name, f, theme, lang, round(size_mb, 1), "public", 0, now))
                inserted += 1
            except Exception:
                pass

    conn.commit()
    conn.close()


# ============================================================
# 收藏夹模型
# ============================================================
class Favorite:
    """用户收藏夹 — 收藏生成的视频。"""

    @staticmethod
    def add(user_id: int, filename: str, theme: str = "", lang: str = "", size_mb: float = 0):
        conn = get_db()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            conn.execute(
                "INSERT OR IGNORE INTO favorites (user_id, filename, theme, lang, size_mb, created_at) VALUES (?,?,?,?,?,?)",
                (user_id, filename, theme, lang, size_mb, now))
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    @staticmethod
    def remove(user_id: int, filename: str):
        conn = get_db()
        conn.execute("DELETE FROM favorites WHERE user_id=? AND filename=?", (user_id, filename))
        conn.commit()
        conn.close()

    @staticmethod
    def is_favorited(user_id: int, filename: str) -> bool:
        conn = get_db()
        row = conn.execute("SELECT id FROM favorites WHERE user_id=? AND filename=?",
                           (user_id, filename)).fetchone()
        conn.close()
        return row is not None

    @staticmethod
    def list_by_user(user_id: int) -> list:
        conn = get_db()
        rows = conn.execute(
            "SELECT * FROM favorites WHERE user_id=? ORDER BY id DESC", (user_id,)
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    @staticmethod
    def get_favorited_filenames(user_id: int) -> set:
        """返回用户已收藏的文件名集合（用于视频卡片高亮）。"""
        conn = get_db()
        rows = conn.execute(
            "SELECT filename FROM favorites WHERE user_id=?", (user_id,)
        ).fetchall()
        conn.close()
        return {r["filename"] for r in rows}


# ============================================================
# 视频模型 — 创作广场
# ============================================================
class Video:
    """视频所有权与可见性管理。

    status 状态流转:
      private  → 用户生成后初始状态（仅自己可见）
      pending  → 自动提交审核后（仅自己可见）
      public   → 管理员审核通过（创作广场可见）
      rejected → 管理员驳回（仅自己可见）
    """

    @staticmethod
    def register(user_id: int, username: str, filename: str, theme: str = "",
                 lang: str = "", size_mb: float = 0, review_id: int = 0,
                 status: str = "pending", job_id: str = ""):
        """生成完成后注册视频（默认进入 pending 审核状态）。"""
        conn = get_db()
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            conn.execute(
                "INSERT OR REPLACE INTO videos (user_id, username, filename, theme, lang, size_mb, status, review_id, job_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (user_id, username, filename, theme, lang, size_mb, status, review_id, job_id, now))
            conn.commit()
            return True
        except Exception:
            return False
        finally:
            conn.close()

    @staticmethod
    def set_status(filename: str, status: str):
        """更新视频可见性状态。"""
        conn = get_db()
        conn.execute("UPDATE videos SET status=? WHERE filename=?", (status, filename))
        conn.commit()
        conn.close()

    @staticmethod
    def set_status_by_review(review_id: int, status: str):
        """根据审核记录ID更新关联视频的状态。"""
        conn = get_db()
        conn.execute("UPDATE videos SET status=? WHERE review_id=?", (status, review_id))
        conn.commit()
        conn.close()

    @staticmethod
    def list_public(page: int = 1, per_page: int = 20, search: str = ""):
        """创作广场 — 列出所有已公开的视频。"""
        conn = get_db()
        where = ["status='public'"]
        params = []
        if search:
            where.append("(theme LIKE ? OR username LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        wh = " AND ".join(where)
        count = conn.execute(f"SELECT COUNT(*) FROM videos WHERE {wh}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM videos WHERE {wh} ORDER BY id DESC LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]
        ).fetchall()
        conn.close()
        return {"items": [dict(r) for r in rows], "total": count, "page": page, "per_page": per_page}

    @staticmethod
    def list_by_user(user_id: int) -> list:
        """列出某个用户的所有视频（含所有状态）。"""
        conn = get_db()
        rows = conn.execute(
            "SELECT * FROM videos WHERE user_id=? ORDER BY id DESC", (user_id,)
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    @staticmethod
    def get_user_video_filenames(user_id: int) -> set:
        """获取某个用户拥有的视频文件名集合。"""
        conn = get_db()
        rows = conn.execute(
            "SELECT filename FROM videos WHERE user_id=?", (user_id,)
        ).fetchall()
        conn.close()
        return {r["filename"] for r in rows}

    @staticmethod
    def get_status(filename: str) -> str:
        """获取视频的可见性状态。"""
        conn = get_db()
        row = conn.execute(
            "SELECT status FROM videos WHERE filename=?", (filename,)
        ).fetchone()
        conn.close()
        return row["status"] if row else "private"

    @staticmethod
    def delete(filename: str):
        """删除视频记录。"""
        conn = get_db()
        conn.execute("DELETE FROM videos WHERE filename=?", (filename,))
        conn.commit()
        conn.close()


# ============================================================
# 用户模型
# ============================================================
class User(UserMixin):
    """Flask-Login 用户模型。

    继承 UserMixin 自动提供:
      - is_authenticated, is_active, is_anonymous
      - get_id()
    """

    def __init__(self, user_id: int, username: str, password_hash: str, created_at: str,
                 phone: str = "", is_admin: int = 0, is_banned: int = 0, ban_reason: str = "",
                 max_generations: int = -1, generations_used: int = 0):
        self.id = user_id
        self.username = username
        self.password_hash = password_hash
        self.phone = phone
        self.is_admin = bool(is_admin)
        self.is_banned = bool(is_banned)
        self.ban_reason = ban_reason
        self.max_generations = max_generations      # -1 表示无限
        self.generations_used = generations_used
        self.created_at = created_at

    def check_password(self, password: str) -> bool:
        """验证密码是否正确。"""
        return check_password_hash(self.password_hash, password)

    def can_generate(self) -> tuple:
        """检查用户是否可以生成视频。
        Returns:
            (True, "") 或 (False, "原因")
        """
        if self.is_banned:
            return False, f"账号已被封禁: {self.ban_reason or '请联系管理员'}"
        if self.max_generations >= 0 and self.generations_used >= self.max_generations:
            return False, f"生成次数已达到上限 ({self.generations_used}/{self.max_generations})"
        return True, ""

    # ======================== 数据库 CRUD ========================
    @staticmethod
    def _row_to_user(row) -> "User":
        """将数据库行转为 User 对象。"""
        if not row:
            return None
        keys = row.keys()

        def _int_or(row, col: str, default: int) -> int:
            """读取整型列，列不存在或值为 NULL 时返回默认值。"""
            if col not in row.keys():
                return default
            v = row[col]
            return default if v is None else int(v)

        return User(
            user_id=row["id"],
            username=row["username"],
            password_hash=row["password_hash"],
            created_at=row["created_at"],
            phone=row["phone"] if "phone" in keys else "",
            is_admin=_int_or(row, "is_admin", 0),
            is_banned=_int_or(row, "is_banned", 0),
            ban_reason=row["ban_reason"] if "ban_reason" in keys else "",
            max_generations=_int_or(row, "max_generations", -1),
            generations_used=_int_or(row, "generations_used", 0),
        )

    @staticmethod
    def find_by_id(user_id: int):
        conn = get_db()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        conn.close()
        return User._row_to_user(row)

    @staticmethod
    def find_by_username(username: str):
        conn = get_db()
        row = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        conn.close()
        return User._row_to_user(row)

    @staticmethod
    def create(username: str, password: str, phone: str = ""):
        if not username or len(username.strip()) < 2:
            return None, "用户名至少 2 个字符"
        if len(username) > 30:
            return None, "用户名不超过 30 个字符"
        if not password or len(password) < 6:
            return None, "密码至少 6 位"
        if phone and not re.match(r"^\d{11}$", phone):
            return None, "手机号必须为11位数字"
        existing = User.find_by_username(username.strip())
        if existing:
            return None, "用户名已被注册"
        conn = get_db()
        pw_hash = generate_password_hash(password)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        try:
            cursor = conn.execute(
                "INSERT INTO users (username, password_hash, phone, is_admin, created_at) VALUES (?, ?, ?, ?, ?)",
                (username.strip(), pw_hash, phone.strip(), 0, now),
            )
            conn.commit()
            user_id = cursor.lastrowid
            return User(user_id, username.strip(), pw_hash, now, phone.strip(), 0), None
        except sqlite3.IntegrityError:
            return None, "用户名已被注册"
        finally:
            conn.close()

    # ======================== 管理员操作 ========================
    @staticmethod
    def get_all_users(page: int = 1, per_page: int = 10, search: str = "",
                      role: str = "", status: str = ""):
        """分页 + 搜索 + 筛选获取用户列表 (全部在 SQL 侧完成)。"""
        conn = get_db()
        where = ["1=1"]
        params = []

        if search:
            where.append("(username LIKE ? OR phone LIKE ?)")
            params.extend([f"%{search}%", f"%{search}%"])
        if role == "admin":
            where.append("is_admin = 1")
        elif role == "user":
            where.append("is_admin = 0")
        if status == "banned":
            where.append("is_banned = 1")
        elif status == "active":
            where.append("is_banned = 0")

        wh = " AND ".join(where)
        count_row = conn.execute(
            f"SELECT COUNT(*) FROM users WHERE {wh}", params
        ).fetchone()
        rows = conn.execute(
            f"SELECT * FROM users WHERE {wh} ORDER BY id LIMIT ? OFFSET ?",
            params + [per_page, (page - 1) * per_page]
        ).fetchall()
        conn.close()

        total = count_row[0] if count_row else 0
        users = []
        for row in rows:
            u = User._row_to_user(row)
            users.append({
                "id": u.id, "username": u.username, "phone": u.phone,
                "is_admin": u.is_admin, "is_banned": u.is_banned,
                "ban_reason": u.ban_reason, "max_generations": u.max_generations,
                "generations_used": u.generations_used, "created_at": u.created_at,
            })
        return {"users": users, "total": total, "page": page, "per_page": per_page}

    @staticmethod
    def delete_by_id(user_id: int):
        conn = get_db()
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
        conn.close()

    @staticmethod
    def set_ban(user_id: int, banned: bool, reason: str = ""):
        conn = get_db()
        conn.execute("UPDATE users SET is_banned = ?, ban_reason = ? WHERE id = ?",
                     (1 if banned else 0, reason if banned else "", user_id))
        conn.commit()
        conn.close()

    @staticmethod
    def set_generation_limit(user_id: int, max_gen: int):
        conn = get_db()
        conn.execute("UPDATE users SET max_generations = ? WHERE id = ?", (max_gen, user_id))
        conn.commit()
        conn.close()

    @staticmethod
    def increment_generations(user_id: int):
        conn = get_db()
        conn.execute("UPDATE users SET generations_used = generations_used + 1 WHERE id = ?", (user_id,))
        conn.commit()
        conn.close()
