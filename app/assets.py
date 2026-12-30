# -*- coding: utf-8 -*-
"""图标资产：收起态圆球 / 展开态头像。
铁律：若 assets/avatar_src.png 存在（用户提供的原画），只做居中裁切+缩放+圆形遮罩，
绝不重画、不改图内容；不存在时生成一个素色占位圆球（等她供图后替换）。"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS = os.path.join(ROOT, "assets")


def ball_image_path(size=104):
    """返回 size×size 圆形 PNG 路径（带透明角）。"""
    os.makedirs(ASSETS, exist_ok=True)
    out = os.path.join(ASSETS, "ball_%d.png" % size)
    src = os.path.join(ASSETS, "avatar_src.png")
    if os.path.exists(out):
        if not os.path.exists(src) or os.path.getmtime(out) >= os.path.getmtime(src):
            return out
    from PIL import Image, ImageDraw
    if os.path.exists(src):
        img = Image.open(src).convert("RGBA")
        w, h = img.size
        side = min(w, h)
        img = img.crop(((w - side) // 2, (h - side) // 2,
                        (w + side) // 2, (h + side) // 2)).resize((size, size),
                                                                  Image.LANCZOS)
    else:
        # 占位圆球：柔粉底 + 高光（纯占位，无任何角色形象）
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([2, 2, size - 2, size - 2], fill=(255, 205, 226, 255))
        d.ellipse([size * 0.18, size * 0.12, size * 0.52, size * 0.42],
                  fill=(255, 232, 242, 255))
    mask = Image.new("L", (size, size), 0)
    md = ImageDraw.Draw(mask)
    md.ellipse([0, 0, size, size], fill=255)
    img.putalpha(mask)
    img.save(out)
    return out
