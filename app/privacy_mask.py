# -*- coding: utf-8 -*-
"""纯 CPU 零显卡 · 截屏隐私马赛克防火墙（POYO v1.1+）。

仅依赖 Python 标准库与 Pillow，单次 1600×900 截图打码纯 CPU 耗时约 8~15ms，
用于在截图上传多模态模型前本地自动遮挡微信联系人侧栏、游戏 UID/特征码、
Windows 任务栏通知区以及用户自定义敏感区域。

所有异常均绝对安全降级，绝不破坏或丢失原始截图 bytes。
"""
import io
import math

VALID_STYLES = ("pixel", "blur", "solid")

DEFAULT_PRIVACY_CFG = {
    "enabled": False,
    "mask_wechat_sidebar": True,
    "mask_game_uid": True,
    "always_mask_uid": False,
    "mask_taskbar": False,
    "custom_rects": [],
    "style": "pixel",  # "pixel" | "blur" | "solid"
    "jpeg_quality": 78,
}

# 预设归一化遮罩矩形：(x1, y1, x2, y2)，取值范围 0.0~1.0
RECT_WECHAT_SIDEBAR = (0.0, 0.05, 0.24, 0.95)
RECT_GAME_UID_BR = (0.82, 0.92, 1.0, 1.0)
RECT_GAME_UID_BL = (0.0, 0.92, 0.18, 1.0)
RECT_TASKBAR = (0.0, 0.95, 1.0, 1.0)

# 微信进程关键词（小写子串）
_WECHAT_PROC_TOKENS = ("wechat", "weixin")
_WECHAT_EXACT_TITLES = ("微信", "wechat", "weixin")

# 常见游戏进程名/关键词（小写，覆盖鸣潮/原神/崩铁/明日方舟及主流带 UID 游戏）
_GAME_PROC_EXACT = {
    "client-win64-shipping.exe",
    "wuthering waves.exe",
    "wutheringwaves.exe",
    "yuanshen.exe",
    "genshinimpact.exe",
    "starrail.exe",
    "arknights.exe",
    "endfield.exe",
    "zenlesszonezero.exe",
    "bh3.exe",
    "nikke.exe",
    "onmyoji.exe",
    "pgr.exe",
    "dwrg.exe",
    "narakabladepoint.exe",
    "valorant-win64-shipping.exe",
    "league of legends.exe",
    "cs2.exe",
    "csgo.exe",
    "dota2.exe",
    "eldenring.exe",
    "cyberpunk2077.exe",
    "overwatch.exe",
    "r5apex.exe",
    "blackmyth.exe",
    "b1-win64-shipping.exe",
    "palworld-win64-shipping.exe",
    "monsterhunterwilds.exe",
    "monsterhunterworld.exe",
}

_GAME_PROC_SUBSTRINGS = (
    "wuthering",
    "yuanshen",
    "genshin",
    "starrail",
    "arknights",
    "endfield",
    "zenless",
    "snowbreak",
    "infinitynikki",
    "reverse1999",
    "honkai",
    "valorant",
    "naraka",
)

# 常见游戏窗口标题关键词（小写）
_GAME_TITLE_KEYWORDS = (
    "鸣潮",
    "wuthering waves",
    "原神",
    "genshin impact",
    "genshin",
    "崩坏：星穹铁道",
    "崩坏:星穹铁道",
    "星穹铁道",
    "崩铁",
    "honkai: star rail",
    "star rail",
    "明日方舟",
    "arknights",
    "终末地",
    "endfield",
    "绝区零",
    "zenless zone zero",
    "崩坏3",
    "崩坏三",
    "honkai impact",
    "尘白禁区",
    "snowbreak",
    "无限暖暖",
    "infinity nikki",
    "重返未来",
    "战双帕弥什",
    "阴阳师",
    "永劫无间",
    "无畏契约",
    "valorant",
    "英雄联盟",
    "黑神话",
)

# 云游戏网页标题关键词（即使运行在浏览器中也保护 UID）
_CLOUD_GAME_TITLES = (
    "云·原神",
    "云原神",
    "云·鸣潮",
    "云鸣潮",
    "云·星穹铁道",
    "云星穹铁道",
    "云·绝区零",
    "云绝区零",
)

# 明确的非游戏桌面应用进程（避免在微信聊鸣潮或浏览器看原神攻略时误触发游戏 UID 遮罩）
_NON_GAME_PROCS = {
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
    "cursor.exe",
    "antigravity.exe",
    "pycharm64.exe",
    "devenv.exe",
    "wps.exe",
    "wpp.exe",
    "et.exe",
    "winword.exe",
    "powerpnt.exe",
    "excel.exe",
    "notepad.exe",
    "notepad++.exe",
    "wechat.exe",
    "weixin.exe",
    "wechatappex.exe",
    "qq.exe",
    "dingtalk.exe",
    "feishu.exe",
    "discord.exe",
    "windowsterminal.exe",
    "powershell.exe",
    "pwsh.exe",
    "cmd.exe",
    "potplayermini64.exe",
    "vlc.exe",
    "mpv.exe",
    "bilibili.exe",
}

_MIN_NORM_SPAN = 1e-4


def _empty_stats():
    return {"masked": False, "regions": 0, "labels": []}


def _to_bool(value, default=False):
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off", ""):
            return False
        return default
    try:
        return bool(value)
    except Exception:
        return default


def _to_unit_float(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    if f < 0.0:
        return 0.0
    if f > 1.0:
        return 1.0
    return f


def _sanitize_rect(raw):
    """校验并归一化单个矩形为 [x1, y1, x2, y2]，非法项返回 None。"""
    if isinstance(raw, dict):
        if "rect" in raw and isinstance(raw["rect"], (list, tuple)):
            coords = raw["rect"]
        else:
            coords = (raw.get("x1"), raw.get("y1"), raw.get("x2"), raw.get("y2"))
    elif isinstance(raw, (list, tuple)):
        coords = raw
    else:
        return None

    if len(coords) != 4:
        return None

    parsed = [_to_unit_float(v) for v in coords]
    if any(v is None for v in parsed):
        return None

    x1, y1, x2, y2 = parsed
    if (x2 - x1) < _MIN_NORM_SPAN or (y2 - y1) < _MIN_NORM_SPAN:
        return None
    return [x1, y1, x2, y2]


def merge_privacy_cfg(user_cfg=None):
    """将用户配置安全合并到 DEFAULT_PRIVACY_CFG，永不抛异常、不修改入参。"""
    cfg = {
        "enabled": DEFAULT_PRIVACY_CFG["enabled"],
        "mask_wechat_sidebar": DEFAULT_PRIVACY_CFG["mask_wechat_sidebar"],
        "mask_game_uid": DEFAULT_PRIVACY_CFG["mask_game_uid"],
        "always_mask_uid": DEFAULT_PRIVACY_CFG["always_mask_uid"],
        "mask_taskbar": DEFAULT_PRIVACY_CFG["mask_taskbar"],
        "custom_rects": [],
        "style": DEFAULT_PRIVACY_CFG["style"],
        "jpeg_quality": DEFAULT_PRIVACY_CFG["jpeg_quality"],
    }
    if not isinstance(user_cfg, dict):
        return cfg

    for key in (
        "enabled",
        "mask_wechat_sidebar",
        "mask_game_uid",
        "always_mask_uid",
        "mask_taskbar",
    ):
        if key in user_cfg:
            cfg[key] = _to_bool(user_cfg[key], cfg[key])

    if "style" in user_cfg and isinstance(user_cfg["style"], str):
        st = user_cfg["style"].strip().lower()
        if st in VALID_STYLES:
            cfg["style"] = st

    if "jpeg_quality" in user_cfg and not isinstance(user_cfg["jpeg_quality"], bool):
        try:
            q = int(user_cfg["jpeg_quality"])
            cfg["jpeg_quality"] = max(30, min(95, q))
        except (TypeError, ValueError):
            pass

    raw_rects = user_cfg.get("custom_rects")
    if isinstance(raw_rects, (list, tuple)):
        clean_rects = []
        for item in raw_rects:
            rect = _sanitize_rect(item)
            if rect is not None:
                clean_rects.append(rect)
        cfg["custom_rects"] = clean_rects

    return cfg


def _normalize_proc_name(foreground_proc):
    if not isinstance(foreground_proc, str):
        return ""
    s = foreground_proc.strip().replace("/", "\\")
    if "\\" in s:
        s = s.rsplit("\\", 1)[-1]
    return s.lower()


def is_wechat_foreground(foreground_proc="", window_title=""):
    """判断前台窗口是否为微信客户端。"""
    proc = _normalize_proc_name(foreground_proc)
    if proc:
        return any(tok in proc for tok in _WECHAT_PROC_TOKENS)
    title = window_title.strip().lower() if isinstance(window_title, str) else ""
    return title in _WECHAT_EXACT_TITLES


def is_game_foreground(foreground_proc="", window_title=""):
    """判断前台窗口是否为常见游戏（鸣潮/原神/崩铁/明日方舟等）。"""
    proc = _normalize_proc_name(foreground_proc)
    title = window_title.strip().lower() if isinstance(window_title, str) else ""

    if proc:
        if proc in _GAME_PROC_EXACT or any(tok in proc for tok in _GAME_PROC_SUBSTRINGS):
            return True
        if proc in _NON_GAME_PROCS:
            # 浏览器运行云游戏时仍保护 UID，其他情况避免误伤办公/聊天窗口
            if title and any(kw in title for kw in _CLOUD_GAME_TITLES):
                return True
            return False

    if title and any(kw in title for kw in _GAME_TITLE_KEYWORDS):
        return True
    return False


def resolve_mask_regions(cfg=None, foreground_proc="", window_title=""):
    """根据隐私配置与前台上下文解析待遮罩区域列表：[(label, (x1, y1, x2, y2)), ...]。"""
    merged = merge_privacy_cfg(cfg)
    if not merged["enabled"]:
        return []

    regions = []
    if merged["mask_wechat_sidebar"] and is_wechat_foreground(foreground_proc, window_title):
        regions.append(("wechat_sidebar", RECT_WECHAT_SIDEBAR))

    if merged["mask_game_uid"] and (
        merged["always_mask_uid"] or is_game_foreground(foreground_proc, window_title)
    ):
        regions.append(("game_uid_br", RECT_GAME_UID_BR))
        regions.append(("game_uid_bl", RECT_GAME_UID_BL))

    if merged["mask_taskbar"]:
        regions.append(("taskbar", RECT_TASKBAR))

    for idx, rect in enumerate(merged["custom_rects"], start=1):
        regions.append((f"custom_{idx}", tuple(rect)))

    return regions


def _norm_to_px_box(rect, width, height):
    if width <= 0 or height <= 0:
        return None
    x1, y1, x2, y2 = rect
    px1 = max(0, min(width, int(round(x1 * width))))
    py1 = max(0, min(height, int(round(y1 * height))))
    px2 = max(0, min(width, int(round(x2 * width))))
    py2 = max(0, min(height, int(round(y2 * height))))
    if px2 <= px1 or py2 <= py1:
        return None
    return (px1, py1, px2, py2)


def _apply_region_style(img, box, style):
    from PIL import Image, ImageDraw, ImageFilter

    resampling = getattr(Image, "Resampling", Image)
    bilinear = getattr(resampling, "BILINEAR", Image.BILINEAR)
    nearest = getattr(resampling, "NEAREST", Image.NEAREST)

    reg = img.crop(box)
    rw, rh = reg.size

    if style == "blur":
        if rw >= 32 and rh >= 32:
            sw = max(1, rw // 2)
            sh = max(1, rh // 2)
            masked = (
                reg.resize((sw, sh), bilinear)
                .filter(ImageFilter.GaussianBlur(radius=8))
                .resize((rw, rh), bilinear)
            )
        else:
            radius = max(3, min(10, max(rw, rh) // 2))
            masked = reg.filter(ImageFilter.GaussianBlur(radius=radius))
        img.paste(masked, box)
        return

    if style == "solid":
        tint = Image.new("RGB", (rw, rh), (30, 35, 48))
        masked = Image.blend(reg, tint, 0.90)
        draw = ImageDraw.Draw(masked)
        if rw >= 4 and rh >= 4:
            draw.rectangle([0, 0, rw - 1, rh - 1], outline=(92, 108, 142), width=1)
        # 在足够大的遮罩区域中心绘制轻量纯矢量盾牌徽标（零字体依赖、零豆腐块）
        if rw >= 44 and rh >= 28:
            cx, cy = rw // 2, rh // 2
            s = max(7, min(16, min(rw, rh) // 4))
            shield_pts = [
                (cx, cy - s),
                (cx + int(s * 0.85), cy - int(s * 0.55)),
                (cx + int(s * 0.72), cy + int(s * 0.35)),
                (cx, cy + s),
                (cx - int(s * 0.72), cy + int(s * 0.35)),
                (cx - int(s * 0.85), cy - int(s * 0.55)),
            ]
            draw.polygon(shield_pts, fill=(56, 68, 96), outline=(146, 168, 214))
        img.paste(masked, box)
        return

    # 默认 "pixel"：复古马赛克（下采样再最近邻放大，纯 CPU < 1ms/区）
    block = max(10, min(20, max(rw, rh) // 18))
    small_w = max(1, rw // block)
    small_h = max(1, rh // block)
    masked = reg.resize((small_w, small_h), bilinear).resize((rw, rh), nearest)
    img.paste(masked, box)


def apply_privacy_mask_image(img, cfg=None, foreground_proc="", window_title=""):
    """对 PIL.Image 执行隐私打码，返回 (masked_image, stats)；异常时安全返回原图。"""
    try:
        merged = merge_privacy_cfg(cfg)
        regions = resolve_mask_regions(merged, foreground_proc, window_title)
        if not regions:
            return img, _empty_stats()

        work = img.convert("RGB") if img.mode != "RGB" else img.copy()
        w, h = work.size
        applied_labels = []
        style = merged["style"]

        for label, rect in regions:
            box = _norm_to_px_box(rect, w, h)
            if box is None:
                continue
            _apply_region_style(work, box, style)
            applied_labels.append(label)

        if not applied_labels:
            return img, _empty_stats()

        return work, {
            "masked": True,
            "regions": len(applied_labels),
            "labels": applied_labels,
        }
    except Exception:
        return img, _empty_stats()


def apply_privacy_mask(img_bytes, cfg=None, foreground_proc="", window_title=""):
    """对截图 bytes（JPEG/PNG）执行本地隐私打码。

    Args:
        img_bytes: 原始 JPEG/PNG 截图 bytes。
        cfg: 隐私配置 dict（可选，缺省按 DEFAULT_PRIVACY_CFG 合并）。
        foreground_proc: 前台进程名（如 "WeChat.exe" / "YuanShen.exe"）。
        window_title: 前台窗口标题（如 "鸣潮" / "明日方舟"）。

    Returns:
        tuple[bytes, dict]: (输出 JPEG bytes 或未改动原始 bytes,
                             {"masked": bool, "regions": int, "labels": list[str]})
    """
    try:
        merged = merge_privacy_cfg(cfg)
        regions = resolve_mask_regions(merged, foreground_proc, window_title)
        if not regions:
            return img_bytes, _empty_stats()

        if not isinstance(img_bytes, (bytes, bytearray, memoryview)) or len(img_bytes) == 0:
            return img_bytes, _empty_stats()

        from PIL import Image

        with Image.open(io.BytesIO(img_bytes)) as raw_im:
            if raw_im.mode != "RGB":
                im = raw_im.convert("RGB")
            else:
                raw_im.load()
                im = raw_im

            w, h = im.size
            applied_labels = []
            style = merged["style"]

            for label, rect in regions:
                box = _norm_to_px_box(rect, w, h)
                if box is None:
                    continue
                _apply_region_style(im, box, style)
                applied_labels.append(label)

            if not applied_labels:
                return img_bytes, _empty_stats()

            out_buf = io.BytesIO()
            im.save(out_buf, format="JPEG", quality=merged["jpeg_quality"])
            return out_buf.getvalue(), {
                "masked": True,
                "regions": len(applied_labels),
                "labels": applied_labels,
            }
    except Exception:
        return img_bytes, _empty_stats()
