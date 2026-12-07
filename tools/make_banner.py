"""生成 README 顶部横幅 (assets/banner.png)。

用法: python tools/make_banner.py
"""

from __future__ import annotations

import os

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FONT_PATH = os.path.join(ROOT, "assets", "fonts", "NotoSansSC-Regular.otf")
OUT_PATH = os.path.join(ROOT, "assets", "banner.png")

W, H = 1280, 180

INK_TOP = (22, 17, 14)
INK_BOTTOM = (46, 27, 19)
TITLE = (245, 237, 225)
MUTED = (185, 164, 136)
GOLD = (232, 201, 143)
SEAL = (178, 24, 30)


def font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size)


def draw_spaced(draw: ImageDraw.ImageDraw, xy, text, fnt, fill, gap=3) -> None:
    x, y = xy
    for ch in text:
        draw.text((x, y), ch, font=fnt, fill=fill)
        x += draw.textlength(ch, font=fnt) + gap


def main() -> None:
    img = Image.new("RGB", (W, H))
    draw = ImageDraw.Draw(img)

    for y in range(H):
        t = y / (H - 1)
        color = tuple(int(a + (b - a) * t) for a, b in zip(INK_TOP, INK_BOTTOM))
        draw.line([(0, y), (W, y)], fill=color)

    # 左侧朱红色边条
    draw.rectangle([0, 0, 8, H], fill=SEAL)

    # 印章
    seal_x, seal_y, seal_s = 44, (H - 68) // 2, 68
    draw.rounded_rectangle(
        [seal_x, seal_y, seal_x + seal_s, seal_y + seal_s],
        radius=10,
        fill=SEAL,
    )
    seal_text = "刘"
    seal_font = font(40)
    box = draw.textbbox((0, 0), seal_text, font=seal_font)
    draw.text(
        (
            seal_x + (seal_s - (box[2] - box[0])) / 2 - box[0],
            seal_y + (seal_s - (box[3] - box[1])) / 2 - box[1],
        ),
        seal_text,
        font=seal_font,
        fill=(255, 248, 240),
    )

    # 标题与英文副标题
    title_x = seal_x + seal_s + 26
    draw.text((title_x, 46), "中国文化短视频系统", font=font(42), fill=TITLE)
    draw_spaced(
        draw,
        (title_x + 2, 106),
        "CHINESE CULTURE VIDEO SYSTEM",
        font(15),
        MUTED,
        gap=3,
    )

    # 右侧署名
    right = W - 44
    draw.text((right, 44), "作者：刘逸斌", font=font(24), fill=GOLD, anchor="ra")
    draw.text(
        (right, 100),
        "版权所有 © 2026 刘逸斌 · All Rights Reserved",
        font=font(15),
        fill=MUTED,
        anchor="ra",
    )

    # 底部细线
    draw.rectangle([0, H - 3, W, H], fill=SEAL)

    img.save(OUT_PATH, "PNG", optimize=True)
    print(f"wrote {OUT_PATH} ({os.path.getsize(OUT_PATH) / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
