# -*- coding: utf-8 -*-
"""本机硬件配置探测与本地 Ollama 模型推荐（纯本地只读，无窗化，绝不外发）。"""
import ctypes
from ctypes import wintypes as wt
import json
import os
import subprocess
import urllib.request


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wt.DWORD),
        ("dwMemoryLoad", wt.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def _get_ram_gb():
    try:
        st = _MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
        return round(st.ullTotalPhys / (1024.0 ** 3), 1)
    except Exception:
        return 0.0


def _get_cpu_info():
    name = ""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            v, _ = winreg.QueryValueEx(k, "ProcessorNameString")
            name = str(v or "").strip()
    except Exception:
        pass
    return name or "未知处理器", int(os.cpu_count() or 0)


def _get_gpu_info():
    """优先用 nvidia-smi 拿精确显存（避免 WMI AdapterRAM 4GB 截断），失败回退 WMI。"""
    cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3, creationflags=cflags,
        )
        if r.returncode == 0 and (r.stdout or "").strip():
            best_name, best_mb = "", 0
            for ln in r.stdout.strip().splitlines():
                parts = [p.strip() for p in ln.split(",")]
                if len(parts) >= 2:
                    try:
                        mb = int(float(parts[1]))
                    except Exception:
                        mb = 0
                    if mb >= best_mb:
                        best_name, best_mb = parts[0], mb
            if best_name:
                return best_name, round(best_mb / 1024.0, 1)
    except Exception:
        pass

    # 回退 PowerShell Get-CimInstance Win32_VideoController
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
             "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-CimInstance Win32_VideoController | Select-Object Name, AdapterRAM | ConvertTo-Json -Compress"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4, creationflags=cflags,
        )
        if r.returncode == 0 and (r.stdout or "").strip():
            data = json.loads(r.stdout.strip())
            if isinstance(data, dict):
                data = [data]
            best_name, best_gb = "", 0.0
            for g in (data or []):
                n = str(g.get("Name") or "").strip()
                if not n or "virtual" in n.lower() or "basic display" in n.lower():
                    continue
                gb = round(float(g.get("AdapterRAM") or 0) / (1024.0 ** 3), 1)
                if gb >= best_gb or not best_name:
                    best_name, best_gb = n, gb
            if best_name:
                return best_name, best_gb
    except Exception:
        pass
    return "未检测到独立显卡（集成核显）", 0.0


def _probe_ollama(base_url="http://127.0.0.1:11434"):
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/api/tags", method="GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=1.5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        models = [str(m.get("name") or "").strip() for m in (data.get("models") or []) if m.get("name")]
        return True, models
    except Exception:
        return False, []


def detect_system_and_recommend(ollama_base="http://127.0.0.1:11434"):
    ram_gb = _get_ram_gb()
    cpu_name, cpu_cores = _get_cpu_info()
    gpu_name, vram_gb = _get_gpu_info()
    ollama_running, installed = _probe_ollama(ollama_base)

    if vram_gb >= 16.0:
        tier = "high"
        tier_title = "高配畅玩档（16G+ 显存）"
        rec_chat = "qwen2.5:14b"
        rec_vision = "qwen2.5vl:7b"
        summary = "你的显卡非常充裕！可以流畅跑 14B 聪明大模型，文字对话和离线看屏都很丝滑。"
    elif vram_gb >= 7.5:
        tier = "mid"
        tier_title = "主流甜点档（8G–12G 显存）"
        rec_chat = "qwen2.5:7b"
        rec_vision = "qwen2.5vl:7b"
        summary = "最舒服的黄金档位！推荐先装 qwen2.5:7b 日常秒回，需要离线看屏再补一个 qwen2.5vl:7b。"
    elif vram_gb >= 4.0 or ram_gb >= 16.0:
        tier = "light"
        tier_title = "轻巧流畅档（4G–6G 显存 / 16G+ 内存）"
        rec_chat = "qwen2.5:3b"
        rec_vision = "minicpm-v"
        summary = "推荐轻量模型，占显存小、电脑不卡顿，适合日常离线打字聊天和简单改稿。"
    else:
        tier = "mini"
        tier_title = "核显迷你档"
        rec_chat = "qwen2.5:1.5b"
        rec_vision = ""
        summary = "适合用超轻 1.5B 模型离线聊天；看屏和动手操控建议切回在线 Gemini 更省心。"

    return {
        "ok": True,
        "cpu_name": cpu_name,
        "cpu_cores": cpu_cores,
        "ram_gb": ram_gb,
        "gpu_name": gpu_name,
        "vram_gb": vram_gb,
        "tier": tier,
        "tier_title": tier_title,
        "recommended_chat": rec_chat,
        "recommended_vision": rec_vision,
        "install_cmd": "ollama run " + rec_chat,
        "summary": summary,
        "ollama_running": ollama_running,
        "installed_models": installed,
    }
