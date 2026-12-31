"""小小爱桌面搭档 · Composition 新宿主后端（2026-12-21 换壳）。

与旧宿主 host_app.py（pywebview）的分工差异：
  - 窗口由 C# Composition 宿主 XiaoAiBuddyHost.exe 承载（逐像素透明、
    弧线平滑、原生输入转发——小样 host2 已由用户真人验过呈现/输入法/边缘）；
  - 本进程只做大脑与系统侧：HTTP 页面服务、/api 桥（页面 fetch 调用，
    替代 pywebview 的 js_api）、/events SSE 推送（替代 evaluate_js）、
    /ctl 调试口、台前窗哨兵、录音/粘贴/改稿全链（热键已移交 C# 宿主 RegisterHotKey；全窗磨砂快照已按阿米路线 A 删除）；
  - 页面几何（尺寸/锚点/拖动）由页面经 chrome.webview.postMessage 交给
    C# 宿主，几何回调（ui_geometry）只确认，不再刷任何全窗图层。
BuddyCore 与全部业务链路与旧宿主同一份逻辑（本文件自旧版复制后定点改：
日志分开、录音设备按 config 钉死、看屏问答流式）。旧宿主文件原样保留，
回滚 = 用回 host_app.py 启动即可。
"""
import ctypes
import json
import os
import re
import sys
import threading
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import ctypes.wintypes as _wt  # noqa: E402

ctypes.windll.user32.SendMessageW.argtypes = [_wt.HWND, _wt.UINT,
                                              ctypes.c_void_p, ctypes.c_void_p]
ctypes.windll.user32.SendMessageW.restype = ctypes.c_ssize_t

SANDBOX = os.environ.get("BUDDY_SANDBOX", "") == "1"
CTL_ON = os.environ.get("BUDDY_CTL", "") == "1"
CONVO = os.environ.get("BUDDY_CONVO", "") == "1"
PTT_POLL = os.environ.get("BUDDY_PTT_POLL", "") == "1"
STATE0 = os.environ.get("BUDDY_SHELL_STATE", "dot")
BAR_W, BAR_H, DOT_W, DOT_H = 480, 160, 120, 120
# 真窗修形目标（CSS 像素，2026-12-21 阿米三步）：窗口紧贴胶囊/圆球实际尺寸
CSS_BAR = (384, 74)
CSS_DOT = (56, 56)
CSS_BUBBLE_W = 424
CSS_BUBBLE_TOP = 84
CSS_BUBBLE_PAD = 12
CSS_INPUT_W = 384
CSS_INPUT_H = 134
CSS_PILL_TOP = 82
CSS_PILL_H = 46

from app import app_aware, asr_client, audio_io, clipboard_writer as cw, cloud_sync, computer_use, docx_writer, file_ingest, focus_companion, game_guard, game_vad, journal_store, local_asr, memory_store, poyo_card, privacy_mask, screen as screen_mod, sketch_actions, sys_probe, uia_tree, usage_store, watch_mode  # noqa: E402
from app.brain import make_brain, BrainError, normalize_provider_id, friendly_provider_label, infer_soul_preset_id  # noqa: E402

# 启动即开启 Per-Monitor V2 DPI 感知，确保 125%/150%/200% 高分屏下 UIA/鼠标/指路坐标 100% 物理像素对齐
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _load_config(cfg_path):
    path = cfg_path or os.path.join(ROOT, "config.json")
    if not os.path.isfile(path):
        ex = os.path.join(os.path.dirname(path) or ROOT, "config.example.json")
        if os.path.isfile(ex):
            try:
                import shutil
                shutil.copyfile(ex, path)
            except Exception:
                pass
        if not os.path.isfile(path):
            return {"brain": {"provider": "gemini", "mode": "auto", "providers": {}}, "ui": {"skin": "a1"}}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _load_memory(cfg_path):
    base = os.path.dirname(cfg_path) if cfg_path else ROOT
    path = os.path.join(base, "memory.txt")
    try:
        with open(path, "r", encoding="utf-8") as f:
            lines = [ln.rstrip() for ln in f]
        facts = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
        return "\n".join(facts)
    except Exception:
        return ""


def log(msg):
    try:
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        with open(os.path.join(ROOT, "logs", "host_comp.log"), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (datetime.now().strftime("%H:%M:%S"), msg))
    except Exception:
        pass


# ---------------------------------------------------------------- 沙箱投递
def _focus_control_of(hwnd):
    import ctypes.wintypes as wt

    class GUITHREADINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("flags", wt.DWORD), ("hwndActive", wt.HWND),
                    ("hwndFocus", wt.HWND), ("hwndCapture", wt.HWND),
                    ("hwndMenuOwner", wt.HWND), ("hwndMoveSize", wt.HWND),
                    ("hwndCaret", wt.HWND), ("rcCaret", wt.RECT)]

    tid = ctypes.windll.user32.GetWindowThreadProcessId(wt.HWND(hwnd), None)
    info = GUITHREADINFO()
    info.cbSize = ctypes.sizeof(GUITHREADINFO)
    if ctypes.windll.user32.GetGUIThreadInfo(tid, ctypes.byref(info)) and info.hwndFocus:
        return int(info.hwndFocus)
    return int(hwnd)


def _find_edit_control(top):
    """在目标窗的子孙里找真正的文本控件（类名 Edit / RichEdit*，取面积最大）。
    注意类名是 "Edit" 不是 "EDIT"——大小写敏感比对曾让这里扑空（004439 实测）。"""
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    best = [None, -1]
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(child, _):
        buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(child, buf, 64)
        cls = buf.value.lower()
        if cls == "edit" or cls.startswith("richedit"):
            r = wt.RECT()
            user32.GetWindowRect(child, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > best[1]:
                best[0], best[1] = int(child), area
        return True

    user32.EnumChildWindows(wt.HWND(top), WNDENUMPROC(cb), 0)
    return best[0]


def _sandbox_insert(edit, text):
    """沙箱写入原语：EM_REPLACESEL 把文本写进选区/光标处。
    为什么不用 WM_PASTE：微探针实测（logs/pasteprobe/004811）——同进程/跨进程
    两种剪贴板+WM_PASTE 在本机隐藏桌面上都落不了字，EM_REPLACESEL 可以。
    正式版的剪贴板 Ctrl+V 链是阶段一在真实会话里验死的，两条路不混。"""
    import ctypes.wintypes as wt
    buf = ctypes.create_unicode_buffer(text)
    ctypes.windll.user32.SendMessageW(
        wt.HWND(edit), 0x00C2, 1, ctypes.cast(buf, ctypes.c_void_p).value)  # EM_REPLACESEL
    time.sleep(0.15)


def _send_ctrl_key(vk):
    """正式版组合键（Ctrl+C / Ctrl+A）：复用 64 位安全的 computer_use 键鼠原语。
    发键前仅释放当前确实被按住的 Shift/Alt（例如 Ctrl+Shift+Q 触发划词时），
    绝不乱发未按下的 Alt UP（避免激活目标窗菜单栏导致焦点脱离编辑区）。"""
    u32 = ctypes.windll.user32
    released = False
    for mod_vk in (0x10, 0xA0, 0xA1, 0x12, 0xA4, 0xA5):  # Shift / Alt
        if u32.GetAsyncKeyState(mod_vk) & 0x8000:
            computer_use._send_vk(mod_vk, up=True)
            released = True
    if released:
        time.sleep(0.025)
    computer_use._send_vk(0x11, up=False)  # Ctrl down
    time.sleep(0.025)
    computer_use._send_vk(vk, up=False)
    time.sleep(0.045)
    computer_use._send_vk(vk, up=True)
    time.sleep(0.025)
    computer_use._send_vk(0x11, up=True)   # Ctrl up


def _clipboard_sentinel_grab(wait_release=False):
    """正式版取选区（哨兵法）：不含 NUL 的唯一哨兵→Ctrl+C→重试读回；哨兵未变=没选中。
    wait_release=True 时先等待用户松开热键修饰键（Shift/Alt/Q，最多 0.45s），
    彻底避免 Ctrl+Shift+Q 触发瞬间与手指按住的 Shift 冲突导致复制失败或误开浏览器调试面板。"""
    u32 = ctypes.windll.user32
    if wait_release:
        t_wait = time.time()
        while time.time() - t_wait < 0.55:
            still = any(
                u32.GetAsyncKeyState(vk) & 0x8000
                for vk in (0x10, 0xA0, 0xA1, 0x11, 0xA2, 0xA3, 0x12, 0xA4, 0xA5, 0x51)
            )
            if not still:
                break
            time.sleep(0.02)
        time.sleep(0.03)
    sentinel = "__POYO_CLIP_SENTINEL_8F3A__"
    saved = cw.get_clipboard_text()
    try:
        cw.set_clipboard_text(sentinel)
        time.sleep(0.06)
        _send_ctrl_key(0x43)  # Ctrl+C
        got = ""
        for wait_s in (0.12, 0.14, 0.16):
            time.sleep(wait_s)
            val = cw.get_clipboard_text()
            if val and val != sentinel:
                got = val
                break
        return got
    finally:
        if saved:
            try:
                cw.set_clipboard_text(saved)
            except Exception:
                pass


def _text_candidates(hwnd):
    """列出可能的文本控件：焦点控件 → 顶层窗 → 全部子孙窗（按面积降序）。"""
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    cands = []

    def _add(h):
        h = int(h)
        if h and h not in cands:
            cands.append(h)

    _add(_focus_control_of(hwnd))
    _add(hwnd)
    kids = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(child, _):
        kids.append(int(child))
        return True

    user32.EnumChildWindows(wt.HWND(hwnd), WNDENUMPROC(cb), 0)

    def area(h):
        r = wt.RECT()
        user32.GetWindowRect(wt.HWND(h), ctypes.byref(r))
        return (r.right - r.left) * (r.bottom - r.top)

    for h in sorted(kids, key=area, reverse=True):
        _add(h)
    return cands


def _selection_via_messages(hwnd):
    """沙箱版取选区：逐个候选控件试 EM_GETSEL + WM_GETTEXT 切片，零输入注入。
    只认 Edit/RichEdit 类的真文本控件——顶层窗的 WM_GETTEXT 读到的是标题，
    曾把编辑器标题误当选区（2026-12-21 沙箱实测），类名把关后不再误判。"""
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32

    def _is_text_control(h):
        buf = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(wt.HWND(h), buf, 64)
        cls = buf.value.lower()
        return cls == "edit" or cls.startswith("richedit")

    for edit in _text_candidates(hwnd):
        if not _is_text_control(edit):
            continue
        start = ctypes.c_ulong(0)
        end = ctypes.c_ulong(0)
        user32.SendMessageW(wt.HWND(edit), 0x00B0,  # EM_GETSEL
                            ctypes.byref(start), ctypes.byref(end))
        if end.value <= start.value:
            continue
        n = user32.SendMessageW(wt.HWND(edit), 0x000E, 0, 0)  # WM_GETTEXTLENGTH
        if not n:
            continue
        buf = ctypes.create_unicode_buffer(int(n) + 1)
        user32.SendMessageW(wt.HWND(edit), 0x000D, len(buf), buf)  # WM_GETTEXT
        text = buf.value[start.value:end.value]
        if text:
            return text, edit
    return "", _focus_control_of(hwnd)


# ---------------------------------------------------------------- 核心

def _plain_text(s):
    """去 Markdown 标记：模型回答常带 **粗体** 等格式，气泡显示与朗读前剥成纯文本。
    与 app/main.py 的 plain_text 同一份规则（移植，2026-12-21 气泡实拍验出
    WebView2 壳的问答链没剥标记后补上）。"""
    import re
    if not s:
        return s
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)   # [文字](链接) -> 文字
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)         # **粗体**
    s = re.sub(r"\*([^*]+)\*", r"\1", s)               # *斜体*
    s = re.sub(r"`([^`]+)`", r"\1", s)                   # `代码`
    s = re.sub(r"^#{1,6}\s*", "", s, flags=re.M)         # 标题井号
    s = re.sub(r"^\s*[-*]\s+", "", s, flags=re.M)       # 列表符号
    return s.strip()


def _is_window(hwnd):
    """窗口存活判断只认 IsWindow（二轮硬标准·阿米焦点坑②）：
    鼠标乱动、MuMu 在后台、焦点瞬时波动一律不参与失败判定。"""
    try:
        return bool(hwnd) and bool(ctypes.windll.user32.IsWindow(ctypes.wintypes.HWND(int(hwnd))))
    except Exception:
        return False


def _window_title(hwnd):
    """取窗口标题（判搭档自己的窗口用，与台前窗哨兵同一口径）。"""
    try:
        user32 = ctypes.windll.user32
        n = user32.GetWindowTextLengthW(ctypes.wintypes.HWND(int(hwnd)))
        if not n:
            return ""
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(ctypes.wintypes.HWND(int(hwnd)), buf, n + 1)
        return buf.value or ""
    except Exception:
        return ""


def is_input_blocked(hwnd, extra_procs=()):
    """键鼠禁区多保险：进程名（MuMu 模拟器、内置常见游戏表、Unreal Shipping 客户端、
    config safety 扩展表、调用方临时名单）、窗口标题关键词（鸣潮 / Wuthering Waves）
    或全屏游戏检测任一命中即禁发键鼠。命中时 computer_use、paste、click、hotkey 一律停手；
    ask 看屏讲解与 point_at 画圈不走这道闸，照常放行（纯看屏安全陪玩）。返回 (是否禁, 命中项)。"""
    if not hwnd:
        return False, ""
    proc = (cw.window_process_name(hwnd) or "").lower()
    if (proc in cw.BLOCKED_PROCESSES
            or proc in cw.EXTRA_BLOCKED_PROCESSES
            or proc in game_guard.KNOWN_GAME_PROCESSES
            or proc.endswith(("-win64-shipping.exe", "-win32-shipping.exe"))
            or proc in {p.lower() for p in extra_procs}):
        return True, proc
    title = (_window_title(hwnd) or "").lower()
    for kw in cw.BLOCKED_TITLE_KEYWORDS:
        if kw in title:
            return True, title
    try:
        is_fs_game, reason, _ = game_guard.detect_fullscreen_game(hwnd)
        if is_fs_game:
            return True, reason or proc or title
    except Exception:
        pass
    return False, proc


# 微信防封号只读保护进程表（2026-12-25 用户安全边界：仅拦 computer_use 自动点按/发消息，
# 完全不影响看屏读微信、翻译、Ctrl+Shift+Q 划词、草拟回复或打开微信本身）
WECHAT_PROCS = frozenset({"wechat.exe", "weixin.exe", "wechatappex.exe"})
# 零 UIA 静默保护名单：即使在极速混合模式下，遇到高敏通讯/游戏/安全软件也绝不发 WM_GETOBJECT 控件树探测
ZERO_UIA_PROCS = frozenset({
    "wechat.exe", "weixin.exe", "wechatappex.exe",
    "wxwork.exe", "qq.exe", "tim.exe", "dingtalk.exe",
    "client-win64-shipping.exe", "wuthering waves.exe",
    "yuanshen.exe", "starrail.exe", "zenlesszonezero.exe",
    "valorant-win64-shipping.exe", "league of legends.exe", "cs2.exe", "tslgame.exe",
})


def is_wechat_window(hwnd):
    if not hwnd:
        return False
    try:
        proc = (cw.window_process_name(hwnd) or "").lower()
        return proc in WECHAT_PROCS
    except Exception:
        return False


# 气泡白名单拦截（二轮硬标准·阿米一②后端层）：含原始倾倒标记的文本
# 只许进日志，绝不上气泡——统一换成人话。
_BUBBLE_BAD_MARKERS = ('"candidates"', '"content"', '"parts"', "promptTokensDetails",
                       "thoughtsTokenCount", "finishReason", "Traceback",
                       "BrainError", "usageMetadata")


def _bubble_guard(text):
    t = text or ""
    for m in _BUBBLE_BAD_MARKERS:
        if m in t:
            log("气泡拦截原始倾倒: %s" % t[:200])
            return "整理没成功，再说一次试试"
    if t.lstrip().startswith("{") and ('"' in t):
        log("气泡拦截疑似 JSON: %s" % t[:200])
        return "整理没成功，再说一次试试"
    return t


def _short_err(e, limit=60):
    """把异常压成一句短人话（去大括号/引号/换行），只给气泡用；全文进日志。"""
    s = str(e or "")
    for ch in ('{', '}', '"', "'", "\n", "\r"):
        s = s.replace(ch, " ")
    s = " ".join(s.split())
    return s[:limit]

# 二期①：可口头打开的应用别名（固定程序名/URI，不拼用户输入进命令）
_OPEN_APPS = {
    "记事本": "notepad.exe",
    "计算器": "calc.exe",
    "画图": "mspaint.exe",
    "资源管理器": "explorer.exe",
    "文件管理器": "explorer.exe",
    "文件夹": "explorer.exe",
    "任务管理器": "taskmgr.exe",
    "设置": "ms-settings:",
    "浏览器": "microsoft-edge:",
    "Edge": "microsoft-edge:",
    "edge": "microsoft-edge:",
}


def _find_file(query, budget_s=6.0):
    """在她的常用目录里按文件名包含找文件：桌面/文档/下载/图片/视频
    /音乐/主目录浅层 + D 盘两层。返回最像的一个（名字越接近、越新越优先），
    找不到返回 None。只找不开，安全边界在 do_open 里把关。"""
    import time as _time
    home = os.path.expanduser("~")
    roots = [
        (computer_use.get_known_folder("Desktop"), 4),
        (computer_use.get_known_folder("Documents"), 4),
        (computer_use.get_known_folder("Downloads"), 4),
        (computer_use.get_known_folder("Pictures"), 4),
    ]
    for sub in ("Videos", "Music"):
        p = os.path.join(home, sub)
        if os.path.isdir(p):
            roots.append((p, 4))
    roots = [(p, d) for p, d in roots if p and os.path.isdir(p)]
    roots.append((home, 1))
    if os.path.isdir("D:\\"):
        roots.append(("D:\\", 2))
    q = query.lower()
    best, best_key = None, None
    deadline = _time.time() + budget_s
    for root, max_depth in roots:
        base_depth = root.rstrip("\\").count("\\")
        for dp, dn, fn in os.walk(root):
            if _time.time() > deadline:
                return best
            if dp.rstrip("\\").count("\\") - base_depth >= max_depth:
                dn[:] = []
            dn[:] = [d for d in dn if not d.startswith(".")
                     and d not in ("AppData", "$Recycle.Bin")]
            for name in fn:
                low = name.lower()
                if q in low:
                    stem = os.path.splitext(name)[0].lower()
                    try:
                        mt = os.path.getmtime(os.path.join(dp, name))
                    except Exception:
                        mt = 0
                    key = (1 if stem == q else 0,
                           -abs(len(stem) - len(q)), mt)
                    if best_key is None or key > best_key:
                        best, best_key = os.path.join(dp, name), key
    return best



def re_search_explain(text):
    """她的话带「看不懂/什么意思」类措辞时走讲解口径（大白话）。"""
    import re
    return bool(re.search(r"看不懂|什么意思|是什么|咋办|怎么办|怎么回事",
                          text or ""))


class BuddyCore:
    def __init__(self, cfg_path=None):
        self.cfg_path = cfg_path
        self.cfg = _load_config(cfg_path)
        self.memory = _load_memory(cfg_path)
        self.memory_facts = len([ln for ln in self.memory.splitlines()
                                 if ln.strip().startswith("-")])
        self.brain = None
        self.brain_error = ""
        try:
            self.brain = make_brain(self.cfg.get("brain") or {})
        except Exception as e:
            self.brain_error = str(e)
        # 提速（2026-12-23 阿米刀四）：启动即后台预热大脑的保活连接，
        # 第一笔调用不必现付 TLS 握手；停录时的并行预截屏缓存位。
        self._voice_shot = None
        self._warm_brain()
        self.provider = normalize_provider_id((self.cfg.get("brain") or {}).get("provider") or "gemini")
        # 键鼠禁区扩展表（阿米四）：config safety.blocked_processes
        # 灌进剪贴板模块的统一闸门（《鸣潮》进程名在内）
        try:
            cw.set_extra_blocked_processes(
                (self.cfg.get("safety") or {}).get("blocked_processes") or [])
        except Exception as e:
            log("safety 黑名单灌入失败: %r" % (e,))
        self.speak_on = bool(((self.cfg.get("voice") or {}).get("speak", False)))
        self.lang_pref = str(((self.cfg.get("ui") or {}).get("lang") or "auto")).strip()
        self.lang = self._resolve_lang(self.lang_pref)
        self.ui_state = STATE0
        # 页面状态快照（阿米 2026-12-23 修复代码一）：气泡/活动态的
        # 版本化存档，前端可随时经 /api/state 同步，SSE 推送丢失时
        # 靠它兜底收口。注意与 ui_state（bar/dot 形态）是两回事。
        self.ui_store = UIStateStore()
        self._doodle_proc = None
        self.last_answer = ""
        self.last_written = ""
        self._cancel = threading.Event()
        self._busy = False
        self._task_lock = threading.Lock()
        self._task_gen = 0
        self._task_running = False
        self._voice_gen = 0
        self._voice_inflight = False
        self._recorder = None
        self._rec_target = None
        self.push_bubble = lambda text: None
        self.push_recording = lambda on: None
        self.push_activity = lambda mode: None
        self.push_speak = lambda on: None
        self.push_retry = lambda avail: None
        self.push_game_quiet = lambda active, reason="": None
        self.push_game_companion = lambda active: None
        self.push_watch_state = lambda active: None
        self.push_stealth_capture = lambda active: None
        self.push_ui_sfx = lambda active: None
        self.push_reload_hotkeys = lambda hk: None
        self.push_theme = lambda theme: None
        self.push_skin = lambda skin: None
        self.push_shape = lambda shape: None
        self.push_icon_style = lambda style: None
        self.push_bubble_font_size = lambda sz: None
        self.push_bubble_auto_close = lambda sec, game_only: None
        self.push_bubble_pos_mode = lambda mode: None
        self.push_lang = lambda lang: None
        self.push_task_active = lambda active, label="": None
        self.push_task_progress = lambda info: None
        self.push_attached_file = lambda info: None
        self.push_selection_magic = lambda info: None
        self.push_journal_prompt = lambda info: None
        self.push_poyo_card = lambda info: None
        self.push_focus_state = lambda st: None
        self.push_memory_mode = lambda mode: None
        self.do_collapse = lambda: None
        self.do_expand = lambda: None
        self.do_input = lambda open_: None
        self.last_target_hwnd = 0
        # 二期①：游戏全屏自动闭嘴态（由前台哨兵自动切换，不需手动开关）
        self.game_quiet = False
        self.game_quiet_app = ""
        # v13：安全游戏陪玩模式（默认关闭保待机零消耗；开启后不因全屏游戏闭嘴、
        # 启用本地免热键语音唤醒，严格保持游戏零键鼠注入防封号）
        self.game_companion = False
        self.game_companion_wakeword = bool(
            (self.cfg.get("ui") or {}).get("game_companion_wakeword", False))
        self._game_wake_open_until = 0.0
        self._tts_until = 0.0
        self._game_vad = game_vad.GameVadListener(
            on_utterance=self._on_game_vad_utterance,
            is_paused=lambda: (
                (not self.game_companion)
                or self._busy
                or (self._recorder is not None)
                or (time.time() < self._tts_until)
            ),
            device_resolver=self._resolve_input_device_idx,
            log_fn=log,
        )
        # 二期②：口令触发陪看模式（默认严禁开启，只有「陪我看」才进入）
        self._watch_active = False
        self._watch_stop = threading.Event()
        self._watch_thread = None
        self._watch_notes = []
        self._watch_frames = []
        self._watch_dialog = []
        self._watch_started_ts = 0.0
        self._last_watch_notes = []
        self._last_watch_frames = []
        self._last_watch_dialog = []
        self._last_watch_dur_min = 0
        self._watch_stats = {
            "polls": 0, "skipped_static": 0, "skipped_cooldown": 0,
            "model_calls": 0, "model_skips": 0, "reactions": 0,
        }
        self._watch_lock = threading.Lock()
        # POYO v1.1：分主题长期记忆 + 陪看手帐 + 自带网盘云存档 + 可选自定义 TTS
        base_dir = os.path.dirname(self.cfg_path) if self.cfg_path else ROOT
        self.cloud_sync = cloud_sync.CloudSyncManager(
            base_dir,
            get_cfg_fn=lambda: self.cfg,
            apply_profile_fn=self._apply_synced_profile,
            get_reminders_fn=self._get_reminders_for_sync,
        )
        self.mem_store = memory_store.TopicMemoryStore(
            base_dir, on_change=lambda _k: self._on_memory_store_changed()
        )
        self.journal_store = journal_store.JournalStore(
            base_dir, on_change=lambda _k: self.cloud_sync.schedule_push()
        )
        self.focus_guard = focus_companion.FocusPomodoroGuard(base_dir)
        self.vocab_store = focus_companion.VocabFlashcardStore(
            base_dir, on_change=lambda _k: self.cloud_sync.schedule_push()
        )
        self._pending_poyo_card = None
        self._last_vocab_nudge_ts = 0.0
        _raw_mm = str((self.cfg.get("ui") or {}).get("memory_mode") or "enabled").strip().lower()
        self.memory_mode = "pure_sop" if _raw_mm == "pure_sop" else "enabled"
        _raw_cm = str((self.cfg.get("ui") or {}).get("control_mode") or "hybrid_fast").strip().lower()
        self.control_mode = "pure_vision" if _raw_cm == "pure_vision" else "hybrid_fast"
        self.memory = "" if self.memory_mode == "pure_sop" else self.mem_store.build_prompt_memory()
        self._sync_custom_tts()
        threading.Thread(target=computer_use.warmup_fast_open_cache, daemon=True).start()
        if str(((self.cfg.get("cloud_sync") or {}).get("mode") or "off")).lower() != "off":
            threading.Thread(target=self._startup_cloud_sync, daemon=True).start()
        # 方案 A：多轮短时对话上下文（最近 5 轮 / 5 分钟内有效，纯文字不重传旧图）
        self._chat_history = []
        self._chat_lock = threading.Lock()
        self._last_opened_site = None
        # 本场外貌→角色名临时记忆（覆盖 3D 过场无圆头像场景，同步注入陪看与看屏问答）
        self._session_aliases = {}
        # 最近 10 条本地对话轻记录（存 %LOCALAPPDATA%\Poyo\recent_qa.json，不进开源仓库）
        self._recent_qa = self._load_recent_qa()
        # 方案 A：高风险操控确认挂起位（说「确认继续」可原步续跑）+ 急停原因标记
        self._pending_task = None
        self._cancel_reason = ""
        self._task_guard_stop = None
        self._task_last_cursor = None
        # 第二波：拖拽文件直问缓存（10 分钟有效）与划词轻魔法缓存
        self._attached_file = None
        self._magic_sel = None
        # 二轮：一键重试缓存（最近一次录音 + 它的目标窗）与 60 秒自动停计时器
        self._last_bubble_text = ""
        self._last_wav = None
        self._last_target = None
        self._rec_timer = None

    # ---------- 中英双语国际化（支持 auto 跟随 Windows 系统语言 / zh-CN / en 随时热切）
    @staticmethod
    def _detect_system_lang():
        try:
            lang_id = int(ctypes.windll.kernel32.GetUserDefaultUILanguage() or 0)
            if (lang_id & 0x3FF) == 0x04:
                return "zh-CN"
            if lang_id:
                return "en"
        except Exception:
            pass
        return "zh-CN"

    def _resolve_lang(self, pref="auto"):
        s = str(pref or "auto").strip().lower()
        if s == "en" or s.startswith(("en-", "en_")):
            return "en"
        if s == "zh" or s.startswith(("zh-", "zh_")):
            return "zh-CN"
        return self._detect_system_lang()

    def _tr(self, zh, en):
        return en if getattr(self, "lang", "zh-CN") == "en" else zh

    def _effective_voice(self, explicit=None):
        v = str(explicit or ((self.cfg.get("voice") or {}).get("edge_voice") or "zh-CN-XiaoxiaoNeural")).strip()
        if getattr(self, "lang", "zh-CN") == "en" and not explicit and v == "zh-CN-XiaoxiaoNeural":
            return "en-US-AvaNeural"
        return v

    def set_lang(self, lang_code="auto"):
        raw = str(lang_code or "auto").strip()
        low = raw.lower()
        if low in ("auto", ""):
            pref = "auto"
        elif low.startswith("en"):
            pref = "en"
        else:
            pref = "zh-CN"
        self.lang_pref = pref
        self.lang = self._resolve_lang(pref)
        self.cfg.setdefault("ui", {})["lang"] = pref
        try:
            self._save_config_disk()
        except Exception as e:
            log("set_lang 写配置失败: %r" % (e,))
        try:
            self.push_lang(self.lang)
        except Exception:
            pass
        log("ui lang 已切换 pref=%s resolved=%s" % (pref, self.lang))
        return {
            "ok": True,
            "lang": self.lang,
            "lang_pref": self.lang_pref,
            "note": self._tr("已切换为简体中文", "Switched to English"),
        }

    # ---------- 基础
    def ping(self):
        return "pong"

    def state(self):
        return {
            "ui_state": self.ui_state,
            "speak": self.speak_on,
            "provider": self.provider,
            "brain_ready": self.brain is not None,
            "brain_error": self.brain_error,
            "memory_facts": self.memory_facts,
            "busy": self._busy,
            "last_answer": self.last_answer,
            "last_written": self.last_written,
            "game_quiet": self.game_quiet,
            "game_quiet_app": self.game_quiet_app,
            "game_companion": self.game_companion,
            "game_companion_wakeword": self.game_companion_wakeword,
            "watch_active": self._watch_active,
            "watch_stats": dict(self._watch_stats),
            "chat_turns": len(self._chat_history) // 2,
            "pending_confirm": self._has_pending_task(),
            "sandbox": SANDBOX,
        }

    # ---------- 方案 A：多轮短时纯文字上下文（5 轮 / 300s 有效，不重发旧截图）
    def _prune_chat_history(self, ttl=300.0):
        now = time.time()
        with self._chat_lock:
            self._chat_history = [
                m for m in self._chat_history
                if (now - m.get("ts", 0.0)) <= ttl
            ][-10:]

    def _recent_qa_path(self):
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Poyo")
        os.makedirs(base, exist_ok=True)
        return os.path.join(base, "recent_qa.json")

    def _load_recent_qa(self):
        try:
            p = self._recent_qa_path()
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return data[-10:]
        except Exception:
            pass
        return []

    def _save_recent_qa(self):
        try:
            p = self._recent_qa_path()
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._recent_qa[-10:], f, ensure_ascii=False, indent=1)
            os.replace(tmp, p)
        except Exception:
            pass

    def recent_list(self):
        with self._chat_lock:
            items = list(reversed(self._recent_qa[-10:]))
        return {"ok": True, "items": items}

    def recent_clear(self):
        with self._chat_lock:
            self._recent_qa = []
        self._save_recent_qa()
        return {"ok": True, "items": []}

    def _record_chat_turn(self, user_text, assistant_text, steps=None):
        u = (user_text or "").strip()
        a = (assistant_text or "").strip()
        if not u or not a:
            return
        if self._watch_active:
            with self._watch_lock:
                self._watch_dialog.append({"role": "user", "text": u[:160]})
                self._watch_dialog.append({"role": "assistant", "text": a[:200]})
                if len(self._watch_dialog) > 80:
                    self._watch_dialog = self._watch_dialog[-80:]
        now = time.time()
        entry = {
            "ts": datetime.now().strftime("%m-%d %H:%M"),
            "q": u[:180],
            "a": a[:600],
        }
        if steps:
            clean_steps = [str(s).strip()[:64] for s in steps if str(s).strip()][:8]
            if clean_steps:
                entry["steps"] = clean_steps
        with self._chat_lock:
            self._chat_history.append({"role": "user", "text": u[:260], "ts": now})
            self._chat_history.append({"role": "assistant", "text": a[:360], "ts": now})
            self._chat_history = self._chat_history[-10:]
            self._recent_qa.append(entry)
            self._recent_qa = self._recent_qa[-10:]
        self._save_recent_qa()

    DEFAULT_SOP_CARDS = (
        {
            "id": "sop_hr_cs",
            "name": "📋 招聘 / 客服标准话术",
            "prompt": "你处于严格标准话术工作模式：只依据当前屏幕内容与既定话术规范回复，礼貌专业、要点清晰、绝不自由发挥，严禁夹带任何私人记忆或闲聊。",
            "builtin": True,
        },
        {
            "id": "sop_official",
            "name": "📝 体制内公文写作",
            "prompt": "你处于公文写作纯工作模式：严格遵守党政机关公文格式与规范措辞，先给结论、层级清晰、用语庄重准确，只输出正文本身，不加客套前缀或解释。",
            "builtin": True,
        },
        {
            "id": "sop_brief",
            "name": "💻 极简效率助手",
            "prompt": "你处于纯工作极简模式：直接输出最终结论、步骤、表格或代码，零废话、零情绪寒暄，不引入任何个人生活记忆。",
            "builtin": True,
        },
    )

    def _get_sop_cards(self):
        uicfg = self.cfg.get("ui") or {}
        raw = uicfg.get("sop_cards")
        cards = []
        if isinstance(raw, list) and raw:
            for c in raw:
                if isinstance(c, dict) and str(c.get("id") or "").strip() and str(c.get("name") or "").strip():
                    cards.append({
                        "id": str(c["id"]).strip()[:40],
                        "name": str(c["name"]).strip()[:32],
                        "prompt": str(c.get("prompt") or "").strip()[:1200],
                        "builtin": bool(c.get("builtin", False)),
                    })
        if not cards:
            cards = [dict(c) for c in self.DEFAULT_SOP_CARDS]
        active_id = str(uicfg.get("active_sop_card_id") or "").strip()
        if not any(c["id"] == active_id for c in cards):
            active_id = cards[0]["id"]
        return cards, active_id

    def sop_cards_list(self):
        cards, active_id = self._get_sop_cards()
        return {"ok": True, "cards": cards, "active_id": active_id}

    def sop_card_select(self, cid=""):
        cards, active_id = self._get_sop_cards()
        target = str(cid or "").strip()
        hit = next((c for c in cards if c["id"] == target), None)
        if not hit:
            return {"ok": False, "note": "未找到该角色卡", "cards": cards, "active_id": active_id}
        self.cfg.setdefault("ui", {})["active_sop_card_id"] = hit["id"]
        if not isinstance(self.cfg["ui"].get("sop_cards"), list):
            self.cfg["ui"]["sop_cards"] = cards
        try:
            self._save_config_disk()
        except Exception:
            pass
        return {"ok": True, "cards": cards, "active_id": hit["id"],
                "note": "已切换工作角色卡「%s」" % hit["name"]}

    def sop_card_save(self, cid="", name="", prompt=""):
        nm = str(name or "").strip()[:32]
        pr = str(prompt or "").strip()[:1200]
        if not nm or not pr:
            return {"ok": False, "note": "角色卡名称和规则内容都不能为空"}
        cards, _active = self._get_sop_cards()
        tid = str(cid or "").strip()[:40]
        updated = False
        if tid:
            for c in cards:
                if c["id"] == tid:
                    c["name"] = nm
                    c["prompt"] = pr
                    updated = True
                    break
        if not updated:
            tid = "sop_custom_%d" % int(time.time() * 1000 % 10000000)
            cards.append({"id": tid, "name": nm, "prompt": pr, "builtin": False})
        self.cfg.setdefault("ui", {})["sop_cards"] = cards
        self.cfg["ui"]["active_sop_card_id"] = tid
        try:
            self._save_config_disk()
        except Exception:
            pass
        return {"ok": True, "cards": cards, "active_id": tid,
                "note": "已保存工作角色卡「%s」" % nm}

    def sop_card_delete(self, cid=""):
        cards, active_id = self._get_sop_cards()
        target = str(cid or "").strip()
        if len(cards) <= 1:
            return {"ok": False, "note": "至少保留 1 张工作角色卡", "cards": cards, "active_id": active_id}
        kept = [c for c in cards if c["id"] != target]
        if len(kept) == len(cards):
            return {"ok": False, "note": "未找到要删除的角色卡", "cards": cards, "active_id": active_id}
        new_active = active_id if any(c["id"] == active_id for c in kept) else kept[0]["id"]
        self.cfg.setdefault("ui", {})["sop_cards"] = kept
        self.cfg["ui"]["active_sop_card_id"] = new_active
        try:
            self._save_config_disk()
        except Exception:
            pass
        return {"ok": True, "cards": kept, "active_id": new_active, "note": "已删除该角色卡"}

    def _persona_instruction(self):
        if getattr(self, "memory_mode", "enabled") == "pure_sop":
            cards, active_id = self._get_sop_cards()
            active_card = next((c for c in cards if c["id"] == active_id), cards[0])
            return "【纯净工作模式 · 当前工作角色卡「%s」（严禁引入任何私人记忆，严格按以下规则执行）】：%s" % (
                active_card["name"], active_card["prompt"]
            )
        uicfg = self.cfg.get("ui") or {}
        p = uicfg.get("persona") or {}
        preset = str(p.get("preset") or "warm").strip().lower()
        custom = str(p.get("custom_prompt") or "").strip()
        presets = {
            "warm": "说话性格：像贴心温柔的桌面好朋友，语气自然暖心、大白话简洁清晰，不端架子。",
            "sharp": "说话性格：干脆利落的高效学霸，直接给结论与清晰步骤，少寒暄、零废话。",
            "playful": "说话性格：机灵可爱带点轻松幽默的小搭子，回复活泼有趣，同时把事讲准办妥。",
        }
        if preset == "custom" and custom:
            return "说话性格（用户自定义，请严格贴合此语气）：" + custom[:1200]
        return presets.get(preset, presets["warm"])

    def _get_macros(self):
        raw = self.cfg.get("macros")
        if isinstance(raw, list):
            out = []
            for i, it in enumerate(raw):
                if not isinstance(it, dict):
                    continue
                trig = str(it.get("trigger") or "").strip()
                acts = [str(a).strip() for a in (it.get("actions") or []) if str(a).strip()]
                if trig and acts:
                    out.append({"id": str(it.get("id") or f"m{i+1}"), "trigger": trig, "actions": acts[:8]})
            return out
        return [
            {"id": "m1", "trigger": "工作模式", "actions": ["打开 记事本", "打开 下载文件夹"]},
            {"id": "m2", "trigger": "摸鱼模式", "actions": ["打开 B站", "打开 小红书"]},
        ]

    def _match_macro(self, text):
        t = (text or "").strip(" 。！!？?，,")
        if not t or len(t) > 24:
            return None
        for m in self._get_macros():
            trig = m["trigger"]
            if t == trig or t in (f"进入{trig}", f"开启{trig}", f"启动{trig}", f"打开{trig}", f"帮我开启{trig}", f"帮我进入{trig}"):
                return m
        return None

    def run_macro(self, macro):
        if not macro:
            return {"ok": False, "note": "没找到对应的场景口令"}
        done_labels = []
        for act in (macro.get("actions") or []):
            hit = computer_use.match_fast_open(act)
            if hit:
                r = computer_use.execute_fast_open(hit)
                if r.get("ok"):
                    done_labels.append(hit.get("label") or act)
                    time.sleep(0.12)
            elif act.startswith(("http://", "https://")):
                try:
                    os.startfile(act)
                    done_labels.append(act)
                except Exception:
                    pass
        if done_labels:
            msg = "已一键启动「%s」：%s" % (macro.get("trigger", ""), "、".join(done_labels))
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": True, "note": msg, "route": "macro"}
        msg = "「%s」里的动作暂时没匹配到本机程序，去设置里检查下写法吧" % macro.get("trigger", "")
        self.push_bubble(msg)
        self.push_activity("idle")
        return {"ok": False, "note": msg, "route": "macro"}

    def _build_chat_context(self):
        self._prune_chat_history(300.0)
        blocks = [self._persona_instruction()]
        with self._chat_lock:
            hist = list(self._chat_history)
        if hist:
            lines = []
            for m in hist[-10:]:
                who = "用户" if m.get("role") == "user" else "POYO"
                lines.append("%s：%s" % (who, m.get("text") or ""))
            blocks.append("最近 5 轮对话上下文（用于连续追问与代词指代；如果用户换了全新话题，直接答新话题即可）：\n" + "\n".join(lines))
        if self._watch_notes:
            wlines = "\n".join("- " + str(n) for n in self._watch_notes[-3:] if n)
            if wlines:
                blocks.append("刚才陪看画面聊过的内容：\n" + wlines)
        alias_blk = self._format_session_aliases()
        if alias_blk:
            blocks.append(alias_blk)
        ls = getattr(self, "_last_opened_site", None)
        if ls and (time.time() - float(ls.get("ts") or 0.0) <= 300.0):
            blocks.append(
                "最近打开的网页：%s（%s）。如果用户接下来只说「搜一下 / 找一下 XXX」而未指定其他网站，优先直接在当前已打开的该网页搜索框中搜索，保持连贯性。"
                % (ls.get("label") or "", ls.get("url") or "")
            )
        if self._is_doodle_open():
            blocks.append("（用户当前正开着屏幕涂鸦层，图中画出的彩色圈/方框/线条是重点标记区域，请优先围绕标记处回答）")
        if getattr(self, "lang", "zh-CN") == "en":
            blocks.append(
                "[UI Language: English] The user has switched POYO's interface to English. "
                "Please answer naturally, concisely, and clearly in English (unless the user explicitly speaks or asks for Chinese or another language)."
            )
        return "\n\n".join(blocks)

    def _is_doodle_open(self):
        proc = getattr(self, "_doodle_proc", None)
        if proc is None:
            return False
        try:
            return proc.poll() is None
        except Exception:
            return False

    def clear_chat_history(self):
        with self._chat_lock:
            self._chat_history = []
        self.push_bubble(self._tr("好嘞，刚才的上下文已清空", "New topic started — previous context cleared."))
        self.push_activity("idle")
        return {"ok": True, "cleared": True, "route": "clear_context"}

    def _has_pending_task(self):
        p = getattr(self, "_pending_task", None)
        if not p:
            return False
        if time.time() - float(p.get("ts") or 0.0) > 180.0:
            self._pending_task = None
            return False
        return True

    def _need_brain(self):
        if self.brain is None:
            raise BrainError("大脑没接上：%s" % self.brain_error)
        return self.brain

    def _warm_brain(self):
        """后台预热大脑连接（提速刀四）：只在提供方有 warm() 时调，
        线程里静默做，失败不影响任何链路（正式调用自带重试）。"""
        brain = self.brain
        fn = getattr(brain, "warm", None) if brain is not None else None
        if fn is None:
            return
        def _go():
            try:
                if fn():
                    log("brain 连接已预热")
            except Exception:
                pass
        threading.Thread(target=_go, daemon=True).start()

    # ---------- 出声（静音只关出声这一件）
    def say(self, text):
        if not self.speak_on:
            return {"ok": True, "note": "静音中，未播报", "played": False}
        voice = self._effective_voice()
        if SANDBOX:
            # 沙箱只验生成、不出声（她在休息）：照 audio_io.speak 的生成段原样调用
            import subprocess
            tmpd = os.path.join(ROOT, "logs", "tmp")
            os.makedirs(tmpd, exist_ok=True)
            txt_path = os.path.join(tmpd, "say_sandbox.txt")
            out = os.path.join(tmpd, "say_sandbox.mp3")
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write(text.strip()[:200])
            helper = os.path.join(ROOT, "app", "tts_say.py")
            r = subprocess.run([audio_io.EMBED_PY, helper, txt_path, out, voice],
                               capture_output=True, text=True, timeout=120)
            ok = r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0
            return {"ok": ok, "note": "沙箱：仅生成未播放", "played": False,
                    "mp3": out if ok else "", "size": os.path.getsize(out) if ok else 0}
        out_dev = str(((self.cfg.get("audio") or {}).get("output_device") or "")).strip()
        ok, note = audio_io.speak(text, voice=voice, enabled=True, output_device=out_dev)
        if ok:
            # 估算播报时长，防止免热键游戏陪玩模式把 POYO 自己的声音收进去
            self._tts_until = time.time() + min(14.0, max(2.2, len(text or "") * 0.16 + 1.2))
        return {"ok": ok, "note": note, "played": ok}

    def toggle_speak(self):
        self.speak_on = not self.speak_on
        if not self.speak_on:
            try:
                audio_io.stop_speaking()
            except Exception:
                pass
        else:
            try:
                audio_io.warm_tts_worker()
            except Exception:
                pass
        try:
            path = self.cfg_path or os.path.join(ROOT, "config.json")
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            data.setdefault("voice", {})["speak"] = self.speak_on
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except Exception as e:
            log("toggle_speak 落盘失败: %r" % (e,))
        self.push_speak(self.speak_on)
        return {"ok": True, "speak": self.speak_on}

    def tts_test(self, voice_name=None, output_device=None):
        """后台「试听语音」按钮：不受默认静音状态限制，立刻朗读一句短欢迎语验音箱/音色与输出设备。"""
        v = self._effective_voice(voice_name)
        od = str(output_device if output_device is not None else ((self.cfg.get("audio") or {}).get("output_device") or "")).strip()
        sample_txt = (
            "Hi! I'm POYO, your desktop AI companion. Can you hear me clearly?"
            if (v.lower().startswith("en-") or getattr(self, "lang", "zh-CN") == "en")
            else "你好呀，我是 POYO！现在声音和耳机输出都清楚吗？"
        )
        ok, note = audio_io.speak(sample_txt, voice=v, enabled=True, output_device=od)
        return {"ok": ok, "note": (self._tr("正在试听语音…", "Playing voice preview…") if ok else note), "voice": v, "output_device": od}

    # ---------- 取消（Esc：只停当前任务，程序不退；录音中按 Esc 直接作废录音不发大模型）
    def cancel(self):
        self._cancel.set()
        try:
            audio_io.stop_speaking()
        except Exception:
            pass
        if self._recorder is not None:
            if self._rec_timer is not None:
                try:
                    self._rec_timer.cancel()
                except Exception:
                    pass
                self._rec_timer = None
            rec, self._recorder = self._recorder, None
            try:
                rec.stop()
            except Exception:
                pass
            self.push_recording(False)
            self.push_bubble("已取消本次录音，没发出去")
            self.push_activity("idle")
            log("cancel 置位：已直接作废进行中的录音（不发模型）")
            return {"ok": True, "cancelled_recording": True, "note": "已取消本次录音"}
        log("cancel 置位（只停当前任务）")
        return {"ok": True, "note": "已请求取消当前任务"}

    # ---------- 写字链
    def _deliver(self, text, target_hwnd, edit_hint=None):
        if not target_hwnd:
            return {"ok": False, "note": "没有目标窗口"}
        target_hwnd = int(target_hwnd)
        if SANDBOX:
            # 沙箱投递：显式寻址到目标的文本控件，光标移到末尾后 EM_REPLACESEL
            # 写入（微探针实测 WM_PASTE 在本机落不了字，见 _sandbox_insert）。
            # 防贴错靠精确 hwnd + 进程黑名单，不靠前台/剪贴板。
            blocked, why = is_input_blocked(target_hwnd)
            if blocked:
                return {"ok": False, "note": "目标是禁区窗口（%s），已停手" % why}
            edit = edit_hint or _find_edit_control(target_hwnd) or _focus_control_of(target_hwnd)
            import ctypes.wintypes as wt
            n = ctypes.windll.user32.SendMessageW(wt.HWND(edit), 0x000E, 0, 0)  # GETTEXTLENGTH
            ctypes.windll.user32.SendMessageW(wt.HWND(edit), 0x00B1, int(n), int(n))  # 光标到末尾
            _sandbox_insert(edit, text)
            return {"ok": True, "note": "沙箱 EM_REPLACESEL 写入控件 %s" % edit}
        # 二轮焦点规则（用户亲口＋阿米焦点坑②③）：录音开始时已锁定目标窗，
        # 这里只判两件事——目标窗还在不在（IsWindow）、目的地是不是 MuMu。
        # 前台被谁占着、鼠标动没动、MuMu 在不在后台，都不触发失败：
        # 粘贴交给 cw.paste_text，它内部用 AttachThreadInput 强切目标窗、
        # 等待后复核前台对上才 Ctrl+V；真切不回去也绝不贴进无关窗口，
        # 正文改走剪贴板保底（见 _tidy_and_write），不丢字。
        if not _is_window(target_hwnd):
            return {"ok": False, "target_gone": True,
                    "note": "刚才那个窗口已经关了，文字没贴出去"}
        proc = cw.window_process_name(target_hwnd)
        if proc in cw.BLOCKED_PROCESSES:
            return {"ok": False, "blocked_mumu": True,
                    "note": "目标是 MuMu，文字没贴进去"}
        ok, note = cw.paste_text(text, target_hwnd)
        if not ok:
            log("paste_text 未成（%s），转剪贴板保底" % (note,))
            return {"ok": False, "in_clipboard": True,
                    "note": "已整理好并复制，点一下输入框粘贴就行"}
        return {"ok": ok, "note": note}

    def _tidy_and_write(self, target_hwnd, audio_wav=None, raw_text=None):
        brain = self._need_brain()
        self._cancel.clear()
        self._busy = True
        try:
            text = brain.tidy_text(audio_wav=audio_wav, raw_text=raw_text,
                                   memory=self.memory)
            if self._cancel.is_set():
                return {"ok": False, "cancelled": True, "note": "任务已取消，结果作废"}
            text = (text or "").strip()
            if not text:
                return {"ok": False, "note": "整理结果为空，没往外写"}
            r = self._deliver(text, target_hwnd)
            if r["ok"]:
                self.last_written = text
            elif not SANDBOX:
                # 保底（二轮硬标准·阿米焦点坑③）：没贴成也绝不丢正文——
                # 纯正文进剪贴板，她点任意输入框粘贴就能用。
                try:
                    if cw.set_clipboard_text(text):
                        r["in_clipboard"] = True
                except Exception as e:
                    log("正文进剪贴板保底失败: %r" % (e,))
            r["text"] = text
            return r
        finally:
            self._busy = False

    def ptt_text(self, raw_text, target_hwnd=None):
        target = target_hwnd or cw.foreground_hwnd()
        return self._tidy_and_write(target, raw_text=raw_text)

    def ptt_file(self, wav_path, target_hwnd=None):
        target = target_hwnd or cw.foreground_hwnd()
        with open(wav_path, "rb") as f:
            data = f.read()
        return self._tidy_and_write(target, audio_wav=data)

    def _resolve_input_device_idx(self):
        """解析录音设备索引与名称（复用于手动录音与游戏陪玩免热键 VAD，PM13 离线自动回默认麦）。"""
        cached = getattr(self, "_rec_device_idx", None)
        if cached is not None:
            try:
                import sounddevice as sd
                d = sd.query_devices(cached)
                return cached, str(d.get("name") or "已选麦克风")
            except Exception:
                self._rec_device_idx = None
        want = ((self.cfg.get("audio") or {}).get("device") or None)
        if not want:
            return None, "系统默认麦克风"
        try:
            import sounddevice as sd
            devs = sd.query_devices()
            exact = [i for i, d in enumerate(devs)
                     if d["max_input_channels"] > 0 and d["name"] == want]
            want_low = str(want).strip().lower()
            fuzzy = [i for i, d in enumerate(devs)
                     if d["max_input_channels"] > 0 and want_low
                     and want_low in str(d.get("name") or "").lower()
                     and i not in exact]
            for idx in exact + fuzzy:
                rec = audio_io.Recorder(device=idx)
                try:
                    rec.start()
                    rec.stop()
                except Exception as e:
                    log("录音设备候选 idx=%d %r 打不开: %r" % (idx, devs[idx]["name"], e))
                    continue
                log("录音设备已钉: idx=%d name=%r" % (idx, devs[idx]["name"]))
                self._rec_device_idx = idx
                return idx, str(devs[idx]["name"])
            log("录音设备候选全打不开，回默认设备")
        except Exception as e:
            log("录音设备解析失败，回默认: %r" % (e,))
        return None, "系统默认麦克风"

    def _make_recorder(self):
        """按 config 的 audio.device 钉录音设备（2026-12-21 换壳接线）。"""
        idx, _name = self._resolve_input_device_idx()
        return audio_io.Recorder(device=idx) if idx is not None else audio_io.Recorder()

    # 搭档自己的窗口判据（阿米代码审查 2026-12-22）：宿主进程名
    # （两种构建名）或标题前缀——前台是它时绝不能把目标锁在自己身上。
    _OWN_PROCS = ("poyo.exe", "electron.exe", "xiaoaibuddy.exe", "xiaoaibuddyhost.exe")
    _OWN_TITLE_PREFIXES = ("POYO", "Poyo", "小搭档", "小小爱桌面搭档", "BuddyDoodle")

    def _resolve_rec_target(self):
        """定这次录音的目标窗：前台窗是搭档自己或黑名单进程（MuMu 等）时，
        回退哨兵记着的上一真实目标窗；都没有返回 0（不锁窗）。
        判据与台前窗哨兵同一套（标题前缀＋进程黑名单），另加宿主进程名。"""
        fg = cw.foreground_hwnd()
        if fg and _is_window(fg):
            proc = cw.window_process_name(fg)
            title = _window_title(fg)
            own = (proc in self._OWN_PROCS
                   or title.startswith(self._OWN_TITLE_PREFIXES))
            if not own and proc not in cw.BLOCKED_PROCESSES:
                return int(fg)
            log("ptt 前台窗不可用 own=%s proc=%r title=%r，回退哨兵目标"
                % (own, proc, title))
        fb = int(self.last_target_hwnd or 0)
        if (fb and _is_window(fb)
                and cw.window_process_name(fb) not in cw.BLOCKED_PROCESSES):
            return fb
        return 0

    def on_system_resume(self):
        """电脑休眠唤醒后立刻清理旧保活套接字并异步重连预热，杜绝睡醒第一句卡死几十秒。"""
        log("system_resume 收到系统唤醒信号，重置大脑保活连接并重新预热")
        try:
            if self.brain is not None and hasattr(self.brain, "reset_connections"):
                self.brain.reset_connections()
        except Exception as e:
            log("system_resume 重置连接异常: %r" % (e,))
        self._warm_brain()
        if self.game_companion and self._game_vad.running:
            threading.Thread(target=self._game_vad.restart, daemon=True).start()
            log("system_resume 游戏陪玩模式已触发麦克风流重建")
        return {"ok": True}

    def _brain_caps(self, brain=None):
        br = brain
        if br is None:
            try:
                br = self._need_brain()
            except Exception:
                br = None
        caps = dict(getattr(br, "capabilities", None) or {})
        raw_prov = getattr(br, "name", None) or self.provider or "gemini"
        prov = normalize_provider_id(raw_prov)
        if "audio_in" not in caps:
            caps["audio_in"] = (prov == "gemini")
        if "vision" not in caps:
            caps["vision"] = (prov != "deepseek")
        if "text" not in caps:
            caps["text"] = True
        return caps, prov

    def _active_brain_meta(self, prov=None, brain=None):
        br = brain if brain is not None else getattr(self, "brain", None)
        bcfg = self.cfg.get("brain") or {}
        provs = bcfg.get("providers") or {}
        raw_p = str(prov or getattr(br, "name", None) or self.provider or bcfg.get("provider") or "gemini").strip().lower()
        norm_p = normalize_provider_id(raw_p)
        p_cfg = dict(provs.get(norm_p) or provs.get(raw_p) or {})
        base_url = str(getattr(br, "base", None) or p_cfg.get("base_url") or "").strip()
        fast_m = str(getattr(br, "fast_model", None) or p_cfg.get("fast_model") or p_cfg.get("model") or "").strip()
        deep_m = str(getattr(br, "deep_model", None) or p_cfg.get("deep_model") or "").strip()
        vis_m = str(getattr(br, "vision_model", None) or p_cfg.get("vision_model") or "").strip()
        cur_m = str(getattr(br, "model", None) or fast_m or deep_m or "").strip()
        return raw_p, norm_p, base_url, fast_m, deep_m, vis_m, cur_m

    def _provider_label(self, prov=None, brain=None, lang=None):
        raw_p, norm_p, base_url, fast_m, deep_m, vis_m, _cur_m = self._active_brain_meta(prov=prov, brain=brain)
        use_lang = lang or getattr(self, "lang", "zh-CN")
        return friendly_provider_label(
            provider=raw_p or norm_p,
            base_url=base_url,
            fast_model=fast_m,
            deep_model=deep_m,
            vision_model=vis_m,
            lang=use_lang,
        )

    def _no_audio_msg(self, prov=None, brain=None):
        lbl_zh = self._provider_label(prov=prov, brain=brain, lang="zh")
        lbl_en = self._provider_label(prov=prov, brain=brain, lang="en")
        return self._tr(
            "当前灵魂卡「%s」暂未开启语音听写哦～点悬浮球「打字提问」就能直接用（写稿/公文/翻译/拖文档/秒开软件全支持）；想用 F9 语音与游戏陪玩，可在设置「灵魂卡 · 器官装配台」点「耳朵 · 听声唤醒」1 秒补装免费 SenseVoice，或切到「国内全能合集（硅基流动）」「海外旗舰全能（Google Gemini）」！" % lbl_zh,
            "Current Soul Card (%s) does not have voice input enabled yet. Click the orb to type (writing, docs, files & fast-open all work!), or open Settings -> Organ Assembly Console -> Ears to add free SenseVoice ASR, or switch to CN All-in-One (SiliconFlow) / Global Flagship (Google Gemini)." % lbl_en,
        )

    def _no_vision_msg(self, feature_zh="看屏", feature_en="screen vision", prov=None, brain=None):
        raw_p, norm_p, base_url, fast_m, deep_m, _vis_m, cur_m = self._active_brain_meta(prov=prov, brain=brain)
        lbl_zh = self._provider_label(prov=raw_p, brain=brain, lang="zh")
        lbl_en = self._provider_label(prov=raw_p, brain=brain, lang="en")
        # 若当前是支持视觉的灵魂卡（如国产大厂看屏 / 硅基流动 / 本地 Ollama）但用户填了纯文本模型，则精准提示具体模型名并引导补配视觉模型
        if norm_p != "deepseek" and cur_m:
            return self._tr(
                "「%s」当前使用的模型（%s）不支持看屏视觉，暂无法使用%s哦～可在设置「灵魂卡 · 器官装配台」点「眼睛 · 看屏涂鸦」填入视觉模型（如 Qwen2.5-VL / qwen-vl-plus / glm-4v-flash），或切到多模态灵魂卡！" % (lbl_zh, cur_m, feature_zh),
                "Model '%s' under %s does not support screen vision, so %s is unavailable. Open Settings -> Organ Assembly Console -> Eyes to set a vision model (e.g., Qwen2.5-VL / qwen-vl-plus / glm-4v-flash), or switch to a multimodal Soul Card!" % (cur_m, lbl_en, feature_en),
            )
        return self._tr(
            "当前灵魂卡「%s」为纯文本模式，暂不支持%s哦～可在设置「灵魂卡 · 器官装配台」点「眼睛 · 看屏涂鸦」补配视觉模型，或切到「国内全能合集（硅基流动）」「国产大厂看屏」「海外旗舰全能」即可畅快体验！" % (lbl_zh, feature_zh),
            "Current Soul Card (%s) is text-only and does not support %s yet. Open Settings -> Organ Assembly Console -> Eyes to add a vision model, or switch to CN All-in-One (SiliconFlow), CN Vision Direct, or Global Flagship!" % (lbl_en, feature_en),
        )

    def _barge_in(self, reason=""):
        """全链路 0ms 硬打断（Barge-in）：用户重新开口或发新指令瞬间，
        ① 0ms 立刻掐停当前 TTS 播报并清零回声窗；② 递增 _voice_gen 使所有在途旧 ASR / LLM / 流式播报立刻作废。"""
        try:
            audio_io.stop_speaking()
        except Exception:
            pass
        self._tts_until = 0.0
        self._voice_gen += 1
        if reason:
            log("barge_in 硬打断生效 (%s) -> voice_gen=%d" % (reason, self._voice_gen))
        return self._voice_gen

    def _ptt_start(self):
        """开始录音（热键按住/F9/麦克风键/ctl 共用）：记台前窗、钉设备开录，
        并挂最长录音自动停计时器（config hotkeys.max_record_s，默认 60 秒）。
        注意：开录瞬间立刻 0ms 掐停在播 TTS 并递增 _voice_gen 硬打断旧流式/ASR，彻底防串台！"""
        if self._recorder is not None:
            return {"ok": True, "recording": True, "note": "已在录音中"}
        # 能力前置拦截：非音频大脑（DeepSeek / OpenAI 兼容 / 本地 Ollama）零崩溃拦住，
        # 不白录一分钟再报错，立刻友好引导改用打字提问或补配耳朵！
        caps, prov = self._brain_caps()
        if not caps.get("audio_in"):
            msg = self._no_audio_msg(prov)
            log("ptt_start 能力门控拦截: provider=%s audio_in=False" % prov)
            self.push_recording(False)
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "recording": False, "unsupported": "audio_in", "note": msg}
        self._barge_in("ptt_start")
        if self._task_running:
            self._task_gen += 1
            self._cancel.set()
            time.sleep(0.06)
        # 清掉上一次任务残留的取消标记，绝不让旧 Esc 静默吞掉新指令
        self._cancel.clear()
        # 提速刀四：录音开始就无锁预热连接，她说完停录时第一笔调用直接用
        self._warm_brain()
        try:
            target = self._resolve_rec_target()
            if not target:
                if CONVO:
                    # 对话主路由（阿米 2026-12-22 死规矩）：问弹窗、使唤
                    # 办事时没有目标窗也必须能录。target=0 照常开录，
                    # 分流到写字/改稿时再走剪贴板保底，绝不盲目贴字。
                    target = 0
                    log("convo：无目标窗，照常录音（target=0）")
                else:
                    self.push_bubble("没找到要贴的目标窗口，先点一下你要输入的地方，再按 F9 说话")
                    self.push_activity("idle")
                    return {"ok": False, "note": "没有可用目标窗口，未开始录音"}
            self._rec_target = target
            # 若游戏陪玩模式正占用麦克风，先让出麦权防 USB 麦双流冲突假死，停录后再自动交回
            self._vad_yielded_for_ptt = False
            if self.game_companion and self._game_vad.running:
                self._game_vad.stop()
                self._vad_yielded_for_ptt = True
            rec = self._make_recorder()
            try:
                rec.start()
            except Exception as first_err:
                if getattr(self, "_rec_device_idx", None) is not None:
                    log("已缓存麦克风打不开（蓝牙断连等），清空缓存并回退默认麦重试: %r" % (first_err,))
                    self._rec_device_idx = None
                    rec = audio_io.Recorder()
                    rec.start()
                else:
                    raise
        except Exception as e:
            log("ptt 开始录音失败: %r" % (e,))
            if getattr(self, "_vad_yielded_for_ptt", False) and self.game_companion:
                self._vad_yielded_for_ptt = False
                threading.Thread(target=self._game_vad.start, daemon=True).start()
            self.push_bubble("麦克风没打开（请检查麦克风连接或 Windows 麦克风隐私权限）：" + _short_err(e))
            # 宿主在 F9 时已无条件先推 listening：启动失败必须把页面
            # 回退到 idle，不然状态与实际不符（阿米代码审查 2026-12-22）。
            self.push_recording(False)
            self.push_activity("idle")
            return {"ok": False, "note": "录音启动失败: %r" % (e,)}
        self._recorder = rec
        self.push_recording(True)
        self.push_activity("listening")
        self.push_retry(False)
        log("ptt 开始录音 target=%s" % (self._rec_target,))
        try:
            max_s = int(((self.cfg.get("hotkeys") or {}).get("max_record_s") or 60))
        except Exception:
            max_s = 60
        if max_s > 0:
            self._rec_timer = threading.Timer(max_s, self._ptt_auto_stop)
            self._rec_timer.daemon = True
            self._rec_timer.start()
        if not SANDBOX:
            # 录音期间轻量监听物理 Esc（仅录音时运行，待机零消耗）：说错按 Esc 直接作废不发模型
            def _watch_rec_esc(rec_ref):
                u = ctypes.windll.user32
                u.GetAsyncKeyState(0x1B)
                while self._recorder is rec_ref:
                    try:
                        if u.GetAsyncKeyState(0x1B) & 0x8000:
                            self.cancel()
                            break
                    except Exception:
                        break
                    time.sleep(0.04)
            threading.Thread(target=_watch_rec_esc, args=(rec,), daemon=True).start()
        return {"ok": True, "recording": True}

    def _ptt_auto_stop(self):
        """最长录音到点自动停（二轮硬标准·阿米三）：停录并照常整理，
        气泡留一句提示，不让她对着已停的麦干说。"""
        if self._recorder is None:
            return
        log("ptt 录音到上限，自动停止")
        r = self._ptt_stop()
        if r.get("ok"):
            self.push_bubble("录音满一分钟，自动停了，正在整理")

    def _tidy_work(self, target, wav):
        """录音整理工作线程（停止/重试共用）：成败都给人话气泡，
        原始报错只进日志；失败且有录音缓存时亮出气泡重试入口。
        对话主路由开启（BUDDY_CONVO=1，仅 Electron 壳设置）时改走
        _voice_dispatch：先转写判意图再分派做事；关时行为与旧版逐字一致。"""
        if CONVO:
            self._voice_dispatch(target, wav)
            return
        try:
            r = self._tidy_and_write(target, audio_wav=wav)
            log("ptt 整理结果: %r" % (r,))
            if r.get("ok"):
                self.push_bubble("")
                self.push_activity("idle")
                self.push_retry(False)
            elif r.get("cancelled"):
                self.push_bubble("")
                self.push_activity("idle")
            elif r.get("target_gone"):
                self.push_bubble("刚才的窗口关了，文字已复制好，在这儿：\n" + (r.get("text") or ""))
                self.push_activity("idle")
            elif r.get("blocked_mumu"):
                self.push_bubble("目标是 MuMu，没往里贴。文字已复制，点别的输入框粘贴就行")
                self.push_activity("error")
            elif r.get("in_clipboard"):
                self.push_bubble(r.get("note") or "已整理好并复制，点一下输入框粘贴就行")
                self.push_activity("idle")
            else:
                self.push_bubble(r.get("note") or "这段没写成")
                self.push_activity("error")
                if self._last_wav:
                    self.push_retry(True)
        except Exception as e:
            log("ptt 整理失败: %r" % (e,))
            self.push_bubble("整理没成功，再说一次试试")
            self.push_activity("error")
            if self._last_wav:
                self.push_retry(True)

    def _ptt_stop(self):
        """停止录音并后台整理：先推「整理中…」＋思考态，整理走后台线程
        不堵界面；录音进重试缓存（二轮硬标准·阿米一③）。"""
        if self._rec_timer is not None:
            try:
                self._rec_timer.cancel()
            except Exception:
                pass
            self._rec_timer = None
        if self._recorder is None:
            # 没在录音也补推 idle：宿主在 F10/松开时无条件先推 thinking，
            # 后端不纠正，页面会永远卡在「思考中」（阿米代码审查 2026-12-22）。
            self.push_recording(False)
            self.push_bubble("")
            self.push_activity("idle")
            return {"ok": False, "recording": False, "note": "当前没在录音"}
        rec, self._recorder = self._recorder, None
        self.push_recording(False)
        target = self._rec_target
        try:
            wav = rec.stop()
        except Exception as e:
            log("ptt 停止录音失败: %r" % (e,))
            self.push_bubble("录音停止失败：" + _short_err(e))
            self.push_activity("error")
            return {"ok": False, "note": "录音停止失败: %r" % (e,)}
        finally:
            if getattr(self, "_vad_yielded_for_ptt", False):
                self._vad_yielded_for_ptt = False
                if self.game_companion:
                    threading.Thread(target=self._game_vad.start, daemon=True).start()
        log("ptt 停止录音 wav=%d bytes target=%s" % (len(wav or b""), target))
        # 静音/无语音能量门控：彻底拦截未开口或纯环境底噪，绝不连同桌面截图发给模型防止看弹窗脑补指令！
        has_sp, sp_info = audio_io.wav_has_speech(wav)
        if not has_sp:
            log("ptt 静音门控拦截（未发模型，零消耗） info=%r inflight=%s" % (sp_info, self._voice_inflight))
            if self._voice_inflight:
                # 上一条真实提问仍在整理返回中：保持原状态，绝不误杀在途回答！
                self.push_activity("thinking")
                return {"ok": False, "silent": True, "recording": False, "note": "上一条还在整理中，请稍候"}
            self.push_bubble("刚才没听到说话声哦（未消耗额度），要说话再按热键试试～")
            self.push_activity("idle")
            return {"ok": False, "silent": True, "recording": False, "note": "未检测到说话声"}
        # 确认录入有效人声后，再递增语音代际（真正开启新一轮提问）
        self._voice_gen += 1
        self._last_wav = wav
        self._last_target = target
        self._cancel.clear()
        if CONVO:
            # 提速刀一（阿米）：停录瞬间后台并行截屏，与随后的转写/
            # 分派并行跑，看屏问答不用再串行等截屏。只截不判，失败
            # 静默（ask 时现抓兜底）；缓存只供紧接着的语音分派消费。
            self._voice_shot_start(async_grab=True)
        if self._busy:
            self.push_bubble("上一段还在整理中，这段先没接上，请稍后再说一次")
            self.push_activity("idle")
            return {"ok": False, "note": "上一段还在整理中"}
        self.push_bubble("整理中…")
        self.push_activity("thinking")
        threading.Thread(target=self._tidy_work, args=(target, wav), daemon=True).start()
        return {"ok": True, "recording": False, "tidying": True}

    def ptt_retry(self):
        """一键重试：拿最近一次录音缓存重新整理（目标窗还在就贴回去，
        不在了走气泡＋剪贴板保底，规则与正常停止完全一致）。"""
        if not self._last_wav:
            return {"ok": False, "note": "没有可重试的录音"}
        if self._busy:
            return {"ok": False, "note": "正在整理中，稍等一下"}
        target = self._last_target or self.last_target_hwnd or cw.foreground_hwnd()
        self.push_bubble("整理中…")
        self.push_activity("thinking")
        threading.Thread(target=self._tidy_work, args=(target, self._last_wav),
                         daemon=True).start()
        return {"ok": True, "retrying": True}

    # ---------- 对话主路由（2026-12-22 用户亲定产品定位，BUDDY_CONVO 门控）
    # F9/打字不再默认「整理贴回」：先转写判意图，大脑分派做事——
    # 提问看屏答、指令动手（写字/成文/改稿/画圈/提醒/朗读/打开/取字），
    # 口述贴回只是其中一种动作。写字/改稿仍走已验死的原链，一行未改。
    def _report_write_result(self, r):
        """写字链结果的人话反馈（与 _tidy_work 的分支口径一致）。"""
        if r.get("ok"):
            self.push_bubble("")
            self.push_activity("idle")
            self.push_retry(False)
        elif r.get("cancelled"):
            self.push_bubble("")
            self.push_activity("idle")
        elif r.get("target_gone"):
            self.push_bubble("刚才的窗口关了，文字已复制好，在这儿：\n" + (r.get("text") or ""))
            self.push_activity("idle")
        elif r.get("blocked_mumu"):
            self.push_bubble("目标是 MuMu，没往里贴。文字已复制，点别的输入框粘贴就行")
            self.push_activity("error")
        elif r.get("in_clipboard"):
            self.push_bubble(r.get("note") or "已整理好并复制，点一下输入框粘贴就行")
            self.push_activity("idle")
        else:
            self.push_bubble(r.get("note") or "这段没写成")
            self.push_activity("error")
            if self._last_wav:
                self.push_retry(True)

    def _keyword_route(self, text):
        """本地直判（阿米提速刀一：高频口令毫秒级正则/关键词直达，
        不打模型）：显式前缀、成文触发、涂鸦开关口令——命中返回
        {route, arg}，不命中返回 None 交大脑分派。判序与原
        _classify 前半逐字一致（关涂鸦先于开涂鸦，防误吞）。"""
        import re
        t = (text or "").strip()
        if not t:
            return None
        # 统一先剥离口语唤醒词前缀（支持「喂，啵啵，…」「POYO：…」「波波 …」等中文标点变体），
        # 防止唤醒词前缀把确认/清空/手帐/场景口令/记忆卡/秒开直判误吞进普通看屏闲聊！
        t_no_wake = re.sub(
            r"^(?:(?:喂|哎|唉|嗨|哈喽|你好|嘿)[，,、！!\s]*)?(?:啵啵|波波|播播|poyo|波哟|波优|播哟|波呦|宝宝|宝|小爱|小搭档)(?:啊|呀|呐)?[：:，,、！!\s]*",
            "",
            t,
            flags=re.I,
        ).strip() or t
        # 方案 A：高风险操控等待确认期间，优先接管「确认继续 / 取消」
        if self._has_pending_task():
            t_clean = t_no_wake.strip("。！!？?，, ")
            if t_clean in ("确认继续", "确认", "继续", "继续吧", "继续执行",
                           "好的继续", "好继续", "执行吧", "点吧", "可以点", "允许"):
                return {"route": "task_confirm", "arg": t}
            if t_clean in ("取消", "算了", "不用了", "别做了", "别点了", "停下", "不继续"):
                return {"route": "task_cancel", "arg": t}
        if t_no_wake.strip("。！! ") in ("清空对话", "清空上下文", "忘掉刚才聊的", "重新开始聊", "新话题", "换个话题"):
            return {"route": "clear_context", "arg": t}
        # 陪看手帐手动口令直达（「记一页手帐/手账 / 写陪看手帐 / 生成陪看手帐」）
        if re.search(r"(?:记一页|写一页|写个?|生成)(?:陪看)?手[帐账]", t_no_wake):
            return {"route": "journal_create", "arg": t}
        # 一键场景口令直达（0.5 秒批量本地执行，零模型消耗）
        macro_hit = self._match_macro(t_no_wake) or self._match_macro(t)
        if macro_hit is not None:
            return {"route": "macro", "arg": macro_hit.get("trigger", ""), "_macro": macro_hit}
        # 待补全提醒续答：如果上一轮问了「提醒我喝水」但没说几点，用户这句直接答「每隔1小时，23点睡8点起」立刻落盘
        pend_rem = getattr(self, "_pending_reminder", None)
        if pend_rem and (time.time() - float(pend_rem.get("ts") or 0.0) <= 180.0):
            if re.search(r"(\d+\s*[点时分秒]|半小时|每[天隔小时分]|睡觉|起床|免打扰|勿扰|明天|今天|上午|下午|晚上)", t_no_wake):
                merged = "%s，%s" % (pend_rem.get("base") or "提醒我", t_no_wake)
                self._pending_reminder = None
                return {"route": "reminder", "arg": merged}
        # 明确提醒/闹钟口令本地直达（防被闲聊误吞：如「朋友叫我去玩」绝不误触发）
        if re.search(
            r"(?:提醒我|(?:几点|几分|到点|准时|明早|明天|后天|等会|待会|过会|\d+\s*[点时分秒秒钟小半].{0,4})叫我|定个?闹钟|设个?提醒|每隔.{1,8}(?:提醒|叫)|每[天小时分].{0,12}提醒|\d+\s*[秒分小时天]后.{0,4}(?:提醒|叫))",
            t_no_wake,
        ) and not re.search(r"(?:怎么|能不能|可以吗|真的能|原理|是不是)", t_no_wake):
            return {"route": "reminder", "arg": t_no_wake}
        # 游戏角色头像图鉴技能直达（先于普通记忆卡判定，支持多角色「记住头像：…」及自然纠错「这不是仇远，是心」「她叫心月狐」）
        if re.search(r"清空(?:一下)?(?:游戏|角色)?头像图鉴", t_no_wake):
            return {"route": "roster_clear", "arg": t_no_wake}
        m_rdel = re.search(r"(?:删掉|删除|忘掉)(?:一下)?(?:游戏)?角色头像[：:\s]*(.+)$", t_no_wake)
        if m_rdel and m_rdel.group(1).strip("。！!？? "):
            return {"route": "roster_delete", "arg": m_rdel.group(1).strip("。！!？? ")}
        if re.search(r"(?:查看|看看|列出)(?:一下)?(?:游戏|角色)?头像图鉴|(?:已记住|记住了)哪些(?:角色)?头像", t_no_wake):
            return {"route": "roster_list", "arg": t_no_wake}
        m_rreg = re.search(r"(?:记住|录入|登记)(?:一下)?(?:游戏)?(?:角色)?头像[：:\s]*(.+)$", t_no_wake)
        if m_rreg and m_rreg.group(1).strip("。！!？? "):
            return {"route": "roster_register", "arg": m_rreg.group(1).strip("。！!？? ")}
        if re.match(r"^(?:请)?(?:帮我)?记住[：:\s]*.*(?:队伍[一二12]|第一排|第二排|从左到右|左边.+右边)", t_no_wake):
            return {"route": "roster_register", "arg": t_no_wake}
        # 记忆卡语音增删直达（统一用去唤醒词后的 t_no_wake 匹配，防止「啵啵，记住…」被误吞进普通看屏闲聊！）
        m_del = re.match(r"^(?:请)?(?:帮我|给我)?(?:忘掉|忘记|删除记忆|删掉记忆|删除|删掉)(?:关于)?[：:，,\s]*(.+)$", t_no_wake)
        if m_del and ("记忆" in t_no_wake or t_no_wake.startswith(("忘掉", "忘记", "帮我忘掉", "帮我忘记"))):
            q_mem = re.sub(r"(?:这条|那条|的)?(?:记忆卡|记忆|事|事情|内容|记录)[。！!？? ]*$", "", m_del.group(1).strip("。！!？? ")).strip()
            if q_mem:
                return {"route": "memory_remove", "arg": q_mem}
        if not re.search(r"[？?]|(?:了吗|没有|记不记得)$", t_no_wake):
            m_add = re.match(
                r"^(?:请)?(?:帮我|给我|替我)?(?:以后|一直|一定|一定要)?(?:记住|记一下|记下来|牢记|存进记忆|写入记忆)[：:，,\s]*(.+)$",
                t_no_wake,
            )
            if not m_add:
                m_add = re.match(r"^(?:please\s+)?remember(?:\s+that)?[:,\s]+(.+)$", t_no_wake, flags=re.I)
            if m_add and ("提醒" not in t_no_wake) and m_add.group(1).strip("。！! "):
                return {"route": "memory_add", "arg": m_add.group(1).strip("。！! ")}
        # 本场人物外貌→角色名口头绑定（如「那个黑发少女是漂泊者」「红帽小姐姐叫安娜」— 3D过场无圆头像也秒记住！）
        if len(t_no_wake) <= 32 and not re.search(r"[？?吗呢谁啥什么哪怎么]", t_no_wake):
            m_alias = re.match(
                r"^(?:刚才|画面里|屏幕上)?(?:那个|那位|这个|这位|左边|右边|中间|穿|戴)?([^\s，,。！!？?]{2,12}?)(?:其实)?(?:是|叫|名字叫|名叫)\s*([\u4e00-\u9fffA-Za-z0-9·]{1,10})[啊呀哦啦呢。！!]*$",
                t_no_wake,
            )
            if m_alias:
                a_desc = m_alias.group(1).strip()
                a_name = m_alias.group(2).strip()
                bad_names = ("什么", "谁", "这样", "那样", "这个", "那个", "对的", "错的", "我的", "好的", "真的", "假的")
                if a_name not in bad_names and re.search(
                    r"发|毛|衣|帽|裙|少女|小姐姐|小哥|少年|男人|女人|帅哥|美女|老板|大叔|妹子|萝莉|正太|左边|右边|前面|后面|红|黑|白|蓝|紫|金|银|粉|绿|黄",
                    a_desc,
                ):
                    return {"route": "character_alias", "arg": a_desc + "=" + a_name}
        # 自然纠错自动记脸（如「这个不是仇远，是心」「她叫心月狐」，排除疑问句防误触发）
        if len(t_no_wake) <= 28 and not re.search(r"[？?吗呢谁啥什么哪怎么]", t_no_wake):
            m_corr = re.match(
                r"^(?:这[个位]?|她|他|这个角色|当前角色)?(?:不是[^，,\s]{1,8}[，,\s]*(?:她是|他是|是|叫)|(?:她是|他是|叫)|(?:角色)?叫)\s*([\u4e00-\u9fffA-Za-z0-9]{1,8})[啊呀哦啦呢。！!]*$",
                t_no_wake,
            )
            if m_corr and m_corr.group(1) not in ("什么", "谁", "这样", "那样", "这个", "那个", "对的", "错的", "我的", "好的"):
                return {"route": "roster_register", "arg": "当前选中的角色叫" + m_corr.group(1)}
        # 「帮我补充 / 帮我回复 / 帮我接着写」默认进气泡出高颗粒度成稿（一键点「贴进输入框」），防乱粘贴误发送；
        # 仅当用户明确说「直接发出去/直接发送/直接提交」时才放行 computer_use 动手；排除「他为什么没回复我」类问句。
        if re.search(r"(?:(?:帮我|替我|给我)(?:补充|回复|回一句|拟一段|续写|接着写|完善一下)|^(?:请)?(?:补充|回复|回一句|拟一段|续写|接着写|完善一下))", t_no_wake) \
                and not re.search(r"(?:直接发出去|直接发送|直接提交|帮我发出去|发给他|发过去|公文|wps|word|为什么|怎么还没)", t_no_wake, flags=re.I):
            return {"route": "draft_reply", "arg": t}
        for pre, route in (("问：", "screen_explain"), ("问:", "screen_explain"),
                           ("改：", "polish"), ("改:", "polish"),
                           ("写：", "dictate"), ("写:", "dictate")):
            if t_no_wake.startswith(pre):
                return {"route": route, "arg": t_no_wake[len(pre):].strip()}
        _is_meta_q = bool(re.search(r"(?:是什么|什么意思|怎么用|原理|吗|能不能|可以吗|真的能|支持吗|会吗)[？?]*$", t_no_wake))
        if (not _is_meta_q) and re.search(
            r"(?:改成|换成|转为|转成|排版成|按|套用|调整为|调成).{0,6}(?:公文|红头|国标|正式公文).{0,4}(?:格式|排版|标准)?"
            r"|(?:公文|国标)(?:格式|排版).{0,4}(?:重排|排版|改一下|调整)",
            t_no_wake,
        ):
            return {"route": "reformat_official", "arg": t}
        if (not _is_meta_q) and re.search(
            r"(?:打开|用|在|新建).{0,6}(?:wps|word|文档|记事本).{0,10}(?:写|起草|生成|整理)"
            r"|(?:写|起草|整理|总结).{1,36}(?:到|在|进|放进|发到|用)?\s*(?:wps|word|文档|记事本)"
            r"|(?:写|起草).{0,8}(?:文章|散文|作文|日记|周报|总结|报告|请假条|公文|通知|请示|通报|纪要|批复|方案|演讲稿|文案|情书|书信|检讨|诗歌|诗|大事件|新闻|资讯|稿子|成稿)"
            r"|写成稿|成稿|口述成文|按老规矩写",
            t_no_wake,
            flags=re.I,
        ):
            return {"route": "compose", "arg": t}
        if re.search(r"^(?:请|帮我|给我)?(?:打开|开一下|进入)(?:poyo|波哟|啵啵|后台|搭档)?(?:设置面板|后台设置|后台中心|poyo设置|波哟设置|啵啵设置)$", t_no_wake, flags=re.I):
            return {"route": "open_settings", "arg": t}
        # 纯净 SOP 模式（禁用记忆·仅用角色卡）与恢复记忆模式口令直达
        if (not _is_meta_q) and re.search(r"(?:开启|打开|进入|切换[到成]?)(?:纯净\s*sop|纯净|纯角色卡|无记忆|零记忆|sop)\s*模式|(?:禁用|关闭|停用)(?:长期)?记忆(?:模式)?", t_no_wake, flags=re.I):
            return {"route": "memory_mode_pure", "arg": t}
        if (not _is_meta_q) and re.search(r"(?:开启|恢复|打开)(?:长期)?记忆(?:陪伴)?模式|(?:退出|关闭)(?:纯净\s*sop|纯净|sop|纯角色卡)\s*模式", t_no_wake, flags=re.I):
            return {"route": "memory_mode_on", "arg": t}
        if any(k in t_no_wake for k in ("退出游戏陪玩", "关闭游戏陪玩", "停止游戏陪玩", "结束游戏陪玩",
                                        "退出陪玩", "关闭陪玩", "别陪玩了", "不用陪玩了")):
            return {"route": "game_companion_off", "arg": t}
        if (not _is_meta_q) and any(k in t_no_wake for k in ("陪我玩游戏", "开启游戏陪玩", "打开游戏陪玩", "进入游戏陪玩",
                                                             "开启陪玩", "打开陪玩")):
            return {"route": "game_companion_on", "arg": t}
        # 陪看模式开关口令直达（二期②，2026-12-23 用户亲定：先判退出防误吞，
        # 严格只有她明确喊「陪我看」才进入，默认关闭、绝不自动进）
        if any(k in t_no_wake for k in ("退出陪看", "关闭陪看", "停止陪看", "结束陪看",
                                        "不用陪我看了", "别陪我看了", "别陪看了")):
            return {"route": "watch_stop", "arg": t}
        if self._watch_active and t_no_wake in ("不看了", "不看啦", "别看了", "停吧"):
            return {"route": "watch_stop", "arg": t}
        if (not _is_meta_q) and any(k in t_no_wake for k in ("陪我看", "陪我一起看", "开启陪看", "打开陪看",
                                                             "进入陪看", "开始陪看")):
            return {"route": "watch_start", "arg": t}
        # 按需智能上翻看上下文（仅当用户明确要求翻看前文/前面聊天/整局上下文时触发，平时零滚轮打扰）
        if (not _is_meta_q) and re.search(
            r"(?:往上翻|往上滚|翻一下前面|滚上去看|看看前面|结合前面|结合上下文|看前面聊天|看整局|前面说了啥|结合前文|翻看前文|翻看前面|看下前面)",
            t_no_wake,
        ):
            return {"route": "scroll_read", "arg": t}
        # 涂鸦开关口令直达（阿米 2026-12-23 修复代码三）：关的口令先判，
        # 同时严禁宽泛匹配「涂鸦」二字，避免「涂鸦圈里是什么」被误判为重开涂鸦！
        if any(k in t_no_wake for k in ("关闭涂鸦", "退出涂鸦", "关画板", "退出画板")):
            return {"route": "doodle_close", "arg": t}
        if (not _is_meta_q) and (
            any(k in t_no_wake for k in ("打开涂鸦", "开启涂鸦", "我要涂鸦",
                                         "打开画板", "开画板", "我要画画", "我画一下", "画给你看"))
            or t_no_wake in ("涂鸦", "画板", "开涂鸦")
        ):
            return {"route": "doodle", "arg": t}
        # 高频操作「本地秒开」直判（常用网站/直达搜索/已索引本机软件，零大模型延迟；
        # 纯视觉模拟模式下自动绕过注册表与快捷方式直开，改由纯看屏鼠标一步步操作）
        fast_hit = computer_use.match_fast_open(t_no_wake) or computer_use.match_fast_open(t)
        if fast_hit is not None:
            if getattr(self, "control_mode", "hybrid_fast") == "pure_vision" and fast_hit.get("kind") in ("builtin", "shortcut"):
                pass
            else:
                return {"route": "fast_open", "arg": t_no_wake, "_fast_hit": fast_hit}
        return None

    def _selection_hint(self, target):
        """非侵入选区探针：只发窗口消息读选区，不碰剪贴板、不注入
        按键（合并调用的前置提示用）。探到=True 可信；探不到只是
        探不到，不等于没选——选区敏感路线另有 _classify 权威复核。"""
        try:
            if target:
                sel, _e = _selection_via_messages(target)
                return bool(sel)
        except Exception:
            pass
        return False

    def _classify(self, text, target=None):
        """意图分派（阿米 2026-12-22 六类口径）：显式触发走规则
        （确定性），其余交大脑 route_intent 分六类——computer_use /
        screen_explain / dictate / polish / ocr / reminder，不确定
        默认 screen_explain，绝不盲目往文档贴字。大脑不可用返回
        None，调用方降级。成文与涂鸦是显式触发的附加路线。"""
        t = (text or "").strip()
        if not t:
            return None
        kw = self._keyword_route(t)
        if kw is not None:
            return kw
        has_sel = False
        try:
            if target:
                if SANDBOX:
                    sel, _e = _selection_via_messages(target)
                    has_sel = bool(sel)
                elif int(cw.foreground_hwnd() or 0) == int(target):
                    has_sel = bool(_clipboard_sentinel_grab())
        except Exception:
            has_sel = False
        brain = self.brain
        fn = getattr(brain, "route_intent", None) if brain is not None else None
        if fn is not None:
            now_str = datetime.now().strftime("%Y-%m-%d %H:%M（%A）")
            try:
                r = fn(text=t, has_selection=has_sel, now_str=now_str)
            except Exception as e:
                log("route_intent 调用失败: %r" % (e,))
                r = None
            if r:
                r["_has_sel"] = has_sel
                return r
        return None

    def _repush_later(self, text):
        """打字入口的页面在 type_submit 返回后会收掉气泡面板，长任务
        的最终反馈用延时补推盖回去（语音入口不需要，SSE 直达）。"""
        if not text:
            return
        try:
            t = threading.Timer(0.7, lambda: self.push_bubble(text))
            t.daemon = True
            t.start()
        except Exception:
            pass

    def _dispatch(self, route, arg, raw, target):
        """按六类分派动手（阿米口径）。screen_explain 自己管气泡
        （ask 流式），其余在这里收口人话反馈。"""
        arg = (arg or "").strip()
        if route == "screen_explain":
            if re_search_explain(raw):
                return self.explain(arg)
            r = self.ask(arg or raw)
            r["route"] = "ask"
            return r
        if route == "dictate":
            if target:
                r = self._tidy_and_write(target, raw_text=arg or raw)
                self._report_write_result(r)
            else:
                # 没目标窗：整理好放剪贴板，绝不盲目贴（阿米死规矩）
                brain = self._need_brain()
                text = (brain.tidy_text(raw_text=arg or raw,
                                        memory=self.memory) or "").strip()
                if text and cw.set_clipboard_text(text):
                    self.last_written = text
                    self.push_bubble("写好了，已经复制，点一下输入框粘贴就行")
                    self.push_activity("idle")
                    r = {"ok": True, "text": text, "in_clipboard": True}
                else:
                    self.push_bubble("没整理出内容")
                    self.push_activity("error")
                    r = {"ok": False, "note": "整理结果为空"}
            r["route"] = "dictate"
            return r
        if route == "polish":
            if not target:
                self.push_bubble("先选中要改的字，再跟我说怎么改")
                self.push_activity("idle")
                return {"ok": False, "note": "没有目标窗口", "route": "polish"}
            r = self.polish(arg or "润色一下", target)
            if r.get("ok"):
                self.push_bubble("改好了，已经贴回去")
                self.push_activity("idle")
            else:
                self.push_bubble(r.get("note") or "没改成")
                self.push_activity("error")
            r["route"] = "polish"
            return r
        if route == "reminder":
            r = self.todo(arg or raw)
            if r.get("ok"):
                self.push_bubble(r.get("note") or "提醒记好啦！")
                self.push_activity("idle")
            else:
                self.push_bubble(r.get("note") or "没记上")
                self.push_activity("idle")
            r["route"] = "reminder"
            return r
        if route == "ocr":
            return self.ocr_screen(target)
        if route == "computer_use":
            r = self.run_desktop_task(arg or raw)
            self._repush_later(self._last_bubble_text)
            return r
        if route == "reformat_official":
            return self.reformat_official(arg or raw)
        if route == "scroll_read":
            return self.scroll_read_context(arg or raw)
        if route == "compose":
            r = self.compose(arg or raw, target)
            return r
        if route == "open_settings":
            PUSH.push("buddyOpenSettings")
            msg = "已为你打开 POYO 设置面板～"
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": True, "note": msg, "route": "open_settings"}
        if route == "doodle":
            return self.doodle()
        if route == "doodle_close":
            r = self.toggle_doodle(False)
            r["route"] = "doodle_close"
            return r
        if route == "game_companion_on":
            return self.set_game_companion(True)
        if route == "game_companion_off":
            return self.set_game_companion(False)
        if route == "memory_mode_pure":
            return self.set_memory_mode("pure_sop")
        if route == "memory_mode_on":
            return self.set_memory_mode("enabled")
        if route == "watch_start":
            return self.start_watch()
        if route == "watch_stop":
            return self.stop_watch()
        if route == "journal_create":
            return self.create_watch_journal()
        if route == "task_confirm":
            return self.confirm_desktop_task()
        if route == "task_cancel":
            return self.cancel_desktop_task()
        if route == "clear_context":
            return self.clear_chat_history()
        if route == "macro":
            m_obj = self._match_macro(arg or raw)
            return self.run_macro(m_obj)
        if route == "roster_register":
            return self.roster_register(arg or raw)
        if route == "character_alias":
            return self.register_character_alias(arg or raw)
        if route == "draft_reply":
            return self.draft_reply(arg or raw)
        if route == "roster_list":
            return self.roster_list()
        if route == "roster_delete":
            return self.roster_delete(arg or raw)
        if route == "roster_clear":
            return self.roster_clear()
        if route == "memory_add":
            r = self.memory_add(arg or raw)
            tname = (r.get("topic_name") or "记忆卡") if isinstance(r, dict) else "记忆卡"
            msg = ("记牢啦！已存入「%s」：%s" % (tname, (arg or raw)[:40])) if r.get("ok") else (r.get("note") or "没记下来")
            self.last_answer = msg
            self._record_chat_turn(raw or arg, msg)
            self.push_bubble(msg)
            self.say(msg)
            self.push_activity("idle")
            r["route"] = "memory_add"
            return r
        if route == "memory_remove":
            r = self.memory_remove_by_query(arg or raw)
            self.push_bubble(r.get("note") or ("已忘掉相关记忆" if r.get("ok") else "记忆卡里没找到相关条"))
            self.push_activity("idle")
            r["route"] = "memory_remove"
            return r
        if route == "fast_open":
            hit = computer_use.match_fast_open(arg or raw)
            r = computer_use.execute_fast_open(hit) if hit else self._open_target(arg or raw)
            log("fast_open %r -> %r" % ((arg or raw)[:40], r))
            msg = r.get("note") or ("已打开" if r.get("ok") else "没打开成")
            if r.get("ok"):
                self._record_chat_turn(raw or arg, msg)
                if hit and hit.get("kind") == "url":
                    self._last_opened_site = {
                        "label": hit.get("label") or "",
                        "url": hit.get("target") or "",
                        "ts": time.time(),
                    }
            self.push_bubble(msg)
            self.push_activity("idle")
            r["route"] = "fast_open"
            return r
        r = self.ask(raw)
        r["route"] = "ask"
        return r

    def _voice_dispatch(self, target_hwnd, audio_wav, from_game_vad=False):
        """语音主路由（阿米 2026-12-22 命名与口径）：转写→意图分派
        →分派做事。tidy_text/polish/剪贴板链一行不动，这里只做外层。
        转写不可用时降级回整理贴回链（有目标窗时），语音链绝不断。
        2026-12-23 提速（阿米刀一）：先走合并链——转写＋分派＋看屏
        回答一笔多模态直出（transcribe_route_answer），本地直判口令
        优先、选区敏感路线回 _classify 权威复核、联网解释与「在哪」
        指路仍走原 ask 链；合并链失败/不适用时完整回退下面的串行
        链（转写→_classify→_dispatch），口径与回退行为不变。
        分段耗时打 voice_seg 日志，交账只认埋点。"""
        import re
        my_vgen = self._voice_gen
        if not from_game_vad:
            self._voice_inflight = True
        try:
            brain = self._need_brain()
            caps, prov = self._brain_caps(brain)
            if not caps.get("audio_in"):
                msg = self._no_audio_msg(prov)
                log("voice_dispatch 能力门控拦截: provider=%s audio_in=False" % prov)
                self.push_bubble(msg)
                self.push_activity("idle")
                return
            # 清理历史残留的 _cancel（仅在本轮录音期间新按的 Esc 才有效，防历史 Esc 静默吃掉后续所有语音！）
            if not from_game_vad:
                self._cancel.clear()
            # 如果用户刚刚拖入了文件（等待提问态），先转写；若命中系统指令（打开B站/定提醒/涂鸦/写稿/记忆卡等）
            # 立刻自动退出文件上下文并执行指令，绝不劫持高频指令！
            if (not from_game_vad) and self._get_active_attached_file() is not None:
                tfn = getattr(brain, "transcribe", None)
                q_raw = None
                if tfn is not None:
                    try:
                        try:
                            q_raw = tfn(audio_wav=audio_wav, memory=self.memory)
                        except TypeError:
                            q_raw = tfn(audio_wav=audio_wav)
                    except Exception:
                        q_raw = None
                if q_raw and q_raw.strip():
                    q_txt = q_raw.strip()
                    kw_hit = self._keyword_route(q_txt)
                    if kw_hit is not None:
                        log("voice_dispatch 检测到指令 %r -> 自动退出文件待问并执行 route=%s" % (q_txt[:40], kw_hit.get("route")))
                        self._attached_file = None
                        self.push_attached_file(None)
                        self._dispatch(kw_hit["route"], kw_hit.get("arg"), q_txt, target_hwnd)
                        return
                    self.ask_attached(q_txt)
                    return
            raw = None
            cls = None
            t_all = time.time()
            mfn = getattr(brain, "transcribe_route_answer", None)
            if mfn is not None:
                img = self._voice_shot_peek()
                if img is None:
                    img = self._grab_screen_jpeg()
                hint_sel = False if from_game_vad else self._selection_hint(target_hwnd)
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M（%A）")
                t0 = time.time()
                m = None
                ctx_txt = self._build_chat_context()
                roster_hint = self._roster_hint_for_image(img, question="", force=bool(from_game_vad))
                if roster_hint:
                    ctx_txt = (ctx_txt + "\n\n" + roster_hint).strip() if ctx_txt else roster_hint
                last_stream_push = [0.0]
                v_voice = self._effective_voice()
                v_out = str(((self.cfg.get("audio") or {}).get("output_device") or "")).strip()
                stream_spk = audio_io.StreamSpeaker(
                    voice=v_voice, output_device=v_out,
                    enabled=(bool(self.speak_on) and (not SANDBOX) and (not from_game_vad)),
                )

                def _on_merged_delta(partial):
                    if self._cancel.is_set() or from_game_vad or (my_vgen != self._voice_gen):
                        if my_vgen != self._voice_gen:
                            stream_spk.cancel()
                        return
                    ptxt = _plain_text(partial or "")
                    if ptxt:
                        stream_spk.feed_partial(ptxt)
                    now_t = time.time()
                    if now_t - last_stream_push[0] < 0.10:
                        return
                    last_stream_push[0] = now_t
                    if ptxt:
                        self.push_bubble(ptxt)

                try:
                    eff_wakeword = bool(self.game_companion_wakeword) and (time.time() >= self._game_wake_open_until)
                    try:
                        m = mfn(audio_wav=audio_wav, image_png=img,
                                has_selection=hint_sel, now_str=now_str,
                                memory=self.memory, context=ctx_txt,
                                on_answer_delta=(None if from_game_vad else _on_merged_delta),
                                game_companion_vad=from_game_vad,
                                wakeword_only=eff_wakeword)
                    except TypeError:
                        try:
                            m = mfn(audio_wav=audio_wav, image_png=img,
                                    has_selection=hint_sel, now_str=now_str,
                                    memory=self.memory, context=ctx_txt,
                                    on_answer_delta=(None if from_game_vad else _on_merged_delta))
                        except TypeError:
                            try:
                                m = mfn(audio_wav=audio_wav, image_png=img,
                                        has_selection=hint_sel, now_str=now_str,
                                        memory=self.memory, context=ctx_txt)
                            except TypeError:
                                m = mfn(audio_wav=audio_wav, image_png=img,
                                        has_selection=hint_sel, now_str=now_str,
                                        memory=self.memory)
                except Exception as e:
                    log("voice_dispatch 合并调用异常，回退串行链: %r" % (e,))
                log("voice_seg combined ms=%d ok=%s vad=%s"
                    % (int((time.time() - t0) * 1000), bool(m), from_game_vad))
                if my_vgen != self._voice_gen:
                    stream_spk.cancel()
                    log("voice_dispatch 旧语音请求(gen=%d)已被新一轮(gen=%d)硬打断，安全丢弃" % (my_vgen, self._voice_gen))
                    return
                if m and m.get("route") == "ignore":
                    if from_game_vad:
                        log("game_vad 忽略游戏背景音/无关杂音")
                    else:
                        log("voice_dispatch 模型判定音频无有效人声（ignore），防看图脑补拦截")
                        self.push_bubble("刚才没听清清晰人声，没做任何操作哦～再说一次吧")
                    self.push_activity("idle")
                    return
                if m and (m.get("text") or "").strip():
                    raw = m["text"]
                    # 1) Python 铁面唤醒词复核：开启唤醒词防误触时，若转写里根本不含「啵啵/POYO」或退出陪玩口令，
                    # 100% 确定性拦截（防止背景视频杂音如「哈基米…」让模型偶尔漏过滤抢答！）
                    if from_game_vad and eff_wakeword:
                        if not re.search(
                            r"(?:啵啵|波波|播播|poyo|波哟|波优|播哟|波呦|宝宝|小爱|小搭档|退出.{0,4}陪玩|关闭.{0,4}陪玩)",
                            raw or "",
                            flags=re.I,
                        ):
                            log("game_vad Python 硬核唤醒词复核拦截无关语音: %r" % (raw[:60],))
                            self.push_activity("idle")
                            return
                    # 2) 纯唤醒词防吞下一句：游戏陪玩模式里若只喊了「啵啵/POYO」还没说正题，
                    # 轻提示并立刻释放 _busy/_tts_until，且开放 12 秒免重复唤醒窗口接下一句！
                    if from_game_vad:
                        norm_raw = re.sub(r"[\s,，。！!？?~～、\.]+", "", raw or "").lower()
                        if re.fullmatch(
                            r"(?:喂|哎|唉|嗨|哈喽|你好|嘿)?"
                            r"(?:啵啵|波波|播播|poyo|波哟|波优|播哟|波呦|宝|宝宝|小爱|小搭档)"
                            r"(?:在吗|在不在|呀|啊|哦|呢|哈)?",
                            norm_raw,
                        ):
                            self._game_wake_open_until = time.time() + 12.0
                            self._tts_until = 0.0
                            self.push_bubble("我在听，说吧～")
                            self.push_activity("idle")
                            log("game_vad 纯唤醒词 raw=%r -> 轻回应并开放 12s 续问窗口" % (raw[:40],))
                            return
                        # 收到实际问题后收回免唤醒窗口，恢复正常唤醒词保护
                        self._game_wake_open_until = 0.0
                    kw = self._keyword_route(raw)
                    if kw is not None:
                        stream_spk.cancel()
                        cls = kw
                    elif (m.get("route") in ("polish", "dictate")
                          and not hint_sel and target_hwnd and not SANDBOX):
                        cls = None
                    elif m.get("route") == "screen_explain" \
                            and (m.get("answer") or "").strip() \
                            and not re.search(r"在哪|哪里|哪儿", raw or "") \
                            and not self._needs_game_web_search(raw, from_game_vad=from_game_vad):
                        if self._cancel.is_set():
                            stream_spk.cancel()
                            self.push_bubble("")
                            self.push_activity("idle")
                            return
                        ans = _plain_text(m["answer"])
                        self.last_answer = ans
                        self._record_chat_turn(raw, ans)
                        self.push_bubble(ans)
                        if stream_spk.enabled:
                            stream_spk.finish(ans)
                            self._tts_until = time.time() + min(14.0, max(2.2, len(ans) * 0.16 + 1.2))
                        else:
                            self.say(ans)
                        self.push_activity("idle")
                        log("voice_dispatch raw=%r -> route=screen_explain"
                            " (merged answer) total ms=%d vad=%s"
                            % (raw[:80], int((time.time() - t_all) * 1000), from_game_vad))
                        return
                    else:
                        cls = {"route": m["route"],
                               "arg": m.get("arg") or "",
                               "_has_sel": hint_sel}
            if raw is None:
                t0 = time.time()
                tfn = getattr(brain, "transcribe", None)
                if tfn is not None:
                    try:
                        try:
                            raw = tfn(audio_wav=audio_wav, memory=self._active_memory())
                        except TypeError:
                            raw = tfn(audio_wav=audio_wav)
                    except Exception as e:
                        log("voice_dispatch 转写失败: %r" % (e,))
                log("voice_seg transcribe ms=%d"
                    % int((time.time() - t0) * 1000))
                if my_vgen != self._voice_gen:
                    log("voice_dispatch 旧 ASR(gen=%d)已被新一轮(gen=%d)硬打断，安全丢弃" % (my_vgen, self._voice_gen))
                    return
            if from_game_vad:
                if not (raw or "").strip():
                    log("game_vad 未识别出有效对话，静默返回")
                    self.push_activity("idle")
                    return
                if mfn is None:
                    eff_wakeword = bool(self.game_companion_wakeword) and (time.time() >= self._game_wake_open_until)
                    if eff_wakeword and not re.search(
                        r"(?:啵啵|波波|播播|poyo|波哟|波优|播哟|波呦|宝宝|小爱|小搭档|退出.{0,4}陪玩|关闭.{0,4}陪玩)",
                        raw or "",
                        flags=re.I,
                    ):
                        log("game_vad 独立 ASR 唤醒词复核拦截无关语音: %r" % (raw[:60],))
                        self.push_activity("idle")
                        return
                    norm_raw = re.sub(r"[\s,，。！!？?~～、\.]+", "", raw or "").lower()
                    if re.fullmatch(
                        r"(?:喂|哎|唉|嗨|哈喽|你好|嘿)?"
                        r"(?:啵啵|波波|播播|poyo|波哟|波优|播哟|波呦|宝|宝宝|小爱|小搭档)"
                        r"(?:在吗|在不在|呀|啊|哦|呢|哈)?",
                        norm_raw,
                    ):
                        self._game_wake_open_until = time.time() + 12.0
                        self._tts_until = 0.0
                        self.push_bubble("我在听，说吧～")
                        self.push_activity("idle")
                        return
                    self._game_wake_open_until = 0.0
            if not raw:
                if target_hwnd:
                    log("voice_dispatch 转写为空/不可用，降级整理贴回链")
                    r = self._tidy_and_write(target_hwnd, audio_wav=audio_wav)
                    self._report_write_result(r)
                else:
                    self.push_bubble("没听清，再说一次试试")
                    self.push_activity("error")
                    if self._last_wav:
                        self.push_retry(True)
                return
            if self._cancel.is_set() or my_vgen != self._voice_gen:
                log("voice_dispatch 收到实时取消/打断信号，中止本轮处理 raw=%r" % ((raw or "")[:40],))
                if my_vgen == self._voice_gen:
                    self.push_bubble("")
                    self.push_activity("idle")
                return
            if cls is None:
                t0 = time.time()
                cls = self._classify(raw, target_hwnd)
                log("voice_seg classify ms=%d"
                    % int((time.time() - t0) * 1000))
                if my_vgen != self._voice_gen:
                    log("voice_dispatch 旧 classify(gen=%d)已被新一轮(gen=%d)硬打断，安全丢弃" % (my_vgen, self._voice_gen))
                    return
            if cls is None:
                cls = {"route": "screen_explain", "arg": raw}
            # 游戏陪玩防封号保险丝：免热键语音若命中游戏前台，严禁走 computer_use 注入键鼠，自动转看屏讲解
            if from_game_vad and cls.get("route") == "computer_use":
                fg_now = cw.foreground_hwnd()
                blk, _ = cw.is_blocked_window(fg_now) if fg_now else (False, "")
                is_g, _, _ = game_guard.detect_fullscreen_game(fg_now) if fg_now else (False, "", {})
                if blk or is_g:
                    log("game_vad 拦截游戏内操控意图，安全转为看屏讲解: %r" % (raw[:60],))
                    cls = {"route": "screen_explain", "arg": raw}
            log("voice_dispatch raw=%r -> route=%s arg=%r vad=%s"
                % (raw[:80], cls.get("route"), (cls.get("arg") or "")[:60], from_game_vad))
            self._dispatch(cls["route"], cls.get("arg"), raw, target_hwnd)
        except Exception as e:
            log("voice_dispatch 处理失败: %r" % (e,))
            if from_game_vad:
                self.push_activity("idle")
                return
            self.push_bubble("没处理成，再说一次试试")
            self.push_activity("error")
            if self._last_wav:
                self.push_retry(True)
        finally:
            if (not from_game_vad) and my_vgen == self._voice_gen:
                self._voice_inflight = False

    def ptt_toggle(self):
        """麦克风按钮：录音中→停，没录→开（与旧行为一致）。"""
        if self._recorder is not None:
            return self._ptt_stop()
        return self._ptt_start()

    def ptt_start(self):
        return self._ptt_start()

    def ptt_stop(self):
        return self._ptt_stop()

    # ---------- 看屏问答（内置纯 CPU 隐私马赛克防火墙）
    def _apply_privacy_mask_if_enabled(self, img_bytes):
        if not img_bytes:
            return img_bytes
        pm_cfg = privacy_mask.merge_privacy_cfg(self.cfg.get("privacy_mask"))
        if not pm_cfg.get("enabled"):
            return img_bytes
        proc, title = "", ""
        try:
            fg = int(cw.foreground_hwnd() or 0)
            if fg and _is_window(fg):
                proc = cw.window_process_name(fg) or ""
                title = _window_title(fg) or ""
        except Exception:
            pass
        out, info = privacy_mask.apply_privacy_mask(
            img_bytes, cfg=pm_cfg, foreground_proc=proc, window_title=title
        )
        if info.get("masked"):
            log("privacy_mask 已遮罩 %d 处区域 labels=%r" % (info.get("regions", 0), info.get("labels")))
        return out

    def _grab_screen_png(self):
        if SANDBOX:
            return _sandbox_grab_backdrop_png()
        return self._apply_privacy_mask_if_enabled(screen_mod.grab_png())

    def _grab_screen_jpeg(self):
        # 2026-12-21 提速：看屏问答改走 JPEG 截图（体积约 PNG 的 1/5）；定位仍用 PNG。
        if SANDBOX:
            return _sandbox_grab_backdrop_png()
        return self._apply_privacy_mask_if_enabled(screen_mod.grab_jpeg())

    def _voice_shot_start(self, async_grab=True):
        """清空上一轮截屏缓存并抓取最新一帧 JPEG 供紧随其后的语音问答使用。"""
        self._voice_shot = None

        def _grab():
            try:
                t_g = time.time()
                img = self._grab_screen_jpeg()
                self._voice_shot = (img, time.time())
                log("voice_seg preshot ms=%d bytes=%d"
                    % (int((time.time() - t_g) * 1000), len(img or b"")))
            except Exception as e:
                log("voice_seg preshot 失败（ask 现抓兜底）: %r" % (e,))

        if async_grab:
            threading.Thread(target=_grab, daemon=True).start()
        else:
            _grab()

    def _voice_shot_peek(self, max_age=15.0):
        """停录瞬间并行截好的屏（提速刀一）：15 秒内新鲜就返回，
        过期/没截返回 None。只看不消费，消费在 ask() 真用上的那刻。"""
        shot = getattr(self, "_voice_shot", None)
        if not shot:
            return None
        img, ts = shot
        if img and (time.time() - ts) <= max_age:
            return img
        return None

    def _get_active_attached_file(self):
        att = getattr(self, "_attached_file", None)
        if not att:
            return None
        if time.time() - float(att.get("ts") or 0.0) > 600.0:
            self._attached_file = None
            return None
        return att

    def attach_file(self, path):
        """拖拽文件直问：优先识别 .poyo-card 人格/技能卡带；否则解析图片/PDF/Word/Excel/文本并缓存待问。"""
        if poyo_card.is_poyo_card_file(path):
            try:
                res = poyo_card.import_card_file(path)
                self._pending_poyo_card = res
                prev = res.get("preview") or {}
                log("attach_file 识别到 POYO 灵魂技能卡带: %s" % prev.get("name"))
                self.push_poyo_card(prev)
                return {"ok": True, "kind": "poyo_card", "card": prev}
            except Exception as e:
                note = "这张卡带校验未通过：" + str(e)
                self.push_bubble(note)
                self.push_activity("error")
                return {"ok": False, "note": note}
        info = file_ingest.ingest_file(path)
        if not info.get("ok"):
            note = info.get("note") or "这个文件暂时读不了"
            self.push_bubble(note)
            self.push_activity("error")
            return {"ok": False, "note": note}
        info["ts"] = time.time()
        self._attached_file = info
        meta = {
            "name": info.get("name", ""),
            "kind": info.get("kind", ""),
            "preview": info.get("preview", ""),
            "size_text": info.get("size_text", ""),
        }
        log("attach_file 成功 %s (%s)" % (meta["name"], meta["size_text"]))
        self.push_attached_file(meta)
        return {"ok": True, "file": meta}

    def clear_attached(self):
        self._attached_file = None
        self.push_attached_file(None)
        return {"ok": True}

    def copy_text(self, text=""):
        """原生 Win32 剪贴板写入（无视悬浮球 focusable:false 限制，100% 真写入系统剪贴板）。"""
        s = str(text or "")
        if not s:
            return {"ok": False, "note": "没有可复制的内容"}
        ok = bool(cw.set_clipboard_text(s))
        log("copy_text chars=%d ok=%s" % (len(s), ok))
        return {"ok": ok, "chars": len(s)}

    def paste_bubble_text(self, text=""):
        """一键将气泡内容贴入当前活跃输入框（优先取实时前台非 POYO 窗，避开 0.4s 哨兵延迟；
        自动避让微信只读保护与《鸣潮》禁区，禁区只复制到剪贴板）。"""
        s = str(text or "").strip()
        if not s:
            return {"ok": False, "note": "没有可贴入的内容"}
        cw.set_clipboard_text(s)
        target = 0
        fg = int(cw.foreground_hwnd() or 0)
        if fg and _is_window(fg):
            proc = (cw.window_process_name(fg) or "").lower()
            title = _window_title(fg)
            if (proc not in self._OWN_PROCS) and (not title.startswith(self._OWN_TITLE_PREFIXES)):
                target = fg
        if not target:
            fb = int(self.last_target_hwnd or 0)
            if fb and _is_window(fb):
                target = fb
        if not target:
            return {"ok": True, "copied_only": True, "note": "已复制到剪贴板，点输入框 Ctrl+V 即可"}
        blk, why = is_input_blocked(target)
        if blk:
            return {"ok": True, "blocked": True, "note": "禁区窗口仅已复制到剪贴板"}
        if is_wechat_window(target):
            log("paste_bubble_text 命中微信只读保护，仅复制到剪贴板")
            self.push_bubble("微信窗已开防封只读保护～文字已帮你复制到剪贴板，点一下微信输入框按 Ctrl+V 就能贴进去啦！")
            return {"ok": True, "wechat_readonly": True, "note": "已复制到剪贴板（微信只读保护）"}
        ok, note = cw.paste_text(s, target)
        log("paste_bubble_text target=%s chars=%d ok=%s note=%r" % (target, len(s), ok, note))
        return {"ok": bool(ok), "chars": len(s), "note": note}

    def scroll_read_context(self, question="", max_scrolls=3):
        """按需智能上翻看上下文（最多 3 屏 ＋ 话题边界过滤 ＋ 看完自动滚回原位）：
        1) 优先在用户当前鼠标所在的非 POYO 内容区轻滚（如果鼠标停在球上，则按口令左右提示或目标窗中心定位）；
        2) 《鸣潮》禁区 / 微信防封只读窗 / 管理员提权窗绝不注入滚轮，安全降级单屏回答；
        3) 每翻 1 屏做画面差分，滚到顶提前停；截完后立刻反向滚回原位并还原鼠标位置；
        4) 1~4 屏打包一笔快模型流式直答，强制过滤话题起点之前的无关历史记录。"""
        import ctypes.wintypes as _wtt
        self._active_memory(question)
        # 6 色屏幕涂鸦即指令（Visual Sketch-to-Action）
        sketch_hint = ""
        doodle_alive = bool(self._doodle_proc is not None and self._doodle_proc.poll() is None)
        if doodle_alive:
            meta_fp = os.path.join(ROOT, "logs", "doodle_meta.json")
            if os.path.isfile(meta_fp):
                try:
                    with open(meta_fp, "r", encoding="utf-8") as mf:
                        smeta = json.load(mf)
                    if time.time() - float(smeta.get("ts") or 0) <= 300 and int(smeta.get("count") or 0) > 0:
                        sem_on = bool((self.cfg.get("ui") or {}).get("sketch_semantic", True))
                        intent = sketch_actions.infer_sketch_intent(
                            smeta, user_question=question, semantic_enabled=sem_on, lang=self.lang
                        )
                        if intent.get("system_hint"):
                            sketch_hint = "[涂鸦画笔语义] " + intent["system_hint"]
                        if intent.get("semantic_triggered") and intent.get("effective_question"):
                            question = intent["effective_question"]
                            log("sketch_actions 命中 %s (%s)" % (intent.get("action_id"), intent.get("badge_label")))
                except Exception:
                    pass
        brain = self._need_brain()
        caps, prov = self._brain_caps(brain)
        if not caps.get("vision"):
            msg = self._no_vision_msg("上翻看屏", "scroll-read screen vision", prov)
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "scroll_read"}
        fn = getattr(brain, "ask_multi_screen_stream", None)
        if fn is None:
            return self.ask(question or "请结合当前屏幕内容回答。")
        q = (question or "").strip() or "请结合前面的上下文帮我梳理当前话题。"
        self._cancel.clear()
        self._busy = True
        self.push_activity("thinking")

        u32 = ctypes.windll.user32
        target = 0
        fg = int(cw.foreground_hwnd() or 0)
        if fg and _is_window(fg):
            proc = (cw.window_process_name(fg) or "").lower()
            title = _window_title(fg)
            if (proc not in self._OWN_PROCS) and (not title.startswith(self._OWN_TITLE_PREFIXES)):
                target = fg
        if not target:
            fb = int(self.last_target_hwnd or 0)
            if fb and _is_window(fb):
                target = fb

        can_scroll = not SANDBOX
        skip_reason = ""
        if can_scroll and target:
            blk, _why = is_input_blocked(target)
            if blk:
                can_scroll = False
                skip_reason = "游戏禁区不自动滚轮"
            elif is_wechat_window(target):
                can_scroll = False
                skip_reason = "微信只读保护不自动滚轮"
            elif computer_use.is_foreground_elevated():
                can_scroll = False
                skip_reason = "管理员窗口不自动滚轮"

        orig_pos = computer_use.get_cursor_pos()
        sx, sy = orig_pos
        poyo_rects = watch_mode.find_poyo_window_rects() if not SANDBOX else []

        # 结合最近 2 轮对话关键词判断目标区域（即使这一句没重复「小爱/右边」，也能衔接上一句的上下文）
        recent_q = " ".join(
            str((t or {}).get("q") or "") for t in (getattr(self, "_chat_history", None) or [])[-2:]
        )
        hint_txt = (q + " " + recent_q).strip()

        raw_frames = []
        scrolled_steps = 0
        delta_up = 8
        try:
            if can_scroll:
                self.push_bubble("正在定位聊天区并轻翻前文（最多 %d 屏，看完自动滚回原位）…" % max_scrolls)
            else:
                self.push_bubble("正在看当前画面整理上下文…")

            def _grab_and_sig(cx_px, cy_px):
                jpg = self._grab_screen_jpeg()
                sig, mask = None, None
                try:
                    from PIL import Image
                    import io as _io
                    im = Image.open(_io.BytesIO(jpg))
                    iw, ih = im.size
                    scx = int(cx_px * iw / max(1, u32.GetSystemMetrics(0) or 1920))
                    scy = int(cy_px * ih / max(1, u32.GetSystemMetrics(1) or 1080))
                    rx0 = max(0, scx - 300)
                    ry0 = max(0, scy - 240)
                    rx1 = min(iw, scx + 300)
                    ry1 = min(ih, scy + 240)
                    roi = im.crop((rx0, ry0, rx1, ry1)) if (rx1 - rx0 > 60 and ry1 - ry0 > 60) else im
                    sig, mask = watch_mode.compute_signature(roi, mask_rects=None)
                except Exception:
                    sig, mask = None, None
                return jpg, sig, mask

            f0_raw = self._grab_screen_jpeg()
            if f0_raw:
                raw_frames.append(f0_raw)

            # 智能视觉定位真正的可滚动聊天/正文面板中心（分屏/侧边栏场景下哪怕鼠标停在球下也能精准找到小爱侧边栏！）
            if can_scroll and f0_raw:
                located_pt = None
                loc_fn = getattr(brain, "locate", None)
                if loc_fn is not None:
                    try:
                        loc_q = (
                            "用户想往上翻看前文的那个聊天记录或正文可滚动面板的中央位置"
                            "（结合她的提问：%s；绝对不要选顶部 POYO 悬浮球或白色气泡，也不要选无关的视频/网页侧）"
                            % hint_txt[:90]
                        )
                        rel = loc_fn(image_png=f0_raw, query=loc_q, memory=self.memory)
                        if rel and len(rel) == 2:
                            lx, ly = computer_use.rel_to_px(rel[0], rel[1])
                            in_p = any(rl - 16 <= lx <= rr + 16 and rt - 16 <= ly <= rb + 16
                                       for (rl, rt, rr, rb) in poyo_rects)
                            if not in_p and lx > 10 and ly > 60:
                                located_pt = (lx, ly)
                                log("scroll_read 视觉定位到滚动区中心 (%d,%d) rel=%r" % (lx, ly, rel))
                    except Exception as e:
                        log("scroll_read 视觉定位回退启发式: %r" % (e,))

                if located_pt:
                    sx, sy = located_pt
                elif target:
                    tr = _wtt.RECT()
                    u32.GetWindowRect(_wtt.HWND(target), ctypes.byref(tr))
                    tl, tt, tr_x, tb = tr.left, tr.top, tr.right, tr.bottom
                    tw, th = max(1, tr_x - tl), max(1, tb - tt)
                    in_poyo = any(rl - 24 <= sx <= rr + 24 and rt - 24 <= sy <= rb + 120
                                  for (rl, rt, rr, rb) in poyo_rects)
                    in_target = (tl + 16 <= sx <= tr_x - 16) and (tt + 80 <= sy <= tb - 48)
                    if (not in_target) or in_poyo:
                        if re.search(r"右边|右侧|侧边栏|小爱|狼人杀|muse", hint_txt, flags=re.I):
                            sx = tl + int(tw * 0.82)
                        elif re.search(r"左边|左侧", hint_txt):
                            sx = tl + int(tw * 0.30)
                        else:
                            sx = tl + tw // 2
                        sy = tt + int(th * 0.54)

                # 用最终确定的 (sx, sy) 对第 0 屏算基准局部指纹
                try:
                    from PIL import Image
                    import io as _io
                    im0 = Image.open(_io.BytesIO(f0_raw))
                    iw, ih = im0.size
                    scx = int(sx * iw / max(1, u32.GetSystemMetrics(0) or 1920))
                    scy = int(sy * ih / max(1, u32.GetSystemMetrics(1) or 1080))
                    rx0, ry0 = max(0, scx - 300), max(0, scy - 240)
                    rx1, ry1 = min(iw, scx + 300), min(ih, scy + 240)
                    roi0 = im0.crop((rx0, ry0, rx1, ry1)) if (rx1 - rx0 > 60 and ry1 - ry0 > 60) else im0
                    prev_sig, prev_mask = watch_mode.compute_signature(roi0, mask_rects=None)
                except Exception:
                    prev_sig, prev_mask = None, None

                actual_up_calls = 0
                try:
                    for step_i in range(max_scrolls):
                        if self._cancel.is_set():
                            break
                        computer_use.scroll_at(delta_up, px=sx, py=sy)
                        actual_up_calls += 1
                        time.sleep(0.35)
                        fi, sig_i, mask_i = _grab_and_sig(sx, sy)
                        if prev_sig and sig_i:
                            mad, _ratio = watch_mode.diff_signatures(prev_sig, sig_i, prev_mask, mask_i)
                        else:
                            mad = 99.0
                        log("scroll_read step=%d mad=%.2f at=(%d,%d)" % (step_i + 1, mad, sx, sy))
                        if mad < 0.8:
                            # 已真正翻到顶部或区域不可滚动，立刻停翻
                            break
                        scrolled_steps += 1
                        if fi:
                            raw_frames.append(fi)
                        prev_sig, prev_mask = sig_i, mask_i
                finally:
                    # 无论是否提前触顶或取消，按实际发出的上滚次数全部反向滚回原位＋恢复鼠标原位
                    if actual_up_calls > 0:
                        for _ in range(actual_up_calls):
                            computer_use.scroll_at(-delta_up, px=sx, py=sy)
                            time.sleep(0.14)
                    try:
                        u32.SetCursorPos(int(orig_pos[0]), int(orig_pos[1]))
                    except Exception:
                        pass

            if self._cancel.is_set():
                self.push_bubble("")
                return {"ok": False, "cancelled": True, "route": "scroll_read"}

            frames = list(reversed(raw_frames))
            self.push_bubble("已翻看 %d 屏上下文，正在滤除无关历史并整理回答…" % len(frames))
            last_push = [0.0]

            def _on_delta(partial):
                if self._cancel.is_set():
                    return
                now_t = time.time()
                if now_t - last_push[0] < 0.10:
                    return
                last_push[0] = now_t
                pt = _plain_text(partial or "")
                if pt:
                    self.push_bubble(pt)

            ctx_txt = self._build_chat_context()
            ans = _plain_text(fn(images=frames, question=q, memory=self.memory,
                                 context=ctx_txt, on_delta=_on_delta) or "")
            if self._cancel.is_set():
                self.push_bubble("")
                return {"ok": False, "cancelled": True, "route": "scroll_read"}
            if not ans:
                ans = "没从前文里整理出有效回答，再换个问法试试吧"
            if skip_reason and len(frames) == 1:
                ans = ans + "\n（提示：%s，本次仅看了当前屏）" % skip_reason
            self.last_answer = ans
            self._record_chat_turn(q, ans)
            self.push_bubble(ans)
            self.say(ans)
            log("scroll_read 完成 frames=%d scrolled=%d skip=%r chars=%d"
                % (len(frames), scrolled_steps, skip_reason, len(ans)))
            return {"ok": True, "frames": len(frames), "scrolled": scrolled_steps,
                    "answer": ans, "route": "scroll_read"}
        except Exception as e:
            log("scroll_read 失败: %r" % (e,))
            self.push_bubble("翻看前文没成功，再试一次看看")
            self.push_activity("error")
            return {"ok": False, "note": "翻看前文失败", "route": "scroll_read"}
        finally:
            if my_vgen == self._voice_gen:
                self._busy = False
                self.push_activity("idle")

    def ask_attached(self, question=""):
        """直接针对刚刚拖进来的文件提问（流式推送气泡＋记入最近对话）。"""
        att = self._get_active_attached_file()
        if not att:
            self.push_bubble("还没有拖进来的文件哦，把图片或文档拖到小胶囊上就能直接问")
            self.push_activity("idle")
            return {"ok": False, "note": "没有待问文件"}
        brain = self._need_brain()
        fn = getattr(brain, "ask_file_stream", None)
        if fn is None:
            msg = self._tr(
                "当前灵魂卡暂不支持直接读文件，可在设置「灵魂卡 · 器官装配台」切换任意云端或本地灵魂卡试试",
                "Current Soul Card does not support direct file reading. Try switching to another Soul Card in Settings -> Organ Assembly Console.",
            )
            self.push_bubble(msg)
            self.push_activity("error")
            return {"ok": False, "note": msg}
        self._cancel.clear()
        self._busy = True
        self.push_activity("thinking")
        q = (question or "").strip() or "请用大白话帮我总结这份文件的重点。"
        last_push = [0.0]

        def _on_delta(partial):
            if self._cancel.is_set():
                return
            now_t = time.time()
            if now_t - last_push[0] < 0.10:
                return
            last_push[0] = now_t
            pt = _plain_text(partial or "")
            if pt:
                self.push_bubble(pt)

        try:
            ctx_txt = self._build_chat_context()
            ans = _plain_text(fn(file_info=att, question=q, memory=self.memory,
                                 context=ctx_txt, on_delta=_on_delta) or "")
            if self._cancel.is_set():
                self.push_bubble("")
                return {"ok": False, "cancelled": True}
            if not ans:
                ans = "没从文件里提取到有效回答，再换个问法试试吧"
            self.last_answer = ans
            self._record_chat_turn("[%s] %s" % (att.get("name", "文件"), q), ans)
            self.push_bubble(ans)
            self.say(ans)
            return {"ok": True, "answer": ans, "route": "ask_attached"}
        except Exception as e:
            log("ask_attached 失败: %r" % (e,))
            self.push_bubble("读取文件回答没成功，再试一次看看")
            self.push_activity("error")
            return {"ok": False, "note": "读取文件失败"}
        finally:
            self._busy = False
            # 回答完后自动结束单次文件锁定（答案已写入多轮对话记忆，追问照样记得住，
            # 同时彻底防止后续说「打开B站」「提醒我喝水」被旧文件劫持！）
            self._attached_file = None
            self.push_attached_file(None)
            self.push_activity("idle")

    def selection_magic_trigger(self):
        """划词轻魔法热键入口（Ctrl+Shift+Q / 右键菜单）：等待松键后静默取选区，
        若未选中但剪贴板已有刚复制的文字也自动承接，弹出 4 选 1 魔法动作条。"""
        fg = cw.foreground_hwnd()
        if fg:
            blocked, why = is_input_blocked(fg)
            if blocked:
                log("selection_magic_trigger 禁区窗口拦截: %s" % why)
                return {"ok": False, "blocked": True, "note": "禁区窗口不触发划词"}
        sel = ""
        from_clip = False
        try:
            if SANDBOX and fg:
                sel, _e = _selection_via_messages(fg)
            else:
                sel = _clipboard_sentinel_grab(wait_release=True)
        except Exception:
            sel = ""
        sel = (sel or "").strip()
        if not sel and not SANDBOX:
            try:
                clip_fb = (cw.get_clipboard_text() or "").strip()
                if clip_fb and clip_fb != "__POYO_CLIP_SENTINEL_8F3A__" and len(clip_fb) <= 4000:
                    sel = clip_fb
                    from_clip = True
            except Exception:
                pass
        if not sel:
            log("selection_magic_trigger 未读到选中或剪贴板文字")
            self.push_bubble("先用鼠标涂蓝选中一段文字（或按 Ctrl+C 复制），再按 Ctrl+Shift+Q 就能一键翻译、解释或润色啦～")
            self.push_activity("idle")
            return {"ok": False, "note": "未读到选中文字"}
        self._magic_sel = {"text": sel[:4000], "hwnd": int(fg or 0), "ts": time.time()}
        info = {"preview": sel.replace("\n", " ")[:44], "chars": len(sel), "from_clip": from_clip}
        log("selection_magic_trigger chars=%d from_clip=%s" % (len(sel), from_clip))
        self.push_selection_magic(info)
        return {"ok": True, "selection": info}

    def selection_magic_run(self, action="explain"):
        """执行划词轻魔法动作：explain / translate / polish / memory。"""
        ms = getattr(self, "_magic_sel", None)
        if not ms or (time.time() - float(ms.get("ts") or 0.0) > 300.0):
            self.push_bubble("选中内容已过期，重新划选按 Ctrl+Shift+Q 试试")
            self.push_activity("idle")
            return {"ok": False, "note": "选中内容已过期"}
        sel = ms.get("text") or ""
        action = str(action or "explain").strip().lower()
        if action == "memory":
            note = " ".join(sel.splitlines()).strip()[:160]
            r = self.memory_add(note)
            self.push_bubble("已存进记忆卡啦：" + note[:36])
            self.push_activity("idle")
            return r
        if action == "vocab":
            term = " ".join(sel.splitlines()).strip()[:80]
            meaning = ""
            try:
                br = self.brain
                if br is not None and hasattr(br, "selection_magic"):
                    meaning = _plain_text(br.selection_magic(action="translate", text=term, memory="") or "")[:120]
            except Exception:
                meaning = ""
            r = self.vocab_store.add_word(term=term, meaning=meaning or "（已收录待补充释义）", example=sel[:140])
            self.push_bubble("已存入双语生词本：" + term + ((" → " + meaning[:38]) if meaning else ""))
            self.push_activity("idle")
            return r
        brain = self._need_brain()
        fn = getattr(brain, "selection_magic", None)
        if fn is None:
            msg = self._tr(
                "当前灵魂卡暂不支持划词魔法，可在设置「灵魂卡 · 器官装配台」切换灵魂卡试试",
                "Current Soul Card does not support Selection Magic. Try switching Soul Cards in Settings -> Organ Assembly Console.",
            )
            self.push_bubble(msg)
            self.push_activity("error")
            return {"ok": False, "note": msg}
        self._cancel.clear()
        self._busy = True
        self.push_activity("thinking")
        last_push = [0.0]

        def _on_delta(partial):
            if self._cancel.is_set():
                return
            now_t = time.time()
            if now_t - last_push[0] < 0.10:
                return
            last_push[0] = now_t
            pt = _plain_text(partial or "")
            if pt:
                self.push_bubble(pt)

        try:
            ans = _plain_text(fn(action=action, text=sel, memory=self.memory, on_delta=_on_delta) or "")
            if self._cancel.is_set():
                self.push_bubble("")
                return {"ok": False, "cancelled": True}
            if action == "polish" and ans:
                try:
                    cw.set_clipboard_text(ans)
                except Exception:
                    pass
                ans_show = ans + "\n\n（已自动复制到剪贴板，按 Ctrl+V 即可直接替换）"
            else:
                ans_show = ans or "没处理出结果，再试一次看看"
            self.last_answer = ans or ans_show
            lbl = {"explain": "大白话解释", "translate": "翻译", "polish": "润色"}.get(action, action)
            self._record_chat_turn("[划词%s] %s" % (lbl, sel[:40]), ans or ans_show)
            self.push_bubble(ans_show)
            return {"ok": True, "answer": ans_show, "action": action}
        except Exception as e:
            log("selection_magic_run 失败: %r" % (e,))
            self.push_bubble("划词处理没成功，再试一次看看")
            self.push_activity("error")
            return {"ok": False, "note": "处理失败"}
        finally:
            if my_vgen == self._voice_gen:
                self._busy = False
                self.push_activity("idle")

    def ask(self, question):
        """看屏问答（2026-12-22 阿米埋点版 ask_with_stats 合入）：
        如果刚刚拖入了文件（10 分钟内有效），优先直接针对文件回答；否则走流式看屏问答。"""
        if self._get_active_attached_file() is not None:
            r = self.ask_attached(question)
            r["seq"] = self.ui_store.snapshot()["seq"]
            r["activity"] = "idle"
            return r
        self._active_memory(question)
        # 6 色屏幕涂鸦即指令（Visual Sketch-to-Action）
        sketch_hint = ""
        doodle_alive = bool(self._doodle_proc is not None and self._doodle_proc.poll() is None)
        if doodle_alive:
            meta_fp = os.path.join(ROOT, "logs", "doodle_meta.json")
            if os.path.isfile(meta_fp):
                try:
                    with open(meta_fp, "r", encoding="utf-8") as mf:
                        smeta = json.load(mf)
                    if time.time() - float(smeta.get("ts") or 0) <= 300 and int(smeta.get("count") or 0) > 0:
                        sem_on = bool((self.cfg.get("ui") or {}).get("sketch_semantic", True))
                        intent = sketch_actions.infer_sketch_intent(
                            smeta, user_question=question, semantic_enabled=sem_on, lang=self.lang
                        )
                        if intent.get("system_hint"):
                            sketch_hint = "[涂鸦画笔语义] " + intent["system_hint"]
                        if intent.get("semantic_triggered") and intent.get("effective_question"):
                            question = intent["effective_question"]
                            log("sketch_actions 命中 %s (%s)" % (intent.get("action_id"), intent.get("badge_label")))
                except Exception:
                    pass
        brain = self._need_brain()
        caps, prov = self._brain_caps(brain)
        can_see = bool(caps.get("vision"))
        if not can_see:
            doodle_on = bool(self._doodle_proc is not None and self._doodle_proc.poll() is None)
            if doodle_on or re.search(
                r"(看.?屏|屏幕上|这.?画面|图里|截.?图|涂鸦|圈里|框里|红框|画.?圈|按钮是啥|这个弹窗)",
                str(question or ""),
            ):
                msg = self._no_vision_msg("看屏/涂鸦识别", "screen/doodle vision", prov)
                self.push_bubble(msg)
                self.push_activity("idle")
                return {"ok": True, "answer": msg, "unsupported": "vision",
                        "seq": self.ui_store.snapshot()["seq"], "activity": "idle"}
        my_vgen = self._voice_gen
        self._cancel.clear()
        self._busy = True
        self.push_activity("thinking")
        t0 = time.time()
        stats = {"streamed": False, "t_first_ms": None,
                 "t_total_ms": None, "chunks": 0}
        try:
            img = None
            if can_see:
                img = self._voice_shot_peek()
                if img is not None:
                    self._voice_shot = None
                    log("ask 用停录并行预截屏（提速刀一）")
                else:
                    img = self._grab_screen_jpeg()
            ans = ""
            stream_fn = getattr(brain, "see_and_answer_stream", None)
            ask_voice = self._effective_voice()
            ask_out = str(((self.cfg.get("audio") or {}).get("output_device") or "")).strip()
            ask_spk = audio_io.StreamSpeaker(
                voice=ask_voice, output_device=ask_out,
                enabled=(bool(self.speak_on) and (not SANDBOX)),
            )
            if stream_fn is not None:
                last_push = [0.0]

                def _on_delta(partial):
                    if self._cancel.is_set() or (my_vgen != self._voice_gen):
                        ask_spk.cancel()
                        return
                    ptxt = _plain_text(partial or "")
                    if ptxt:
                        ask_spk.feed_partial(ptxt)
                    now = time.time()
                    if stats["t_first_ms"] is None and (partial or "").strip():
                        stats["t_first_ms"] = int((now - t0) * 1000)
                    if now - last_push[0] < 0.12:
                        return
                    last_push[0] = now
                    if ptxt:
                        self.push_bubble(ptxt)

                try:
                    ctx_txt = self._build_chat_context()
                    if sketch_hint:
                        ctx_txt = (ctx_txt + "\n\n" + sketch_hint).strip() if ctx_txt else sketch_hint
                    roster_hint = self._roster_hint_for_image(img, question=question)
                    if roster_hint:
                        ctx_txt = (ctx_txt + "\n\n" + roster_hint).strip() if ctx_txt else roster_hint
                    # 游戏新角色抽取/强度/配队/面板问题：自动走联网检索（Google Search Grounding）查最新攻略，杜绝胡编机制！
                    web_fn = getattr(brain, "see_and_answer_web", None)
                    if web_fn is not None and self._needs_game_web_search(question, from_game_vad=self.game_companion):
                        self.push_bubble("正在联网核对最新游戏攻略与角色机制…")
                        try:
                            ans = (web_fn(image_png=img, question=question,
                                          memory=self.memory, context=ctx_txt) or "").strip()
                            if ans:
                                log("ask 命中游戏新角色联网检索攻略 len=%d" % len(ans))
                        except Exception as e_web:
                            log("ask 游戏联网检索失败，回退常规流式: %r" % (e_web,))
                            ans = ""
                    if not ans:
                        try:
                            ans = (stream_fn(image_png=img, question=question,
                                             memory=self.memory,
                                             on_delta=_on_delta,
                                             context=ctx_txt) or "").strip()
                        except TypeError:
                            ans = (stream_fn(image_png=img, question=question,
                                             memory=self.memory,
                                             on_delta=_on_delta) or "").strip()
                        st = getattr(brain, "last_stream_stats", None) or {}
                        stats["streamed"] = bool(ans)
                        stats["chunks"] = int(st.get("chunks") or 0)
                        if stats["t_first_ms"] is None \
                                and st.get("t_first_ms") is not None:
                            stats["t_first_ms"] = st.get("t_first_ms")
                except Exception as e:
                    log("ask 流式失败，回退整段: %r" % (e,))
                    ans = ""
            if not ans:
                ctx_txt = self._build_chat_context()
                roster_hint = self._roster_hint_for_image(img, question=question)
                if roster_hint:
                    ctx_txt = (ctx_txt + "\n\n" + roster_hint).strip() if ctx_txt else roster_hint
                try:
                    ans = (brain.see_and_answer(image_png=img, question=question,
                                                memory=self.memory,
                                                context=ctx_txt) or "").strip()
                except TypeError:
                    ans = (brain.see_and_answer(image_png=img, question=question,
                                                memory=self.memory) or "").strip()
            if self._cancel.is_set() or (my_vgen != self._voice_gen):
                ask_spk.cancel()
                if my_vgen == self._voice_gen:
                    self.push_bubble("")
                return {"ok": False, "cancelled": True,
                        "note": "任务已取消或被新对话打断，回答作废", "stats": stats}
            ans = _plain_text(ans)
            self.last_answer = ans
            self._record_chat_turn(question, ans)
            self.push_bubble(ans)
            stats["t_total_ms"] = int((time.time() - t0) * 1000)
            self.last_ask_stats = stats
            log("ask 完成 streamed=%s first=%sms total=%sms chunks=%s" % (
                stats["streamed"], stats["t_first_ms"],
                stats["t_total_ms"], stats["chunks"]))
            if ask_spk.enabled and ans:
                ask_spk.finish(ans)
                self._tts_until = time.time() + min(14.0, max(2.2, len(ans) * 0.16 + 1.2))
                said = {"ok": True, "note": "流式播报中", "played": True}
            else:
                said = self.say(ans) if ans else {"note": "无回答"}
            out = {"ok": True, "answer": ans, "say": said, "stats": stats}
            # 同步返回带快照序号（阿米修复代码一第 3 点）：打字链路的
            # HTTP 返回本身就是一次收口，前端拿到 answer+seq 可直接
            # 幂等渲染，不必只等 SSE。activity 的 idle 推送在 finally
            # 里紧随其后，序号只会更大，不冲突。
            out["seq"] = self.ui_store.snapshot()["seq"]
            out["activity"] = "idle"
            # 问「X 在哪」时顺带画圈指路（只画不点，失败不影响问答本身）
            import re as _re
            if _re.search(r"在哪|哪里|哪儿", question or ""):
                target_q = _re.sub(r"在哪儿?|在哪里|哪里|哪儿|吗|呢|[？?。！!\s]",
                                   "", question or "").strip()
                target_q = _re.sub(r"^(请问|帮我找|找一下|我想知道)", "",
                                   target_q).strip()
                if target_q:
                    try:
                        out["point"] = self.point_at(target_q, note=ans[:36])
                    except Exception as e:
                        out["point"] = {"ok": False,
                                        "note": "指路失败: %r" % (e,)}
            return out
        finally:
            if my_vgen == self._voice_gen:
                self._busy = False
                self.push_activity("idle")

    # ---------- skills/game-avatar-roster：纯 CPU 本地游戏角色头像图鉴（零显卡/零版权风险/零注入）
    def _needs_game_web_search(self, text="", from_game_vad=False):
        """判断是否需要联网检索最新游戏角色机制/强度/配队/面板，彻底杜绝拿旧知识胡编 2026 新角色。"""
        s = str(text or "").strip()
        if not s:
            return False
        has_game_topic = bool(re.search(
            r"抽不抽|要抽吗|值得抽|厉不厉害|强不强|谁厉害|谁更强|配队|配对|怎么搭|和谁搭|技能|机制|共鸣效率|面板|毕业|专武|声骸|命座|几链|海魔|海墟|深塔|鸣潮|心月狐|爱弥斯|绯雪|达妮娅|洛瑟菈|千咲|弗洛洛|坎特蕾拉|露帕|西格莉卡|锁暝",
            s,
        ))
        if not has_game_topic:
            return False
        if from_game_vad or self.game_companion:
            return True
        fg = cw.foreground_hwnd()
        if fg:
            blk, _ = is_input_blocked(fg)
            if blk:
                return True
        return bool(re.search(r"鸣潮|共鸣效率|声骸|海魔|海墟|深塔|心月狐|爱弥斯|绯雪|达妮娅|洛瑟菈|千咲|弗洛洛|坎特蕾拉|露帕|锁暝", s))

    def _get_roster_skill(self):
        mod = getattr(self, "_roster_skill_mod", None)
        if mod is not None:
            return mod
        try:
            from skills import loader as _skill_loader
            mod = _skill_loader.load_skill_handler("game-avatar-roster")
            self._roster_skill_mod = mod
            return mod
        except Exception as e:
            log("加载 game-avatar-roster 技能失败: %r" % (e,))
            return None

    def _roster_hint_for_image(self, img, question="", force=False):
        """仅当本机图鉴非空且当前处于游戏陪玩/游戏前台/提问涉及配队角色时，
        用纯 CPU 多尺度圆形掩码比对当前画面，输出 100% 实测角色名单注入大脑上下文。"""
        if not img:
            return ""
        mod = self._get_roster_skill()
        if mod is None:
            return ""
        try:
            if not mod.list_roster():
                return ""
            should_run = bool(force or self.game_companion)
            if not should_run:
                fg = cw.foreground_hwnd()
                if fg:
                    blk, _ = is_input_blocked(fg)
                    if blk:
                        should_run = True
            if not should_run and question:
                if re.search(r"队伍|配队|阵容|角色|上半|下半|海魔|海墟|深塔|打法|鸣潮|原神|星铁|绝区零|头像|谁|几个|认", str(question)):
                    should_run = True
            if not should_run:
                return ""
            res = mod.match_screen_avatars(img)
            hits = res.get("matches") or []
            log("roster_match ms=%d hits=%d" % (int(res.get("elapsed_ms") or 0), len(hits)))
            return str(res.get("summary") or "")
        except Exception as e:
            log("roster_match 异常: %r" % (e,))
            return ""

    def roster_register(self, instruction="", image_bytes=None):
        """按用户口述（如「记住头像：队伍一从左到右是弗洛洛、坎特蕾拉、守岸人」）
        在当前屏幕上定位圆形头像、裁剪 64x64 存入本机 %LOCALAPPDATA%\\Poyo\\rosters\\。"""
        mod = self._get_roster_skill()
        if mod is None:
            msg = "头像图鉴技能暂未就绪"
            self.push_bubble(msg)
            self.push_activity("error")
            return {"ok": False, "note": msg}
        brain = self._need_brain()
        caps, prov = self._brain_caps(brain)
        if not caps.get("vision"):
            msg = self._no_vision_msg("看图录入角色头像", "avatar vision registration", prov)
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg}
        loc_fn = getattr(brain, "locate_avatars", None)
        if loc_fn is None:
            msg = self._no_vision_msg("看图录入角色头像", "avatar vision registration", prov, brain=brain)
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg}
        self.push_activity("thinking")
        self.push_bubble("正在定位并记住这些角色头像…")
        img = image_bytes or self._voice_shot_peek() or self._grab_screen_jpeg()
        entries = loc_fn(image_png=img, instruction=instruction)
        if not entries:
            # 3D 过场剧情/无圆形头像列表场景：自动降级为本场人物外貌记忆，绝不白白丢弃用户的纠错！
            m_nm = re.search(r"(?:叫|是)\s*([\u4e00-\u9fffA-Za-z0-9·]{1,10})$", str(instruction or "").strip())
            if m_nm:
                nm = m_nm.group(1).strip()
                self._session_aliases["当前画面主角"] = nm
                if len(self._session_aliases) > 20:
                    self._session_aliases.pop(next(iter(self._session_aliases)))
                msg = "记住啦！这场里这位角色叫「%s」～（当前画面没检测到圆头像，已先记进本场会话；想永久记住可点进记忆卡）" % nm
                self.last_answer = msg
                self._record_chat_turn("[本场记名] " + str(instruction)[:40], msg)
                self.push_bubble(msg)
                self.push_activity("idle")
                log("roster_register 无圆头像 -> 降级本场别名记忆: 当前画面主角=%r" % (nm,))
                return {"ok": True, "alias_saved": nm, "note": msg, "route": "character_alias"}
            msg = "没在当前画面里定位到对应的角色头像，请确认游戏编队或头像正在屏幕上，再对我说一次「记住头像：队伍一从左到右是…」"
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "roster_register"}
        res = mod.register_avatars(img, entries)
        saved = res.get("saved") or []
        if not saved:
            msg = "头像裁剪没成功，请把角色头像露全后再试一次～"
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "roster_register"}
        msg = "记牢啦！已录入 %d 个角色头像：%s（本机图鉴共 %d 位，以后看屏和陪玩都会先本地认准再答，再也不会认错人啦～）" % (
            len(saved), "、".join(saved), int(res.get("total") or len(saved)))
        self.last_answer = msg
        self._record_chat_turn("[录入角色头像] " + str(instruction)[:40], msg)
        self.push_bubble(msg)
        self.push_activity("idle")
        log("roster_register saved=%r total=%s" % (saved, res.get("total")))
        return {"ok": True, "saved": saved, "total": res.get("total"), "note": msg, "route": "roster_register"}

    def roster_list(self):
        mod = self._get_roster_skill()
        items = mod.list_roster() if mod is not None else []
        names = [str(it.get("name") or "") for it in items if it.get("name")]
        msg = ("本机角色头像图鉴已记住 %d 位：%s" % (len(names), "、".join(names))) if names else (
            "本机角色头像图鉴还是空的哦～打开游戏编队界面对我说「记住头像：队伍一从左到右是 XXX、YYY、ZZZ」就能一键录入！"
        )
        self.push_bubble(msg)
        self.push_activity("idle")
        return {"ok": True, "items": items, "names": names, "note": msg, "route": "roster_list"}

    def roster_delete(self, name=""):
        mod = self._get_roster_skill()
        if mod is None:
            return {"ok": False, "note": "头像图鉴技能未就绪"}
        r = mod.delete_avatar(name)
        removed = r.get("removed") or []
        msg = ("已从本机头像图鉴删掉：%s" % "、".join(removed)) if removed else ("头像图鉴里没找到「%s」" % name)
        self.push_bubble(msg)
        self.push_activity("idle")
        return {"ok": bool(removed), "removed": removed, "total": r.get("total", 0), "note": msg, "route": "roster_delete"}

    def _format_session_aliases(self):
        aliases = getattr(self, "_session_aliases", None) or {}
        if not aliases:
            return ""
        lines = ["- 看到「%s」→ 必须称呼为「%s」" % (k, v) for k, v in aliases.items()]
        return "【本场已确认的人物外貌对应表（最高优先级，看屏与陪看必须严格遵守，绝不再叫回外貌代称）】：\n" + "\n".join(lines)

    def register_character_alias(self, spec=""):
        """本场人物外貌→角色名即时绑定（解决 3D 过场剧情无圆头像也能一次纠正、立刻生效）。"""
        raw = str(spec or "").strip()
        if "=" in raw:
            desc, name = [x.strip() for x in raw.split("=", 1)]
        else:
            desc, name = "当前画面主角", raw
        if not desc or not name:
            msg = "没听清是哪位角色呀，可以直接说「那个黑发少女是漂泊者」～"
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "character_alias"}
        self._session_aliases[desc] = name
        while len(self._session_aliases) > 20:
            self._session_aliases.pop(next(iter(self._session_aliases)))
        msg = "记住啦！以后看到「%s」就叫「%s」～（想永久记住可以点「记住：%s是%s」存进记忆卡）" % (desc, name, desc, name)
        self.last_answer = msg
        self._record_chat_turn("[本场记名] %s=%s" % (desc, name), msg)
        self.push_bubble(msg)
        self.push_activity("idle")
        log("character_alias 已绑定 %r -> %r (total=%d)" % (desc, name, len(self._session_aliases)))
        return {"ok": True, "desc": desc, "name": name, "note": msg, "route": "character_alias"}

    def draft_reply(self, raw_request=""):
        """「帮我补充 / 帮我回复」默认气泡成稿链：先认真读屏幕已有内容与具体颗粒度，
        在气泡里生成可直接发送的高质量正文，用户一键点「贴进输入框」即可，绝不乱双击发送！"""
        q = (raw_request or "").strip() or "帮我补充一段具体内容"
        prompt = (
            "用户的请求：%s\n"
            "【高质量补充/回复硬要求】\n"
            "1) 先认真读清屏幕里当前文档、清单或聊天已经写了哪些具体条目、术语和颗粒度；\n"
            "2) 紧贴屏幕上下文直接写出可直接粘贴/发送的纯净正文，颗粒度与已有内容保持一致，给出具体可落地的细节或论据，严禁敷衍写「不错/挺好的/可以补充一下」之类空洞套话；\n"
            "3) 只输出可直接粘贴的正文本身，不要加「好的」「建议补充如下」等客套前缀，也不要用 Markdown 符号（不用 ** 或 #）。"
            % q
        )
        r = self.ask(prompt)
        if isinstance(r, dict):
            r["route"] = "draft_reply"
        return r

    def roster_clear(self):
        mod = self._get_roster_skill()
        if mod is None:
            return {"ok": False, "note": "头像图鉴技能未就绪"}
        mod.clear_roster()
        msg = "本机角色头像图鉴已全部清空～"
        self.push_bubble(msg)
        self.push_activity("idle")
        return {"ok": True, "total": 0, "note": msg, "route": "roster_clear"}

    # ---------- 画圈指路（只画不点，零输入注入）
    def point_at(self, query, note=""):
        brain = self._need_brain()
        caps, prov = self._brain_caps(brain)
        if not caps.get("vision"):
            return {"ok": False, "note": self._no_vision_msg("画圈指路", "screen pointer", prov)}
        png = self._grab_screen_png()
        loc = brain.locate(image_png=png, query=query, memory=self.memory)
        if not loc:
            return {"ok": False, "note": "没在屏幕上找到「%s」" % query}
        px, py = computer_use.rel_to_px(loc[0], loc[1])
        info = self._spawn_overlay(px, py, note or query)
        return {"ok": True, "query": query, "rel": list(loc),
                "px": [px, py], "overlay": info}

    def _spawn_overlay(self, px, py, note):
        import subprocess
        clearfile = os.path.join(ROOT, "logs", "mark_clear.flag")
        try:
            if os.path.exists(clearfile):
                os.remove(clearfile)
        except Exception:
            pass
        env = dict(os.environ)
        env.update({"BUDDY_MARK_X": str(px), "BUDDY_MARK_Y": str(py),
                    "BUDDY_MARK_NOTE": note or "",
                    "BUDDY_MARK_CLEARFILE": clearfile})
        if SANDBOX:
            env["BUDDY_MARK_PROBE_OUT"] = os.path.join(ROOT, "logs", "mark_probe.json")
            env["BUDDY_MARK_LIFE"] = "60"
        p = subprocess.Popen([sys.executable, os.path.join(HERE, "overlay.py")],
                             env=env)
        return {"pid": p.pid, "clearfile": clearfile}

    # ---------- 打字输入（与语音走同一条脑链路：整理/改稿/问答按意图分流）
    def type_input(self, text, target_hwnd=None):
        import re
        text = (text or "").strip()
        if not text:
            return {"ok": False, "note": "输入是空的"}
        self._barge_in("type_input")
        self._cancel.clear()
        # 打字问答一律现抓屏，不消费语音停录的预截屏（防旧图答新问）
        self._voice_shot = None
        target = int(target_hwnd or self.last_target_hwnd
                     or cw.foreground_hwnd() or 0)
        for pre, route in (("问：", "ask"), ("问:", "ask"),
                           ("改：", "polish"), ("改:", "polish"),
                           ("写：", "write"), ("写:", "write")):
            if text.startswith(pre):
                body = text[len(pre):].strip()
                if route == "ask":
                    r = self.ask(body)
                elif route == "polish":
                    r = self.polish(body, target)
                else:
                    r = self.ptt_text(body, target)
                r["route"] = route
                return r
        if CONVO:
            # 对话主路由（仅 Electron 壳开启）：显式前缀已在上面处理，
            # 其余交给与语音同一套分派；分派不了再落回下面的老启发式。
            cls = self._classify(text, target)
            if cls is not None:
                r = self._dispatch(cls["route"], cls.get("arg"), text, target)
                if isinstance(r, dict):
                    r.setdefault("route", cls["route"])
                    return r
                return {"ok": True, "route": cls["route"]}
        # 有选区 → 当作改稿指令（正式版只在目标仍是台前窗时才探选区，防探错窗）
        sel = ""
        try:
            if target:
                if SANDBOX:
                    sel, _e = _selection_via_messages(target)
                elif int(cw.foreground_hwnd() or 0) == target:
                    sel = _clipboard_sentinel_grab()
        except Exception:
            sel = ""
        if sel:
            r = self.polish(text, target)
            r["route"] = "polish"
            return r
        if re.search(r"[？?]\s*$", text) or re.match(
                r"^(什么是|怎么|为什么|为啥|哪个|哪儿|哪里|多少|几点|请问|能不能|是不是|有没有|在哪)",
                text):
            r = self.ask(text)
            r["route"] = "ask"
            return r
        r = self.ptt_text(text, target)
        r["route"] = "write"
        return r

    def input_mode(self, open_):
        self.do_input(bool(open_))
        return {"ok": True, "input_open": bool(open_)}

    # ---------- 真拖拽（页面 mousedown/move 驱动，宿主移窗）
    def drag_begin(self):
        impl = getattr(self, "_drag_begin_impl", None)
        if impl is None:
            return {"ok": False, "note": "宿主未接拖拽"}
        return impl()

    def drag_move(self, x, y):
        impl = getattr(self, "_drag_move_impl", None)
        if impl is None:
            return {"ok": False}
        return impl(int(x), int(y))

    def ask_ui(self):
        # 正式版：看屏问答由语音提问；今晚验证走 ask(文字问题）
        return {"ok": False, "note": "看屏问答请按住说话提问（验证请走 ask）"}

    # ---------- 加项① 改稿
    def polish(self, instruction, target_hwnd=None):
        log("polish 进入 target=%s" % (target_hwnd,))
        brain = self._need_brain()
        target = int(target_hwnd or cw.foreground_hwnd() or 0)
        if not target:
            return {"ok": False, "note": "没有目标窗口"}
        if SANDBOX:
            original, edit = _selection_via_messages(target)
        else:
            original = _clipboard_sentinel_grab()
            edit = None
        log("polish 取选区 %d 字 edit=%s" % (len(original or ""), edit))
        if not original:
            return {"ok": False, "note": "没读到选中的文字"}
        self._cancel.clear()
        new_text = brain.polish_text(instruction=instruction, original=original,
                                     memory=self.memory)
        if self._cancel.is_set():
            return {"ok": False, "cancelled": True, "note": "任务已取消，改稿作废"}
        new_text = (new_text or "").strip()
        if not new_text:
            return {"ok": False, "note": "改稿结果为空，没动原文"}
        log("polish 改稿完成 %d 字，开始覆盖" % len(new_text))
        if SANDBOX:
            # 全选后 EM_REPLACESEL 覆盖（写到刚取到选区的那个控件）
            import ctypes.wintypes as wt
            ctypes.windll.user32.SendMessageW(wt.HWND(edit), 0x00B1, 0, -1)  # EM_SETSEL all
            _sandbox_insert(edit, new_text)
            r = {"ok": True, "note": "沙箱 EM_REPLACESEL 覆盖控件 %s" % edit}
        else:
            if cw.foreground_hwnd() != target:
                cw.set_foreground(target)
                time.sleep(0.15)
            # 不再先 Ctrl+A 全选（阿米代码审查 2026-12-22）：取选区后选区
            # 还在，paste_text 的 Ctrl+V 本就会覆盖当前选区；多打一记
            # Ctrl+A 反而在选区已失效时把全文换掉，风险不对等。
            ok, note = cw.paste_text(new_text, target)
            r = {"ok": ok, "note": note}
        r.update({"original": original, "polished": new_text})
        return r

    # ---------- 加项② 随口记待办（支持北京时间一次性提醒 ＋ 周期循环提醒 ＋ 睡觉免打扰时段 ＋ 本地零失败兜底）
    @staticmethod
    def _fallback_parse_reminder(text):
        import re as _re
        from datetime import timedelta as _td
        t = (text or "").strip()
        now = datetime.now()
        # 1) 周期循环：如「每隔1小时提醒我喝水，晚上11点到早上8点不提醒」
        m_rep = _re.search(r"每(?:隔)?\s*(\d+|半|一|两|二|三)?\s*(小时|分钟|分|天).{0,4}提醒(?:我)?(.+)", t)
        if m_rep:
            num_raw = m_rep.group(1) or "1"
            num_map = {"半": 0.5, "一": 1, "两": 2, "二": 2, "三": 3}
            val = num_map.get(num_raw, float(num_raw) if num_raw.isdigit() else 1.0)
            unit = m_rep.group(2)
            rep_m = int(round(val * 60)) if unit == "小时" else (int(round(val * 1440)) if unit == "天" else int(round(val)))
            rep_m = max(1, rep_m)
            rest = m_rep.group(3)
            content = _re.split(r"[，,。！!；;]|晚上|夜里|睡觉|免打扰|勿扰", rest)[0].strip() or "喝水"
            qs, qe = "", ""
            m_q = _re.search(r"(?:晚上|夜里)?\s*(\d{1,2})\s*点.{0,4}(?:到|至|-)\s*(?:早上|次日|第二天)?\s*(\d{1,2})\s*点", t)
            if m_q:
                h1, h2 = int(m_q.group(1)), int(m_q.group(2))
                if h1 < 12 and ("晚上" in t or "夜里" in t):
                    h1 += 12
                qs, qe = "%02d:00" % (h1 % 24), "%02d:00" % (h2 % 24)
            elif _re.search(r"睡觉|免打扰|勿扰", t):
                qs, qe = "23:00", "08:00"
            when_dt = now + _td(minutes=rep_m)
            return {
                "content": content,
                "when_iso": when_dt.strftime("%Y-%m-%dT%H:%M"),
                "repeat_minutes": rep_m,
                "quiet_start": qs,
                "quiet_end": qe,
            }
        # 2) 相对时间：如「10秒后提醒我喝水」「5分钟后提醒我关火」
        m_rel = _re.search(r"(\d+)\s*(秒|秒钟|分钟|分|小时)后.{0,4}提醒(?:我)?(.+)", t)
        if m_rel:
            n = int(m_rel.group(1))
            u = m_rel.group(2)
            content = m_rel.group(3).strip(" 。！!？?") or "待办提醒"
            if "秒" in u:
                dt = now + _td(seconds=n)
                return {"content": content, "when_iso": dt.strftime("%Y-%m-%dT%H:%M:%S"), "repeat_minutes": 0}
            mins = n * 60 if "小时" in u else n
            dt = now + _td(minutes=mins)
            return {"content": content, "when_iso": dt.strftime("%Y-%m-%dT%H:%M"), "repeat_minutes": 0}
        return None

    def todo(self, text):
        brain = self._need_brain()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S（%A）")
        data = None
        try:
            data = brain.extract_reminder(text=text, now_str=now_str)
        except Exception as e:
            log("todo extract_reminder 异常，启用本地解析兜底: %r" % (e,))
        if not data:
            data = self._fallback_parse_reminder(text)
        if not data:
            return {"ok": False, "note": "没听出明确的时间哦～按 F9 直接说「10秒后提醒我喝水」或「每隔1小时提醒我喝水，晚上11点到早上8点别打扰」就行！"}
        if data.get("need_time"):
            self._pending_reminder = {"base": text, "content": data.get("content") or "", "ts": time.time()}
            return {
                "ok": False,
                "need_time": True,
                "note": "好呀，记着要提醒你「%s」～你想几点或每隔多久提醒一次？（按 F9 直接回答，比如「每隔1小时，晚上11点到早上8点不提醒」）" % (data.get("content") or "这件事"),
            }
        from app import reminders
        rep = int(data.get("repeat_minutes") or 0)
        qs = str(data.get("quiet_start") or "").strip()
        qe = str(data.get("quiet_end") or "").strip()
        item = reminders.create_reminder(
            data["content"], data["when_iso"],
            repeat_minutes=rep, quiet_start=qs, quiet_end=qe,
        )
        self._pending_reminder = None
        when_disp = str(item.get("when") or "").replace("T", " ")
        extra = []
        if rep > 0:
            if rep == 1440:
                extra.append("每天循环")
            elif rep % 60 == 0:
                extra.append("每 %d 小时循环" % (rep // 60))
            else:
                extra.append("每 %d 分钟循环" % rep)
        if item.get("quiet_start") and item.get("quiet_end"):
            extra.append("%s–%s 睡觉勿扰" % (item["quiet_start"], item["quiet_end"]))
        tail = ("｜" + "｜".join(extra)) if extra else ""
        note = "已按本机北京时间定好提醒：%s（下次：%s%s）" % (item.get("content", ""), when_disp, tail)
        log("todo 创建成功: %s" % note)
        return {"ok": True, "reminder": item, "note": note}

    # ---------- 加项③ 选中朗读
    def read_aloud(self, target_hwnd=None):
        target = int(target_hwnd or cw.foreground_hwnd() or 0)
        if not target:
            return {"ok": False, "note": "没有目标窗口"}
        if SANDBOX:
            text, _edit = _selection_via_messages(target)
        else:
            text = _clipboard_sentinel_grab()
        if not text:
            return {"ok": False, "note": "没读到选中的文字"}
        was_on = self.speak_on
        self.speak_on = True  # 朗读是她明确要出声的动作，不受静音开关拦截
        try:
            r = self.say(text)
        finally:
            self.speak_on = was_on
        r.update({"ok": r.get("ok", False), "chars": len(text), "text": text})
        return r

    # ---------- 二期② 看屏讲解（看不懂的界面/英文弹窗，讲人话）
    def explain(self, topic=""):
        topic = (topic or "").strip()
        if topic:
            q = ("用大白话给我讲讲「%s」是什么意思，别用术语，"
                 "告诉我该怎么办。" % topic)
        else:
            q = ("用大白话讲讲屏幕上现在显示的这个界面或弹窗是什么意思，"
                 "别用术语，告诉我该怎么办。")
        r = self.ask(q)
        r["route"] = "explain"
        return r

    # ---------- 二期① 使唤做事：打开应用 / 快捷方式 / 找文件打开
    def _open_target(self, query):
        """打开应用、开始菜单/桌面快捷方式或文件（方案 A 升级）：
        委托 app.computer_use.open_app_or_file 统一处理，支持中英文应用名、
        全机快捷方式索引与常用目录文件检索，脚本/安装包仍禁止直接运行。"""
        r = computer_use.open_app_or_file(query, find_file_fn=_find_file)
        if r.get("ok"):
            log("open_target 成功 %r -> %r" % (query, r.get("opened")))
        else:
            log("open_target 未成 %r -> %r" % (query, r.get("note")))
        return r

    def do_open(self, query):
        r = self._open_target(query)
        if r.get("ok"):
            self.push_bubble(r.get("note") or "打开了")
            self.push_activity("idle")
        else:
            self.push_bubble(r.get("note") or "没打开成")
            self.push_activity("idle")
        r["route"] = "open"
        return r

    # ---------- 二期⑤ 图里取字（提取后进剪贴板＋气泡提示，阿米口径）
    def ocr_screen(self, target_hwnd=None):
        brain = self._need_brain()
        caps, prov = self._brain_caps(brain)
        if not caps.get("vision"):
            msg = self._no_vision_msg("屏幕取字(OCR)", "screen OCR", prov)
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "ocr"}
        fn = getattr(brain, "extract_text", None)
        if fn is None:
            self.push_bubble("这个大脑还不会取字")
            self.push_activity("error")
            return {"ok": False, "note": "大脑不支持取字", "route": "ocr"}
        self.push_activity("thinking")
        png = self._grab_screen_png()
        text = fn(image_png=png)
        if not text:
            self.push_bubble("图里没认出文字")
            self.push_activity("idle")
            return {"ok": False, "note": "没认出文字", "route": "ocr"}
        self.last_written = text
        try:
            cw.set_clipboard_text(text)
        except Exception as e:
            log("ocr 正文进剪贴板失败: %r" % (e,))
        head = text.replace("\n", " ")[:40]
        self.push_bubble("字取出来了（%d 字），已经复制，去粘贴就行。开头是：%s"
                         % (len(text), head))
        self.push_activity("idle")
        return {"ok": True, "text": text, "chars": len(text), "route": "ocr"}

    # ---------- 二期③ 口述成文（支持直出 .docx 并用 WPS/Word 秒开，绝不盲贴落空）
    _EDITOR_PROCS = (
        "wps.exe", "winword.exe", "notepad.exe", "notepad++.exe",
        "typora.exe", "obsidian.exe", "code.exe", "wordpad.exe",
    )

    def compose(self, raw_text, target_hwnd=None):
        import re as _re
        brain = self._need_brain()
        raw_text = (raw_text or "").strip()
        if not raw_text:
            return {"ok": False, "note": "没听到要写的内容", "route": "compose"}
        # 若用户只说「帮我打开WPS写一篇文章」而未说明主题，先温柔追问主题，绝不让模型把「打不开软件/请给主题」写成 Word 文档！
        topic_probe = _re.sub(
            r"(?:请|麻烦|帮我|给我|我要|我想|你|去|用|在|打开|新建|一个|一份|一篇|一封|一下|wps|word|文档|记事本|写|起草|生成|文章|成稿|稿子|文字|的|了|吧|呀|啊|哦|，|。|！|？|\s)+",
            "",
            raw_text,
            flags=_re.I,
        )
        if len(topic_probe) < 2:
            msg = "好呀！你想让我写什么主题的文章呢？告诉我主题，我写好立刻排版并用 WPS 给你打开～"
            self._last_bubble_text = msg
            self.push_bubble(msg)
            self.push_activity("idle")
            if self.speak_on:
                try:
                    self.say(msg)
                except Exception:
                    pass
            return {"ok": True, "need_topic": True, "note": msg, "route": "compose"}
        fn = getattr(brain, "compose_text", None)
        draft = None
        if fn is not None:
            self.push_activity("thinking")
            is_web = bool(_re.search(r"近[一二三两几1-9]|最近|今天|最新|新闻|大事件|热点", raw_text))
            self.push_bubble("正在联网查最新资讯并认真写稿，写好立刻帮你用 WPS 打开…" if is_web else "正在认真写文章，马上帮你打开文档…")
            try:
                draft = fn(raw_text=raw_text, memory=self.memory)
            except Exception as e:
                log("compose 调用失败: %r" % (e,))
        if not draft:
            msg = "文章暂时没生成出来，可能是网络抖动，再说一次试试～"
            self._last_bubble_text = msg
            self.push_bubble(msg)
            self.push_activity("error")
            return {"ok": False, "note": msg, "route": "compose"}

        draft = draft.strip()
        self.last_written = draft
        self.last_answer = draft
        # 无论是否贴进外部文档，都写入最近对话记录，确保在「记忆 → 最近记录」里永远找得到
        self._record_chat_turn(raw_text, draft)

        want_new_doc = bool(_re.search(r"打开|新建|wps|word|文档|记事本", raw_text, _re.I))
        want_txt = bool(_re.search(r"记事本|txt|纯文本", raw_text, _re.I))
        want_official = bool(_re.search(r"公文|通知|请示|报告|通报|函|纪要|批复|意见|方案|红头", raw_text))
        target = int(target_hwnd or self.last_target_hwnd or cw.foreground_hwnd() or 0)
        target_proc = (cw.window_process_name(target) or "").lower() if target else ""
        in_editor = target_proc in self._EDITOR_PROCS

        # 只要用户说了「打开WPS/新建文档」，或当前焦点并非真实文字编辑器，
        # 一律生成真实 .docx/.txt 文件并直接用 WPS/记事本打开（绝不向浏览器盲发 Ctrl+V 导致文章消失！）
        if want_new_doc or want_official or not in_editor or SANDBOX:
            try:
                if want_txt:
                    saved_path = docx_writer.write_txt(draft)
                elif want_official and hasattr(docx_writer, "write_official_docx"):
                    saved_path = docx_writer.write_official_docx(draft)
                else:
                    saved_path = docx_writer.write_docx(draft)
            except Exception as e:
                log("compose 生成文档文件失败: %r" % (e,))
                saved_path = ""
            try:
                cw.set_clipboard_text(draft)
            except Exception:
                pass
            opened = False
            if saved_path and not SANDBOX:
                try:
                    os.startfile(saved_path)
                    opened = True
                    log("compose 已生成并直接打开文档: %s" % saved_path)
                    # 后台轻拉一次 WPS/Word/记事本窗口到前台，避免 WPS 原先最小化时新文档躲在后台看不到
                    _stem_hint = os.path.splitext(os.path.basename(saved_path))[0].lower()
                    def _bring_doc_front():
                        try:
                            import ctypes.wintypes as _wtt
                            u32 = ctypes.windll.user32
                            WNDENUM = ctypes.WINFUNCTYPE(ctypes.c_bool, _wtt.HWND, _wtt.LPARAM)
                            for _ in range(10):
                                time.sleep(0.35)
                                hit = [0]
                                def _cb(h, _lp):
                                    if not u32.IsWindowVisible(h):
                                        return True
                                    t_low = (_window_title(h) or "").lower()
                                    p_low = (cw.window_process_name(h) or "").lower()
                                    if (_stem_hint and _stem_hint in t_low) or p_low in ("wps.exe", "winword.exe", "notepad.exe"):
                                        hit[0] = int(h)
                                        return False
                                    return True
                                u32.EnumWindows(WNDENUM(_cb), 0)
                                if hit[0]:
                                    if u32.IsIconic(_wtt.HWND(hit[0])):
                                        u32.ShowWindow(_wtt.HWND(hit[0]), 9)  # SW_RESTORE
                                    cw.set_foreground(hit[0])
                                    break
                        except Exception:
                            pass
                    threading.Thread(target=_bring_doc_front, daemon=True).start()
                except Exception as e:
                    log("compose os.startfile 打开失败: %r" % (e,))
            fname = os.path.basename(saved_path) if saved_path else ""
            if opened:
                self._last_bubble_text = (
                    "文章写好啦（%d 字），已直接打开文档《%s》并同步记在「记忆 → 最近记录」里！"
                    % (len(draft), fname)
                )
            elif saved_path:
                self._last_bubble_text = (
                    "文章写好啦（%d 字），已保存到「文档\\POYO_Drafts\\%s」并复制好正文，随时可粘贴！"
                    % (len(draft), fname)
                )
            else:
                self._last_bubble_text = "文章写好啦（%d 字），已复制正文并记在「记忆 → 最近记录」里！" % len(draft)
            self.push_bubble(self._last_bubble_text)
            self.push_activity("idle")
            if self.speak_on:
                try:
                    self.say("文章写好啦，已经帮你直接打开文档并存进最近记录里啦！")
                except Exception:
                    pass
            return {
                "ok": True, "text": draft, "chars": len(draft),
                "delivered": opened, "file": saved_path, "route": "compose",
            }

        # 当前焦点本身就在 WPS/Word/记事本等真实文档编辑器中：先备份落盘，再贴入当前文档
        saved_path = ""
        try:
            saved_path = docx_writer.write_docx(draft)
        except Exception:
            pass
        r = self._deliver(draft, target)
        if r.get("ok"):
            self._last_bubble_text = "成稿写好了（%d 字），已经放进当前文档并同步存档" % len(draft)
            self.push_bubble(self._last_bubble_text)
        else:
            try:
                cw.set_clipboard_text(draft)
            except Exception:
                pass
            self._last_bubble_text = "成稿写好了（%d 字），已复制并存入「最近记录」，点文档粘贴就行" % len(draft)
            self.push_bubble(self._last_bubble_text)
        self.push_activity("idle")
        return {"ok": True, "text": draft, "chars": len(draft),
                "delivered": bool(r.get("ok")), "file": saved_path, "route": "compose"}

    def _capture_foreground_doc_text(self):
        """优先无损读取当前前台 WPS / Word / 记事本打开的真实文档正文（先备份剪贴板，
        优先取选区 Ctrl+C，若未选中则 Ctrl+A + Ctrl+C 全文抓取，最后立刻恢复原剪贴板）。
        返回 (text, title_hint)。非文档编辑器窗口或沙箱模式返回 ('', '')。"""
        if SANDBOX:
            return "", ""
        import re as _re
        import ctypes.wintypes as _wtt
        doc_procs = ("wps.exe", "winword.exe", "notepad.exe", "wordpad.exe", "typora.exe")
        u32 = ctypes.windll.user32

        def _is_doc_win(h):
            if not h or not _is_window(h):
                return False
            p = (cw.window_process_name(h) or "").lower()
            t = (_window_title(h) or "").lower()
            if p in doc_procs:
                return True
            if _re.search(r"\.(?:docx?|wps|rtf|txt|md)\b", t):
                return True
            return False

        target_h = 0
        for cand in (cw.foreground_hwnd(), self.last_target_hwnd):
            if cand and _is_doc_win(cand):
                target_h = int(cand)
                break
        if not target_h:
            # 枚举最靠前的可见 WPS/Word 窗口（当用户点击 POYO 气泡/语音时前台可能是 POYO）
            found = [0]
            WNDENUM = ctypes.WINFUNCTYPE(ctypes.c_bool, _wtt.HWND, _wtt.LPARAM)

            def _cb(h, _lp):
                if not u32.IsWindowVisible(h) or u32.IsIconic(h):
                    return True
                if _is_doc_win(h):
                    found[0] = int(h)
                    return False
                return True

            try:
                u32.EnumWindows(WNDENUM(_cb), 0)
            except Exception:
                pass
            target_h = found[0]
        if not target_h:
            return "", ""

        raw_title = _window_title(target_h) or ""
        clean_title = _re.sub(
            r"\s*[-—–]\s*(?:WPS\s*Office|WPS\s*文字|Microsoft\s*Word|Word|记事本|Notepad|Typora).*$",
            "", raw_title, flags=_re.I,
        ).strip()
        clean_title = _re.sub(r"\.(?:docx?|wps|rtf|txt|md)$", "", clean_title, flags=_re.I).strip()
        clean_title = _re.sub(r"^\d{8}_\d{6}_", "", clean_title).replace("_公文标准", "").strip()
        if clean_title in ("新建文档", "文档1", "Document1", "未命名", "POYO成稿", "POYO文稿"):
            clean_title = ""

        old_clip = None
        try:
            old_clip = cw.get_clipboard_text()
        except Exception:
            old_clip = None

        sentinel = "__POYO_DOC_CAP_%d__" % int(time.time() * 1000)
        captured = ""
        try:
            cw.set_foreground(target_h)
            time.sleep(0.12)
            cw.set_clipboard_text(sentinel)
            computer_use.send_hotkey("ctrl+c")
            time.sleep(0.18)
            got = cw.get_clipboard_text() or ""
            if got != sentinel and len(got.strip()) >= 12:
                captured = got.strip()
            else:
                cw.set_clipboard_text(sentinel)
                computer_use.send_hotkey("ctrl+a")
                time.sleep(0.10)
                computer_use.send_hotkey("ctrl+c")
                time.sleep(0.22)
                got2 = cw.get_clipboard_text() or ""
                if got2 != sentinel and len(got2.strip()) >= 6:
                    captured = got2.strip()
                # 取消全选高亮，避免用户文档一直蓝底选中
                try:
                    computer_use.send_hotkey("right")
                except Exception:
                    pass
        except Exception as e:
            log("reformat_official 读取前台文档异常: %r" % (e,))
        finally:
            if old_clip is not None:
                try:
                    cw.set_clipboard_text(old_clip)
                except Exception:
                    pass
        if captured:
            log("reformat_official 成功抓取当前前台文档 chars=%d title=%r hwnd=%s" % (len(captured), clean_title, target_h))
        return captured, clean_title

    def reformat_official(self, raw_text=""):
        """0.3 秒一键公文排版（GB/T 9704 全国统一标准）：
        优先级：① 若用户口令明确指名某篇草稿，先匹配对应草稿；② 否则优先无损抓取当前前台 WPS/Word
        正在打开的真实文档正文（彻底解决总误改上一篇旧草稿的 BUG！）；③ 抓不到时尝试看屏 OCR；
        ④ 最后才兜底 POYO_Drafts 最新草稿或 last_written。"""
        import re as _re
        q = (raw_text or "").strip()
        src_text = ""
        src_title = ""
        src_from = ""
        draft_dir = docx_writer.drafts_dir()

        # 0. 检查用户是否明确点了某篇历史草稿名（如「把某篇草稿改成公文格式」）
        docx_files = []
        try:
            if os.path.isdir(draft_dir):
                docx_files = [
                    os.path.join(draft_dir, fn)
                    for fn in os.listdir(draft_dir)
                    if fn.lower().endswith(".docx") and not fn.startswith("~$")
                ]
                docx_files.sort(key=lambda p: os.path.getmtime(p), reverse=True)
                for fp in docx_files[:20]:
                    stem = os.path.splitext(os.path.basename(fp))[0]
                    clean_stem = _re.sub(r"^\d{8}_\d{6}_", "", stem).replace("_公文标准", "").strip()
                    if clean_stem and clean_stem not in ("POYO成稿", "POYO文稿") and clean_stem in q:
                        extracted = file_ingest._extract_docx(fp).strip()
                        if extracted:
                            src_text = extracted
                            src_title = clean_stem
                            src_from = "named_draft"
                            break
        except Exception as e:
            log("reformat_official 检索指定草稿失败: %r" % (e,))

        # 1. 首选：无损抓取当前前台 WPS / Word / 记事本正在打开的文档正文！
        if not src_text:
            fg_txt, fg_title = self._capture_foreground_doc_text()
            if fg_txt:
                src_text = fg_txt
                src_title = fg_title
                src_from = "foreground_doc"

        # 2. 次选：如果前台有可见正文但无法剪贴板复制（例如只读预览/网页文章），用看屏 OCR 提取
        if not src_text and not SANDBOX:
            try:
                brain = self.brain
                ocr_fn = getattr(brain, "extract_text", None) if brain is not None else None
                if ocr_fn is not None:
                    self.push_bubble("正在读取当前屏幕文档内容并套用公文国标…")
                    jpg = self._grab_screen_jpeg()
                    ocr_txt = (ocr_fn(image_png=jpg) or "").strip()
                    if len(ocr_txt) >= 30:
                        src_text = ocr_txt
                        src_from = "screen_ocr"
                        log("reformat_official 屏幕 OCR 读取成功 chars=%d" % len(src_text))
            except Exception as e:
                log("reformat_official 屏幕 OCR 回退失败: %r" % (e,))

        # 3. 最后兜底：POYO_Drafts 最新草稿或 last_written
        if not src_text and (self.last_written or "").strip():
            src_text = self.last_written.strip()
            src_from = "last_written"
        if not src_text and docx_files:
            try:
                fp0 = docx_files[0]
                s0 = _re.sub(r"^\d{8}_\d{6}_", "", os.path.splitext(os.path.basename(fp0))[0]).replace("_公文标准", "").strip()
                extracted = file_ingest._extract_docx(fp0).strip()
                if extracted:
                    src_text = extracted
                    src_title = s0 if s0 not in ("POYO成稿", "POYO文稿") else ""
                    src_from = "latest_draft"
            except Exception:
                pass
        log("reformat_official 选定来源=%s chars=%d title=%r" % (src_from or "none", len(src_text), src_title))

        if not src_text:
            msg = "没找到要改公文格式的文档哦～你可以先把文字发给我，或把 Word 文档拖到悬浮球上再说「改成公文格式」！"
            self._last_bubble_text = msg
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "reformat_official"}

        try:
            saved_path = docx_writer.write_official_docx(src_text, title=src_title)
        except Exception as e:
            log("reformat_official 生成公文文档失败: %r" % (e,))
            msg = "公文排版生成没成功，再试一次看看"
            self.push_bubble(msg)
            self.push_activity("error")
            return {"ok": False, "note": msg, "route": "reformat_official"}

        opened = False
        if saved_path and not SANDBOX:
            try:
                os.startfile(saved_path)
                opened = True
                log("reformat_official 秒速生成并打开公文文档: %s" % saved_path)
                _stem_hint = os.path.splitext(os.path.basename(saved_path))[0].lower()
                def _bring_gov_front():
                    try:
                        import ctypes.wintypes as _wtt
                        u32 = ctypes.windll.user32
                        WNDENUM = ctypes.WINFUNCTYPE(ctypes.c_bool, _wtt.HWND, _wtt.LPARAM)
                        for _ in range(10):
                            time.sleep(0.35)
                            hit = [0]
                            def _cb(h, _lp):
                                if not u32.IsWindowVisible(h):
                                    return True
                                t_low = (_window_title(h) or "").lower()
                                p_low = (cw.window_process_name(h) or "").lower()
                                if (_stem_hint and _stem_hint in t_low) or p_low in ("wps.exe", "winword.exe"):
                                    hit[0] = int(h)
                                    return False
                                return True
                            u32.EnumWindows(WNDENUM(_cb), 0)
                            if hit[0]:
                                if u32.IsIconic(_wtt.HWND(hit[0])):
                                    u32.ShowWindow(_wtt.HWND(hit[0]), 9)
                                cw.set_foreground(hit[0])
                                break
                    except Exception:
                        pass
                threading.Thread(target=_bring_gov_front, daemon=True).start()
            except Exception as e:
                log("reformat_official os.startfile 失败: %r" % (e,))

        fname = os.path.basename(saved_path)
        self._last_bubble_text = (
            "已按党政机关公文国标（方正小标宋二号标题 / 仿宋_GB2312 三号正文 / 28磅行距 / 标准页边距与页码）秒速重排并打开《%s》！"
            % fname
        )
        self.push_bubble(self._last_bubble_text)
        self.push_activity("idle")
        if self.speak_on:
            try:
                self.say("已经按公文国标秒速排好版并帮你用 WPS 打开啦！")
            except Exception:
                pass
        return {"ok": True, "file": saved_path, "delivered": opened, "route": "reformat_official"}

    # ---------- 方案 A：多步桌面操控执行循环（12 步上限 + 完整动作集 + 画面差分纠错
    # + 点击粉圈提示 + 高风险「确认继续」续跑 + 《鸣潮》/MuMu 禁区铁闸）
    def _task_screen_sig(self):
        """抓轻量 64x36 灰度指纹并屏蔽 POYO 自身窗区，用于判断一步操作后
        目标画面是否真的发生了变化（防止原地空点死循环）。"""
        try:
            img = self._grab_watch_image()
            rects = watch_mode.find_poyo_window_rects()
            return watch_mode.compute_signature(img, mask_rects=rects)
        except Exception:
            return None, None

    def _run_task_step_and_verify(self, plan, history, stuck_state):
        """执行单步动作，并在操作前后做画面差分校验，记录防重复空点反馈。"""
        action = plan.get("action")
        ui_actions = ("click", "double_click", "right_click", "click_and_type",
                      "type_text", "hotkey", "scroll", "drag")
        sig_before, mask_before = (None, None)
        if action in ui_actions:
            sig_before, mask_before = self._task_screen_sig()

        r = self._execute_safe_action(plan)
        note = r.get("note") or ("ok" if r.get("ok") else "失败")

        changed = True
        if r.get("ok") and action in ui_actions and sig_before is not None:
            # 给目标软件留一点渲染/切换时间再采后帧
            wait_s = 0.55 if action != "scroll" else 0.35
            for _ in range(int(wait_s / 0.1)):
                if self._cancel.is_set():
                    break
                time.sleep(0.1)
            sig_after, mask_after = self._task_screen_sig()
            if sig_after is not None:
                mad, ratio = watch_mode.diff_signatures(
                    sig_before, sig_after, mask_before, mask_after)
                if mad < 1.2 and ratio < 0.01:
                    changed = False
                    note += "（画面几乎无变化，可能未点中目标或需改双击/滚轮/换入口）"

        # 连续无变化动作检测（借鉴 UI-TARS 视觉自检闭环：防点偏/被挡死循环）
        if action in ui_actions and not changed:
            stuck_state["noop_streak"] = int(stuck_state.get("noop_streak") or 0) + 1
        elif changed:
            stuck_state["noop_streak"] = 0

        # 连续同坐标无变化点击告警
        if action in ("click", "double_click", "right_click") and not changed:
            cx, cy = plan.get("x"), plan.get("y")
            lx, ly, cnt = stuck_state.get("x"), stuck_state.get("y"), stuck_state.get("cnt", 0)
            if cx is not None and cy is not None and lx is not None and ly is not None \
                    and abs(cx - lx) <= 25 and abs(cy - ly) <= 25:
                cnt += 1
            else:
                cnt = 1
            stuck_state["x"], stuck_state["y"], stuck_state["cnt"] = cx, cy, cnt
            if cnt >= 2:
                note += "【警告：同一位置已连续两次点击无变化，禁止再点原坐标，建议改用回车/Tab/快捷键或滚轮！】"
        elif changed:
            stuck_state["cnt"] = 0

        history.append({
            "action": action,
            "x": plan.get("x"),
            "y": plan.get("y"),
            "arg": plan.get("arg"),
            "result": note,
        })
        return r

    def confirm_desktop_task(self):
        """确认执行挂起的高风险步骤并自动续跑后续步骤。"""
        if not self._has_pending_task():
            self.push_bubble("现在没有待确认的操作哦")
            self.push_activity("idle")
            return {"ok": False, "note": "没有待确认任务", "route": "task_confirm"}
        pending = self._pending_task
        self._pending_task = None
        return self.run_desktop_task(
            pending["goal"],
            max_steps=pending.get("max_steps", 12),
            _resume=pending,
        )

    def cancel_desktop_task(self):
        """取消挂起的高风险步骤。"""
        was = self._has_pending_task()
        self._pending_task = None
        msg = "好嘞，高风险操作已取消，没动它" if was else "现在没有待确认的操作"
        self._last_bubble_text = msg
        self.push_bubble(msg)
        self.push_activity("idle")
        return {"ok": True, "cancelled": True, "was_pending": was, "route": "task_cancel"}

    def _start_task_guard(self):
        """电脑操控专属安全急停卫士（用户 2026-12-25 亲定口径：仅按 Esc 或点「立刻停止操控」才停，
        移动鼠标不再误触发急停）：25ms 轮询系统物理 Esc 键，无论焦点在哪个窗口按一下立刻停手。"""
        stop_ev = threading.Event()
        self._task_guard_stop = stop_ev
        self._cancel_reason = ""
        self._task_last_cursor = None

        def _guard():
            u = ctypes.windll.user32
            VK_ESCAPE = 0x1B
            u.GetAsyncKeyState(VK_ESCAPE)
            while not stop_ev.is_set() and not self._cancel.is_set():
                try:
                    if not SANDBOX and (u.GetAsyncKeyState(VK_ESCAPE) & 0x8000):
                        self._cancel_reason = "esc"
                        self._cancel.set()
                        log("desktop_task 全局物理 Esc 急停触发")
                        break
                except Exception:
                    pass
                stop_ev.wait(0.025)

        threading.Thread(target=_guard, daemon=True).start()
        return stop_ev

    def _stop_task_guard(self, stop_ev):
        if stop_ev is not None:
            stop_ev.set()
        self._task_guard_stop = None
        self._task_last_cursor = None

    def _task_cancel_msg(self):
        return "已按 Esc 立刻停止操控"

    def run_desktop_task(self, goal, max_steps=12, _resume=None):
        """截屏→大脑规划单步→气泡播报→粉圈落点提示→执行→画面差分复核，默认最多 12 步。
        安全闸：25ms 全局物理 Esc 急停＋动鼠标抢回急停＋动手前 1.5s 听写预告；
        每步执行前查前台进程，命中禁区（MuMu/鸣潮）立刻停手；高风险暂停等「确认继续」。"""
        self._active_memory(goal)
        brain = self._need_brain()
        caps, prov = self._brain_caps(brain)
        if not caps.get("vision"):
            msg = self._no_vision_msg("视觉电脑操控", "visual computer use", prov)
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "computer_use"}
        plan_fn = getattr(brain, "plan_action", None)
        goal = (goal or "").strip()
        if plan_fn is None:
            self.push_bubble("这个大脑还不会动手做事")
            self.push_activity("error")
            return {"ok": False, "note": "大脑不支持规划", "route": "computer_use"}
        if not goal:
            return {"ok": False, "note": "没说要办什么", "route": "computer_use"}
        # 单轨防撞锁：新任务开始先中止旧操控线程，等待旧线程彻底释放锁再上场，彻底杜绝双线程打架乱粘贴！
        self._task_gen += 1
        my_gen = self._task_gen
        if self._task_running:
            self._cancel.set()
            log("desktop_task 新任务(gen=%d)中止上一条运行中的操控" % my_gen)
        with self._task_lock:
            if my_gen != self._task_gen:
                return {"ok": False, "cancelled": True, "steps": 0, "route": "computer_use"}
            return self._run_desktop_task_locked(plan_fn, goal, max_steps, _resume, my_gen)

    def _run_desktop_task_locked(self, plan_fn, goal, max_steps, _resume, my_gen):
        import re as _re
        self._cancel.clear()
        self._cancel_reason = ""
        self._task_running = True
        self.push_activity("thinking")
        self.push_task_active(True, goal[:28])
        self.push_task_progress({"active": True, "step": 0, "max_steps": max_steps, "say": "准备开始…", "goal": goal[:28]})
        guard_ev = self._start_task_guard()
        stuck_state = {"x": None, "y": None, "cnt": 0}
        seen_urls = {}
        pasted_norms = set()
        sent_once = False
        lazy_rejected = False
        chat_ctx_snapshot = self._build_chat_context()
        last_ans_snapshot = (self.last_answer or "").strip()

        try:
            # 动手前 1.2 秒听写预告（给用户一眼核对，按 Esc 或点停止按钮可随时拦停）
            if not _resume and not SANDBOX:
                self.push_bubble("准备动手：%s…（按 Esc 或点停止按钮可随时取消）" % goal[:36])
                for _ in range(24):
                    if self._cancel.is_set() or my_gen != self._task_gen:
                        msg = self._task_cancel_msg()
                        self._last_bubble_text = msg
                        self.push_bubble(msg)
                        self.push_activity("idle")
                        return {"ok": False, "cancelled": True, "steps": 0, "route": "computer_use"}
                    time.sleep(0.05)

            if _resume:
                history = list(_resume.get("history") or [])
                start_step = int(_resume.get("step") or 1)
                confirmed_plan = _resume.get("plan")
                log("desktop_task 确认续跑 goal=%r step=%d plan=%r"
                    % (goal, start_step, confirmed_plan))
                if confirmed_plan and confirmed_plan.get("action") not in ("done", "give_up"):
                    fg = cw.foreground_hwnd()
                    blocked, why = is_input_blocked(fg) if fg else (False, "")
                    if blocked:
                        self._last_bubble_text = "前面是不能碰的窗口，我先停手"
                        self.push_bubble(self._last_bubble_text)
                        self.push_activity("idle")
                        return {"ok": False, "blocked": True, "blocked_by": why,
                                "steps": start_step - 1, "route": "computer_use"}
                    say0 = (confirmed_plan.get("say") or "").strip()
                    if say0:
                        self.push_bubble("已确认，执行：" + say0)
                    r0 = self._run_task_step_and_verify(confirmed_plan, history, stuck_state)
                    self._task_last_cursor = computer_use.get_cursor_pos()
                    log("desktop_task confirmed step%d exec -> %r" % (start_step, r0))
                    start_step += 1
            else:
                self._pending_task = None
                history = []
                start_step = 1
                log("desktop_task 任务开始 gen=%d goal=%r max_steps=%d" % (my_gen, goal, max_steps))

            ui_mutating = ("click", "double_click", "right_click",
                           "click_and_type", "type_text", "hotkey",
                           "scroll", "drag")

            for step in range(start_step, max_steps + 1):
                if self._cancel.is_set() or my_gen != self._task_gen:
                    msg = self._task_cancel_msg()
                    self._last_bubble_text = msg
                    self.push_bubble(msg)
                    self.push_activity("idle")
                    return {"ok": False, "cancelled": True, "steps": step - 1,
                            "route": "computer_use"}
                fg = cw.foreground_hwnd()
                blocked, why = is_input_blocked(fg) if fg else (False, "")
                if blocked:
                    self._last_bubble_text = "前面是不能碰的窗口，我先停手"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "blocked": True, "blocked_by": why,
                            "steps": step - 1, "route": "computer_use"}
                png = self._grab_screen_jpeg()
                uia_txt = ""
                if not SANDBOX and fg and not self._should_skip_uia(fg):
                    try:
                        _u_items, uia_txt = uia_tree.sample_foreground_controls(hwnd=fg, timeout=1.2)
                    except Exception:
                        uia_txt = ""
                self.push_task_progress({
                    "active": True, "step": step, "max_steps": max_steps,
                    "say": "正在观察界面思考第 %d 步…" % step, "goal": goal[:28],
                })
                try:
                    plan = plan_fn(image_png=png, goal=goal, history=history,
                                   memory=self.memory, ui_controls=uia_txt,
                                   chat_context=chat_ctx_snapshot,
                                   last_answer=last_ans_snapshot)
                except TypeError:
                    try:
                        plan = plan_fn(image_png=png, goal=goal, history=history,
                                       memory=self.memory, ui_controls=uia_txt)
                    except TypeError:
                        plan = plan_fn(image_png=png, goal=goal, history=history,
                                       memory=self.memory)
                # 规划耗时 2~4 秒期间如触发急停或新任务抢占，立刻拦截，绝不执行过期步骤！
                if self._cancel.is_set() or my_gen != self._task_gen:
                    msg = self._task_cancel_msg()
                    self._last_bubble_text = msg
                    self.push_bubble(msg)
                    self.push_activity("idle")
                    return {"ok": False, "cancelled": True, "steps": step - 1,
                            "route": "computer_use"}
                if not plan:
                    self._last_bubble_text = "我没想出下一步，先停下了"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "steps": step - 1,
                            "note": "规划失败", "route": "computer_use"}
                say = (plan.get("say") or "").strip()
                action = plan.get("action")
                arg_s = str(plan.get("arg") or "").strip()
                log("desktop_task step%d plan=%r" % (step, plan))

                # 硬闸①：验证码/滑块绝对禁碰（严禁任何尝试拖动或点击验证码，立刻停手交用户！）
                if action != "give_up" and _re.search(r"滑块|验证码|人机验证|安全验证|拖动验证|captcha", say + " " + arg_s, flags=_re.I):
                    log("desktop_task 硬闸拦截验证码动作，立刻安全停手: %r" % (say,))
                    self._last_bubble_text = "页面弹出人机验证啦，请手动划一下验证哦～"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "captcha_blocked": True, "steps": step - 1, "route": "computer_use"}

                # 硬闸②：拦截第 1 步「零动作谎报完成」（输入框已有旧字时防犯懒直接 done）
                if action == "done" and len(history) == 0 and (not lazy_rejected) \
                        and _re.search(r"写|打[在进到入]|输入|补充|改|替换|删|重打|粘贴|搜|打开", goal):
                    lazy_rejected = True
                    log("desktop_task 拦截第1步零动作谎报 done，强制重规划真实写入")
                    history.append({
                        "action": "system_reject_done", "x": None, "y": None, "arg": "",
                        "result": "系统拦截：你一步都还没执行！输入框里当前显示的是旧内容，严禁零动作直接返回 done。请立刻点击目标输入框（如需替换先 ctrl+a）并真正写入最新内容！",
                    })
                    continue

                # 硬闸③：防止重复狂开同一个网址（如优酷搜索页反复重刷触发风控）
                if action == "open_url" and arg_s:
                    u_key = arg_s.lower().split("#")[0]
                    seen_urls[u_key] = seen_urls.get(u_key, 0) + 1
                    if seen_urls[u_key] >= 2:
                        log("desktop_task 拦截重复打开同一网址，避免触发站点风控: %r" % (arg_s,))
                        self._last_bubble_text = "网页已经打开了哦，为避免网站触发安全验证，我先停手不重复刷新啦～"
                        self.push_bubble(self._last_bubble_text)
                        self.push_activity("idle")
                        return {"ok": False, "url_loop_stopped": True, "steps": step - 1, "route": "computer_use"}

                # 硬闸③b：单任务幂等刹车（严禁重复粘贴同一段正文；已按发送/回车后绝不二次连点发送！）
                if action in ("type_text", "click_and_type") and arg_s:
                    _norm_txt = _re.sub(r"\s+", "", arg_s)
                    if len(_norm_txt) >= 6 and _norm_txt in pasted_norms:
                        log("desktop_task 幂等护栏拦截重复粘贴同段文字 len=%d -> 直接收尾" % len(arg_s))
                        self._last_bubble_text = "内容已经填进输入框啦，防重复粘贴已自动停手～"
                        self.push_bubble(self._last_bubble_text)
                        self.push_activity("idle")
                        return {"ok": True, "dedup_stopped": True, "steps": step - 1, "route": "computer_use"}
                if sent_once and (
                    action in ("type_text", "click_and_type")
                    or (action == "click" and _re.search(r"发送|提交|确认发送|回复|发出去|send|submit", say, flags=_re.I))
                    or (action == "hotkey" and "enter" in arg_s.lower())
                ):
                    log("desktop_task 幂等护栏拦截已发送后的二次发送/重贴 -> 直接收尾")
                    self._last_bubble_text = "已经帮你发送好了，防重复发送已自动停手～"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": True, "send_guard_stopped": True, "steps": step - 1, "route": "computer_use"}

                if action == "done":
                    self._last_bubble_text = say or "办好了"
                    trace_steps = []
                    for h in history:
                        hact = str(h.get("action") or "").strip()
                        if not hact or hact == "system_reject_done":
                            continue
                        harg = str(h.get("arg") or "").strip()
                        hdesc = hact + ((" " + harg[:28]) if harg else "")
                        trace_steps.append(hdesc)
                    self._record_chat_turn(goal, self._last_bubble_text, steps=trace_steps or None)
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": True, "steps": step, "route": "computer_use"}
                if plan.get("risk") == "high":
                    if action not in ("done", "give_up"):
                        self._pending_task = {
                            "goal": goal, "plan": plan, "history": list(history),
                            "step": step, "max_steps": max_steps, "ts": time.time(),
                        }
                        self._last_bubble_text = (
                            "这一步要你确认（%s）。继续请说「确认继续」，不想做说「取消」"
                            % (say or "涉及删除/发送/付款类动作")
                        )
                    else:
                        self._last_bubble_text = (
                            "这一步要你确认，我先停下了："
                            + (say or "涉及删除/发送/付款类动作")
                        )
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "need_confirm": True,
                            "can_resume": self._pending_task is not None,
                            "steps": step - 1, "route": "computer_use"}
                if action == "give_up":
                    self._last_bubble_text = say or "这一步我办不到，先停下了"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "need_confirm": False,
                            "steps": step - 1, "route": "computer_use"}

                # 硬闸④：微信防封号只读保护（仅拦截向微信窗口注入键鼠，完全保留看屏/翻译/草拟回复）
                if action in ui_mutating and not SANDBOX:
                    fg_now = cw.foreground_hwnd()
                    if is_wechat_window(fg_now):
                        log("desktop_task 命中微信防封只读保护，安全停手")
                        self._last_bubble_text = "已开启微信防封号只读保护，不自动在微信里点按或发消息哦～我可以继续看屏帮你读消息、翻译或写好回复让你复制粘贴！"
                        self.push_bubble(self._last_bubble_text)
                        self.push_activity("idle")
                        return {"ok": False, "wechat_readonly": True, "steps": step - 1,
                                "route": "computer_use"}

                if say:
                    self.push_task_progress({
                        "active": True, "step": step, "max_steps": max_steps,
                        "say": say, "goal": goal[:28],
                    })
                    self.push_bubble(say)
                if action in ui_mutating and not SANDBOX and computer_use.is_foreground_elevated():
                    self._last_bubble_text = (
                        "前面这个窗口是管理员权限运行的（比如游戏启动器），Windows 安全保护不允许我替你点，你亲手点一下就好啦～"
                    )
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "elevated_blocked": True, "steps": step - 1,
                            "route": "computer_use"}
                self._task_last_cursor = None
                r = self._run_task_step_and_verify(plan, history, stuck_state)
                self._task_last_cursor = computer_use.get_cursor_pos()
                log("desktop_task step%d exec -> %r" % (step, r))
                if r.get("ok"):
                    if action in ("type_text", "click_and_type") and arg_s:
                        _nt = _re.sub(r"\s+", "", arg_s)
                        if len(_nt) >= 6:
                            pasted_norms.add(_nt)
                    if (action in ("type_text", "click_and_type") and bool(plan.get("enter"))) \
                            or (action == "hotkey" and "enter" in arg_s.lower()) \
                            or (action == "click" and _re.search(r"发送|提交|确认发送|send|submit", say, flags=_re.I)):
                        sent_once = True
                if r.get("blocked"):
                    self._last_bubble_text = "前面是不能碰的窗口，我先停手"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "blocked": True, "steps": step,
                            "route": "computer_use"}
                if r.get("wechat_readonly"):
                    self._last_bubble_text = "已开启微信防封号只读保护，不自动在微信里点按或发消息哦～"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "wechat_readonly": True, "steps": step,
                            "route": "computer_use"}
                if int(stuck_state.get("noop_streak") or 0) >= 3:
                    self._last_bubble_text = "连试了 3 下界面都没动静，可能被弹窗或权限挡住了，我先停手把电脑还给你～"
                    self.push_bubble(self._last_bubble_text)
                    self.push_activity("idle")
                    return {"ok": False, "stuck": True, "steps": step,
                            "note": "连续3步画面无变化已安全停手", "route": "computer_use"}
                wait_after = 0.9 if action in ("open_app_or_file", "open_url") else (0.25 if action != "wait" else 0.0)
                for _ in range(int(wait_after / 0.05)):
                    if self._cancel.is_set() or my_gen != self._task_gen:
                        break
                    time.sleep(0.05)
            self._last_bubble_text = "步骤用完了，先停在这里"
            self.push_bubble(self._last_bubble_text)
            self.push_activity("idle")
            return {"ok": False, "steps": max_steps, "note": "步数用完",
                    "route": "computer_use"}
        finally:
            self._task_running = False
            self._stop_task_guard(guard_ev)
            self.push_task_active(False, "")
            self.push_task_progress({"active": False})

    def _execute_safe_action(self, plan):
        """执行规划器的一个安全动作（方案 A 全动作集）。坐标均为 0-1000 相对坐标，
        键鼠动作统一先过禁区双闸（《鸣潮》/MuMu）。"""
        action = plan.get("action")
        arg = (plan.get("arg") or "").strip()
        if action == "open_app_or_file":
            return self._open_target(arg)
        if action == "open_url":
            return computer_use.open_url(arg)
        if action == "wait":
            try:
                sec = max(0.5, min(5.0, float(arg or 1.5)))
            except Exception:
                sec = 1.5
            t_end = time.time() + sec
            while time.time() < t_end:
                if self._cancel.is_set():
                    return {"ok": False, "note": "等待已取消"}
                time.sleep(0.1)
            return {"ok": True, "note": "等待了 %.1f 秒" % sec}

        # 键鼠类动作统一先过禁区闸（进程名＋标题双保险）
        kb_mouse_actions = ("click", "double_click", "right_click",
                            "click_and_type", "type_text", "hotkey",
                            "scroll", "drag")
        if action in kb_mouse_actions:
            fg = cw.foreground_hwnd()
            blocked, why = is_input_blocked(fg) if fg else (False, "")
            if blocked:
                return {"ok": False, "blocked": True,
                        "note": "前台是禁区窗口（%s），停手" % why}
            if fg and is_wechat_window(fg):
                return {"ok": False, "wechat_readonly": True,
                        "note": "微信防封只读保护，禁止自动向微信注入键鼠"}

        show_hint = not SANDBOX
        if action in ("click", "double_click", "right_click", "click_and_type"):
            x, y = plan.get("x"), plan.get("y")
            if x is None or y is None:
                return {"ok": False, "note": "没给点击坐标"}
            px, py = computer_use.rel_to_px(x, y)
            if action == "click":
                return computer_use.click_at(px, py, show_hint=show_hint)
            if action == "double_click":
                return computer_use.double_click_at(px, py, show_hint=show_hint)
            if action == "right_click":
                return computer_use.right_click_at(px, py, show_hint=show_hint)
            return computer_use.click_and_type(
                px, py, arg, press_enter=bool(plan.get("enter")),
                show_hint=show_hint)

        if action == "drag":
            x, y, x2, y2 = plan.get("x"), plan.get("y"), plan.get("x2"), plan.get("y2")
            if None in (x, y, x2, y2):
                return {"ok": False, "note": "拖拽缺少起点或终点坐标"}
            px1, py1 = computer_use.rel_to_px(x, y)
            px2, py2 = computer_use.rel_to_px(x2, y2)
            return computer_use.drag_between(px1, py1, px2, py2, show_hint=show_hint)

        if action == "type_text":
            return computer_use.type_text_foreground(
                arg, press_enter=bool(plan.get("enter")))

        if action == "hotkey":
            return computer_use.send_hotkey(arg)

        if action == "scroll":
            try:
                amount = int(arg)
            except Exception:
                amount = -3
            px = py = None
            if plan.get("x") is not None and plan.get("y") is not None:
                px, py = computer_use.rel_to_px(plan.get("x"), plan.get("y"))
            return computer_use.scroll_at(amount, px, py)

        return {"ok": False, "note": "不认识的动作 %s" % action}

    # ---------- 涂鸦（用户 2026-12-22 拍板加回；2026-12-23 反重力改为双层无钩子方案：
    # 全屏透明蒙版随手画，与画圈指路同层；Esc 收起，右键清屏；颜色联动当前主题）
    @staticmethod
    def _doodle_color_from_theme(hex_col):
        h = str(hex_col or "#f2b8c6").strip().lstrip("#")
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        if len(h) != 6:
            return "#e26d8a"
        try:
            r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
        except Exception:
            return "#e26d8a"
        # 淡莫兰迪色稍微压深一点点，让透明屏幕上的画线与边框清晰可见
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        if lum > 175:
            r = max(0, int(r * 0.80))
            g = max(0, int(g * 0.80))
            b = max(0, int(b * 0.80))
        return "#%02x%02x%02x" % (r, g, b)

    def doodle(self):
        import subprocess
        caps, prov = self._brain_caps()
        if not caps.get("vision"):
            msg = self._no_vision_msg("涂鸦画圈提问", "doodle screen Q&A", prov)
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "doodle"}
        env = dict(os.environ)
        quit_file = os.path.join(ROOT, "logs", "doodle_quit.flag")
        try:
            if os.path.exists(quit_file):
                os.remove(quit_file)
        except Exception:
            pass
        env["BUDDY_DOODLE_QUIT_FILE"] = quit_file
        meta_file = os.path.join(ROOT, "logs", "doodle_meta.json")
        try:
            if os.path.exists(meta_file):
                os.remove(meta_file)
        except Exception:
            pass
        env["BUDDY_DOODLE_META_FILE"] = meta_file
        env["BUDDY_LANG"] = getattr(self, "lang", "zh-CN")
        theme_col = (((self.cfg.get("ui") or {}).get("theme") or {}).get("color") or "#f2b8c6")
        env["BUDDY_DOODLE_COLOR"] = self._doodle_color_from_theme(theme_col)
        if SANDBOX:
            env["BUDDY_DOODLE_PROBE_OUT"] = os.path.join(
                ROOT, "logs", "doodle_probe.json")
            env["BUDDY_DOODLE_LIFE"] = "45"
            # 测试态直画入口（阿米方案）：仅沙箱设置，正式运行不设，
            # 涂鸦进程据此开放命令文件通道（与真鼠标共用画线函数）
            env["BUDDY_DOODLE_CMD"] = os.path.join(
                ROOT, "logs", "doodle_cmd.json")
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        p = subprocess.Popen([sys.executable, os.path.join(HERE, "doodle.py")],
                             env=env, creationflags=cflags)
        self._doodle_proc = p
        self._doodle_quit_file = quit_file
        log("doodle 已拉起 pid=%s color=%s" % (p.pid, env["BUDDY_DOODLE_COLOR"]))
        self.push_bubble(self._tr(
            "涂鸦开了！底部可切换 6 种颜色 / 点撤回(Ctrl+Z) / 按 Tab 切回正常操作桌面，右键清屏，按 Esc 退出",
            "Doodle ON! Pick 6 colors / Undo (Ctrl+Z) / Tab for click-through, right-click to clear, Esc to exit.",
        ))
        self.push_activity("idle")
        return {"ok": True, "pid": p.pid, "route": "doodle"}

    def toggle_doodle(self, open_=None, silent=False):
        """涂鸦开关（阿米 2026-12-23 修复代码三）：胶囊按钮、全局
        快捷键 Ctrl+Shift+D、主路由口令三个入口共用这一处。
        open_=None 时按当前存活状态翻转；关 = 先写优雅退出信号，
        未在短时内退出的再按进程树 taskkill /T /F 清理（兼容 venv
        pythonw 启动器拉起子进程的结构，防止孤儿窗口残留）。"""
        proc = getattr(self, "_doodle_proc", None)
        alive = False
        if proc is not None:
            try:
                alive = proc.poll() is None
            except Exception:
                alive = False
        want = (not alive) if open_ is None else bool(open_)
        if want and not alive:
            r = self.doodle()
            return {"ok": True, "open": True, "pid": r.get("pid")}
        if not want and alive:
            try:
                qf = getattr(self, "_doodle_quit_file", "")
                if qf:
                    with open(qf, "w", encoding="utf-8") as f:
                        f.write("quit")
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
                if proc.poll() is None:
                    import subprocess
                    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        capture_output=True, creationflags=cflags, timeout=5)
            except Exception as e:
                log("doodle 关闭失败: %r" % (e,))
                return {"ok": False, "open": True, "note": "涂鸦没关掉"}
            self._doodle_proc = None
            log("doodle 已收起")
            if not silent:
                self.push_bubble(self._tr("涂鸦收起了", "Doodle closed."))
                self.push_activity("idle")
            return {"ok": True, "open": False}
        return {"ok": True, "open": alive}

    # ---------- 二期①：游戏全屏自动闭嘴（挂起全局热键与按住说话轮询）
    def set_game_quiet(self, active, reason=""):
        """切换游戏全屏闭嘴态：进入时通知 Electron 壳注销 F9/F10/Ctrl+Shift+D，
        暂停 Ctrl+Alt+空格轮询，若涂鸦开着则静默收起；退出游戏后自动恢复。
        全程不弹窗、不抢前台。"""
        want = bool(active)
        reason = str(reason or "")
        if want == self.game_quiet:
            return {"ok": True, "game_quiet": self.game_quiet, "app": self.game_quiet_app}
        self.game_quiet = want
        self.game_quiet_app = reason if want else ""
        if want:
            log("game_quiet 进入（前台全屏游戏：%s），自动挂起全局热键" % (reason or "未知"))
            try:
                self.toggle_doodle(False, silent=True)
            except Exception:
                pass
        else:
            log("game_quiet 退出，自动恢复全局热键")
        try:
            self.push_game_quiet(want, self.game_quiet_app)
        except Exception as e:
            log("push_game_quiet 失败: %r" % (e,))
        return {"ok": True, "game_quiet": self.game_quiet, "app": self.game_quiet_app}

    def game_quiet_status(self):
        return {"ok": True, "game_quiet": self.game_quiet, "app": self.game_quiet_app}

    # ---------- v13：安全游戏陪玩模式（不闭嘴 + 本地免热键语音唤醒 + 严格零键鼠注入）
    def _on_game_vad_utterance(self, wav):
        if not self.game_companion or not wav:
            return
        if self._recorder is not None:
            return
        # 工程级类双工硬打断（Barge-in）：哪怕上一轮还在播报或思考，新开口立刻 0ms 掐停旧流程并接管新一轮！
        my_vgen = self._barge_in("game_vad")
        if self._busy:
            self._cancel.set()
            time.sleep(0.05)
        self._cancel.clear()
        self._busy = True
        try:
            self._warm_brain()
            self._voice_shot_start(async_grab=False)
            self.push_activity("thinking")
            self._voice_dispatch(0, wav, from_game_vad=True)
        except Exception as e:
            log("game_vad 语音处理异常: %r" % (e,))
            if my_vgen == self._voice_gen:
                self.push_activity("idle")
        finally:
            if my_vgen == self._voice_gen:
                self._voice_shot = None
                self._busy = False

    def set_game_companion(self, active, silent=False):
        want = bool(active)
        if want:
            caps, prov = self._brain_caps()
            if not (caps.get("audio_in") and caps.get("vision")):
                lbl_zh = self._provider_label(prov, lang="zh")
                lbl_en = self._provider_label(prov, lang="en")
                note = self._tr(
                    "游戏陪玩需要同时点亮「眼睛看屏 + 耳朵听声」，当前灵魂卡「%s」暂未全部就绪哦～可在设置「灵魂卡 · 器官装配台」切到「国内全能合集（硅基流动）」或「海外旗舰全能（Google Gemini）」，或点击对应器官一键补齐！" % lbl_zh,
                    "Game Companion requires both Screen Vision and Voice Input, which %s does not have enabled yet. Open Settings -> Organ Assembly Console to switch to CN All-in-One (SiliconFlow) / Global Flagship (Google Gemini), or enable the missing Eyes/Ears organ!" % lbl_en,
                )
                self.game_companion = False
                try:
                    self.push_game_companion(False)
                except Exception:
                    pass
                if not silent:
                    self.push_bubble(note)
                    self.push_activity("idle")
                return {"ok": False, "active": False, "unsupported": "game_companion", "note": note}
            self.game_companion = True
            if self.game_quiet:
                self.set_game_quiet(False)
            r = self._game_vad.start()
            if not r.get("ok"):
                self.game_companion = False
                try:
                    self.push_game_companion(False)
                except Exception:
                    pass
                note = r.get("note") or "麦克风没打开，无法开启游戏陪玩模式"
                if not silent:
                    self.push_bubble(note)
                    self.push_activity("error")
                return {"ok": False, "active": False, "note": note}
            log("game_companion 已开启 device=%r wakeword_only=%s"
                % (r.get("device"), self.game_companion_wakeword))
            try:
                self.push_game_companion(True)
            except Exception:
                pass
            tip = ("游戏陪玩已开！进游戏免按 F9，喊「啵啵」或「POYO」就能看屏陪聊（纯看屏零操控，安全防封号）"
                   if self.game_companion_wakeword else
                   "游戏陪玩已开！进游戏不用按 F9，直接开口就能看屏陪聊（纯看屏零操控，安全防封号）")
            if not silent:
                self.push_bubble(tip)
                self.push_activity("idle")
            return {"ok": True, "active": True, "device": r.get("device"), "note": tip}
        else:
            self.game_companion = False
            self._game_vad.stop()
            log("game_companion 已关闭，麦克风已释放")
            try:
                self.push_game_companion(False)
            except Exception:
                pass
            if not silent:
                self.push_bubble("游戏陪玩已关闭，麦克风已释放，恢复全屏游戏自动静音")
                self.push_activity("idle")
            return {"ok": True, "active": False, "note": "已关闭游戏陪玩模式"}

    def toggle_game_companion(self):
        return self.set_game_companion(not self.game_companion)

    def game_companion_status(self):
        return {
            "ok": True,
            "active": self.game_companion,
            "wakeword_only": self.game_companion_wakeword,
            "vad": self._game_vad.status(),
        }

    # ---------- 后台设置中心（多模型/安全环境变量密钥/查额度/自定义快捷键，开源零泄密）
    def _save_config_disk(self):
        path = self.cfg_path or os.path.join(ROOT, "config.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.cfg, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)

    def get_settings(self):
        """返回供设置面板展示的完整配置——绝不包含任何 API 密钥明文。"""
        bcfg = self.cfg.get("brain") or {}
        cur_p = normalize_provider_id(bcfg.get("provider") or "gemini")
        cur_mode = str(bcfg.get("mode") or "auto").strip().lower()
        if cur_mode not in ("fast", "deep", "auto"):
            cur_mode = "auto"
        p_map = bcfg.get("providers") or {}
        meta = [
            ("gemini", "海外旗舰全能 · Google Gemini", "https://generativelanguage.googleapis.com",
             "gemini-2.5-flash", "gemini-2.5-pro", "GEMINI_API_KEY", True, True),
            ("deepseek", "DeepSeek 官方（纯文本写作）", "https://api.deepseek.com",
             "deepseek-chat", "deepseek-reasoner", "DEEPSEEK_API_KEY", True, False),
            ("openai_compat", "国产直连 / OpenAI 兼容", "https://api.openai.com",
             "gpt-4o-mini", "gpt-4o", "OPENAI_API_KEY", True, False),
            ("local", "本机免费离线 · Ollama", "http://127.0.0.1:11434",
             "qwen2.5:7b", "qwen2.5:14b", "", False, False),
        ]
        providers_out = {}
        for key, label, def_url, def_fast, def_deep, def_env, needs_key, has_voice in meta:
            item = dict(p_map.get(key) or {})
            env_name = item.get("api_key_env")
            if env_name is None:
                env_name = def_env
            fast_m = (item.get("fast_model") or item.get("model") or def_fast).strip()
            deep_m = (item.get("deep_model") or def_deep).strip()
            providers_out[key] = {
                "id": key,
                "label": label,
                "base_url": item.get("base_url") or def_url,
                "model": fast_m,
                "fast_model": fast_m,
                "deep_model": deep_m,
                "vision_model": str(item.get("vision_model") or "").strip(),
                "api_key_env": env_name,
                "needs_key": needs_key,
                "key_configured": True if not needs_key else usage_store.has_api_key(env_name),
                "supports_voice": has_voice,
            }
        asr_cfg = dict(bcfg.get("asr") or {})
        asr_env = str(asr_cfg.get("api_key_env") or "POYO_ASR_API_KEY").strip()
        if asr_cfg.get("local_unload_min") is not None:
            local_asr.ENGINE.set_idle_unload_min(asr_cfg.get("local_unload_min"))
        asr_out = {
            "mode": str(asr_cfg.get("mode") or "auto").strip().lower(),
            "base_url": str(asr_cfg.get("base_url") or "").strip(),
            "model": str(asr_cfg.get("model") or "").strip(),
            "api_key_env": asr_env,
            "key_configured": usage_store.has_api_key(asr_env),
            "local_unload_min": int(asr_cfg.get("local_unload_min") if asr_cfg.get("local_unload_min") is not None else 10),
            "local_status": local_asr.status(),
        }
        cs_cfg = dict(self.cfg.get("cloud_sync") or {})
        wd_env = str(cs_cfg.get("webdav_pass_env") or "POYO_WEBDAV_PASS").strip()
        cloud_out = {
            "mode": str(cs_cfg.get("mode") or "off").strip().lower(),
            "local_folder": str(cs_cfg.get("local_folder") or "").strip(),
            "webdav_url": str(cs_cfg.get("webdav_url") or "").strip(),
            "webdav_user": str(cs_cfg.get("webdav_user") or "").strip(),
            "webdav_pass_env": wd_env,
            "webdav_pass_configured": usage_store.has_api_key(wd_env),
            "sync_journal_images": bool(cs_cfg.get("sync_journal_images", True)),
            "status": dict(self.cloud_sync.last_status),
        }
        hk = self.cfg.get("hotkeys") or {}
        wcfg = self.cfg.get("watch") or {}
        vcfg = self.cfg.get("voice") or {}
        uicfg = self.cfg.get("ui") or {}
        theme = dict(uicfg.get("theme") or {})
        theme.setdefault("preset", "strawberry")
        theme.setdefault("color", "#ff9ec0")
        skin = str(uicfg.get("skin") or "a1").strip().lower()
        if skin not in ("a1", "b1", "b2", "b3", "c1", "d1"):
            skin = "a1"
        shape = str(uicfg.get("shape") or "paw").strip().lower()
        if shape == "mochi":
            shape = "heart"
        if shape not in ("orb", "paw", "cloud", "star", "heart"):
            shape = "paw"
        icon_style = str(uicfg.get("icon_style") or "matte_light").strip().lower()
        if icon_style not in ("matte_light", "matte_dark", "velvet_light", "velvet_dark", "pop_ink"):
            icon_style = "matte_light"
        daily_limit = int(uicfg.get("daily_token_limit") or 100000)
        audio_dev = str(((self.cfg.get("audio") or {}).get("device") or "")).strip()
        audio_out = str(((self.cfg.get("audio") or {}).get("output_device") or "")).strip()
        usage_all = usage_store.get_summary()
        cur_usage = usage_all.get(cur_p) or usage_store.get_summary(cur_p)
        cur_p_info = providers_out.get(cur_p) or {}
        return {
            "provider": cur_p,
            "mode": cur_mode,
            "providers": providers_out,
            "hotkeys": {
                "start_key": hk.get("start_key") or "F9",
                "stop_key": hk.get("stop_key") or "F10",
                "doodle_key": hk.get("doodle_key") or "CommandOrControl+Shift+D",
                "magic_key": hk.get("magic_key") or "CommandOrControl+Shift+Q",
                "max_record_s": int(hk.get("max_record_s") or 60),
            },
            "watch": {
                "poll_interval_s": float(wcfg.get("poll_interval_s", 2.5)),
                "min_interval_s": float(wcfg.get("min_interval_s", 30.0)),
                "jump_interval_s": float(wcfg.get("jump_interval_s", 10.0)),
                "mad_threshold": float(wcfg.get("mad_threshold", 14.0)),
                "ratio_threshold": float(wcfg.get("ratio_threshold", 0.22)),
                "jump_mad": float(wcfg.get("jump_mad", 32.0)),
                "jump_ratio": float(wcfg.get("jump_ratio", 0.48)),
                "max_duration_s": int(wcfg.get("max_duration_s") if wcfg.get("max_duration_s") is not None else 7200),
            },
            "voice": {
                "speak": bool(self.speak_on),
                "edge_voice": vcfg.get("edge_voice") or "zh-CN-XiaoxiaoNeural",
                "tts_mode": str(vcfg.get("tts_mode") or "edge").strip().lower(),
                "tts_base_url": str(vcfg.get("tts_base_url") or "").strip(),
                "tts_model": str(vcfg.get("tts_model") or "").strip(),
                "tts_voice": str(vcfg.get("tts_voice") or "").strip(),
                "tts_key_configured": usage_store.has_api_key("POYO_TTS_API_KEY"),
            },
            "asr": asr_out,
            "cloud_sync": cloud_out,
            "domestic_presets": asr_client.DOMESTIC_PRESETS,
            "journal_templates": journal_store.SKIN_TEMPLATE_META,
            "privacy_mask": privacy_mask.merge_privacy_cfg(self.cfg.get("privacy_mask")),
            "sketch_semantic": bool(uicfg.get("sketch_semantic", True)),
            "focus_status": self.focus_guard.status(),
            "vocab_count": len(self.vocab_store.list_words()),
            "starter_cards": poyo_card.list_starter_cards(),
            "zero_key_trial_cards": app_aware.get_zero_key_trial_cards(self.lang),
            "audio_device": audio_dev,
            "audio_output_device": audio_out,
            "stealth_capture": bool(uicfg.get("stealth_capture", False)),
            "ui_sfx": bool(uicfg.get("ui_sfx", True)),
            "skin": skin,
            "shape": shape,
            "icon_style": icon_style,
            "lang": self.lang,
            "lang_pref": self.lang_pref,
            "bubble_font_size": max(11, min(18, int(uicfg.get("bubble_font_size") or 13))),
            "bubble_auto_close_s": max(0, min(180, int(uicfg.get("bubble_auto_close_s") if uicfg.get("bubble_auto_close_s") is not None else 20))),
            "bubble_auto_close_game_only": bool(uicfg.get("bubble_auto_close_game_only", False)),
            "bubble_pos_mode": str(uicfg.get("bubble_pos_mode") or "smart").strip().lower(),
            "memory_mode": getattr(self, "memory_mode", "enabled"),
            "control_mode": getattr(self, "control_mode", "hybrid_fast"),
            "sop_cards": self._get_sop_cards()[0],
            "active_sop_card_id": self._get_sop_cards()[1],
            "journal_prefs": self._get_journal_prefs(),
            "watch_active": bool(self._watch_active),
            "persona": dict(uicfg.get("persona") or {"preset": "warm", "custom_prompt": ""}),
            "macros": self._get_macros(),
            "theme": theme,
            "daily_token_limit": daily_limit,
            "autostart": usage_store.get_autostart_enabled(),
            "game_companion": bool(self.game_companion),
            "game_companion_wakeword": bool(self.game_companion_wakeword),
            "brain_ready": self.brain is not None,
            "brain_error": self.brain_error,
            "usage": usage_all,
            "active_summary": {
                "provider": cur_p,
                "provider_label": friendly_provider_label(
                    provider=cur_p,
                    base_url=cur_p_info.get("base_url") or "",
                    fast_model=cur_p_info.get("fast_model") or "",
                    deep_model=cur_p_info.get("deep_model") or "",
                    vision_model=cur_p_info.get("vision_model") or "",
                    lang=self.lang,
                ),
                "mode": cur_mode,
                "fast_model": cur_p_info.get("fast_model") or "",
                "deep_model": cur_p_info.get("deep_model") or "",
                "key_configured": bool(cur_p_info.get("key_configured")),
                "today_calls": int(cur_usage.get("today_calls") or 0),
                "today_total_tokens": int(cur_usage.get("today_total_tokens") or 0),
                "total_tokens": int(cur_usage.get("total_tokens") or 0),
                "last_model": cur_usage.get("last_model") or (cur_p_info.get("fast_model") or ""),
                "last_call_at": cur_usage.get("last_call_at") or "",
            },
        }

    def save_settings(self, payload):
        """保存设置并热生效：API Key 仅写用户系统环境变量（绝不落盘到仓库），
        模型/场景模式/外观主题/快捷键/陪看/开机自启全部实时生效。"""
        payload = payload if isinstance(payload, dict) else {}
        key_saved = False
        bcfg = self.cfg.setdefault("brain", {})
        provs = bcfg.setdefault("providers", {})

        target_p = normalize_provider_id(payload.get("provider") or bcfg.get("provider") or "gemini")
        if target_p not in ("gemini", "deepseek", "openai_compat", "local"):
            return {"ok": False, "note": "暂不支持该引擎配置，请在灵魂卡里重新选择"}

        p_entry = provs.setdefault(target_p, {})
        def_envs = {
            "gemini": "GEMINI_API_KEY",
            "deepseek": "DEEPSEEK_API_KEY",
            "openai_compat": "OPENAI_API_KEY",
            "local": "",
        }
        env_name = (p_entry.get("api_key_env") or def_envs.get(target_p) or "").strip()
        if target_p != "local" and env_name:
            p_entry["api_key_env"] = env_name

        # 1. API 密钥：只写入 Windows 用户环境变量 HKCU\Environment
        new_key = str(payload.get("api_key") or "").strip()
        if new_key and target_p != "local":
            try:
                usage_store.save_user_env_key(env_name, new_key)
                key_saved = True
                log("settings 已安全更新系统环境变量 %s（值已脱敏）" % env_name)
            except Exception as e:
                log("settings 写入环境变量失败: %r" % (e,))
                return {"ok": False, "note": "保存密钥到系统环境变量失败"}

        # 2. 场景模式 + 快/强模型 + 地址
        if payload.get("mode") in ("fast", "deep", "auto"):
            bcfg["mode"] = payload["mode"]
        if payload.get("fast_model") is not None:
            fm = str(payload.get("fast_model") or "").strip()
            if fm:
                p_entry["fast_model"] = fm
                p_entry["model"] = fm
        elif payload.get("model") is not None:
            m = str(payload.get("model") or "").strip()
            if m:
                p_entry["model"] = m
                p_entry["fast_model"] = m
        if payload.get("deep_model") is not None:
            dm = str(payload.get("deep_model") or "").strip()
            if dm:
                p_entry["deep_model"] = dm
        if payload.get("vision_model") is not None:
            p_entry["vision_model"] = str(payload.get("vision_model") or "").strip()
        if payload.get("base_url") is not None:
            u = str(payload.get("base_url") or "").strip().rstrip("/")
            if u:
                p_entry["base_url"] = u
        # 2b. POYO v1.1 独立 ASR（语音转文字）与自定义 TTS 与云存档配置（密钥一律只进 HKCU\Environment）
        asr_in = payload.get("asr")
        asr_touched = False
        if isinstance(asr_in, dict):
            asr_cfg = bcfg.setdefault("asr", {})
            if asr_in.get("mode") in ("auto", "local", "custom", "off"):
                asr_cfg["mode"] = asr_in["mode"]
            if asr_in.get("local_unload_min") is not None:
                try:
                    mins = int(asr_in.get("local_unload_min"))
                    asr_cfg["local_unload_min"] = mins
                    local_asr.ENGINE.set_idle_unload_min(mins)
                except Exception:
                    pass
            if asr_in.get("base_url") is not None:
                asr_cfg["base_url"] = str(asr_in.get("base_url") or "").strip().rstrip("/")
            if asr_in.get("model") is not None:
                asr_cfg["model"] = str(asr_in.get("model") or "").strip()
            asr_cfg["api_key_env"] = "POYO_ASR_API_KEY"
            asr_k = str(asr_in.get("api_key") or "").strip()
            if asr_k:
                usage_store.save_user_env_key("POYO_ASR_API_KEY", asr_k)
                log("settings 已安全更新系统环境变量 POYO_ASR_API_KEY（值已脱敏）")
            asr_touched = True
        tts_in = payload.get("tts")
        if isinstance(tts_in, dict):
            vcfg = self.cfg.setdefault("voice", {})
            if tts_in.get("mode") in ("edge", "custom"):
                vcfg["tts_mode"] = tts_in["mode"]
            if tts_in.get("base_url") is not None:
                vcfg["tts_base_url"] = str(tts_in.get("base_url") or "").strip().rstrip("/")
            if tts_in.get("model") is not None:
                vcfg["tts_model"] = str(tts_in.get("model") or "").strip()
            if tts_in.get("voice") is not None:
                vcfg["tts_voice"] = str(tts_in.get("voice") or "").strip()
            tts_k = str(tts_in.get("api_key") or "").strip()
            if tts_k:
                usage_store.save_user_env_key("POYO_TTS_API_KEY", tts_k)
                log("settings 已安全更新系统环境变量 POYO_TTS_API_KEY（值已脱敏）")
            self._sync_custom_tts()
        cs_in = payload.get("cloud_sync")
        if isinstance(cs_in, dict):
            csc = self.cfg.setdefault("cloud_sync", {})
            if cs_in.get("mode") in ("off", "local_folder", "webdav"):
                csc["mode"] = cs_in["mode"]
            if cs_in.get("local_folder") is not None:
                csc["local_folder"] = str(cs_in.get("local_folder") or "").strip()
            if cs_in.get("webdav_url") is not None:
                csc["webdav_url"] = str(cs_in.get("webdav_url") or "").strip().rstrip("/")
            if cs_in.get("webdav_user") is not None:
                csc["webdav_user"] = str(cs_in.get("webdav_user") or "").strip()
            if cs_in.get("sync_journal_images") is not None:
                csc["sync_journal_images"] = bool(cs_in.get("sync_journal_images"))
            csc["webdav_pass_env"] = "POYO_WEBDAV_PASS"
            wd_pwd = str(cs_in.get("webdav_pass") or "").strip()
            if wd_pwd:
                try:
                    usage_store.save_user_env_key("POYO_WEBDAV_PASS", wd_pwd)
                    log("settings 已安全更新系统环境变量 POYO_WEBDAV_PASS（值已脱敏）")
                except Exception as e:
                    log("settings 保存 WebDAV 密码失败: %r" % (e,))
                    return {"ok": False, "note": "保存 WebDAV 密码到系统环境变量失败"}
        bcfg["provider"] = target_p
        self.provider = target_p

        # 3. 主题配色与后台皮肤（立即 SSE 同步给悬浮胶囊）
        theme_in = payload.get("theme")
        theme_changed = False
        if isinstance(theme_in, dict):
            uicfg = self.cfg.setdefault("ui", {})
            cur_t = dict(uicfg.get("theme") or {})
            if theme_in.get("preset"):
                cur_t["preset"] = str(theme_in["preset"]).strip()[:32]
            if theme_in.get("color"):
                c = str(theme_in["color"]).strip()
                if c.startswith("#") and len(c) in (4, 7):
                    cur_t["color"] = c
            uicfg["theme"] = cur_t
            theme_changed = True
        skin_changed = False
        if payload.get("skin") in ("a1", "b1", "b2", "b3", "c1", "d1"):
            self.cfg.setdefault("ui", {})["skin"] = str(payload["skin"])
            skin_changed = True
        shape_changed = False
        sh_in = str(payload.get("shape") or "").strip().lower()
        if sh_in == "mochi":
            sh_in = "heart"
        if sh_in in ("orb", "paw", "cloud", "star", "heart"):
            self.cfg.setdefault("ui", {})["shape"] = sh_in
            shape_changed = True
        icon_style_changed = False
        is_in = str(payload.get("icon_style") or "").strip().lower()
        if is_in in ("matte_light", "matte_dark", "velvet_light", "velvet_dark", "pop_ink"):
            self.cfg.setdefault("ui", {})["icon_style"] = is_in
            icon_style_changed = True
        bfs_changed = False
        if payload.get("bubble_font_size") is not None:
            try:
                bfs = max(11, min(18, int(payload["bubble_font_size"])))
                self.cfg.setdefault("ui", {})["bubble_font_size"] = bfs
                bfs_changed = True
            except Exception:
                pass
        ac_changed = False
        if payload.get("bubble_auto_close_s") is not None:
            try:
                acs = max(0, min(180, int(payload["bubble_auto_close_s"])))
                self.cfg.setdefault("ui", {})["bubble_auto_close_s"] = acs
                ac_changed = True
            except Exception:
                pass
        if payload.get("bubble_auto_close_game_only") is not None:
            self.cfg.setdefault("ui", {})["bubble_auto_close_game_only"] = bool(payload["bubble_auto_close_game_only"])
            ac_changed = True
        bpos_changed = False
        if payload.get("bubble_pos_mode") in ("smart", "corner"):
            self.cfg.setdefault("ui", {})["bubble_pos_mode"] = str(payload["bubble_pos_mode"])
            bpos_changed = True
        if payload.get("memory_mode") in ("enabled", "pure_sop"):
            self.set_memory_mode(str(payload["memory_mode"]), silent=True)
        if payload.get("control_mode") in ("hybrid_fast", "pure_vision"):
            self.set_control_mode(str(payload["control_mode"]), silent=True)
        if payload.get("watch_max_duration_s") is not None:
            try:
                self.cfg.setdefault("watch", {})["max_duration_s"] = max(0, int(payload["watch_max_duration_s"]))
            except Exception:
                pass
        lang_changed = False
        if payload.get("lang") is not None:
            lraw = str(payload.get("lang") or "auto").strip().lower()
            pref = "auto" if lraw in ("auto", "") else ("en" if lraw.startswith("en") else "zh-CN")
            self.lang_pref = pref
            self.lang = self._resolve_lang(pref)
            self.cfg.setdefault("ui", {})["lang"] = pref
            lang_changed = True
        if payload.get("audio_device") is not None:
            dev_name = str(payload.get("audio_device") or "").strip()
            self.cfg.setdefault("audio", {})["device"] = dev_name
            self._rec_device_idx = None
            log("settings 麦克风设备已更新为 %r" % (dev_name or "(系统默认)",))
            if self.game_companion:
                threading.Thread(target=self._game_vad.restart, daemon=True).start()
        if payload.get("audio_output_device") is not None:
            out_name = str(payload.get("audio_output_device") or "").strip()
            self.cfg.setdefault("audio", {})["output_device"] = out_name
            log("settings 输出音频设备已更新为 %r" % (out_name or "(系统默认)",))
        stealth_changed = False
        if payload.get("stealth_capture") is not None:
            self.cfg.setdefault("ui", {})["stealth_capture"] = bool(payload["stealth_capture"])
            stealth_changed = True
            log("settings 录屏/共享隐身已设为 %s" % bool(payload["stealth_capture"]))
        sfx_changed = False
        if payload.get("ui_sfx") is not None:
            self.cfg.setdefault("ui", {})["ui_sfx"] = bool(payload["ui_sfx"])
            sfx_changed = True
        if payload.get("edge_voice"):
            ev = str(payload.get("edge_voice") or "").strip()
            if ev:
                self.cfg.setdefault("voice", {})["edge_voice"] = ev
                log("settings 语音播报音色已更新为 %r" % (ev,))

        # 4. 每日 Token 提醒线
        if payload.get("daily_token_limit") is not None:
            try:
                lim = max(5000, min(5000000, int(payload["daily_token_limit"])))
                self.cfg.setdefault("ui", {})["daily_token_limit"] = lim
            except Exception:
                pass

        # 5. 开机自动启动（独立 PoyoTrial 注册表项，绝不碰旧正式入口）
        if payload.get("autostart") is not None:
            exe_p = os.path.join(ROOT, "ui_electron", "dist", "Poyo", "Poyo.exe")
            try:
                usage_store.set_autostart_enabled(bool(payload["autostart"]), exe_p)
                log("settings 开机自启已设为 %s" % bool(payload["autostart"]))
            except Exception as e:
                log("settings 开机自启写入失败: %r" % (e,))

        # 5b. 游戏陪玩唤醒词偏好（持久化）与开关（会话热切）
        if payload.get("game_companion_wakeword") is not None:
            self.game_companion_wakeword = bool(payload["game_companion_wakeword"])
            self.cfg.setdefault("ui", {})["game_companion_wakeword"] = self.game_companion_wakeword
        if payload.get("game_companion") is not None:
            self.set_game_companion(bool(payload["game_companion"]), silent=True)

        # 6. 快捷键（如提供）并推送 Electron 立即热重绑
        hk_in = payload.get("hotkeys")
        hk_changed = False
        if isinstance(hk_in, dict):
            hk = self.cfg.setdefault("hotkeys", {})
            for field in ("start_key", "stop_key", "doodle_key", "magic_key"):
                v = str(hk_in.get(field) or "").strip()
                if v and v != hk.get(field):
                    hk[field] = v
                    hk_changed = True
            if hk_in.get("max_record_s") is not None:
                try:
                    ms = max(10, min(180, int(hk_in.get("max_record_s"))))
                    hk["max_record_s"] = ms
                except Exception:
                    pass

        # 7. 陪看节流参数（支持双层冷却＋高能突变插队）
        w_in = payload.get("watch")
        if isinstance(w_in, dict):
            w = self.cfg.setdefault("watch", {})
            try:
                if w_in.get("min_interval_s") is not None:
                    w["min_interval_s"] = max(5.0, min(120.0, float(w_in["min_interval_s"])))
                if w_in.get("jump_interval_s") is not None:
                    w["jump_interval_s"] = max(4.0, min(60.0, float(w_in["jump_interval_s"])))
                if w_in.get("mad_threshold") is not None:
                    w["mad_threshold"] = max(5.0, min(40.0, float(w_in["mad_threshold"])))
                if w_in.get("ratio_threshold") is not None:
                    w["ratio_threshold"] = max(0.08, min(0.7, float(w_in["ratio_threshold"])))
                if w_in.get("jump_mad") is not None:
                    w["jump_mad"] = max(16.0, min(60.0, float(w_in["jump_mad"])))
                if w_in.get("jump_ratio") is not None:
                    w["jump_ratio"] = max(0.25, min(0.85, float(w_in["jump_ratio"])))
            except Exception:
                pass

        # 8. 落盘 config.json 并热重载大脑（仅在涉及模型/密钥时重载，改主题/自启不打断连接）
        if isinstance(payload.get("privacy_mask"), dict):
            cur_pm = privacy_mask.merge_privacy_cfg(self.cfg.get("privacy_mask"))
            cur_pm.update(payload["privacy_mask"])
            self.cfg["privacy_mask"] = privacy_mask.merge_privacy_cfg(cur_pm)
        if payload.get("sketch_semantic") is not None:
            self.cfg.setdefault("ui", {})["sketch_semantic"] = bool(payload["sketch_semantic"])
        try:
            self._save_config_disk()
        except Exception as e:
            log("settings 写 config.json 失败: %r" % (e,))
            return {"ok": False, "note": "保存配置文件失败"}

        brain_touched = asr_touched or any(k in payload for k in (
            "provider", "mode", "model", "fast_model", "deep_model", "vision_model", "base_url", "api_key"))
        if brain_touched:
            try:
                self.brain = make_brain(self.cfg.get("brain") or {})
                self.brain_error = ""
                self._warm_brain()
                log("settings 热重载大脑成功 provider=%s mode=%s fast=%s deep=%s"
                    % (target_p, bcfg.get("mode"), p_entry.get("fast_model"), p_entry.get("deep_model")))
            except Exception as e:
                self.brain = None
                self.brain_error = str(e)
                log("settings 热重载大脑失败: %r" % (e,))

        if theme_changed:
            try:
                self.push_theme(self.cfg["ui"]["theme"])
            except Exception:
                pass
        if skin_changed:
            try:
                self.push_skin(self.cfg["ui"]["skin"])
            except Exception:
                pass
        if shape_changed:
            try:
                self.push_shape(self.cfg["ui"]["shape"])
            except Exception:
                pass
        if icon_style_changed:
            try:
                self.push_icon_style(self.cfg["ui"]["icon_style"])
            except Exception:
                pass
        if bfs_changed:
            try:
                self.push_bubble_font_size(int(self.cfg["ui"].get("bubble_font_size") or 13))
            except Exception:
                pass
        if ac_changed:
            try:
                uic = self.cfg.get("ui") or {}
                acs = int(uic.get("bubble_auto_close_s") if uic.get("bubble_auto_close_s") is not None else 20)
                self.push_bubble_auto_close(acs, bool(uic.get("bubble_auto_close_game_only", False)))
            except Exception:
                pass
        if bpos_changed:
            try:
                self.push_bubble_pos_mode(str((self.cfg.get("ui") or {}).get("bubble_pos_mode") or "smart"))
            except Exception:
                pass
        if lang_changed:
            try:
                self.push_lang(self.lang)
            except Exception:
                pass
        if stealth_changed:
            try:
                self.push_stealth_capture(bool(self.cfg["ui"].get("stealth_capture", False)))
            except Exception:
                pass
        if sfx_changed:
            try:
                self.push_ui_sfx(bool(self.cfg["ui"].get("ui_sfx", True)))
            except Exception:
                pass
        persona_in = payload.get("persona")
        if isinstance(persona_in, dict):
            pr = str(persona_in.get("preset") or "warm").strip().lower()
            if pr not in ("warm", "sharp", "playful", "custom"):
                pr = "warm"
            cp = str(persona_in.get("custom_prompt") or "").strip()[:1200]
            self.cfg.setdefault("ui", {})["persona"] = {"preset": pr, "custom_prompt": cp}
            self._save_config_disk()
        macros_in = payload.get("macros")
        if isinstance(macros_in, list):
            cleaned = []
            for i, it in enumerate(macros_in[:16]):
                if not isinstance(it, dict):
                    continue
                trig = str(it.get("trigger") or "").strip()[:24]
                acts = [str(a).strip()[:80] for a in (it.get("actions") or []) if str(a).strip()]
                if trig and acts:
                    cleaned.append({"id": str(it.get("id") or f"m{i+1}"), "trigger": trig, "actions": acts[:8]})
            self.cfg["macros"] = cleaned
            self._save_config_disk()
        pos_in = payload.get("pos")
        if isinstance(pos_in, (list, tuple)) and len(pos_in) == 2:
            try:
                self.cfg.setdefault("ui", {})["pos"] = [int(pos_in[0]), int(pos_in[1])]
                self._save_config_disk()
            except Exception:
                pass

        if hk_changed:
            hk_now = self.cfg.get("hotkeys") or {}
            try:
                self.push_reload_hotkeys({
                    "start_key": hk_now.get("start_key") or "F9",
                    "stop_key": hk_now.get("stop_key") or "F10",
                    "doodle_key": hk_now.get("doodle_key") or "CommandOrControl+Shift+D",
                    "magic_key": hk_now.get("magic_key") or "CommandOrControl+Shift+Q",
                })
                log("settings 已推送热键热重载: %r" % (hk_now,))
            except Exception as e:
                log("settings 推送热键热重载失败: %r" % (e,))
        self.cloud_sync.schedule_push()

        note = "设置已保存并立即生效"
        if key_saved:
            note = "密钥已安全存入系统环境变量，设置立即生效"
        if brain_touched and self.brain is None and self.brain_error:
            note = "配置已保存，但大脑暂未就绪：" + self.brain_error
        return {
            "ok": True,
            "key_saved": key_saved,
            "hotkeys_reloaded": hk_changed,
            "theme_changed": theme_changed,
            "note": note,
            "settings": self.get_settings(),
        }

    def reset_settings(self):
        """一键恢复默认设置：还原模型模式、快捷键、陪看与外观配色，
        绝不删除已存系统环境变量里的 API Key、记忆卡或录音设备（PM13）。"""
        bcfg = self.cfg.setdefault("brain", {})
        bcfg["provider"] = "gemini"
        bcfg["mode"] = "auto"
        provs = bcfg.setdefault("providers", {})
        provs["gemini"] = {
            "api_key_env": "GEMINI_API_KEY",
            "base_url": "https://generativelanguage.googleapis.com",
            "fast_model": "gemini-2.5-flash",
            "deep_model": "gemini-2.5-pro",
            "model": "gemini-2.5-flash",
        }
        provs["deepseek"] = {
            "api_key_env": "DEEPSEEK_API_KEY",
            "base_url": "https://api.deepseek.com",
            "fast_model": "deepseek-chat",
            "deep_model": "deepseek-reasoner",
            "model": "deepseek-chat",
        }
        provs["openai_compat"] = {
            "api_key_env": "OPENAI_API_KEY",
            "base_url": "https://api.openai.com",
            "fast_model": "gpt-4o-mini",
            "deep_model": "gpt-4o",
            "model": "gpt-4o-mini",
        }
        provs["local"] = {
            "api_key_env": "",
            "base_url": "http://127.0.0.1:11434",
            "fast_model": "qwen2.5:7b",
            "deep_model": "qwen2.5:14b",
            "model": "qwen2.5:7b",
        }
        self.cfg["hotkeys"] = {
            "doodle_key": "CommandOrControl+Shift+D",
            "magic_key": "CommandOrControl+Shift+Q",
            "max_record_s": 60,
            "ptt_combo": ["ctrl", "alt", "space"],
            "start_key": "F9",
            "stop_key": "F10",
        }
        self.cfg["watch"] = {
            "jpeg_quality": 70,
            "mad_threshold": 14.0,
            "min_interval_s": 12.0,
            "poll_interval_s": 2.5,
            "ratio_threshold": 0.22,
        }
        uicfg = self.cfg.setdefault("ui", {})
        uicfg["skin"] = "a1"
        uicfg["shape"] = "paw"
        uicfg["icon_style"] = "matte_light"
        uicfg["theme"] = {"preset": "strawberry", "color": "#ff9ec0"}
        uicfg["daily_token_limit"] = 100000
        self.cfg.setdefault("voice", {})["speak"] = False
        self.speak_on = False
        self.provider = "gemini"
        self._save_config_disk()
        try:
            self.brain = make_brain(self.cfg.get("brain") or {})
            self.brain_error = ""
            self._warm_brain()
        except Exception as e:
            self.brain = None
            self.brain_error = str(e)
        try:
            self.push_speak(False)
            self.push_theme(uicfg["theme"])
            self.push_skin("a1")
            self.push_shape("paw")
            self.push_icon_style("matte_light")
            self.push_reload_hotkeys(self.cfg["hotkeys"])
        except Exception:
            pass
        log("settings 已一键恢复默认（保留密钥与记忆卡）")
        return {"ok": True, "note": "已恢复默认设置（密钥与记忆卡已保留）",
                "settings": self.get_settings()}

    def local_asr_status(self):
        return local_asr.status()

    def local_asr_download(self):
        return local_asr.ENGINE.start_download()

    def local_asr_cancel(self):
        return local_asr.ENGINE.cancel_download()

    def local_asr_warmup(self):
        r = local_asr.ENGINE.warmup()
        if r.get("ok"):
            self._reload_brain_quiet()
        return r

    def local_asr_unload(self):
        return local_asr.ENGINE.unload()

    def local_asr_test(self):
        return local_asr.ENGINE.self_test()

    def local_asr_uninstall(self):
        r = local_asr.ENGINE.uninstall()
        self._reload_brain_quiet()
        return r

    def _reload_brain_quiet(self):
        try:
            self.brain = make_brain(self.cfg.get("brain") or {})
            self.brain_error = ""
        except Exception as e:
            self.brain_error = str(e)

    def detect_system_specs(self):
        local_url = (((self.cfg.get("brain") or {}).get("providers") or {}).get("local") or {}).get(
            "base_url") or "http://127.0.0.1:11434"
        return sys_probe.detect_system_and_recommend(ollama_base=local_url)

    def _build_temp_brain(self, provider=None, base_url=None, model=None, api_key=None):
        bcfg = self.cfg.get("brain") or {}
        p = str(provider or bcfg.get("provider") or "gemini").strip().lower()
        p_cfg = dict(((bcfg.get("providers") or {}).get(p)) or {})
        if base_url:
            p_cfg["base_url"] = str(base_url).strip().rstrip("/")
        if model:
            p_cfg["model"] = str(model).strip()
        if api_key and str(api_key).strip():
            # 仅内存用于「保存前测试连接 / 拉取模型」，绝不落盘、绝不进日志
            p_cfg["_api_key_override"] = str(api_key).strip()
        return p, make_brain({"provider": p, "providers": {p: p_cfg}})

    def list_provider_models(self, provider=None, base_url=None, api_key=None):
        try:
            p, br = self._build_temp_brain(provider=provider, base_url=base_url, api_key=api_key)
            fn = getattr(br, "list_models", None)
            models = fn() if fn else []
            source = str(getattr(br, "last_models_source", "live") or "live")
            err = str(getattr(br, "last_models_error", "") or "")
            return {"ok": True, "provider": p, "models": models, "source": source, "note": err}
        except Exception as e:
            return {"ok": False, "provider": provider or self.provider,
                    "models": [], "source": "error", "note": str(e)}

    def check_provider_quota(self, provider=None, base_url=None, model=None, api_key=None):
        p_name = str(provider or self.provider or "gemini").strip().lower()
        try:
            p, br = self._build_temp_brain(provider=p_name, base_url=base_url, model=model, api_key=api_key)
            fn = getattr(br, "check_quota", None)
            if fn:
                r = fn()
                r["provider"] = p
                return r
            return {"ok": True, "connected": True, "provider": p,
                    "balance_text": "已连接", "usage": usage_store.get_summary(p)}
        except Exception as e:
            return {"ok": False, "connected": False, "provider": p_name,
                    "balance_text": str(e), "billing_url": "",
                    "usage": usage_store.get_summary(p_name)}

    def open_safe_url(self, url):
        u = str(url or "").strip()
        if not (u.startswith("https://") or u.startswith("http://")):
            return {"ok": False, "note": "仅允许打开网页链接"}
        try:
            os.startfile(u)
            return {"ok": True}
        except Exception:
            return {"ok": False, "note": "打开网页失败"}

    # ---------- 记忆卡可视化 CRUD + 语音增删（读写 memory.txt，保留头部 # 注释）
    def _memory_file_path(self):
        base = os.path.dirname(self.cfg_path) if self.cfg_path else ROOT
        return os.path.join(base, "memory.txt")

    def _read_memory_parts(self):
        path = self._memory_file_path()
        headers, facts = [], []
        if not os.path.exists(path):
            return ["# POYO 记忆卡（每行以 - 开头，记录关于你的偏好与事实）"], []
        try:
            with open(path, "r", encoding="utf-8") as f:
                for raw in f:
                    ln = raw.rstrip("\r\n")
                    s = ln.strip()
                    if not s or s.startswith("#"):
                        if not facts:
                            headers.append(ln)
                        continue
                    txt = s[1:].strip() if s.startswith("-") else s
                    if txt:
                        facts.append(txt)
        except Exception as e:
            log("读取 memory.txt 失败: %r" % (e,))
        if not headers:
            headers = ["# POYO 记忆卡（每行以 - 开头，记录关于你的偏好与事实）"]
        return headers, facts

    def _write_memory_facts(self, headers, facts):
        path = self._memory_file_path()
        lines = list(headers)
        if lines and lines[-1].strip() != "":
            lines.append("")
        for item in facts:
            clean = " ".join(str(item or "").splitlines()).strip()
            if clean:
                lines.append("- " + clean)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
        self.memory = _load_memory(self.cfg_path)
        self.memory_facts = len(facts)

    def memory_list(self):
        topics = self.mem_store.list_topics()
        g = next((t for t in topics if t.get("id") == "global"), None)
        items = [x.get("text", "") for x in ((g or {}).get("items") or [])]
        return {"ok": True, "items": [{"id": i, "text": t} for i, t in enumerate(items)], "count": len(items)}

    def memory_add(self, fact, topic_id=None, force=False):
        if getattr(self, "memory_mode", "enabled") == "pure_sop" and not force:
            msg = self._tr(
                "当前为「纯净 SOP 模式」（零记忆 · 仅按角色卡执行），已锁定记忆写入防污染；切回「记忆陪伴模式」即可恢复。",
                "Pure SOP mode is active (memory locked to prevent pollution). Switch back to Memory Companion mode to save memories.",
            )
            return {"ok": False, "locked": True, "note": msg}
        txt = " ".join(str(fact or "").splitlines()).strip()
        if not txt:
            return {"ok": False, "note": "记忆内容不能为空"}
        fg_proc = ""
        try:
            fg = int(cw.foreground_hwnd() or 0)
            if fg and _is_window(fg):
                fg_proc = cw.window_process_name(fg) or ""
        except Exception:
            fg_proc = ""
        target_tid = topic_id
        try:
            if not target_tid:
                guessed = self.mem_store.guess_topic_for_text(txt, fg_proc)
                if guessed == "global" and (self.game_companion or self._watch_active):
                    target_tid = "game"
                else:
                    target_tid = guessed
            r_t = self.mem_store.add_item(txt, topic_id=target_tid, foreground_proc=fg_proc)
        except Exception as e:
            log("memory_add 写入 TopicMemoryStore 失败: %r" % (e,))
            r_t = None
        # 若记的是人物外貌→角色名（如「这个黑发小姐姐是漂泊者，也就是游戏玩家」），同步写入本场 _session_aliases，看屏立刻生效！
        try:
            m_al = re.search(
                r"(?:这个|这位|那个|那位)?([^\s，,。！!？?]{2,14}?)(?:其实|就是|是|叫|名叫)\s*([\u4e00-\u9fffA-Za-z0-9·]{1,10})",
                txt,
            )
            if m_al:
                a_desc = m_al.group(1).strip()
                a_name = m_al.group(2).strip()
                if a_desc and a_name and re.search(
                    r"发|毛|衣|帽|裙|少女|小姐姐|小哥|少年|男人|女人|帅哥|美女|妹子|萝莉|正太|红|黑|白|蓝|紫|金|银|粉|绿|黄",
                    a_desc,
                ):
                    self._session_aliases[a_desc] = a_name
                    while len(self._session_aliases) > 20:
                        self._session_aliases.pop(next(iter(self._session_aliases)))
                    log("memory_add 同步本场角色别名: %r -> %r" % (a_desc, a_name))
        except Exception:
            pass
        cur_list = self.memory_list().get("items") or []
        log("memory_add topic=%s text=%r" % (
            (r_t.get("topic_id") if isinstance(r_t, dict) else target_tid), txt[:50]))
        return {
            "ok": bool(r_t.get("ok")) if isinstance(r_t, dict) else False,
            "topic_id": (r_t.get("topic_id") if isinstance(r_t, dict) else (target_tid or "global")),
            "topic_name": (r_t.get("topic_name") if isinstance(r_t, dict) else "全局偏好"),
            "note": (r_t.get("note") if isinstance(r_t, dict) else "写入记忆卡失败"),
            "items": cur_list,
        }

    def memory_update(self, idx, fact):
        txt = " ".join(str(fact or "").splitlines()).strip()
        if not txt:
            return {"ok": False, "note": "记忆内容不能为空"}
        r = self.mem_store.update_item("global", idx, new_text=txt)
        if not r.get("ok"):
            return {"ok": False, "note": r.get("note") or "找不到这条记忆"}
        log("memory_update idx=%r" % (idx,))
        return {"ok": True, "note": "已更新记忆",
                "items": self.memory_list().get("items") or []}

    def memory_delete(self, idx):
        r = self.mem_store.delete_item("global", idx)
        if not r.get("ok"):
            return {"ok": False, "note": r.get("note") or "找不到这条记忆"}
        removed = r.get("removed") or ""
        log("memory_delete idx=%r removed=%r" % (idx, removed[:30]))
        return {"ok": True, "removed": removed, "note": "已删除这条记忆",
                "items": self.memory_list().get("items") or []}

    def memory_remove_by_query(self, query, force=False):
        if getattr(self, "memory_mode", "enabled") == "pure_sop" and not force:
            msg = self._tr(
                "当前为「纯净 SOP 模式」（零记忆），已锁定记忆改动；切回「记忆陪伴模式」即可操作。",
                "Pure SOP mode is active (memory locked). Switch back to Memory Companion mode to modify memories.",
            )
            return {"ok": False, "locked": True, "note": msg}
        q = str(query or "").strip()
        if not q:
            return {"ok": False, "note": "没说明要忘掉哪条记忆"}
        try:
            r_t = self.mem_store.remove_by_query(q)
            if isinstance(r_t, dict) and r_t.get("ok"):
                cnt = len(r_t.get("removed") or [])
                log("memory_remove_by_query (topic_store) q=%r count=%d" % (q[:30], cnt))
                return {"ok": True, "removed_count": cnt,
                        "note": "已忘掉 %d 条关于「%s」的记忆" % (cnt, q[:16])}
        except Exception:
            pass
        headers, facts = self._read_memory_parts()
        kept, removed = [], []
        for f in facts:
            if q.lower() in f.lower():
                removed.append(f)
            else:
                kept.append(f)
        if not removed:
            return {"ok": False, "note": "记忆卡里没找到包含「%s」的内容" % q[:20]}
        self._write_memory_facts(headers, kept)
        log("memory_remove_by_query q=%r count=%d" % (q[:30], len(removed)))
        return {"ok": True, "removed_count": len(removed),
                "note": "已忘掉 %d 条关于「%s」的记忆" % (len(removed), q[:16])}

    # ---------- 提醒事件可视化列表 + 增删 + 到点温柔弹窗 + 5 分钟小睡
    def reminders_list(self):
        from app import reminders as rem_mod
        items = rem_mod.load_all()
        items_sorted = sorted(items, key=lambda x: (x.get("status") == "done", x.get("when") or ""))
        return {"ok": True, "items": items_sorted}

    def reminders_add(self, content, when_iso):
        content = str(content or "").strip()
        when_iso = str(when_iso or "").strip()
        if not content or not when_iso:
            return {"ok": False, "note": "请填写提醒内容和时间"}
        try:
            from app import reminders as rem_mod
            item = rem_mod.create_reminder(content, when_iso)
            log("reminders_add id=%s when=%s" % (item.get("id"), when_iso))
            return {"ok": True, "item": item, "items": self.reminders_list().get("items", [])}
        except Exception as e:
            log("reminders_add 失败: %r" % (e,))
            return {"ok": False, "note": "创建提醒失败（请确认时间格式在未来）"}

    def reminders_delete(self, rid):
        rid = str(rid or "").strip()
        if not rid:
            return {"ok": False, "note": "缺少提醒编号"}
        try:
            from app import reminders as rem_mod
            rem_mod.delete_reminder(rid)
            flag_p = os.path.join(rem_mod.data_dir(), "fired_%s.flag" % rid)
            if os.path.exists(flag_p):
                os.remove(flag_p)
            log("reminders_delete id=%s" % rid)
            return {"ok": True, "items": self.reminders_list().get("items", [])}
        except Exception as e:
            log("reminders_delete 失败: %r" % (e,))
            return {"ok": False, "note": "删除提醒失败"}

    def reminders_ack(self, rid):
        rid = str(rid or "").strip()
        try:
            from app import reminders as rem_mod
            items = rem_mod.load_all()
            for it in items:
                if it.get("id") == rid:
                    # 循环提醒（如每小时喝水）点「知道了」只收掉本次弹窗，绝不把整条循环置 done 停掉！
                    if int(it.get("repeat_minutes") or 0) <= 0:
                        it["status"] = "done"
            rem_mod.save_all(items)
            flag_p = os.path.join(rem_mod.data_dir(), "fired_%s.flag" % rid)
            if os.path.exists(flag_p):
                os.remove(flag_p)
            return {"ok": True, "items": self.reminders_list().get("items", [])}
        except Exception as e:
            log("reminders_ack 失败: %r" % (e,))
            return {"ok": False}

    def reminders_snooze(self, rid, minutes=5):
        rid = str(rid or "").strip()
        try:
            mins = max(1, min(120, int(minutes or 5)))
        except Exception:
            mins = 5
        try:
            from datetime import timedelta
            from app import reminders as rem_mod
            items = rem_mod.load_all()
            found = None
            for it in items:
                if it.get("id") == rid:
                    found = dict(it)
                    break
            if not found:
                return {"ok": False, "note": "找不到这条提醒"}
            is_recurring = int(found.get("repeat_minutes") or 0) > 0
            if not is_recurring:
                rem_mod.delete_reminder(rid)
            flag_p = os.path.join(rem_mod.data_dir(), "fired_%s.flag" % rid)
            if os.path.exists(flag_p):
                os.remove(flag_p)
            next_dt = datetime.now() + timedelta(minutes=mins)
            # 循环提醒点「5 分钟后再提醒」保留原循环不动，额外建一条 5 分钟后的单次贪睡提醒
            new_item = rem_mod.create_reminder(
                found.get("content") or "待办提醒",
                next_dt.strftime("%Y-%m-%dT%H:%M"))
            log("reminders_snooze old=%s -> new=%s (+%dm) recurring_kept=%s" % (rid, new_item.get("id"), mins, is_recurring))
            self.push_bubble("好嘞，%d 分钟后再提醒你：%s" % (mins, new_item.get("content", "")))
            return {"ok": True, "item": new_item, "items": self.reminders_list().get("items", [])}
        except Exception as e:
            log("reminders_snooze 失败: %r" % (e,))
            return {"ok": False, "note": "稍后提醒设置失败"}

    def reminders_test_popup(self):
        sample = {
            "id": "preview",
            "content": "喝口水歇一分钟，顺便活动一下肩膀呀～",
            "when": datetime.now().strftime("%Y-%m-%dT%H:%M"),
            "preview": True,
        }
        PUSH.push("buddyShowReminder", sample)
        return {"ok": True, "item": sample}

    # ---------- 麦克风输入设备与输出设备枚举（清洗假映射器与 31 字截断重复项，本机保住 PM13）
    @staticmethod
    def _clean_audio_list(raw_names, cur_val=""):
        junk_prefixes = (
            "microsoft 声音映射器", "microsoft sound mapper",
            "主声音驱动程序", "primary sound driver",
            "主声音捕获驱动程序", "primary sound capture driver",
        )
        cleaned = []
        for nm in raw_names:
            s = str(nm or "").strip()
            if not s or s.endswith("()"):
                continue
            low = s.lower()
            if any(low.startswith(jp) for jp in junk_prefixes):
                continue
            if s not in cleaned:
                cleaned.append(s)
        # 去掉 MME 31 字符截断的短版本（当列表中存在以它开头的完整 WASAPI/DS 名称时）
        deduped = []
        for s in cleaned:
            if len(s) >= 28 and any((other != s and other.startswith(s) and len(other) > len(s)) for other in cleaned):
                continue
            deduped.append(s)
        if cur_val and cur_val not in deduped:
            deduped.insert(0, cur_val)
        return deduped

    def audio_devices(self):
        acfg = self.cfg.get("audio") or {}
        cur_in = str(acfg.get("device") or "").strip()
        cur_out = str(acfg.get("output_device") or "").strip()
        raw_in = []
        raw_out = []
        try:
            import sounddevice as sd
            # 重新探测系统最新音频设备（热插拔蓝牙耳机/USB麦后点刷新立即可见）
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass
            for d in sd.query_devices():
                nm = str(d.get("name") or "").strip()
                if not nm:
                    continue
                if int(d.get("max_input_channels") or 0) > 0:
                    raw_in.append(nm)
                if int(d.get("max_output_channels") or 0) > 0:
                    raw_out.append(nm)
        except Exception as e:
            log("audio_devices 枚举失败: %r" % (e,))
        inputs = self._clean_audio_list(raw_in, cur_in)
        outputs = self._clean_audio_list(raw_out, cur_out)
        return {
            "ok": True,
            "current": cur_in,
            "devices": inputs,
            "output_current": cur_out,
            "output_devices": outputs,
        }

    # ---------- 二期②：口令触发陪看模式（画面明显变化才调模型，静止零消耗）
    def watch_status(self):
        return {"ok": True, "active": self._watch_active,
                "notes": list(self._watch_notes),
                "stats": dict(self._watch_stats)}

    def start_watch(self):
        caps, prov = self._brain_caps()
        if not caps.get("vision"):
            msg = self._no_vision_msg("自动陪看模式", "Watch Mode", prov)
            try:
                self.push_watch_state(False)
            except Exception:
                pass
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "active": False, "unsupported": "vision", "note": msg, "route": "watch_start"}
        with self._watch_lock:
            if self._watch_active:
                self.push_bubble("已经在陪你看啦，想停就说「退出陪看」")
                self.push_activity("idle")
                return {"ok": True, "active": True, "already": True, "route": "watch_start"}
            # 防覆盖归档：若上一轮有未归档的陪看记录，开启新一轮前先异步归档成独立时间戳手帐，永不覆盖！
            if (getattr(self, "_last_watch_notes", None) or getattr(self, "_last_watch_dialog", None)) and not getattr(self, "_last_watch_archived", True):
                prev_notes = list(getattr(self, "_last_watch_notes", []) or [])
                prev_frames = list(getattr(self, "_last_watch_frames", []) or [])
                prev_dialog = list(getattr(self, "_last_watch_dialog", []) or [])
                prev_dur = int(getattr(self, "_last_watch_dur_min", 0) or 0)
                self._last_watch_archived = True
                if len(prev_notes) >= 2 or len(prev_dialog) >= 2:
                    threading.Thread(
                        target=self._auto_archive_watch_session,
                        args=(prev_notes, prev_frames, prev_dialog, prev_dur),
                        daemon=True,
                    ).start()
            self._watch_active = True
            self._watch_stop.clear()
            self._watch_notes = []
            self._watch_frames = []
            self._watch_dialog = []
            self._watch_started_ts = time.time()
            self._watch_stats = {
                "polls": 0, "skipped_static": 0, "skipped_cooldown": 0,
                "model_calls": 0, "model_skips": 0, "reactions": 0,
            }
            t = threading.Thread(target=self._watch_loop, daemon=True)
            self._watch_thread = t
            t.start()
        log("watch_mode 已开启")
        try:
            self.push_watch_state(True)
        except Exception:
            pass
        self.push_bubble("好呀，陪你看～画面有明显亮点我再搭话，想停就说「退出陪看」")
        self.push_activity("idle")
        return {"ok": True, "active": True, "route": "watch_start"}

    def stop_watch(self):
        with self._watch_lock:
            was = self._watch_active
            self._watch_active = False
            self._watch_stop.set()
            stats = dict(self._watch_stats)
            notes_snap = list(self._watch_notes)
            frames_snap = list(self._watch_frames)
            dialog_snap = list(self._watch_dialog)
            dur_min = max(1, int(round((time.time() - (self._watch_started_ts or time.time())) / 60.0))) if self._watch_started_ts else 0
        if notes_snap or dialog_snap:
            self._last_watch_notes = notes_snap
            self._last_watch_frames = frames_snap
            self._last_watch_dialog = dialog_snap
            self._last_watch_dur_min = dur_min
            self._last_watch_archived = False
        log("watch_mode 已退出 was=%s stats=%r" % (was, stats))
        try:
            self.push_watch_state(False)
        except Exception:
            pass
        if was and (len(notes_snap) >= 2 or len(dialog_snap) >= 2):
            # 退出陪看自动静默归档一页独立时间戳手帐，彻底不怕忘点导出被明天覆盖！
            self._last_watch_archived = True
            threading.Thread(
                target=self._auto_archive_watch_session,
                args=(notes_snap, frames_snap, dialog_snap, dur_min),
                daemon=True,
            ).start()
            msg = "好嘞，退出陪看啦～已自动把这轮 %d 条精彩互动归档进「陪看手帐本」（独立时间戳保存，永不覆盖）！" % max(len(notes_snap), len(dialog_snap))
            self.push_bubble(msg)
        else:
            msg = "好嘞，退出陪看啦" if was else "现在没开陪看模式哦"
            self.push_bubble(msg)
        self.push_activity("idle")
        return {"ok": True, "active": False, "was_active": was,
                "stats": stats, "auto_archived": (was and (len(notes_snap) >= 2 or len(dialog_snap) >= 2)), "route": "watch_stop"}

    def _auto_archive_watch_session(self, notes_snap, frames_snap, dialog_snap, dur_min):
        try:
            skin = str(((self.cfg.get("ui") or {}).get("skin") or "a1")).strip().lower()
            self.journal_store.create_journal(
                notes=notes_snap,
                frames=frames_snap,
                dialog=dialog_snap,
                topic_hint="game",
                skin=skin,
                duration_min=dur_min,
                brain=self.brain,
            )
            log("watch_mode 已自动静默归档陪看手帐（notes=%d, dur=%dmin）" % (len(notes_snap), dur_min))
        except Exception as e:
            log("watch_mode 自动归档手帐失败: %r" % (e,))

    def toggle_watch(self):
        return self.stop_watch() if self._watch_active else self.start_watch()

    def _grab_watch_image(self):
        if SANDBOX:
            import io
            from PIL import Image
            return Image.open(io.BytesIO(_sandbox_grab_backdrop_png()))
        return watch_mode.grab_screen_image()

    def _watch_loop(self):
        """陪看后台循环：仅在 _watch_active=True 时运行，退出即停（待机零消耗）。
        每次抓轻量化 64x36 灰度指纹并屏蔽 POYO 自身窗区，与上一参考帧比对；
        静止/微动直接跳过（零 JPEG 编码、零 API 请求）；仅当画面明显变化且
        超过冷却间隔才调 brain.watch_react，模型亦可回 SKIP 静默过滤。"""
        wcfg = self.cfg.get("watch") or {}
        poll_s = float(wcfg.get("poll_interval_s", 2.5) or 2.5)
        min_iv = float(wcfg.get("min_interval_s", 30.0) or 30.0)
        jump_iv = float(wcfg.get("jump_interval_s", 10.0) or 10.0)
        mad_th = float(wcfg.get("mad_threshold", 14.0) or 14.0)
        rat_th = float(wcfg.get("ratio_threshold", 0.22) or 0.22)
        jump_mad = float(wcfg.get("jump_mad", 32.0) or 32.0)
        jump_rat = float(wcfg.get("jump_ratio", 0.48) or 0.48)
        jpeg_q = min(62, int(wcfg.get("jpeg_quality", 62) or 62))

        # 等开启提示气泡落稳后再采样基准帧，防气泡自身触发变化
        if self._watch_stop.wait(1.2):
            return
        ref_sig, ref_mask = None, None
        try:
            img0 = self._grab_watch_image()
            rects0 = watch_mode.find_poyo_window_rects()
            ref_sig, ref_mask = watch_mode.compute_signature(img0, mask_rects=rects0)
        except Exception as e:
            log("watch_mode 基准帧采样失败: %r" % (e,))

        max_dur_s = float(wcfg.get("max_duration_s") if wcfg.get("max_duration_s") is not None else 7200.0)
        started_ts = time.time()
        last_call_ts = 0.0
        skip_streak = 0
        while not self._watch_stop.wait(poll_s):
            if not self._watch_active:
                break
            if max_dur_s > 0 and (time.time() - started_ts) >= max_dur_s:
                actual_min = max(1, int(round((time.time() - started_ts) / 60.0)))
                with self._watch_lock:
                    self._watch_active = False
                    self._watch_stop.set()
                    stats = dict(self._watch_stats)
                    notes_snap = list(self._watch_notes)
                    frames_snap = list(self._watch_frames)
                    dialog_snap = list(self._watch_dialog)
                if notes_snap or dialog_snap:
                    self._last_watch_notes = notes_snap
                    self._last_watch_frames = frames_snap
                    self._last_watch_dialog = dialog_snap
                    self._last_watch_dur_min = actual_min
                log("watch_mode 满时长自动休眠（防忘关省额度） dur_min=%d stats=%r" % (actual_min, stats))
                try:
                    self.push_watch_state(False)
                except Exception:
                    pass
                self.push_bubble("已经陪你看满 %d 分钟先歇会儿省额度，还想继续看随时喊「陪我看」～" % actual_min)
                if len(notes_snap) >= 2:
                    try:
                        self.push_journal_prompt({"notes_count": len(notes_snap), "topic": "game", "duration_min": actual_min})
                    except Exception:
                        pass
                self.push_activity("idle")
                break
            if self._busy or self._recorder is not None:
                continue
            try:
                img = self._grab_watch_image()
                rects = watch_mode.find_poyo_window_rects()
                cur_sig, cur_mask = watch_mode.compute_signature(img, mask_rects=rects)
            except Exception as e:
                log("watch_mode 抓帧失败: %r" % (e,))
                continue
            self._watch_stats["polls"] += 1
            if ref_sig is None:
                ref_sig, ref_mask = cur_sig, cur_mask
                self._watch_stats["skipped_static"] += 1
                continue
            mad, ratio = watch_mode.diff_signatures(ref_sig, cur_sig, ref_mask, cur_mask)
            now = time.time()
            elapsed = (now - last_call_ts) if last_call_ts > 0 else 9999.0
            is_jump = (mad >= jump_mad and ratio >= jump_rat)
            is_normal = watch_mode.is_significant_change(mad, ratio, mad_th, rat_th)
            is_keepalive = (elapsed >= 90.0 and mad >= 8.0 and ratio >= 0.12)
            if not (is_jump or is_normal or is_keepalive):
                self._watch_stats["skipped_static"] += 1
                continue
            eff_min_iv = max(min_iv, 45.0) if skip_streak >= 3 else min_iv
            if is_jump:
                if elapsed < jump_iv:
                    self._watch_stats["skipped_cooldown"] += 1
                    continue
            elif not is_keepalive:
                if elapsed < eff_min_iv:
                    self._watch_stats["skipped_cooldown"] += 1
                    continue

            # 画面确实有明显变化（或高能突变插队）且冷却已过：仅此时才编码 JPEG 并调模型
            brain = self.brain
            fn = getattr(brain, "watch_react", None) if brain is not None else None
            if fn is None:
                ref_sig, ref_mask = cur_sig, cur_mask
                continue
            try:
                jpeg = self._apply_privacy_mask_if_enabled(watch_mode.encode_jpeg(img, quality=jpeg_q))
            except Exception as e:
                log("watch_mode JPEG 编码失败: %r" % (e,))
                continue
            last_call_ts = now
            ref_sig, ref_mask = cur_sig, cur_mask
            self._watch_stats["model_calls"] += 1
            try:
                chat_ctx = self._build_chat_context()
                try:
                    react = fn(image_png=jpeg, recent_notes=self._watch_notes[-5:],
                               memory=self.memory, chat_context=chat_ctx)
                except TypeError:
                    react = fn(image_png=jpeg, recent_notes=self._watch_notes[-5:],
                               memory=self.memory)
            except Exception as e:
                log("watch_mode 模型调用失败: %r" % (e,))
                react = None
            if not self._watch_active:
                break
            react = _plain_text(react or "")
            if react:
                skip_streak = 0
                self._watch_notes.append(react)
                if len(self._watch_notes) > 40:
                    self._watch_notes = self._watch_notes[-40:]
                self._watch_dialog.append({"role": "assistant", "text": react[:200]})
                if len(self._watch_dialog) > 80:
                    self._watch_dialog = self._watch_dialog[-80:]
                if jpeg:
                    self._watch_frames.append(jpeg)
                    if len(self._watch_frames) > 9:
                        self._watch_frames = self._watch_frames[-9:]
                # 同步写进主对话滑动窗口（不污染 recent_qa 列表），让语音追问与陪看剧情无缝连贯
                with self._chat_lock:
                    self._chat_history.append({
                        "role": "assistant",
                        "text": "[陪看] " + react[:200],
                        "ts": time.time(),
                    })
                    self._chat_history = self._chat_history[-12:]
                self._watch_stats["reactions"] += 1
                tag = "JUMP" if is_jump else ("KEEP" if is_keepalive else "NORM")
                log("watch_mode[%s] 搭话 mad=%.1f ratio=%.2f -> %r" % (tag, mad, ratio, react[:60]))
                self.push_bubble(react)
                self.say(react)
            else:
                skip_streak += 1
                self._watch_stats["model_skips"] += 1
                log("watch_mode 变化 mad=%.1f ratio=%.2f -> SKIP (streak=%d)" % (mad, ratio, skip_streak))

    # ---------- POYO v1.1：分主题长期记忆 / 陪看手帐 / 自带网盘云存档 / 自定义 TTS
    def _sync_custom_tts(self):
        vcfg = self.cfg.get("voice") or {}
        audio_io.configure_custom_tts({
            "mode": vcfg.get("tts_mode") or "edge",
            "base_url": vcfg.get("tts_base_url") or "",
            "model": vcfg.get("tts_model") or "",
            "voice": vcfg.get("tts_voice") or "",
            "api_key_env": "POYO_TTS_API_KEY",
        })

    def set_memory_mode(self, mode="enabled", silent=False):
        want = "pure_sop" if str(mode or "").strip().lower() == "pure_sop" else "enabled"
        self.memory_mode = want
        self.cfg.setdefault("ui", {})["memory_mode"] = want
        try:
            self._save_config_disk()
        except Exception as e:
            log("set_memory_mode 落盘失败: %r" % (e,))
        if want == "pure_sop":
            self.memory = ""
        else:
            try:
                self.memory = self.mem_store.build_prompt_memory()
            except Exception:
                self.memory = ""
        try:
            self.push_memory_mode(want)
        except Exception:
            pass
        note = (
            self._tr(
                "已切入「纯净 SOP 模式」：已彻底隔离所有历史记忆并锁定写入，仅按当前角色卡与话术规则执行，防串味防污染！",
                "Pure SOP Mode ON: all long-term memories isolated & write-locked — following persona & SOP rules only.",
            )
            if want == "pure_sop"
            else self._tr(
                "已切回「记忆陪伴模式」：分主题长期记忆重新上线，继续越陪越懂你～",
                "Memory Companion Mode ON: topic memories restored!",
            )
        )
        if not silent:
            self.push_bubble(note)
            self.push_activity("idle")
        log("memory_mode -> %s" % want)
        return {"ok": True, "memory_mode": want, "note": note}

    def toggle_memory_mode(self):
        return self.set_memory_mode("enabled" if getattr(self, "memory_mode", "enabled") == "pure_sop" else "pure_sop")

    def _should_skip_uia(self, hwnd):
        """判定是否应对当前前台窗口跳过 UIA 控件树探测（纯视觉模式全局跳过；高敏 IM/游戏永久静默跳过）。"""
        if getattr(self, "control_mode", "hybrid_fast") == "pure_vision":
            return True
        if not hwnd:
            return True
        try:
            if is_wechat_window(hwnd):
                return True
            proc = (cw.window_process_name(hwnd) or "").strip().lower()
            if proc in ZERO_UIA_PROCS:
                return True
            is_g, _, _ = game_guard.detect_fullscreen_game(hwnd)
            if is_g:
                return True
        except Exception:
            pass
        return False

    def set_control_mode(self, mode="hybrid_fast", silent=False):
        want = "pure_vision" if str(mode or "").strip().lower() == "pure_vision" else "hybrid_fast"
        self.control_mode = want
        self.cfg.setdefault("ui", {})["control_mode"] = want
        try:
            self._save_config_disk()
        except Exception as e:
            log("set_control_mode 落盘失败: %r" % (e,))
        note = (
            self._tr(
                "已切换为「纯视觉模拟模式」：彻底关闭 UIA 控件树探测与注册表直开，全程看屏视觉坐标＋自然轨迹鼠标点击。",
                "Switched to Pure Vision mode: zero UIA probing & zero registry launch — pure screen vision + smooth mouse clicks.",
            )
            if want == "pure_vision"
            else self._tr(
                "已切换为「极速混合模式」：安全软件走毫秒秒开与 UIA 精准定位，微信/企微/QQ/钉钉/游戏仍保持零 UIA 静默保护。",
                "Switched to Hybrid Fast mode: instant app launch + UIA precision on safe apps (zero-UIA guard always on for IM & games).",
            )
        )
        if not silent:
            self.push_bubble(note)
            self.push_activity("idle")
        log("control_mode -> %s" % want)
        return {"ok": True, "control_mode": want, "note": note}

    def _on_memory_store_changed(self):
        if getattr(self, "memory_mode", "enabled") == "pure_sop":
            self.memory = ""
        else:
            try:
                self.memory = self.mem_store.build_prompt_memory()
            except Exception:
                pass
        self.cloud_sync.schedule_push()

    def _active_memory(self, question=""):
        if getattr(self, "memory_mode", "enabled") == "pure_sop":
            self.memory = ""
            return ""
        try:
            fg = cw.foreground_hwnd()
            proc = cw.window_process_name(fg) if fg else ""
        except Exception:
            proc = ""
        try:
            m = self.mem_store.build_prompt_memory(foreground_proc=proc, question=question)
            self.memory = m
            return m
        except Exception:
            return self.memory

    def _get_reminders_for_sync(self):
        try:
            from app import reminders as rem_mod
            return rem_mod.load_all()
        except Exception:
            return []

    def _apply_synced_profile(self, prof):
        if not isinstance(prof, dict) or prof.get("schema") != "poyo_profile_sync_v1":
            return
        if isinstance(prof.get("ui"), dict):
            self.cfg["ui"] = dict(prof["ui"])
        if isinstance(prof.get("hotkeys"), dict):
            self.cfg["hotkeys"] = dict(prof["hotkeys"])
        if isinstance(prof.get("macros"), list):
            self.cfg["macros"] = list(prof["macros"])
        if isinstance(prof.get("watch"), dict):
            self.cfg["watch"] = dict(prof["watch"])
        if isinstance(prof.get("voice"), dict):
            v = self.cfg.setdefault("voice", {})
            for k in ("edge_voice", "speak", "tts_mode", "tts_base_url", "tts_model", "tts_voice"):
                if k in prof["voice"]:
                    v[k] = prof["voice"][k]
            self._sync_custom_tts()
        if isinstance(prof.get("brain"), dict):
            bc = self.cfg.setdefault("brain", {})
            if prof["brain"].get("provider") in ("gemini", "deepseek", "openai_compat", "local"):
                bc["provider"] = prof["brain"]["provider"]
            if prof["brain"].get("mode") in ("fast", "deep", "auto"):
                bc["mode"] = prof["brain"]["mode"]
            if isinstance(prof["brain"].get("asr"), dict):
                a = bc.setdefault("asr", {})
                for k in ("mode", "base_url", "model"):
                    if k in prof["brain"]["asr"]:
                        a[k] = prof["brain"]["asr"][k]
            for pn, pv in (prof["brain"].get("providers") or {}).items():
                if isinstance(pv, dict):
                    dst = bc.setdefault("providers", {}).setdefault(pn, {})
                    for k in ("base_url", "fast_model", "deep_model", "vision_model"):
                        if pv.get(k) is not None:
                            dst[k] = pv[k]
        try:
            self._save_config_disk()
        except Exception:
            pass

    def _startup_cloud_sync(self):
        time.sleep(2.5)
        try:
            r = self.cloud_sync.sync_now()
            log("cloud_sync 启动拉取结果: %r" % (r.get("note"),))
            self.memory = self.mem_store.build_prompt_memory()
        except Exception as e:
            log("cloud_sync 启动拉取异常: %r" % (e,))

    def topics_list(self):
        return {"ok": True, "topics": self.mem_store.list_topics()}

    def topic_create(self, name, icon="📌", keywords=None):
        return self.mem_store.create_topic(name, icon=icon, keywords=keywords)

    def topic_update(self, tid, enabled=None, pinned=None, name=None, keywords=None):
        return self.mem_store.update_topic(tid, enabled=enabled, pinned=pinned, name=name, keywords=keywords)

    def topic_delete(self, tid):
        return self.mem_store.delete_topic(tid)

    def topic_add_item(self, topic_id, text, pinned=False):
        try:
            fg = cw.foreground_hwnd()
            proc = cw.window_process_name(fg) if fg else ""
        except Exception:
            proc = ""
        return self.mem_store.add_item(text, topic_id=topic_id, pinned=pinned, foreground_proc=proc)

    def topic_update_item(self, topic_id, idx, new_text=None, pinned=None):
        return self.mem_store.update_item(topic_id, idx, new_text=new_text, pinned=pinned)

    def topic_delete_item(self, topic_id, idx):
        return self.mem_store.delete_item(topic_id, idx)

    def topic_move_item(self, src_topic_id, idx, dst_topic_id):
        return self.mem_store.move_item(src_topic_id, idx, dst_topic_id)

    def topic_auto_sort(self):
        return self.mem_store.auto_sort_global()

    def topic_compress_preview(self, topic_id):
        return self.mem_store.preview_compress(topic_id, brain=self.brain)

    def topic_compress_apply(self, topic_id, merged_lines):
        return self.mem_store.apply_compress(topic_id, merged_lines)

    def create_watch_journal(self, topic_hint="game"):
        notes = list(self._watch_notes) if self._watch_notes else list(self._last_watch_notes)
        frames = list(self._watch_frames) if self._watch_frames else list(self._last_watch_frames)
        dialog = list(self._watch_dialog) if self._watch_dialog else list(self._last_watch_dialog)
        dur = self._last_watch_dur_min
        if not notes and not dialog:
            with self._chat_lock:
                dialog = [{"role": x.get("role") or "assistant", "text": x.get("text") or ""} for x in self._chat_history[-10:] if x.get("text")]
                notes = [x["text"] for x in dialog if x["role"] == "assistant"]
        if not notes and not dialog:
            msg = "还没有陪看或对话记录可以写手帐哦，先开一次「陪我看」或聊两句吧～"
            self.push_bubble(msg)
            self.push_activity("idle")
            return {"ok": False, "note": msg, "route": "journal_create"}
        cur_skin = str(((self.cfg.get("ui") or {}).get("skin") or "a1")).strip().lower()
        self.push_activity("thinking")
        self.push_bubble("正在帮你整理一页陪看小手帐…")
        r = self.journal_store.create_journal(
            notes=notes, frames=frames, brain=self.brain, topic_hint=topic_hint,
            duration_min=dur, dialog=dialog, skin=cur_skin,
        )
        if r.get("ok"):
            ent = r["entry"]
            msg = "手帐写好啦：《%s》！去后台「手帐本」可翻看、一键导长图或小红书 3:4 套图～" % ent.get("title")
            self.push_bubble(msg)
            self.push_activity("idle")
            r["note"] = msg
        else:
            self.push_bubble(r.get("note") or "写手帐失败")
            self.push_activity("error")
        r["route"] = "journal_create"
        return r

    def journals_list(self):
        return {"ok": True, "entries": self.journal_store.list_journals()}

    def journal_get(self, jid):
        ent = self.journal_store.get_journal(jid)
        if not ent:
            return {"ok": False, "note": "未找到该页手帐"}
        return {"ok": True, "entry": ent}

    def journal_update(self, jid, title=None, closing=None):
        return self.journal_store.update_journal(jid, title=title, closing=closing)

    def journal_delete(self, jid):
        return self.journal_store.delete_journal(jid)

    def journal_promote_memory(self, jid, pid):
        return self.journal_store.promote_pending_memory(jid, pid, self.mem_store)

    def _get_journal_prefs(self):
        jcfg = self.cfg.get("journal") or {}
        default_dir = os.path.join(computer_use.get_known_folder("Desktop"), "POYO手帐本")
        exp_dir = str(jcfg.get("export_dir") or "").strip() or default_dir
        try:
            wd = int(jcfg.get("postcard_weekday") if jcfg.get("postcard_weekday") is not None else 6)
        except Exception:
            wd = 6
        try:
            hr = int(jcfg.get("postcard_hour") if jcfg.get("postcard_hour") is not None else 21)
        except Exception:
            hr = 21
        return {
            "export_dir": exp_dir,
            "postcard_auto": bool(jcfg.get("postcard_auto", True)),
            "postcard_weekday": max(0, min(6, wd)),
            "postcard_hour": max(0, min(23, hr)),
            "postcard_last_week": str(jcfg.get("postcard_last_week") or ""),
        }

    def _journal_export_dir(self):
        d = self._get_journal_prefs()["export_dir"]
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            fb = computer_use.get_known_folder("Desktop")
            return fb if os.path.isdir(fb) else ROOT

    def journal_prefs_save(self, payload=None):
        p = payload if isinstance(payload, dict) else {}
        jcfg = self.cfg.setdefault("journal", {})
        if p.get("export_dir") is not None:
            jcfg["export_dir"] = str(p.get("export_dir") or "").strip()
        if p.get("postcard_auto") is not None:
            jcfg["postcard_auto"] = bool(p.get("postcard_auto"))
        if p.get("postcard_weekday") is not None:
            try:
                jcfg["postcard_weekday"] = max(0, min(6, int(p.get("postcard_weekday"))))
            except Exception:
                pass
        if p.get("postcard_hour") is not None:
            try:
                jcfg["postcard_hour"] = max(0, min(23, int(p.get("postcard_hour"))))
            except Exception:
                pass
        try:
            self._save_config_disk()
        except Exception:
            pass
        return {"ok": True, "journal_prefs": self._get_journal_prefs(), "note": "已保存手帐与明信片归档设置"}

    def journal_pick_export_dir(self):
        import subprocess
        ps = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$d.Description = '选择 POYO 手帐与每周明信片的固定保存目录'; "
            "if ($d.ShowDialog() -eq 'OK') { [Console]::Out.Write($d.SelectedPath) }"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-Command", ps],
                timeout=90, stderr=subprocess.DEVNULL, creationflags=0x08000000,
            ).decode("utf-8", errors="replace").strip()
            if out:
                self.journal_prefs_save({"export_dir": out})
                return {"ok": True, "export_dir": out, "journal_prefs": self._get_journal_prefs(),
                        "note": "已设置固定保存目录：" + out}
            return {"ok": False, "cancelled": True, "export_dir": self._get_journal_prefs()["export_dir"]}
        except Exception as e:
            return {"ok": False, "note": "打开目录选择框失败：" + str(e)}

    def journal_open_export_dir(self):
        d = self._journal_export_dir()
        if not SANDBOX:
            try:
                os.startfile(d)
            except Exception as e:
                return {"ok": False, "note": "打开保存目录失败：" + str(e)}
        return {"ok": True, "folder": d, "note": "已打开手帐保存目录"}

    def journal_export_png(self, jid, skin=None):
        eff_skin = skin if (skin and skin != "auto") else str(((self.cfg.get("ui") or {}).get("skin") or "a1")).strip().lower()
        r = self.journal_store.export_share_png(jid, out_dir=self._journal_export_dir(), skin=eff_skin)
        if r.get("ok") and r.get("path") and not SANDBOX:
            try:
                os.startfile(r["path"])
            except Exception:
                pass
        return r

    def journal_export_xhs(self, jid, skin=None):
        eff_skin = skin if (skin and skin != "auto") else str(((self.cfg.get("ui") or {}).get("skin") or "a1")).strip().lower()
        r = self.journal_store.export_xhs_cards(jid, out_dir=self._journal_export_dir(), skin=eff_skin)
        if r.get("ok") and r.get("folder") and not SANDBOX:
            try:
                os.startfile(r["folder"])
            except Exception:
                pass
        return r

    def cloud_sync_open_folder(self):
        folder = str(((self.cfg.get("cloud_sync") or {}).get("local_folder") or "")).strip()
        if not folder or not os.path.isdir(folder):
            return {"ok": False, "note": "尚未配置本地云存档目录或目录不存在"}
        if not SANDBOX:
            try:
                os.startfile(folder)
            except Exception as e:
                return {"ok": False, "note": "打开目录失败：" + str(e)}
        return {"ok": True, "folder": folder, "note": "已打开云存档目录"}

    def cloud_sync_status(self):
        return {"ok": True, "status": dict(self.cloud_sync.last_status)}

    def cloud_sync_now(self):
        r = self.cloud_sync.sync_now()
        try:
            self.memory = self.mem_store.build_prompt_memory()
        except Exception:
            pass
        return r

    def cloud_sync_pick_folder(self):
        """弹出 Windows 原生目录选择器，让用户一键选中坚果云/百度/阿里/OneDrive 同步目录。"""
        import subprocess
        ps = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$d.Description = '选择用于 POYO 云存档的网盘同步文件夹（如坚果云/OneDrive/百度同步盘）'; "
            "if ($d.ShowDialog() -eq 'OK') { [Console]::Out.Write($d.SelectedPath) }"
        )
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-STA", "-Command", ps],
                timeout=90, stderr=subprocess.DEVNULL,
                creationflags=0x08000000,
            ).decode("utf-8", errors="replace").strip()
            if out:
                return {"ok": True, "folder": out}
            return {"ok": False, "cancelled": True, "folder": ""}
        except Exception as e:
            return {"ok": False, "note": "打开目录选择框失败：" + str(e), "folder": ""}

    # ---------- POYO v1.1+ 新亮点统一接口（卡带生态 / 番茄钟明信片 / 生词本 / 场景快捷条 / 剪贴板识 Key）
    def _apply_poyo_card_patch(self, card_res):
        if not isinstance(card_res, dict) or not card_res.get("ok"):
            return {"ok": False, "note": "没有可应用的卡带"}
        patch = card_res.get("apply_patch") or {}
        card = card_res.get("card") or {}
        ui_p = patch.get("ui") or {}
        save_p = {}
        for k in ("skin", "shape", "icon_style", "theme", "persona", "memory_mode"):
            if k in ui_p:
                save_p[k] = dict(ui_p[k]) if isinstance(ui_p[k], dict) else ui_p[k]
        skill_p = str(patch.get("skill_prompt") or card.get("skill_prompt") or "").strip()
        if skill_p and isinstance(save_p.get("persona"), dict):
            base_cp = str(save_p["persona"].get("custom_prompt") or "").strip()
            if skill_p not in base_cp:
                save_p["persona"]["custom_prompt"] = ((base_cp + "\n" + skill_p).strip())[:1200]
        if save_p:
            self.save_settings(save_p)
        tseed = patch.get("topic_seed") or {}
        t_items = tseed.get("items") or []
        if t_items and save_p.get("memory_mode") != "pure_sop":
            tid = str(tseed.get("topic_id") or "daily").strip()
            tname = str(tseed.get("topic_name") or tid).strip()
            ticon = str(tseed.get("icon") or "📌").strip()
            existing_ids = {t.get("id") for t in self.mem_store.list_topics()}
            if tid not in existing_ids:
                cr = self.mem_store.create_topic(tname, icon=ticon, keywords=[tname], topic_id=tid)
                if isinstance(cr, dict) and cr.get("ok") and isinstance(cr.get("topic"), dict):
                    tid = cr["topic"].get("id") or tid
            for it in t_items[:8]:
                self.mem_store.add_item(str(it), topic_id=tid, pinned=False)
        nm = str(card.get("name") or "POYO 灵魂卡带")
        self.push_bubble(self._tr(
            f"咔哒！已吃下「{nm}」卡带，外观皮肤、性格与技能记忆全部同步就位啦～",
            f"Snap! Applied '{nm}' card — style, persona & starter memory are live!",
        ))
        return {"ok": True, "card": card, "note": f"已应用「{nm}」"}

    def poyo_card_apply(self):
        res = self._pending_poyo_card
        self._pending_poyo_card = None
        return self._apply_poyo_card_patch(res)

    def poyo_card_apply_starter(self, card_id=""):
        spec = poyo_card.get_starter_card(card_id)
        if not spec:
            return {"ok": False, "note": "未找到该内置样板卡"}
        norm = poyo_card.validate_and_normalize_card(spec)
        res = {
            "ok": True,
            "card": norm,
            "apply_patch": {
                "ui": {
                    "skin": norm["appearance"]["skin"],
                    "shape": norm["appearance"]["shape"],
                    "icon_style": norm["appearance"]["icon_style"],
                    "theme": {"preset": "custom", "color": norm["appearance"]["color"]},
                    "persona": {
                        "preset": norm["persona"]["mode"],
                        "custom_prompt": norm["persona"]["prompt"],
                    },
                },
                "topic_seed": norm.get("topic_seed") or {},
                "skill_prompt": norm.get("skill_prompt") or "",
            },
        }
        return self._apply_poyo_card_patch(res)

    def poyo_card_export_current(self):
        uicfg = self.cfg.get("ui") or {}
        theme = uicfg.get("theme") or {}
        persona = uicfg.get("persona") or {}
        desk = computer_use.get_known_folder("Desktop")
        if not os.path.isdir(desk):
            desk = ROOT
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = os.path.join(desk, f"POYO_搭子卡_{stamp}.poyo-card.png")
        skin_val = str(uicfg.get("skin") or "a1").strip().lower()
        if skin_val not in poyo_card.VALID_SKINS:
            skin_val = "a1"
        col_val = str(theme.get("color") or "#ff9ec0").strip()
        if not re.match(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$", col_val):
            col_val = "#ff9ec0"
        prompt_val = str(persona.get("custom_prompt") or "").strip() or "温柔简短大白话回复"
        spec = {
            "id": "custom_" + stamp,
            "name": "我的 POYO 专属搭子",
            "tagline": "拖到 POYO 悬浮球即可一键复刻我的皮肤与性格",
            "author": "POYO User",
            "tags": ["POYO", "桌面搭子"] if getattr(self, "memory_mode", "enabled") != "pure_sop" else ["POYO", "纯净SOP", "标准话术"],
            "badge_color": col_val,
            "memory_mode": getattr(self, "memory_mode", "enabled"),
            "appearance": {
                "skin": skin_val,
                "shape": str(uicfg.get("shape") or "paw").strip() or "paw",
                "icon_style": str(uicfg.get("icon_style") or "velvet_light").strip() or "velvet_light",
                "color": col_val,
            },
            "persona": {
                "mode": str(persona.get("preset") or "warm").strip() or "warm",
                "prompt": prompt_val,
            },
            "topic_seed": {"topic_id": "daily", "topic_name": "日常与兴趣", "icon": "🫧", "items": []},
        }
        try:
            r = poyo_card.export_card_png(spec, out_path)
            return {"ok": True, "path": r.get("path", out_path), "note": "已导出零泄密 .poyo-card 卡带图到桌面！"}
        except (poyo_card.CardSecurityError, poyo_card.CardFormatError) as e:
            return {"ok": False, "note": str(e)}

    def poyo_card_list_starters(self):
        return {"ok": True, "cards": poyo_card.list_starter_cards()}

    def focus_start(self, minutes=25):
        try:
            mins = max(5, min(120, int(minutes if minutes is not None else 25)))
        except (TypeError, ValueError):
            mins = 25
        res = self.focus_guard.start(duration_min=mins)
        st = res.get("status") if (isinstance(res, dict) and isinstance(res.get("status"), dict)) else self.focus_guard.status()
        self.push_focus_state(st)
        self.push_bubble(self._tr(
            f"🍅 专注番茄钟已开（{mins} 分钟 · 0 Token 摸鱼抓包守护中），我去安静陪你写东西啦～",
            f"🍅 Focus Pomodoro started ({mins}m · 0-Token distraction guard active)!",
        ))
        return {"ok": True, "status": st, "note": res.get("note", "") if isinstance(res, dict) else ""}

    def focus_stop(self):
        res = self.focus_guard.stop()
        st = res.get("status") if (isinstance(res, dict) and isinstance(res.get("status"), dict)) else self.focus_guard.status()
        self.push_focus_state(st)
        self.push_bubble(self._tr("专注番茄钟已结束，辛苦啦～", "Focus Pomodoro stopped."))
        return {"ok": True, "status": st, "note": res.get("note", "") if isinstance(res, dict) else ""}

    def focus_status(self):
        return {"ok": True, "status": self.focus_guard.status()}

    def weekly_postcard_export(self, auto=False):
        base_dir = os.path.dirname(self.cfg_path) if self.cfg_path else ROOT
        extra_stats = {}
        today_calls = 0
        try:
            u_sum = usage_store.get_summary()
            if isinstance(u_sum, dict):
                today_calls = sum(int((v or {}).get("today_calls") or 0) for v in u_sum.values())
                if today_calls > 0:
                    extra_stats["usage_today_calls"] = today_calls
        except Exception:
            pass
        # 空周防无聊：本周 0 互动 / 0 手帐 / 0 番茄时不生成空白卡片
        preview_st = focus_companion._collect_weekly_stats(base_dir)
        has_content = (
            int(preview_st.get("companions") or 0) > 0
            or int(preview_st.get("journal_pages") or 0) > 0
            or float(preview_st.get("focus_min") or 0) > 0
            or today_calls > 0
        )
        if not has_content:
            return {
                "ok": False,
                "empty": True,
                "note": "这周还没有陪伴记录哦，多聊几句或记一页手帐再来寄明信片吧～",
            }
        out_dir = self._journal_export_dir()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = os.path.join(out_dir, f"POYO_本周桌伴明信片_{stamp}.png")
        skin = str((self.cfg.get("ui") or {}).get("skin") or "a1")
        r = focus_companion.render_weekly_postcard(base_dir, out_path, skin=skin, stats=(extra_stats or None))
        if r.get("ok") and r.get("path") and (not auto) and (not SANDBOX):
            try:
                os.startfile(r["path"])
            except Exception:
                pass
        return {
            "ok": bool(r.get("ok")),
            "path": r.get("path", out_path),
            "note": "已保存本周桌伴明信片到「%s」！" % os.path.basename(out_dir),
        }

    def vocab_list(self):
        return {"ok": True, "words": self.vocab_store.list_words()}

    def vocab_add(self, term="", meaning="", example=""):
        r = self.vocab_store.add_word(term=term, meaning=meaning, example=example)
        card = r.get("card") if isinstance(r, dict) else None
        return {
            "ok": bool(r.get("ok")) if isinstance(r, dict) else False,
            "word": card,
            "card": card,
            "note": (r.get("note") or "") if isinstance(r, dict) else "",
            "words": self.vocab_store.list_words(),
        }

    def vocab_delete(self, wid=""):
        r = self.vocab_store.delete_word(wid)
        return {"ok": bool(r.get("ok")), "words": self.vocab_store.list_words()}

    def vocab_review(self, wid="", remembered=True):
        r = self.vocab_store.mark_reviewed(wid, remembered=bool(remembered))
        return {"ok": bool(r.get("ok")), "words": self.vocab_store.list_words()}

    def app_quick_actions(self):
        proc, title = "", ""
        try:
            fg = int(cw.foreground_hwnd() or 0)
            if fg and _is_window(fg):
                proc = cw.window_process_name(fg) or ""
                title = _window_title(fg) or ""
        except Exception:
            pass
        return app_aware.resolve_app_quick_actions(foreground_proc=proc, window_title=title, lang=self.lang)

    def clipboard_key_hint(self):
        try:
            txt = cw.get_clipboard_text() or ""
        except Exception:
            txt = ""
        det = app_aware.detect_clipboard_api_key(txt, lang=self.lang)
        if not det:
            return {"ok": True, "detected": False}
        return {"ok": True, **det}

    def clipboard_key_fill(self):
        """仅在用户亲自点击「一键填入」按钮时，把剪贴板里的合法 Key 返回给前端输入框（绝不写日志）。"""
        try:
            txt = (cw.get_clipboard_text() or "").strip()
        except Exception:
            txt = ""
        det = app_aware.detect_clipboard_api_key(txt, lang=self.lang)
        if not det:
            return {"ok": False, "note": "剪贴板里已没有有效 Key"}
        return {"ok": True, "key": txt, "hint_provider": det.get("hint_provider")}

    # ---------- 两态
    def collapse(self):
        self.ui_state = "dot"
        self.do_collapse()
        return {"ok": True, "ui_state": "dot"}

    def expand(self):
        self.ui_state = "bar"
        self.do_expand()
        return {"ok": True, "ui_state": "bar"}


def _sandbox_grab_backdrop_png():
    """沙箱看屏源：PrintWindow 抓图案窗（GDI 窗，离屏桌面上可渲染）。"""
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == "BuddyBackdrop":
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    if not found:
        raise RuntimeError("沙箱：找不到图案窗")
    hwnd = found[0]
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    hdc = user32.GetDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bmi = (ctypes.c_byte * (40 + 4 * w * h))()
    import struct
    struct.pack_into("IiiHH", bmi, 0, 40, w, -h, 1, 32)
    bits = ctypes.c_void_p()
    dib = ctypes.windll.gdi32.CreateDIBSection(hdc, bytes(bmi), 0, ctypes.byref(bits), None, 0)
    old = gdi32.SelectObject(mem, dib)
    user32.PrintWindow(hwnd, mem, 2)
    gdi32.SelectObject(mem, old)
    from PIL import Image
    img = Image.frombuffer("RGBA", (w, h), ctypes.string_at(bits, w * h * 4), "raw", "BGRA", 0, -1)
    # 实测修正（2026-12-21）：top-down DIB + flip=-1 会把画面上下颠倒
    # （图案窗彩条跑到下方、文字倒置，模型定位 y 轴随之翻转），转回来。
    img = img.transpose(Image.FLIP_TOP_BOTTOM)
    gdi32.DeleteObject(dib)
    gdi32.DeleteDC(mem)
    user32.ReleaseDC(hwnd, hdc)
    import io
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def _find_shell_hwnd():
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    found = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)

    def cb(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.startswith("小小爱桌面搭档"):
                found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else None


def _add_layered(hwnd):
    """给窗加 WS_EX_LAYERED（不调 UpdateLayeredWindow：窗体自身不绘制，
    让 DWM 背景材质从 WebView2 透明区透出——修形变体实验用）。"""
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    cur = user32.GetWindowLongW(wt.HWND(hwnd), -20)  # GWL_EXSTYLE
    user32.SetWindowLongW(wt.HWND(hwnd), -20, cur | 0x00080000)  # WS_EX_LAYERED


def _apply_accent(hwnd):
    """ACCENT 路线 acrylic（阿米三步之备选，与 DWMWA(38) 二选一）：
    ACCENT_ENABLE_ACRYLICBLURBEHIND=4，GradientColor AABBGGRR alpha=0x44。"""
    import ctypes.wintypes as wt

    class ACCENT_POLICY(ctypes.Structure):
        _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                    ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]

    class WINCOMPATTRDATA(ctypes.Structure):
        _fields_ = [("Attribute", ctypes.c_int),
                    ("Data", ctypes.POINTER(ACCENT_POLICY)),
                    ("SizeOfData", ctypes.c_size_t)]

    accent = ACCENT_POLICY()
    accent.AccentState = 4
    accent.AccentFlags = 2
    accent.GradientColor = 0x44FCF8FF
    data = WINCOMPATTRDATA()
    data.Attribute = 19  # WCA_ACCENT_POLICY
    data.Data = ctypes.pointer(accent)
    data.SizeOfData = ctypes.sizeof(accent)
    return ctypes.windll.user32.SetWindowCompositionAttribute(
        wt.HWND(hwnd), ctypes.byref(data))


def _apply_tint_region(hwnd, rgn):
    """只关掉按窗口矩形的系统 acrylic（DWMWA 38 -> NONE），不再上任何 DWM 染色。

    实测结论（2026-12-21 像素级取证）：分层窗上 DWMWA acrylic 的染色只认
    窗口矩形、不认 SetWindowRgn——窗口高 100 而胶囊只有 74 时，胶囊下方
    必然多出一条 26px 染色带，这就是虚边真凶；DwmEnableBlurBehindWindow
    在分层窗上又不生效（胶囊变实心白）。故磨砂改由页面内的「桌面快照
    模糊层」提供（见 main 内 _refresh_frost），形状由区域＋CSS 决定。
    rgn 参数保留仅为兼容调用点，本函数不使用。"""
    import ctypes.wintypes as wt
    dwm = ctypes.windll.dwmapi
    none = ctypes.c_int(1)  # DWMSBT_NONE
    dwm.DwmSetWindowAttribute(wt.HWND(hwnd), 38,
                                ctypes.byref(none), ctypes.sizeof(none))


def _apply_acrylic():
    """DWM 毛玻璃（已验配方）：扩边 -1 + backdrop=3(Acrylic)。返回回读值。
    BUDDY_FIX_VARIANT 变体（修形实验）：layered / accent / layered_accent。"""
    import ctypes.wintypes as wt
    hwnd = _find_shell_hwnd()
    if not hwnd:
        return None
    variant = os.environ.get("BUDDY_FIX_VARIANT", "base")
    # 定版配方（2026-12-21 实拍验死）：WS_EX_LAYERED 让窗体不绘制底色，
    # DWM acrylic 才能从 WebView2 透明区透出；无此步则窗体涂纯白盖死磨砂。
    try:
        _add_layered(hwnd)
    except Exception as e:
        log("layered 失败: %r" % (e,))
    if "accent" in variant:
        try:
            _apply_accent(hwnd)
            return "accent"
        except Exception as e:
            log("accent 失败: %r" % (e,))
            return None
    dwm = ctypes.windll.dwmapi

    class MARGINS(ctypes.Structure):
        _fields_ = [("cxLeftWidth", ctypes.c_int), ("cxRightWidth", ctypes.c_int),
                    ("cyTopHeight", ctypes.c_int), ("cyBottomHeight", ctypes.c_int)]

    margins = MARGINS(-1, -1, -1, -1)
    dwm.DwmExtendFrameIntoClientArea(wt.HWND(hwnd), ctypes.byref(margins))
    backdrop = ctypes.c_int(3)
    dwm.DwmSetWindowAttribute(wt.HWND(hwnd), 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop))
    readback = ctypes.c_int(-1)
    dwm.DwmGetWindowAttribute(wt.HWND(hwnd), 38, ctypes.byref(readback), ctypes.sizeof(readback))
    return readback.value


# ---------------------------------------------------------------- Composition 宿主后端
# 窗口归 C# 宿主；本进程的对外面：
#   GET  /app_shell_comp.html 等静态文件（ui_web 目录）
#   POST /api/<name>   页面桥（替代 pywebview js_api）：JSON {args:[...]}
#   GET  /events       SSE 推送（替代 evaluate_js）：data: {"fn","args"}
#   POST /ctl/<name>   沙箱调试口（BUDDY_CTL=1 才开，与旧宿主同规矩）

class UIStateStore:
    """页面状态快照（阿米 2026-12-23 修复代码一）：每次气泡/活动态
    更新都递增 seq 并存快照；前端 SSE 重连或看门狗触发时经
    /api/state 同步最新态，推送丢失也不会永久卡在思考中。
    收口顺序由调用方保证：先 update(bubble=答案) 再
    update(activity="idle")（ask 等主链路本来就是这个顺序）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self.seq = 0
        self.state = {"seq": 0, "activity": "idle", "bubble": "",
                      "updated_at": 0.0}

    def update(self, activity=None, bubble=None):
        with self._lock:
            self.seq += 1
            if activity is not None:
                self.state["activity"] = activity
            if bubble is not None:
                self.state["bubble"] = bubble
            self.state["seq"] = self.seq
            self.state["updated_at"] = time.time()
            return dict(self.state)

    def snapshot(self):
        with self._lock:
            return dict(self.state)


class _Push:
    """SSE 广播器：后端要调页面 window.buddySet*(...) 时从这里推。"""

    def __init__(self):
        self._clients = set()
        self._lock = threading.Lock()

    def register(self):
        import queue
        q = queue.Queue(maxsize=200)
        with self._lock:
            self._clients.add(q)
        return q

    def unregister(self, q):
        with self._lock:
            self._clients.discard(q)

    def push(self, fn, *args):
        msg = json.dumps({"fn": fn, "args": list(args)}, ensure_ascii=False)
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(msg)
            except Exception:
                pass


PUSH = _Push()


class _Bridge:
    """页面几何/状态回调（不是业务功能，是宿主接线）：
    页面布局管理器在每次尺寸/位置变化后调 ui_geometry，宿主只确认；
    拖动结束调 drag_ended，同样只确认；页面连上 SSE 后调 sync_state
    把静音/形态初值对齐（替代旧宿主 on_shown 的 push_speak）。"""

    def __init__(self, core):
        self.core = core

    def ui_geometry(self, mode=None):
        # 整改（2026-12-21 阿米路线 A）：全窗磨砂快照已砍，几何回调只确认。
        return {"ok": True, "mode": mode}

    def drag_ended(self):
        return {"ok": True}

    def sync_state(self):
        uicfg = (self.core.cfg.get("ui") or {})
        theme = dict(uicfg.get("theme") or {"preset": "strawberry", "color": "#ff9ec0"})
        skin = str(uicfg.get("skin") or "a1").strip().lower()
        shape = str(uicfg.get("shape") or "paw").strip().lower()
        if shape == "mochi":
            shape = "heart"
        icon_style = str(uicfg.get("icon_style") or "matte_light").strip().lower()
        if icon_style not in ("matte_light", "matte_dark", "velvet_light", "velvet_dark", "pop_ink"):
            icon_style = "matte_light"
        bcfg = self.core.cfg.get("brain") or {}
        prov = str(bcfg.get("provider") or "gemini").strip().lower()
        p_entry = (bcfg.get("providers") or {}).get(prov) or {}
        def_envs = {"gemini": "GEMINI_API_KEY", "deepseek": "DEEPSEEK_API_KEY", "openai_compat": "OPENAI_API_KEY"}
        env_name = str(p_entry.get("api_key_env") or def_envs.get(prov, "")).strip()
        needs_key = (prov != "local") and bool(env_name) and (not usage_store.has_api_key(env_name))
        hk = self.core.cfg.get("hotkeys") or {}
        return {"ok": True, "speak": self.core.speak_on,
                "ui_state": self.core.ui_state, "theme": theme, "skin": skin,
                "shape": shape, "icon_style": icon_style,
                "lang": self.core.lang, "lang_pref": self.core.lang_pref,
                "bubble_font_size": max(11, min(18, int(uicfg.get("bubble_font_size") or 13))),
                "bubble_auto_close_s": max(0, min(180, int(uicfg.get("bubble_auto_close_s") if uicfg.get("bubble_auto_close_s") is not None else 20))),
                "bubble_auto_close_game_only": bool(uicfg.get("bubble_auto_close_game_only", False)),
                "bubble_pos_mode": str(uicfg.get("bubble_pos_mode") or "smart").strip().lower(),
                "ui_sfx": bool(uicfg.get("ui_sfx", True)),
                "memory_mode": getattr(self.core, "memory_mode", "enabled"),
                "control_mode": getattr(self.core, "control_mode", "hybrid_fast"),
                "needs_key_setup": needs_key,
                "game_companion": bool(self.core.game_companion),
                "watch_active": bool(self.core._watch_active),
                "focus_active": bool(self.core.focus_guard.status().get("active")),
                "hotkeys": {
                    "start_key": hk.get("start_key") or "F9",
                    "stop_key": hk.get("stop_key") or "F10",
                    "doodle_key": hk.get("doodle_key") or "CommandOrControl+Shift+D",
                    "magic_key": hk.get("magic_key") or "CommandOrControl+Shift+Q",
                }}

    def ui_set_input(self, open_=True):
        """仅沙箱驱动用：把页面的输入行开/关推过去（生产无此入口）。"""
        PUSH.push("buddySetInput", bool(open_))
        return {"ok": True, "open": bool(open_)}

    def ui_clear_bubble(self):
        """仅沙箱驱动用：清掉页面气泡，便于几何测量。"""
        PUSH.push("buddySetBubble", "")
        return {"ok": True}

    def ui_set_bubble(self, text=""):
        """仅沙箱驱动用：直接给页面推一条气泡（验阴影/几何，不经大脑）。"""
        PUSH.push("buddySetBubble", text or "")
        return {"ok": True, "len": len(text or "")}


def _api_lookup(core, bridge, name):
    table = {
        "ping": lambda *a: core.ping(),
        "system_resume": lambda *a: core.on_system_resume(),
        "ptt_toggle": lambda *a: core.ptt_toggle(),
        "ptt_start": lambda *a: core.ptt_start(),
        "ptt_stop": lambda *a: core.ptt_stop(),
        "ptt_retry": lambda *a: core.ptt_retry(),
        "ask_ui": lambda *a: core.ask_ui(),
        "toggle_speak": lambda *a: core.toggle_speak(),
        "tts_test": lambda *a: core.tts_test(
            a[0] if len(a) > 0 else None,
            a[1] if len(a) > 1 else None,
        ),
        "type_submit": lambda *a: core.type_input(a[0] if a else ""),
        "input_mode": lambda *a: core.input_mode(bool(a[0]) if a else False),
        "point_at": lambda *a: core.point_at(a[0] if a else ""),
        "cancel": lambda *a: core.cancel(),
        "collapse": lambda *a: core.collapse(),
        "expand": lambda *a: core.expand(),
        "ui_geometry": lambda *a: bridge.ui_geometry(a[0] if a else None),
        "drag_ended": lambda *a: bridge.drag_ended(),
        "sync_state": lambda *a: bridge.sync_state(),
        "state": lambda *a: core.ui_store.snapshot(),
        "clear_bubble": lambda *a: (setattr(core, "_attached_file", None), setattr(core, "_magic_sel", None), core.ui_store.update(bubble="", activity="idle"), {"ok": True})[3],
        "doodle_toggle": lambda *a: core.toggle_doodle(a[0] if a else None),
        "watch_start": lambda *a: core.start_watch(),
        "watch_stop": lambda *a: core.stop_watch(),
        "watch_toggle": lambda *a: core.toggle_watch(),
        "watch_status": lambda *a: core.watch_status(),
        "game_quiet_status": lambda *a: core.game_quiet_status(),
        "game_companion_toggle": lambda *a: core.toggle_game_companion(),
        "game_companion_set": lambda *a: core.set_game_companion(bool(a[0]) if a else False),
        "game_companion_status": lambda *a: core.game_companion_status(),
        "task_confirm": lambda *a: core.confirm_desktop_task(),
        "task_cancel": lambda *a: core.cancel_desktop_task(),
        "clear_context": lambda *a: core.clear_chat_history(),
        "macro_run": lambda *a: core.run_macro(core._match_macro(a[0] if a else "")),
        "settings_get": lambda *a: core.get_settings(),
        "settings_save": lambda *a: core.save_settings(a[0] if a else {}),
        "settings_reset": lambda *a: core.reset_settings(),
        "set_lang": lambda *a: core.set_lang(a[0] if a else "auto"),
        "settings_open_ui": lambda *a: (PUSH.push("buddyOpenSettings"), {"ok": True})[1],
        "settings_close_ui": lambda *a: (PUSH.push("buddyCloseSettings"), {"ok": True})[1],
        "settings_tab_ui": lambda *a: (PUSH.push("buddySettingsTab", str(a[0] if a else "brain")), {"ok": True})[1],
        "system_specs": lambda *a: core.detect_system_specs(),
        "local_asr_status": lambda *a: core.local_asr_status(),
        "local_asr_download": lambda *a: core.local_asr_download(),
        "local_asr_cancel": lambda *a: core.local_asr_cancel(),
        "local_asr_warmup": lambda *a: core.local_asr_warmup(),
        "local_asr_unload": lambda *a: core.local_asr_unload(),
        "local_asr_test": lambda *a: core.local_asr_test(),
        "local_asr_uninstall": lambda *a: core.local_asr_uninstall(),
        "models_list": lambda *a: core.list_provider_models(
            a[0] if len(a) > 0 else None,
            a[1] if len(a) > 1 else None,
            a[2] if len(a) > 2 else None),
        "quota_check": lambda *a: core.check_provider_quota(
            a[0] if len(a) > 0 else None, a[1] if len(a) > 1 else None,
            a[2] if len(a) > 2 else None, a[3] if len(a) > 3 else None),
        "open_safe_url": lambda *a: core.open_safe_url(a[0] if a else ""),
        "memory_list": lambda *a: core.memory_list(),
        "memory_add": lambda *a: core.memory_add(a[0] if a else ""),
        "memory_update": lambda *a: core.memory_update(
            a[0] if len(a) > 0 else -1, a[1] if len(a) > 1 else ""),
        "memory_delete": lambda *a: core.memory_delete(a[0] if a else -1),
        "reminders_list": lambda *a: core.reminders_list(),
        "reminders_add": lambda *a: core.reminders_add(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else ""),
        "reminders_delete": lambda *a: core.reminders_delete(a[0] if a else ""),
        "reminders_ack": lambda *a: core.reminders_ack(a[0] if a else ""),
        "reminders_snooze": lambda *a: core.reminders_snooze(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else 5),
        "reminders_test_popup": lambda *a: core.reminders_test_popup(),
        "audio_devices": lambda *a: core.audio_devices(),
        "recent_list": lambda *a: core.recent_list(),
        "recent_clear": lambda *a: core.recent_clear(),
        "attach_file": lambda *a: core.attach_file(a[0] if a else ""),
        "ask_attached": lambda *a: core.ask_attached(a[0] if a else ""),
        "clear_attached": lambda *a: core.clear_attached(),
        "copy_text": lambda *a: core.copy_text(a[0] if a else ""),
        "paste_bubble_text": lambda *a: core.paste_bubble_text(a[0] if a else ""),
        "roster_list": lambda *a: core.roster_list(),
        "roster_delete": lambda *a: core.roster_delete(a[0] if a else ""),
        "roster_clear": lambda *a: core.roster_clear(),
        "selection_magic_trigger": lambda *a: core.selection_magic_trigger(),
        "selection_magic_run": lambda *a: core.selection_magic_run(a[0] if a else "explain"),
        "topics_list": lambda *a: core.topics_list(),
        "topic_create": lambda *a: core.topic_create(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else "📌",
            a[2] if len(a) > 2 else None),
        "topic_update": lambda *a: core.topic_update(
            a[0] if len(a) > 0 else "",
            enabled=a[1] if len(a) > 1 else None,
            pinned=a[2] if len(a) > 2 else None,
            name=a[3] if len(a) > 3 else None,
            keywords=a[4] if len(a) > 4 else None),
        "topic_delete": lambda *a: core.topic_delete(a[0] if a else ""),
        "topic_add_item": lambda *a: core.topic_add_item(
            a[0] if len(a) > 0 else None, a[1] if len(a) > 1 else "",
            bool(a[2]) if len(a) > 2 else False),
        "topic_update_item": lambda *a: core.topic_update_item(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else -1,
            new_text=a[2] if len(a) > 2 else None,
            pinned=a[3] if len(a) > 3 else None),
        "topic_delete_item": lambda *a: core.topic_delete_item(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else -1),
        "topic_move_item": lambda *a: core.topic_move_item(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else -1,
            a[2] if len(a) > 2 else "global"),
        "topic_auto_sort": lambda *a: core.topic_auto_sort(),
        "topic_compress_preview": lambda *a: core.topic_compress_preview(a[0] if a else ""),
        "topic_compress_apply": lambda *a: core.topic_compress_apply(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else []),
        "journals_list": lambda *a: core.journals_list(),
        "journal_get": lambda *a: core.journal_get(a[0] if a else ""),
        "journal_update": lambda *a: core.journal_update(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else None,
            a[2] if len(a) > 2 else None),
        "journal_create": lambda *a: core.create_watch_journal(a[0] if a else "game"),
        "journal_delete": lambda *a: core.journal_delete(a[0] if a else ""),
        "journal_promote_memory": lambda *a: core.journal_promote_memory(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else ""),
        "journal_export_png": lambda *a: core.journal_export_png(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else None),
        "journal_export_xhs": lambda *a: core.journal_export_xhs(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else None),
        "journal_prefs_save": lambda *a: core.journal_prefs_save(a[0] if a else {}),
        "journal_pick_export_dir": lambda *a: core.journal_pick_export_dir(),
        "journal_open_export_dir": lambda *a: core.journal_open_export_dir(),
        "sop_cards_list": lambda *a: core.sop_cards_list(),
        "sop_card_select": lambda *a: core.sop_card_select(a[0] if a else ""),
        "sop_card_save": lambda *a: core.sop_card_save(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else "", a[2] if len(a) > 2 else ""),
        "sop_card_delete": lambda *a: core.sop_card_delete(a[0] if a else ""),
        "cloud_sync_status": lambda *a: core.cloud_sync_status(),
        "cloud_sync_now": lambda *a: core.cloud_sync_now(),
        "cloud_sync_pick_folder": lambda *a: core.cloud_sync_pick_folder(),
        "cloud_sync_open_folder": lambda *a: core.cloud_sync_open_folder(),
        "poyo_card_apply": lambda *a: core.poyo_card_apply(),
        "poyo_card_apply_starter": lambda *a: core.poyo_card_apply_starter(a[0] if a else ""),
        "poyo_card_export_current": lambda *a: core.poyo_card_export_current(),
        "poyo_card_list_starters": lambda *a: core.poyo_card_list_starters(),
        "focus_start": lambda *a: core.focus_start(a[0] if a else 25),
        "focus_stop": lambda *a: core.focus_stop(),
        "focus_status": lambda *a: core.focus_status(),
        "set_memory_mode": lambda *a: core.set_memory_mode(a[0] if a else "enabled"),
        "toggle_memory_mode": lambda *a: core.toggle_memory_mode(),
        "set_control_mode": lambda *a: core.set_control_mode(a[0] if a else "hybrid_fast"),
        "weekly_postcard_export": lambda *a: core.weekly_postcard_export(),
        "vocab_list": lambda *a: core.vocab_list(),
        "vocab_add": lambda *a: core.vocab_add(
            a[0] if len(a) > 0 else "", a[1] if len(a) > 1 else "", a[2] if len(a) > 2 else ""),
        "vocab_delete": lambda *a: core.vocab_delete(a[0] if a else ""),
        "vocab_review": lambda *a: core.vocab_review(
            a[0] if len(a) > 0 else "", bool(a[1]) if len(a) > 1 else True),
        "app_quick_actions": lambda *a: core.app_quick_actions(),
        "clipboard_key_hint": lambda *a: core.clipboard_key_hint(),
        "clipboard_key_fill": lambda *a: core.clipboard_key_fill(),
    }
    return table.get(name)


def _serve_comp(core_ref, bridge_ref):
    import functools
    import http.server
    import queue as _queue

    class Handler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/journal_img/"):
                import re as _re
                rel = self.path.split("?")[0][len("/journal_img/"):].lstrip("/")
                if ".." in rel or not _re.match(r"^[0-9]{4}-[0-9]{2}/assets/[a-zA-Z0-9._-]+\.(jpg|jpeg|png)$", rel):
                    self.send_error(404)
                    return
                jdir = getattr(getattr(core_ref[0], "journal_store", None), "dir", None) or os.path.join(ROOT, "journals")
                fpath = os.path.join(jdir, rel.replace("/", os.sep))
                if not os.path.isfile(fpath):
                    self.send_error(404)
                    return
                try:
                    with open(fpath, "rb") as f:
                        blob = f.read()
                    mime = "image/png" if rel.lower().endswith(".png") else "image/jpeg"
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(blob)))
                    self.send_header("Cache-Control", "max-age=3600")
                    self.end_headers()
                    self.wfile.write(blob)
                except Exception:
                    self.send_error(500)
                return
            if self.path.startswith("/tts_audio/"):
                import re as _re
                fname = os.path.basename(self.path.split("?")[0][len("/tts_audio/"):])
                if not _re.match(r"^[a-zA-Z0-9._-]+\.(mp3|wav)$", fname):
                    self.send_error(404)
                    return
                fpath = os.path.join(ROOT, "logs", "tmp", fname)
                if not os.path.isfile(fpath):
                    self.send_error(404)
                    return
                try:
                    with open(fpath, "rb") as f:
                        blob = f.read()
                    mime = "audio/wav" if fname.endswith(".wav") else "audio/mpeg"
                    self.send_response(200)
                    self.send_header("Content-Type", mime)
                    self.send_header("Content-Length", str(len(blob)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(blob)
                except Exception:
                    self.send_error(500)
                return
            if self.path.startswith("/api/state"):
                # 状态快照（阿米修复代码一）：与 POST /api/state 同体，
                # 前端断线同步走哪条都能拿到 {seq, activity, bubble}
                body = json.dumps({"ok": True,
                                   "result": core_ref[0].ui_store.snapshot()},
                                  ensure_ascii=False)
                return self._json(body)
            if self.path.startswith("/events"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q = PUSH.register()
                try:
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            self.wfile.write(
                                ("data: %s\n\n" % msg).encode("utf-8"))
                        except _queue.Empty:
                            self.wfile.write(b": hb\n\n")
                        self.wfile.flush()
                except Exception:
                    pass
                finally:
                    PUSH.unregister(q)
                return
            return super().do_GET()

        def do_POST(self):
            if self.path.startswith("/ctl/"):
                if not CTL_ON:
                    self.send_error(403)
                    return
                name = self.path[len("/ctl/"):].split("?")[0]
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    args = json.loads(self.rfile.read(length) or b"{}") if length else {}
                except Exception:
                    args = {}
                core = core_ref[0]
                if name.startswith("ui_"):
                    fn = getattr(bridge_ref[0], name, None)
                else:
                    fn = getattr(core, name, None) if not name.startswith("_") else None
                if fn is None:
                    self.send_error(404)
                    return
                try:
                    result = fn(**args)
                    body = json.dumps({"ok": True, "result": result},
                                      ensure_ascii=False)
                except Exception as e:
                    log("ctl %s 失败: %r" % (name, e))
                    body = json.dumps({"ok": False, "error": repr(e)},
                                      ensure_ascii=False)
                return self._json(body)
            if self.path.startswith("/api/"):
                name = self.path[len("/api/"):].split("?")[0]
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                    payload = json.loads(self.rfile.read(length) or b"{}") if length else {}
                    if not isinstance(payload, dict):
                        payload = {}
                    raw_args = payload.get("args")
                    if raw_args is None:
                        args = []
                    elif isinstance(raw_args, list):
                        args = raw_args
                    else:
                        args = [raw_args]
                except Exception:
                    args = []
                fn = _api_lookup(core_ref[0], bridge_ref[0], name)
                if fn is None:
                    self.send_error(404)
                    return
                try:
                    result = fn(*args)
                    body = json.dumps({"ok": True, "result": result},
                                      ensure_ascii=False)
                except Exception as e:
                    # 报错全文只进日志；页面只收到人话（二轮硬标准·阿米一②）
                    log("api %s 失败: %r" % (name, e))
                    body = json.dumps({"ok": False, "error": "处理失败，请再试一次"},
                                      ensure_ascii=False)
                return self._json(body)
            self.send_error(404)

        def _json(self, body):
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    handler = functools.partial(Handler, directory=HERE)
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return port


def main():
    import subprocess

    cfg_path = os.environ.get("BUDDY_CONFIG_PATH") or None
    core = BuddyCore(cfg_path)
    core_ref = [core]
    bridge = _Bridge(core)
    port = _serve_comp(core_ref, [bridge])
    pf = os.environ.get("BUDDY_PORT_FILE", "")
    if pf:
        with open(pf, "w", encoding="utf-8") as f:
            f.write(str(port))

    # 推送接线：业务核心只认回调，推送走 SSE（页面 shim 分发到 buddySet*）
    # 气泡出口统一过白名单拦截：原始倾倒只进日志，绝不上气泡（阿米一②）。
    def _push_bubble(text):
        g = _bubble_guard(text or "")
        snap = core.ui_store.update(bubble=g)
        PUSH.push("buddySetBubble", g, snap["seq"])

    def _push_activity(mode):
        snap = core.ui_store.update(activity=mode or "idle")
        PUSH.push("buddySetActivity", mode or "idle", snap["seq"])

    core.push_bubble = _push_bubble
    core.push_retry = lambda avail: PUSH.push("buddySetRetry", bool(avail))
    core.push_recording = lambda on: PUSH.push("buddySetRecording", bool(on))
    core.push_activity = _push_activity
    core.push_speak = lambda on: PUSH.push("buddySetSpeak", bool(on))
    core.push_game_quiet = lambda active, reason="": PUSH.push(
        "buddySetGameQuiet", bool(active), reason or "")
    core.push_game_companion = lambda active: PUSH.push(
        "buddySetGameCompanion", bool(active))
    core.push_watch_state = lambda active: PUSH.push(
        "buddySetWatch", bool(active))
    core.push_stealth_capture = lambda active: PUSH.push(
        "buddySetStealthCapture", bool(active))
    core.push_ui_sfx = lambda active: PUSH.push(
        "buddySetUiSfx", bool(active))
    audio_io.set_playback_sink(
        play_fn=lambda fname, gen, seq, dev: PUSH.push(
            "buddyPlayTtsAudio",
            {"url": "/tts_audio/" + fname, "gen": gen, "seq": seq, "device": dev or ""},
        ),
        stop_fn=lambda: PUSH.push("buddyStopTtsAudio"),
        has_clients_fn=lambda: len(PUSH._clients) > 0,
    )
    core.push_reload_hotkeys = lambda hk: PUSH.push("buddyReloadHotkeys", hk or {})
    core.push_theme = lambda theme: PUSH.push("buddySetTheme", theme or {})
    core.push_skin = lambda skin: PUSH.push("buddySetSkin", skin or "a1")
    core.push_shape = lambda shape: PUSH.push("buddySetShape", shape or "paw")
    core.push_icon_style = lambda style: PUSH.push("buddySetIconStyle", style or "matte_light")
    core.push_bubble_font_size = lambda sz: PUSH.push("buddySetBubbleFontSize", int(sz or 13))
    core.push_bubble_auto_close = lambda sec, game_only: PUSH.push(
        "buddySetAutoClose", int(sec if sec is not None else 20), bool(game_only))
    core.push_bubble_pos_mode = lambda mode: PUSH.push(
        "buddySetBubblePosMode", str(mode or "smart"))
    core.push_lang = lambda lang: PUSH.push("buddySetLang", lang or "zh-CN")
    core.push_task_active = lambda active, label="": PUSH.push(
        "buddySetTaskActive", bool(active), label or "")
    core.push_task_progress = lambda info: PUSH.push(
        "buddySetTaskProgress", info or {})
    core.push_attached_file = lambda info: PUSH.push(
        "buddyShowAttachedFile", info)
    core.push_selection_magic = lambda info: PUSH.push(
        "buddyShowSelectionMagic", info or {})
    core.push_journal_prompt = lambda info: PUSH.push(
        "buddyPromptJournal", info or {})
    core.push_poyo_card = lambda info: PUSH.push(
        "buddyShowPoyoCard", info or {})
    core.push_focus_state = lambda st: PUSH.push(
        "buddySetFocus", st or {})
    core.push_memory_mode = lambda mode: PUSH.push(
        "buddySetMemoryMode", str(mode or "enabled"))
    usage_store.set_usage_listener(lambda u: PUSH.push("buddyUsageUpdated", u or {}))
    core.do_collapse = lambda: PUSH.push("buddySetState", "dot")
    core.do_expand = lambda: PUSH.push("buddySetState", "bar")
    # 输入行显隐与几何由页面布局管理器自管（新宿主无 fit 概念），这里只确认
    core.do_input = lambda open_: None

    # 目标窗哨兵 + 游戏全屏自动闭嘴哨兵（二期①，同线程 0.4s 复用前台检测，零额外开销）
    def _watch_fg():
        import ctypes.wintypes as wt
        user32 = ctypes.windll.user32
        safety_cfg = core.cfg.get("safety") or {}
        extra_procs = safety_cfg.get("game_processes") or []
        extra_titles = safety_cfg.get("game_titles") or []
        non_game_streak = 0
        parent_pid = 0
        try:
            parent_pid = int(os.environ.get("BUDDY_PARENT_PID") or "0")
        except Exception:
            parent_pid = 0
        k32 = ctypes.windll.kernel32
        while True:
            try:
                # 父进程（Poyo.exe）被强杀时自动清理退出，杜绝孤儿 pythonw 残留占麦克风/内存
                if parent_pid > 0:
                    hp = k32.OpenProcess(0x1000, False, parent_pid)  # PROCESS_QUERY_LIMITED_INFORMATION
                    if not hp:
                        os._exit(0)
                    ec = wt.DWORD(0)
                    ok_ec = k32.GetExitCodeProcess(hp, ctypes.byref(ec))
                    k32.CloseHandle(hp)
                    if ok_ec and ec.value != 259:  # STILL_ACTIVE
                        os._exit(0)
                fg = cw.foreground_hwnd()
                if fg:
                    n = user32.GetWindowTextLengthW(wt.HWND(fg))
                    title = ""
                    if n:
                        buf = ctypes.create_unicode_buffer(n + 1)
                        user32.GetWindowTextW(wt.HWND(fg), buf, n + 1)
                        title = buf.value
                    fg_proc = (cw.window_process_name(fg) or "").lower()
                    if (fg_proc not in core._OWN_PROCS
                            and not title.startswith(core._OWN_TITLE_PREFIXES)
                            and not cw.is_blocked_window(fg)[0]):
                        core.last_target_hwnd = int(fg)
                    is_gfs, g_reason, _g_info = game_guard.detect_fullscreen_game(
                        fg, extra_game_procs=extra_procs,
                        extra_game_titles=extra_titles)
                    if core.game_companion:
                        # 安全游戏陪玩模式下不进入自动闭嘴，保持热键与免热键语音唤醒畅通
                        non_game_streak = 0
                        if core.game_quiet:
                            core.set_game_quiet(False)
                    elif is_gfs:
                        non_game_streak = 0
                        if not core.game_quiet:
                            core.set_game_quiet(True, g_reason)
                    elif core.game_quiet:
                        non_game_streak += 1
                        # 连续 2 次（~0.8s）确认已离开全屏游戏再恢复热键，防切图闪烁抖动
                        if non_game_streak >= 2:
                            core.set_game_quiet(False)
                            non_game_streak = 0
                elif core.game_quiet:
                    non_game_streak += 1
                    if non_game_streak >= 2:
                        core.set_game_quiet(False)
                        non_game_streak = 0
            except Exception:
                pass
            time.sleep(0.4)

    threading.Thread(target=_watch_fg, daemon=True).start()

    # 提醒到点哨兵：双保险——① 轮询 reminders.json 中已到点的 pending 条目直接精准触发；
    # ② 同步兜底消费 app/remind_action.py 写入的 fired_<id>.flag，确保离线补报与完整正文不丢。
    def _watch_reminders():
        from app import reminders as rem_mod
        while True:
            try:
                now_dt = datetime.now()
                ddir = rem_mod.data_dir()
                items = rem_mod.load_all()
                by_id = {str(it.get("id") or ""): it for it in items if isinstance(it, dict)}
                dirty = False
                to_fire = []

                # 1. 直接触发 reminders.json 中到点的 pending 条目（秒级精准，不依赖 schtasks 区域格式）
                for it in items:
                    if not isinstance(it, dict) or it.get("status") != "pending":
                        continue
                    try:
                        due = rem_mod.parse_when(it.get("when"))
                    except Exception:
                        continue
                    if due <= now_dt:
                        fired_when = it.get("when") or ""
                        dirty = True
                        to_fire.append({
                            "id": it.get("id") or "",
                            "content": it.get("content") or "到点提醒啦",
                            "when": fired_when,
                        })
                        if int(it.get("repeat_minutes") or 0) > 0:
                            rem_mod.reschedule_recurring(it, now_dt)
                            log("reminder 循环提醒已自动排下一次: %s -> %s" % (it.get("content"), it.get("when")))
                        else:
                            it["status"] = "fired"
                            it["fired_at"] = now_dt.isoformat(timespec="seconds")
                        fp_dup = os.path.join(ddir, "fired_%s.flag" % (it.get("id") or ""))
                        if os.path.exists(fp_dup):
                            try:
                                os.remove(fp_dup)
                            except Exception:
                                pass
                if dirty:
                    rem_mod.save_all(items)

                # 2. 兜底消费 plan-task 写下的 fired_<id>.flag（离线到点补报）
                if os.path.isdir(ddir):
                    fired_ids = {x.get("id") for x in to_fire}
                    for fn in os.listdir(ddir):
                        if not (fn.startswith("fired_") and fn.endswith(".flag")):
                            continue
                        fp = os.path.join(ddir, fn)
                        rid = fn[len("fired_"):-len(".flag")]
                        info = None
                        try:
                            with open(fp, "r", encoding="utf-8") as f:
                                parsed = json.load(f)
                            if isinstance(parsed, dict) and parsed.get("content"):
                                info = parsed
                        except Exception:
                            info = None
                        try:
                            os.remove(fp)
                        except Exception:
                            pass
                        if rid in fired_ids:
                            continue
                        if not info:
                            src = by_id.get(rid) or {}
                            info = {
                                "id": rid,
                                "content": src.get("content") or "到点提醒啦",
                                "when": src.get("when") or "",
                            }
                        to_fire.append(info)

                for info in to_fire:
                    rid = info.get("id") or ""
                    log("reminder 到点触发 id=%s content=%r" % (rid, str(info.get("content", ""))[:40]))
                    PUSH.push("buddyShowReminder", info)
                    if core.speak_on and info.get("content"):
                        try:
                            core.say("提醒你一下：" + str(info.get("content")))
                        except Exception:
                            pass
                # 3. 零 Token 专注番茄钟摸鱼抓包 & 艾宾浩斯生词轻复习（纯本地零消耗）
                try:
                    fg_hwnd = int(cw.foreground_hwnd() or 0)
                    fg_proc = cw.window_process_name(fg_hwnd) if (fg_hwnd and _is_window(fg_hwnd)) else ""
                    fg_title = _window_title(fg_hwnd) if (fg_hwnd and _is_window(fg_hwnd)) else ""
                    fev = core.focus_guard.tick(foreground_proc=fg_proc, window_title=fg_title)
                    if fev and fev.get("message"):
                        core.push_bubble(fev["message"])
                        if fev.get("type") == "pomodoro_complete":
                            core.push_focus_state(core.focus_guard.status())
                except Exception:
                    pass
                # 4. 每周桌伴明信片定时自动寄出（每 60s 轻查一次，本周有真实记录且到点才自动存进固定目录）
                try:
                    now_t = time.time()
                    if now_t - getattr(core, "_last_postcard_check_ts", 0.0) >= 60.0:
                        core._last_postcard_check_ts = now_t
                        jp = core._get_journal_prefs()
                        if jp.get("postcard_auto"):
                            iso_y, iso_w, _ = now_dt.isocalendar()
                            wk_key = "%04d-W%02d" % (iso_y, iso_w)
                            if (
                                now_dt.weekday() == int(jp.get("postcard_weekday", 6))
                                and now_dt.hour >= int(jp.get("postcard_hour", 21))
                                and jp.get("postcard_last_week") != wk_key
                            ):
                                pr = core.weekly_postcard_export(auto=True)
                                if pr.get("ok"):
                                    core.cfg.setdefault("journal", {})["postcard_last_week"] = wk_key
                                    try:
                                        core._save_config_disk()
                                    except Exception:
                                        pass
                                    core.push_bubble("💌 本周桌伴明信片已自动寄到「%s」文件夹啦！" % os.path.basename(core._journal_export_dir()))
                except Exception:
                    pass
            except Exception:
                pass
            time.sleep(1.5)

    threading.Thread(target=_watch_reminders, daemon=True).start()

    if PTT_POLL:
        # Electron 壳模式：globalShortcut 没有松开事件，Ctrl+Alt+空格
        # 按住说话改由本进程轮询物理键态（与旧 pywebview 宿主同一手法）：
        # 组合键+空格按下→开始，空格松开→停止。与 C# 宿主并存时不设此
        # 环境变量，热键仍归 RegisterHotKey，两边不会打架。
        # 二期①：前台全屏游戏进入 game_quiet 时自动挂起按住说话触发。
        def _watch_ptt():
            u = ctypes.windll.user32
            VK_CONTROL, VK_MENU, VK_SPACE = 0x11, 0x12, 0x20

            def _down(vk):
                return bool(u.GetAsyncKeyState(vk) & 0x8000)

            active = False
            while True:
                try:
                    if core.game_quiet and not active:
                        time.sleep(0.15)
                        continue
                    combo = _down(VK_CONTROL) and _down(VK_MENU)
                    space = _down(VK_SPACE)
                    if combo and space and not active:
                        active = True
                        core._ptt_start()
                    elif active and not space:
                        active = False
                        core._ptt_stop()
                except Exception:
                    pass
                time.sleep(0.03)

        threading.Thread(target=_watch_ptt, daemon=True).start()
        log("PTT 按住说话键态轮询已启（BUDDY_PTT_POLL=1）")

    # 全局热键已移交 C# 宿主（RegisterHotKey 按住说话，2026-12-21 整改）：
    # 本进程不再轮询键盘，热键经宿主调 /api/ptt_start、/api/ptt_stop 进来。
    log("热键由 C# 宿主 RegisterHotKey 托管，本进程不轮询")

    if os.environ.get("BUDDY_NO_HOST", "") == "1":
        # exe 托管模式（2026-12-21 整改）：窗口/热键/生命周期归 XiaoAiBuddy.exe，
        # 本进程只做大脑与 HTTP/SSE 服务，活到被宿主收尾为止。
        log("host_comp 后端就绪 port=%d（exe 托管模式，不拉宿主）" % (port,))
        threading.Event().wait()
        return

    # 拉起 C# Composition 宿主（窗口本体）。默认停靠与旧宿主一致：
    # 屏幕最上方正中（未显式给坐标时按胶囊宽 384 居中，y=12）。
    try:
        _sw = int(ctypes.windll.user32.GetSystemMetrics(0))
    except Exception:
        _sw = 1920
    x = int(os.environ.get("BUDDY_WIN_X") or max((_sw - 384) // 2, 0))
    y = int(os.environ.get("BUDDY_WIN_Y") or 12)
    url = "http://127.0.0.1:%d/app_shell_comp.html?state=%s" % (port, STATE0)
    exe = os.path.join(HERE, "host_comp_bin", "XiaoAiBuddyHost.exe")
    env2 = dict(os.environ)
    env2["DOTNET_ROOT"] = os.path.join(HERE, "host_comp_bin")
    env2.setdefault("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS",
                    "--disable-features=CalculateNativeWinOcclusion")
    try:
        proc = subprocess.Popen(
            [exe, "--url=" + url, "--x=%d" % x, "--y=%d" % y,
             "--w=384", "--h=74", "--title=小小爱桌面搭档"],
            env=env2, cwd=os.path.join(HERE, "host_comp_bin"))
        log("host_comp 后端就绪 port=%d 宿主 pid=%d url=%s" % (port, proc.pid, url))
    except Exception as e:
        log("宿主拉起失败: %r" % (e,))
        raise

    probe_out = os.environ.get("BUDDY_PROBE_OUT", "")
    if probe_out:
        def _probe():
            time.sleep(2.5)
            try:
                with open(probe_out, "w", encoding="utf-8") as f:
                    json.dump({"port": port, "state": core.state()},
                              f, ensure_ascii=False)
            except Exception:
                pass
        threading.Thread(target=_probe, daemon=True).start()

    maxlife = int(os.environ.get("BUDDY_MAXLIFE", "0") or "0")
    if maxlife > 0:
        def _kill():
            time.sleep(maxlife)
            try:
                proc.terminate()
            except Exception:
                pass
            os._exit(0)
        threading.Thread(target=_kill, daemon=True).start()

    rc = proc.wait()
    log("宿主退出 rc=%s，后端收尾" % (rc,))


if __name__ == "__main__":
    main()
