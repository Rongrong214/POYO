# -*- coding: utf-8 -*-
"""零 Token 轻伴侣三合一模块（POYO v1.1+）。

包含 3 个纯本地、零 Token、仅依赖标准库 + Pillow 的高粘性轻伴侣子组件：
1. FocusPomodoroGuard：零 Token 摸鱼抓包番茄钟（本地进程/窗口标题规则 + 宽限期 + 冷却防刷屏 + focus_stats.json 统计）；
2. VocabFlashcardStore：双语划词生词本 + 标准艾宾浩斯遗忘曲线轻复习（memory/study_vocab.json + memory/study.md）；
3. render_weekly_postcard：900x560 每周桌伴明信片 PNG（6 套皮肤联动 + 邮票框 + 猫爪邮戳 + 彻底过滤 emoji 防豆腐块）。
"""
import json
import math
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta

try:
    from app.journal_store import SKIN_PALETTES, SKIN_TEMPLATE_META
except Exception:
    try:
        from journal_store import SKIN_PALETTES, SKIN_TEMPLATE_META
    except Exception:
        SKIN_TEMPLATE_META = {
            "a1": {"id": "a1", "name": "奶油薄荷活页（薄荷小岛）", "en": "Mint Cream Journal"},
            "b1": {"id": "b1", "name": "像素掌机存档（复古像素）", "en": "Retro Pixel Cartridge"},
            "b2": {"id": "b2", "name": "复古牛皮手帐（活页手帐）", "en": "Craft Paper Journal"},
            "b3": {"id": "b3", "name": "梦幻水晶马卡龙（水晶扭蛋）", "en": "Crystal Gacha Pastel"},
            "c1": {"id": "c1", "name": "暗夜胶片票根（极光玻璃）", "en": "Cinema Film Ticket"},
            "d1": {"id": "d1", "name": "波普杂志拼贴（波普贴布）", "en": "Pop Zine Collage"},
        }
        SKIN_PALETTES = {
            "a1": {
                "outer": "#eaf7f2", "card": "#fffdf8", "border": "#9edec7", "shadow": "#cbece0",
                "grid": "#e2f0ea", "accent": "#2ec49c", "accent2": "#ff8ec0", "accent_soft": "#e6faf3",
                "tag_bg": "#ffe5ef", "tag_fg": "#c84c7e", "ink": "#222926", "muted": "#6e7f78",
                "quote_bg": "#fff7e6", "quote_border": "#f0d6a4", "quote_fg": "#5d4a2c",
                "user_bg": "#e4f7f0", "bot_bg": "#ffeef5", "dark": False, "style": "looseleaf",
            },
            "b1": {
                "outer": "#d9e0f2", "card": "#f4f6fc", "border": "#222638", "shadow": "#9aa6c8",
                "grid": "#e1e6f4", "accent": "#4c6ef5", "accent2": "#f06595", "accent_soft": "#e7edff",
                "tag_bg": "#222638", "tag_fg": "#ffffff", "ink": "#1a1e2e", "muted": "#5c6480",
                "quote_bg": "#e7edff", "quote_border": "#222638", "quote_fg": "#1a1e2e",
                "user_bg": "#dce6ff", "bot_bg": "#ffe3ee", "dark": False, "style": "pixel",
            },
            "b2": {
                "outer": "#efe5d4", "card": "#fdf9f0", "border": "#c9b393", "shadow": "#dfd1ba",
                "grid": "#eadfce", "accent": "#c97a40", "accent2": "#d96b88", "accent_soft": "#f7ebd8",
                "tag_bg": "#f5e3c8", "tag_fg": "#8a4f22", "ink": "#2e241b", "muted": "#7d6a58",
                "quote_bg": "#f8efe0", "quote_border": "#d9be98", "quote_fg": "#59412b",
                "user_bg": "#f5e8d6", "bot_bg": "#fce9ee", "dark": False, "style": "looseleaf",
            },
            "b3": {
                "outer": "#f6ecfa", "card": "#ffffff", "border": "#e4c2f0", "shadow": "#e8d6f5",
                "grid": "#f2e6f8", "accent": "#9a7af6", "accent2": "#ff8ec0", "accent_soft": "#f5efff",
                "tag_bg": "#ffe8f3", "tag_fg": "#c84c88", "ink": "#282236", "muted": "#7b7091",
                "quote_bg": "#f8f0ff", "quote_border": "#dec4f7", "quote_fg": "#523c73",
                "user_bg": "#eee8ff", "bot_bg": "#ffeaf4", "dark": False, "style": "crystal",
            },
            "c1": {
                "outer": "#11121a", "card": "#1a1c28", "border": "#353952", "shadow": "#090a10",
                "grid": "#24273a", "accent": "#ff8ec0", "accent2": "#66e0be", "accent_soft": "#262a3f",
                "tag_bg": "#ff8ec0", "tag_fg": "#161822", "ink": "#f2f4fc", "muted": "#9399ba",
                "quote_bg": "#24273a", "quote_border": "#464c6e", "quote_fg": "#ffd4e7",
                "user_bg": "#28364a", "bot_bg": "#362842", "dark": True, "style": "film",
            },
            "d1": {
                "outer": "#fdf9ee", "card": "#fdf9ee", "border": "#16161a", "shadow": "#16161a",
                "grid": "#efe7d3", "accent": "#52e0ba", "accent2": "#ffe169", "accent_soft": "#ffeef4",
                "tag_bg": "#ff9ec0", "tag_fg": "#16161a", "ink": "#16161a", "muted": "#504d58",
                "quote_bg": "#c4b0f0", "quote_border": "#16161a", "quote_fg": "#16161a",
                "user_bg": "#fff6c2", "bot_bg": "#e4fbf4", "dark": False, "style": "pop",
            },
        }


DEFAULT_DISTRACTION_KEYWORDS = (
    "bilibili",
    "b站",
    "哔哩哔哩",
    "抖音",
    "douyin",
    "小红书",
    "xiaohongshu",
    "weibo",
    "微博",
    "steam",
    "鸣潮",
    "wuthering waves",
    "原神",
    "yuanshen",
    "崩坏",
    "starrail",
    "绝区零",
    "zenless",
    "youtube",
    "twitch",
    "虎牙",
    "斗鱼",
    "知乎",
    "贴吧",
    "netflix",
    "爱奇艺",
    "腾讯视频",
    "优酷",
)

# 标准艾宾浩斯遗忘曲线复习间隔：5min / 30min / 12h / 1d / 3d / 7d / 15d
EBBINGHAUS_INTERVALS_S = (
    5 * 60,           # 5 分钟
    30 * 60,          # 30 分钟
    12 * 3600,        # 12 小时
    24 * 3600,        # 1 天
    3 * 24 * 3600,    # 3 天
    7 * 24 * 3600,    # 7 天
    15 * 24 * 3600,   # 15 天
)

EBBINGHAUS_LABELS = (
    "5 分钟",
    "30 分钟",
    "12 小时",
    "1 天",
    "3 天",
    "7 天",
    "15 天",
)


def _strip_emoji_boxes(text):
    """过滤 CJK 字体无法渲染的彩色 Emoji 与控制修饰符，杜绝 PNG 出现豆腐块乱码。"""
    s = str(text or "")
    out = []
    for ch in s:
        cp = ord(ch)
        if (
            0x1F000 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x27BF
            or 0xFE00 <= cp <= 0xFE0F
            or 0xE0020 <= cp <= 0xE007F
            or cp in (0x200D, 0x20E3)
        ):
            continue
        out.append(ch)
    return "".join(out).strip()


def _replace_retry(tmp, path):
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.015 * (attempt + 1))


def _write_json_atomic(path, data):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    _replace_retry(tmp, path)


def _write_text_atomic(path, text):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = "%s.%d.tmp" % (path, threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    _replace_retry(tmp, path)


def _read_json_safe(path, default):
    if not path or not os.path.isfile(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data
    except Exception:
        return default


def _date_key(ts=None):
    t = time.time() if ts is None else float(ts)
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d")


def _format_duration_cn(seconds):
    sec = max(1, int(round(float(seconds))))
    if sec < 60:
        return "%d 秒" % sec
    mins = sec // 60
    rem = sec % 60
    if rem == 0 or mins >= 5:
        return "%d 分钟" % max(1, int(round(sec / 60.0)))
    return "%d 分 %d 秒" % (mins, rem)


def _empty_focus_stats():
    return {
        "version": 1,
        "total_sessions": 0,
        "total_focus_min": 0,
        "total_distraction_nudges": 0,
        "total_companions": 0,
        "last_completed_at": "",
        "daily": {},
    }


def _safe_int(val, default=0):
    if isinstance(val, bool) or val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        try:
            f = float(val)
            return int(round(f)) if math.isfinite(f) else default
        except (TypeError, ValueError):
            return default


def _safe_float(val, default=0.0):
    if isinstance(val, bool) or val is None:
        return default
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def load_focus_stats(root_dir):
    """安全读取本地 focus_stats.json（缺失或损坏时自动兜底）。"""
    path = os.path.join(root_dir, "focus_stats.json")
    raw = _read_json_safe(path, None)
    base = _empty_focus_stats()
    if not isinstance(raw, dict):
        return base
    base["total_sessions"] = _safe_int(raw.get("total_sessions"), 0)
    tfm = _safe_float(raw.get("total_focus_min"), 0.0)
    base["total_focus_min"] = int(round(tfm)) if abs(tfm - round(tfm)) < 1e-6 else round(tfm, 1)
    base["total_distraction_nudges"] = _safe_int(raw.get("total_distraction_nudges"), 0)
    base["total_companions"] = _safe_int(raw.get("total_companions"), 0)
    base["last_completed_at"] = str(raw.get("last_completed_at") or "")
    if isinstance(raw.get("daily"), dict):
        base["daily"] = dict(raw["daily"])
    return base


# ==============================================================================
# 1. FocusPomodoroGuard（零 Token 摸鱼抓包番茄钟）
# ==============================================================================

class FocusPomodoroGuard:
    """纯本地规则驱动的零 Token 摸鱼抓包番茄钟。

    - 支持自定义专注时长、宽限秒数、摸鱼进程/标题关键词以及防刷屏冷却；
    - 切到摸鱼应用超过宽限秒数后，返回 1 次软萌提醒事件（0 Token，带冷却）；
    - 到点返回完成庆祝事件，并将专注统计持久化到 <root>/focus_stats.json。
    """

    def __init__(self, root_dir, on_change=None, nudge_cooldown_s=300):
        self.root = root_dir
        self.stats_path = os.path.join(root_dir, "focus_stats.json")
        self.on_change = on_change
        self.default_cooldown_s = max(1.0, float(nudge_cooldown_s))
        self._lock = threading.RLock()

        # Session runtime state
        self._active = False
        self._label = ""
        self._duration_min = 25.0
        self._duration_s = 25.0 * 60.0
        self._grace_s = 120.0
        self._cooldown_s = self.default_cooldown_s
        self._keywords = list(DEFAULT_DISTRACTION_KEYWORDS)
        self._started_at = None
        self._ends_at = None
        self._last_tick_ts = None
        self._distraction_since = None
        self._distraction_total_s = 0.0
        self._distraction_hits = 0
        self._last_nudge_ts = None
        self._last_matched_keyword = ""
        self._last_matched_app = ""

    def _notify(self):
        if callable(self.on_change):
            try:
                self.on_change("focus")
            except Exception:
                pass

    def _normalize_keywords(self, distraction_keywords):
        if distraction_keywords is None:
            return [k.lower() for k in DEFAULT_DISTRACTION_KEYWORDS]
        cleaned = []
        seen = set()
        for raw in distraction_keywords:
            s = str(raw or "").strip().lower()
            if s and s not in seen:
                seen.add(s)
                cleaned.append(s)
        return cleaned

    def _match_distraction(self, foreground_proc, window_title):
        haystack = ("%s %s" % (foreground_proc or "", window_title or "")).lower().strip()
        if not haystack or not self._keywords:
            return ""
        for kw in self._keywords:
            if kw in haystack:
                return kw
        return ""

    def _update_stats(self, now_ts, sessions_delta=0, focus_min_delta=0.0,
                      nudges_delta=0, companions_delta=0, completed=False):
        stats = load_focus_stats(self.root)
        dk = _date_key(now_ts)
        daily = stats["daily"].get(dk)
        if not isinstance(daily, dict):
            daily = {"sessions": 0, "focus_min": 0, "distraction_nudges": 0, "companions": 0}

        if sessions_delta:
            stats["total_sessions"] += int(sessions_delta)
            daily["sessions"] = int(daily.get("sessions") or 0) + int(sessions_delta)
        if focus_min_delta:
            new_total = float(stats["total_focus_min"]) + float(focus_min_delta)
            stats["total_focus_min"] = int(round(new_total)) if abs(new_total - round(new_total)) < 1e-6 else round(new_total, 1)
            new_day = float(daily.get("focus_min") or 0) + float(focus_min_delta)
            daily["focus_min"] = int(round(new_day)) if abs(new_day - round(new_day)) < 1e-6 else round(new_day, 1)
        if nudges_delta:
            stats["total_distraction_nudges"] += int(nudges_delta)
            daily["distraction_nudges"] = int(daily.get("distraction_nudges") or 0) + int(nudges_delta)
        if companions_delta:
            stats["total_companions"] += int(companions_delta)
            daily["companions"] = int(daily.get("companions") or 0) + int(companions_delta)
        if completed:
            stats["last_completed_at"] = datetime.fromtimestamp(float(now_ts)).strftime("%Y-%m-%d %H:%M:%S")

        stats["daily"][dk] = daily
        _write_json_atomic(self.stats_path, stats)
        return stats

    def record_companion_interaction(self, count=1, now_ts=None):
        """记录桌伴陪伴互动次数，用于每周明信片统计。"""
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            stats = self._update_stats(now, companions_delta=max(1, int(count)))
        self._notify()
        return stats

    def get_stats(self):
        with self._lock:
            return load_focus_stats(self.root)

    def start(self, duration_min=25, distraction_grace_s=120,
              distraction_keywords=None, now_ts=None,
              nudge_cooldown_s=None, label=""):
        """开启一轮零 Token 摸鱼抓包番茄钟。"""
        now = time.time() if now_ts is None else _safe_float(now_ts, time.time())
        dmin = max(0.05, _safe_float(duration_min, 25.0))
        dsec = max(1.0, dmin * 60.0)
        grace = max(1.0, _safe_float(distraction_grace_s, 120.0))
        cooldown = self.default_cooldown_s if nudge_cooldown_s is None else max(1.0, _safe_float(nudge_cooldown_s, self.default_cooldown_s))

        with self._lock:
            self._active = True
            self._label = str(label or "").strip()
            self._duration_min = int(dmin) if abs(dmin - round(dmin)) < 1e-6 else round(dmin, 2)
            self._duration_s = dsec
            self._grace_s = grace
            self._cooldown_s = cooldown
            self._keywords = self._normalize_keywords(distraction_keywords)
            self._started_at = now
            self._ends_at = now + dsec
            self._last_tick_ts = now
            self._distraction_since = None
            self._distraction_total_s = 0.0
            self._distraction_hits = 0
            self._last_nudge_ts = None
            self._last_matched_keyword = ""
            self._last_matched_app = ""
            st = self._build_status_locked(now)

        self._notify()
        return {
            "ok": True,
            "status": st,
            "note": "番茄钟启动啦（%s 分钟），POYO 会乖乖帮你守着专注节奏～" % st["duration_min"],
        }

    def stop(self, now_ts=None):
        """手动结束当前番茄钟（不计入完成次数）。"""
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            was_active = self._active
            elapsed_s = max(0.0, now - self._started_at) if (was_active and self._started_at is not None) else 0.0
            self._active = False
            self._distraction_since = None
            self._last_matched_keyword = ""
            self._last_matched_app = ""
            st = self._build_status_locked(now)

        if was_active:
            self._notify()
        return {
            "ok": True,
            "was_active": was_active,
            "elapsed_s": round(elapsed_s, 1),
            "status": st,
            "note": "已暂停本次番茄钟，休息好随时再开一颗哦～" if was_active else "当前没有进行中的番茄钟",
        }

    def _build_status_locked(self, now):
        if self._active and self._started_at is not None and self._ends_at is not None:
            elapsed = max(0.0, min(self._duration_s, now - self._started_at))
            remaining = max(0.0, self._ends_at - now)
            progress = min(1.0, elapsed / self._duration_s) if self._duration_s > 0 else 1.0
            streak = max(0.0, now - self._distraction_since) if self._distraction_since is not None else 0.0
        else:
            elapsed = 0.0
            remaining = 0.0
            progress = 0.0
            streak = 0.0

        return {
            "active": self._active,
            "label": self._label,
            "duration_min": self._duration_min,
            "started_at": self._started_at,
            "ends_at": self._ends_at,
            "elapsed_s": round(elapsed, 1),
            "remaining_s": round(remaining, 1),
            "progress": round(progress, 4),
            "distraction_grace_s": self._grace_s,
            "nudge_cooldown_s": self._cooldown_s,
            "distraction_keywords": list(self._keywords),
            "is_distracted": self._distraction_since is not None,
            "distraction_streak_s": round(streak, 1),
            "distraction_hits": self._distraction_hits,
            "matched_keyword": self._last_matched_keyword,
            "stats": load_focus_stats(self.root),
        }

    def status(self, now_ts=None):
        """返回番茄钟当前运行状态与本地累计统计。"""
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            return self._build_status_locked(now)

    def _build_nudge_message(self, streak_s, matched_kw, hit_count):
        dur_str = _format_duration_cn(streak_s)
        if hit_count <= 1:
            return "抓到你偷摸鱼 %s 啦，再刷一会儿我就要提醒你回工位咯～" % dur_str
        if hit_count == 2:
            return "在「%s」旁边溜达 %s 啦，番茄钟还在滴答走呢，我们再专注冲一小段好不好～" % (matched_kw, dur_str)
        return "小耳朵听见你又摸鱼 %s 咯，先回来把这颗番茄收尾，等会儿我陪你痛快刷～" % dur_str

    def tick(self, now_ts=None, foreground_proc="", window_title=""):
        """推进番茄钟计时并进行纯本地摸鱼规则检查（0 Token）。

        返回值：
        - None：正常运行中，无须打扰；
        - dict(type="distraction_nudge", ...)：摸鱼超过宽限期且已过冷却期，返回软萌提醒；
        - dict(type="pomodoro_complete", ...)：番茄钟到点，返回庆祝事件并累加 focus_stats.json。
        """
        now = time.time() if now_ts is None else float(now_ts)
        event = None
        should_notify = False

        with self._lock:
            if not self._active:
                return None

            prev_ts = self._last_tick_ts if self._last_tick_ts is not None else now
            dt = max(0.0, now - prev_ts)
            self._last_tick_ts = now

            # 1. 番茄钟到点检查
            if self._ends_at is not None and now >= self._ends_at:
                dmin = self._duration_min
                hits = self._distraction_hits
                dtotal = round(self._distraction_total_s, 1)
                self._active = False
                self._distraction_since = None
                self._last_matched_keyword = ""
                self._last_matched_app = ""

                stats = self._update_stats(
                    now,
                    sessions_delta=1,
                    focus_min_delta=dmin,
                    companions_delta=1,
                    completed=True,
                )
                if hits == 0:
                    msg = "叮咚！%s 分钟番茄钟满分达成，全程零摸鱼超厉害的，快伸个懒腰喝口水吧～" % dmin
                else:
                    msg = "叮咚！%s 分钟专注番茄钟完成啦，你超棒的，快休息一会儿奖励下自己吧～" % dmin

                event = {
                    "type": "pomodoro_complete",
                    "event": "complete",
                    "zero_token": True,
                    "duration_min": dmin,
                    "distraction_hits": hits,
                    "distraction_total_s": dtotal,
                    "total_sessions": stats["total_sessions"],
                    "total_focus_min": stats["total_focus_min"],
                    "message": msg,
                    "ts": now,
                }
                should_notify = True
            else:
                # 2. 纯本地摸鱼检测
                matched = self._match_distraction(foreground_proc, window_title)
                if matched:
                    if self._distraction_since is None:
                        self._distraction_since = now
                    else:
                        self._distraction_total_s += dt
                    self._last_matched_keyword = matched
                    self._last_matched_app = (foreground_proc or window_title or matched).strip()

                    streak_s = max(0.0, now - self._distraction_since)
                    cooldown_ok = (
                        self._last_nudge_ts is None
                        or (now - self._last_nudge_ts) >= self._cooldown_s
                    )
                    if streak_s >= self._grace_s and cooldown_ok:
                        self._last_nudge_ts = now
                        self._distraction_hits += 1
                        self._update_stats(now, nudges_delta=1, companions_delta=1)
                        msg = self._build_nudge_message(streak_s, matched, self._distraction_hits)
                        event = {
                            "type": "distraction_nudge",
                            "event": "distraction",
                            "zero_token": True,
                            "matched_keyword": matched,
                            "foreground_proc": str(foreground_proc or ""),
                            "window_title": str(window_title or ""),
                            "distraction_s": round(streak_s, 1),
                            "grace_s": self._grace_s,
                            "nudge_count": self._distraction_hits,
                            "remaining_s": round(max(0.0, self._ends_at - now), 1),
                            "message": msg,
                            "ts": now,
                        }
                        should_notify = True
                else:
                    # 回到专注界面：清零本次连续摸鱼计时（保留冷却时间戳防切屏刷屏）
                    self._distraction_since = None
                    self._last_matched_keyword = ""
                    self._last_matched_app = ""

        if should_notify:
            self._notify()
        return event


# ==============================================================================
# 2. VocabFlashcardStore（双语划词生词本 ＋ 艾宾浩斯轻复习）
# ==============================================================================

class VocabFlashcardStore:
    """双语划词生词本 + 标准艾宾浩斯遗忘曲线轻复习存储。

    - 持久化到 <root>/memory/study_vocab.json，并同步导出易读的 <root>/memory/study.md；
    - 复习间隔：5min / 30min / 12h / 1d / 3d / 7d / 15d；
    - 所有复习提示均为柔和气泡文案（non_intrusive=True），绝不强制弹窗打扰。
    """

    INTERVALS_S = EBBINGHAUS_INTERVALS_S
    INTERVAL_LABELS = EBBINGHAUS_LABELS

    def __init__(self, root_dir, on_change=None):
        self.root = root_dir
        self.memory_dir = os.path.join(root_dir, "memory")
        self.json_path = os.path.join(self.memory_dir, "study_vocab.json")
        self.md_path = os.path.join(self.memory_dir, "study.md")
        self.on_change = on_change
        self._lock = threading.RLock()
        os.makedirs(self.memory_dir, exist_ok=True)

    def _notify(self):
        if callable(self.on_change):
            try:
                self.on_change("vocab")
            except Exception:
                pass

    def _load_data_locked(self):
        raw = _read_json_safe(self.json_path, None)
        if not isinstance(raw, dict):
            return {"version": 1, "cards": [], "daily_reviews": {}}
        raw_cards = raw.get("cards") if isinstance(raw.get("cards"), list) else []
        cards = [c for c in raw_cards if isinstance(c, dict) and c.get("id")]
        daily = raw.get("daily_reviews") if isinstance(raw.get("daily_reviews"), dict) else {}
        return {"version": 1, "cards": cards, "daily_reviews": daily}

    def _save_data_locked(self, data):
        os.makedirs(self.memory_dir, exist_ok=True)
        _write_json_atomic(self.json_path, data)
        self._export_study_md_locked(data.get("cards") or [])

    def _export_study_md_locked(self, cards):
        mastered_cnt = sum(1 for c in cards if c.get("mastered"))
        lines = [
            "# POYO 记忆主题：双语生词本",
            "",
            "> 共收录 %d 张生词卡（已掌握 %d 张），按艾宾浩斯曲线（5分/30分/12时/1天/3天/7天/15天）轻复习。"
            % (len(cards), mastered_cnt),
            "",
        ]
        for c in cards:
            dt = str(c.get("created_date") or _date_key(c.get("created_at")))
            lang_tag = str(c.get("lang") or "en").upper()
            term = str(c.get("term") or "").replace("\n", " ").strip()
            meaning = str(c.get("meaning") or "").replace("\n", " ").strip()
            example = str(c.get("example") or "").replace("\n", " ").strip()
            stage = int(c.get("stage") or 0)
            stage_disp = min(stage + 1, len(self.INTERVALS_S))
            lbl = self.INTERVAL_LABELS[min(stage, len(self.INTERVAL_LABELS) - 1)]
            line = "- [%s] [%s] **%s** — %s" % (dt, lang_tag, term, meaning)
            if example:
                line += "（例：%s）" % example
            line += " [阶段 %d/%d · 间隔 %s]" % (stage_disp, len(self.INTERVALS_S), lbl)
            lines.append(line)
        _write_text_atomic(self.md_path, "\n".join(lines) + "\n")

    def export_study_md(self):
        """手动或同步导出可读的 memory/study.md 摘要，返回文件路径。"""
        with self._lock:
            data = self._load_data_locked()
            self._export_study_md_locked(data["cards"])
        return self.md_path

    def add_word(self, term, meaning, example="", lang="en", now_ts=None):
        """新增（或更新同语言同词条）生词卡片，初始进入艾宾浩斯第 1 阶段（5 分钟后轻复习）。"""
        t_clean = str(term or "").strip()
        m_clean = str(meaning or "").strip()
        e_clean = str(example or "").strip()
        l_clean = (str(lang or "en").strip().lower() or "en")[:12]
        if not t_clean or not m_clean:
            return {"ok": False, "note": "词条和释义都不能为空哦"}

        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            data = self._load_data_locked()
            cards = data["cards"]
            # 若已有同语言同词条则更新释义/例句，避免重复堆积
            for c in cards:
                if str(c.get("term") or "").strip().lower() == t_clean.lower() and str(c.get("lang") or "en").lower() == l_clean:
                    c["meaning"] = m_clean
                    if e_clean:
                        c["example"] = e_clean
                    self._save_data_locked(data)
                    out_card = dict(c)
                    self._notify()
                    return {
                        "ok": True,
                        "updated": True,
                        "card": out_card,
                        "note": "已更新生词「%s」的释义啦～" % t_clean,
                    }

            card = {
                "id": "v_" + uuid.uuid4().hex[:8],
                "term": t_clean,
                "meaning": m_clean,
                "example": e_clean,
                "lang": l_clean,
                "stage": 0,
                "review_count": 0,
                "remembered_count": 0,
                "forgot_count": 0,
                "mastered": False,
                "created_at": now,
                "created_date": _date_key(now),
                "last_reviewed_at": None,
                "last_reviewed_date": "",
                "next_review_at": now + self.INTERVALS_S[0],
            }
            cards.insert(0, card)
            self._save_data_locked(data)
            out_card = dict(card)

        self._notify()
        return {
            "ok": True,
            "updated": False,
            "card": out_card,
            "note": "已收进双语生词本「%s」，5 分钟后我会轻轻提醒你复习一次～" % t_clean,
        }

    def list_words(self, lang=None, due_only=False, now_ts=None):
        """列出全部（或按语言/到期状态筛选的）生词卡片。"""
        now = time.time() if now_ts is None else float(now_ts)
        l_filter = str(lang).strip().lower() if lang else None
        with self._lock:
            cards = list(self._load_data_locked()["cards"])
        result = []
        for c in cards:
            if l_filter and str(c.get("lang") or "en").lower() != l_filter:
                continue
            if due_only and float(c.get("next_review_at") or 0) > now:
                continue
            result.append(dict(c))
        return result

    def delete_word(self, wid):
        """按卡片 id 删除生词并同步更新 study.md。"""
        target_id = str(wid or "").strip()
        with self._lock:
            data = self._load_data_locked()
            cards = data["cards"]
            kept = [c for c in cards if c.get("id") != target_id]
            if len(kept) == len(cards):
                return {"ok": False, "note": "未找到该生词卡片"}
            data["cards"] = kept
            self._save_data_locked(data)
        self._notify()
        return {"ok": True, "deleted_id": target_id, "count": len(kept), "note": "已从生词本移除"}

    def pick_due_card(self, now_ts=None):
        """挑选一张最需要复习的到期生词卡，返回柔和轻打扰复习泡泡文案；无到期卡片返回 None。"""
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            cards = self._load_data_locked()["cards"]
            due = [c for c in cards if float(c.get("next_review_at") or 0) <= now]
            if not due:
                return None
            # 优先复习超期最久、阶段较靠前的卡片
            due.sort(key=lambda c: (float(c.get("next_review_at") or 0), int(c.get("stage") or 0)))
            chosen = dict(due[0])

        stage = int(chosen.get("stage") or 0)
        lbl = self.INTERVAL_LABELS[min(stage, len(self.INTERVAL_LABELS) - 1)]
        term = chosen["term"]
        meaning = chosen["meaning"]
        example = chosen.get("example") or ""

        bubble_text = "路过轻轻问一句～ 还记得「%s」是什么意思吗？（点开看释义，忙的话忽略我就好～）" % term
        reveal_text = "「%s」= %s" % (term, meaning)
        if example:
            reveal_text += " ｜ 例句：%s" % example

        return {
            "id": chosen["id"],
            "term": term,
            "meaning": meaning,
            "example": example,
            "lang": chosen.get("lang") or "en",
            "stage": stage,
            "interval_label": lbl,
            "next_review_at": chosen["next_review_at"],
            "overdue_s": round(max(0.0, now - float(chosen["next_review_at"])), 1),
            "non_intrusive": True,
            "zero_token": True,
            "bubble_text": bubble_text,
            "reveal_text": reveal_text,
            "card": chosen,
        }

    def mark_reviewed(self, wid, remembered=True, now_ts=None):
        """记录一次轻复习结果，按标准艾宾浩斯间隔推进或回退到 5 分钟重巩固。"""
        now = time.time() if now_ts is None else float(now_ts)
        target_id = str(wid or "").strip()
        with self._lock:
            data = self._load_data_locked()
            hit = None
            for c in data["cards"]:
                if c.get("id") == target_id:
                    hit = c
                    break
            if not hit:
                return {"ok": False, "note": "未找到该生词卡片"}

            dk = _date_key(now)
            day_rec = data["daily_reviews"].get(dk)
            if not isinstance(day_rec, dict):
                day_rec = {"reviewed": 0, "remembered": 0, "forgot": 0}
            day_rec["reviewed"] = int(day_rec.get("reviewed") or 0) + 1

            hit["review_count"] = int(hit.get("review_count") or 0) + 1
            hit["last_reviewed_at"] = now
            hit["last_reviewed_date"] = dk

            cur_stage = int(hit.get("stage") or 0)
            max_stage = len(self.INTERVALS_S) - 1
            if remembered:
                hit["remembered_count"] = int(hit.get("remembered_count") or 0) + 1
                day_rec["remembered"] = int(day_rec.get("remembered") or 0) + 1
                new_stage = min(cur_stage + 1, max_stage)
                hit["stage"] = new_stage
                if new_stage >= max_stage:
                    hit["mastered"] = True
                interval_s = self.INTERVALS_S[new_stage]
                interval_lbl = self.INTERVAL_LABELS[new_stage]
                hit["next_review_at"] = now + interval_s
                bubble_text = "太棒啦！记住「%s」了，%s 后我再轻轻问你一次～" % (hit["term"], interval_lbl)
            else:
                hit["forgot_count"] = int(hit.get("forgot_count") or 0) + 1
                day_rec["forgot"] = int(day_rec.get("forgot") or 0) + 1
                hit["stage"] = 0
                hit["mastered"] = False
                interval_s = self.INTERVALS_S[0]
                interval_lbl = self.INTERVAL_LABELS[0]
                hit["next_review_at"] = now + interval_s
                bubble_text = "没关系呀～「%s」是「%s」，%s 后我再陪你悄悄巩固一次～" % (
                    hit["term"], hit["meaning"], interval_lbl
                )

            data["daily_reviews"][dk] = day_rec
            self._save_data_locked(data)
            out_card = dict(hit)

        self._notify()
        return {
            "ok": True,
            "card": out_card,
            "remembered": bool(remembered),
            "stage": out_card["stage"],
            "interval_s": interval_s,
            "interval_label": interval_lbl,
            "next_review_at": out_card["next_review_at"],
            "non_intrusive": True,
            "zero_token": True,
            "bubble_text": bubble_text,
        }


# ==============================================================================
# 3. render_weekly_postcard（每周桌伴明信片 PNG · 900×560 · 零豆腐块）
# ==============================================================================

def _load_font(root_dir, name, size):
    from PIL import ImageFont
    module_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    candidates = [
        os.path.join(root_dir, "ui_electron", "renderer", "fonts", name),
        os.path.join(module_root, "ui_electron", "renderer", "fonts", name),
        os.path.join(root_dir, "ui_electron", "renderer", "fonts", "lxgw-wenkai.ttf"),
        os.path.join(module_root, "ui_electron", "renderer", "fonts", "lxgw-wenkai.ttf"),
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
    ]
    for fp in candidates:
        if fp and os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


_NO_START_PUNCT = set("，。、！？；：”’》）】～…·.,!?;:)]}")


def _wrap_text(draw, text, font, max_w):
    """中文排版避头点自动换行：绝不让逗号/句号/感叹号掉在行首。"""
    lines, cur = [], ""
    for ch in _strip_emoji_boxes(text):
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        test = cur + ch
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) > max_w and cur:
            if ch in _NO_START_PUNCT:
                # 避头点：把行尾最后一个非标点字拉到下一行与标点作伴
                if len(cur) >= 2 and cur[-1] not in _NO_START_PUNCT:
                    lines.append(cur[:-1])
                    cur = cur[-1] + ch
                else:
                    lines.append(cur + ch)
                    cur = ""
            else:
                lines.append(cur)
                cur = ch
        else:
            cur = test
    if cur:
        lines.append(cur)
    return lines or [""]


def _truncate_text(draw, text, font, max_w):
    s = _strip_emoji_boxes(text)
    if not s:
        return ""
    bb = draw.textbbox((0, 0), s, font=font)
    if (bb[2] - bb[0]) <= max_w:
        return s
    ell = "…"
    cur = ""
    for ch in s:
        test = cur + ch + ell
        tbb = draw.textbbox((0, 0), test, font=font)
        if (tbb[2] - tbb[0]) > max_w:
            break
        cur += ch
    return (cur + ell) if cur else ell


def _draw_paw(draw, cx, cy, r, fill):
    # 主掌垫（饱满柔和圆角椭圆）
    draw.ellipse([cx - r * 0.50, cy - r * 0.08, cx + r * 0.50, cy + r * 0.62], fill=fill)
    # 4 颗小肉垫（间距舒展，缩小时也不会糊成一团）
    tr = r * 0.20
    for dx, dy in ((-0.58, -0.18), (-0.23, -0.52), (0.23, -0.52), (0.58, -0.18)):
        draw.ellipse(
            [cx + dx * r - tr, cy + dy * r - tr * 1.12,
             cx + dx * r + tr, cy + dy * r + tr * 1.12],
            fill=fill,
        )


def _draw_star4(draw, cx, cy, r, fill):
    draw.polygon([
        (cx, cy - r), (cx + r * 0.30, cy - r * 0.30), (cx + r, cy),
        (cx + r * 0.30, cy + r * 0.30), (cx, cy + r),
        (cx - r * 0.30, cy + r * 0.30), (cx - r, cy), (cx - r * 0.30, cy - r * 0.30),
    ], fill=fill)


def _draw_heart(draw, cx, cy, r, fill):
    draw.ellipse([cx - r * 0.96, cy - r * 0.72, cx + r * 0.04, cy + r * 0.28], fill=fill)
    draw.ellipse([cx - r * 0.04, cy - r * 0.72, cx + r * 0.96, cy + r * 0.28], fill=fill)
    draw.polygon([
        (cx - r * 0.90, cy - r * 0.06),
        (cx + r * 0.90, cy - r * 0.06),
        (cx, cy + r * 0.92),
    ], fill=fill)


def _draw_clock(draw, cx, cy, r, color, sw=2):
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color, width=sw)
    draw.line([(cx, cy), (cx, cy - r * 0.54)], fill=color, width=sw)
    draw.line([(cx, cy), (cx + r * 0.44, cy + r * 0.14)], fill=color, width=sw)


def _draw_book(draw, cx, cy, r, color, sw=2):
    draw.rounded_rectangle([cx - r * 0.86, cy - r * 0.72, cx + r * 0.86, cy + r * 0.72],
                           radius=max(3, int(r * 0.28)), outline=color, width=sw)
    draw.line([(cx, cy - r * 0.70), (cx, cy + r * 0.70)], fill=color, width=sw)


def _draw_flashcard_icon(draw, cx, cy, r, color, sw=2):
    draw.rounded_rectangle([cx - r * 0.88, cy - r * 0.62, cx + r * 0.88, cy + r * 0.62],
                           radius=max(3, int(r * 0.30)), outline=color, width=sw)
    draw.line([(cx - r * 0.48, cy - r * 0.12), (cx + r * 0.48, cy - r * 0.12)], fill=color, width=sw)
    draw.line([(cx - r * 0.48, cy + r * 0.24), (cx + r * 0.22, cy + r * 0.24)], fill=color, width=sw)


def _detect_user_name(root_dir):
    """从本地 memory/global.md 温柔识别主人称呼（缺失时回退「亲爱的桌搭档」）。"""
    gpath = os.path.join(root_dir, "memory", "global.md")
    if os.path.isfile(gpath):
        try:
            with open(gpath, "r", encoding="utf-8") as f:
                txt = f.read()
            m = re.search(r"主人叫([^\s，,。！!？?（(]{1,8})", txt)
            if m and m.group(1).strip():
                return m.group(1).strip()
        except Exception:
            pass
    return "亲爱的桌搭档"


def _collect_weekly_stats(root_dir, now_dt=None):
    """安全聚合 focus_stats.json / journals/index.json / memory/ 的本周统计（全容错空数据）。"""
    now = now_dt or datetime.now()
    week_dates = {(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(7)}
    start_dt = now - timedelta(days=6)
    date_range = "%s — %s" % (start_dt.strftime("%Y.%m.%d"), now.strftime("%Y.%m.%d"))

    # 1. Focus stats
    fstats = load_focus_stats(root_dir)
    daily = fstats.get("daily") or {}
    weekly_sessions = 0
    weekly_focus_min = 0.0
    weekly_companions = 0
    has_daily_in_week = False
    for dk, rec in daily.items():
        if dk in week_dates and isinstance(rec, dict):
            has_daily_in_week = True
            weekly_sessions += _safe_int(rec.get("sessions"), 0)
            weekly_focus_min += _safe_float(rec.get("focus_min"), 0.0)
            weekly_companions += _safe_int(rec.get("companions"), 0)
    if not has_daily_in_week and not daily:
        weekly_sessions = _safe_int(fstats.get("total_sessions"), 0)
        weekly_focus_min = _safe_float(fstats.get("total_focus_min"), 0.0)
        weekly_companions = _safe_int(fstats.get("total_companions"), 0)

    # 2. Journals index（聚合页数、互动记录条数、陪看时长与最新封面图）
    j_path = os.path.join(root_dir, "journals", "index.json")
    j_raw = _read_json_safe(j_path, None)
    entries = []
    if isinstance(j_raw, dict) and isinstance(j_raw.get("entries"), list):
        entries = j_raw["entries"]
    elif isinstance(j_raw, list):
        entries = j_raw
    weekly_journals = 0
    weekly_journal_notes = 0
    weekly_journal_min = 0
    latest_cover_path = ""
    for e in entries:
        if not isinstance(e, dict):
            continue
        created = str(e.get("created_at") or "").strip()[:10]
        if created in week_dates or not created:
            weekly_journals += 1
            weekly_journal_notes += max(0, _safe_int(e.get("notes_count"), 0))
            weekly_journal_min += max(0, _safe_int(e.get("duration_min"), 0))
            if not latest_cover_path:
                for rel in (e.get("images") or []):
                    cand = os.path.join(root_dir, "journals", str(rel).replace("/", os.sep))
                    if os.path.isfile(cand):
                        latest_cover_path = cand
                        break

    # 3. Memory + Vocab
    mem_dir = os.path.join(root_dir, "memory")
    v_path = os.path.join(mem_dir, "study_vocab.json")
    v_raw = _read_json_safe(v_path, None)
    vocab_cards = []
    vocab_remembered = 0
    highlight_words = []
    if isinstance(v_raw, dict):
        if isinstance(v_raw.get("cards"), list):
            vocab_cards = [c for c in v_raw["cards"] if isinstance(c, dict)]
        daily_rev = v_raw.get("daily_reviews") if isinstance(v_raw.get("daily_reviews"), dict) else {}
        for dk, rec in daily_rev.items():
            if dk in week_dates and isinstance(rec, dict):
                vocab_remembered += _safe_int(rec.get("remembered"), 0)
        if vocab_remembered == 0 and vocab_cards:
            vocab_remembered = sum(_safe_int(c.get("remembered_count"), 0) for c in vocab_cards)
        highlight_words = [str(c.get("term") or "").strip() for c in vocab_cards[:3] if str(c.get("term") or "").strip()]

    memory_items = 0
    if os.path.isdir(mem_dir):
        try:
            for fn in os.listdir(mem_dir):
                if not fn.endswith(".md") or fn == "study.md":
                    continue
                fp = os.path.join(mem_dir, fn)
                if not os.path.isfile(fp):
                    continue
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        for ln in f:
                            s = ln.strip()
                            if s.startswith("- "):
                                memory_items += 1
                except Exception:
                    continue
        except Exception:
            pass

    # 若未单独记录 companions，按本周真实陪看互动条数 / 番茄 / 手帐 / 复习综合统计
    if weekly_companions == 0:
        if weekly_journal_notes > 0:
            weekly_companions = weekly_journal_notes + weekly_sessions + vocab_remembered
        else:
            weekly_companions = weekly_sessions + weekly_journals + (1 if vocab_remembered > 0 else 0)
    elif weekly_journal_notes > 0:
        weekly_companions = max(weekly_companions, weekly_journal_notes)

    focus_min_val = int(round(weekly_focus_min)) if abs(weekly_focus_min - round(weekly_focus_min)) < 1e-6 else round(weekly_focus_min, 1)

    return {
        "companions": int(weekly_companions),
        "focus_min": focus_min_val,
        "pomodoro_sessions": int(weekly_sessions),
        "journal_pages": int(weekly_journals),
        "journal_min": int(weekly_journal_min),
        "journal_notes": int(weekly_journal_notes),
        "total_journals": len(entries),
        "vocab_remembered": int(vocab_remembered),
        "vocab_total": len(vocab_cards),
        "memory_items": int(memory_items),
        "highlight_words": highlight_words,
        "latest_cover_path": latest_cover_path,
        "date_range": date_range,
        "stamp_date": now.strftime("%m.%d"),
        "stamp_year": now.strftime("%Y"),
        "user_name": _detect_user_name(root_dir),
        "greeting": "",
    }


def _pick_warm_greeting(st):
    custom = _strip_emoji_boxes(st.get("greeting") or "")
    if custom:
        return custom
    fmin = float(st.get("focus_min") or 0)
    jpages = int(st.get("journal_pages") or 0)
    vrem = int(st.get("vocab_remembered") or 0)
    comp = int(st.get("companions") or 0)

    if fmin <= 0 and jpages <= 0 and vrem <= 0 and comp <= 0:
        return "新的一周刚刚翻开空白页，不管忙碌还是发呆，POYO 都会乖乖蹲在桌面陪着你呀～"
    if fmin >= 120:
        return "这周一起稳稳专注了 %s 分钟，每一颗番茄都亮晶晶的，记得奖励自己一杯喜欢的饮品哦～" % st["focus_min"]
    if jpages > 0 and vrem > 0:
        return "这周既一起写了 %d 页陪看手帐，又悄悄记牢了 %d 张生词卡，快乐和进步都被我们攒进罐子啦～" % (jpages, vrem)
    if vrem > 0:
        return "这周轻松复习记住了 %d 张新卡片，一点点积累最温柔也最有力量，下周我们继续慢慢走呀～" % vrem
    if jpages > 0:
        return "这周和你一起定格了 %d 页珍贵手帐，屏幕亮起的时候，有我在角落陪着你就不会孤单啦～" % jpages
    return "这周一共陪伴了 %d 次、专注 %s 分钟，谢谢你允许我住在桌面一角，下周也要照顾好自己呀～" % (comp, st["focus_min"])


def _draw_perforated_stamp(canvas, draw, x, y, w, h, pal, f_code, f_tiny, S, cover_path="", stamp_year="2026"):
    """绘制带真实锯齿邮票边的 2x 超采样矢量邮票框（统一精致猫爪插画，跨 6 套皮肤零违和）。"""
    stamp_bg = "#252940" if pal["dark"] else pal["outer"]
    draw.rectangle([x, y, x + w, y + h], fill=stamp_bg, outline=pal["border"], width=int(1.6 * S))
    # 真实邮票齿孔（外缘均匀半圆切口，纸色与底卡形成精致层次）
    hole_r = 4.2 * S
    step = 15 * S
    for px in range(int(x + 9 * S), int(x + w - 4 * S), int(step)):
        draw.ellipse([px - hole_r, y - hole_r, px + hole_r, y + hole_r], fill=pal["card"])
        draw.ellipse([px - hole_r, y + h - hole_r, px + hole_r, y + h + hole_r], fill=pal["card"])
    for py in range(int(y + 9 * S), int(y + h - 4 * S), int(step)):
        draw.ellipse([x - hole_r, py - hole_r, x + hole_r, py + hole_r], fill=pal["card"])
        draw.ellipse([x + w - hole_r, py - hole_r, x + w + hole_r, py + hole_r], fill=pal["card"])

    pad = 12 * S
    ix1, iy1, ix2, iy2 = x + pad, y + pad, x + w - pad, y + h - pad
    draw.rounded_rectangle(
        [ix1, iy1, ix2, iy2],
        radius=8 * S,
        fill=pal["card"] if not pal["dark"] else pal["accent_soft"],
        outline=pal["accent"],
        width=int(1.6 * S),
    )

    cx = x + w // 2
    cy = y + h // 2 - 4 * S
    _draw_paw(draw, cx, cy, 22 * S, pal["accent"])
    _draw_star4(draw, ix1 + 16 * S, iy1 + 17 * S, 5.5 * S, pal["accent2"])
    _draw_star4(draw, ix2 - 16 * S, iy2 - 34 * S, 5.5 * S, pal["accent2"])
    yr = _strip_emoji_boxes(stamp_year or "2026")
    ybb = draw.textbbox((0, 0), yr, font=f_code)
    draw.text((ix2 - (ybb[2] - ybb[0]) - 8 * S, iy1 + 7 * S), yr, fill=pal["accent"], font=f_code)
    lbl = "POYO MAIL"
    lbb = draw.textbbox((0, 0), lbl, font=f_tiny)
    draw.text((x + (w - (lbb[2] - lbb[0])) // 2, iy2 - 20 * S), lbl, fill=pal["ink"], font=f_tiny)


def _draw_paw_postmark(draw, cx, cy, r, stamp_date, pal, f_tiny, S, wave_left_limit):
    """绘制清晰抗锯齿的圆形猫爪邮戳 + 精致细波浪邮销线（不压盖邮票主画框、不越界中线）。"""
    ink = pal["accent2"]
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=ink, width=int(1.8 * S))
    draw.ellipse([cx - r + 4.5 * S, cy - r + 4.5 * S, cx + r - 4.5 * S, cy + r - 4.5 * S], outline=ink, width=max(1, int(1.0 * S)))
    # 上半部分清晰小猫爪，下半部分干净居中日期
    _draw_paw(draw, cx, cy - 9.5 * S, 10.5 * S, ink)
    date_clean = _strip_emoji_boxes(stamp_date or "")
    bbox = draw.textbbox((0, 0), date_clean, font=f_tiny)
    tw = bbox[2] - bbox[0]
    draw.text((cx - tw // 2, cy + 7 * S), date_clean, fill=ink, font=f_tiny)

    # 左侧 3 条细腻短波浪邮销线（严格限制在 wave_left_limit 右侧，绝不撞中线）
    start_x = cx - r - 7 * S
    max_len = max(24 * S, min(58 * S, start_x - wave_left_limit))
    if max_len >= 20 * S:
        steps = 22
        for row in (-10 * S, 0, 10 * S):
            pts = []
            for i in range(steps + 1):
                wx = start_x - (max_len * i / steps)
                wy = cy + row + math.sin(i * 0.72) * (2.6 * S)
                pts.append((wx, wy))
            draw.line(pts, fill=ink, width=int(1.5 * S))


def render_weekly_postcard(root_dir, out_path, skin="a1", stats=None):
    """渲染 900x560 每周桌伴明信片 PNG（2x 超采样抗锯齿 + 6 套皮肤联动 + 邮票框 + 猫爪邮戳 + 中文避头点 + 零豆腐块）。"""
    from PIL import Image, ImageDraw

    sk = skin if skin in SKIN_PALETTES else "a1"
    pal = SKIN_PALETTES[sk]
    skin_name = SKIN_TEMPLATE_META.get(sk, {}).get("name", "奶油薄荷活页").split("（")[0]

    S = 2  # 2x 超采样抗锯齿渲染，最后 LANCZOS 缩回 900x560
    W0, H0 = 900, 560
    W, H = W0 * S, H0 * S

    resolved = _collect_weekly_stats(root_dir)
    if isinstance(stats, dict):
        usage_calls = int(stats.get("usage_today_calls") or 0)
        for k, v in stats.items():
            if k == "usage_today_calls":
                continue
            if v is not None:
                resolved[k] = v
        if usage_calls > 0 and "companions" not in stats:
            resolved["companions"] = max(int(resolved.get("companions") or 0), usage_calls)

    greeting = _pick_warm_greeting(resolved)
    resolved["greeting"] = greeting

    f_title = _load_font(root_dir, "dotgothic16.ttf" if sk == "b1" else "lxgw-marker-gothic.ttf", 29 * S)
    f_num = _load_font(root_dir, "fredoka-600.ttf", 30 * S)
    f_num_zero = _load_font(root_dir, "fredoka-600.ttf", 24 * S)
    f_body = _load_font(root_dir, "lxgw-wenkai.ttf", 18 * S)
    f_sm = _load_font(root_dir, "lxgw-wenkai.ttf", 15 * S)
    f_tiny = _load_font(root_dir, "lxgw-wenkai.ttf", 12 * S)
    f_code = _load_font(root_dir, "fredoka-600.ttf", 13 * S)
    f_post = _load_font(root_dir, "fredoka-600.ttf", 11 * S)

    canvas = Image.new("RGB", (W, H), pal["outer"])
    draw = ImageDraw.Draw(canvas)

    # 外框阴影与明信片本体
    if pal["style"] == "pixel":
        draw.rectangle([28 * S, 28 * S, W - 18 * S, H - 18 * S], fill=pal["shadow"])
        draw.rectangle([22 * S, 22 * S, W - 24 * S, H - 24 * S], fill=pal["card"], outline=pal["border"], width=3 * S)
    elif pal["style"] == "pop":
        draw.rounded_rectangle([30 * S, 30 * S, W - 16 * S, H - 16 * S], radius=22 * S, fill=pal["shadow"])
        draw.rounded_rectangle([22 * S, 22 * S, W - 24 * S, H - 24 * S], radius=22 * S, fill=pal["card"], outline=pal["border"], width=3 * S)
    else:
        draw.rounded_rectangle([27 * S, 27 * S, W - 19 * S, H - 19 * S], radius=24 * S, fill=pal["shadow"])
        draw.rounded_rectangle([22 * S, 22 * S, W - 24 * S, H - 24 * S], radius=24 * S, fill=pal["card"], outline=pal["border"], width=int(1.8 * S))

    # 柔和纸面小圆点纹理
    for gx in range(52 * S, W - 46 * S, 26 * S):
        for gy in range(52 * S, H - 46 * S, 26 * S):
            draw.ellipse([gx - S, gy - S, gx + S, gy + S], fill=pal["grid"])

    # 上下航空明信片细色条
    strip_colors = (pal["accent"], pal["accent2"])
    for idx, sx in enumerate(range(54 * S, W - 74 * S, 36 * S)):
        col = strip_colors[idx % 2]
        draw.rounded_rectangle([sx, 28 * S, sx + 20 * S, 33 * S], radius=3 * S, fill=col)
        draw.rounded_rectangle([sx, H - 35 * S, sx + 20 * S, H - 30 * S], radius=3 * S, fill=col)

    # 经典明信片中右虚线分割
    div_x = 556 * S
    for dy in range(56 * S, H - 56 * S, 16 * S):
        draw.line([(div_x, dy), (div_x, min(dy + 8 * S, H - 56 * S))], fill=pal["border"], width=int(1.5 * S))

    # ==================== 左侧：本周陪伴数据 + 暖心寄语 ====================
    lx = 48 * S
    lw = div_x - lx - 26 * S
    y = 52 * S

    # 顶部粉色小胶囊标签
    pill_w = 198 * S
    draw.rounded_rectangle([lx, y, lx + pill_w, y + 30 * S], radius=15 * S, fill=pal["tag_bg"])
    _draw_paw(draw, lx + 19 * S, y + 15 * S, 8 * S, pal["tag_fg"])
    draw.text((lx + 34 * S, y + 6 * S), "POYO 每周桌伴明信片", fill=pal["tag_fg"], font=f_sm)

    # 右对齐日期区间
    dr_text = _strip_emoji_boxes(resolved.get("date_range") or "")
    dr_bb = draw.textbbox((0, 0), dr_text, font=f_tiny)
    draw.text((lx + lw - (dr_bb[2] - dr_bb[0]), y + 8 * S), dr_text, fill=pal["muted"], font=f_tiny)
    y += 44 * S

    # 主标题
    draw.text((lx, y), _strip_emoji_boxes("本周桌面陪伴小记"), fill=pal["ink"], font=f_title)
    y += 46 * S

    # 2x2 数据卡片（零数据温柔展示，不突兀）
    gap = 14 * S
    card_w = (lw - gap) // 2
    card_h = 96 * S

    comp_n = int(resolved.get("companions") or 0)
    f_min = resolved.get("focus_min") or 0
    f_sess = int(resolved.get("pomodoro_sessions") or 0)
    j_pages = int(resolved.get("journal_pages") or 0)
    j_min = int(resolved.get("journal_min") or 0)
    v_rem = int(resolved.get("vocab_remembered") or 0)
    v_tot = int(resolved.get("vocab_total") or 0)

    metrics = [
        (
            "本周陪伴",
            str(comp_n),
            "次互动" if comp_n > 0 else "随时喊我聊聊天",
            comp_n > 0,
            "heart",
            pal["accent2"],
        ),
        (
            "专注番茄",
            str(f_min) if (f_min or f_sess) else "0",
            ("分钟 · %d 颗" % f_sess) if (f_min or f_sess) else "随时开启第一颗",
            bool(f_min or f_sess),
            "clock",
            pal["accent"],
        ),
        (
            "陪看手帐",
            str(j_pages),
            ("页 · %d 分钟" % j_min) if (j_pages > 0 and j_min > 0) else ("页本周手帐" if j_pages > 0 else "开陪看自动记手帐"),
            j_pages > 0,
            "book",
            pal["accent"],
        ),
        (
            "记住新卡",
            str(v_rem),
            ("张 · 共 %d 词" % v_tot) if (v_rem > 0 or v_tot > 0) else "划词即可收进词卡",
            bool(v_rem > 0 or v_tot > 0),
            "card",
            pal["accent2"],
        ),
    ]

    for idx, (label, val_s, unit_s, has_val, icon_kind, icon_col) in enumerate(metrics):
        col_i = idx % 2
        row_i = idx // 2
        mx = lx + col_i * (card_w + gap)
        my = y + row_i * (card_h + gap)
        fill_c = pal["accent_soft"] if (idx in (0, 3)) else pal["user_bg"]
        draw.rounded_rectangle(
            [mx, my, mx + card_w, my + card_h],
            radius=14 * S,
            fill=fill_c,
            outline=pal["border"],
            width=(2 * S) if pal["style"] in ("pop", "pixel") else int(1.2 * S),
        )
        # 圆形柔底小徽章 + 矢量图标
        ix, iy = mx + 24 * S, my + 24 * S
        badge_r = 12 * S
        draw.ellipse([ix - badge_r, iy - badge_r, ix + badge_r, iy + badge_r], fill=pal["card"])
        if icon_kind == "heart":
            _draw_heart(draw, ix, iy + 0.5 * S, 6.2 * S, icon_col)
        elif icon_kind == "clock":
            _draw_clock(draw, ix, iy, 6.4 * S, icon_col, sw=int(1.6 * S))
        elif icon_kind == "book":
            _draw_book(draw, ix, iy, 6.4 * S, icon_col, sw=int(1.6 * S))
        else:
            _draw_flashcard_icon(draw, ix, iy, 6.4 * S, icon_col, sw=int(1.6 * S))

        draw.text((mx + 42 * S, my + 15 * S), _strip_emoji_boxes(label), fill=pal["muted"], font=f_sm)

        val_clean = _strip_emoji_boxes(val_s)
        if has_val:
            draw.text((mx + 18 * S, my + 46 * S), val_clean, fill=pal["ink"], font=f_num)
            vbb = draw.textbbox((0, 0), val_clean, font=f_num)
            vw = vbb[2] - vbb[0]
            unit_trim = _truncate_text(draw, unit_s, f_tiny, card_w - vw - 36 * S)
            draw.text((mx + 26 * S + vw, my + 58 * S), unit_trim, fill=pal["muted"], font=f_tiny)
        else:
            draw.text((mx + 18 * S, my + 49 * S), val_clean, fill=pal["muted"], font=f_num_zero)
            vbb = draw.textbbox((0, 0), val_clean, font=f_num_zero)
            vw = vbb[2] - vbb[0]
            unit_trim = _truncate_text(draw, unit_s, f_tiny, card_w - vw - 36 * S)
            draw.text((mx + 26 * S + vw, my + 57 * S), unit_trim, fill=pal["muted"], font=f_tiny)

    y += 2 * card_h + gap + 18 * S

    # 暖心寄语卡片（严格中文避头点换行）
    q_h = H - y - 62 * S
    draw.rounded_rectangle(
        [lx, y, lx + lw, y + q_h],
        radius=16 * S,
        fill=pal["quote_bg"],
        outline=pal["quote_border"],
        width=int(1.6 * S),
    )
    _draw_star4(draw, lx + 20 * S, y + 21 * S, 6.5 * S, pal["accent"])
    draw.text((lx + 33 * S, y + 12 * S), "暖心寄语", fill=pal["accent"], font=f_sm)
    g_lines = _wrap_text(draw, "“%s”" % greeting, f_body, lw - 38 * S)
    gy = y + 38 * S
    for ln in g_lines[:3]:
        draw.text((lx + 18 * S, gy), ln, fill=pal["quote_fg"], font=f_body)
        gy += 26 * S

    # ==================== 右侧：邮票框 + 独立清透猫爪邮戳 + 寄语栏 ====================
    rx = div_x + 26 * S
    rw = W - rx - 46 * S

    # 右上角齿孔邮票（优先嵌本周陪看手帐实拍，无图时绘精致猫爪）
    stamp_w, stamp_h = 132 * S, 148 * S
    stamp_x = rx + rw - stamp_w
    stamp_y = 50 * S
    _draw_perforated_stamp(
        canvas, draw, stamp_x, stamp_y, stamp_w, stamp_h,
        pal, f_code, f_post, S,
        cover_path=resolved.get("latest_cover_path") or "",
        stamp_year=resolved.get("stamp_year") or datetime.now().strftime("%Y"),
    )

    # 左上角精致明信片头标
    draw.text((rx, 54 * S), "WEEKLY", fill=pal["muted"], font=f_code)
    draw.text((rx, 71 * S), "POSTCARD", fill=pal["accent"], font=f_code)
    draw.text((rx, 92 * S), _strip_emoji_boxes(skin_name), fill=pal["muted"], font=f_tiny)

    # 独立清爽的圆形猫爪邮戳（放于邮票左下侧留白处，绝不撞坏邮票主图或中线）
    _draw_paw_postmark(
        draw,
        cx=stamp_x - 38 * S,
        cy=stamp_y + stamp_h - 28 * S,
        r=30 * S,
        stamp_date=resolved.get("stamp_date") or datetime.now().strftime("%m.%d"),
        pal=pal,
        f_tiny=f_post,
        S=S,
        wave_left_limit=rx + 2 * S,
    )

    # 四行经典明信片横线区（TO / FROM / MEMO / WISH）
    line_y = 240 * S
    user_label = _strip_emoji_boxes(resolved.get("user_name") or "亲爱的桌搭档")
    hl_words = [_strip_emoji_boxes(w) for w in (resolved.get("highlight_words") or []) if _strip_emoji_boxes(w)]
    mem_cnt = int(resolved.get("memory_items") or 0)
    if hl_words:
        kw_two = "本周生词：" + " / ".join(hl_words[:2])
        if (draw.textbbox((0, 0), kw_two, font=f_sm)[2] - draw.textbbox((0, 0), kw_two, font=f_sm)[0]) <= (rw - 60 * S):
            kw_line = kw_two
        else:
            kw_line = "本周生词：" + hl_words[0]
    elif mem_cnt > 0:
        kw_line = "记忆罐头 · 已珍藏 %d 条点滴" % mem_cnt
    else:
        kw_line = "陪伴模式 · 零打扰轻伴侣"

    addr_rows = [
        ("TO", user_label),
        ("FROM", "桌面小伴侣 POYO"),
        ("MEMO", kw_line),
        ("WISH", "屏幕亮起时，我都在角落陪你"),
    ]
    for prefix, content in addr_rows:
        draw.text((rx, line_y), prefix, fill=pal["accent"], font=f_code)
        trimmed = _truncate_text(draw, content, f_sm, rw - 58 * S)
        draw.text((rx + 56 * S, line_y - 2 * S), trimmed, fill=pal["ink"], font=f_sm)
        draw.line([(rx, line_y + 27 * S), (rx + rw, line_y + 27 * S)], fill=pal["border"], width=max(1, int(1.1 * S)))
        line_y += 56 * S

    # 底部落款
    footer_s = _strip_emoji_boxes("POYO · Pure Local Weekly Postcard")
    draw.text((lx, H - 52 * S), footer_s, fill=pal["muted"], font=f_tiny)
    _draw_paw(draw, W - 52 * S, H - 46 * S, 9.5 * S, pal["accent2"])

    # LANCZOS 超采样降采回 900x560
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
    final_img = canvas.resize((W0, H0), resample=resample)

    abs_out = os.path.abspath(out_path)
    out_parent = os.path.dirname(abs_out)
    if out_parent:
        os.makedirs(out_parent, exist_ok=True)
    tmp_out = abs_out + ".tmp"
    final_img.save(tmp_out, format="PNG", optimize=True)
    os.replace(tmp_out, abs_out)

    return {
        "ok": True,
        "path": abs_out,
        "width": W0,
        "height": H0,
        "skin": sk,
        "stats": resolved,
        "greeting": greeting,
        "note": "已生成每周桌伴明信片（%s）" % os.path.basename(abs_out),
    }
