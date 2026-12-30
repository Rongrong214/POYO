# -*- coding: utf-8 -*-
"""POYO v1.1+ 上下文变色龙快捷胶囊 + 3 分钟免 Key 爽玩卡 + 剪贴板钥匙被动感知。

纯 Python 标准库、零新依赖、纯本地 0 Token、零联网请求：
1. `resolve_app_quick_actions(foreground_proc="", window_title="", lang="zh-CN") -> dict`
   按前台进程与窗口标题自动识别 5 大桌面场景（文档写作 / 追番视频 / 游戏陪玩 / 阅读开发 / 默认桌面），
   返回最多 3 个高价值快捷动作芯片，完整支持中英双语（`zh-CN` / `en`）。
2. `get_zero_key_trial_cards(lang="zh-CN") -> list[dict]`
   返回 3 张免 API Key 即可立即体验的离线互动卡片（捏猫爪球 / 屏幕试画 / 0.1 秒本地瞬开与国标公文样例）。
3. `detect_clipboard_api_key(clip_text, lang="zh-CN") -> dict | None`
   严守安全红线（绝不写日志、绝不联网探测、绝不回传明文），仅在剪贴板为单行无空格的高置信度
   API Key 形态时返回脱敏预览与平台提示；普通文本、代码、URL、多行文本一律返回 `None`。
"""

from __future__ import annotations

import copy
import re
from typing import Any, Dict, List, Optional, Tuple


SUPPORTED_SCENES: Tuple[str, ...] = ("doc", "video", "game", "dev_read", "default")
MAX_QUICK_ACTIONS: int = 3
_MAX_CLIPBOARD_KEY_LEN: int = 256


# ---------------------------------------------------------------------------
# 语言归一化工具
# ---------------------------------------------------------------------------

def normalize_lang(lang: Any = "zh-CN") -> str:
    """将语言参数归一化为 'zh-CN' 或 'en'。"""
    if not isinstance(lang, str):
        return "zh-CN"
    raw = lang.strip().lower()
    if raw.startswith("en"):
        return "en"
    return "zh-CN"


def _extract_proc_name(foreground_proc: Any) -> str:
    """提取小写进程文件名（兼容完整 Windows/POSIX 路径与纯进程名）。"""
    if not isinstance(foreground_proc, str):
        return ""
    text = foreground_proc.strip()
    if not text:
        return ""
    # 兼容反斜杠与正斜杠路径，避免依赖平台 os.path 行为差异
    base = text.rsplit("\\", 1)[-1].rsplit("/", 1)[-1].strip().lower()
    return base


def _strip_exe(proc_name: str) -> str:
    return proc_name[:-4] if proc_name.endswith(".exe") else proc_name


# ---------------------------------------------------------------------------
# 1. 上下文变色龙快捷胶囊（App-Aware Quick Bar）
# ---------------------------------------------------------------------------

def _ascii_bound(keyword: str) -> re.Pattern:
    """对短 ASCII 关键词使用字母数字边界，防止 'knowledge' 误匹配 'edge'。"""
    return re.compile(rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])", re.IGNORECASE)


def _plain_icase(keyword: str) -> re.Pattern:
    return re.compile(re.escape(keyword), re.IGNORECASE)


# 进程级高优先级规则（按文件名/stem 识别，避免编辑器里打开 bilibili.py 被误判为视频）
_PROC_GAME_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("client-win64-shipping", _plain_icase("client-win64-shipping")),
    ("wuthering", _plain_icase("wuthering")),
    ("鸣潮", _plain_icase("鸣潮")),
    ("yuanshen", _plain_icase("yuanshen")),
    ("genshinimpact", _plain_icase("genshinimpact")),
    ("starrail", _plain_icase("starrail")),
    ("arknights", _plain_icase("arknights")),
    ("zenless", _plain_icase("zenless")),
    ("endfield", _plain_icase("endfield")),
)

_PROC_DOC_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("wps", _ascii_bound("wps")),
    ("winword", _plain_icase("winword")),
)

_PROC_VIDEO_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("potplayer", _plain_icase("potplayer")),
    ("vlc", _ascii_bound("vlc")),
    ("bilibili", _plain_icase("bilibili")),
    ("b站", _plain_icase("b站")),
    ("youku", _plain_icase("youku")),
    ("iqiyi", _plain_icase("iqiyi")),
    ("腾讯视频", _plain_icase("腾讯视频")),
    ("qqlive", _plain_icase("qqlive")),
    ("youtube", _plain_icase("youtube")),
)

_PROC_DEV_READ_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("code.exe", re.compile(r"\Acode(?:\.exe)?\Z", re.IGNORECASE)),
    ("pycharm", _plain_icase("pycharm")),
    ("cursor", _ascii_bound("cursor")),
    ("acrobat", _plain_icase("acrobat")),
    ("acrord32", _plain_icase("acrord32")),
    ("pdf", _ascii_bound("pdf")),
)

_PROC_BROWSER_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("edge", re.compile(r"(?:msedge|(?<![a-z0-9])edge(?![a-z0-9]))", re.IGNORECASE)),
    ("chrome", _ascii_bound("chrome")),
    ("firefox", _ascii_bound("firefox")),
    ("brave", _ascii_bound("brave")),
)

# 标题级识别规则（供浏览器内视频页识别，或无进程名时兜底识别）
_TITLE_VIDEO_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("bilibili", _plain_icase("bilibili")),
    ("b站", _plain_icase("b站")),
    ("哔哩哔哩", _plain_icase("哔哩哔哩")),
    ("youtube", _plain_icase("youtube")),
    ("youku", _plain_icase("youku")),
    ("优酷", _plain_icase("优酷")),
    ("iqiyi", _plain_icase("iqiyi")),
    ("爱奇艺", _plain_icase("爱奇艺")),
    ("腾讯视频", _plain_icase("腾讯视频")),
    ("potplayer", _plain_icase("potplayer")),
    ("vlc", _ascii_bound("vlc")),
)

_TITLE_GAME_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("鸣潮", _plain_icase("鸣潮")),
    ("wuthering", _plain_icase("wuthering")),
    ("client-win64-shipping", _plain_icase("client-win64-shipping")),
    ("yuanshen", _plain_icase("yuanshen")),
    ("原神", _plain_icase("原神")),
    ("starrail", _plain_icase("starrail")),
    ("星穹铁道", _plain_icase("星穹铁道")),
    ("arknights", _plain_icase("arknights")),
    ("明日方舟", _plain_icase("明日方舟")),
)

_TITLE_DOC_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("wps", _ascii_bound("wps")),
    ("winword", _plain_icase("winword")),
    ("microsoft word", _plain_icase("microsoft word")),
)

_TITLE_DEV_READ_RULES: Tuple[Tuple[str, re.Pattern], ...] = (
    ("code.exe", re.compile(r"(?:\bcode\.exe\b|visual studio code|(?<![a-z0-9])vscode(?![a-z0-9]))", re.IGNORECASE)),
    ("pycharm", _plain_icase("pycharm")),
    ("cursor", _ascii_bound("cursor")),
    ("acrobat", _plain_icase("acrobat")),
    ("pdf", _ascii_bound("pdf")),
    ("edge", re.compile(r"(?:msedge|(?<![a-z0-9])edge(?![a-z0-9]))", re.IGNORECASE)),
    ("chrome", _ascii_bound("chrome")),
)


_SCENE_META: Dict[str, Dict[str, Any]] = {
    "doc": {
        "label": {"zh-CN": "文档写作", "en": "Document Writing"},
        "actions": (
            {
                "id": "doc_gbt9704",
                "label": {"zh-CN": "0.2s 国标公文排版", "en": "0.2s GB/T 9704 Format"},
                "hint": {
                    "zh-CN": "纯本地一键生成符合 GB/T 9704 规范的标准公文排版",
                    "en": "Format document locally to GB/T 9704 official standard in 0.2s",
                },
                "icon": "📄",
                "zero_token": True,
            },
            {
                "id": "polish_selection",
                "label": {"zh-CN": "润色选中段落", "en": "Polish Selection"},
                "hint": {
                    "zh-CN": "将当前选中的段落改写得更通顺精炼",
                    "en": "Refine and polish the currently selected paragraph",
                },
                "icon": "✨",
                "zero_token": False,
            },
            {
                "id": "paste_last",
                "label": {"zh-CN": "贴进正文", "en": "Paste into Doc"},
                "hint": {
                    "zh-CN": "把上一条生成结果直接粘贴回当前文档光标处",
                    "en": "Paste the last generated output directly into the active document",
                },
                "icon": "📋",
                "zero_token": True,
            },
        ),
    },
    "video": {
        "label": {"zh-CN": "追番视频", "en": "Video & Anime"},
        "actions": (
            {
                "id": "watch_toggle",
                "label": {"zh-CN": "一键自动陪看", "en": "Auto Watch Mode"},
                "hint": {
                    "zh-CN": "开启或关闭自动陪看，高能名场面实时陪你聊",
                    "en": "Toggle automatic co-watching commentary for the current video",
                },
                "icon": "🎬",
                "zero_token": True,
            },
            {
                "id": "journal_write",
                "label": {"zh-CN": "记一页手帐", "en": "Write Journal Page"},
                "hint": {
                    "zh-CN": "把这一幕精彩画面与吐槽收进专属追番手帐",
                    "en": "Save this highlight moment into your visual watch journal",
                },
                "icon": "📓",
                "zero_token": True,
            },
            {
                "id": "ask_screen",
                "label": {"zh-CN": "问这幕剧情", "en": "Ask About Scene"},
                "hint": {
                    "zh-CN": "针对当前视频画面提问剧情、彩蛋或角色设定",
                    "en": "Ask about the plot, characters, or easter eggs in this frame",
                },
                "icon": "💬",
                "zero_token": False,
            },
        ),
    },
    "game": {
        "label": {"zh-CN": "游戏陪玩", "en": "Game Companion"},
        "actions": (
            {
                "id": "game_companion_toggle",
                "label": {"zh-CN": "免键游戏陪玩", "en": "Hands-Free Co-Play"},
                "hint": {
                    "zh-CN": "开启免按键语音陪玩，不抢焦点不切屏",
                    "en": "Toggle hands-free voice companion without stealing game focus",
                },
                "icon": "🎮",
                "zero_token": True,
            },
            {
                "id": "watch_toggle",
                "label": {"zh-CN": "剧情自动陪看", "en": "Auto Story Watch"},
                "hint": {
                    "zh-CN": "自动捕捉过场动画与剧情台词并陪你点评",
                    "en": "Automatically watch cutscenes and story dialogues with you",
                },
                "icon": "🍿",
                "zero_token": True,
            },
            {
                "id": "privacy_uid_toggle",
                "label": {"zh-CN": "UID 自动打码", "en": "Auto Mask UID"},
                "hint": {
                    "zh-CN": "截图与看屏前自动遮挡角落游戏 UID 防隐私泄露",
                    "en": "Automatically blur corner game UID before screen capture",
                },
                "icon": "🛡️",
                "zero_token": True,
            },
        ),
    },
    "dev_read": {
        "label": {"zh-CN": "阅读与开发", "en": "Reading & Dev"},
        "actions": (
            {
                "id": "magic_explain",
                "label": {"zh-CN": "划词大白话解释", "en": "Plain-Language Explain"},
                "hint": {
                    "zh-CN": "把选中的专业术语、报错或英文长句讲成大白话",
                    "en": "Explain selected jargon, errors, or dense text in plain language",
                },
                "icon": "🪄",
                "zero_token": False,
            },
            {
                "id": "doodle_red",
                "label": {"zh-CN": "红圈找茬纠错", "en": "Red-Circle Debug"},
                "hint": {
                    "zh-CN": "直接唤起纠错红笔，圈出报错或疑点定位根因",
                    "en": "Launch the red debug brush to circle errors and find root causes",
                },
                "icon": "🔴",
                "zero_token": True,
            },
            {
                "id": "vocab_add",
                "label": {"zh-CN": "存进生词本", "en": "Save to Vocab"},
                "hint": {
                    "zh-CN": "纯本地加入双语生词本并按艾宾浩斯曲线轻复习",
                    "en": "Save locally to your spaced-repetition vocabulary deck",
                },
                "icon": "📚",
                "zero_token": True,
            },
        ),
    },
    "default": {
        "label": {"zh-CN": "桌面默认", "en": "Desktop Default"},
        "actions": (
            {
                "id": "doodle_open",
                "label": {"zh-CN": "屏上涂鸦提问", "en": "Screen Doodle Ask"},
                "hint": {
                    "zh-CN": "在屏幕任意位置圈画标注，直接问 POYO",
                    "en": "Draw or circle anywhere on screen to ask POYO",
                },
                "icon": "✏️",
                "zero_token": True,
            },
            {
                "id": "focus_start",
                "label": {"zh-CN": "25分钟专注钟", "en": "25-Min Focus Timer"},
                "hint": {
                    "zh-CN": "零 Token 启动 25 分钟番茄专注与温和防摸鱼提醒",
                    "en": "Start a zero-token 25-minute Pomodoro timer with gentle nudges",
                },
                "icon": "🍅",
                "zero_token": True,
            },
            {
                "id": "open_settings",
                "label": {"zh-CN": "打开设置", "en": "Open Settings"},
                "hint": {
                    "zh-CN": "管理外观皮肤、模型钥匙与快捷交互偏好",
                    "en": "Configure skins, API keys, and shortcut preferences",
                },
                "icon": "⚙️",
                "zero_token": True,
            },
        ),
    },
}


def _match_rules(text: str, rules: Tuple[Tuple[str, re.Pattern], ...]) -> Optional[str]:
    if not text:
        return None
    for keyword, pattern in rules:
        if pattern.search(text):
            return keyword
    return None


def _classify_scene(proc_name: str, window_title: str) -> Tuple[str, str, str]:
    """返回 (scene_id, matched_by, matched_keyword)。"""
    proc_stem = _strip_exe(proc_name)

    # 第一层：专用进程优先（确保编辑器、办公软件、游戏客户端不被窗口标题干扰）
    if proc_name:
        kw = _match_rules(proc_name, _PROC_GAME_RULES) or _match_rules(proc_stem, _PROC_GAME_RULES)
        if kw:
            return "game", "proc", kw

        kw = _match_rules(proc_name, _PROC_DOC_RULES) or _match_rules(proc_stem, _PROC_DOC_RULES)
        if kw:
            return "doc", "proc", kw

        kw = _match_rules(proc_name, _PROC_VIDEO_RULES) or _match_rules(proc_stem, _PROC_VIDEO_RULES)
        if kw:
            return "video", "proc", kw

        kw = _match_rules(proc_name, _PROC_DEV_READ_RULES) or _match_rules(proc_stem, _PROC_DEV_READ_RULES)
        if kw:
            return "dev_read", "proc", kw

        browser_kw = _match_rules(proc_name, _PROC_BROWSER_RULES) or _match_rules(proc_stem, _PROC_BROWSER_RULES)
        if browser_kw:
            # 浏览器中正在看 B站 / YouTube / 优酷 / 爱奇艺 / 腾讯视频 -> 升级为追番视频场景
            video_kw = _match_rules(window_title, _TITLE_VIDEO_RULES)
            if video_kw:
                return "video", "title", video_kw
            return "dev_read", "proc", browser_kw

    # 第二层：按窗口标题匹配（覆盖无进程名、UWP 宿主或内嵌浏览器窗口）
    if window_title:
        kw = _match_rules(window_title, _TITLE_VIDEO_RULES)
        if kw:
            return "video", "title", kw

        kw = _match_rules(window_title, _TITLE_GAME_RULES)
        if kw:
            return "game", "title", kw

        kw = _match_rules(window_title, _TITLE_DOC_RULES)
        if kw:
            return "doc", "title", kw

        kw = _match_rules(window_title, _TITLE_DEV_READ_RULES)
        if kw:
            return "dev_read", "title", kw

    return "default", "default", ""


def resolve_app_quick_actions(
    foreground_proc: str = "",
    window_title: str = "",
    lang: str = "zh-CN",
) -> Dict[str, Any]:
    """按前台进程与窗口标题自动识别场景，返回最多 3 个高价值快捷动作芯片。"""
    norm_lang = normalize_lang(lang)
    proc_name = _extract_proc_name(foreground_proc)
    safe_title = window_title.strip() if isinstance(window_title, str) else ""

    scene_id, matched_by, matched_keyword = _classify_scene(proc_name, safe_title)
    meta = _SCENE_META[scene_id]

    actions: List[Dict[str, Any]] = []
    for item in meta["actions"][:MAX_QUICK_ACTIONS]:
        actions.append({
            "id": item["id"],
            "label": item["label"][norm_lang],
            "hint": item["hint"][norm_lang],
            "icon": item["icon"],
            "zero_token": bool(item["zero_token"]),
        })

    return {
        "scene": scene_id,
        "scene_label": meta["label"][norm_lang],
        "lang": norm_lang,
        "foreground_proc": proc_name,
        "window_title": safe_title,
        "matched_by": matched_by,
        "matched_keyword": matched_keyword,
        "token_cost": 0,
        "actions": actions,
    }


# ---------------------------------------------------------------------------
# 2. 3 分钟免 Key 爽玩体验卡（Zero-Key Trial Cards）
# ---------------------------------------------------------------------------

_ZERO_KEY_TRIAL_CARDS_SPEC: Tuple[Dict[str, Any], ...] = (
    {
        "id": "orb_studio",
        "action": "orb_studio",
        "icon": "🐾",
        "estimated_seconds": 30,
        "requires_key": False,
        "offline_ready": True,
        "token_cost": 0,
        "title": {
            "zh-CN": "捏一只专属猫爪球",
            "en": "Craft Your Own Paw Orb",
        },
        "description": {
            "zh-CN": "免 Key 立即切换 6 套高颜值皮肤、猫爪/星芒外观与呼吸节奏，先捏出最合眼缘的桌面小搭子。",
            "en": "Mix 6 curated skins, paw or starlight shapes, and idle animations offline—build your favorite desktop buddy before adding any key.",
        },
        "badge": {
            "zh-CN": "免 Key · 30秒上手",
            "en": "No Key · 30s",
        },
        "cta_label": {
            "zh-CN": "立即捏球",
            "en": "Open Orb Studio",
        },
    },
    {
        "id": "doodle_try",
        "action": "doodle_try",
        "icon": "✏️",
        "estimated_seconds": 45,
        "requires_key": False,
        "offline_ready": True,
        "token_cost": 0,
        "title": {
            "zh-CN": "在屏幕上画一笔试试",
            "en": "Draw a Stroke on Screen",
        },
        "description": {
            "zh-CN": "零联网试用红圈纠错、蓝框提取、黄线润色与绿笔对照四色语义画笔，感受涂鸦即指令的顺滑手感。",
            "en": "Try the 4 semantic brush colors—red debug, blue extract, yellow polish, green compare—locally with zero setup.",
        },
        "badge": {
            "zh-CN": "免 Key · 互动试画",
            "en": "No Key · Interactive",
        },
        "cta_label": {
            "zh-CN": "开始试画",
            "en": "Try Screen Doodle",
        },
    },
    {
        "id": "local_fast_open",
        "action": "local_fast_open",
        "icon": "⚡",
        "estimated_seconds": 60,
        "requires_key": False,
        "offline_ready": True,
        "token_cost": 0,
        "title": {
            "zh-CN": "0.1 秒秒开 B 站或生成国标公文样例",
            "en": "0.1s Bilibili Launch or GB/T 9704 Doc Sample",
        },
        "description": {
            "zh-CN": "不走大模型、零等待！纯本地 0.1 秒瞬开 B 站，或一键生成规范的 GB/T 9704 红头公文样例体验离线生产力。",
            "en": "Zero LLM wait! Launch Bilibili in 0.1s locally or generate a formatted GB/T 9704 official document sample right away.",
        },
        "badge": {
            "zh-CN": "免 Key · 0.1s 极速",
            "en": "No Key · 0.1s Instant",
        },
        "cta_label": {
            "zh-CN": "体验极速本地力",
            "en": "Try 0.1s Local Magic",
        },
    },
)


def get_zero_key_trial_cards(lang: str = "zh-CN") -> List[Dict[str, Any]]:
    """返回 3 张免 API Key 即可立刻体验的离线爽玩卡片。"""
    norm_lang = normalize_lang(lang)
    cards: List[Dict[str, Any]] = []
    for spec in _ZERO_KEY_TRIAL_CARDS_SPEC:
        cards.append({
            "id": spec["id"],
            "action": spec["action"],
            "icon": spec["icon"],
            "title": spec["title"][norm_lang],
            "description": spec["description"][norm_lang],
            "badge": spec["badge"][norm_lang],
            "cta_label": spec["cta_label"][norm_lang],
            "estimated_seconds": spec["estimated_seconds"],
            "requires_key": spec["requires_key"],
            "offline_ready": spec["offline_ready"],
            "token_cost": spec["token_cost"],
            "lang": norm_lang,
        })
    return copy.deepcopy(cards)


# ---------------------------------------------------------------------------
# 3. 剪贴板钥匙被动感知（纯本地正则，零日志、零联网）
# ---------------------------------------------------------------------------

_RE_GEMINI_KEY = re.compile(r"\AAIza[0-9A-Za-z_-]{30,50}\Z")
_RE_OPENROUTER_KEY = re.compile(r"\Ask-or-v1-[0-9a-fA-F]{40,}\Z")
_RE_OPENAI_PROJ_KEY = re.compile(r"\Ask-proj-[0-9A-Za-z_-]{40,220}\Z")
_RE_GENERIC_SK_KEY = re.compile(r"\Ask-[0-9A-Za-z_-]{24,120}\Z")
_RE_ZHIPU_KEY = re.compile(r"\A[0-9a-fA-F]{32}\.[0-9A-Za-z]{16}\Z")

_KEY_PROVIDER_NOTES: Dict[str, Dict[str, str]] = {
    "gemini": {
        "zh-CN": "检测到疑似 Google Gemini API Key（纯本地正则识别，未联网探测），可前往设置填入 Gemini。",
        "en": "Detected a likely Google Gemini API key (local pattern check only, no network probe). You can save it under Gemini settings.",
    },
    "openrouter": {
        "zh-CN": "检测到疑似 OpenRouter API Key（纯本地正则识别，未联网探测），可前往设置填入 OpenRouter。",
        "en": "Detected a likely OpenRouter API key (local pattern check only, no network probe). You can save it under OpenRouter settings.",
    },
    "zhipu": {
        "zh-CN": "检测到疑似智谱清言（GLM）API Key（纯本地正则识别，未联网探测），可选择智谱清言预设后填入。",
        "en": "Detected a likely Zhipu GLM API key (local pattern check only, no network probe). Choose the Zhipu preset to save it.",
    },
    "generic_sk": {
        "zh-CN": "检测到通用 sk- 形态 API Key（纯本地识别，绝不跨站试探）。请自选其所属的国内/海外平台（如硅基流动、DeepSeek、通义千问、Kimi、OpenAI 等）后再填入。",
        "en": "Detected a generic sk- API key (local pattern check only; never probed across endpoints). Please choose its provider (e.g., SiliconFlow, DeepSeek, Qwen, Moonshot, OpenAI) before saving.",
    },
}


def _mask_key(raw_key: str, prefix_len: int) -> str:
    """脱敏显示：仅保留固定前缀后 2 位与末尾 2 位，中间以 *** 遮蔽，绝不泄露完整密钥。"""
    head_len = min(prefix_len + 2, max(1, len(raw_key) - 4))
    return f"{raw_key[:head_len]}***{raw_key[-2:]}"


def detect_clipboard_api_key(clip_text: Any, lang: str = "zh-CN") -> Optional[Dict[str, Any]]:
    """纯本地被动识别剪贴板中的高置信度 API Key。

    安全红线：
    - 绝不将 clip_text 原文写入任何日志、文件或返回值；
    - 绝不向任何平台发起网络探测请求；
    - 仅当文本为单行、无任何空白字符、严格匹配高置信度 Key 形态时返回提示字典，
      普通文章、代码、URL、多行文本一律返回 None。
    """
    if not isinstance(clip_text, str):
        return None
    if not clip_text or len(clip_text) > _MAX_CLIPBOARD_KEY_LEN:
        return None
    # 严格单行无空白：任意空格、制表符、换行符、全角空格一律拒判防误扰
    if any(ch.isspace() for ch in clip_text):
        return None

    norm_lang = normalize_lang(lang)

    if _RE_GEMINI_KEY.fullmatch(clip_text):
        return {
            "detected": True,
            "masked": _mask_key(clip_text, prefix_len=4),
            "hint_provider": "gemini",
            "note": _KEY_PROVIDER_NOTES["gemini"][norm_lang],
        }

    if clip_text.startswith("sk-or-v1-"):
        if _RE_OPENROUTER_KEY.fullmatch(clip_text):
            return {
                "detected": True,
                "masked": _mask_key(clip_text, prefix_len=9),
                "hint_provider": "openrouter",
                "note": _KEY_PROVIDER_NOTES["openrouter"][norm_lang],
            }
        # 明显截断或非法的 OpenRouter 前缀不降级误报为 generic_sk
        return None

    if _RE_ZHIPU_KEY.fullmatch(clip_text):
        return {
            "detected": True,
            "masked": _mask_key(clip_text, prefix_len=4),
            "hint_provider": "zhipu",
            "note": _KEY_PROVIDER_NOTES["zhipu"][norm_lang],
        }

    if _RE_OPENAI_PROJ_KEY.fullmatch(clip_text) or _RE_GENERIC_SK_KEY.fullmatch(clip_text):
        return {
            "detected": True,
            "masked": _mask_key(clip_text, prefix_len=3),
            "hint_provider": "generic_sk",
            "note": _KEY_PROVIDER_NOTES["generic_sk"][norm_lang],
        }

    return None


__all__ = [
    "MAX_QUICK_ACTIONS",
    "SUPPORTED_SCENES",
    "normalize_lang",
    "resolve_app_quick_actions",
    "get_zero_key_trial_cards",
    "detect_clipboard_api_key",
]
