# -*- coding: utf-8 -*-
"""安全密钥存储与本地用量统计（开源友好：零敏感数据落入代码仓库）。

- API Key 仅写入 Windows 当前用户环境变量（HKCU\\Environment）并同步当前进程
  os.environ，绝不写进工程目录、config.json、日志或截图；
- Token 用量与调用次数记录在 %LOCALAPPDATA%\\Poyo\\usage_stats.json（仓库之外），
  确保直接上传 GitHub 时零隐私与密钥泄露。"""
import ctypes
from datetime import datetime
import json
import os
import re
import threading

_LOCK = threading.Lock()
_ENV_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,40}_(?:API_KEY|PASS)$")
_USAGE_LISTENER = None
_AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_AUTOSTART_VAL_NAME = "PoyoTrial"


def set_usage_listener(fn):
    """注册用量更新回调（后端用来经 SSE 实时刷新后台页面数字）。"""
    global _USAGE_LISTENER
    _USAGE_LISTENER = fn


def get_autostart_enabled():
    """读取 POYO 试用版独立开机自启项（绝不碰旧版「小小爱桌面搭档」入口）。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_REG_PATH) as k:
            v, _ = winreg.QueryValueEx(k, _AUTOSTART_VAL_NAME)
            return bool(str(v or "").strip())
    except Exception:
        return False


def set_autostart_enabled(enable, exe_path):
    """写/删 HKCU Run 下的 PoyoTrial 键，绝不修改任何旧正式快捷方式。"""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_REG_PATH, 0,
                        winreg.KEY_SET_VALUE) as k:
        if enable:
            cmd = '"%s"' % str(exe_path).strip().strip('"')
            winreg.SetValueEx(k, _AUTOSTART_VAL_NAME, 0, winreg.REG_SZ, cmd)
        else:
            try:
                winreg.DeleteValue(k, _AUTOSTART_VAL_NAME)
            except FileNotFoundError:
                pass
    return get_autostart_enabled()


def _local_data_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(base, "Poyo")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def _usage_file():
    return os.path.join(_local_data_dir(), "usage_stats.json")


def is_valid_key_env(env_name):
    return bool(env_name and _ENV_RE.match(str(env_name).strip()))


def has_api_key(env_name):
    """只返回是否已配置布尔值，绝不返回任何密钥明文或片段。"""
    env_name = str(env_name or "").strip()
    if not env_name:
        return False
    if (os.environ.get(env_name) or "").strip():
        return True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as k:
            v, _ = winreg.QueryValueEx(k, env_name)
            return bool(str(v or "").strip())
    except Exception:
        return False


def save_user_env_key(env_name, secret_value):
    """把 API Key 安全写入当前用户系统环境变量（HKCU\\Environment）并立即
    更新当前进程 os.environ。绝不写文件、绝不打印值。"""
    env_name = str(env_name or "").strip()
    secret_value = str(secret_value or "").strip()
    if not is_valid_key_env(env_name):
        raise ValueError("非法的环境变量名")
    if not secret_value:
        raise ValueError("密钥不能为空")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment", 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, env_name, 0, winreg.REG_SZ, secret_value)
    os.environ[env_name] = secret_value
    # 异步通知系统环境变量已更新（不卡界面）
    try:
        HWND_BROADCAST = 0xFFFF
        WM_SETTINGCHANGE = 0x001A
        SMTO_ABORTIFHUNG = 0x0002
        res = ctypes.c_size_t(0)
        ctypes.windll.user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment",
            SMTO_ABORTIFHUNG, 500, ctypes.byref(res))
    except Exception:
        pass
    return True


def _load_raw():
    path = _usage_file()
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {"providers": {}}


def _save_raw(data):
    path = _usage_file()
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception:
        pass


def record_usage(provider, model="", prompt_tokens=0, output_tokens=0,
                 total_tokens=0, latency_ms=None):
    """记录一次真实模型调用的 Token 消耗（仅按供应商与日期汇总）。"""
    provider = str(provider or "unknown").lower()
    today = datetime.now().strftime("%Y-%m-%d")
    pt = max(0, int(prompt_tokens or 0))
    ot = max(0, int(output_tokens or 0))
    tt = max(0, int(total_tokens or (pt + ot)))
    with _LOCK:
        data = _load_raw()
        provs = data.setdefault("providers", {})
        rec = provs.setdefault(provider, {
            "today_date": today,
            "today_calls": 0,
            "today_prompt_tokens": 0,
            "today_output_tokens": 0,
            "today_total_tokens": 0,
            "total_calls": 0,
            "total_tokens": 0,
            "last_model": "",
            "last_call_at": "",
            "last_latency_ms": None,
        })
        if rec.get("today_date") != today:
            rec["today_date"] = today
            rec["today_calls"] = 0
            rec["today_prompt_tokens"] = 0
            rec["today_output_tokens"] = 0
            rec["today_total_tokens"] = 0
        rec["today_calls"] += 1
        rec["today_prompt_tokens"] += pt
        rec["today_output_tokens"] += ot
        rec["today_total_tokens"] += tt
        rec["total_calls"] += 1
        rec["total_tokens"] += tt
        if model:
            rec["last_model"] = str(model)
        rec["last_call_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if latency_ms is not None:
            rec["last_latency_ms"] = int(latency_ms)
        _save_raw(data)
    cb = _USAGE_LISTENER
    if cb is not None:
        try:
            cb(get_summary())
        except Exception:
            pass


def get_summary(provider=None):
    """读取今日与累计用量统计。"""
    today = datetime.now().strftime("%Y-%m-%d")
    with _LOCK:
        data = _load_raw()
    provs = data.get("providers") or {}

    def _norm(rec):
        rec = dict(rec or {})
        if rec.get("today_date") != today:
            rec["today_date"] = today
            rec["today_calls"] = 0
            rec["today_prompt_tokens"] = 0
            rec["today_output_tokens"] = 0
            rec["today_total_tokens"] = 0
        rec.setdefault("total_calls", 0)
        rec.setdefault("total_tokens", 0)
        rec.setdefault("last_model", "")
        rec.setdefault("last_call_at", "")
        rec.setdefault("last_latency_ms", None)
        return rec

    if provider:
        return _norm(provs.get(str(provider).lower()))
    return {k: _norm(v) for k, v in provs.items()}
