# -*- coding: utf-8 -*-
"""陪看模式（视频流抽帧理解，二期②，2026-12-23 容容拍板）：
核心硬规则：
1. 默认关闭，只有她明确喊「陪我看」才进入，「退出陪看」即停；
2. 进入后按画面明显变化抽帧调模型，画面静止/微动（字幕微调、光标晃动、
   进度条走动）不编 JPEG、不发请求，零额度消耗；
3. 自动屏蔽 POYO 自身悬浮窗/气泡区域，避免气泡弹出把自己判成「画面变化」
   造成死循环消耗额度；
4. 叠加最小搭话冷却间隔（默认 12 秒）+ 模型侧 SKIP 闸门，严控消耗。"""
import ctypes
from ctypes import wintypes
import io
import os

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]

SIG_W = 64
SIG_H = 36
MAX_WIDTH = 960
_OWN_PROCS = ("poyo.exe", "xiaoaibuddy.exe", "xiaoaibuddyhost.exe")
_DOODLE_TITLES = ("BuddyDoodle",)


def _window_proc_basename(hwnd):
    try:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        h = kernel32.OpenProcess(0x1000, False, pid.value)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            sz = wintypes.DWORD(512)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return os.path.basename(buf.value or "").lower()
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        pass
    return ""


def find_poyo_window_rects():
    """仅查找 POYO 自身进程（poyo.exe / BuddyDoodle）的可见非最小化窗口矩形，
    严防把标题含 POYO 的编辑器/浏览器最大化窗口误当成自身气泡而把整屏打成黑眼罩！"""
    rects = []
    try:
        sw = max(1, int(user32.GetSystemMetrics(0) or 1920))
        sh = max(1, int(user32.GetSystemMetrics(1) or 1080))
        screen_area = float(sw * sh)
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd, _):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            proc = _window_proc_basename(hwnd)
            if not proc:
                return True
            is_own = proc in _OWN_PROCS
            if not is_own and proc in ("python.exe", "pythonw.exe"):
                n = user32.GetWindowTextLengthW(hwnd)
                if n:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(hwnd, buf, n + 1)
                    if (buf.value or "").startswith(_DOODLE_TITLES):
                        is_own = True
            if not is_own:
                return True
            r = wintypes.RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(r)):
                w = int(r.right - r.left)
                h = int(r.bottom - r.top)
                # 忽略离屏窗口（如 -32000）与超过屏幕 70% 的全屏窗，防止把整屏掩码清零
                if w > 0 and h > 0 and r.right > 0 and r.bottom > 0 and r.left > -10000 and r.top > -10000:
                    if (w * h) < screen_area * 0.70:
                        rects.append((int(r.left), int(r.top), int(r.right), int(r.bottom)))
            return True

        user32.EnumWindows(WNDENUMPROC(cb), 0)
    except Exception:
        pass
    return rects


def compute_signature(pil_img, mask_rects=None, size=(SIG_W, SIG_H)):
    """把 PIL Image 缩成 64x36 灰度指纹，并生成有效像素掩码（剔除 POYO 自身矩形）。
    返回 (sig_bytes: bytes, valid_mask: bytearray[0/1])。"""
    sw, sh = pil_img.size
    gw, gh = size
    small = pil_img.convert("L").resize((gw, gh))
    sig = small.tobytes()
    valid = bytearray(b"\x01" * (gw * gh))
    if mask_rects and sw > 0 and sh > 0:
        sx = gw / float(sw)
        sy = gh / float(sh)
        for l, t, r, b in mask_rects:
            # 适当外扩 1 格，覆盖气泡柔和阴影边缘
            x0 = max(0, int(l * sx) - 1)
            y0 = max(0, int(t * sy) - 1)
            x1 = min(gw, int(r * sx) + 2)
            y1 = min(gh, int(b * sy) + 2)
            for yy in range(y0, y1):
                row = yy * gw
                for xx in range(x0, x1):
                    valid[row + xx] = 0
    return sig, valid


def diff_signatures(sig_a, sig_b, mask_a=None, mask_b=None, pixel_delta=18):
    """计算两帧指纹在有效像素上的差异：
    返回 (mad: float 0..255, changed_ratio: float 0..1)。"""
    if not sig_a or not sig_b or len(sig_a) != len(sig_b):
        return 255.0, 1.0
    total = 0
    changed = 0
    count = 0
    if mask_a is not None and mask_b is not None:
        for a, b, ma, mb in zip(sig_a, sig_b, mask_a, mask_b):
            if ma and mb:
                d = a - b if a >= b else b - a
                total += d
                if d >= pixel_delta:
                    changed += 1
                count += 1
    else:
        for a, b in zip(sig_a, sig_b):
            d = a - b if a >= b else b - a
            total += d
            if d >= pixel_delta:
                changed += 1
            count += 1
    if count <= 0:
        return 0.0, 0.0
    return total / float(count), changed / float(count)


def is_significant_change(mad, changed_ratio, mad_threshold=14.0, ratio_threshold=0.22):
    """双门槛判定：平均亮度变化与大幅变动像素占比同时达标，才视为画面明显变化。"""
    return (mad >= mad_threshold) and (changed_ratio >= ratio_threshold)


def encode_jpeg(pil_img, quality=62, max_width=MAX_WIDTH):
    """只在真正需要调模型时才编码 JPEG，静止帧完全跳过编码省 CPU。"""
    img = pil_img
    if img.width > max_width:
        h = int(img.height * max_width / img.width)
        img = img.resize((max_width, h))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=int(quality))
    return buf.getvalue()


def grab_screen_image():
    from PIL import ImageGrab
    return ImageGrab.grab()
