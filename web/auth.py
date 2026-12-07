"""
================================================================================
  web/auth.py — 认证蓝图
================================================================================

  提供用户登录、注册、退出功能的路由。
  蓝图前缀: /auth

  V1.1: 登录增加数字验证码 (Pillow 生成，session 存储)
"""

import random
import re
import io
import string
from flask import Blueprint, render_template, request, redirect, url_for, flash, session, Response, jsonify
from flask_login import login_user, logout_user, login_required, current_user

from PIL import Image, ImageDraw, ImageFont, ImageFilter

from web.models import User
from utils.sms_sender import send_sms

auth_bp = Blueprint("auth", __name__, url_prefix="/auth")


# ============================================================
# 验证码生成
# ============================================================

def _generate_captcha_text(length: int = 4) -> str:
    """生成指定长度的随机数字验证码。"""
    return ''.join(random.choices(string.digits, k=length))


def _create_captcha_image(text: str) -> bytes:
    """根据验证码文本生成带干扰的 PNG 图片。

    特性:
      - 随机底色 (米色/浅棕色系，与中国风配色协调)
      - 每个数字独立旋转 ±20°
      - 干扰线 + 随机噪点
      - 模糊滤镜使 OCR 难以识别

    Args:
        text: 验证码文本 (4 位数字)

    Returns:
        PNG 格式图片的二进制数据
    """
    width, height = 140, 50

    # 随机底色 (暖色调，匹配中国风 UI)
    bg_r = random.randint(230, 250)
    bg_g = random.randint(210, 230)
    bg_b = random.randint(180, 210)
    img = Image.new("RGB", (width, height), (bg_r, bg_g, bg_b))
    draw = ImageDraw.Draw(img)

    # ---- 干扰线 (3 条随机曲线) ----
    for _ in range(3):
        x1 = random.randint(0, width)
        y1 = random.randint(0, height)
        x2 = random.randint(0, width)
        y2 = random.randint(0, height)
        line_color = (
            random.randint(140, 200),
            random.randint(100, 160),
            random.randint(60, 120),
        )
        draw.line([(x1, y1), (x2, y2)], fill=line_color, width=2)

    # ---- 噪点 ----
    for _ in range(80):
        rx = random.randint(0, width - 1)
        ry = random.randint(0, height - 1)
        dot_color = (
            random.randint(100, 200),
            random.randint(80, 160),
            random.randint(40, 100),
        )
        draw.point((rx, ry), fill=dot_color)

    # ---- 绘制数字 (每个数字独立角度和颜色) ----
    try:
        font = ImageFont.truetype("C:/Windows/Fonts/arial.ttf", 32)
    except (OSError, IOError):
        try:
            font = ImageFont.truetype("C:/Windows/Fonts/consola.ttf", 32)
        except (OSError, IOError):
            font = ImageFont.load_default()

    char_width = width // len(text)
    for i, ch in enumerate(text):
        # 每个数字独立颜色 (深棕色系)
        ch_color = (
            random.randint(40, 120),
            random.randint(20, 80),
            random.randint(10, 50),
        )

        # 创建单字符透明图层，旋转后贴到主图
        char_img = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
        char_draw = ImageDraw.Draw(char_img)
        char_draw.text((5, 0), ch, font=font, fill=(*ch_color, 255))

        # 随机旋转 ±22°
        angle = random.randint(-22, 22)
        char_rotated = char_img.rotate(angle, expand=False, fillcolor=(0, 0, 0, 0))

        # 粘贴到主图
        x_offset = i * char_width + random.randint(-4, 8)
        y_offset = random.randint(-6, 10)
        img.paste(char_rotated, (x_offset, y_offset), char_rotated)

    # ---- 轻微模糊 + 锐化 (增加 OCR 难度) ----
    img = img.filter(ImageFilter.GaussianBlur(radius=0.3))

    # 导出为 PNG 字节流
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ============================================================
# 验证码图片接口
# ============================================================
@auth_bp.route("/captcha-image")
def captcha_image():
    """返回验证码 PNG 图片，同时将验证码文本写入 session。"""
    text = _generate_captcha_text()
    session["captcha_text"] = text
    session["captcha_attempts"] = 0  # 重置错误计数

    image_bytes = _create_captcha_image(text)
    return Response(image_bytes, mimetype="image/png")


@auth_bp.route("/captcha-refresh")
def captcha_refresh():
    """刷新验证码 (供 AJAX 调用)，返回新的验证码图片。"""
    text = _generate_captcha_text()
    session["captcha_text"] = text
    session["captcha_attempts"] = 0

    image_bytes = _create_captcha_image(text)
    return Response(image_bytes, mimetype="image/png")


# ============================================================
# 登录
# ============================================================
@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    """登录页面 + 表单处理。"""
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        captcha_input = request.form.get("captcha", "").strip()

        # 验证码校验
        captcha_text = session.get("captcha_text", "")
        if not captcha_text:
            flash("验证码已过期，请刷新后重新输入", "error")
            return render_template("login.html", username=username)

        if not captcha_input:
            flash("请输入验证码", "error")
            return render_template("login.html", username=username)

        if captcha_input != captcha_text:
            # 记录错误次数
            attempts = session.get("captcha_attempts", 0) + 1
            session["captcha_attempts"] = attempts
            # 错误后立即更换验证码，防止暴力破解
            session.pop("captcha_text", None)
            flash(f"验证码错误，请重新输入", "error")
            return render_template("login.html", username=username)

        if not username or not password:
            flash("请输入用户名和密码", "error")
            return render_template("login.html", username=username)

        user = User.find_by_username(username)
        if user is None or not user.check_password(password):
            flash("用户名或密码错误", "error")
            # 用户名/密码错误后也刷新验证码
            session.pop("captcha_text", None)
            return render_template("login.html", username=username)

        # ★ 检查账号是否被封禁
        if user.is_banned:
            flash(f"账号已被封禁: {user.ban_reason or '请联系管理员'}", "error")
            return render_template("login.html", username=username)

        # 登录成功，清除验证码
        session.pop("captcha_text", None)
        session.pop("captcha_attempts", None)

        login_user(user, remember=True)
        next_page = request.args.get("next")
        # ★ 管理员登录后直接进入后台
        if user.is_admin:
            return redirect(url_for("admin.admin_panel"))
        return redirect(next_page or url_for("index"))

    return render_template("login.html")


# ============================================================
# 发送手机验证码
# ============================================================
@auth_bp.route("/send-code", methods=["POST"])
def send_code():
    """生成 4 位随机验证码，通过国阳云短信服务发送至用户手机。"""
    data = request.get_json()
    phone = (data.get("phone") or "").strip()
    if not phone or not re.match(r"^\d{11}$", phone):
        return jsonify({"ok": False, "error": "请输入正确的11位手机号"}), 400

    # 生成 4 位数字验证码
    code = "".join(random.choices(string.digits, k=4))

    # 调用真实短信 API 发送
    success, error_msg = send_sms(phone, code)
    if not success:
        return jsonify({"ok": False, "error": f"短信发送失败: {error_msg}"}), 500

    # 发送成功后存入 session，供注册时校验
    session["sms_code"] = code
    session["sms_phone"] = phone
    return jsonify({"ok": True, "msg": "验证码已发送"})


# ============================================================
# 注册
# ============================================================
@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    """注册页面 + 表单处理。"""
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        phone = request.form.get("phone", "").strip()
        sms_code = request.form.get("sms_code", "").strip()
        password = request.form.get("password", "")
        password2 = request.form.get("password2", "")

        if not username or not password or not phone:
            flash("请填写所有字段", "error")
            return render_template("register.html", username=username, phone=phone)

        # 手机号格式校验
        if not re.match(r"^\d{11}$", phone):
            flash("请输入正确的11位手机号", "error")
            return render_template("register.html", username=username, phone=phone)

        # 验证码校验
        stored_code = session.get("sms_code", "")
        stored_phone = session.get("sms_phone", "")
        if not stored_code or not sms_code:
            flash("请先获取验证码", "error")
            return render_template("register.html", username=username, phone=phone)
        if sms_code != stored_code or phone != stored_phone:
            flash("验证码错误或与手机号不匹配", "error")
            return render_template("register.html", username=username, phone=phone)

        if password != password2:
            flash("两次输入的密码不一致", "error")
            return render_template("register.html", username=username, phone=phone)

        user, error = User.create(username, password, phone)
        if error:
            flash(error, "error")
            return render_template("register.html", username=username, phone=phone)

        # 注册成功，清除验证码
        session.pop("sms_code", None)
        session.pop("sms_phone", None)

        flash("注册成功，请登录", "success")
        return redirect(url_for("auth.login"))

    return render_template("register.html")


# ============================================================
# 退出
# ============================================================
@auth_bp.route("/logout")
@login_required
def logout():
    """退出登录。"""
    logout_user()
    flash("已退出登录", "info")
    return redirect(url_for("auth.login"))
