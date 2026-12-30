# -*- coding: utf-8 -*-
"""加项②随口记待办：落盘 reminders.json + 可选无窗 Windows 计划任务双保险。

- 严格采用本机系统时间（中国大陆 Windows 默认为北京时间 UTC+8），进程内每 1.5 秒精度轮询。
- 支持「一次性提醒」与「周期循环提醒＋睡觉免打扰时段」（例如每 60 分钟提醒喝水，23:00–08:00 自动跳过不打扰）。
- 数据目录：env BUDDY_DATA_DIR 优先，否则项目根。沙箱验证时指向临时目录，不碰正式数据。
"""
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
_NO_WIN = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def data_dir():
    return os.environ.get("BUDDY_DATA_DIR") or ROOT


def store_path():
    return os.path.join(data_dir(), "reminders.json")


def load_all():
    p = store_path()
    if not os.path.exists(p):
        return []
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def save_all(items):
    os.makedirs(data_dir(), exist_ok=True)
    tmp = store_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items, f, ensure_ascii=False, indent=1)
    os.replace(tmp, store_path())


def task_name(rid):
    return "BuddyTodo_" + rid


def parse_when(when_iso):
    s = str(when_iso or "").strip().replace(" ", "T")
    return datetime.fromisoformat(s)


def _parse_hhmm(s):
    s = str(s or "").strip()
    if not s or ":" not in s:
        return None
    try:
        hh, mm = s.split(":", 1)
        h, m = int(hh), int(mm)
        if 0 <= h <= 23 and 0 <= m <= 59:
            return (h, m)
    except Exception:
        pass
    return None


def next_allowed_time(dt, quiet_start="", quiet_end=""):
    """若 dt 落在免打扰时段（如 23:00–08:00 跨夜，或 12:30–14:00 午休），
    自动顺延到免打扰结束时刻（北京时间本地时钟）。"""
    qs = _parse_hhmm(quiet_start)
    qe = _parse_hhmm(quiet_end)
    if not qs or not qe or qs == qe:
        return dt
    cur_m = dt.hour * 60 + dt.minute
    s_m = qs[0] * 60 + qs[1]
    e_m = qe[0] * 60 + qe[1]
    if s_m > e_m:
        # 跨夜免打扰（如 23:00 -> 次日 08:00）
        if cur_m >= s_m:
            nxt = (dt + timedelta(days=1)).replace(hour=qe[0], minute=qe[1], second=0, microsecond=0)
            return nxt
        if cur_m < e_m:
            return dt.replace(hour=qe[0], minute=qe[1], second=0, microsecond=0)
    else:
        # 同日免打扰（如 12:30 -> 14:00）
        if s_m <= cur_m < e_m:
            return dt.replace(hour=qe[0], minute=qe[1], second=0, microsecond=0)
    return dt


def _fmt_when(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S") if dt.second else dt.strftime("%Y-%m-%dT%H:%M")


def _schedule_win_task(rid, when):
    action_py = os.path.join(HERE, "remind_action.py")
    pythonw = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable.replace("python.exe", "pythonw.exe")
    tr = '"%s" "%s" %s "%s"' % (pythonw, action_py, rid, data_dir())
    # 适配不同 Windows 区域短日期格式（中/美/欧区域均可建计划任务，失败由进程内轮询无缝兜底）
    st = when.strftime("%H:%M")
    date_candidates = [when.strftime("%Y/%m/%d"), when.strftime("%m/%d/%Y"), when.strftime("%d/%m/%Y")]
    for sd in date_candidates:
        try:
            r = subprocess.run(
                ["schtasks", "/Create", "/F", "/TN", task_name(rid), "/TR", tr,
                 "/SC", "ONCE", "/SD", sd, "/ST", st],
                capture_output=True, timeout=15, creationflags=_NO_WIN)
            if r.returncode == 0:
                return True
        except Exception:
            break
    return False


def create_reminder(content, when_iso, repeat_minutes=0, quiet_start="", quiet_end=""):
    """when_iso: 'YYYY-MM-DDTHH:MM' 或 'YYYY-MM-DDTHH:MM:SS'（本地北京时间）。
    repeat_minutes > 0 时为周期循环提醒，quiet_start/quiet_end 为 'HH:MM' 免打扰时段。"""
    when = parse_when(when_iso)
    try:
        rep = int(repeat_minutes or 0)
    except Exception:
        rep = 0
    qs = str(quiet_start or "").strip() if _parse_hhmm(quiet_start) else ""
    qe = str(quiet_end or "").strip() if _parse_hhmm(quiet_end) else ""
    if rep > 0 and qs and qe:
        when = next_allowed_time(when, qs, qe)
    rid = uuid.uuid4().hex[:8]
    scheduled = _schedule_win_task(rid, when)
    item = {
        "id": rid,
        "content": str(content or "").strip(),
        "when": _fmt_when(when),
        "created": datetime.now().isoformat(timespec="seconds"),
        "status": "pending",
        "task": task_name(rid),
        "scheduled": scheduled,
        "repeat_minutes": rep,
        "quiet_start": qs,
        "quiet_end": qe,
    }
    items = load_all()
    items.append(item)
    save_all(items)
    return item


def reschedule_recurring(item, now_dt=None):
    """循环提醒触发后自动推算下一次北京时间（自动跳过睡觉免打扰时段）。"""
    rep = int(item.get("repeat_minutes") or 0)
    if rep <= 0:
        return False
    now_dt = now_dt or datetime.now()
    try:
        prev = parse_when(item.get("when"))
    except Exception:
        prev = now_dt
    nxt = prev + timedelta(minutes=rep)
    if nxt <= now_dt:
        # 电脑休眠错过多次时，直接按当前时刻往后排下一次，不连弹轰炸
        nxt = now_dt + timedelta(minutes=rep)
    qs = item.get("quiet_start") or ""
    qe = item.get("quiet_end") or ""
    nxt = next_allowed_time(nxt, qs, qe)
    item["when"] = _fmt_when(nxt)
    item["status"] = "pending"
    item["last_fired_at"] = now_dt.isoformat(timespec="seconds")
    item["scheduled"] = _schedule_win_task(str(item.get("id") or ""), nxt)
    return True


def delete_reminder(rid):
    try:
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", task_name(rid)],
                       capture_output=True, timeout=15, creationflags=_NO_WIN)
    except Exception:
        pass
    items = [it for it in load_all() if it.get("id") != rid]
    save_all(items)


def task_exists(rid):
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", task_name(rid)],
                           capture_output=True, timeout=15, creationflags=_NO_WIN)
        return r.returncode == 0
    except Exception:
        return False
