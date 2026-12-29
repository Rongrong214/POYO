# -*- coding: utf-8 -*-
"""游戏全屏自动闭嘴检测器（二期①，2026-12-23 容容拍板）：
在前台窗口是全屏游戏（含无边框全屏，如《鸣潮》Unreal 引擎与 Direct3D 独占全屏）时，
自动通知 POYO 挂起全局热键（F9 / F10 / Ctrl+Shift+D）与按住说话键态轮询，
退出游戏或切回普通桌面应用后自动恢复，全程无需手动开关、不抢前台、不弹窗。

设计原则：
1. 绝不误伤浏览器 F11、全屏视频播放器（B站/PotPlayer/VLC/Edge/Chrome）、WPS/PPT 等
   非游戏全屏应用（陪看模式可能正处于全屏视频播放状态）。
2. 既能识别《鸣潮》等无边框全屏游戏（窗口矩形覆满显示器 rcMonitor + 进程/标题/游戏目录特征），
   也能识别标准 Direct3D 独占全屏（SHQueryUserNotificationState == QUNS_RUNNING_D3D_FULL_SCREEN）。
3. 纯只读 Win32 查询，零键鼠注入，单次调用耗时 <1ms。"""
import ctypes
from ctypes import wintypes

from app import clipboard_writer as cw

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
shell32 = ctypes.windll.shell32

MONITOR_DEFAULTTONEAREST = 2
QUNS_RUNNING_D3D_FULL_SCREEN = 3

user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.MonitorFromWindow.restype = wintypes.HMONITOR
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


user32.GetMonitorInfoW.restype = wintypes.BOOL
user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]

try:
    shell32.SHQueryUserNotificationState.restype = ctypes.c_long
    shell32.SHQueryUserNotificationState.argtypes = [ctypes.POINTER(ctypes.c_int)]
except Exception:
    pass

# 系统桌面/外壳窗口类名：不算全屏游戏
_SHELL_CLASSES = {
    "progman",
    "workerw",
    "shell_traywnd",
    "shell_secondarytraywnd",
    "windows.ui.core.corewindow",
    "applicationframewindow",
    "multitaskingviewframe",
}

# POYO 自身进程与标题前缀：绝不算游戏
_OWN_PROCS = {
    "poyo.exe",
    "xiaoaibuddy.exe",
    "xiaoaibuddyhost.exe",
}
_OWN_TITLE_PREFIXES = ("POYO", "Poyo", "小搭档", "小小爱桌面搭档", "BuddyDoodle")

# 明确的非游戏应用白名单：即便 F11 全屏看视频/写稿/演示，也绝不误判为游戏
NON_GAME_PROCESSES = {
    "explorer.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "360chrome.exe",
    "qqbrowser.exe",
    "code.exe",
    "antigravity.exe",
    "cursor.exe",
    "pycharm64.exe",
    "devenv.exe",
    "wps.exe",
    "wpp.exe",
    "et.exe",
    "winword.exe",
    "powerpnt.exe",
    "excel.exe",
    "potplayermini64.exe",
    "potplayermini.exe",
    "vlc.exe",
    "mpv.exe",
    "bilibili.exe",
    "iplay.exe",
    "qq.exe",
    "wechat.exe",
    "weixin.exe",
    "wechatappex.exe",
    "dingtalk.exe",
    "feishu.exe",
    "discord.exe",
    "obs64.exe",
    "notepad.exe",
    "notepad++.exe",
    "windowsterminal.exe",
    "powershell.exe",
    "pwsh.exe",
    "cmd.exe",
    "taskmgr.exe",
    "applicationframehost.exe",
    "searchhost.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "lockapp.exe",
    "systemsettings.exe",
    "mstsc.exe",
    "python.exe",
    "pythonw.exe",
}

# 常见游戏进程名（小写）
KNOWN_GAME_PROCESSES = {
    "client-win64-shipping.exe",
    "wuthering waves.exe",
    "yuanshen.exe",
    "genshinimpact.exe",
    "starrail.exe",
    "zenlesszonezero.exe",
    "bh3.exe",
    "endfield.exe",
    "narakabladepoint.exe",
    "league of legends.exe",
    "valorant-win64-shipping.exe",
    "cs2.exe",
    "csgo.exe",
    "dota2.exe",
    "eldenring.exe",
    "cyberpunk2077.exe",
    "overwatch.exe",
    "r5apex.exe",
    "tslgame.exe",
    "nikke.exe",
    "game.exe",
    "onmyoji.exe",
    "dwrg.exe",
    "blackmyth.exe",
    "b1-win64-shipping.exe",
    "palworld-win64-shipping.exe",
    "monsterhunterwilds.exe",
    "monsterhunterworld.exe",
    "sekiro.exe",
    "baldursgate3.exe",
    "bg3.exe",
    "bg3_dx11.exe",
    "gta5.exe",
    "rdr2.exe",
    "hades.exe",
    "hades2.exe",
    "hollow_knight.exe",
    "stardew valley.exe",
}

# 常见游戏标题关键词（小写）
KNOWN_GAME_TITLES = (
    "鸣潮",
    "wuthering waves",
    "原神",
    "genshin impact",
    "崩坏：星穹铁道",
    "崩坏:星穹铁道",
    "honkai: star rail",
    "绝区零",
    "zenless zone zero",
    "终末地",
    "endfield",
    "英雄联盟",
    "league of legends",
    "无畏契约",
    "valorant",
    "永劫无间",
    "黑神话",
    "elden ring",
    "cyberpunk 2077",
    "overwatch",
    "apex legends",
    "counter-strike",
    "dota 2",
    "尘白禁区",
)

# 常见游戏安装目录特征（小写路径子串）
_GAME_PATH_MARKERS = (
    "\\steamapps\\common\\",
    "\\epic games\\",
    "\\wegameapps\\",
    "\\riot games\\",
    "\\mihoyo\\",
    "\\hoyoverse\\",
    "\\kuro games\\",
    "\\wuthering waves\\",
    "\\battle.net\\",
    "\\ea games\\",
    "\\ubisoft\\",
    "\\xboxgames\\",
    "\\gog galaxy\\games\\",
    "\\genshin impact\\",
    "\\star rail\\",
    "\\zenlesszonezero\\",
)


def _window_class(hwnd):
    try:
        buf = ctypes.create_unicode_buffer(128)
        n = user32.GetClassNameW(wintypes.HWND(int(hwnd)), buf, 128)
        return (buf.value or "").lower() if n else ""
    except Exception:
        return ""


def get_process_full_path(hwnd):
    """取窗口对应可执行文件完整路径（小写）；取不到返回空串。"""
    try:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(wintypes.HWND(int(hwnd)), ctypes.byref(pid))
        if not pid.value:
            return ""
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
            return (buf.value or "").lower() if ok else ""
        finally:
            kernel32.CloseHandle(h)
    except Exception:
        return ""


def is_window_fullscreen(hwnd):
    """判断窗口是否覆盖其所在显示器的整个物理矩形（含无边框全屏）。"""
    try:
        h = wintypes.HWND(int(hwnd))
        if not user32.IsWindowVisible(h) or user32.IsIconic(h):
            return False
        rect = wintypes.RECT()
        if not user32.GetWindowRect(h, ctypes.byref(rect)):
            return False
        w = rect.right - rect.left
        h_px = rect.bottom - rect.top
        if w < 640 or h_px < 480:
            return False
        mon = user32.MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST)
        if not mon:
            return False
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return False
        mr = mi.rcMonitor
        tol = 2
        return (rect.left <= mr.left + tol
                and rect.top <= mr.top + tol
                and rect.right >= mr.right - tol
                and rect.bottom >= mr.bottom - tol)
    except Exception:
        return False


def is_d3d_exclusive_fullscreen():
    """查询 Windows 系统是否处于 Direct3D 独占全屏态。"""
    try:
        state = ctypes.c_int(0)
        hr = shell32.SHQueryUserNotificationState(ctypes.byref(state))
        return hr == 0 and state.value == QUNS_RUNNING_D3D_FULL_SCREEN
    except Exception:
        return False


def detect_fullscreen_game(hwnd=None, extra_game_procs=(), extra_game_titles=()):
    """检测当前前台窗口是否为全屏运行的游戏。
    返回 (is_game_fullscreen: bool, reason: str, info: dict)。"""
    fg = int(hwnd or cw.foreground_hwnd() or 0)
    if not fg:
        return False, "", {"hwnd": 0}

    cls = _window_class(fg)
    if cls in _SHELL_CLASSES:
        return False, "", {"hwnd": fg, "class": cls}

    full_path = get_process_full_path(fg)
    proc = full_path.rsplit("\\", 1)[-1] if full_path else (cw.window_process_name(fg) or "").lower()
    title = cw.window_title(fg) or ""
    low_title = title.lower()
    info = {"hwnd": fg, "proc": proc, "title": title, "class": cls}

    if proc in _OWN_PROCS or (proc in ("python.exe", "pythonw.exe", "") and title.startswith(_OWN_TITLE_PREFIXES)):
        return False, "", info

    if proc in NON_GAME_PROCESSES:
        return False, "", info

    fs = is_window_fullscreen(fg)
    d3d_fs = is_d3d_exclusive_fullscreen()
    info["fullscreen"] = fs
    info["d3d_fullscreen"] = d3d_fs

    if not fs and not d3d_fs:
        return False, "", info

    extra_procs = {str(p or "").strip().lower() for p in (extra_game_procs or ()) if p}
    extra_titles = tuple(str(t or "").strip().lower() for t in (extra_game_titles or ()) if t)

    # 1. 进程名命中（含禁区表、内置游戏表、配置表、Unreal Shipping 命名）
    if (proc in cw.BLOCKED_PROCESSES
            or proc in cw.EXTRA_BLOCKED_PROCESSES
            or proc in KNOWN_GAME_PROCESSES
            or proc in extra_procs
            or proc.endswith("-win64-shipping.exe")
            or proc.endswith("-win32-shipping.exe")):
        return True, proc or title, info

    # 2. 窗口标题命中游戏关键词
    for kw in tuple(cw.BLOCKED_TITLE_KEYWORDS) + KNOWN_GAME_TITLES + extra_titles:
        if kw and kw in low_title:
            return True, title or proc, info

    # 3. 可执行文件路径命中常见游戏安装目录
    if full_path:
        for mk in _GAME_PATH_MARKERS:
            if mk in full_path:
                return True, proc or title, info

    # 4. 系统明确报告 Direct3D 独占全屏（且不在非游戏白名单内）
    if d3d_fs:
        return True, (proc or title or "D3D全屏游戏"), info

    return False, "", info
