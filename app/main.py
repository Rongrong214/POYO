# -*- coding: utf-8 -*-
"""小小爱桌面搭档 · 悬浮窗主程序（第三版 UI：概念图形态）。

形态（用户定版）：毛玻璃全胶囊、大圆角、顶部停靠、可拖动记位置；
闲时缩成圆球小图标（图标位先占位，等用户供图后换原画，只裁切不重画）；
展开态：左侧头像位 + 状态字 + 三个玻璃圆钮（麦克风/笔/喇叭）+ 右端关闭×。
功能规矩（见 DESIGN.md）：按键才收音；静音只关播报不关麦；Esc 只停当前任务不退出；
写字走剪贴板强约束流程；看屏模式只看不动；不因前台变化暂停（不怕 MuMu）。"""
import ctypes
import json
import os
import re
import sys
import threading
import time
import tkinter as tk

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import load_config, load_memory, ROOT  # noqa: E402
from app.brain import make_brain  # noqa: E402
from app.audio_io import Recorder, speak  # noqa: E402
from app import clipboard_writer as cw  # noqa: E402
from app import screen as screen_mod  # noqa: E402
from app import assets  # noqa: E402

user32 = ctypes.windll.user32
dwmapi = ctypes.windll.dwmapi
VK = {"ctrl": 0x11, "alt": 0x12, "space": 0x20, "esc": 0x1B}
LOG_DIR = os.path.join(ROOT, "logs")
os.makedirs(LOG_DIR, exist_ok=True)

GLASS_KEY = "black"
BAR_W, BAR_H = 384, 74
DOT_SIZE = 52
STATE_COLORS = {"待命": "#A8B8C8", "收音中": "#FF5A76", "思考中": "#9B8CF2",
                "干活中": "#4FA8F5", "完成": "#5FC96E", "出错": "#FF5A5A",
                "看屏": "#2EC4B6"}
BTN_FILL = "#FFF5F9"
BTN_OUTLINE = "#EFB7CF"


def log(msg):
    try:
        with open(os.path.join(LOG_DIR, "buddy.log"), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def key_down(vk):
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def plain_text(s):
    """去 Markdown 标记：模型回答常带 **粗体** 等格式，气泡显示与朗读前剥成纯文本。"""
    if not s:
        return s
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)   # [文字](链接) -> 文字
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)         # **粗体**
    s = re.sub(r"\*([^*]+)\*", r"\1", s)             # *斜体*
    s = re.sub(r"`([^`]+)`", r"\1", s)               # `代码`
    s = re.sub(r"^#{1,6}\s*", "", s, flags=re.M)     # 标题井号
    s = re.sub(r"^\s*[-*]\s+", "", s, flags=re.M)    # 列表符号
    return s.strip()


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]


class _WINCOMPATTRDATA(ctypes.Structure):
    _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p),
                ("SizeOfData", ctypes.c_size_t)]


def enable_glass(hwnd):
    """毛玻璃：先 Win11 DWM Acrylic，后 ACCENT acrylic。全失败返回 None（不许假报）。"""
    try:
        val = ctypes.c_int(3)
        hr = dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(val), ctypes.sizeof(val))
        if hr == 0:
            return "dwm_acrylic"
    except Exception:
        pass
    try:
        accent = _ACCENT_POLICY(4, 2, 0xB3F2C9DC, 0)
        data = _WINCOMPATTRDATA(19, ctypes.cast(ctypes.byref(accent), ctypes.c_void_p),
                                ctypes.sizeof(accent))
        if user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data)):
            return "accent_acrylic"
    except Exception:
        pass
    return None


def round_corners(hwnd):
    try:
        val = ctypes.c_int(2)
        return dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(val),
                                            ctypes.sizeof(val)) == 0
    except Exception:
        return False


class Buddy:
    def __init__(self):
        self.cfg = load_config()
        self.memory = load_memory()
        self.brain = make_brain(self.cfg.get("brain") or {})
        acfg = self.cfg.get("audio") or {}
        self.recorder = Recorder(sample_rate=acfg.get("sample_rate", 16000),
                                 device=acfg.get("device"))
        self.speak_on = bool((self.cfg.get("voice") or {}).get("speak", True))
        self.voice = (self.cfg.get("voice") or {}).get("edge_voice", "zh-CN-XiaoxiaoNeural")
        self.bubble_seconds = (self.cfg.get("ui") or {}).get("bubble_seconds", 6)
        self.collapse_after = float((self.cfg.get("ui") or {}).get("collapse_after_s", 18))
        combo = (self.cfg.get("hotkeys") or {}).get("ptt_combo", ["ctrl", "alt", "space"])
        self.ptt_vks = [VK[k] for k in combo if k in VK]

        self.state = "待命"
        self.mode = "write"
        self.busy = False
        self.cancel = threading.Event()
        self.last_target = None
        self.task_target = None
        self._combo_was = False
        self._esc_was = False
        self.expanded = True
        self.last_activity = time.time()
        self._drag = None

        self.root = tk.Tk()
        self.root.title("小小爱桌面搭档")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=GLASS_KEY)
        try:
            self.root.wm_attributes("-transparentcolor", GLASS_KEY)
        except Exception:
            pass
        sw = self.root.winfo_screenwidth()
        pos = (self.cfg.get("ui") or {}).get("pos")
        if pos and len(pos) == 2:
            x, y = int(pos[0]), int(pos[1])
        else:
            x, y = sw - BAR_W - 12, 10
        self.x, self.y = x, max(0, y)
        self.root.geometry("%dx%d+%d+%d" % (BAR_W, BAR_H, self.x, self.y))
        self.root.update_idletasks()
        wid = self.root.winfo_id()
        parent = user32.GetParent(wid)
        self.hwnd = parent if parent else wid
        self.glass_route = None
        self.rounded = False
        self.root.after(150, self._apply_glass)

        self._build_bar()
        self._build_dot()
        self._show_bar()
        self.bubble = None
        self.bubble_after = None
        self._write_status()
        log("启动完成，大脑=%s，播报=%s" % (self.brain.name, self.speak_on))
        self.root.after(60, self._poll)
        self.root.after(300, self._track_focus)
        self.root.after(1000, self._idle_watch)

    def _apply_glass(self):
        self.glass_route = enable_glass(self.hwnd)
        self.rounded = round_corners(self.hwnd)
        log("毛玻璃路线=%s 圆角=%s" % (self.glass_route, self.rounded))
        if not self.glass_route:
            try:
                self.root.attributes("-alpha", 0.94)
                self.root.configure(bg="#FDE9F3")
                log("毛玻璃未生效，退为半透明实色")
            except Exception:
                pass
        self._write_status()

    # ---------- 展开态（Canvas 胶囊） ----------
    def _glass_button(self, cv, cx, cy, r, glyph, tag, handler):
        cv.create_oval(cx - r, cy - r, cx + r, cy + r, fill=BTN_FILL,
                       outline=BTN_OUTLINE, width=1, tags=(tag, "btn"))
        cv.create_text(cx, cy, text=glyph, font=("Segoe UI Emoji", 12),
                       tags=(tag, "btn"))
        cv.tag_bind(tag, "<Button-1>", lambda e: handler())

    def _build_bar(self):
        cv = tk.Canvas(self.root, width=BAR_W, height=BAR_H, bg=GLASS_KEY,
                       highlightthickness=0)
        self.bar = cv
        # 左侧头像位（占位圆球图；换原画只替换 assets/avatar_src.png 后自动裁切）
        self._avatar_img = tk.PhotoImage(file=assets.ball_image_path(92))
        self._avatar_img = self._avatar_img.subsample(2)  # 46px
        cv.create_image(8, 14, anchor="nw", image=self._avatar_img, tags=("drag",))
        self.status_item = cv.create_text(
            64, 25, anchor="w", text="小搭档待命", fill="#4A3542",
            font=("Microsoft YaHei UI", 10), tags=("drag",))
        cv.create_text(64, 49, anchor="w", text="Ctrl+Alt+空格 说话", fill="#8A7382",
                       font=("Microsoft YaHei UI", 8), tags=("drag",))
        self._glass_button(cv, 238, 37, 17, "🎤", "btn_mic", self.on_ptt_button)
        self._glass_button(cv, 284, 37, 17, "🖊", "btn_pen", self.toggle_mode)
        self._glass_button(cv, 330, 37, 17, "🔊" if self.speak_on else "🔇",
                           "btn_snd", self.toggle_sound)
        cv.create_text(BAR_W - 11, 11, text="✕", fill="#B08CA0",
                       font=("Microsoft YaHei UI", 9), tags=("btn_x", "btn"))
        cv.tag_bind("btn_x", "<Button-1>", lambda e: self.collapse())
        cv.bind("<ButtonPress-1>", self._drag_start)
        cv.bind("<B1-Motion>", self._drag_move)
        cv.bind("<ButtonRelease-1>", self._drag_end)
        cv.bind("<Button-3>", self._popup_menu)
        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="收起成小圆球", command=self.collapse)
        self.menu.add_separator()
        self.menu.add_command(label="退出小小爱桌面搭档", command=self.root.destroy)

    # ---------- 收起态（圆球） ----------
    def _build_dot(self):
        cv = tk.Canvas(self.root, width=DOT_SIZE, height=DOT_SIZE, bg=GLASS_KEY,
                       highlightthickness=0)
        self.dotwin = cv
        self._ball_img = tk.PhotoImage(file=assets.ball_image_path(104))
        self._ball_img = self._ball_img.subsample(2)  # 52px
        cv.create_image(0, 0, anchor="nw", image=self._ball_img)
        self.dot_state = cv.create_oval(DOT_SIZE - 17, 3, DOT_SIZE - 5, 15,
                                        fill=STATE_COLORS["待命"], outline="white")
        cv.bind("<Enter>", lambda e: self.expand())
        cv.bind("<Button-1>", self._dot_click)
        cv.bind("<Button-3>", self._popup_menu)
        cv.bind("<B1-Motion>", self._drag_move)
        cv.bind("<ButtonRelease-1>", self._drag_end)

    def _dot_click(self, event):
        self._drag_start(event)
        self.expand()

    def _place(self, w, h):
        self.root.geometry("%dx%d+%d+%d" % (w, h, self.x, self.y))

    def _show_bar(self):
        self.dotwin.place_forget()
        self.bar.place(x=0, y=0, width=BAR_W, height=BAR_H)
        self._place(BAR_W, BAR_H)

    def _show_dot(self):
        self.bar.place_forget()
        self.dotwin.place(x=0, y=0, width=DOT_SIZE, height=DOT_SIZE)
        self._place(DOT_SIZE, DOT_SIZE)

    def collapse(self):
        if self.recorder.recording or self.busy:
            return
        self.expanded = False
        self._show_dot()
        self._write_status()
        log("收起成圆球")

    def expand(self):
        if self.expanded:
            return
        sw = self.root.winfo_screenwidth()
        if self.x + BAR_W > sw:
            self.x = sw - BAR_W - 8
        self.expanded = True
        self.last_activity = time.time()
        self._show_bar()
        self._write_status()
        log("展开悬浮条")

    def _idle_watch(self):
        if (self.expanded and not self.busy and not self.recorder.recording
                and time.time() - self.last_activity > self.collapse_after):
            self.collapse()
        self.root.after(1000, self._idle_watch)

    # ---------- 拖动 ----------
    def _drag_start(self, event):
        try:
            tags = self.bar.gettags("current") if self.expanded else ()
        except Exception:
            tags = ()
        if any(t == "btn" or t.startswith("btn_") for t in tags):
            return  # 按钮区不拖动
        self._drag = (event.x_root - self.x, event.y_root - self.y)
        self.last_activity = time.time()

    def _drag_move(self, event):
        if not self._drag:
            return
        dx, dy = self._drag
        self.x = event.x_root - dx
        self.y = max(0, event.y_root - dy)
        w = BAR_W if self.expanded else DOT_SIZE
        h = BAR_H if self.expanded else DOT_SIZE
        self._place(w, h)

    def _drag_end(self, event):
        if self._drag:
            self._save_pos()
        self._drag = None
        self.last_activity = time.time()

    def _save_pos(self):
        try:
            path = os.path.join(ROOT, "config.json")
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg.setdefault("ui", {})["pos"] = [self.x, self.y]
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
            log("位置已保存 %d,%d" % (self.x, self.y))
        except Exception as e:
            log("保存位置失败: %r" % (e,))

    def _popup_menu(self, event):
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()

    # ---------- 状态与气泡 ----------
    def set_state(self, s):
        self.state = s
        text = ("看屏·" if self.mode == "qa" else "") + \
            {"待命": "小搭档待命"}.get(s, s)
        try:
            self.bar.itemconfig(self.status_item, text=text)
            self.dotwin.itemconfig(self.dot_state,
                                   fill=STATE_COLORS.get(s, "#A8B8C8"))
        except Exception:
            pass
        self.last_activity = time.time()
        self._write_status()

    def _write_status(self):
        try:
            with open(os.path.join(LOG_DIR, "ui_status.json"), "w", encoding="utf-8") as f:
                json.dump({"state": self.state, "mode": self.mode,
                           "speak": self.speak_on, "busy": self.busy,
                           "expanded": self.expanded, "glass": self.glass_route,
                           "pos": [self.x, self.y],
                           "ts": time.strftime("%H:%M:%S")}, f, ensure_ascii=False)
        except Exception:
            pass

    def show_bubble(self, text, seconds=None):
        if self.bubble is not None:
            try:
                self.bubble.destroy()
            except Exception:
                pass
        self.bubble = tk.Toplevel(self.root)
        self.bubble.overrideredirect(True)
        self.bubble.attributes("-topmost", True)
        self.bubble.configure(bg="#FFF7FB")
        lbl = tk.Label(self.bubble, text=text, bg="#FFF7FB", fg="#5A3A48",
                       font=("Microsoft YaHei UI", 10), wraplength=330, justify="left")
        lbl.pack(padx=10, pady=8)
        self.bubble.update_idletasks()
        sw = self.root.winfo_screenwidth()
        bx = min(max(0, self.x), sw - 360)
        by = self.y + (BAR_H if self.expanded else DOT_SIZE) + 8
        self.bubble.geometry("+%d+%d" % (bx, by))
        if self.bubble_after:
            self.root.after_cancel(self.bubble_after)
        self.bubble_after = self.root.after(int((seconds or self.bubble_seconds) * 1000),
                                            self._hide_bubble)

    def _hide_bubble(self):
        if self.bubble is not None:
            try:
                self.bubble.destroy()
            except Exception:
                pass
            self.bubble = None

    # ---------- 按钮动作 ----------
    def toggle_sound(self):
        self.speak_on = not self.speak_on
        glyphs = self.bar.find_withtag("btn_snd")
        for it in glyphs:
            if self.bar.type(it) == "text":
                self.bar.itemconfig(it, text="🔊" if self.speak_on else "🔇")
        try:
            path = os.path.join(ROOT, "config.json")
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            cfg.setdefault("voice", {})["speak"] = self.speak_on
            with open(path, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
        except Exception as e:
            log("保存声音开关失败: %r" % (e,))
        log("播报开关 -> %s（麦克风不受影响）" % self.speak_on)
        self.last_activity = time.time()
        self._write_status()
        if self.speak_on:
            speak("出声打开啦", self.voice, enabled=True)

    def toggle_mode(self):
        if self.busy or self.recorder.recording:
            return
        self.mode = "qa" if self.mode == "write" else "write"
        for it in self.bar.find_withtag("btn_pen"):
            if self.bar.type(it) == "text":
                self.bar.itemconfig(it, text="👀" if self.mode == "qa" else "🖊")
        self.show_bubble("看屏问答模式：点🎤说问题，我只看不动手" if self.mode == "qa"
                         else "写字模式：点🎤说话，我帮你写进光标处")
        self.set_state("待命")

    def on_ptt_button(self):
        self.expand()
        self.toggle_recording()

    # ---------- 录音与任务 ----------
    def toggle_recording(self):
        if self.busy:
            return
        if not self.recorder.recording:
            self.cancel.clear()
            # MuMu 硬规矩：以按下收音键这一刻的焦点窗口为目标，快照定死
            self.task_target = self.last_target
            try:
                self.recorder.start()
                self.set_state("收音中")
                log("开始收音（模式=%s）" % self.mode)
            except Exception as e:
                self.set_state("出错")
                self.show_bubble("麦克风打开失败：%s" % e)
                log("录音启动失败: %r" % (e,))
                self.set_state("待命")
            return
        wav = self.recorder.stop()
        log("收音结束，wav %d 字节" % (len(wav) if wav else 0))
        if not wav:
            self.set_state("待命")
            return
        self.busy = True
        self.set_state("思考中")
        mode = self.mode
        target = self.task_target
        threading.Thread(target=self._process, args=(wav, mode, target), daemon=True).start()

    def _process(self, wav, mode, target):
        try:
            if mode == "qa":
                question = self.brain.tidy_text(audio_wav=wav, memory=self.memory)
                if self.cancel.is_set():
                    return
                if not question:
                    self.root.after(0, lambda: (self.show_bubble("没听清你的问题，再试一次"),
                                                self.set_state("待命")))
                    return
                self.root.after(0, lambda: self.set_state("看屏"))
                png = screen_mod.grab_png()
                answer = plain_text(self.brain.see_and_answer(
                    image_png=png, question=question, memory=self.memory))
                if self.cancel.is_set():
                    return
                log("看屏问答 Q=%s A=%s" % (question[:40], answer[:60]))
                self.root.after(0, lambda: (self.show_bubble(answer, seconds=14),
                                            self.set_state("完成")))
                if self.speak_on:
                    speak(answer[:120], self.voice, enabled=True)
            else:
                text = self.brain.tidy_text(audio_wav=wav, memory=self.memory)
                if self.cancel.is_set():
                    log("任务被 Esc 取消（整理后、写入前）")
                    return
                if not text:
                    self.root.after(0, lambda: (self.show_bubble("没听清，再试一次"),
                                                self.set_state("待命")))
                    return
                self.root.after(0, lambda: self.set_state("干活中"))
                ok, note = cw.paste_text(text, target_hwnd=target)
                log("写字 %s：%s（%s）" % ("OK" if ok else "FAIL", note, text[:50]))
                if ok:
                    self.root.after(0, lambda: (self.show_bubble("写好啦：" + text[:40]),
                                                self.set_state("完成")))
                    if self.speak_on:
                        speak("写好了", self.voice, enabled=True)
                else:
                    self.root.after(0, lambda: (self.show_bubble("没写进去：" + note),
                                                self.set_state("出错")))
        except Exception as e:
            log("处理失败: %r" % (e,))
            self.root.after(0, lambda: (self.show_bubble("出错了：%s" % str(e)[:80]),
                                        self.set_state("出错")))
        finally:
            self.busy = False
            self.root.after(2500, lambda: self.set_state("待命") if self.state in
                            ("完成", "出错", "思考中", "看屏", "干活中") else None)
            self._write_status()

    def cancel_current(self):
        """Esc：只中断当前任务/收音，绝不退出软件。"""
        if self.recorder.recording:
            self.recorder.stop()
            self.set_state("待命")
            self.show_bubble("已停下")
            log("Esc 取消收音")
        elif self.busy:
            self.cancel.set()
            self.busy = False
            self.set_state("待命")
            self.show_bubble("已停下")
            log("Esc 中断当前任务")
        self._write_status()

    # ---------- 轮询 ----------
    def _poll(self):
        combo = all(key_down(vk) for vk in self.ptt_vks) if self.ptt_vks else False
        if combo and not self._combo_was:
            self.expand()
            self.toggle_recording()
        self._combo_was = combo
        esc = key_down(VK["esc"])
        if esc and not self._esc_was:
            self.cancel_current()
        self._esc_was = esc
        self.root.after(60, self._poll)

    def _track_focus(self):
        try:
            hwnd = cw.foreground_hwnd()
            if hwnd and hwnd != self.hwnd:
                self.last_target = hwnd
        except Exception:
            pass
        self.root.after(300, self._track_focus)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    Buddy().run()
