# -*- coding: utf-8 -*-
"""POYO v1.1+ 屏幕涂鸦即指令 · Visual Sketch-to-Action（画笔颜色语义引擎）。

纯 Python 标准库、纯本地毫秒级实现，兼容 POYO 现有 6 色涂鸦画笔与用户自定义主题色：
  - 红色系（#fb7185 / #ff4d6d 等）→ fix_error（找茬 / 纠错 / 查报错）
  - 蓝色系（#38bdf8 / #3b82f6 / #5ca8ff 等）→ extract_table（提取数据 / 转表格 / 抄文字）
  - 黄色/琥珀系（#f59e0b / #ffd166 等）→ rewrite_polish（润色改写 / 大白话重写）
  - 绿色/薄荷系（#34d399 / #10b981 / #49c3a2 等）→ compare_diff（对比两处差异 / 翻译对照）
  - 紫色/粉色/墨灰默认系（#ff6b9d / #a855f7 / #27272a 等）→ ask_general（常规看屏提问）

核心原则：
  1. 语义直通可随时开关（semantic_enabled=False 时无条件退回常规看屏提问）。
  2. 用户原话绝对优先：当用户明确说出具体需求（如“把这个翻译成日文”）时，
     绝不劫持为画笔默认指令，仅将涂鸦颜色作为辅助视觉定位提示。
"""

from __future__ import annotations

import colorsys
import math
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple


# ---------------------------------------------------------------------------
# 1. 画笔语义模式定义（覆盖 4 类高频直通语义 + 1 类常规提问默认态）
# ---------------------------------------------------------------------------

SKETCH_COLOR_MODES: Dict[str, Dict[str, Any]] = {
    "fix_error": {
        "action_id": "fix_error",
        "color_family": "red",
        "color_name": "纠错红",
        "color_name_en": "Fix Red",
        "canonical_hex": "#fb7185",
        "example_hexes": ("#fb7185", "#ff4d6d", "#ef4444", "#e11d48", "#dc2626"),
        "emoji": "🔴",
        "short_label": "纠错/查报错",
        "short_label_en": "Fix / Debug",
        "badge_label": "🔴 红圈纠错模式",
        "badge_label_en": "🔴 Red Fix & Debug",
        "title": "找茬 / 纠错 / 查报错",
        "title_en": "Spot Errors / Debug / Proofread",
        "description": "优先定位红圈/红线里的错误、错别字或报错根因，直接给修改方案",
        "description_en": "Locate bugs, typos, or error root causes inside red markings and give direct fixes",
        "default_question": "请重点检查我用红色圈出/划出的区域，找出其中的错误、错别字、逻辑问题或报错根因，并直接给出修改方案。",
        "default_question_en": "Inspect the red-marked region, find any errors, typos, logic issues, or root causes, and give direct fixes.",
        "system_hint": (
            "[视觉画笔语义：红色=找茬/纠错/查报错] "
            "用户用红色画笔圈出或划出了重点区域。请优先定位红圈/红线内的代码报错、逻辑漏洞、数据异常、错别字或病句；"
            "先用一句话点出核心根因，再直接给出可复制替换的修改方案或排查步骤，简洁利落、不空泛说教。"
        ),
        "system_hint_en": (
            "[Sketch Brush Semantic: Red = Fix / Debug / Proofread] "
            "The user marked a focus area in red. Prioritize identifying bugs, error root causes, typos, or anomalies inside the red markings; "
            "state the root cause concisely first, then provide a direct ready-to-apply fix."
        ),
        "visual_hint": (
            "[视觉辅助提示：画面中有红色涂鸦标注（红笔通常用于定位错误或重点问题），"
            "但用户已明确说明需求，请严格以用户原话为准作答，仅将红圈/红线作为定位屏幕区域的视觉参考。]"
        ),
        "visual_hint_en": (
            "[Visual Auxiliary Hint: Red markings highlight the focus area (normally used for debugging/fixing), "
            "but the user asked an explicit question. Strictly follow the user's question and use the red strokes purely as a visual locator.]"
        ),
        "is_semantic": True,
    },
    "extract_table": {
        "action_id": "extract_table",
        "color_family": "blue",
        "color_name": "提取蓝",
        "color_name_en": "Extract Blue",
        "canonical_hex": "#38bdf8",
        "example_hexes": ("#38bdf8", "#3b82f6", "#5ca8ff", "#0ea5e9", "#2563eb"),
        "emoji": "🔵",
        "short_label": "提取/转表格",
        "short_label_en": "Extract / Table",
        "badge_label": "🔵 蓝框提取模式",
        "badge_label_en": "🔵 Blue Extract & Table",
        "title": "提取数据 / 转表格 / 抄文字",
        "title_en": "Extract Data / To Table / OCR Copy",
        "description": "把蓝框里的文字、参数或表格结构化输出为 Markdown 表格/纯文本方便一键复制",
        "description_en": "Extract text, parameters, or tables inside blue markings into clean Markdown tables or copyable plain text",
        "default_question": "请把蓝色框出/划出区域里的文字、参数或表格完整提取出来，整理为清晰的 Markdown 表格或可直接复制的纯文本。",
        "default_question_en": "Extract all text, parameters, or tabular data inside the blue-marked region into a clean Markdown table or copyable plain text.",
        "system_hint": (
            "[视觉画笔语义：蓝色=提取数据/转表格/抄文字] "
            "用户用蓝色画笔框选或划出了内容区域。请精准提取蓝框/蓝线内的文字、数值、配置参数或表格内容，"
            "优先按原有结构输出为规范的 Markdown 表格或干净易复制的纯文本；确保数字、单位与字段名零篡改、不遗漏。"
        ),
        "system_hint_en": (
            "[Sketch Brush Semantic: Blue = Extract Data / Table / Text] "
            "The user highlighted content in blue. Accurately extract the text, figures, parameters, or tables inside the blue markings "
            "and format them as a clean Markdown table or ready-to-copy plain text without altering values."
        ),
        "visual_hint": (
            "[视觉辅助提示：画面中有蓝色涂鸦标注（蓝笔通常用于框选提取内容），"
            "但用户已明确说明需求，请严格以用户原话为准作答，仅将蓝框/蓝线作为定位屏幕区域的视觉参考。]"
        ),
        "visual_hint_en": (
            "[Visual Auxiliary Hint: Blue markings highlight the focus area (normally used for extraction), "
            "but the user asked an explicit question. Strictly follow the user's question and use the blue strokes purely as a visual locator.]"
        ),
        "is_semantic": True,
    },
    "rewrite_polish": {
        "action_id": "rewrite_polish",
        "color_family": "yellow",
        "color_name": "改写黄",
        "color_name_en": "Polish Amber",
        "canonical_hex": "#f59e0b",
        "example_hexes": ("#f59e0b", "#ffd166", "#fbbf24", "#eab308", "#facc15"),
        "emoji": "🟡",
        "short_label": "润色/改写",
        "short_label_en": "Rewrite / Polish",
        "badge_label": "🟡 黄线润色模式",
        "badge_label_en": "🟡 Yellow Rewrite & Polish",
        "title": "润色改写 / 大白话重写",
        "title_en": "Rewrite / Polish / Plain Language",
        "description": "把黄线划出或圈出的段落改写得更通顺/简练，直接给成稿",
        "description_en": "Rewrite or polish yellow-highlighted passages to be clearer and smoother, delivering ready-to-use copy",
        "default_question": "请把黄色划出或圈出的段落润色改写得更通顺、简练（若原文晦涩则转成大白话），直接给出成稿方便使用。",
        "default_question_en": "Rewrite and polish the yellow-highlighted passage so it reads more smoothly and concisely, giving ready-to-use final text.",
        "system_hint": (
            "[视觉画笔语义：黄色=润色改写/大白话重写] "
            "用户用黄色/琥珀色画笔划出或圈出了文字段落。请在不改变核心原意的前提下，将其改写得更通顺、简练或通俗易懂，"
            "直接给出可直接替换使用的成稿（如适用可补充 1 个更简洁/更口语版本），避免长篇解释改写理论。"
        ),
        "system_hint_en": (
            "[Sketch Brush Semantic: Yellow/Amber = Rewrite & Polish] "
            "The user highlighted text in yellow/amber. Polish or simplify the passage while preserving its meaning, "
            "and deliver ready-to-use final copy directly without lengthy explanations."
        ),
        "visual_hint": (
            "[视觉辅助提示：画面中有黄色涂鸦标注（黄笔通常用于段落润色改写），"
            "但用户已明确说明需求，请严格以用户原话为准作答，仅将黄线/黄圈作为定位屏幕区域的视觉参考。]"
        ),
        "visual_hint_en": (
            "[Visual Auxiliary Hint: Yellow markings highlight the focus area (normally used for rewriting/polishing), "
            "but the user asked an explicit question. Strictly follow the user's question and use the yellow strokes purely as a visual locator.]"
        ),
        "is_semantic": True,
    },
    "compare_diff": {
        "action_id": "compare_diff",
        "color_family": "green",
        "color_name": "对比绿",
        "color_name_en": "Compare Mint",
        "canonical_hex": "#34d399",
        "example_hexes": ("#34d399", "#10b981", "#49c3a2", "#22c55e", "#14b8a6"),
        "emoji": "🟢",
        "short_label": "对比/对照",
        "short_label_en": "Compare / Diff",
        "badge_label": "🟢 绿笔对比模式",
        "badge_label_en": "🟢 Green Compare & Diff",
        "title": "对比两处差异 / 翻译对照",
        "title_en": "Compare Differences / Side-by-Side",
        "description": "若画了多个区域或箭头，重点对比差异并给结论；单处外文可做对照解读",
        "description_en": "Compare differences across green-marked regions or arrows and give a clear takeaway",
        "default_question": "请重点对比我用绿色标出的区域（或箭头连接的两处）之间的核心差异、优劣或对照要点，并直接给出结论。",
        "default_question_en": "Compare the key differences or side-by-side correspondence across the green-marked regions and summarize a clear conclusion.",
        "system_hint": (
            "[视觉画笔语义：绿色=对比差异/翻译对照] "
            "用户用绿色/薄荷色画笔标出了关注区域（可能包含多处圈选或箭头连线）。"
            "若标注了多个区域，请逐项对比它们的核心差异、优缺点并给出明确结论；"
            "若为单处外文或专业表达，请提供原文与译文/通俗解释的清晰对照。"
        ),
        "system_hint_en": (
            "[Sketch Brush Semantic: Green/Mint = Compare Diff / Side-by-Side] "
            "The user highlighted regions in green/mint (possibly multiple regions or arrows). "
            "Compare the key differences and trade-offs with a clear takeaway, or provide side-by-side translation/explanation when a single passage is marked."
        ),
        "visual_hint": (
            "[视觉辅助提示：画面中有绿色涂鸦标注（绿笔通常用于差异对比或对照），"
            "但用户已明确说明需求，请严格以用户原话为准作答，仅将绿色标注作为定位屏幕区域的视觉参考。]"
        ),
        "visual_hint_en": (
            "[Visual Auxiliary Hint: Green markings highlight the focus area (normally used for comparing/diffing), "
            "but the user asked an explicit question. Strictly follow the user's question and use the green strokes purely as a visual locator.]"
        ),
        "is_semantic": True,
    },
    "ask_general": {
        "action_id": "ask_general",
        "color_family": "pink",
        "color_name": "常规粉/紫",
        "color_name_en": "General Pink/Purple",
        "canonical_hex": "#ff6b9d",
        "example_hexes": ("#ff6b9d", "#f2b8c6", "#a855f7", "#8b5cf6", "#27272a"),
        "emoji": "🩷",
        "short_label": "常规提问",
        "short_label_en": "General Ask",
        "badge_label": "🩷 常规提问模式",
        "badge_label_en": "🩷 General Screen Q&A",
        "title": "常规看屏提问",
        "title_en": "General Screen Q&A",
        "description": "按用户语音/打字自然回答，涂鸦仅用于圈出提问区域",
        "description_en": "Answer naturally based on your voice or typed question; strokes simply point to the area",
        "default_question": "请看看我屏幕上画圈/标注的地方，帮我说明一下重点内容。",
        "default_question_en": "Look at the area I circled/marked on screen and explain the key points.",
        "system_hint": (
            "[视觉标注：常规看屏提问] "
            "用户在屏幕上做了涂鸦标记，请聚焦标注所在区域，结合上下文按用户问题自然、准确地回答。"
        ),
        "system_hint_en": (
            "[Visual Annotation: General Screen Q&A] "
            "The user marked an area on screen. Focus on the marked region and answer naturally and accurately."
        ),
        "visual_hint": (
            "[视觉辅助提示：画面中有涂鸦标记，请聚焦标注所在区域并按用户原话自然作答。]"
        ),
        "visual_hint_en": (
            "[Visual Auxiliary Hint: Screen markings highlight the focus area; answer the user's question naturally.]"
        ),
        "is_semantic": False,
    },
}

# POYO 现有 6 色涂鸦画笔（与 ui_web/doodle.py PALETTE 顺序 1-6 完全对齐）
POYO_DOODLE_PALETTE: Tuple[Dict[str, str], ...] = (
    {
        "shortcut": "1",
        "hex": "#ff6b9d",
        "action_id": "ask_general",
        "color_family": "pink",
        "name": "草莓粉",
        "name_en": "Strawberry Pink",
    },
    {
        "shortcut": "2",
        "hex": "#fb7185",
        "action_id": "fix_error",
        "color_family": "red",
        "name": "纠错红",
        "name_en": "Fix Red",
    },
    {
        "shortcut": "3",
        "hex": "#f59e0b",
        "action_id": "rewrite_polish",
        "color_family": "yellow",
        "name": "改写黄",
        "name_en": "Polish Amber",
    },
    {
        "shortcut": "4",
        "hex": "#38bdf8",
        "action_id": "extract_table",
        "color_family": "blue",
        "name": "提取蓝",
        "name_en": "Extract Blue",
    },
    {
        "shortcut": "5",
        "hex": "#34d399",
        "action_id": "compare_diff",
        "color_family": "green",
        "name": "对比绿",
        "name_en": "Compare Mint",
    },
    {
        "shortcut": "6",
        "hex": "#27272a",
        "action_id": "ask_general",
        "color_family": "neutral",
        "name": "石墨墨",
        "name_en": "Graphite Ink",
    },
)


# ---------------------------------------------------------------------------
# 2. 颜色解析与 RGB 欧氏距离 + HSV 色相混合稳健分类
# ---------------------------------------------------------------------------

_RGB_FUNC_RE = re.compile(
    r"^\s*rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*[0-9.]+)?\s*\)\s*$",
    re.IGNORECASE,
)

# 锚点表：(hex, action_id, color_family)
_COLOR_ANCHORS: Tuple[Tuple[str, str, str], ...] = (
    # Red -> fix_error
    ("#fb7185", "fix_error", "red"),
    ("#ff4d6d", "fix_error", "red"),
    ("#ef4444", "fix_error", "red"),
    ("#e11d48", "fix_error", "red"),
    ("#dc2626", "fix_error", "red"),
    ("#ff3b30", "fix_error", "red"),
    ("#f43f5e", "fix_error", "red"),
    ("#ff5252", "fix_error", "red"),
    # Blue -> extract_table
    ("#38bdf8", "extract_table", "blue"),
    ("#3b82f6", "extract_table", "blue"),
    ("#5ca8ff", "extract_table", "blue"),
    ("#0ea5e9", "extract_table", "blue"),
    ("#2563eb", "extract_table", "blue"),
    ("#60a5fa", "extract_table", "blue"),
    ("#06b6d4", "extract_table", "blue"),
    ("#4f46e5", "extract_table", "blue"),
    # Yellow / Amber -> rewrite_polish
    ("#f59e0b", "rewrite_polish", "yellow"),
    ("#ffd166", "rewrite_polish", "yellow"),
    ("#fbbf24", "rewrite_polish", "yellow"),
    ("#eab308", "rewrite_polish", "yellow"),
    ("#facc15", "rewrite_polish", "yellow"),
    ("#f97316", "rewrite_polish", "yellow"),
    ("#fde047", "rewrite_polish", "yellow"),
    # Green / Mint -> compare_diff
    ("#34d399", "compare_diff", "green"),
    ("#10b981", "compare_diff", "green"),
    ("#49c3a2", "compare_diff", "green"),
    ("#22c55e", "compare_diff", "green"),
    ("#16a34a", "compare_diff", "green"),
    ("#14b8a6", "compare_diff", "green"),
    ("#84cc16", "compare_diff", "green"),
    ("#4ade80", "compare_diff", "green"),
    # Pink / Purple / Neutral -> ask_general
    ("#ff6b9d", "ask_general", "pink"),
    ("#f2b8c6", "ask_general", "pink"),
    ("#e26d8a", "ask_general", "pink"),
    ("#c1939e", "ask_general", "pink"),
    ("#ff9ec0", "ask_general", "pink"),
    ("#ec4899", "ask_general", "pink"),
    ("#f472b6", "ask_general", "pink"),
    ("#ffc0cb", "ask_general", "pink"),
    ("#a855f7", "ask_general", "purple"),
    ("#8b5cf6", "ask_general", "purple"),
    ("#c084fc", "ask_general", "purple"),
    ("#9333ea", "ask_general", "purple"),
    ("#d946ef", "ask_general", "purple"),
    ("#27272a", "ask_general", "neutral"),
    ("#52525b", "ask_general", "neutral"),
    ("#71717a", "ask_general", "neutral"),
    ("#ffffff", "ask_general", "neutral"),
    ("#000000", "ask_general", "neutral"),
)


def parse_hex_color(color_str: Any) -> Optional[Tuple[int, int, int]]:
    """解析 #RGB / #RRGGBB / #RRGGBBAA / rgb(r,g,b) 为 (r, g, b) 整数三元组。"""
    if color_str is None:
        return None
    raw = str(color_str).strip()
    if not raw:
        return None

    m = _RGB_FUNC_RE.match(raw)
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255:
            return (r, g, b)
        return None

    h = raw.lstrip("#").strip()
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    elif len(h) == 4:
        # #RGBA -> 忽略 Alpha
        h = "".join(c * 2 for c in h[:3])
    elif len(h) == 8:
        # #RRGGBBAA -> 忽略 Alpha
        h = h[:6]

    if len(h) != 6:
        return None
    try:
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    except ValueError:
        return None


def _rgb_distance(c1: Tuple[int, int, int], c2: Tuple[int, int, int]) -> float:
    return math.sqrt(
        (c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2
    )


_ANCHOR_RGB: Tuple[Tuple[str, Tuple[int, int, int], str, str], ...] = tuple(
    (hx, parse_hex_color(hx) or (0, 0, 0), aid, fam)
    for hx, aid, fam in _COLOR_ANCHORS
)


def _is_english(lang: str) -> bool:
    return str(lang or "zh-CN").strip().lower().startswith("en")


def classify_sketch_color(hex_color: str) -> Dict[str, Any]:
    """将任意画笔色值归类到 POYO 涂鸦语义模式（RGB 欧氏距离 + HSV 色相稳健融合）。

    兼容 POYO 默认 6 色、扩展推荐色以及用户自定义莫兰迪/霓虹主题色。
    输入非法色值时不会抛异常，安全退回 `ask_general` 且 `valid=False`。
    """
    rgb = parse_hex_color(hex_color)
    if rgb is None:
        mode = SKETCH_COLOR_MODES["ask_general"]
        return {
            "input_color": str(hex_color or ""),
            "hex": "",
            "rgb": None,
            "hsv": None,
            "color_family": "neutral",
            "action_id": "ask_general",
            "badge_label": mode["badge_label"],
            "badge_label_en": mode["badge_label_en"],
            "short_label": mode["short_label"],
            "short_label_en": mode["short_label_en"],
            "confidence": 0.0,
            "nearest_anchor": mode["canonical_hex"],
            "euclidean_distance": None,
            "is_semantic": False,
            "valid": False,
        }

    norm_hex = "#%02x%02x%02x" % rgb
    h_frac, s, v = colorsys.rgb_to_hsv(rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0)
    h_deg = round(h_frac * 360.0, 2)
    s_r = round(s, 4)
    v_r = round(v, 4)

    # 计算全局最近锚点（RGB 欧氏距离）
    nearest_hex = ""
    nearest_aid = "ask_general"
    nearest_fam = "neutral"
    min_dist = 9999.0
    for ahx, argb, aid, fam in _ANCHOR_RGB:
        d = _rgb_distance(rgb, argb)
        if d < min_dist:
            min_dist = d
            nearest_hex = ahx
            nearest_aid = aid
            nearest_fam = fam

    # Step 1: 高精度锚点命中（涵盖 POYO 现有 6 色及所有官方推荐色，避免红/粉边界漂移）
    if min_dist <= 16.0:
        action_id = nearest_aid
        color_family = nearest_fam
        confidence = round(max(0.92, 1.0 - min_dist / 120.0), 3)
    # Step 2: 无彩色 / 极低饱和度 / 极暗墨灰 -> 常规默认系
    elif s < 0.16 or v < 0.18:
        action_id = "ask_general"
        color_family = "neutral"
        confidence = round(max(0.75, 1.0 - s * 1.2), 3)
    # Step 3: 柔和莫兰迪浅粉 / 樱花粉保护（避免误触红色纠错）
    elif (h_deg >= 320.0 or h_deg <= 12.0) and s < 0.42 and v >= 0.68:
        action_id = "ask_general"
        color_family = "pink"
        confidence = round(max(0.78, 0.94 - s * 0.35), 3)
    # Step 4: HSV 全色环稳健分区（兼容任意自定义主题色）
    else:
        if h_deg < 22.0 or h_deg >= 346.0:
            action_id = "fix_error"
            color_family = "red"
        elif 22.0 <= h_deg < 72.0:
            action_id = "rewrite_polish"
            color_family = "yellow"
        elif 72.0 <= h_deg < 178.0:
            action_id = "compare_diff"
            color_family = "green"
        elif 178.0 <= h_deg < 252.0:
            action_id = "extract_table"
            color_family = "blue"
        elif 252.0 <= h_deg < 305.0:
            action_id = "ask_general"
            color_family = "purple"
        else:
            action_id = "ask_general"
            color_family = "pink"

        # 计算同语义类锚点最小距离，合成置信度
        cls_min_dist = min(
            (_rgb_distance(rgb, argb) for _hx, argb, aid, _f in _ANCHOR_RGB if aid == action_id),
            default=120.0,
        )
        prox = max(0.0, 1.0 - cls_min_dist / 260.0)
        sat_bonus = min(1.0, s / 0.6) * 0.15
        confidence = round(min(0.95, max(0.60, 0.58 + prox * 0.25 + sat_bonus)), 3)

    mode = SKETCH_COLOR_MODES[action_id]
    return {
        "input_color": str(hex_color or ""),
        "hex": norm_hex,
        "rgb": rgb,
        "hsv": (h_deg, s_r, v_r),
        "color_family": color_family,
        "action_id": action_id,
        "badge_label": mode["badge_label"],
        "badge_label_en": mode["badge_label_en"],
        "short_label": mode["short_label"],
        "short_label_en": mode["short_label_en"],
        "confidence": confidence,
        "nearest_anchor": nearest_hex,
        "euclidean_distance": round(min_dist, 2),
        "is_semantic": bool(mode["is_semantic"]),
        "valid": True,
    }


# ---------------------------------------------------------------------------
# 3. 泛化口令 vs 明确用户提问判定（尊重用户原话！）
# ---------------------------------------------------------------------------

_PUNCT_SPACE_RE = re.compile(r"[\s,，。\.!！\?？~～、;；:：\"'“”‘’()（）\[\]【】…\-—_]+")
_ZH_PREFIX_RE = re.compile(r"^(?:(?:小爱|poyo|波哟|请问|麻烦你?|请|帮我|帮忙|给我|来|你)+)", re.IGNORECASE)
_ZH_SUFFIX_RE = re.compile(r"(?:(?:一下|下|吧|呀|啊|呢|哦|嘛|呗|哈|了|的|好吗|行吗|可以吗)+)$", re.IGNORECASE)

_GENERIC_ZH_PHRASES = frozenset({
    "",
    "看",
    "看看",
    "看这个",
    "看这",
    "看这里",
    "看这儿",
    "看看这个",
    "看看这",
    "看看这里",
    "看看这儿",
    "看看圈的",
    "看看我圈的",
    "看看画的",
    "看看我画的",
    "看我圈的",
    "看我画的",
    "处理",
    "处理这个",
    "处理这里",
    "处理这儿",
    "处理这",
    "搞",
    "搞这个",
    "弄",
    "弄这个",
    "整",
    "干活",
    "开始",
    "执行",
    "确认",
    "确定",
    "提交",
    "发送",
    "好",
    "好的",
    "行",
    "嗯",
    "这个",
    "这里",
    "这儿",
    "这个呢",
    "这里呢",
    "怎么办",
    "咋办",
    "怎么弄",
    "怎么处理",
    "怎么样",
    "帮帮我",
    "帮我",
    "安排",
    "来吧",
    "就这个",
})

_GENERIC_EN_PHRASES = frozenset({
    "",
    "look",
    "takealook",
    "havealook",
    "check",
    "checkthis",
    "checkit",
    "checkthisout",
    "checkhere",
    "handle",
    "handlethis",
    "handleit",
    "process",
    "processthis",
    "processit",
    "dothis",
    "doit",
    "help",
    "helpme",
    "helpwiththis",
    "this",
    "here",
    "go",
    "goahead",
    "ok",
    "okay",
    "confirm",
    "submit",
    "run",
    "done",
    "please",
})


def is_generic_sketch_question(user_question: str) -> bool:
    """判断用户提问是否为空、纯确认或仅“帮我看看/处理一下”等泛化触发词。

    只要包含具体任务诉求（如“把这个翻译成日文”“帮我看看这行是不是少了逗号”），
    即返回 False，确保用户原话拥有最高优先级。
    """
    raw = str(user_question or "").strip()
    if not raw:
        return True

    compact = _PUNCT_SPACE_RE.sub("", raw).lower()
    if not compact:
        return True

    if compact in _GENERIC_ZH_PHRASES or compact in _GENERIC_EN_PHRASES:
        return True

    # 剥离礼貌前后缀后再做整句精确匹配（绝不做子串匹配，防止误伤具体提问）
    stripped = _ZH_PREFIX_RE.sub("", compact)
    stripped = _ZH_SUFFIX_RE.sub("", stripped)
    if stripped in _GENERIC_ZH_PHRASES or stripped in _GENERIC_EN_PHRASES:
        return True

    # 英文礼貌前缀剥离
    en_stripped = re.sub(r"^(?:please|pls|hey|poyo|can\s*you|could\s*you)+", "", compact)
    en_stripped = re.sub(r"(?:please|pls|now|forme)+$", "", en_stripped)
    if en_stripped in _GENERIC_EN_PHRASES:
        return True

    return False


# ---------------------------------------------------------------------------
# 4. 涂鸦元数据标准化与意图推理
# ---------------------------------------------------------------------------

def _extract_strokes_info(strokes_meta: Any) -> Tuple[List[str], List[str], int]:
    """统一解析多种格式的 strokes_meta -> (colors, shapes, count)。"""
    if not isinstance(strokes_meta, dict):
        return [], [], 0

    colors: List[str] = []
    shapes: List[str] = []

    raw_colors = strokes_meta.get("colors")
    if isinstance(raw_colors, str) and raw_colors.strip():
        colors.append(raw_colors.strip())
    elif isinstance(raw_colors, (list, tuple)):
        for c in raw_colors:
            if isinstance(c, str) and c.strip():
                colors.append(c.strip())

    # 兼容单数键 color
    single_color = strokes_meta.get("color")
    if not colors and isinstance(single_color, str) and single_color.strip():
        colors.append(single_color.strip())

    raw_shapes = strokes_meta.get("shapes")
    if isinstance(raw_shapes, str) and raw_shapes.strip():
        shapes.append(raw_shapes.strip().lower())
    elif isinstance(raw_shapes, (list, tuple)):
        for sh in raw_shapes:
            if isinstance(sh, str) and sh.strip():
                shapes.append(sh.strip().lower())

    # 兼容结构化笔画列表 strokes=[{"color": ..., "shape": ...}, ...]
    raw_strokes = strokes_meta.get("strokes")
    if isinstance(raw_strokes, (list, tuple)):
        for item in raw_strokes:
            if not isinstance(item, dict):
                continue
            sc = item.get("color")
            if isinstance(sc, str) and sc.strip():
                colors.append(sc.strip())
            ss = item.get("shape") or item.get("tool")
            if isinstance(ss, str) and ss.strip():
                shapes.append(ss.strip().lower())

    raw_count = strokes_meta.get("count")
    try:
        count = int(raw_count) if raw_count is not None else 0
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        count = max(len(colors), len(shapes), len(raw_strokes) if isinstance(raw_strokes, (list, tuple)) else 0)

    return colors, shapes, count


def _select_dominant_color(colors: Iterable[str]) -> Tuple[Dict[str, Any], List[str]]:
    """从多笔颜色中选出主导颜色分类结果与次要语义动作列表。

    规则：
      1. 只要存在语义色（红/蓝/黄/绿），优先在语义色中按出现次数投票；
      2. 票数相同时以最后落笔的语义色胜出（更贴合用户最新意图）；
      3. 若全为非语义默认色（粉/紫/墨灰），按出现次数与最后落笔选出代表色。
    """
    classified: List[Dict[str, Any]] = [classify_sketch_color(c) for c in colors]
    valid_items = [c for c in classified if c["valid"]]
    if not valid_items:
        return classify_sketch_color(""), []

    semantic_items = [c for c in valid_items if c["is_semantic"]]
    pool = semantic_items if semantic_items else valid_items

    counts: Dict[str, int] = {}
    last_idx: Dict[str, int] = {}
    last_item: Dict[str, Dict[str, Any]] = {}
    for idx, item in enumerate(pool):
        aid = item["action_id"]
        counts[aid] = counts.get(aid, 0) + 1
        last_idx[aid] = idx
        last_item[aid] = item

    # 按 (出现次数, 最后出现位置) 降序选取主导动作
    ranked_actions = sorted(
        counts.keys(),
        key=lambda aid: (counts[aid], last_idx[aid]),
        reverse=True,
    )
    dominant_aid = ranked_actions[0]
    secondary_actions = [aid for aid in ranked_actions[1:] if SKETCH_COLOR_MODES[aid]["is_semantic"]]
    return last_item[dominant_aid], secondary_actions


def _shape_hint_suffix(action_id: str, shapes: List[str], count: int, is_en: bool) -> str:
    """结合笔画形状（矩形框/箭头/多区域）补充精准视觉提示。"""
    shape_set = set(shapes)
    if action_id == "compare_diff":
        if "arrow" in shape_set or count >= 2 or len(shapes) >= 2:
            return (
                "（检测到多处绿色标注或箭头连线，请重点逐项对比各标注区域之间的差异并给出明确结论。）"
                if not is_en
                else " (Multiple green regions or arrows detected: compare each marked region side-by-side and give a clear conclusion.)"
            )
    elif action_id == "extract_table":
        if "rect" in shape_set or "box" in shape_set:
            return (
                "（检测到蓝色矩形框选，请优先按框内原始行列结构输出为 Markdown 表格或整齐纯文本。）"
                if not is_en
                else " (Blue rectangle selection detected: preserve the original row/column structure as a Markdown table or clean text.)"
            )
    elif action_id == "fix_error":
        if "rect" in shape_set or "box" in shape_set:
            return (
                "（检测到红色框选区域，请聚焦框内报错/异常片段直接给修复方案。）"
                if not is_en
                else " (Red box selection detected: focus on the boxed error/anomaly and provide a direct fix.)"
            )
    return ""


def infer_sketch_intent(
    strokes_meta: Optional[Dict[str, Any]],
    user_question: str = "",
    semantic_enabled: bool = True,
    lang: str = "zh-CN",
) -> Dict[str, Any]:
    """根据屏幕涂鸦元数据与用户提问，推理本次视觉指令意图。

    Args:
        strokes_meta: 涂鸦元数据，支持
            `{"colors": ["#ff4d6d", ...], "shapes": ["rect", "freehand"], "count": N}`
            及 `{"strokes": [...]}` 等结构。
        user_question: 用户语音转写或打字内容（可为空）。
        semantic_enabled: 是否启用「画笔颜色语义直通」；False 时一律退回常规提问。
        lang: 界面语言（`"zh-CN"` 或 `"en-US"`）。

    Returns:
        包含 `action_id`, `badge_label`, `system_hint`, `default_question`,
        `effective_question`, `semantic_triggered`, `override_by_user` 等字段的字典。
    """
    is_en = _is_english(lang)
    colors, shapes, count = _extract_strokes_info(strokes_meta)
    dominant_info, secondary_actions = _select_dominant_color(colors)

    detected_action_id = dominant_info["action_id"] if dominant_info["valid"] else "ask_general"
    detected_mode = SKETCH_COLOR_MODES[detected_action_id]
    general_mode = SKETCH_COLOR_MODES["ask_general"]

    cleaned_q = str(user_question or "").strip()
    is_generic_q = is_generic_sketch_question(cleaned_q)
    explicit_user_q = bool(cleaned_q) and (not is_generic_q)

    # 分支 1：用户关闭了颜色语义直通 -> 一律退回常规提问
    if not semantic_enabled:
        default_q = general_mode["default_question_en"] if is_en else general_mode["default_question"]
        return {
            "action_id": "ask_general",
            "detected_action_id": detected_action_id,
            "semantic_enabled": False,
            "semantic_triggered": False,
            "override_by_user": explicit_user_q,
            "user_question": cleaned_q,
            "effective_question": cleaned_q if cleaned_q else default_q,
            "default_question": default_q,
            "badge_label": general_mode["badge_label_en"] if is_en else general_mode["badge_label"],
            "short_label": general_mode["short_label_en"] if is_en else general_mode["short_label"],
            "system_hint": general_mode["system_hint_en"] if is_en else general_mode["system_hint"],
            "dominant_color": dominant_info["hex"],
            "color_family": dominant_info["color_family"],
            "color_info": dominant_info,
            "stroke_count": count,
            "shapes": shapes,
            "secondary_actions": [],
        }

    # 分支 2：用户明确说了具体问题（如“把这个翻译成日文”）-> 尊重用户原话，颜色仅作辅助视觉提示
    if explicit_user_q:
        visual_hint = detected_mode["visual_hint_en"] if is_en else detected_mode["visual_hint"]
        if detected_mode["is_semantic"]:
            badge = (
                f"{detected_mode['emoji']} {detected_mode['color_name_en']} Locator · Custom Ask"
                if is_en
                else f"{detected_mode['emoji']} {detected_mode['color_name']}定位 · 按提问回答"
            )
            short_lbl = "Custom Ask" if is_en else "按提问回答"
        else:
            badge = general_mode["badge_label_en"] if is_en else general_mode["badge_label"]
            short_lbl = general_mode["short_label_en"] if is_en else general_mode["short_label"]

        default_q = general_mode["default_question_en"] if is_en else general_mode["default_question"]
        return {
            "action_id": "ask_general",
            "detected_action_id": detected_action_id,
            "semantic_enabled": True,
            "semantic_triggered": False,
            "override_by_user": True,
            "user_question": cleaned_q,
            "effective_question": cleaned_q,
            "default_question": default_q,
            "badge_label": badge,
            "short_label": short_lbl,
            "system_hint": visual_hint,
            "dominant_color": dominant_info["hex"],
            "color_family": dominant_info["color_family"],
            "color_info": dominant_info,
            "stroke_count": count,
            "shapes": shapes,
            "secondary_actions": secondary_actions,
        }

    # 分支 3：用户没说话 / 只说「帮我看看」「处理一下」/ 直接按确认
    # 若命中语义色则触发画笔颜色语义直通，否则退回常规提问
    active_mode = detected_mode if detected_mode["is_semantic"] else general_mode
    active_action_id = active_mode["action_id"]
    triggered = bool(active_mode["is_semantic"])

    base_hint = active_mode["system_hint_en"] if is_en else active_mode["system_hint"]
    shape_suffix = _shape_hint_suffix(active_action_id, shapes, count, is_en) if triggered else ""
    multi_suffix = ""
    if triggered and secondary_actions:
        sec_names = [
            SKETCH_COLOR_MODES[a]["short_label_en" if is_en else "short_label"]
            for a in secondary_actions
        ]
        multi_suffix = (
            f" (Secondary markings also present: {', '.join(sec_names)}; address them briefly if helpful.)"
            if is_en
            else f"（同时检测到辅助色标记：{'、'.join(sec_names)}，主任务完成后如有需要可顺带兼顾。）"
        )

    default_q = active_mode["default_question_en"] if is_en else active_mode["default_question"]
    return {
        "action_id": active_action_id,
        "detected_action_id": detected_action_id,
        "semantic_enabled": True,
        "semantic_triggered": triggered,
        "override_by_user": False,
        "user_question": cleaned_q,
        "effective_question": default_q,
        "default_question": default_q,
        "badge_label": active_mode["badge_label_en"] if is_en else active_mode["badge_label"],
        "short_label": active_mode["short_label_en"] if is_en else active_mode["short_label"],
        "system_hint": (base_hint + shape_suffix + multi_suffix).strip(),
        "dominant_color": dominant_info["hex"],
        "color_family": dominant_info["color_family"],
        "color_info": dominant_info,
        "stroke_count": count,
        "shapes": shapes,
        "secondary_actions": secondary_actions,
    }


# ---------------------------------------------------------------------------
# 5. 前端悬浮胶囊图例（支持中英双语，供 doodle.html / doodle.py 复用）
# ---------------------------------------------------------------------------

def get_palette_legend(
    lang: str = "zh-CN",
    custom_primary_hex: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """返回 POYO 6 色涂鸦画笔语义图例列表（支持中英双语）。

    Args:
        lang: `"zh-CN"`（默认）或 `"en-US"` / `"en"`。
        custom_primary_hex: 可选，若用户自定义了第 1 颗主题色珠，将自动重新归类并更新首项图例。
    """
    is_en = _is_english(lang)
    legend: List[Dict[str, Any]] = []

    for idx, bead in enumerate(POYO_DOODLE_PALETTE):
        hx = bead["hex"]
        action_id = bead["action_id"]
        color_family = bead["color_family"]
        name = bead["name_en"] if is_en else bead["name"]

        if idx == 0 and custom_primary_hex:
            cls = classify_sketch_color(custom_primary_hex)
            if cls["valid"]:
                hx = cls["hex"]
                action_id = cls["action_id"]
                color_family = cls["color_family"]
                name = "Theme Pen" if is_en else "主题色"

        mode = SKETCH_COLOR_MODES[action_id]
        legend.append(
            {
                "index": idx,
                "shortcut": bead["shortcut"],
                "hex": hx,
                "color_family": color_family,
                "action_id": action_id,
                "name": name,
                "emoji": mode["emoji"],
                "short_label": mode["short_label_en"] if is_en else mode["short_label"],
                "badge_label": mode["badge_label_en"] if is_en else mode["badge_label"],
                "title": mode["title_en"] if is_en else mode["title"],
                "description": mode["description_en"] if is_en else mode["description"],
                "is_semantic": bool(mode["is_semantic"]),
            }
        )

    return legend


__all__ = [
    "SKETCH_COLOR_MODES",
    "POYO_DOODLE_PALETTE",
    "parse_hex_color",
    "classify_sketch_color",
    "is_generic_sketch_question",
    "infer_sketch_intent",
    "get_palette_legend",
]
