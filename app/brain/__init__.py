# -*- coding: utf-8 -*-
"""大脑工厂：按 config.json 的 brain.provider 造大脑，并统一归一化厂商别名与中英友好名。"""
from .base import BrainProvider, BrainError  # noqa: F401


# 允许旧配置 / 预设卡片 ID / 别名无缝映射到规范底层适配器，绝不崩溃也绝不向用户裸露内部 ID
_PROVIDER_ALIASES = {
    "gemini": "gemini",
    "global_all": "gemini",
    "deepseek": "deepseek",
    "deepseek_text": "deepseek",
    "local": "local",
    "local_vl": "local",
    "local_gemma": "local",
    "local_off": "local",
    "ollama": "local",
    "openai_compat": "openai_compat",
    "domestic": "openai_compat",
    "cn_all": "openai_compat",
    "cn_vision": "openai_compat",
    "siliconflow": "openai_compat",
    "dashscope": "openai_compat",
    "qwen": "openai_compat",
    "zhipu": "openai_compat",
    "glm": "openai_compat",
    "doubao": "openai_compat",
    "kimi": "openai_compat",
    "moonshot": "openai_compat",
    "openai": "openai_compat",
    "openrouter": "openai_compat",
}

_PRESET_LABELS = {
    "siliconflow": ("国内全能合集 · 硅基流动", "CN All-in-One · SiliconFlow"),
    "dashscope": ("国产大厂看屏 · 通义千问 VL", "CN Vision · Qwen VL (Bailian)"),
    "zhipu": ("国产大厂看屏 · 智谱 GLM-4V", "CN Vision · Zhipu GLM-4V"),
    "doubao": ("国产大厂看屏 · 豆包视觉", "CN Vision · Doubao Vision"),
    "kimi": ("国产大厂看屏 · Kimi 视觉", "CN Vision · Kimi Vision"),
    "domestic": ("国产大厂看屏", "CN Vision Direct"),
    "cn_all": ("国内全能合集 · 硅基流动", "CN All-in-One · SiliconFlow"),
    "cn_vision": ("国产大厂看屏", "CN Vision Direct"),
    "gemini": ("海外旗舰全能 · Google Gemini", "Global Flagship · Google Gemini"),
    "global_all": ("海外旗舰全能", "Global Flagship"),
    "openai": ("海外旗舰全能 · OpenAI GPT-4o", "Global Flagship · OpenAI GPT-4o"),
    "openrouter": ("海外旗舰全能 · OpenRouter / 中转", "Global Flagship · OpenRouter / Relay"),
    "openai_compat": ("国产直连 / OpenAI 兼容", "CN Direct / OpenAI-Compatible"),
    "local_vl": ("本机免费离线 · Ollama 看屏", "Local Offline · Ollama Vision"),
    "local_gemma": ("本机免费离线 · Ollama 轻看屏", "Local Offline · Ollama Gemma3"),
    "local": ("本机免费离线 · Ollama", "Local Offline · Ollama"),
    "local_off": ("本机免费离线 · Ollama", "Local Offline · Ollama"),
    "ollama": ("本机免费离线 · Ollama", "Local Offline · Ollama"),
    "deepseek": ("DeepSeek 官方（纯文本写作）", "DeepSeek Official (Text-Only)"),
    "deepseek_text": ("DeepSeek 官方（纯文本写作）", "DeepSeek Official (Text-Only)"),
}


def normalize_provider_id(raw_provider):
    p = str(raw_provider or "gemini").strip().lower()
    return _PROVIDER_ALIASES.get(p, p)


def infer_soul_preset_id(provider="", base_url="", fast_model="", deep_model="", vision_model=""):
    raw = str(provider or "gemini").strip().lower()
    u = str(base_url or "").strip().lower()
    models_l = " ".join(str(x or "").strip().lower() for x in (vision_model, fast_model, deep_model))

    if raw in ("gemini", "global_all"):
        return "gemini"
    if raw in ("deepseek", "deepseek_text"):
        return "deepseek"
    if raw in ("local", "local_vl", "local_gemma", "local_off", "ollama"):
        if "gemma3" in models_l or "gemma-3" in models_l:
            return "local_gemma"
        if any(k in models_l for k in ("vl", "vision", "llava", "moondream", "minicpm-v", "pixtral", "internvl")):
            return "local_vl"
        return "local"

    # OpenAI 兼容 / 国产直连：优先按实际 base_url 精确识别灵魂卡子项
    if "siliconflow" in u:
        return "siliconflow"
    if "dashscope" in u or "aliyuncs.com" in u:
        return "dashscope"
    if "bigmodel.cn" in u or "zhipu" in u:
        return "zhipu"
    if "volces.com" in u or "volcengine" in u:
        return "doubao"
    if "moonshot.cn" in u:
        return "kimi"
    if "openrouter.ai" in u:
        return "openrouter"
    if "api.openai.com" in u:
        return "openai"

    if raw in _PRESET_LABELS:
        return raw
    return "openai_compat"


def friendly_provider_label(provider="", base_url="", fast_model="", deep_model="", vision_model="", lang="zh"):
    pid = infer_soul_preset_id(
        provider=provider,
        base_url=base_url,
        fast_model=fast_model,
        deep_model=deep_model,
        vision_model=vision_model,
    )
    pair = _PRESET_LABELS.get(pid)
    is_en = str(lang or "zh").strip().lower().startswith("en")
    if pair:
        return pair[1] if is_en else pair[0]
    return "Custom Compatible Engine" if is_en else "自定义兼容引擎"


def make_brain(brain_cfg):
    brain_cfg = brain_cfg or {}
    raw_provider = str(brain_cfg.get("provider") or "gemini").strip().lower()
    provider = normalize_provider_id(raw_provider)
    providers = brain_cfg.get("providers") or {}
    # 若用户配置里直接写了子预设名（如 domestic / siliconflow / dashscope），优先合并其专属项与 openai_compat 基础项
    cfg = dict(providers.get(provider) or {})
    if raw_provider != provider and isinstance(providers.get(raw_provider), dict):
        cfg.update(providers.get(raw_provider) or {})
    if provider == "openai_compat" and raw_provider not in ("openai_compat", "domestic", "cn_all", "cn_vision"):
        try:
            from app import asr_client
            preset = (asr_client.DOMESTIC_PRESETS or {}).get(raw_provider) or {}
            for k in ("base_url", "fast_model", "deep_model", "vision_model"):
                if not cfg.get(k) and preset.get(k):
                    cfg[k] = preset[k]
        except Exception:
            pass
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
    raise BrainError("暂不支持该引擎配置，请在设置「灵魂卡 · 器官装配台」里重新选择一张灵魂卡")

