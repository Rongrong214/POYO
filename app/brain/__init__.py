# -*- coding: utf-8 -*-
"""大脑工厂：按 config.json 的 brain.provider 造大脑。换大脑只改配置。"""
from .base import BrainProvider, BrainError  # noqa: F401


def make_brain(brain_cfg):
    brain_cfg = brain_cfg or {}
    provider = (brain_cfg.get("provider") or "gemini").lower()
    providers = brain_cfg.get("providers") or {}
    cfg = dict(providers.get(provider) or {})
    if "mode" not in cfg and brain_cfg.get("mode"):
        cfg["mode"] = brain_cfg.get("mode")
    if "asr" not in cfg and isinstance(brain_cfg.get("asr"), dict):
        cfg["asr"] = dict(brain_cfg.get("asr") or {})
    if provider == "gemini":
        from .gemini import GeminiProvider
        return GeminiProvider(cfg)
    if provider in ("deepseek", "openai_compat", "local"):
        from .openai_compat import OpenAICompatProvider
        return OpenAICompatProvider(cfg, provider_name=provider)
    raise BrainError("不支持的大脑类型 '%s'" % provider)
