# -*- coding: utf-8 -*-
"""涂鸦画板（双层无钩子蒙版 + 苹果风真圆角悬浮胶囊工具条）：
核心体验：
  1. 与 POYO 悬浮胶囊同款柔和圆角悬浮胶囊 UI（纯色键透明圆角，告别方框土味按钮）：
     内置 6 颗奶油马卡龙/高频色珠（草莓粉/珊瑚红/暖柠黄/天空蓝/薄荷绿/石墨灰），
     支持点色珠、按数字键 1-6 或滚轮 0ms 换色；
  2. 逐笔撤回（点「撤回」或 Ctrl+Z），支持自由手绘与 Shift+拖动整齐矩形框；
  3. 「操作桌面 / 继续画」一键穿透切换（点按钮或在画画态按 Tab）：
     切到「操作桌面」后，画好的标注稳稳留在屏幕上，鼠标键盘 100% 穿透给下层软件正常点按钮，
     随时点底部「继续画」回到画画；
  4. 右键清屏、按 Esc 一键干净退出恢复桌面。
"""
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import re
import time
import tkinter as tk

PROBE = os.environ.get("BUDDY_DOODLE_PROBE_OUT", "")
CMD = os.environ.get("BUDDY_DOODLE_CMD", "")
QUIT_FILE = os.environ.get("BUDDY_DOODLE_QUIT_FILE", "")
META_FILE = os.environ.get("BUDDY_DOODLE_META_FILE", "")
INIT_COLOR = (os.environ.get("BUDDY_DOODLE_COLOR", "") or "#ff6b9d").strip()
if not re.match(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$", INIT_COLOR) or INIT_COLOR.lower() in ("#000", "#000000", "#010101"):
    INIT_COLOR = "#ff6b9d"
try:
    LIFE = int(os.environ.get("BUDDY_DOODLE_LIFE", "300") or "300")
except Exception:
    LIFE = 300

PALETTE = [
    ("粉", INIT_COLOR if INIT_COLOR.lower() not in ("#fb7185", "#f59e0b", "#38bdf8", "#34d399", "#27272a") else "#ff6b9d"),
    ("红", "#fb7185"),
    ("黄", "#f59e0b"),
    ("蓝", "#38bdf8"),
    ("绿", "#34d399"),
    ("墨", "#27272a"),
]

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x00000002

HWND_TOPMOST = wt.HWND(-1)
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_SHOWWINDOW = 0x0040
GA_ROOT = 2

SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
VK_ESCAPE = 0x1B
VK_TAB = 0x09
VK_CONTROL = 0x11
VK_Z = 0x5A

_u32 = ctypes.windll.user32
_u32.GetWindowLongW.restype = ctypes.c_long
_u32.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
_u32.SetWindowLongW.restype = ctypes.c_long
_u32.SetWindowLongW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_long]
_u32.SetLayeredWindowAttributes.restype = wt.BOOL
_u32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, ctypes.c_byte, wt.DWORD]
_u32.SetWindowPos.restype = wt.BOOL
_u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
_u32.GetAncestor.restype = wt.HWND
_u32.GetAncestor.argtypes = [wt.HWND, ctypes.c_uint]
_u32.GetAsyncKeyState.restype = ctypes.c_short
_u32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_u32.GetSystemMetrics.restype = ctypes.c_int
_u32.GetSystemMetrics.argtypes = [ctypes.c_int]

try:
    _u32.SetProcessDpiAwarenessContext.restype = wt.BOOL
    _u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        _u32.SetProcessDPIAware()
    except Exception:
        pass


def set_click_through(hwnd, enable):
    ex = _u32.GetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE)
    nx = (ex | WS_EX_LAYERED | WS_EX_TRANSPARENT) if enable else \
        ((ex | WS_EX_LAYERED) & ~WS_EX_TRANSPARENT)
    if nx != ex:
        _u32.SetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE, nx)
        _u32.SetWindowPos(wt.HWND(hwnd), None, 0, 0, 0, 0,
                          SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER |
                          SWP_NOACTIVATE | SWP_FRAMECHANGED)
    return bool(nx & WS_EX_TRANSPARENT)


def get_click_through(hwnd):
    try:
        ex = _u32.GetWindowLongW(wt.HWND(hwnd), GWL_EXSTYLE)
        return bool(ex & WS_EX_TRANSPARENT)
    except Exception:
        return None


def _screen_bounds():
    pw = int(_u32.GetSystemMetrics(SM_CXSCREEN) or 1920)
    ph = int(_u32.GetSystemMetrics(SM_CYSCREEN) or 1080)
    vx = int(_u32.GetSystemMetrics(SM_XVIRTUALSCREEN) or 0)
    vy = int(_u32.GetSystemMetrics(SM_YVIRTUALSCREEN) or 0)
    vw = int(_u32.GetSystemMetrics(SM_CXVIRTUALSCREEN) or pw)
    vh = int(_u32.GetSystemMetrics(SM_CYVIRTUALSCREEN) or ph)
    if vw <= 0 or vh <= 0:
        vx, vy, vw, vh = 0, 0, pw, ph
    return vx, vy, vw, vh, pw, ph


VX, VY, VW, VH, PW, PH = _screen_bounds()
GEOM = "%dx%d%+d%+d" % (VW, VH, VX, VY)

# ---------- 1. 底层承接蒙版（bAlpha=1） ----------
shield = tk.Tk()
shield.title("BuddyDoodleShield")
shield.overrideredirect(True)
shield.geometry(GEOM)
shield.configure(bg="black", cursor="crosshair")
shield.attributes("-topmost", True)
shield.attributes("-alpha", 0.01)

shield_area = tk.Frame(shield, bg="black", cursor="crosshair")
shield_area.pack(fill="both", expand=True)
shield.update_idletasks()
shield.update()

SHIELD_HWND = 0
try:
    SHIELD_HWND = int(_u32.GetAncestor(wt.HWND(shield.winfo_id()), GA_ROOT) or 0)
except Exception:
    SHIELD_HWND = 0

if SHIELD_HWND:
    try:
        ex = _u32.GetWindowLongW(wt.HWND(SHIELD_HWND), GWL_EXSTYLE)
        nx = (ex | WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~(WS_EX_TRANSPARENT | WS_EX_APPWINDOW)
        _u32.SetWindowLongW(wt.HWND(SHIELD_HWND), GWL_EXSTYLE, nx)
        _u32.SetLayeredWindowAttributes(wt.HWND(SHIELD_HWND), 0, 1, LWA_ALPHA)
        _u32.SetWindowPos(wt.HWND(SHIELD_HWND), HWND_TOPMOST, VX, VY, VW, VH,
                          SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
    except Exception:
        pass

# ---------- 2. 顶层笔迹画布（色键挖空黑色 + 全穿透） ----------
ink = tk.Toplevel(shield)
ink.title("BuddyDoodle")
ink.overrideredirect(True)
ink.geometry(GEOM)
ink.configure(bg="black")
ink.attributes("-topmost", True)
try:
    ink.attributes("-transparentcolor", "black")
except Exception:
    pass
ink.transient(shield)

cv = tk.Canvas(ink, bg="black", highlightthickness=0)
cv.pack(fill="both", expand=True)
ink.update_idletasks()
ink.update()

INK_HWND = 0
try:
    INK_HWND = int(_u32.GetAncestor(wt.HWND(ink.winfo_id()), GA_ROOT) or 0)
except Exception:
    INK_HWND = 0

if INK_HWND:
    try:
        ex = _u32.GetWindowLongW(wt.HWND(INK_HWND), GWL_EXSTYLE)
        nx = (ex | WS_EX_LAYERED | WS_EX_TRANSPARENT |
              WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        _u32.SetWindowLongW(wt.HWND(INK_HWND), GWL_EXSTYLE, nx)
        _u32.SetWindowPos(wt.HWND(INK_HWND), HWND_TOPMOST, VX, VY, VW, VH,
                          SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
    except Exception:
        pass

for _vk in (VK_ESCAPE, VK_TAB, VK_Z):
    try:
        _u32.GetAsyncKeyState(_vk)
    except Exception:
        pass

state = {
    "color_idx": 0,
    "color": PALETTE[0][1],
    "passthrough": False,
    "hover": None,
    "last": None,
    "rect_origin": None,
    "rect_id": None,
    "cur_group": [],
    "cur_segs": 0,
    "undo_stack": [],
    "stroke_records": [],
    "strokes": 0,
    "mouse_events": 0,
    "t0": time.time(),
    "initial_click_through": get_click_through(SHIELD_HWND) if SHIELD_HWND else None,
    "last_cmd_error": "",
    "closing": False,
    "esc_prev": bool(_u32.GetAsyncKeyState(VK_ESCAPE) & 0x8000),
    "tab_prev": bool(_u32.GetAsyncKeyState(VK_TAB) & 0x8000),
    "z_prev": False,
    "num_prev": [False] * 6,
}

# ---------- 主屏四边状态框 ----------
def redraw_frame():
    try:
        cv.delete("frame")
        ox, oy = -VX, -VY
        kw = {"outline": state["color"], "width": 3, "tags": "frame"}
        if state["passthrough"]:
            kw["dash"] = (10, 8)
            kw["width"] = 2
        cv.create_rectangle(ox + 3, oy + 3, ox + PW - 4, oy + PH - 4, **kw)
    except Exception:
        pass


redraw_frame()

# ---------- 3. 底部居中真圆角悬浮胶囊工具条（DPI 锁像素尺寸 + 手绘极简矢量图标，绝不裁切不失真） ----------
BAR_W, BAR_H = 584, 58
BAR_X = max(12, (PW - BAR_W) // 2)
BAR_Y = max(24, PH - BAR_H - 56)
TRANS_KEY = "#010101"

bar = tk.Toplevel(shield)
bar.title("BuddyDoodleBar")
bar.overrideredirect(True)
bar.geometry("%dx%d+%d+%d" % (BAR_W, BAR_H, BAR_X, BAR_Y))
bar.configure(bg=TRANS_KEY)
bar.attributes("-topmost", True)
try:
    bar.attributes("-transparentcolor", TRANS_KEY)
except Exception:
    pass
bar.transient(shield)

bcv = tk.Canvas(bar, width=BAR_W, height=BAR_H, bg=TRANS_KEY, highlightthickness=0, cursor="hand2")
bcv.pack(fill="both", expand=True)

BAR_HWND = 0


def keep_bar_top():
    """确保悬浮工具条始终压在透明承接蒙版之上，画完任意笔迹后按钮依旧一触即灵。"""
    try:
        if BAR_HWND:
            _u32.SetWindowPos(wt.HWND(BAR_HWND), HWND_TOPMOST, 0, 0, 0, 0,
                              SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    except Exception:
        pass


def _draw_pill(c, x0, y0, x1, y1, fill, outline="", width=1):
    """在 tkinter Canvas 上绘制顺滑真圆角胶囊（半圆端盖 + 矩形中段）。"""
    r = (y1 - y0) / 2.0
    if r * 2 >= (x1 - x0):
        c.create_oval(x0, y0, x1, y1, fill=fill, outline=outline, width=width if outline else 0)
        return
    c.create_oval(x0, y0, x0 + 2 * r, y1, fill=fill, outline="")
    c.create_oval(x1 - 2 * r, y0, x1, y1, fill=fill, outline="")
    c.create_rectangle(x0 + r, y0, x1 - r, y1, fill=fill, outline="")
    if outline:
        c.create_arc(x0, y0, x0 + 2 * r, y1, start=90, extent=180, style="arc", outline=outline, width=width)
        c.create_arc(x1 - 2 * r, y0, x1, y1, start=270, extent=180, style="arc", outline=outline, width=width)
        c.create_line(x0 + r, y0, x1 - r, y0, fill=outline, width=width)
        c.create_line(x0 + r, y1, x1 - r, y1, fill=outline, width=width)


def _draw_mini_icon(c, kind, ix, iy, color):
    """极简细线矢量小图标（取代笨重系统 Emoji，苹果风清爽精致）。"""
    if kind == "undo":
        # 优雅弯折撤回箭头
        c.create_line(ix + 1, iy - 3, ix - 4, iy - 3, fill=color, width=1.8, capstyle=tk.ROUND)
        c.create_line(ix - 4, iy - 3, ix - 1.5, iy - 5.5, fill=color, width=1.8, capstyle=tk.ROUND)
        c.create_line(ix - 4, iy - 3, ix - 1.5, iy - 0.5, fill=color, width=1.8, capstyle=tk.ROUND)
        c.create_arc(ix - 3, iy - 3, ix + 6, iy + 5, start=-90, extent=180, style="arc", outline=color, width=1.8)
        c.create_line(ix - 2, iy + 5, ix + 2, iy + 5, fill=color, width=1.8, capstyle=tk.ROUND)
    elif kind == "cursor":
        # 精致鼠标指针轮廓
        pts = [ix - 4, iy - 5.5, ix - 4, iy + 4.5, ix - 1, iy + 2, ix + 2, iy + 5.5, ix + 3.5, iy + 4.2, ix + 0.8, iy + 1, ix + 4.5, iy + 1]
        c.create_polygon(pts, fill=color, outline=color, width=0.5)
    elif kind == "pen":
        # 精致斜笔尖
        c.create_line(ix - 4, iy + 4, ix + 3.5, iy - 3.5, fill=color, width=2.0, capstyle=tk.ROUND)
        c.create_line(ix + 1.5, iy - 5, ix + 5, iy - 1.5, fill=color, width=1.6, capstyle=tk.ROUND)
        c.create_oval(ix - 5.2, iy + 2.8, ix - 2.6, iy + 5.4, fill=color, outline="")
    elif kind == "close":
        # 轻盈纤细关闭叉号
        c.create_line(ix - 3.8, iy - 3.8, ix + 3.8, iy + 3.8, fill=color, width=1.9, capstyle=tk.ROUND)
        c.create_line(ix + 3.8, iy - 3.8, ix - 3.8, iy + 3.8, fill=color, width=1.9, capstyle=tk.ROUND)


# 命中热区表：[(tag, x0, y0, x1, y1)]
BAR_ZONES = []


def render_bar():
    bcv.delete("all")
    BAR_ZONES.clear()
    # 外层柔和轻影胶囊＋纯净奶白主胶囊体
    _draw_pill(bcv, 4, 6, BAR_W - 4, BAR_H - 2, fill="#e5e3ec")
    _draw_pill(bcv, 4, 3, BAR_W - 4, BAR_H - 5, fill="#fefeff", outline="#ece9f2", width=1.5)

    cy = (3 + BAR_H - 5) / 2.0

    # 6 颗奶油马卡龙色珠（对称留白，选中态带柔和光环）
    sx = 32
    for i, (_nm, col) in enumerate(PALETTE):
        sel = (i == state["color_idx"])
        hov = (state["hover"] == ("color", i))
        cx = sx + i * 32
        r_dot = 10.5 if (sel or hov) else 9.2
        if sel:
            bcv.create_oval(cx - 14, cy - 14, cx + 14, cy + 14, fill="#ffffff", outline=col, width=2.2)
        elif hov:
            bcv.create_oval(cx - 13, cy - 13, cx + 13, cy + 13, fill="", outline="#d4d4dc", width=1.5)
        bcv.create_oval(cx - r_dot, cy - r_dot, cx + r_dot, cy + r_dot, fill=col, outline="")
        bcv.create_oval(cx - r_dot * 0.48, cy - r_dot * 0.48, cx - r_dot * 0.14, cy - r_dot * 0.14, fill="#ffffff", outline="")
        BAR_ZONES.append((("color", i), cx - 15, cy - 16, cx + 15, cy + 16))

    # 精致竖分隔线
    sep_x = sx + 6 * 32 - 8
    bcv.create_line(sep_x, cy - 11, sep_x, cy + 11, fill="#eae7f0", width=1.5)

    # 4 个真圆角胶囊功能键（负像素字号 -13，100%/125%/150% DPI 均零裁切，支持中英双语）
    has_undo = bool(state["undo_stack"])
    pt = bool(state["passthrough"])
    is_en = str(os.environ.get("BUDDY_LANG", "")).strip().lower().startswith("en")
    font_btn = ("Segoe UI" if is_en else "Microsoft YaHei UI", -13, "bold")
    buttons = [
        ("undo", "undo", "Undo" if is_en else "撤回", 74,
         "#f5f5f8" if state["hover"] != ("btn", "undo") else "#ebebf2",
         "#27272a" if has_undo else "#b4b4be", "#e8e8ee"),
        ("mode", "pen" if pt else "cursor",
         ("Draw" if pt else "Desktop") if is_en else ("继续画" if pt else "操作桌面"), 110,
         state["color"] if pt else ("#f5f5f8" if state["hover"] != ("btn", "mode") else "#ebebf2"),
         "#ffffff" if pt else "#27272a",
         "" if pt else "#e8e8ee"),
        ("clear", None, "Clear" if is_en else "清屏", 58,
         "#f5f5f8" if state["hover"] != ("btn", "clear") else "#ebebf2",
         "#3f3f46", "#e8e8ee"),
        ("exit", "close", "Exit" if is_en else "退出", 74,
         "#fff1f4" if state["hover"] != ("btn", "exit") else "#ffe4ea",
         "#e11d48", "#fecdd6"),
    ]
    bx = sep_x + 12
    for bid, icon_k, label, bw, bg_c, fg_c, bd_c in buttons:
        _draw_pill(bcv, bx, cy - 16, bx + bw, cy + 16, fill=bg_c, outline=bd_c, width=1)
        if icon_k:
            _draw_mini_icon(bcv, icon_k, bx + 18, cy, fg_c)
            bcv.create_text(bx + (bw + 16) / 2.0, cy, text=label, fill=fg_c, font=font_btn)
        else:
            bcv.create_text(bx + bw / 2.0, cy, text=label, fill=fg_c, font=font_btn)
        BAR_ZONES.append((("btn", bid), bx, cy - 17, bx + bw, cy + 17))
        bx += bw + 8


def _hit_bar(x, y):
    for tag, x0, y0, x1, y1 in BAR_ZONES:
        if x0 <= x <= x1 and y0 <= y <= y1:
            return tag
    return None


def select_color(idx):
    idx = int(idx) % len(PALETTE)
    state["color_idx"] = idx
    state["color"] = PALETTE[idx][1]
    redraw_frame()
    render_bar()


def toggle_passthrough(enable=None):
    want = (not state["passthrough"]) if enable is None else bool(enable)
    state["passthrough"] = want
    if SHIELD_HWND:
        set_click_through(SHIELD_HWND, want)
    redraw_frame()
    render_bar()
    keep_bar_top()


def _dump_stroke_meta():
    if not META_FILE:
        return
    try:
        recs = state.get("stroke_records") or []
        payload = {
            "colors": [r.get("color", "") for r in recs if r.get("color")],
            "shapes": [r.get("shape", "freehand") for r in recs],
            "count": len(recs),
            "ts": time.time(),
        }
        with open(META_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    except Exception:
        pass


def undo_last(_e=None):
    if not state["undo_stack"]:
        return
    grp = state["undo_stack"].pop()
    rec = state["stroke_records"].pop() if state["stroke_records"] else None
    for cid in grp:
        try:
            cv.delete(cid)
        except Exception:
            pass
    removed_segs = int(rec.get("segs", 0)) if isinstance(rec, dict) else max(0, len(grp) - 1)
    state["strokes"] = max(0, state["strokes"] - removed_segs)
    _dump_stroke_meta()
    render_bar()


def clear_strokes():
    cv.delete("stroke")
    state["undo_stack"].clear()
    state["stroke_records"].clear()
    state["cur_group"] = []
    state["cur_segs"] = 0
    state["strokes"] = 0
    _dump_stroke_meta()
    render_bar()


def on_bar_motion(e):
    h = _hit_bar(e.x, e.y)
    if h != state["hover"]:
        state["hover"] = h
        render_bar()


def on_bar_leave(_e):
    if state["hover"] is not None:
        state["hover"] = None
        render_bar()


def on_bar_click(e):
    hit = _hit_bar(e.x, e.y)
    if not hit:
        return
    kind, val = hit
    if kind == "color":
        select_color(val)
    elif kind == "btn":
        if val == "undo":
            undo_last()
        elif val == "mode":
            toggle_passthrough()
        elif val == "clear":
            clear_strokes()
        elif val == "exit":
            quit_doodle()


bcv.bind("<Motion>", on_bar_motion)
bcv.bind("<Leave>", on_bar_leave)
bcv.bind("<Button-1>", on_bar_click)

render_bar()
bar.update_idletasks()
bar.update()

BAR_HWND = 0
try:
    BAR_HWND = int(_u32.GetAncestor(wt.HWND(bar.winfo_id()), GA_ROOT) or 0)
except Exception:
    BAR_HWND = 0

if BAR_HWND:
    try:
        ex = _u32.GetWindowLongW(wt.HWND(BAR_HWND), GWL_EXSTYLE)
        nx = (ex | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE) & ~WS_EX_APPWINDOW
        _u32.SetWindowLongW(wt.HWND(BAR_HWND), GWL_EXSTYLE, nx)
        _u32.SetWindowPos(wt.HWND(BAR_HWND), HWND_TOPMOST, BAR_X, BAR_Y, BAR_W, BAR_H,
                          SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
    except Exception:
        pass

try:
    ink.lift(shield)
    bar.lift(ink)
except Exception:
    pass


def draw_dot(x, y):
    r = 2.5
    cid = cv.create_oval(x - r, y - r, x + r, y + r,
                         fill=state["color"], outline=state["color"], tags="stroke")
    state["cur_group"].append(cid)


def draw_segment(x0, y0, x1, y1):
    cid = cv.create_line(x0, y0, x1, y1, fill=state["color"], width=5,
                         capstyle=tk.ROUND, smooth=True, tags="stroke")
    state["cur_group"].append(cid)
    state["cur_segs"] += 1
    state["strokes"] += 1


def _sanitize_points(points):
    pts = []
    if not isinstance(points, (list, tuple)):
        return pts
    for item in points:
        if not isinstance(item, (list, tuple)) or len(item) < 2:
            continue
        x, y = item[0], item[1]
        if x is None or y is None or isinstance(x, bool) or isinstance(y, bool):
            continue
        try:
            fx = float(x)
            fy = float(y)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(fx) and math.isfinite(fy)):
            continue
        pts.append((int(round(fx)), int(round(fy))))
    return pts


def add_stroke_points(points, shape="freehand"):
    pts = _sanitize_points(points)
    state["cur_group"] = []
    state["cur_segs"] = 0
    if not pts:
        return state["strokes"]
    if shape == "rect" and len(pts) >= 2:
        x0, y0 = pts[0]
        x1, y1 = pts[-1]
        rid = cv.create_rectangle(x0, y0, x1, y1, outline=state["color"], width=4, tags="stroke")
        state["cur_group"].append(rid)
        state["cur_segs"] = 1
        state["strokes"] += 1
    else:
        draw_dot(pts[0][0], pts[0][1])
        for i in range(1, len(pts)):
            draw_segment(pts[i - 1][0], pts[i - 1][1], pts[i][0], pts[i][1])
    if state["cur_group"]:
        state["undo_stack"].append(list(state["cur_group"]))
        state["stroke_records"].append({
            "color": state["color"],
            "shape": "rect" if shape == "rect" and len(pts) >= 2 else "freehand",
            "segs": state["cur_segs"],
        })
        state["cur_group"] = []
        state["cur_segs"] = 0
        _dump_stroke_meta()
        render_bar()
    return state["strokes"]


def _shift_held(e):
    try:
        if getattr(e, "state", 0) & 0x0001:
            return True
        return bool(_u32.GetAsyncKeyState(0x10) & 0x8000)
    except Exception:
        return False


def on_down(e):
    if state["passthrough"]:
        return
    # 双保险：万一点击落在工具条坐标范围内，直接转发给工具条并抬升工具条层序
    if BAR_X <= e.x_root <= BAR_X + BAR_W and BAR_Y <= e.y_root <= BAR_Y + BAR_H:
        keep_bar_top()
        class _Ev:
            pass
        ev = _Ev()
        ev.x = e.x_root - BAR_X
        ev.y = e.y_root - BAR_Y
        on_bar_click(ev)
        return
    keep_bar_top()
    state["mouse_events"] += 1
    state["cur_group"] = []
    state["cur_segs"] = 0
    if _shift_held(e):
        state["rect_origin"] = (e.x, e.y)
        rid = cv.create_rectangle(
            e.x, e.y, e.x + 1, e.y + 1,
            outline=state["color"], width=4, tags="stroke"
        )
        state["rect_id"] = rid
        state["cur_group"].append(rid)
        state["last"] = None
        return
    state["rect_origin"] = None
    state["rect_id"] = None
    state["last"] = (e.x, e.y)
    draw_dot(e.x, e.y)


def on_move(e):
    if state["passthrough"]:
        return
    state["mouse_events"] += 1
    if state["rect_origin"] is not None and state["rect_id"] is not None:
        x0, y0 = state["rect_origin"]
        cv.coords(state["rect_id"], x0, y0, e.x, e.y)
        return
    if state["last"] is None:
        state["last"] = (e.x, e.y)
        return
    x0, y0 = state["last"]
    if x0 == e.x and y0 == e.y:
        return
    draw_segment(x0, y0, e.x, e.y)
    state["last"] = (e.x, e.y)


def on_up(_e):
    if state["passthrough"]:
        return
    state["mouse_events"] += 1
    if state["rect_origin"] is not None:
        state["cur_segs"] += 1
        state["strokes"] += 1
    if state["cur_group"]:
        state["undo_stack"].append(list(state["cur_group"]))
        state["stroke_records"].append({
            "color": state["color"],
            "shape": "rect" if state["rect_origin"] is not None else "freehand",
            "segs": state["cur_segs"],
        })
        state["cur_group"] = []
        state["cur_segs"] = 0
        _dump_stroke_meta()
        render_bar()
    keep_bar_top()
    state["rect_origin"] = None
    state["rect_id"] = None
    state["last"] = None


def on_wheel(e):
    if state["passthrough"]:
        return
    delta = getattr(e, "delta", 0)
    if delta > 0:
        select_color(state["color_idx"] - 1)
    elif delta < 0:
        select_color(state["color_idx"] + 1)


def on_clear(_e):
    if state["passthrough"]:
        return
    state["mouse_events"] += 1
    state["last"] = None
    state["rect_origin"] = None
    state["rect_id"] = None
    clear_strokes()


def on_right_up(_e):
    state["mouse_events"] += 1
    return "break"


def write_probe(alive=True):
    if not PROBE:
        return
    try:
        with open(PROBE, "w", encoding="utf-8") as f:
            json.dump({
                "strokes": state["strokes"],
                "undo_depth": len(state["undo_stack"]),
                "color": state["color"],
                "color_idx": state["color_idx"],
                "passthrough": state["passthrough"],
                "alive": alive,
                "input_mode": "shield_ink_pill",
                "click_through": get_click_through(SHIELD_HWND) if SHIELD_HWND else None,
                "initial_click_through": state["initial_click_through"],
                "ink_click_through": get_click_through(INK_HWND) if INK_HWND else None,
                "mouse_events": int(state["mouse_events"]),
                "hwnd": INK_HWND,
                "shield_hwnd": SHIELD_HWND,
                "bar_hwnd": BAR_HWND,
                "bounds": [VX, VY, VW, VH],
                "last_cmd_error": state["last_cmd_error"],
                "elapsed": round(time.time() - state["t0"], 1),
            }, f)
    except Exception:
        pass


def quit_doodle(_e=None):
    if state["closing"]:
        return
    state["closing"] = True
    write_probe(alive=False)
    if QUIT_FILE and os.path.exists(QUIT_FILE):
        try:
            os.remove(QUIT_FILE)
        except Exception:
            pass
    for w in (bar, ink, shield):
        try:
            w.destroy()
        except Exception:
            pass


def poll_keys_and_quit():
    if state["closing"]:
        return
    if QUIT_FILE and os.path.exists(QUIT_FILE):
        quit_doodle()
        return
    now = time.time()
    esc_down = bool(_u32.GetAsyncKeyState(VK_ESCAPE) & 0x8000)
    if now - state["t0"] > 0.15 and esc_down and not state["esc_prev"]:
        quit_doodle()
        return
    state["esc_prev"] = esc_down

    if not state["passthrough"]:
        tab_down = bool(_u32.GetAsyncKeyState(VK_TAB) & 0x8000)
        if now - state["t0"] > 0.2 and tab_down and not state["tab_prev"]:
            toggle_passthrough(True)
        state["tab_prev"] = tab_down

        ctrl_down = bool(_u32.GetAsyncKeyState(VK_CONTROL) & 0x8000)
        z_down = bool(_u32.GetAsyncKeyState(VK_Z) & 0x8000)
        cz = ctrl_down and z_down
        if cz and not state["z_prev"]:
            undo_last()
        state["z_prev"] = cz

        for i in range(6):
            d = bool(_u32.GetAsyncKeyState(0x31 + i) & 0x8000)
            if d and not state["num_prev"][i]:
                select_color(i)
            state["num_prev"][i] = d
    else:
        state["tab_prev"] = False
        state["z_prev"] = False

    shield.after(30, poll_keys_and_quit)


def poll_cmd():
    if state["closing"]:
        return
    if CMD and os.path.exists(CMD):
        try:
            with open(CMD, "r", encoding="utf-8") as f:
                cmd = json.load(f)
            os.remove(CMD)
            if not isinstance(cmd, dict):
                raise ValueError("cmd must be a JSON object")
            act = cmd.get("action")
            if act == "stroke":
                add_stroke_points(cmd.get("points") or [], shape=str(cmd.get("shape") or "freehand"))
            elif act == "rect":
                add_stroke_points(cmd.get("points") or [], shape="rect")
            elif act == "undo":
                undo_last()
            elif act == "color":
                select_color(int(cmd.get("index", 0)))
            elif act == "passthrough":
                toggle_passthrough(bool(cmd.get("enable")))
            elif act == "clear":
                clear_strokes()
            elif act == "click_through":
                if SHIELD_HWND:
                    set_click_through(SHIELD_HWND, bool(cmd.get("enable")))
            elif act == "quit":
                quit_doodle()
                return
            write_probe(alive=True)
        except Exception as e:
            state["last_cmd_error"] = repr(e)
            try:
                os.remove(CMD)
            except Exception:
                pass
    shield.after(100, poll_cmd)


def tick():
    if state["closing"]:
        return
    write_probe(alive=True)
    if time.time() - state["t0"] > LIFE:
        quit_doodle()
        return
    shield.after(1000, tick)


shield_area.bind("<ButtonPress-1>", on_down)
shield_area.bind("<B1-Motion>", on_move)
shield_area.bind("<ButtonRelease-1>", on_up)
shield_area.bind("<MouseWheel>", on_wheel)
shield_area.bind("<ButtonPress-3>", on_clear)
shield_area.bind("<ButtonRelease-3>", on_right_up)
shield.bind_all("<Escape>", quit_doodle)
shield.bind_all("<Control-z>", undo_last)
shield.bind_all("<Control-Z>", undo_last)

shield.after(200, tick)
shield.after(50, poll_keys_and_quit)
if CMD:
    shield.after(150, poll_cmd)

keep_bar_top()
shield.mainloop()
