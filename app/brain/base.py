# -*- coding: utf-8 -*-
"""大脑适配层接口（容容硬要求：大脑可外接、可替换，不许焊死）。

业务代码只准调用这里定义的两个能力：
  - tidy_text(...)       把口语语音/草稿整理成纯正文
  - see_and_answer(...)  看截图回答问题
换 provider 只改 config.json，不改业务代码。新 provider 按本接口实现即可。
"""
import os


class BrainError(Exception):
    """大脑调用失败。message 里绝不许包含 key 的任何片段。"""


def get_api_key(env_name):
    """key 只从环境变量读：先进程环境，再用户环境变量（注册表）。绝不落盘、绝不打印。"""
    if not env_name:
        return ""
    v = os.environ.get(env_name, "")
    if v:
        return v.strip()
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as k:
            v, _ = winreg.QueryValueEx(k, env_name)
            return str(v).strip()
    except Exception:
        return ""


class BrainProvider:
    name = "base"
    # 能力声明：后续 provider 若不支持音频/视觉，在这里如实标注，业务层据此降级。
    capabilities = {"audio_in": False, "vision": False, "text": True}

    def __init__(self, cfg):
        self.cfg = cfg or {}

    def tidy_text(self, audio_wav=None, raw_text=None, memory=""):
        """把语音（WAV bytes）或草稿文本整理成纯正文，只返回正文字符串。"""
        raise NotImplementedError

    def see_and_answer(self, image_png=None, question="", memory="", context=""):
        """看截图（PNG/JPEG bytes）回答问题，返回简短中文回答。"""
        raise NotImplementedError

    def polish_text(self, instruction="", original="", memory=""):
        """按语音指令改稿：只返回改好的正文（加项①改稿模式）。"""
        raise NotImplementedError

    def extract_reminder(self, text="", now_str=""):
        """从一句口语里抽取待办：返回 dict {content, when_iso} 或 None（加项②随口记）。"""
        raise NotImplementedError

    def locate(self, image_png=None, query="", memory=""):
        """在截图里定位目标中心：返回 (x, y) 0-1000 相对坐标，找不到返回 None（画圈指路用）。"""
        raise NotImplementedError

    # ---- 可选能力（2026-12-22 对话主路由/二期）：provider 不支持时返回
    # None，业务层据此降级，不许假装支持。----
    def transcribe(self, audio_wav=None):
        """只转写、不整理：返回录音的原始文字（对话分派判意图用）。"""
        return None

    def route_intent(self, text="", has_selection=False, now_str=""):
        """意图分派：返回 {"route": ..., "arg": ...} 或 None（分派不了）。"""
        return None

    def compose_text(self, raw_text="", memory=""):
        """口述成文（容容定版话术）：把口述素材写成一篇文章，只返回成稿。"""
        return None

    def extract_text(self, image_png=None):
        """图里取字：把图片里的文字原样打出来，只返回文字本身。"""
        return None

    def plan_action(self, image_png=None, goal="", history=None, memory=""):
        """Skydive 式执行循环的单步规划：返回动作 dict 或 None。"""
        return None

    def watch_react(self, image_png=None, recent_notes=None, memory=""):
        """陪看模式（二期②）：对发生明显变化的画面给一句极短自然搭话；
        无值得说的变化返回 None（SKIP）。"""
        return None
