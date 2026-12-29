# -*- coding: utf-8 -*-
"""看屏：只截图，绝不带任何键鼠注入（看屏问答模式锁死注入靠的就是只用本模块）。"""
import io

MAX_WIDTH = 1600


def _resize_sharp(img, max_w=MAX_WIDTH):
    if img.width > max_w:
        from PIL import Image
        h = int(img.height * max_w / img.width)
        return img.resize((max_w, h), Image.Resampling.LANCZOS)
    return img


def grab_png():
    from PIL import ImageGrab
    img = _resize_sharp(ImageGrab.grab(), MAX_WIDTH)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def grab_jpeg(quality=78):
    """看屏问答专用：长边 ≤1600 + LANCZOS 锐利缩放 + quality=78，
    兼顾游戏角色头像/小字辨识度与上传速度。"""
    from PIL import ImageGrab
    img = _resize_sharp(ImageGrab.grab(), MAX_WIDTH)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()
