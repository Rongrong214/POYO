# -*- coding: utf-8 -*-
"""剪贴板写入器（蓝图定死流程）：备份原剪贴板 → 写入新文本 → Ctrl+V → 恢复原剪贴板。
粘贴前可先把焦点还给指定窗口（悬浮窗按钮会抢焦点，靠这一步纠正）。
只用 ctypes 调 Win32，不装任何驱动。"""
import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_V = 0x56

kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalLock.restype = wintypes.LPVOID
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                              wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.GetClipboardData.restype = wintypes.HANDLE
user32.GetClipboardData.argtypes = [wintypes.UINT]
# 64 位句柄必须显式声明，否则 ctypes 按 32 位 int 传参会 OverflowError（已实测踩过）
user32.SetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.OpenClipboard.restype = wintypes.BOOL
user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.EmptyClipboard.restype = wintypes.BOOL
user32.CloseClipboard.restype = wintypes.BOOL
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.AttachThreadInput.restype = wintypes.BOOL
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.SendInput.restype = wintypes.UINT
user32.SendInput.argtypes = [wintypes.UINT, ctypes.c_void_p, ctypes.c_int]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.POINTER(wintypes.ULONG))]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", _KEYBDINPUT), ("padding", ctypes.c_byte * 32)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


def _open_clipboard(retries=10):
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.05)
    return False


def get_clipboard_text():
    """读当前剪贴板纯文本；没有文本格式时返回 None。"""
    if not _open_clipboard():
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        if not p:
            return None
        try:
            return ctypes.c_wchar_p(p).value
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text):
    if not _open_clipboard():
        return False
    try:
        user32.EmptyClipboard()
        data = (text + "\0").encode("utf-16-le")
        h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h:
            return False
        p = kernel32.GlobalLock(h)
        if not p:
            return False
        ctypes.memmove(p, data, len(data))
        kernel32.GlobalUnlock(h)
        return bool(user32.SetClipboardData(CF_UNICODETEXT, h))
    finally:
        user32.CloseClipboard()


def _send_key(vk, up=False):
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki.wVk = vk
    inp.u.ki.wScan = int(user32.MapVirtualKeyW(int(vk), 0) or 0)
    inp.u.ki.dwFlags = KEYEVENTF_KEYUP if up else 0
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(inp))


def send_ctrl_v():
    _send_key(VK_CONTROL)
    time.sleep(0.03)
    _send_key(VK_V)
    time.sleep(0.03)
    _send_key(VK_V, up=True)
    time.sleep(0.03)
    _send_key(VK_CONTROL, up=True)


def foreground_hwnd():
    return user32.GetForegroundWindow()


def set_foreground(hwnd):
    if hwnd:
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.15)


def window_process_name(hwnd):
    """取窗口所属进程名（小写）。取不到返回空串。"""
    try:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = kernel32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        kernel32.CloseHandle(h)
        if ok:
            return buf.value.rsplit("\\", 1)[-1].lower()
    except Exception:
        pass
    return ""


# 绝不许把文字贴进去的进程（MuMu 模拟器及其壳）
BLOCKED_PROCESSES = ("mumunxmain.exe", "mumuplayer.exe", "mumunxdevice.exe",
                     "mumuemulator.exe", "nemuplayer.exe")

# 配置扩展黑名单（config.json 的 safety.blocked_processes，由宿主在
# BuddyCore 初始化时灌进来；2026-12-22 阿米四：《鸣潮》禁区——进程名
# 已在容容电脑上实查：游戏主程序 Client-Win64-Shipping.exe、游戏
# 启动器 Wuthering Waves.exe）
EXTRA_BLOCKED_PROCESSES = set()


def set_extra_blocked_processes(names):
    EXTRA_BLOCKED_PROCESSES.clear()
    for n in names or []:
        n = str(n or "").strip().lower()
        if n:
            EXTRA_BLOCKED_PROCESSES.add(n)


# 标题关键词双保险：进程名对不上时，标题里带这些词的窗口同样禁发键鼠
BLOCKED_TITLE_KEYWORDS = ("鸣潮", "wuthering waves")


def window_title(hwnd):
    """取窗口标题文本；取不到返回空串。"""
    try:
        n = user32.GetWindowTextLengthW(wintypes.HWND(int(hwnd)))
        if not n:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(wintypes.HWND(int(hwnd)), buf, n + 1)
        return buf.value or ""
    except Exception:
        return ""


def is_blocked_window(hwnd):
    """键鼠禁区判定（双保险）：进程名命中内置表/配置扩展表，或窗口
    标题命中关键词，任一成立即禁。返回 (是否禁, 命中的进程名或标题)。"""
    if not hwnd:
        return False, ""
    proc = window_process_name(hwnd)
    if proc in BLOCKED_PROCESSES or proc in EXTRA_BLOCKED_PROCESSES:
        return True, proc
    title = window_title(hwnd)
    low = title.lower()
    for kw in BLOCKED_TITLE_KEYWORDS:
        if kw in low:
            return True, title
    return False, proc


def _force_foreground(target_hwnd):
    """绕过 Windows 前台锁的标准做法：Alt 轻点 + AttachThreadInput 挂靠前台线程后再切。
    只用公开 Win32 API，不装驱动、不注入别的进程代码。"""
    # Alt 轻点：解除前台锁定计时（业界通行做法）
    user32.keybd_event(0x12, 0, 0, 0)
    user32.keybd_event(0x12, 0, KEYEVENTF_KEYUP, 0)
    cur = kernel32.GetCurrentThreadId()
    fg = foreground_hwnd()
    fg_thread = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_thread = user32.GetWindowThreadProcessId(target_hwnd, None)
    attached = []
    for t in {fg_thread, tgt_thread}:
        if t and t != cur and user32.AttachThreadInput(cur, t, True):
            attached.append(t)
    try:
        user32.BringWindowToTop(target_hwnd)
        user32.SetForegroundWindow(target_hwnd)
    finally:
        for t in attached:
            user32.AttachThreadInput(cur, t, False)


def ensure_foreground(target_hwnd, tries=6):
    """把前台切到目标窗口并核验。切不回来返回 False——宁可不贴，绝不贴错窗口。"""
    if not target_hwnd:
        return False
    for i in range(tries):
        if foreground_hwnd() == target_hwnd:
            return True
        if i < 2:
            user32.SetForegroundWindow(target_hwnd)
        else:
            _force_foreground(target_hwnd)
        time.sleep(0.12)
    return foreground_hwnd() == target_hwnd


def paste_text(text, target_hwnd=None):
    """完整写入流程（含焦点核验，MuMu 硬规矩）：
    备份剪贴板 → 核验/切回目标焦点 → 再核验前台进程不是 MuMu → 粘贴 → 恢复剪贴板。
    焦点切不回来就停住不贴。返回 (ok, note)。"""
    if text is None or text == "":
        return False, "正文为空，未写入"
    if not target_hwnd:
        return False, "没有目标窗口，已停住未粘贴"
    backup = get_clipboard_text()

    def restore():
        if backup is not None:
            set_clipboard_text(backup)
        elif _open_clipboard():
            try:
                user32.EmptyClipboard()
            finally:
                user32.CloseClipboard()

    for _attempt in range(3):
        if not ensure_foreground(target_hwnd):
            return False, "焦点被其它窗口抢走且切不回来，已停住未粘贴（当时前台进程：%s）" % \
                (window_process_name(foreground_hwnd()) or "未知")
        blocked, why = is_blocked_window(foreground_hwnd())
        if blocked:
            return False, "前台是禁区窗口（%s），已停住未粘贴" % why
        if not set_clipboard_text(text):
            return False, "写入剪贴板失败"
        if foreground_hwnd() != target_hwnd:
            continue  # 最后一刻被抢焦点：重试（核验→写入→粘贴一口气完成）
        send_ctrl_v()
        time.sleep(0.25)
        restore()
        return True, "已粘贴 %d 字" % len(text)
    restore()
    return False, "粘贴前一刻焦点反复被抢走，重试 3 次仍不行，已停住未粘贴"
