# -*- coding: utf-8 -*-
"""多步视觉桌面操控引擎（方案 A，2026-12-23）：
封装所有安全可控的键鼠原语、全机应用/快捷方式/文件检索、点击前 0.25s 轻量
粉圈落点提示，以及操作前后的画面差分校验（根治原地空点死循环）。

安全铁律：
1. 所有键鼠动作（click/double_click/right_click/click_and_type/type_text/
   hotkey/scroll/drag）必须由调用方或本模块在执行前过禁区双闸（《鸣潮》/MuMu），
   命中立刻停手；
2. 底层全部走标准 Win32 SendInput，不装驱动、不注 DLL；
3. 文件自动打开严禁直接执行脚本与安装包（.bat/.cmd/.ps1/.vbs/.js/.msi/.reg）。"""
import ctypes
from ctypes import wintypes as wt
import math
import os
import subprocess
import threading
import time
import urllib.parse

from app import clipboard_writer as cw

u32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
k32 = ctypes.windll.kernel32

# ---- Win32 结构体与常量（64 位安全声明） ----
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_KEYUP = 0x0002

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


class _INPUT_U(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("pad", ctypes.c_byte * 32),
    ]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUT_U)]


u32.SendInput.restype = wt.UINT
u32.SendInput.argtypes = [wt.UINT, ctypes.c_void_p, ctypes.c_int]
u32.GetSystemMetrics.restype = ctypes.c_int
u32.GetSystemMetrics.argtypes = [ctypes.c_int]
u32.SetCursorPos.restype = wt.BOOL
u32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]


def screen_size():
    sw = int(u32.GetSystemMetrics(SM_CXSCREEN) or 1920)
    sh = int(u32.GetSystemMetrics(SM_CYSCREEN) or 1080)
    return sw, sh


def get_cursor_pos():
    pt = wt.POINT()
    if u32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def rel_to_px(x, y):
    """把 0-1000 相对坐标换算为主屏物理像素坐标。"""
    sw, sh = screen_size()
    px = max(0, min(sw - 1, int(round(float(x) / 1000.0 * sw))))
    py = max(0, min(sh - 1, int(round(float(y) / 1000.0 * sh))))
    return px, py


def _abs_mouse_coords(px, py):
    vx = int(u32.GetSystemMetrics(SM_XVIRTUALSCREEN) or 0)
    vy = int(u32.GetSystemMetrics(SM_YVIRTUALSCREEN) or 0)
    vw = int(u32.GetSystemMetrics(SM_CXVIRTUALSCREEN) or u32.GetSystemMetrics(SM_CXSCREEN) or 1920)
    vh = int(u32.GetSystemMetrics(SM_CYVIRTUALSCREEN) or u32.GetSystemMetrics(SM_CYSCREEN) or 1080)
    ax = int(round((px - vx) * 65535.0 / max(1, vw - 1)))
    ay = int(round((py - vy) * 65535.0 / max(1, vh - 1)))
    return max(0, min(65535, ax)), max(0, min(65535, ay))


def _send_mouse(flags, px=None, py=None, mouse_data=0):
    dx = dy = 0
    if px is not None and py is not None:
        flags |= MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK | MOUSEEVENTF_MOVE
        dx, dy = _abs_mouse_coords(px, py)
    inp = _INPUT(type=INPUT_MOUSE)
    inp.mi = _MOUSEINPUT(dx, dy, wt.DWORD(mouse_data & 0xFFFFFFFF), flags, 0, None)
    u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


_EXTENDED_VKS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5}


def _send_vk(vk, up=False):
    scan = int(u32.MapVirtualKeyW(int(vk), 0) or 0)
    flags = KEYEVENTF_KEYUP if up else 0
    if int(vk) in _EXTENDED_VKS:
        flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
    inp = _INPUT(type=INPUT_KEYBOARD)
    inp.ki = _KEYBDINPUT(vk, scan, flags, 0, None)
    u32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))


# ---- 点击前 0.25s 轻量粉圈落点提示（纯 Win32 GDI 分层窗，零子进程、不抢焦点、全穿透） ----
_HINT_CLASS = "PoyoClickHintRingWnd"
_HINT_REGISTERED = False
_HINT_LOCK = threading.Lock()
_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC),
        ("fErase", wt.BOOL),
        ("rcPaint", wt.RECT),
        ("fRestore", wt.BOOL),
        ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_byte * 32),
    ]


u32.DefWindowProcW.restype = ctypes.c_ssize_t
u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u32.RegisterClassExW.restype = wt.ATOM
u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
u32.CreateWindowExW.restype = wt.HWND
u32.CreateWindowExW.argtypes = [
    wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
]
u32.DestroyWindow.restype = wt.BOOL
u32.DestroyWindow.argtypes = [wt.HWND]
u32.ShowWindow.restype = wt.BOOL
u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
u32.UpdateWindow.restype = wt.BOOL
u32.UpdateWindow.argtypes = [wt.HWND]
u32.BeginPaint.restype = wt.HDC
u32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(_PAINTSTRUCT)]
u32.EndPaint.restype = wt.BOOL
u32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(_PAINTSTRUCT)]
u32.SetLayeredWindowAttributes.restype = wt.BOOL
u32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, ctypes.c_byte, wt.DWORD]
u32.FillRect.restype = ctypes.c_int
u32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(wt.RECT), wt.HBRUSH]
k32.GetModuleHandleW.restype = ctypes.c_void_p
k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]

gdi32.CreatePen.restype = wt.HPEN
gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wt.COLORREF]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.GetStockObject.restype = wt.HGDIOBJ
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.Ellipse.restype = wt.BOOL
gdi32.Ellipse.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]


def _hint_wndproc(hwnd, msg, wparam, lparam):
    if msg == 0x000F:  # WM_PAINT
        ps = _PAINTSTRUCT()
        hdc = u32.BeginPaint(hwnd, ctypes.byref(ps))
        if hdc:
            black_br = gdi32.CreateSolidBrush(0x000000)
            rc = wt.RECT(0, 0, 56, 56)
            u32.FillRect(hdc, ctypes.byref(rc), black_br)
            # #ff5c8a in BGR COLORREF = 0x008A5CFF
            pen = gdi32.CreatePen(0, 4, 0x008A5CFF)
            null_br = gdi32.GetStockObject(5)  # NULL_BRUSH
            old_p = gdi32.SelectObject(hdc, pen)
            old_b = gdi32.SelectObject(hdc, null_br)
            gdi32.Ellipse(hdc, 5, 5, 51, 51)
            # 中心小圆点
            dot_br = gdi32.CreateSolidBrush(0x008A5CFF)
            gdi32.SelectObject(hdc, dot_br)
            gdi32.Ellipse(hdc, 24, 24, 32, 32)
            gdi32.SelectObject(hdc, old_p)
            gdi32.SelectObject(hdc, old_b)
            gdi32.DeleteObject(pen)
            gdi32.DeleteObject(dot_br)
            gdi32.DeleteObject(black_br)
            u32.EndPaint(hwnd, ctypes.byref(ps))
        return 0
    return u32.DefWindowProcW(hwnd, msg, wparam, lparam)


_HINT_PROC_REF = _WNDPROC(_hint_wndproc)


def flash_click_hint(px, py, duration_s=0.25):
    """在 (px, py) 处闪现 0.25 秒的轻量粉色落点环（完全点击穿透、不抢焦点），
    让用户一眼看清 POYO 正准备点哪儿。异步短线程执行，绝不阻塞失败。"""
    def _run():
        global _HINT_REGISTERED
        try:
            hinst = k32.GetModuleHandleW(None)
            with _HINT_LOCK:
                if not _HINT_REGISTERED:
                    wc = _WNDCLASSEXW()
                    wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
                    wc.lpfnWndProc = _HINT_PROC_REF
                    wc.hInstance = hinst
                    wc.lpszClassName = _HINT_CLASS
                    u32.RegisterClassExW(ctypes.byref(wc))
                    _HINT_REGISTERED = True
            ex = 0x00080000 | 0x00000020 | 0x00000008 | 0x00000080 | 0x08000000
            # LAYERED | TRANSPARENT | TOPMOST | TOOLWINDOW | NOACTIVATE
            hwnd = u32.CreateWindowExW(
                ex, _HINT_CLASS, "", 0x80000000,  # WS_POPUP
                int(px) - 28, int(py) - 28, 56, 56,
                None, None, hinst, None,
            )
            if not hwnd:
                return
            u32.SetLayeredWindowAttributes(hwnd, 0x000000, 255, 0x00000001)  # LWA_COLORKEY
            u32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
            u32.UpdateWindow(hwnd)
            t_end = time.time() + max(0.1, float(duration_s))
            msg = wt.MSG()
            while time.time() < t_end:
                while u32.PeekMessageW(ctypes.byref(msg), hwnd, 0, 0, 1):
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
                time.sleep(0.02)
            u32.DestroyWindow(hwnd)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def _glide_mouse_to(px, py, duration_s=0.11, steps=9):
    """自然缓动微弧鼠标移动（约 110ms 顺滑到达目标，避免 0ms 瞬移显得生硬或触发脚本风控）。"""
    try:
        pt = wt.POINT()
        if not u32.GetCursorPos(ctypes.byref(pt)):
            _send_mouse(MOUSEEVENTF_MOVE, px, py)
            return
        sx, sy = int(pt.x), int(pt.y)
    except Exception:
        _send_mouse(MOUSEEVENTF_MOVE, px, py)
        return
    dx, dy = float(px - sx), float(py - sy)
    dist = math.hypot(dx, dy)
    if dist < 10.0 or steps <= 1:
        _send_mouse(MOUSEEVENTF_MOVE, px, py)
        return
    n = max(4, min(14, int(steps)))
    # 极轻微自然微弧偏移（垂直方向 4~14px，人眼平滑自然）
    arc = max(-14.0, min(14.0, dist * 0.035))
    nx, ny = -dy / dist, dx / dist
    dt = max(0.006, float(duration_s) / float(n))
    for i in range(1, n + 1):
        t = i / float(n)
        ease = 1.0 - (1.0 - t) ** 3  # cubic ease-out
        bend = math.sin(math.pi * t) * arc
        cx = int(round(sx + dx * ease + nx * bend))
        cy = int(round(sy + dy * ease + ny * bend))
        _send_mouse(MOUSEEVENTF_MOVE, cx, cy)
        time.sleep(dt)
    _send_mouse(MOUSEEVENTF_MOVE, px, py)


# ---- 键鼠原语（全部经 SendInput） ----
def click_at(px, py, show_hint=True, smooth=True):
    if show_hint:
        flash_click_hint(px, py, 0.25)
        time.sleep(0.06)
    if smooth:
        _glide_mouse_to(px, py)
    else:
        _send_mouse(MOUSEEVENTF_MOVE, px, py)
    time.sleep(0.04)
    _send_mouse(MOUSEEVENTF_LEFTDOWN, px, py)
    time.sleep(0.04)
    _send_mouse(MOUSEEVENTF_LEFTUP, px, py)
    return {"ok": True, "note": "点了 (%d,%d)" % (px, py)}


def double_click_at(px, py, show_hint=True, smooth=True):
    if show_hint:
        flash_click_hint(px, py, 0.28)
        time.sleep(0.06)
    if smooth:
        _glide_mouse_to(px, py)
    else:
        _send_mouse(MOUSEEVENTF_MOVE, px, py)
    time.sleep(0.04)
    for _ in range(2):
        _send_mouse(MOUSEEVENTF_LEFTDOWN, px, py)
        time.sleep(0.03)
        _send_mouse(MOUSEEVENTF_LEFTUP, px, py)
        time.sleep(0.06)
    return {"ok": True, "note": "双击了 (%d,%d)" % (px, py)}


def right_click_at(px, py, show_hint=True, smooth=True):
    if show_hint:
        flash_click_hint(px, py, 0.25)
        time.sleep(0.06)
    if smooth:
        _glide_mouse_to(px, py)
    else:
        _send_mouse(MOUSEEVENTF_MOVE, px, py)
    time.sleep(0.04)
    _send_mouse(MOUSEEVENTF_RIGHTDOWN, px, py)
    time.sleep(0.04)
    _send_mouse(MOUSEEVENTF_RIGHTUP, px, py)
    return {"ok": True, "note": "右键点了 (%d,%d)" % (px, py)}


def drag_between(px1, py1, px2, py2, steps=12, show_hint=True, smooth=True):
    if show_hint:
        flash_click_hint(px1, py1, 0.22)
        time.sleep(0.06)
    if smooth:
        _glide_mouse_to(px1, py1, duration_s=0.09, steps=7)
    else:
        _send_mouse(MOUSEEVENTF_MOVE, px1, py1)
    time.sleep(0.04)
    _send_mouse(MOUSEEVENTF_LEFTDOWN, px1, py1)
    time.sleep(0.05)
    n = max(4, int(steps))
    for i in range(1, n + 1):
        cx = int(round(px1 + (px2 - px1) * i / float(n)))
        cy = int(round(py1 + (py2 - py1) * i / float(n)))
        _send_mouse(MOUSEEVENTF_MOVE, cx, cy)
        time.sleep(0.022)
    time.sleep(0.04)
    _send_mouse(MOUSEEVENTF_LEFTUP, px2, py2)
    return {"ok": True, "note": "从 (%d,%d) 拖到 (%d,%d)" % (px1, py1, px2, py2)}


def scroll_at(amount, px=None, py=None, smooth=True):
    if px is not None and py is not None:
        if smooth:
            _glide_mouse_to(px, py, duration_s=0.08, steps=6)
        else:
            _send_mouse(MOUSEEVENTF_MOVE, px, py)
        time.sleep(0.05)
    _send_mouse(MOUSEEVENTF_WHEEL, mouse_data=int(amount) * 120)
    return {"ok": True, "note": "滚动 %d 格" % int(amount)}


def send_hotkey(combo):
    named = {
        "enter": 0x0D, "return": 0x0D, "esc": 0x1B, "escape": 0x1B,
        "tab": 0x09, "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
        "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
        "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    }
    mods = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
    parts = [p.strip().lower() for p in (combo or "").split("+") if p.strip()]
    if not parts:
        return {"ok": False, "note": "没给按键"}
    vks, mod_vks = [], []
    for p in parts:
        if p in mods:
            mod_vks.append(mods[p])
        elif p in named:
            vks.append(named[p])
        elif len(p) == 1 and p.isalnum():
            vks.append(ord(p.upper()))
        elif p.startswith("f") and p[1:].isdigit() and 1 <= int(p[1:]) <= 12:
            vks.append(0x70 + int(p[1:]) - 1)
        else:
            return {"ok": False, "note": "不支持的按键 %s" % p}
    if not vks and len(mod_vks) == 1 and mod_vks[0] == 0x5B:
        # 单按 Win 键
        vks = [0x5B]
        mod_vks = []
    if not vks:
        return {"ok": False, "note": "只有修饰键，没主键"}
    for vk in mod_vks:
        _send_vk(vk, up=False)
        time.sleep(0.02)
    for vk in vks:
        _send_vk(vk, up=False)
        time.sleep(0.04)
        _send_vk(vk, up=True)
    for vk in reversed(mod_vks):
        time.sleep(0.02)
        _send_vk(vk, up=True)
    return {"ok": True, "note": "按了 %s" % combo}


def type_text_foreground(text, press_enter=False):
    """往当前焦点输入框写入文本（剪贴板备份→写入→Ctrl+V→恢复），可选紧跟回车。"""
    text = text or ""
    if not text:
        return {"ok": False, "note": "要输入的文字是空的"}
    fg = cw.foreground_hwnd()
    if not fg:
        return {"ok": False, "note": "没有前台窗口可输入"}
    ok, note = cw.paste_text(text, int(fg))
    if not ok:
        return {"ok": False, "note": note}
    if press_enter:
        time.sleep(0.10)
        send_hotkey("enter")
        note = "%s并回车" % note
    return {"ok": True, "note": note}


def click_and_type(px, py, text, press_enter=False, show_hint=True):
    """一步完成「点进输入框 → 输入文字 → 可选回车」。"""
    click_at(px, py, show_hint=show_hint)
    time.sleep(0.20)
    r = type_text_foreground(text, press_enter=press_enter)
    if r.get("ok"):
        r["note"] = "点 (%d,%d) 并%s" % (px, py, r.get("note") or "输入了文字")
    return r


def open_url(url_or_query):
    """打开网址（仅允许 http/https）；传入非网址词条时走默认浏览器搜索。"""
    s = (url_or_query or "").strip()
    if not s:
        return {"ok": False, "note": "没给网址"}
    if not (s.startswith("http://") or s.startswith("https://")):
        if "." in s and " " not in s:
            s = "https://" + s
        else:
            s = "https://www.bing.com/search?q=" + urllib.parse.quote(s)
    try:
        os.startfile(s)
        return {"ok": True, "opened": s, "note": "打开了网页"}
    except Exception as e:
        return {"ok": False, "note": "网页没打开成: %r" % (e,)}


# ---- 全机应用 / 快捷方式 / 文件检索 ----
BUILTIN_APPS = {
    "记事本": "notepad.exe",
    "notepad": "notepad.exe",
    "计算器": "calc.exe",
    "calculator": "calc.exe",
    "calc": "calc.exe",
    "画图": "mspaint.exe",
    "paint": "mspaint.exe",
    "mspaint": "mspaint.exe",
    "资源管理器": "explorer.exe",
    "文件管理器": "explorer.exe",
    "文件夹": "explorer.exe",
    "explorer": "explorer.exe",
    "任务管理器": "taskmgr.exe",
    "taskmgr": "taskmgr.exe",
    "设置": "ms-settings:",
    "系统设置": "ms-settings:",
    "settings": "ms-settings:",
    "浏览器": "microsoft-edge:",
    "edge": "microsoft-edge:",
    "msedge": "microsoft-edge:",
    "edge浏览器": "microsoft-edge:",
    "microsoft edge": "microsoft-edge:",
    "chrome": "chrome.exe",
    "谷歌浏览器": "chrome.exe",
}

# 常用中文软件名 → 快捷方式英文/中文关键词映射
APP_SYNONYMS = {
    "微信": ("微信", "wechat", "weixin"),
    "wechat": ("微信", "wechat", "weixin"),
    "qq": ("qq", "腾讯qq"),
    "wps": ("wps", "wps office"),
    "word": ("word", "wps"),
    "excel": ("excel", "wps"),
    "ppt": ("powerpoint", "wps"),
    "b站": ("哔哩哔哩", "bilibili"),
    "哔哩哔哩": ("哔哩哔哩", "bilibili"),
    "bilibili": ("哔哩哔哩", "bilibili"),
    "网易云": ("网易云音乐", "cloudmusic"),
    "网易云音乐": ("网易云音乐", "cloudmusic"),
    "qq音乐": ("qq音乐", "qqmusic"),
    "酷狗": ("酷狗", "kugou"),
    "抖音": ("抖音", "douyin"),
    "剪映": ("剪映", "jianying"),
    "钉钉": ("钉钉", "dingtalk"),
    "飞书": ("飞书", "feishu", "lark"),
    "steam": ("steam",),
    "vscode": ("visual studio code", "vscode"),
    "vs code": ("visual studio code", "vscode"),
    "chrome": ("google chrome", "chrome"),
    "浏览器": ("microsoft edge", "edge", "google chrome", "chrome", "firefox"),
    "edge浏览器": ("microsoft edge", "edge"),
    "msedge": ("microsoft edge", "edge"),
    "edge": ("microsoft edge", "edge"),
    "谷歌": ("google chrome", "chrome"),
    "谷歌浏览器": ("google chrome", "chrome"),
    "火狐": ("firefox",),
    "potplayer": ("potplayer",),
    "vlc": ("vlc",),
}

_SHORTCUT_CACHE = {"ts": 0.0, "items": []}
_OFFICE_EXE_CACHE = {}
_DANGEROUS_EXTS = {".bat", ".cmd", ".ps1", ".vbs", ".js", ".msi", ".reg", ".scr"}

_APP_PROC_HINTS = {
    "wps": ("wps.exe", "et.exe", "wpp.exe", "wpsoffice.exe"),
    "wps office": ("wps.exe", "et.exe", "wpp.exe", "wpsoffice.exe"),
    "word": ("winword.exe", "wps.exe"),
    "excel": ("excel.exe", "et.exe"),
    "ppt": ("powerpnt.exe", "wpp.exe"),
    "powerpoint": ("powerpnt.exe", "wpp.exe"),
    "微信": ("weixin.exe", "wechat.exe"),
    "wechat": ("weixin.exe", "wechat.exe"),
    "weixin": ("weixin.exe", "wechat.exe"),
    "qq": ("qq.exe",),
    "网易云音乐": ("cloudmusic.exe",),
    "cloudmusic": ("cloudmusic.exe",),
    "记事本": ("notepad.exe",),
    "notepad": ("notepad.exe",),
    "计算器": ("calculatorapp.exe", "calc.exe"),
    "vscode": ("code.exe",),
    "vs code": ("code.exe",),
    "浏览器": ("msedge.exe", "chrome.exe", "firefox.exe"),
    "edge": ("msedge.exe",),
    "edge浏览器": ("msedge.exe",),
    "microsoft edge": ("msedge.exe",),
    "microsoft-edge:": ("msedge.exe",),
    "chrome": ("chrome.exe",),
    "谷歌浏览器": ("chrome.exe",),
}


def _is_uri_target(target):
    t = str(target or "").strip().lower()
    if not t:
        return False
    if "://" in t or t.startswith(("ms-", "microsoft-")):
        return True
    if t.endswith(":") and len(t) > 2 and t[1] != ":":
        return True
    return False


def _find_app_path_registry(exe_name):
    """通过 Windows 注册表 App Paths 通用解析 msedge.exe / chrome.exe / firefox.exe 等真实路径。"""
    nm = os.path.basename(str(exe_name or "").strip())
    if not nm:
        return None
    if not nm.lower().endswith(".exe"):
        nm += ".exe"
    try:
        import winreg
    except Exception:
        winreg = None
    if winreg is not None:
        sub = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\%s" % nm
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, sub) as k:
                    val, _ = winreg.QueryValueEx(k, None)
                    p = str(val or "").strip().strip('"')
                    if p and os.path.isfile(p):
                        return p
            except Exception:
                continue
    # 常见浏览器默认安装路径兜底（Edge / Chrome / Firefox）
    low_nm = nm.lower()
    local_app = os.environ.get("LOCALAPPDATA") or ""
    cands = ()
    if low_nm == "msedge.exe":
        cands = (
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        )
    elif low_nm == "chrome.exe":
        cands = (
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.join(local_app, r"Google\Chrome\Application\chrome.exe") if local_app else "",
        )
    elif low_nm == "firefox.exe":
        cands = (
            r"C:\Program Files\Mozilla Firefox\firefox.exe",
            r"C:\Program Files (x86)\Mozilla Firefox\firefox.exe",
        )
    for cand in cands:
        if cand and os.path.isfile(cand):
            return cand
    return None


def get_known_folder(name):
    """通过 Win32 SHGetKnownFolderPath 获取真实桌面/文档/图片/下载路径（完美兼容 OneDrive 重定向）。"""
    guids = {
        "Desktop": "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}",
        "Documents": "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}",
        "Pictures": "{33E28130-4E1E-4676-835A-98395C3BC3BB}",
        "Downloads": "{374DE290-123F-4565-9164-39C4925E467B}",
    }
    fallback = os.path.join(os.path.expanduser("~"), name)
    gstr = guids.get(name)
    if not gstr:
        return fallback
    try:
        import uuid as _uuid

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wt.DWORD),
                ("Data2", wt.WORD),
                ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        u = _uuid.UUID(gstr)
        g = _GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        p_out = ctypes.c_wchar_p()
        hr = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(p_out))
        if hr == 0 and p_out.value:
            val = str(p_out.value)
            try:
                ctypes.windll.ole32.CoTaskMemFree(p_out)
            except Exception:
                pass
            if os.path.isdir(val):
                return val
    except Exception:
        pass
    return fallback


def _launch_builtin_target(target, label=""):
    """安全拉起内置系统程序 / URI 协议 / 注册表 App Paths 浏览器（已开时优先热切前台，UAC 提权走 startfile）。"""
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if _is_uri_target(target):
        if target.lower().startswith("microsoft-edge") and _focus_running_app(target, label):
            return {"ok": True, "opened": target, "hot_switched": True}
        try:
            os.startfile(target)
            return {"ok": True, "opened": target}
        except Exception:
            if target.lower().startswith("microsoft-edge"):
                edge_exe = _find_app_path_registry("msedge.exe")
                if edge_exe:
                    subprocess.Popen([edge_exe], creationflags=cflags)
                    return {"ok": True, "opened": edge_exe}
            raise
    if _focus_running_app(target, label):
        return {"ok": True, "opened": target, "hot_switched": True}
    try:
        subprocess.Popen([target], creationflags=cflags)
        return {"ok": True, "opened": target}
    except FileNotFoundError:
        resolved = _find_app_path_registry(target)
        if resolved:
            subprocess.Popen([resolved], creationflags=cflags)
            return {"ok": True, "opened": resolved}
        raise
    except OSError as oe:
        # 例如 taskmgr.exe 含 UAC 提权清单触发 WinError 740，改走 ShellExecute (os.startfile)
        if getattr(oe, "winerror", None) == 740 or str(target).lower().endswith("taskmgr.exe"):
            os.startfile(target)
            return {"ok": True, "opened": target}
        raise


def warmup_fast_open_cache():
    """后台异步预热桌面/开始菜单快捷方式索引与注册表办公软件路径，消除首次冷查延迟。"""
    try:
        _list_shortcuts(ttl=300.0)
    except Exception:
        pass
    for app_key in ("wps", "word", "excel", "ppt"):
        try:
            exe = _find_registered_office_app(app_key)
            if exe:
                _OFFICE_EXE_CACHE[app_key] = exe
        except Exception:
            pass
    return len(_SHORTCUT_CACHE.get("items") or [])


def _focus_running_app(target, label=""):
    """若目标软件已有可见主窗口在后台运行，毫秒级直接切回前台（比重新拉起快 0.5~1s）。"""
    try:
        import ctypes.wintypes as wt
    except Exception:
        return False
    low_t = str(target or "").strip().lower()
    low_l = str(label or "").strip().lower()
    want_procs = set()
    base = os.path.basename(low_t)
    # 严禁对 explorer.exe 做热切：会误命中常驻桌面 Program Manager 导致打不开新资源管理器！
    if base == "explorer.exe" or low_l in ("资源管理器", "文件管理器", "文件夹", "explorer"):
        return False
    if base.endswith(".exe"):
        want_procs.add(base)
    stem = os.path.splitext(base)[0]
    for k in (low_l, stem):
        if k in _APP_PROC_HINTS:
            want_procs.update(_APP_PROC_HINTS[k])
        for hk, procs in _APP_PROC_HINTS.items():
            if hk and k and (hk == k or (len(hk) >= 3 and hk in k)):
                want_procs.update(procs)
    if not want_procs:
        return False

    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    found = []

    def _proc_name_for_pid(pid):
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(520)
            sz = wt.DWORD(520)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(sz)):
                return os.path.basename(buf.value).lower()
        finally:
            k32.CloseHandle(h)
        return ""

    WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def _cb(hwnd, _lp):
        if not u32.IsWindowVisible(hwnd):
            return True
        if u32.GetWindowTextLengthW(hwnd) <= 0:
            return True
        pid = wt.DWORD(0)
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True
        pname = _proc_name_for_pid(pid.value)
        if pname in want_procs:
            rect = wt.RECT()
            if u32.GetWindowRect(hwnd, ctypes.byref(rect)):
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w >= 120 and h >= 80:
                    found.append(int(hwnd))
                    return False
        return True

    try:
        u32.EnumWindows(WNDENUMPROC(_cb), 0)
    except Exception:
        return False
    if not found:
        return False

    hwnd = found[0]
    try:
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            u32.ShowWindow(hwnd, 5)  # SW_SHOW
        fg = u32.GetForegroundWindow()
        cur_tid = k32.GetCurrentThreadId()
        fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
        tgt_tid = u32.GetWindowThreadProcessId(hwnd, None)
        attached_fg = False
        attached_tgt = False
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(u32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid:
            attached_tgt = bool(u32.AttachThreadInput(cur_tid, tgt_tid, True))
        try:
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
        finally:
            if attached_tgt:
                u32.AttachThreadInput(cur_tid, tgt_tid, False)
            if attached_fg:
                u32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception:
        return False


def _list_shortcuts(ttl=60.0):
    """扫描桌面与开始菜单快捷方式（缓存 60s），避免每次全盘遍历。"""
    now = time.time()
    if now - _SHORTCUT_CACHE["ts"] < ttl and _SHORTCUT_CACHE["items"]:
        return _SHORTCUT_CACHE["items"]
    home = os.path.expanduser("~")
    roots = [
        get_known_folder("Desktop"),
        os.path.join(home, "Desktop"),
        r"C:\Users\Public\Desktop",
        os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"),
                     r"Microsoft\Windows\Start Menu\Programs"),
        os.path.join(os.environ.get("AppData", ""),
                     r"Microsoft\Windows\Start Menu\Programs"),
    ]
    items = []
    seen = set()
    for rt in roots:
        if not rt or not os.path.isdir(rt):
            continue
        for dp, dn, fn in os.walk(rt):
            dn[:] = [d for d in dn if not d.startswith(".")]
            for name in fn:
                low = name.lower()
                if not low.endswith((".lnk", ".url")):
                    continue
                full = os.path.join(dp, name)
                if full.lower() in seen:
                    continue
                seen.add(full.lower())
                stem = os.path.splitext(name)[0].lower()
                # 排除卸载快捷方式
                if "uninstall" in stem or "卸载" in stem:
                    continue
                items.append((stem, name, full))
    _SHORTCUT_CACHE["ts"] = now
    _SHORTCUT_CACHE["items"] = items
    return items


def find_shortcut(query):
    """按应用名/别名匹配开始菜单或桌面快捷方式（防跨品牌子串污染：如火狐浏览器≠Edge、QQ音乐≠QQ）。"""
    q = (query or "").strip().lower()
    if not q:
        return None
    terms = [q]
    if q in APP_SYNONYMS:
        for s in APP_SYNONYMS[q]:
            if s not in terms:
                terms.append(s)
    else:
        # 仅按关键词长度降序匹配最具体同义词，绝不让短通用词（如「浏览器」「qq」）跨品牌污染
        best_syns = ()
        for k in sorted(APP_SYNONYMS.keys(), key=len, reverse=True):
            if k in ("浏览器", "qq") and q != k:
                continue
            if k in q:
                best_syns = APP_SYNONYMS[k]
                break
        for s in best_syns:
            if s not in terms:
                terms.append(s)
    items = _list_shortcuts()
    best = None
    best_score = -1
    for stem, orig_name, full in items:
        for t in terms:
            if not t:
                continue
            if stem == t:
                score = 100
            elif stem.startswith(t):
                score = 80 - abs(len(stem) - len(t))
            elif t in stem:
                score = 60 - abs(len(stem) - len(t))
            else:
                continue
            # 桌面快捷方式小加权
            if "\\desktop\\" in full.lower():
                score += 5
            if score > best_score:
                best_score = score
                best = (orig_name, full)
    return best


def open_app_or_file(query, find_file_fn=None):
    """统一打开入口：
    1. 内置系统程序别名（中英文）；
    2. 桌面与开始菜单已安装软件快捷方式；
    3. 常用目录按文件名检索（严禁脚本/安装包）。"""
    q = (query or "").strip().strip("。．. ")
    if not q:
        return {"ok": False, "note": "没说要打开什么"}
    ql = q.lower()
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

    # 1. 内置程序别名（两轮：先全部精确匹配，再按名称长度降序包含匹配，防「浏览器」抢掉「谷歌浏览器/火狐浏览器」）
    other_browsers = ("chrome", "谷歌", "firefox", "火狐", "360", "夸克", "brave")
    exact_hits = [(n, t) for n, t in BUILTIN_APPS.items() if ql == n.lower()]
    sub_hits = [
        (n, t) for n, t in sorted(BUILTIN_APPS.items(), key=lambda kv: len(kv[0]), reverse=True)
        if ql != n.lower() and n.lower() in ql
        and not (n == "浏览器" and any(ob in ql for ob in other_browsers))
    ]
    for name, target in exact_hits + sub_hits:
        try:
            lr = _launch_builtin_target(target, name)
            if lr.get("hot_switched"):
                return {"ok": True, "opened": lr.get("opened") or name, "hot_switched": True, "note": "已瞬间切回 %s" % name}
            return {"ok": True, "opened": lr.get("opened") or name, "note": "打开了 %s" % name}
        except Exception:
            # 比如 chrome.exe 不在 PATH 且未安装时继续走快捷方式检索
            pass

    # 2. 开始菜单 / 桌面快捷方式
    sc = find_shortcut(q)
    if sc:
        orig_name, full = sc
        try:
            os.startfile(full)
            label = os.path.splitext(orig_name)[0]
            return {"ok": True, "opened": full, "note": "打开了 %s" % label}
        except Exception as e:
            return {"ok": False, "found": full, "note": "找到了 %s 但没打开成: %r" % (orig_name, e)}

    # 2b. 注册表已关联办公软件兜底（WPS / Word / Excel / PPT）
    reg_exe = _find_registered_office_app(ql)
    if reg_exe:
        try:
            subprocess.Popen([reg_exe], creationflags=cflags)
            return {"ok": True, "opened": reg_exe, "note": "打开了 %s" % q}
        except Exception as e:
            return {"ok": False, "found": reg_exe, "note": "找到了 %s 但没打开成: %r" % (q, e)}

    # 3. 常用目录文件检索
    if find_file_fn is not None:
        path = find_file_fn(q)
        if path:
            ext = os.path.splitext(path)[1].lower()
            if ext in _DANGEROUS_EXTS:
                return {"ok": False, "found": path, "note": "找到的是脚本/安装包，没直接打开"}
            try:
                os.startfile(path)
                return {"ok": True, "opened": path, "note": "打开了 %s" % os.path.basename(path)}
            except Exception:
                return {"ok": False, "found": path, "note": "找到了但没打开成"}

    return {"ok": False, "note": "没找到「%s」" % q}


# ---- 高频操作「本地秒开」规则直判（常用网站 + 直达搜索 + 208 个本机软件，零大模型延迟） ----
POPULAR_WEBSITES = {
    "b站": ("B站", "https://www.bilibili.com"),
    "哔哩哔哩": ("B站", "https://www.bilibili.com"),
    "bilibili": ("B站", "https://www.bilibili.com"),
    "小破站": ("B站", "https://www.bilibili.com"),
    "抖音": ("抖音", "https://www.douyin.com"),
    "douyin": ("抖音", "https://www.douyin.com"),
    "微博": ("微博", "https://weibo.com"),
    "weibo": ("微博", "https://weibo.com"),
    "知乎": ("知乎", "https://www.zhihu.com"),
    "zhihu": ("知乎", "https://www.zhihu.com"),
    "小红书": ("小红书", "https://www.xiaohongshu.com"),
    "xiaohongshu": ("小红书", "https://www.xiaohongshu.com"),
    "淘宝": ("淘宝", "https://www.taobao.com"),
    "天猫": ("天猫", "https://www.tmall.com"),
    "京东": ("京东", "https://www.jd.com"),
    "百度": ("百度", "https://www.baidu.com"),
    "谷歌": ("Google", "https://www.google.com"),
    "google": ("Google", "https://www.google.com"),
    "youtube": ("YouTube", "https://www.youtube.com"),
    "油管": ("YouTube", "https://www.youtube.com"),
    "github": ("GitHub", "https://github.com"),
    "豆瓣": ("豆瓣", "https://www.douban.com"),
    "腾讯视频": ("腾讯视频", "https://v.qq.com"),
    "爱奇艺": ("爱奇艺", "https://www.iqiyi.com"),
    "优酷": ("优酷", "https://www.youku.com"),
    "芒果tv": ("芒果TV", "https://www.mgtv.com"),
    "网易云网页": ("网易云音乐", "https://music.163.com"),
    "贴吧": ("百度贴吧", "https://tieba.baidu.com"),
    "百度贴吧": ("百度贴吧", "https://tieba.baidu.com"),
    "虎牙": ("虎牙直播", "https://www.huya.com"),
    "斗鱼": ("斗鱼直播", "https://www.douyu.com"),
    "高德地图": ("高德地图", "https://ditu.amap.com"),
    "百度地图": ("百度地图", "https://map.baidu.com"),
    "百度翻译": ("百度翻译", "https://fanyi.baidu.com"),
    "deepl": ("DeepL 翻译", "https://www.deepl.com/translator"),
    "gmail": ("Gmail", "https://mail.google.com"),
    "谷歌文档": ("Google Docs", "https://docs.google.com"),
    "notion": ("Notion", "https://www.notion.so"),
    "chatgpt": ("ChatGPT", "https://chatgpt.com"),
    "gemini": ("Gemini", "https://gemini.google.com"),
    "ai studio": ("Google AI Studio", "https://aistudio.google.com"),
    "微信读书": ("微信读书", "https://weread.qq.com"),
    "起点": ("起点中文网", "https://www.qidian.com"),
    "晋江": ("晋江文学城", "https://www.jjwxc.net"),
    "米游社": ("米游社", "https://www.miyoushe.com"),
    "库街区": ("库街区", "https://www.kurobbs.com"),
}

SITE_SEARCH_URLS = {
    "b站": ("B站", "https://search.bilibili.com/all?keyword={q}"),
    "哔哩哔哩": ("B站", "https://search.bilibili.com/all?keyword={q}"),
    "bilibili": ("B站", "https://search.bilibili.com/all?keyword={q}"),
    "抖音": ("抖音", "https://www.douyin.com/search/{q}"),
    "微博": ("微博", "https://s.weibo.com/weibo?q={q}"),
    "知乎": ("知乎", "https://www.zhihu.com/search?type=content&q={q}"),
    "小红书": ("小红书", "https://www.xiaohongshu.com/search_result?keyword={q}"),
    "xhs": ("小红书", "https://www.xiaohongshu.com/search_result?keyword={q}"),
    "淘宝": ("淘宝", "https://s.taobao.com/search?q={q}"),
    "京东": ("京东", "https://search.jd.com/Search?keyword={q}"),
    "百度": ("百度", "https://www.baidu.com/s?wd={q}"),
    "谷歌": ("Google", "https://www.google.com/search?q={q}"),
    "google": ("Google", "https://www.google.com/search?q={q}"),
    "youtube": ("YouTube", "https://www.youtube.com/results?search_query={q}"),
    "油管": ("YouTube", "https://www.youtube.com/results?search_query={q}"),
    "github": ("GitHub", "https://github.com/search?q={q}"),
    "豆瓣": ("豆瓣", "https://www.douban.com/search?q={q}"),
}

# 多步复合动作特征词：出现这些词时不走本地秒开，交给多步桌面规划器完成
_COMPOUND_HINTS = (
    "发消息", "发给", "回复", "私信", "评论", "点赞", "下载", "登录",
    "改设置", "调设置", "修改设置", "改一下", "调一下", "写一篇", "写一封", "写一份", "写个", "新建", "删除", "关闭",
    "然后", "再帮我", "并且", "接着", "顺便",
)


def _find_registered_office_app(key):
    """通过 Windows 文件关联注册表通用解析本机 WPS/Word/Excel/PPT 可执行路径（零私人硬编码路径）。"""
    import re as _re
    import winreg
    ext_map = {
        "wps": (".docx", "WPS.Docx.6", "KWPS.Document.12"),
        "wps office": (".docx", "WPS.Docx.6", "KWPS.Document.12"),
        "word": (".docx", "Word.Document.12", "WPS.Docx.6"),
        "excel": (".xlsx", "Excel.Sheet.12", "ET.Xlsx.6"),
        "ppt": (".pptx", "PowerPoint.Show.12", "WPP.Pptx.6"),
        "powerpoint": (".pptx", "PowerPoint.Show.12", "WPP.Pptx.6"),
    }
    candidates = ext_map.get(str(key or "").strip().lower())
    if not candidates:
        return None
    progids = []
    ext = candidates[0]
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, ext) as k:
            val = winreg.QueryValueEx(k, "")[0]
            if val:
                progids.append(str(val))
    except Exception:
        pass
    for p in candidates[1:]:
        if p not in progids:
            progids.append(p)
    for pid in progids:
        try:
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, pid + r"\shell\open\command") as k:
                cmd = str(winreg.QueryValueEx(k, "")[0] or "")
            m = _re.match(r'^"([^"]+\.exe)"', cmd, _re.I) or _re.match(r'^([^\s]+\.exe)', cmd, _re.I)
            if m and os.path.isfile(m.group(1)):
                exe_path = m.group(1)
                if key.lower().startswith("wps") and "wps" not in exe_path.lower() and "kingsoft" not in exe_path.lower():
                    continue
                return exe_path
        except Exception:
            continue
    return None


def _normalize_target(s):
    s = (s or "").strip()
    for p in ("一下", "那个", "这个", "我的", "电脑里的", "网页版", "官网"):
        if s.startswith(p):
            s = s[len(p):].strip()
    for suf in ("吧", "呀", "啊", "哦", "呢", "一下", "网页", "网站", "官网", "软件", "应用"):
        if s.endswith(suf) and len(s) > len(suf):
            s = s[:-len(suf)].strip()
    return s.strip(" 。！!？?，,、\"'“”《》")


# 通用界面词黑名单：说「进入游戏」「打开主页」这类应用内操作时，绝不误判为秒开桌面快捷方式
_GENERIC_UI_TARGETS = {
    "游戏", "界面", "页面", "主页", "首页", "房间", "对局", "世界",
    "大厅", "下一步", "下一页", "设置", "账号", "登录", "确定", "继续", "开始",
}


def is_foreground_elevated():
    """纯只读检测：判断前台窗口是否以管理员权限运行而当前 POYO 为普通权限（Windows UIPI 会静默拦截点击）。"""
    try:
        k32 = ctypes.windll.kernel32
        adv = ctypes.windll.advapi32
        u32 = ctypes.windll.user32
        TOKEN_QUERY = 0x0008
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        TokenElevation = 20

        def _proc_elevated(hproc):
            tok = ctypes.c_void_p()
            if not adv.OpenProcessToken(hproc, TOKEN_QUERY, ctypes.byref(tok)):
                return None
            try:
                elev = ctypes.c_ulong(0)
                ret = ctypes.c_ulong(0)
                ok = adv.GetTokenInformation(tok, TokenElevation, ctypes.byref(elev), ctypes.sizeof(elev), ctypes.byref(ret))
                return bool(elev.value) if ok else None
            finally:
                k32.CloseHandle(tok)

        # 若 POYO 自身已是管理员，则不存在 UIPI 拦截
        me = k32.GetCurrentProcess()
        if _proc_elevated(me):
            return False

        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = ctypes.c_ulong(0)
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return False
        hp = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hp:
            # 无法以受限查询打开，大概率受保护/高权限进程
            return False
        try:
            res = _proc_elevated(hp)
            return bool(res)
        finally:
            k32.CloseHandle(hp)
    except Exception:
        return False


def _match_local_sys_action(raw):
    """0.1 秒本地系统控制直判（零模型消耗）：音量、静音、截屏存图、常用文件夹、锁屏。"""
    import re
    s = (raw or "").strip(" 。！!？?，,")
    if not s or len(s) > 22:
        return None
    if re.search(r"(?:音量|声音).*(?:大一点|大点|调大|调高|加大|提高|加一下)|(?:调大|调高|加大)(?:一下|一点|些)?(?:音量|声音)|^(?:帮我|给我)?大声(?:一点|点)$", s):
        return {"kind": "sys_action", "target": "vol_up", "label": "调大系统音量"}
    if re.search(r"(?:音量|声音).*(?:小一点|小点|调小|调低|减小|降低|减一下)|(?:调小|调低|减小)(?:一下|一点|些)?(?:音量|声音)|^(?:帮我|给我)?小声(?:一点|点)$", s):
        return {"kind": "sys_action", "target": "vol_down", "label": "调小系统音量"}
    if re.search(r"^(?:把|帮我|给我)?(?:电脑|系统)?(?:静音|取消静音|解除静音|关掉声音|打开声音)$", s):
        return {"kind": "sys_action", "target": "vol_mute", "label": "切换电脑静音"}
    if re.search(r"^(?:帮我|给我)?(?:截屏存图|截个图保存|保存截图|截屏保存|截个图|截个屏|截一张图|截屏|截图)$", s):
        return {"kind": "sys_action", "target": "save_shot", "label": "截屏保存"}
    if re.search(r"^(?:帮我|给我)?(?:打开|开一下)(?:我的)?(?:下载文件夹|下载目录|downloads?)$", s, flags=re.I):
        return {"kind": "sys_action", "target": "open_downloads", "label": "下载文件夹"}
    if re.search(r"^(?:帮我|给我)?(?:打开|开一下)(?:我的)?(?:桌面(?:文件夹|目录)?)$", s):
        return {"kind": "sys_action", "target": "open_desktop", "label": "桌面文件夹"}
    if re.search(r"^(?:帮我|给我)?(?:打开|开一下)(?:我的)?(?:文档(?:文件夹|目录))$", s):
        return {"kind": "sys_action", "target": "open_documents", "label": "文档文件夹"}
    if re.search(r"^(?:帮我|给我)?(?:打开|开一下)(?:我的)?(?:截图文件夹|截图目录)$", s):
        return {"kind": "sys_action", "target": "open_shots", "label": "截图文件夹"}
    if re.search(r"^(?:帮我|给我)?(?:锁屏|锁定电脑|锁一下屏)$", s):
        return {"kind": "sys_action", "target": "lock_screen", "label": "锁定电脑"}
    return None


def match_fast_open(text):
    """本地规则毫秒直判：命中「本地系统控制」「打开常用网站」「去某站搜XXX」「打开本机已索引软件」
    时返回动作字典；未命中或属于复杂多步任务时返回 None（交回大模型）。"""
    import re
    raw = (text or "").strip().strip("。！!？? \t\r\n")
    # 剥离口语开头的唤醒词与结尾语气词（如「Poyo帮我开一下B站吧」→「帮我开一下B站」）
    raw = re.sub(r"^(?:poyo|波哟|啵啵|波波|宝宝|小爱|嗨|喂|那个)[，,\s]*", "", raw, flags=re.I).strip()
    raw = re.sub(r"(?:吧|呀|啊|哦|呢|哈|啦|呗)+$", "", raw).strip(" 。！!？?，,")
    if not raw or len(raw) > 48:
        return None
    # 涂鸦/陪看等专属口令不抢
    if any(k in raw for k in ("涂鸦", "画板", "陪看")):
        return None
    sys_hit = _match_local_sys_action(raw)
    if sys_hit:
        return sys_hit
    if any(h in raw for h in _COMPOUND_HINTS):
        return None

    # 0. B 站搜 UP 主秒开直达：如「去B站搜言言抱枕这个UP主」「搜一下言言抱枕这个up主看看主页」
    m_up = re.match(
        r"^(?:请|麻烦|你|帮我|给我|我要|我想)?(?:去|在|到|上)?(?:b站|B站|哔哩哔哩|bilibili)?\s*(?:搜一下|搜索|搜|找一下|查一下)\s*(.+?)(?:这个|的)?\s*(?:up主|UP主|Up主|uP主)(?:.*)?$",
        raw,
    )
    if m_up:
        kw = m_up.group(1).strip(" 。！!？?，,、\"'“”《》")
        if kw and len(kw) <= 24:
            url = "https://search.bilibili.com/upuser?keyword=" + urllib.parse.quote(kw)
            return {"kind": "url", "label": "在B站找UP主「%s」" % kw, "target": url}

    # 1. 站点直达搜索：如「去 B 站搜猫猫」「在知乎搜索显卡」「百度一下鸣潮」
    m_s = re.match(
        r"^(?:请|麻烦|你|帮我|给我|我要|我想)?(?:去|在|到|上|用)?\s*([A-Za-z0-9\u4e00-\u9fff ]{1,12}?)\s*(?:搜一下|搜索|搜|查一下|找一下)\s*(.+)$",
        raw,
    )
    if m_s:
        site_raw = re.sub(r"\s+", "", m_s.group(1)).lower()
        kw = m_s.group(2).strip(" 。！!？?")
        if kw and site_raw in SITE_SEARCH_URLS:
            label, tpl = SITE_SEARCH_URLS[site_raw]
            if label == "B站" and re.search(r"up主|主页", kw, flags=re.I):
                kw_clean = re.sub(r"(?:这个|的)?(?:up主|主页|给我看一下|看一下).*$", "", kw, flags=re.I).strip(" ，,。！!")
                if kw_clean:
                    return {"kind": "url", "label": "在B站找UP主「%s」" % kw_clean,
                            "target": "https://search.bilibili.com/upuser?keyword=" + urllib.parse.quote(kw_clean)}
            url = tpl.format(q=urllib.parse.quote(kw))
            return {"kind": "url", "label": "在%s搜索「%s」" % (label, kw), "target": url}
    m_bd = re.match(r"^(?:帮我|给我)?(?:百度|谷歌|google)一下\s*(.+)$", raw, flags=re.I)
    if m_bd:
        kw = m_bd.group(1).strip(" 。！!？?")
        if kw:
            is_g = raw.lower().find("谷歌") >= 0 or raw.lower().find("google") >= 0
            label = "Google" if is_g else "百度"
            tpl = SITE_SEARCH_URLS["google" if is_g else "百度"][1]
            return {"kind": "url", "label": "在%s搜索「%s」" % (label, kw),
                    "target": tpl.format(q=urllib.parse.quote(kw))}

    # 2. 纯打开意图：「打开 XXX」「帮我打开 XXX」「开B站」「开一下 XXX」「去 B 站」
    m_o = re.match(
        r"^(?:请|麻烦|你|帮我|给我|我要|我想)?(?:打开|开一下|开启|开|启动|运行|进入|去|上)\s*(?:一下|个)?\s*(.+)$",
        raw,
    )
    if not m_o:
        return None
    target = _normalize_target(m_o.group(1))
    # 去掉目标末尾多余口语「一下/看看/网页/软件」防误漏（如「开B站看看」→「B站」）
    target = re.sub(r"(?:一下|看看|吧|呀|啊)$", "", target).strip()
    if not target or target in _GENERIC_UI_TARGETS:
        return None
    tl = re.sub(r"\s+", "", target).lower()

    # 2a. 常用网站优先命中（如 B站 / 抖音 / 微博 / 知乎 / 小红书 / GitHub）
    if tl in POPULAR_WEBSITES:
        label, url = POPULAR_WEBSITES[tl]
        return {"kind": "url", "label": label, "target": url}
    if target.lower() in POPULAR_WEBSITES:
        label, url = POPULAR_WEBSITES[target.lower()]
        return {"kind": "url", "label": label, "target": url}

    # 2b. 内置系统应用（中英文精确匹配）
    for name, exe in BUILTIN_APPS.items():
        if tl == name.lower().replace(" ", "") or target.lower() == name.lower():
            return {"kind": "builtin", "label": target, "target": exe}

    # 2c. 已索引的桌面 + 开始菜单本机快捷方式（毫秒级内存检索）
    sc = find_shortcut(target)
    if sc:
        orig_name, full = sc
        label = os.path.splitext(orig_name)[0]
        return {"kind": "shortcut", "label": label, "target": full}

    # 2d. 注册表已关联办公软件兜底（优先读预热缓存，无桌面快捷方式也能秒开）
    reg_exe = _OFFICE_EXE_CACHE.get(tl) or _find_registered_office_app(tl) or _find_registered_office_app(target)
    if reg_exe:
        _OFFICE_EXE_CACHE[tl] = reg_exe
        return {"kind": "builtin", "label": target.upper() if tl in ("wps", "ppt") else target, "target": reg_exe}

    return None


def execute_fast_open(match):
    """毫秒级执行 match_fast_open 的命中结果，零模型开销（已开软件优先热切前台）。"""
    if not match:
        return {"ok": False, "note": "未命中本地秒开"}
    kind = match.get("kind")
    target = match.get("target") or ""
    label = match.get("label") or target
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        if kind == "url":
            os.startfile(target)
            msg = ("正在%s" % label) if label.startswith("在") else ("秒开 %s" % label)
            return {"ok": True, "opened": target, "note": msg, "fast_open": True}
        if kind == "builtin":
            try:
                lr = _launch_builtin_target(target, label)
            except Exception:
                sc = find_shortcut(label)
                if sc:
                    os.startfile(sc[1])
                    return {"ok": True, "opened": sc[1], "note": "秒开 %s" % label, "fast_open": True}
                raise
            if lr.get("hot_switched"):
                return {"ok": True, "opened": lr.get("opened") or target, "hot_switched": True,
                        "note": "已瞬间切回 %s" % label, "fast_open": True}
            return {"ok": True, "opened": lr.get("opened") or target, "note": "秒开 %s" % label, "fast_open": True}
        if kind == "shortcut":
            if not target.lower().endswith(".url") and _focus_running_app(target, label):
                return {"ok": True, "opened": target, "hot_switched": True,
                        "note": "已瞬间切回 %s" % label, "fast_open": True}
            os.startfile(target)
            return {"ok": True, "opened": target, "note": "秒开 %s" % label, "fast_open": True}
        if kind == "sys_action":
            u32 = ctypes.windll.user32
            if target in ("vol_up", "vol_down", "vol_mute"):
                vk = 0xAF if target == "vol_up" else (0xAE if target == "vol_down" else 0xAD)
                taps = 1 if target == "vol_mute" else 5
                for _ in range(taps):
                    u32.keybd_event(vk, 0, 0, 0)
                    u32.keybd_event(vk, 0, 2, 0)
                    time.sleep(0.02)
                return {"ok": True, "note": "已%s" % label, "fast_open": True}
            if target == "save_shot":
                from app import screen as _scr
                png = _scr.grab_png()
                out_dir = os.path.join(get_known_folder("Pictures"), "POYO_Screenshots")
                os.makedirs(out_dir, exist_ok=True)
                fname = "POYO_" + time.strftime("%Y%m%d_%H%M%S") + ".png"
                fpath = os.path.join(out_dir, fname)
                with open(fpath, "wb") as f:
                    f.write(png)
                return {"ok": True, "opened": fpath,
                        "note": "已截屏保存到 图片\\POYO_Screenshots\\%s" % fname, "fast_open": True}
            if target == "open_downloads":
                p = get_known_folder("Downloads")
                os.startfile(p)
                return {"ok": True, "opened": p, "note": "已打开下载文件夹", "fast_open": True}
            if target == "open_desktop":
                p = get_known_folder("Desktop")
                os.startfile(p)
                return {"ok": True, "opened": p, "note": "已打开桌面文件夹", "fast_open": True}
            if target == "open_documents":
                p = get_known_folder("Documents")
                os.startfile(p)
                return {"ok": True, "opened": p, "note": "已打开文档文件夹", "fast_open": True}
            if target == "open_shots":
                p = os.path.join(get_known_folder("Pictures"), "POYO_Screenshots")
                os.makedirs(p, exist_ok=True)
                os.startfile(p)
                return {"ok": True, "opened": p, "note": "已打开 POYO 截图文件夹", "fast_open": True}
            if target == "lock_screen":
                u32.LockWorkStation()
                return {"ok": True, "note": "已为你锁定电脑", "fast_open": True}
    except Exception as e:
        return {"ok": False, "note": "打开 %s 失败: %r" % (label, e), "fast_open": True}
    return {"ok": False, "note": "未知打开类型"}
