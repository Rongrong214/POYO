# -*- coding: utf-8 -*-
"""独立语音转写（ASR）与可选自定义语音合成（TTS）标准库客户端。
零额外依赖（纯 urllib + multipart/form-data），支持：
1. 硅基流动 SiliconFlow 免费语音转写（FunAudioLLM/SenseVoiceSmall，一 Key 全通）
2. OpenAI / Groq / 任意 OpenAI 兼容 /v1/audio/transcriptions 接口
3. 可选自定义 OpenAI 兼容 /v1/audio/speech TTS 接口（失败自动无缝回退免费 Edge-TTS / 本地 SAPI5）
所有 API Key 均只从系统用户环境变量读取，绝不落盘、绝不进日志。"""
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from app.brain.base import get_api_key


DOMESTIC_PRESETS = {
    "siliconflow": {
        "label": "硅基流动（国内一 Key 全通 · 推荐）",
        "provider": "openai_compat",
        "base_url": "https://api.siliconflow.cn/v1",
        "fast_model": "deepseek-ai/DeepSeek-V3",
        "deep_model": "deepseek-ai/DeepSeek-R1",
        "vision_model": "Qwen/Qwen2.5-VL-72B-Instruct",
        "asr_mode": "auto",
        "asr_base_url": "https://api.siliconflow.cn/v1",
        "asr_model": "FunAudioLLM/SenseVoiceSmall",
        "billing_url": "https://cloud.siliconflow.cn/account/ak",
    },
    "dashscope": {
        "label": "阿里云百炼（国内直连）",
        "provider": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "fast_model": "qwen-plus",
        "deep_model": "qwen-max",
        "vision_model": "qwen-vl-plus",
        "asr_mode": "off",
        "asr_base_url": "",
        "asr_model": "",
        "billing_url": "https://bailian.console.aliyun.com/",
    },
    "deepseek": {
        "label": "DeepSeek 官方（纯文本）",
        "provider": "deepseek",
        "base_url": "https://api.deepseek.com",
        "fast_model": "deepseek-chat",
        "deep_model": "deepseek-reasoner",
        "vision_model": "",
        "asr_mode": "off",
        "asr_base_url": "",
        "asr_model": "",
        "billing_url": "https://platform.deepseek.com/usage",
    },
    "zhipu": {
        "label": "智谱清言（GLM-4V）",
        "provider": "openai_compat",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "fast_model": "glm-4-flash",
        "deep_model": "glm-4-plus",
        "vision_model": "glm-4v-flash",
        "asr_mode": "off",
        "asr_base_url": "",
        "asr_model": "",
        "billing_url": "https://open.bigmodel.cn/usercenter/apikeys",
    },
    "doubao": {
        "label": "豆包视觉（火山方舟）",
        "provider": "openai_compat",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "fast_model": "doubao-1-5-vision-pro-32k-250115",
        "deep_model": "doubao-1-5-pro-32k-250115",
        "vision_model": "doubao-1-5-vision-pro-32k-250115",
        "asr_mode": "off",
        "asr_base_url": "",
        "asr_model": "",
        "billing_url": "https://console.volcengine.com/ark",
    },
    "kimi": {
        "label": "Kimi 视觉（月之暗面）",
        "provider": "openai_compat",
        "base_url": "https://api.moonshot.cn/v1",
        "fast_model": "moonshot-v1-8k-vision-preview",
        "deep_model": "moonshot-v1-32k-vision-preview",
        "vision_model": "moonshot-v1-8k-vision-preview",
        "asr_mode": "off",
        "asr_base_url": "",
        "asr_model": "",
        "billing_url": "https://platform.moonshot.cn/console/api-keys",
    },
    "openrouter": {
        "label": "OpenRouter",
        "provider": "openai_compat",
        "base_url": "https://openrouter.ai/api/v1",
        "fast_model": "google/gemini-2.5-flash",
        "deep_model": "openai/gpt-4o",
        "vision_model": "google/gemini-2.5-flash",
        "asr_mode": "off",
        "asr_base_url": "",
        "asr_model": "",
        "billing_url": "https://openrouter.ai/credits",
    },
    "openai": {
        "label": "OpenAI / 自定义中转",
        "provider": "openai_compat",
        "base_url": "https://api.openai.com",
        "fast_model": "gpt-4o-mini",
        "deep_model": "gpt-4o",
        "vision_model": "gpt-4o-mini",
        "asr_mode": "auto",
        "asr_base_url": "https://api.openai.com/v1",
        "asr_model": "whisper-1",
        "billing_url": "https://platform.openai.com/usage",
    },
}


def _same_host(url_a, url_b):
    try:
        ha = (urllib.parse.urlparse(str(url_a or "").strip()).netloc or "").lower()
        hb = (urllib.parse.urlparse(str(url_b or "").strip()).netloc or "").lower()
        return bool(ha and hb and ha == hb)
    except Exception:
        return False


def resolve_asr_config(asr_cfg, main_base_url="", main_key="", main_provider=""):
    """解析最终生效的 ASR 端点、模型与密钥。无可用配置时返回 None。"""
    cfg = asr_cfg if isinstance(asr_cfg, dict) else {}
    mode = str(cfg.get("mode") or "auto").strip().lower()
    if mode == "off":
        return None
    if mode == "local":
        try:
            from app import local_asr
            if cfg.get("local_unload_min") is not None:
                local_asr.ENGINE.set_idle_unload_min(cfg.get("local_unload_min"))
            if local_asr.is_installed():
                return {"provider": "local_sherpa", "base_url": "local://sherpa-onnx", "model": "SenseVoiceSmall (int8)", "api_key": ""}
        except Exception:
            pass
        return None
    base = str(cfg.get("base_url") or "").strip().rstrip("/")
    model = str(cfg.get("model") or "").strip()
    env_name = str(cfg.get("api_key_env") or "POYO_ASR_API_KEY").strip()
    key = str(cfg.get("_api_key_override") or "").strip() or (get_api_key(env_name) if env_name else "")

    if mode == "custom":
        if not base or not model:
            return None
        eff_key = key or (main_key if _same_host(base, main_base_url) else "")
        if not eff_key and not ("127.0.0.1" in base or "localhost" in base):
            return None
        return {"base_url": base, "model": model, "api_key": eff_key}

    # auto 模式：优先使用用户显式填的独立 ASR 配置（严禁跨站透传主脑密钥）；其次对硅基流动自动启用免费 SenseVoiceSmall
    if base and model:
        eff_key = key or (main_key if _same_host(base, main_base_url) else "")
        if eff_key or ("127.0.0.1" in base or "localhost" in base):
            return {"base_url": base, "model": model, "api_key": eff_key}
    low_main = str(main_base_url or "").lower()
    if "siliconflow.cn" in low_main and main_key:
        return {
            "base_url": "https://api.siliconflow.cn/v1",
            "model": "FunAudioLLM/SenseVoiceSmall",
            "api_key": main_key,
        }
    if "api.openai.com" in low_main and main_key:
        return {
            "base_url": "https://api.openai.com/v1",
            "model": "whisper-1",
            "api_key": main_key,
        }
    return None


def _transcriptions_url(base_url):
    b = str(base_url or "").strip().rstrip("/")
    if b.endswith("/audio/transcriptions"):
        return b
    if re.search(r"/v\d+$", b):
        return b + "/audio/transcriptions"
    return b + "/v1/audio/transcriptions"


def _build_multipart(fields, file_field, filename, file_bytes, content_type="audio/wav"):
    boundary = "----PoyoBoundary" + uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        if v is None or v == "":
            continue
        parts.append(
            ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, v)).encode("utf-8")
        )
    parts.append(
        ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
         % (boundary, file_field, filename, content_type)).encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(parts), "multipart/form-data; boundary=" + boundary


def transcribe_wav(audio_wav, asr_resolved, language="zh", timeout=22):
    """调用本地 sherpa-onnx（mode=local）或 OpenAI 兼容 /audio/transcriptions 接口把 WAV 音频转写为纯文字。"""
    if not audio_wav or not isinstance(asr_resolved, dict):
        return None
    if asr_resolved.get("provider") == "local_sherpa":
        from app import local_asr
        return local_asr.transcribe_wav(audio_wav)
    if not str(asr_resolved.get("base_url") or "").strip():
        return None
    url = _transcriptions_url(asr_resolved.get("base_url"))
    model = str(asr_resolved.get("model") or "whisper-1").strip()
    key = str(asr_resolved.get("api_key") or "").strip()
    fields = {"model": model}
    if language:
        fields["language"] = language
    body, ctype = _build_multipart(fields, "file", "voice.wav", audio_wav, "audio/wav")
    headers = {"Content-Type": ctype}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()
    if not raw:
        return ""
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return str(data.get("text") or "").strip()
    except Exception:
        pass
    return raw.strip()


def synth_custom_tts_mp3(text, tts_cfg, out_path, timeout=18):
    """调用可选 OpenAI 兼容 /v1/audio/speech 接口合成 MP3；未启用或失败返回 False 以便无缝回退 Edge-TTS。"""
    if not text or not isinstance(tts_cfg, dict):
        return False
    if str(tts_cfg.get("mode") or "edge").strip().lower() != "custom":
        return False
    base = str(tts_cfg.get("base_url") or "").strip().rstrip("/")
    model = str(tts_cfg.get("model") or "tts-1").strip()
    voice = str(tts_cfg.get("voice") or "alloy").strip()
    env_name = str(tts_cfg.get("api_key_env") or "POYO_TTS_API_KEY").strip()
    key = get_api_key(env_name) if env_name else ""
    if not base:
        return False
    url = base if base.endswith("/audio/speech") else (
        (base + "/audio/speech") if re.search(r"/v\d+$", base) else (base + "/v1/audio/speech")
    )
    payload = json.dumps({
        "model": model,
        "input": text,
        "voice": voice,
        "response_format": "mp3",
    }, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    try:
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read()
        if not data or len(data) < 256:
            return False
        abs_out = os.path.abspath(out_path)
        parent = os.path.dirname(abs_out)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(abs_out, "wb") as f:
            f.write(data)
        return os.path.isfile(abs_out) and os.path.getsize(abs_out) > 256
    except Exception:
        return False
