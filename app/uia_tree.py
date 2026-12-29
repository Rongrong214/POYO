# -*- coding: utf-8 -*-
"""Windows 原生 UI Automation 控件树采样器（Skydive 混合精准定位）：
仅在动手操控（run_skydive_task）期间按需懒启动一个无窗后台工作进程（空闲 60s 自动退出，
待机绝对零消耗），读取前台窗口的可交互控件（按钮/输入框/页签/链接/菜单项）的真实名称与
0-1000 相对中心坐标，随截图一起喂给大脑，将点击精准度从纯视觉猜测提升到控件级命中。"""
import ctypes
import json
import os
import subprocess
import threading
import time


class _UIAWorker:
    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._last_used = 0.0
        self._idle_timer = None

    def _ensure_proc(self):
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        script_p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uia_worker.ps1")
        self._proc = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", script_p],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=cflags,
        )
        # 等一次 READY 握手，确保后续每次查询都是热态毫秒级返回
        ready = [False]
        def _wait_ready():
            try:
                ln = self._proc.stdout.readline()
                if ln and "READY" in ln:
                    ready[0] = True
            except Exception:
                pass
        th = threading.Thread(target=_wait_ready, daemon=True)
        th.start()
        th.join(3.0)
        if not ready[0]:
            try:
                self._proc.kill()
            except Exception:
                pass
            self._proc = None
            return None
        return self._proc

    def close(self):
        with self._lock:
            p = self._proc
            self._proc = None
        if p is not None:
            try:
                p.stdin.write("QUIT\n")
                p.stdin.flush()
                p.wait(timeout=0.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def _arm_idle_reaper(self):
        if self._idle_timer is not None:
            try:
                self._idle_timer.cancel()
            except Exception:
                pass
        t = threading.Timer(60.0, self._check_idle)
        t.daemon = True
        t.start()
        self._idle_timer = t

    def _check_idle(self):
        if time.time() - self._last_used >= 58.0:
            self.close()

    def query(self, hwnd, sw, sh, timeout=1.6):
        if not hwnd:
            return []
        with self._lock:
            self._last_used = time.time()
            self._arm_idle_reaper()
            try:
                p = self._ensure_proc()
            except Exception:
                return []
            res_holder = [None]

            def _io():
                try:
                    p.stdin.write("%d,%d,%d\n" % (int(hwnd), int(sw), int(sh)))
                    p.stdin.flush()
                    line = p.stdout.readline()
                    res_holder[0] = line
                except Exception:
                    res_holder[0] = None

            th = threading.Thread(target=_io, daemon=True)
            th.start()
            th.join(timeout)
            if th.is_alive() or not res_holder[0]:
                # 超时或异常：回收工作进程，绝不卡主链
                try:
                    p.kill()
                except Exception:
                    pass
                self._proc = None
                return []
            try:
                data = json.loads(res_holder[0].strip())
                return data if isinstance(data, list) else []
            except Exception:
                return []


_WORKER = _UIAWorker()


def sample_foreground_controls(hwnd=None, timeout=1.6):
    """采样前台窗口的可交互 UI 控件列表（带 0-1000 相对坐标），返回格式化文本与列表。"""
    u32 = ctypes.windll.user32
    if not hwnd:
        hwnd = int(u32.GetForegroundWindow() or 0)
    if not hwnd:
        return [], ""
    sw = int(u32.GetSystemMetrics(0) or 1920)
    sh = int(u32.GetSystemMetrics(1) or 1080)
    items = _WORKER.query(hwnd, sw, sh, timeout=timeout)
    if not items:
        return [], ""
    lines = []
    for it in items[:36]:
        lines.append("- [%s] %s @(%s,%s)" % (
            it.get("type", "UI"), it.get("name", ""), it.get("x", 0), it.get("y", 0)))
    return items, "\n".join(lines)
