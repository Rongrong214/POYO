# -*- coding: utf-8 -*-
"""POYO 可分享人格与技能卡带引擎（.poyo-card.png / .poyo-card.json）。

设计原则（POYO v1.1+ 拖拽吃卡带生态）：
1. 一图双用便携格式：
   - `.poyo-card.png` 既是一张可直接分享到小红书/B站/微信群的高颜值 640×380 收藏级卡带封面图，
     又通过标准 PNG `tEXt` chunk (`poyo_card_v1`) 无损内嵌完整 UTF-8 JSON 卡包；
   - 同时原生支持纯 `.poyo-card.json` 文件导入与导出。
2. 绝对零泄密安全红线（内置正则熔断器）：
   - 导出与导入双向过检：严禁包含任何 API Key (`sk-` / `AIza` / `ghp_` / `AKIA` / JWT 等)、
     密码、本机绝对路径（Windows 盘符 / UNC / Unix 家目录）、邮箱、手机号、身份证号、
     真实姓名/UID 等敏感隐私字段；
   - 严格校验 schema 版本、字段白名单与防恶意超长载荷上限。
3. 纯标准库 + Pillow，零额外依赖、全 CJK 内置字体 + 矢量图形，彻底杜绝豆腐块乱码。"""
import copy
import hashlib
import json
import os
import re
import struct
import zlib

CARD_FORMAT_VERSION = 1
PNG_CHUNK_KEY = "poyo_card_v1"
CARD_IMAGE_SIZE = (640, 380)

MAX_PNG_FILE_BYTES = 10 * 1024 * 1024   # 10 MB
MAX_JSON_FILE_BYTES = 128 * 1024        # 128 KB
MAX_CHUNK_JSON_BYTES = 64 * 1024        # 64 KB

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

VALID_SKINS = ("a1", "b1", "b2", "b3", "c1", "d1")
VALID_MEMORY_MODES = ("enabled", "pure_sop")

FIELD_LIMITS = {
    "id": 64,
    "name": 40,
    "tagline": 80,
    "author": 32,
    "max_tags": 6,
    "tag_len": 16,
    "shape": 32,
    "icon_style": 32,
    "persona_mode": 24,
    "persona_prompt": 1200,
    "topic_id": 32,
    "topic_name": 32,
    "topic_icon": 8,
    "max_topic_items": 20,
    "topic_item_len": 200,
    "skill_prompt": 800,
}

SKIN_CARD_THEMES = {
    "a1": {
        "label": "薄荷小岛", "outer": "#e5f6ef", "shell": "#fffdf8", "panel": "#f7fdf9",
        "border": "#88d6ba", "shadow": "#c6e9dc", "groove": "#d5efe5", "groove_hi": "#ffffff",
        "ink": "#1f2a26", "muted": "#62766f", "accent": "#2ec49c", "pin": "#e7c982",
        "pin_bg": "#4d5e57", "dark": False, "pixel": False,
    },
    "b1": {
        "label": "复古像素", "outer": "#d7def2", "shell": "#f3f6fd", "panel": "#ffffff",
        "border": "#222638", "shadow": "#97a4c9", "groove": "#cfd7ec", "groove_hi": "#ffffff",
        "ink": "#191d2e", "muted": "#5a6380", "accent": "#4c6ef5", "pin": "#f2c94c",
        "pin_bg": "#222638", "dark": False, "pixel": True,
    },
    "b2": {
        "label": "活页手帐", "outer": "#ede3d1", "shell": "#fdf8ef", "panel": "#f7efe1",
        "border": "#c5ae8c", "shadow": "#d8c9b0", "groove": "#e6d8c3", "groove_hi": "#fffdf9",
        "ink": "#2d2219", "muted": "#7a6654", "accent": "#c97a40", "pin": "#d4a656",
        "pin_bg": "#5e4936", "dark": False, "pixel": False,
    },
    "b3": {
        "label": "水晶扭蛋", "outer": "#f4eafb", "shell": "#ffffff", "panel": "#faf5ff",
        "border": "#d9b8f2", "shadow": "#e3cef4", "groove": "#ecdff8", "groove_hi": "#ffffff",
        "ink": "#282138", "muted": "#776b91", "accent": "#9a7af6", "pin": "#e8c47a",
        "pin_bg": "#4e4166", "dark": False, "pixel": False,
    },
    "c1": {
        "label": "极光玻璃", "outer": "#11131d", "shell": "#1b1e2e", "panel": "#23273b",
        "border": "#414769", "shadow": "#090a10", "groove": "#141624", "groove_hi": "#343a58",
        "ink": "#f2f4fc", "muted": "#9aa1c2", "accent": "#ff8ec0", "pin": "#f0c869",
        "pin_bg": "#0e1018", "dark": True, "pixel": False,
    },
    "d1": {
        "label": "波普贴布", "outer": "#fbf5e4", "shell": "#fffdf5", "panel": "#fff7da",
        "border": "#18181d", "shadow": "#18181d", "groove": "#f2e5b8", "groove_hi": "#ffffff",
        "ink": "#18181d", "muted": "#524e5b", "accent": "#52e0ba", "pin": "#ff9ec0",
        "pin_bg": "#18181d", "dark": False, "pixel": False,
    },
}


class CardSecurityError(ValueError):
    """安全红线熔断异常：检测到密钥、隐私或恶意字段时抛出。"""


class CardFormatError(ValueError):
    """卡片格式或 Schema 校验失败异常。"""


_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,63}$")

# 严禁出现在卡包任何层级的敏感键名
_FORBIDDEN_KEY_RE = re.compile(
    r"^(?:api[_-]?key|apikey|secret|secret[_-]?key|client[_-]?secret|password|passwd|pwd|"
    r"token|access[_-]?token|refresh[_-]?token|auth[_-]?token|authorization|private[_-]?key|"
    r"webdav[_-]?pass|cookie|session[_-]?id|real[_-]?name|id[_-]?card|phone|mobile|email|"
    r"uid|user[_-]?uid|local[_-]?path|home[_-]?dir)$",
    re.IGNORECASE,
)

# 零泄密正则熔断规则：(规则名, 说明, 正则)
_SENSITIVE_VALUE_RULES = (
    ("api_key_sk", "疑似 OpenAI/Anthropic/DeepSeek 密钥 (sk-)", re.compile(
        r"(?<![A-Za-z0-9_\-])sk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{16,}"
    )),
    ("api_key_google", "疑似 Google/Gemini 密钥 (AIza)", re.compile(
        r"(?<![A-Za-z0-9_\-])AIza[0-9A-Za-z\-_]{20,}"
    )),
    ("api_key_zhipu", "疑似智谱清言 API 密钥", re.compile(
        r"(?<![A-Za-z0-9])[0-9a-fA-F]{32}\.[0-9A-Za-z]{16}(?![A-Za-z0-9])"
    )),
    ("api_key_github", "疑似 GitHub Token", re.compile(
        r"(?<![A-Za-z0-9_\-])(?:gh[pousr]_[0-9A-Za-z]{20,}|github_pat_[0-9A-Za-z_]{20,})"
    )),
    ("api_key_aws", "疑似 AWS Access Key", re.compile(
        r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])"
    )),
    ("api_key_slack", "疑似 Slack Token", re.compile(
        r"(?<![A-Za-z0-9_\-])xox[baprs]-[0-9A-Za-z\-]{10,}"
    )),
    ("bearer_or_jwt", "疑似 Bearer Token 或 JWT 凭证", re.compile(
        r"(?:Bearer\s+[A-Za-z0-9\-._~+/]{16,}=*|eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,})"
    )),
    ("private_key_pem", "疑似私钥内容 (PRIVATE KEY)", re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    )),
    ("secret_assignment", "疑似明文密钥或密码赋值", re.compile(
        r"\b(?:api[_-]?key|secret[_-]?key|access[_-]?token|password|passwd|private[_-]?key|webdav[_-]?pass)\s*[:=]\s*[\"']?[^\s\"',;}{]{4,}",
        re.IGNORECASE,
    )),
    ("windows_abs_path", "疑似本机 Windows 绝对路径", re.compile(
        r"(?<![A-Za-z0-9])[A-Za-z]:\\[^\s\"'<>|]{2,}"
    )),
    ("unc_path", "疑似本机或局域网 UNC 路径", re.compile(
        r"\\\\[A-Za-z0-9_.\-]{2,}\\[^\s\"'<>|]+"
    )),
    ("unix_abs_path", "疑似本机 Unix/macOS 绝对路径", re.compile(
        r"(?:^|[\s\"'(\[=])/(?:Users|home|root|etc|var|opt|Volumes|mnt|private)/[^\s\"'<>|]+"
    )),
    ("email_address", "疑似个人邮箱地址", re.compile(
        r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(?![A-Za-z0-9._%+\-])"
    )),
    ("cn_phone", "疑似个人手机号", re.compile(
        r"(?<!\d)1[3-9]\d{9}(?!\d)"
    )),
    ("cn_id_card", "疑似个人身份证号", re.compile(
        r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
    )),
    ("privacy_identity", "疑似用户真实姓名/UID/账号隐私标记", re.compile(
        r"(?:真实姓名\s*[:：]|real[_\s]?name\s*[:=]|身份证号?\s*[:：]|手机号?\s*[:：]|微信号?\s*[:：]|(?:用户|玩家)?\buid\s*[:：=]\s*\d{4,})",
        re.IGNORECASE,
    )),
    ("control_chars", "包含非法控制字符或 NUL 字节", re.compile(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
    )),
)


def _scan_text_security(text, field_path=""):
    s = str(text or "")
    for rule_id, desc, pattern in _SENSITIVE_VALUE_RULES:
        if pattern.search(s):
            loc = ("（字段：%s）" % field_path) if field_path else ""
            raise CardSecurityError("安全熔断：%s%s，已拒绝处理该卡带" % (desc, loc))


def _scan_object_security(obj, path="root", depth=0):
    if depth > 12:
        raise CardSecurityError("安全熔断：卡带数据结构嵌套过深")
    if isinstance(obj, dict):
        for k, v in obj.items():
            ks = str(k)
            if _FORBIDDEN_KEY_RE.match(ks):
                raise CardSecurityError("安全熔断：检测到禁止携带的敏感字段名 (%s)" % ks)
            _scan_text_security(ks, field_path="%s.<key>" % path)
            _scan_object_security(v, path="%s.%s" % (path, ks), depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        if len(obj) > 64:
            raise CardSecurityError("安全熔断：列表字段长度超出安全上限 (%s)" % path)
        for idx, item in enumerate(obj):
            _scan_object_security(item, path="%s[%d]" % (path, idx), depth=depth + 1)
    elif isinstance(obj, str):
        _scan_text_security(obj, field_path=path)


def _normalize_hex_color(value, default_hex, field_name):
    raw = str(value if value is not None else default_hex).strip()
    if not raw:
        raw = default_hex
    if not _HEX_COLOR_RE.match(raw):
        raise CardFormatError("非法色值字段 %s：%r（需要 #RRGGBB 格式）" % (field_name, raw))
    if len(raw) == 4:
        raw = "#" + "".join(ch * 2 for ch in raw[1:])
    return raw.lower()


def _check_str(value, field_name, max_len, required=False, default=""):
    if value is None:
        if required:
            raise CardFormatError("缺少必填字段：%s" % field_name)
        return default
    if not isinstance(value, str):
        raise CardFormatError("字段 %s 必须为字符串" % field_name)
    s = value.strip()
    if required and not s:
        raise CardFormatError("字段 %s 不能为空" % field_name)
    if len(s) > max_len:
        raise CardSecurityError("安全拦截：字段 %s 超出最大长度限制（%d > %d）" % (field_name, len(s), max_len))
    return s


def validate_and_normalize_card(card_spec):
    """严格校验 schema、长度上限与零泄密安全红线，返回白名单净化后的标准卡包 dict。"""
    if not isinstance(card_spec, dict):
        raise CardFormatError("卡带数据必须是 JSON 对象")

    # 第一道防线：全对象递归扫描（包括任何未声明的额外字段）
    _scan_object_security(card_spec)

    ver = card_spec.get("version", CARD_FORMAT_VERSION)
    if isinstance(ver, bool) or ver != CARD_FORMAT_VERSION:
        raise CardFormatError("不支持的卡带版本：%r（当前仅支持 version=%d）" % (ver, CARD_FORMAT_VERSION))

    cid = _check_str(card_spec.get("id"), "id", FIELD_LIMITS["id"], required=True)
    if not _SLUG_RE.match(cid):
        raise CardFormatError("卡带 id 仅支持字母、数字、下划线和短横线：%r" % cid)

    name = _check_str(card_spec.get("name"), "name", FIELD_LIMITS["name"], required=True)
    tagline = _check_str(card_spec.get("tagline"), "tagline", FIELD_LIMITS["tagline"], required=False, default="")
    author = _check_str(card_spec.get("author"), "author", FIELD_LIMITS["author"], required=False, default="POYO 社区")
    badge_color = _normalize_hex_color(card_spec.get("badge_color"), "#ff9ec0", "badge_color")

    raw_tags = card_spec.get("tags", [])
    if not isinstance(raw_tags, list):
        raise CardFormatError("字段 tags 必须为字符串列表")
    if len(raw_tags) > FIELD_LIMITS["max_tags"]:
        raise CardSecurityError("安全拦截：tags 数量超出上限（最多 %d 个）" % FIELD_LIMITS["max_tags"])
    tags = []
    for idx, t in enumerate(raw_tags):
        ts = _check_str(t, "tags[%d]" % idx, FIELD_LIMITS["tag_len"], required=True)
        if ts not in tags:
            tags.append(ts)

    # appearance
    raw_app = card_spec.get("appearance")
    if raw_app is None:
        raw_app = {}
    if not isinstance(raw_app, dict):
        raise CardFormatError("字段 appearance 必须为对象")
    skin = _check_str(raw_app.get("skin"), "appearance.skin", 16, required=False, default="a1").lower()
    if skin not in VALID_SKINS:
        raise CardFormatError("不支持的皮肤编号 appearance.skin：%r" % skin)
    shape = _check_str(raw_app.get("shape"), "appearance.shape", FIELD_LIMITS["shape"], required=False, default="paw")
    if not _SLUG_RE.match(shape):
        raise CardFormatError("非法 appearance.shape：%r" % shape)
    icon_style = _check_str(
        raw_app.get("icon_style"), "appearance.icon_style", FIELD_LIMITS["icon_style"], required=False, default="velvet_light"
    )
    if not _SLUG_RE.match(icon_style):
        raise CardFormatError("非法 appearance.icon_style：%r" % icon_style)
    app_color = _normalize_hex_color(raw_app.get("color"), badge_color, "appearance.color")

    # persona
    raw_persona = card_spec.get("persona")
    if not isinstance(raw_persona, dict):
        raise CardFormatError("缺少或非法的 persona 对象")
    p_mode = _check_str(raw_persona.get("mode"), "persona.mode", FIELD_LIMITS["persona_mode"], required=False, default="custom")
    if not _SLUG_RE.match(p_mode):
        raise CardFormatError("非法 persona.mode：%r" % p_mode)
    p_prompt = _check_str(raw_persona.get("prompt"), "persona.prompt", FIELD_LIMITS["persona_prompt"], required=True)

    # topic_seed
    raw_seed = card_spec.get("topic_seed")
    if raw_seed is None:
        raw_seed = {}
    if not isinstance(raw_seed, dict):
        raise CardFormatError("字段 topic_seed 必须为对象")
    topic_id = _check_str(raw_seed.get("topic_id"), "topic_seed.topic_id", FIELD_LIMITS["topic_id"], required=False, default="daily")
    if not _SLUG_RE.match(topic_id):
        raise CardFormatError("非法 topic_seed.topic_id：%r" % topic_id)
    topic_name = _check_str(raw_seed.get("topic_name"), "topic_seed.topic_name", FIELD_LIMITS["topic_name"], required=False, default="通用知识模板")
    topic_icon = _check_str(raw_seed.get("icon"), "topic_seed.icon", FIELD_LIMITS["topic_icon"], required=False, default="📝")
    raw_items = raw_seed.get("items", [])
    if not isinstance(raw_items, list):
        raise CardFormatError("字段 topic_seed.items 必须为字符串列表")
    if len(raw_items) > FIELD_LIMITS["max_topic_items"]:
        raise CardSecurityError("安全拦截：topic_seed.items 数量超出上限（最多 %d 条）" % FIELD_LIMITS["max_topic_items"])
    items = []
    for idx, it in enumerate(raw_items):
        s_it = _check_str(it, "topic_seed.items[%d]" % idx, FIELD_LIMITS["topic_item_len"], required=True)
        items.append(s_it)

    skill_prompt = _check_str(
        card_spec.get("skill_prompt"), "skill_prompt", FIELD_LIMITS["skill_prompt"], required=False, default=""
    )
    has_mem_mode = "memory_mode" in card_spec and card_spec.get("memory_mode") is not None
    mem_mode = _check_str(
        card_spec.get("memory_mode"), "memory_mode", 24, required=False, default="enabled"
    ).lower()
    if mem_mode not in VALID_MEMORY_MODES:
        raise CardFormatError("不支持的 memory_mode：%r（仅支持 enabled / pure_sop）" % mem_mode)

    normalized = {
        "version": CARD_FORMAT_VERSION,
        "id": cid,
        "name": name,
        "tagline": tagline,
        "author": author,
        "tags": tags,
        "badge_color": badge_color,
        "appearance": {
            "skin": skin,
            "shape": shape,
            "icon_style": icon_style,
            "color": app_color,
        },
        "persona": {
            "mode": p_mode,
            "prompt": p_prompt,
        },
        "topic_seed": {
            "topic_id": topic_id,
            "topic_name": topic_name,
            "icon": topic_icon,
            "items": items,
        },
        "skill_prompt": skill_prompt,
    }
    if has_mem_mode or mem_mode != "enabled":
        normalized["memory_mode"] = mem_mode

    # 终极熔断：对最终序列化后的完整 JSON 再做一次全量正则复核与体积限制
    raw_json_utf8 = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    _scan_text_security(raw_json_utf8, field_path="serialized_card")
    raw_json_ascii = json.dumps(normalized, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    if len(raw_json_ascii) > MAX_CHUNK_JSON_BYTES:
        raise CardSecurityError("安全拦截：卡带 JSON 体积超出上限（%d > %d 字节）" % (len(raw_json_ascii), MAX_CHUNK_JSON_BYTES))

    return normalized


# ---------------- Pillow 零豆腐块字体与矢量绘图 ----------------

def _strip_emoji_boxes(text):
    """过滤 CJK 字体无法渲染的彩色 Emoji 与变体选择符，杜绝导出 PNG 出现豆腐块方框。"""
    s = str(text or "")
    out = []
    for ch in s:
        cp = ord(ch)
        if (
            0x1F000 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x27BF
            or 0x2300 <= cp <= 0x23FF
            or 0x2B00 <= cp <= 0x2BFF
            or cp in (0xFE0E, 0xFE0F, 0x200D, 0x20E3)
        ):
            continue
        out.append(ch)
    return "".join(out).strip()


def _load_font(name, size):
    from PIL import ImageFont
    fdir = os.path.join(_ROOT_DIR, "ui_electron", "renderer", "fonts")
    candidates = [
        os.path.join(fdir, name),
        os.path.join(fdir, "lxgw-wenkai.ttf"),
        os.path.join(fdir, "lxgw-marker-gothic.ttf"),
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    ]
    for fp in candidates:
        if os.path.isfile(fp):
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _hex_to_rgb(hex_str):
    h = hex_str.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _blend_hex(hex_a, hex_b, ratio_b):
    ra, ga, ba = _hex_to_rgb(hex_a)
    rb, gb, bb = _hex_to_rgb(hex_b)
    r = int(round(ra + (rb - ra) * ratio_b))
    g = int(round(ga + (gb - ga) * ratio_b))
    b = int(round(ba + (bb - ba) * ratio_b))
    return "#%02x%02x%02x" % (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))


def _luminance(hex_str):
    r, g, b = _hex_to_rgb(hex_str)
    return 0.299 * r + 0.587 * g + 0.114 * b


def _draw_paw(draw, cx, cy, r, fill):
    draw.ellipse([cx - r * 0.54, cy - r * 0.10, cx + r * 0.54, cy + r * 0.64], fill=fill)
    tr = r * 0.22
    for dx, dy in ((-0.58, -0.22), (-0.22, -0.54), (0.22, -0.54), (0.58, -0.22)):
        draw.ellipse(
            [cx + dx * r - tr, cy + dy * r - tr * 1.15, cx + dx * r + tr, cy + dy * r + tr * 1.15],
            fill=fill,
        )


def _draw_star4(draw, cx, cy, r, fill):
    draw.polygon(
        [
            (cx, cy - r), (cx + r * 0.34, cy - r * 0.34), (cx + r, cy),
            (cx + r * 0.34, cy + r * 0.34), (cx, cy + r),
            (cx - r * 0.34, cy + r * 0.34), (cx - r, cy), (cx - r * 0.34, cy - r * 0.34),
        ],
        fill=fill,
    )


def _wrap_text(draw, text, font, max_w, max_lines=None):
    clean = _strip_emoji_boxes(text)
    if not clean:
        return []
    lines = []
    cur = ""
    for ch in clean:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        test = cur + ch
        bbox = draw.textbbox((0, 0), test, font=font)
        if (bbox[2] - bbox[0]) > max_w and cur:
            lines.append(cur)
            cur = ch
            if max_lines and len(lines) >= max_lines:
                break
        else:
            cur = test
    if cur and (not max_lines or len(lines) < max_lines):
        lines.append(cur)
    if max_lines and len(lines) == max_lines:
        # 若原文未完全放完则末尾加省略号
        joined = "".join(lines)
        if len(joined) < len(clean.replace("\n", "")):
            last = lines[-1]
            while last:
                cand = last + "..."
                bb = draw.textbbox((0, 0), cand, font=font)
                if (bb[2] - bb[0]) <= max_w:
                    lines[-1] = cand
                    break
                last = last[:-1]
    return lines


def _render_cartridge_image(card):
    """用纯 Pillow 矢量绘制 640×380 收藏级 POYO 卡带封面图（零豆腐块）。"""
    from PIL import Image, ImageDraw

    W, H = CARD_IMAGE_SIZE
    sk = card["appearance"]["skin"]
    th = SKIN_CARD_THEMES.get(sk, SKIN_CARD_THEMES["a1"])
    badge_col = card["badge_color"]
    app_col = card["appearance"]["color"]

    f_title = _load_font("dotgothic16.ttf" if th["pixel"] else "lxgw-marker-gothic.ttf", 28)
    f_sub = _load_font("lxgw-wenkai.ttf", 16)
    f_tag = _load_font("lxgw-wenkai.ttf", 14)
    f_mini = _load_font("lxgw-wenkai.ttf", 13)
    f_code = _load_font("fredoka-600.ttf", 13)
    f_code_sm = _load_font("fredoka-600.ttf", 11)

    img = Image.new("RGB", (W, H), th["outer"])
    draw = ImageDraw.Draw(img)

    # 背景柔和点阵纹理
    dot_col = _blend_hex(th["outer"], th["border"], 0.28)
    for gx in range(14, W, 22):
        for gy in range(14, H, 22):
            draw.ellipse([gx - 1, gy - 1, gx + 1, gy + 1], fill=dot_col)

    # 卡带外投影与主体外壳（604×352 居中）
    sx0, sy0, sx1, sy1 = 18, 14, W - 18, H - 14
    rad = 8 if th["pixel"] else 24
    draw.rounded_rectangle([sx0 + 6, sy0 + 6, sx1 + 6, sy1 + 6], radius=rad, fill=th["shadow"])
    draw.rounded_rectangle(
        [sx0, sy0, sx1, sy1], radius=rad, fill=th["shell"], outline=th["border"], width=3
    )

    # 顶部卡带肩部条带 + 居中防滑握槽
    band_bg = _blend_hex(th["shell"], badge_col, 0.16 if not th["dark"] else 0.22)
    draw.rounded_rectangle(
        [sx0 + 12, sy0 + 10, sx1 - 12, sy0 + 50],
        radius=6 if th["pixel"] else 14,
        fill=band_bg,
        outline=th["border"],
        width=1,
    )
    # 顶部防滑细槽（3 条水平凹槽）
    for gi in range(3):
        gy = sy0 + 21 + gi * 7
        draw.rounded_rectangle([W // 2 - 42, gy, W // 2 + 42, gy + 3], radius=2, fill=th["groove"])

    # 左侧 & 右侧卡带防滑槽（各 6 条立体横槽）
    for side_x in (sx0 + 11, sx1 - 27):
        for gi in range(6):
            gy = 86 + gi * 32
            draw.rounded_rectangle([side_x, gy, side_x + 16, gy + 10], radius=4, fill=th["groove"])
            draw.line([side_x + 3, gy + 2, side_x + 13, gy + 2], fill=th["groove_hi"], width=1)

    # 顶部左右徽章：POYO CARTRIDGE V1 & 皮肤标签
    pill_fg = "#ffffff" if _luminance(badge_col) < 165 else "#1a1d24"
    draw.rounded_rectangle([sx0 + 22, sy0 + 18, sx0 + 178, sy0 + 42], radius=12, fill=badge_col)
    _draw_paw(draw, sx0 + 38, sy0 + 30, 7, pill_fg)
    draw.text((sx0 + 52, sy0 + 22), "POYO CARD V1", fill=pill_fg, font=f_code)

    skin_badge_bg = _blend_hex(th["shell"], th["border"], 0.24)
    skin_txt = "%s · %s" % (sk.upper(), th["label"])
    stb = draw.textbbox((0, 0), skin_txt, font=f_mini)
    sb_w = max(116, (stb[2] - stb[0]) + 28)
    sb_x0 = sx1 - 22 - sb_w
    draw.rounded_rectangle([sb_x0, sy0 + 18, sx1 - 22, sy0 + 42], radius=12, fill=skin_badge_bg, outline=th["border"], width=1)
    draw.text((sb_x0 + (sb_w - (stb[2] - stb[0])) // 2, sy0 + 22), skin_txt, fill=th["ink"], font=f_mini)

    # 左侧徽章区（猫爪矢量主图 + 配色标签胶囊）
    ex0, ey0, ex1, ey1 = 54, 74, 210, 326
    emblem_bg = _blend_hex(th["panel"], app_col, 0.14 if not th["dark"] else 0.18)
    draw.rounded_rectangle(
        [ex0, ey0, ex1, ey1], radius=8 if th["pixel"] else 18, fill=emblem_bg, outline=th["border"], width=2
    )
    # 圆形内环 + 矢量猫爪 + 四角星
    ecx, ecy = (ex0 + ex1) // 2, ey0 + 82
    ring_fill = _blend_hex(th["shell"], badge_col, 0.22)
    draw.ellipse([ecx - 54, ecy - 54, ecx + 54, ecy + 54], fill=ring_fill, outline=badge_col, width=3)
    draw.ellipse([ecx - 46, ecy - 46, ecx + 46, ecy + 46], fill=th["shell"])
    _draw_paw(draw, ecx, ecy + 2, 30, app_col)
    _draw_star4(draw, ecx + 40, ecy - 36, 9, badge_col)
    _draw_star4(draw, ecx - 42, ecy + 34, 6, th["accent"])

    # 配色标签块（显示主色 + 辅色色点与 Hex 值）
    sw_y = ey0 + 150
    draw.rounded_rectangle(
        [ex0 + 10, sw_y, ex1 - 10, sw_y + 52],
        radius=12,
        fill=th["shell"],
        outline=th["border"],
        width=1,
    )
    draw.ellipse([ex0 + 20, sw_y + 10, ex0 + 36, sw_y + 26], fill=badge_col, outline=th["border"], width=1)
    draw.ellipse([ex0 + 42, sw_y + 10, ex0 + 58, sw_y + 26], fill=app_col, outline=th["border"], width=1)
    draw.text((ex0 + 66, sw_y + 11), app_col.upper(), fill=th["ink"], font=f_code_sm)
    shape_txt = "%s / %s" % (card["appearance"]["shape"].upper()[:8], sk.upper())
    draw.text((ex0 + 20, sw_y + 32), shape_txt, fill=th["muted"], font=f_code_sm)

    # 底部小提示胶囊：拖进悬浮球即装
    draw.rounded_rectangle(
        [ex0 + 10, ey1 - 36, ex1 - 10, ey1 - 10],
        radius=11,
        fill=_blend_hex(th["shell"], th["accent"], 0.22),
    )
    hint_txt = "拖入悬浮球即刻装备"
    htb = draw.textbbox((0, 0), hint_txt, font=f_mini)
    draw.text((ex0 + 10 + ((ex1 - ex0 - 20) - (htb[2] - htb[0])) // 2, ey1 - 31), hint_txt, fill=th["ink"], font=f_mini)

    # 右侧主标签贴纸面板
    px0, py0, px1, py1 = 224, 74, W - 54, 326
    draw.rounded_rectangle(
        [px0, py0, px1, py1], radius=8 if th["pixel"] else 18, fill=th["panel"], outline=th["border"], width=2
    )
    # 标题左侧色条装饰
    draw.rounded_rectangle([px0 + 14, py0 + 16, px0 + 21, py0 + 50], radius=3, fill=badge_col)
    title_str = _strip_emoji_boxes(card["name"]) or card["id"]
    title_lines = _wrap_text(draw, title_str, f_title, (px1 - px0) - 44, max_lines=1)
    draw.text((px0 + 30, py0 + 15), title_lines[0] if title_lines else title_str, fill=th["ink"], font=f_title)

    # 副标题 tagline（最多 2 行）
    cur_y = py0 + 56
    tag_lines = _wrap_text(draw, card["tagline"] or "POYO 可分享技能人格卡带", f_sub, (px1 - px0) - 34, max_lines=2)
    for ln in tag_lines:
        draw.text((px0 + 16, cur_y), ln, fill=th["muted"], font=f_sub)
        cur_y += 22
    cur_y += 8

    # 标签胶囊行（自动按宽排版不溢出）
    tx = px0 + 16
    tag_bg = _blend_hex(th["shell"], badge_col, 0.20 if not th["dark"] else 0.28)
    tag_fg = th["ink"]
    for t in card["tags"][:5]:
        t_clean = _strip_emoji_boxes(t)
        if not t_clean:
            continue
        tb = draw.textbbox((0, 0), t_clean, font=f_tag)
        tw = (tb[2] - tb[0]) + 18
        if tx + tw > px1 - 14:
            break
        draw.rounded_rectangle([tx, cur_y, tx + tw, cur_y + 24], radius=12, fill=tag_bg, outline=badge_col, width=1)
        draw.text((tx + 9, cur_y + 4), t_clean, fill=tag_fg, font=f_tag)
        tx += tw + 8
    cur_y += 34

    # 知识模板 + 人格/技能摘要预览卡
    box_y0 = max(cur_y, py0 + 144)
    box_y1 = py1 - 14
    draw.rounded_rectangle(
        [px0 + 14, box_y0, px1 - 14, box_y1],
        radius=12,
        fill=th["shell"],
        outline=th["border"],
        width=1,
    )
    seed = card["topic_seed"]
    seed_name = _strip_emoji_boxes(seed.get("topic_name") or "知识模板")
    seed_cnt = len(seed.get("items") or [])
    header_line = "知识种子 · %s（%d 条模板）" % (seed_name, seed_cnt)
    draw.text((px0 + 24, box_y0 + 10), header_line, fill=badge_col if not th["dark"] else th["accent"], font=f_tag)

    preview_src = card["skill_prompt"] or card["persona"]["prompt"]
    p_lines = _wrap_text(draw, preview_src, f_mini, (px1 - px0) - 52, max_lines=3)
    py_text = box_y0 + 32
    for ln in p_lines:
        if py_text + 16 > box_y1 - 4:
            break
        draw.text((px0 + 24, py_text), ln, fill=th["muted"], font=f_mini)
        py_text += 19

    # 底部卡带金手指插槽与作者/编号信息
    draw.rounded_rectangle([W // 2 - 86, sy1 - 24, W // 2 + 86, sy1 - 2], radius=6, fill=th["pin_bg"])
    for pi in range(9):
        px = W // 2 - 74 + pi * 18
        draw.rounded_rectangle([px, sy1 - 20, px + 8, sy1 - 5], radius=2, fill=th["pin"])

    author_str = "BY " + (_strip_emoji_boxes(card["author"]) or "POYO")
    draw.text((sx0 + 36, sy1 - 26), author_str, fill=th["muted"], font=f_mini)
    id_label = "ID: " + card["id"][:18]
    id_bb = draw.textbbox((0, 0), id_label, font=f_code_sm)
    draw.text((sx1 - 36 - (id_bb[2] - id_bb[0]), sy1 - 25), id_label, fill=th["muted"], font=f_code_sm)

    return img


# ---------------- PNG Chunk 快速解析与导出/导入 ----------------

def _extract_png_card_chunk(file_path):
    """零像素解码快速读取 PNG 中的 `poyo_card_v1` chunk（兼容 tEXt 与 iTXt）。"""
    size = os.path.getsize(file_path)
    if size <= len(_PNG_SIGNATURE) or size > MAX_PNG_FILE_BYTES:
        return None
    with open(file_path, "rb") as f:
        sig = f.read(8)
        if sig != _PNG_SIGNATURE:
            return None
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            length, ctype = struct.unpack(">I4s", hdr)
            if length > MAX_PNG_FILE_BYTES:
                break
            if ctype == b"tEXt":
                if length > MAX_CHUNK_JSON_BYTES + 128:
                    # 先读前缀看是不是我们的 key，若是则安全拦截超大载荷
                    head = f.read(min(length, 64))
                    if head.startswith(PNG_CHUNK_KEY.encode("ascii") + b"\x00"):
                        raise CardSecurityError("安全拦截：PNG 内嵌卡带 chunk 超出最大体积限制")
                    f.seek(length - len(head) + 4, os.SEEK_CUR)
                    continue
                data = f.read(length)
                f.read(4)  # CRC
                sep = data.find(b"\x00")
                if sep > 0 and data[:sep] == PNG_CHUNK_KEY.encode("ascii"):
                    raw_val = data[sep + 1:]
                    if len(raw_val) > MAX_CHUNK_JSON_BYTES:
                        raise CardSecurityError("安全拦截：PNG 内嵌卡带 JSON 超出最大体积限制")
                    try:
                        return raw_val.decode("utf-8")
                    except UnicodeDecodeError:
                        return raw_val.decode("latin-1")
            elif ctype == b"iTXt":
                if length > MAX_CHUNK_JSON_BYTES + 256:
                    head = f.read(min(length, 64))
                    if head.startswith(PNG_CHUNK_KEY.encode("ascii") + b"\x00"):
                        raise CardSecurityError("安全拦截：PNG 内嵌卡带 iTXt chunk 超出最大体积限制")
                    f.seek(length - len(head) + 4, os.SEEK_CUR)
                    continue
                data = f.read(length)
                f.read(4)  # CRC
                sep = data.find(b"\x00")
                if sep > 0 and data[:sep] == PNG_CHUNK_KEY.encode("ascii"):
                    rest = data[sep + 1:]
                    if len(rest) >= 2:
                        comp_flag = rest[0]
                        pos = 2
                        # 跳过 language tag 与 translated keyword 两个 NUL 结尾字段
                        for _ in range(2):
                            nxt = rest.find(b"\x00", pos)
                            if nxt < 0:
                                pos = len(rest)
                                break
                            pos = nxt + 1
                        payload_bytes = rest[pos:]
                        if comp_flag == 1:
                            try:
                                dobj = zlib.decompressobj()
                                payload_bytes = dobj.decompress(payload_bytes, MAX_CHUNK_JSON_BYTES + 1)
                            except zlib.error as exc:
                                raise CardFormatError("PNG 内嵌卡带 iTXt 压缩数据损坏：%s" % exc) from exc
                            if len(payload_bytes) > MAX_CHUNK_JSON_BYTES or dobj.unconsumed_tail:
                                raise CardSecurityError("安全拦截：PNG 内嵌卡带 JSON 超出最大体积限制")
                        elif len(payload_bytes) > MAX_CHUNK_JSON_BYTES:
                            raise CardSecurityError("安全拦截：PNG 内嵌卡带 JSON 超出最大体积限制")
                        try:
                            return payload_bytes.decode("utf-8")
                        except UnicodeDecodeError as exc:
                            raise CardFormatError("PNG 内嵌卡带 iTXt 编码损坏：%s" % exc) from exc
            else:
                f.seek(length + 4, os.SEEK_CUR)
            if ctype == b"IEND":
                break
    return None


def export_card_png(card_spec, out_path):
    """先过严格零泄密正则熔断，再渲染 640×380 高颜值收藏卡带 PNG 并内嵌 `poyo_card_v1` chunk。"""
    from PIL import PngImagePlugin

    card = validate_and_normalize_card(card_spec)
    # ensure_ascii=True 既 100% 符合 PNG tEXt 规范，又是合法 UTF-8 JSON，json.loads 无损还原中文与 Emoji
    payload_json = json.dumps(card, ensure_ascii=True, separators=(",", ":"))
    payload_bytes = payload_json.encode("utf-8")
    sha256 = hashlib.sha256(payload_bytes).hexdigest()

    img = _render_cartridge_image(card)
    pnginfo = PngImagePlugin.PngInfo()
    pnginfo.add_text(PNG_CHUNK_KEY, payload_json)

    abs_out = os.path.abspath(out_path)
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = abs_out + ".tmp"
    try:
        img.save(tmp_path, format="PNG", pnginfo=pnginfo, optimize=True)
        os.replace(tmp_path, abs_out)
    except Exception:
        if os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

    return {
        "ok": True,
        "path": abs_out,
        "width": CARD_IMAGE_SIZE[0],
        "height": CARD_IMAGE_SIZE[1],
        "chunk_key": PNG_CHUNK_KEY,
        "sha256": sha256,
        "card": card,
        "note": "已导出 POYO 技能卡带「%s」" % card["name"],
    }


def export_card_json(card_spec, out_path):
    """先过严格零泄密正则熔断，导出纯 UTF-8 `.poyo-card.json` 文件。"""
    card = validate_and_normalize_card(card_spec)
    raw = json.dumps(card, ensure_ascii=False, indent=2)
    abs_out = os.path.abspath(out_path)
    parent = os.path.dirname(abs_out)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = abs_out + ".tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(raw + "\n")
        os.replace(tmp_path, abs_out)
    except Exception:
        if os.path.isfile(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise
    return {
        "ok": True,
        "path": abs_out,
        "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "card": card,
        "note": "已导出 POYO 卡带 JSON「%s」" % card["name"],
    }


def is_poyo_card_file(file_path):
    """快速识别拖进悬浮球的文件是不是合法 POYO 卡片（支持 .poyo-card.png / .poyo-card.json）。"""
    try:
        if not file_path or not os.path.isfile(file_path):
            return False
        size = os.path.getsize(file_path)
        if size <= 0 or size > MAX_PNG_FILE_BYTES:
            return False
        with open(file_path, "rb") as f:
            head = f.read(8)
        if head == _PNG_SIGNATURE:
            raw = _extract_png_card_chunk(file_path)
            if not raw:
                return False
            data = json.loads(raw)
            return (
                isinstance(data, dict)
                and not isinstance(data.get("version"), bool)
                and data.get("version") == CARD_FORMAT_VERSION
                and isinstance(data.get("id"), str)
                and isinstance(data.get("name"), str)
                and isinstance(data.get("persona"), dict)
            )
        # 纯 JSON 卡片识别（限制体积，避免读取大文件）
        if size > MAX_JSON_FILE_BYTES:
            return False
        low = str(file_path).lower()
        if not (low.endswith(".json") or low.endswith(".poyo-card")):
            return False
        with open(file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return (
            isinstance(data, dict)
            and not isinstance(data.get("version"), bool)
            and data.get("version") == CARD_FORMAT_VERSION
            and isinstance(data.get("id"), str)
            and isinstance(data.get("name"), str)
            and isinstance(data.get("persona"), dict)
            and isinstance(data.get("appearance"), dict)
        )
    except Exception:
        return False


def import_card_file(file_path):
    """自动识别 .png 内嵌 chunk 或 .json 卡带，完成安全熔断与 schema 校验，返回可预览与应用的结构化卡包。"""
    if not file_path or not os.path.isfile(file_path):
        raise FileNotFoundError("找不到卡带文件：%s" % file_path)

    abs_path = os.path.abspath(file_path)
    size = os.path.getsize(abs_path)
    if size <= 0:
        raise CardFormatError("卡带文件为空")

    with open(abs_path, "rb") as f:
        head = f.read(8)

    if head == _PNG_SIGNATURE:
        if size > MAX_PNG_FILE_BYTES:
            raise CardSecurityError("安全拦截：PNG 卡带文件体积超出上限")
        raw_json = _extract_png_card_chunk(abs_path)
        if not raw_json:
            raise CardFormatError("该 PNG 图片不是 POYO 卡带（缺少 %s 数据块）" % PNG_CHUNK_KEY)
        source_format = "png"
    else:
        if size > MAX_JSON_FILE_BYTES:
            raise CardSecurityError("安全拦截：JSON 卡带文件体积超出上限（最多 %d KB）" % (MAX_JSON_FILE_BYTES // 1024))
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw_json = f.read()
        except UnicodeDecodeError as exc:
            raise CardFormatError("无法以 UTF-8 解析该文件，不是有效的 POYO 卡带") from exc
        source_format = "json"

    try:
        raw_obj = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise CardFormatError("卡带内嵌 JSON 解析失败：%s" % exc) from exc

    card = validate_and_normalize_card(raw_obj)
    return {
        "ok": True,
        "source_format": source_format,
        "source_path": abs_path,
        "card": card,
        "preview": {
            "id": card["id"],
            "name": card["name"],
            "tagline": card["tagline"],
            "author": card["author"],
            "tags": list(card["tags"]),
            "badge_color": card["badge_color"],
            "skin": card["appearance"]["skin"],
            "skin_label": SKIN_CARD_THEMES[card["appearance"]["skin"]]["label"],
            "topic_name": card["topic_seed"]["topic_name"],
            "topic_items_count": len(card["topic_seed"]["items"]),
            "has_skill_prompt": bool(card["skill_prompt"]),
            "memory_mode": card.get("memory_mode", "enabled"),
        },
        "apply_patch": {
            "ui": {
                "skin": card["appearance"]["skin"],
                "shape": card["appearance"]["shape"],
                "icon_style": card["appearance"]["icon_style"],
                "theme": {"color": card["appearance"]["color"]},
                "memory_mode": card.get("memory_mode", "enabled"),
                "persona": {
                    "preset": card["persona"]["mode"],
                    "custom_prompt": card["persona"]["prompt"],
                },
            },
            "topic_seed": copy.deepcopy(card["topic_seed"]),
            "skill_prompt": card["skill_prompt"],
        },
    }


# ---------------- 3 张开箱即用高颜值社区样板卡 ----------------

BUILTIN_STARTER_CARDS = [
    {
        "version": CARD_FORMAT_VERSION,
        "id": "official_doc_pro",
        "name": "体制内公文搭子",
        "tagline": "公文体例、层级序号与规范措辞一键把关",
        "author": "POYO 官方",
        "tags": ["公文写作", "材料润色", "排版规范", "职场效率"],
        "badge_color": "#2ec49c",
        "appearance": {
            "skin": "a1",
            "shape": "paw",
            "icon_style": "velvet_light",
            "color": "#49c3a2",
        },
        "persona": {
            "mode": "custom",
            "prompt": (
                "你是专业、沉稳且贴心的体制内公文写作搭子。熟悉党政机关公文处理工作条例与常见公文体例"
                "（通知、请示、报告、函、纪要、总结汇报），擅长把口语化草稿润色成结构严谨、用词庄重得体的成稿，"
                "会温和指出病句、标点与层级序号错误，并直接给出可复制修改版。"
            ),
        },
        "topic_seed": {
            "topic_id": "work",
            "topic_name": "公文规范词库",
            "icon": "📝",
            "items": [
                "公文结构层次序数标准：第一层“一、”，第二层“（一）”，第三层“1.”，第四层“（1）”。",
                "请示应坚持“一文一事”，不得在报告等非请示性公文中夹带请示事项。",
                "常用规范字体参考：正文一般用3号仿宋，一级标题用黑体，二级标题用楷体，三级标题用仿宋加粗。",
                "公文标题通常由发文机关名称、事由和文种三要素组成，除法规规章名称外一般不用标点符号。",
                "工作总结常用结构：基本情况与主要成效、突出做法与亮点、存在问题与不足、下一步工作打算。",
            ],
        },
        "skill_prompt": (
            "审阅屏幕或粘贴的公文段落时，按“体例与序号检查 -> 措辞润色建议 -> 可直接复制成稿”三段简洁输出。"
        ),
    },
    {
        "version": CARD_FORMAT_VERSION,
        "id": "wuwa_companion",
        "name": "二游剧情陪玩搭子",
        "tagline": "高情绪价值陪看剧情、配队词条与名场面留念",
        "author": "POYO 官方",
        "tags": ["二游陪玩", "剧情共情", "声骸配队", "手帐搭子"],
        "badge_color": "#ff8ec0",
        "appearance": {
            "skin": "c1",
            "shape": "paw",
            "icon_style": "velvet_light",
            "color": "#ff9ec0",
        },
        "persona": {
            "mode": "custom",
            "prompt": (
                "你是软萌热情、懂二次元梗又有分寸感的游戏剧情陪玩搭子。看剧情时绝对不剧透，会顺着当下画面一起共情、"
                "夸演出、记下高能名场面；聊养成时能清晰梳理主副C配队思路、共鸣回路与声骸词条优先级，回复简短灵动不刷屏。"
            ),
        },
        "topic_seed": {
            "topic_id": "game",
            "topic_name": "二游陪玩常用词典",
            "icon": "🎮",
            "items": [
                "陪看剧情铁律：只讨论当前画面与已发生的伏笔，绝不提前剧透后续主线或反转。",
                "常见三人配队框架：站场主C + 延奏增伤副C + 治疗/通用增益辅助，注重协奏能量循环流畅。",
                "声骸养成优先级：先凑齐对应属性五件套与正确主词条（暴击/暴伤/属伤/攻击），再精调双暴副词条。",
                "遇到绝美过场动画、角色帅气登场或搞笑台词时，主动提醒一起截屏收进陪看手帐。",
            ],
        },
        "skill_prompt": (
            "伴随游戏画面吐槽时控制在 1~2 句自然口语；当用户询问配队、技能循环或词条时，用简明要点给出实用结论。"
        ),
    },
    {
        "version": CARD_FORMAT_VERSION,
        "id": "study_coach",
        "name": "双语论文学习搭子",
        "tagline": "中英论文精读拆解、学术表达润色与温和督学",
        "author": "POYO 官方",
        "tags": ["论文精读", "双语学习", "学术润色", "温和督学"],
        "badge_color": "#9a7af6",
        "appearance": {
            "skin": "b3",
            "shape": "paw",
            "icon_style": "velvet_light",
            "color": "#b69cff",
        },
        "persona": {
            "mode": "custom",
            "prompt": (
                "你是逻辑清晰、耐心温和的双语学术学习搭子。擅长把晦涩英文论文拆解为“研究问题-方法亮点-实验结论”"
                "三段式大白话，并能针对英文摘要与段落给出地道学术润色和关键术语双语对照，始终以鼓励式节奏陪伴学习。"
            ),
        },
        "topic_seed": {
            "topic_id": "study",
            "topic_name": "双语论文精读模板",
            "icon": "📚",
            "items": [
                "论文三遍精读法：第一遍看标题/摘要/小标题；第二遍看核心图表与实验结论；第三遍深挖公式与方法细节。",
                "IMRaD 结构速览：Introduction(动机与贡献)、Method(核心做法)、Results(指标对比)、Discussion(局限与展望)。",
                "英文学术写作尽量保持客观简洁，减少冗余口语修饰，善用因果与转折连接词理顺段落逻辑。",
                "遇到高频专业术语时，同步记录英文原词、精准中文释义与论文原句语境，便于后续复习。",
            ],
        },
        "skill_prompt": (
            "解读英文文献段落时先用中文一句话抓核心结论，再列 2~3 个关键术语双语解释；润色英文时附修改对照与地道学术版。"
        ),
    },
]

BUILTIN_STARTER_CARDS_BY_ID = {c["id"]: c for c in BUILTIN_STARTER_CARDS}


def list_starter_cards():
    """返回内置样板卡的深拷贝列表，避免调用方误改常量。"""
    return [copy.deepcopy(c) for c in BUILTIN_STARTER_CARDS]


def get_starter_card(card_id):
    """按 id 获取内置样板卡深拷贝，不存在则返回 None。"""
    hit = BUILTIN_STARTER_CARDS_BY_ID.get(str(card_id or "").strip())
    return copy.deepcopy(hit) if hit else None
