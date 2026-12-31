# -*- coding: utf-8 -*-
"""OpenAI 兼容大脑适配器（支持 DeepSeek / OpenAI 兼容接口 / 本地 Ollama）。
纯标准库 urllib 实现，零额外依赖；支持多模态看图（若所选模型支持）、流式回答、
拉取可选模型列表与查询实时余额（DeepSeek / OpenRouter / 本地免费）。"""
import base64
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from app import usage_store
from app import asr_client
from .base import BrainProvider, BrainError, get_api_key
from .gemini import (
    COMPOSE_SYSTEM,
    LOCATE_SYSTEM,
    OCR_SYSTEM,
    PLAN_SYSTEM,
    POLISH_SYSTEM,
    REMINDER_SYSTEM,
    ROUTE_SYSTEM,
    SEE_SYSTEM,
    TIDY_SYSTEM,
    WATCH_SYSTEM,
)


TEXT_ONLY_SYSTEM = (
    "你是桌面伙伴 POYO。当前运行在纯文本大模型上（不接收屏幕截图）。硬规则："
    "1) 先给结论，简洁自然、讲人话，不用 Markdown 符号（不用 ** 或 #）；"
    "2) 不复述用户的问题，不说「好的」「让我看看」之类客套开场白；"
    "3) 若用户让你帮写发言、回复或文案正文，只输出可直接发送的纯净正文；"
    "4) 绝不假装看到了用户的屏幕画面——如果问题明显必须看屏幕内容才能回答，请直接诚实告知需要切换支持视觉的多模态引擎。"
)


def _looks_like_vision_model(model_name):
    low = str(model_name or "").strip().lower()
    if not low:
        return False
    # 明确排除纯文本常见变体（避免误判）
    if low in ("deepseek-chat", "deepseek-reasoner", "qwen-plus", "qwen-max", "qwen-turbo",
               "glm-4-flash", "glm-4-plus", "glm-4-air", "kimi-k2", "kimi-k2-0711-preview"):
        return False
    if any(k in low for k in (
        "vl", "vision", "llava", "bakllava", "moondream", "minicpm-v", "minicpm-o",
        "gemma3", "gemma-3", "llama3.2-vision", "llama-4", "llama4", "pixtral",
        "mistral-small-3.1", "internvl", "cogvlm", "smolvlm", "granite3.2-vision", "janus",
        "gpt-4o", "gpt-4.1", "gpt-4.5", "gpt-5", "gpt-4-turbo", "o4-mini",
        "claude-3", "claude-4", "claude-sonnet-4", "claude-opus-4", "claude-haiku-4",
        "gemini", "grok-2-vision", "grok-4",
        "glm-4v", "glm-4.1v", "glm-4.5v", "glm-4.6v", "glm-4-vision", "glm-4.5-vision",
        "doubao-1-5-vision", "doubao-1.5-vision", "doubao-vision", "doubao-seed",
        "qwen-vl", "qwen2-vl", "qwen2.5-vl", "qwen2.5vl", "qwen3-vl", "qwen3vl",
        "qwen-omni", "qwen2.5-omni", "qvq", "omni",
        "kimi-k2.5", "kimi-latest", "kimi-vl",
        "deepseek-vl", "step-1v", "step-1o", "yi-vision", "hunyuan-vision", "minimax-vl",
    )):
        return True
    # 兼容 OpenAI o3（非 mini 文本特例外，o3 支持视觉）
    if re.search(r"(?:^|[/:_-])o3(?:$|[._-])", low):
        return True
    return False


def _looks_like_audio_model(model_name):
    """识别支持标准 OpenAI /chat/completions 原生 input_audio 直传的多模态音频模型（兼容 GPT 各代 audio 与 Qwen-Omni 等）。"""
    low = str(model_name or "").strip().lower()
    if not low:
        return False
    if any(k in low for k in ("qwen-omni", "qwen2.5-omni", "qwen3-omni", "omni", "minicpm-o", "step-1o")):
        return True
    return bool(re.search(r"(?:^|[/:_-])(?:gpt-[\w.-]*audio|audio-preview)", low))


class OpenAICompatProvider(BrainProvider):
    capabilities = {"audio_in": False, "vision": True, "text": True}

    def __init__(self, cfg, provider_name="openai_compat"):
        super().__init__(cfg)
        from . import normalize_provider_id, friendly_provider_label
        self.name = normalize_provider_id(provider_name or "openai_compat")
        defaults = {
            "deepseek": ("https://api.deepseek.com", "deepseek-chat", "deepseek-reasoner", "DEEPSEEK_API_KEY"),
            "openai_compat": ("https://api.openai.com", "gpt-4o-mini", "gpt-4o", "OPENAI_API_KEY"),
            "local": ("http://127.0.0.1:11434", "qwen2.5:7b", "qwen2.5:14b", ""),
        }
        def_base, def_fast, def_deep, def_env = defaults.get(
            self.name, ("https://api.openai.com", "gpt-4o-mini", "gpt-4o", "OPENAI_API_KEY"))
        self.mode = str(self.cfg.get("mode") or "auto").strip().lower()
        if self.mode not in ("fast", "deep", "auto"):
            self.mode = "auto"
        self.base = (self.cfg.get("base_url") or def_base).rstrip("/")
        self.fast_model = (self.cfg.get("fast_model") or self.cfg.get("model") or def_fast).strip()
        self.deep_model = (self.cfg.get("deep_model") or def_deep).strip()
        self.vision_model = str(self.cfg.get("vision_model") or "").strip()
        self.model = self.deep_model if self.mode == "deep" else self.fast_model
        self.display_label = friendly_provider_label(
            provider=self.name,
            base_url=self.base,
            fast_model=self.fast_model,
            deep_model=self.deep_model,
            vision_model=self.vision_model,
            lang="zh",
        )
        self.api_key_env = self.cfg.get("api_key_env")
        if self.api_key_env is None:
            self.api_key_env = def_env
        override_key = str(self.cfg.get("_api_key_override") or "").strip()
        self.key = override_key or (get_api_key(self.api_key_env) if self.api_key_env else "")
        if self.name != "local" and not self.key:
            raise BrainError("还没有配置「%s」的 API 密钥，请在设置「灵魂卡 · 器官装配台」里填一次即可" % self.display_label)
        # 按实际供应商、独立视觉模型、原生多模态音频模型与独立 ASR 配置如实声明能力
        self._asr_resolved = asr_client.resolve_asr_config(
            self.cfg.get("asr"), main_base_url=self.base, main_key=self.key, main_provider=self.name
        )
        self._native_audio = _looks_like_audio_model(self.fast_model) or _looks_like_audio_model(self.deep_model)
        self.last_stream_stats = {}
        if self.vision_model:
            has_vision = True
        elif self.name == "deepseek":
            has_vision = _looks_like_vision_model(self.fast_model) or _looks_like_vision_model(self.deep_model)
        else:
            has_vision = _looks_like_vision_model(self.fast_model) or _looks_like_vision_model(self.deep_model)
        self.capabilities = {
            "audio_in": bool(self._asr_resolved or self._native_audio),
            "vision": has_vision,
            "text": True,
        }

    def _urlopen(self, req, timeout=90):
        """对本机地址（127.0.0.1 / localhost）显式绕过 HTTP_PROXY，防止本地 Ollama 遭代理劫持报 502。"""
        url = req.full_url if hasattr(req, "full_url") else str(req)
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1"):
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            return opener.open(req, timeout=timeout)
        return urllib.request.urlopen(req, timeout=timeout)

    def _pick_model(self, tier="fast", vision=False):
        if vision:
            if self.vision_model:
                return self.vision_model
            fast_ok = _looks_like_vision_model(self.fast_model)
            deep_ok = _looks_like_vision_model(self.deep_model)
            if (tier == "deep" or self.mode == "deep") and deep_ok:
                return self.deep_model
            if fast_ok:
                return self.fast_model
            if deep_ok:
                return self.deep_model
        if self.mode == "fast":
            return self.fast_model
        if self.mode == "deep":
            return self.deep_model
        return self.deep_model if tier == "deep" else self.fast_model

    def _chat_url(self):
        if re.search(r"/v\d+$", self.base):
            return self.base + "/chat/completions"
        return self.base + "/v1/chat/completions"

    def _models_url(self):
        if self.name == "local":
            return self.base + "/api/tags"
        if re.search(r"/v\d+$", self.base):
            return self.base + "/models"
        return self.base + "/v1/models"

    def _headers(self):
        h = {"Content-Type": "application/json"}
        if self.key:
            h["Authorization"] = "Bearer " + self.key
        return h

    def _call(self, user_content, system, timeout=90, max_tokens=1024, temperature=0.2, tier="fast", vision=False):
        use_model = self._pick_model(tier, vision=vision)
        try:
            return self._call_with_model(use_model, user_content, system, timeout, max_tokens, temperature)
        except BrainError as e:
            if (not vision) and use_model != self.fast_model and any(
                    code in str(e) for code in ("HTTP 404", "HTTP 400", "HTTP 429")):
                return self._call_with_model(self.fast_model, user_content, system, timeout, max_tokens, temperature)
            raise

    def _pick_audio_model(self):
        if _looks_like_audio_model(self.fast_model):
            return self.fast_model
        if _looks_like_audio_model(self.deep_model):
            return self.deep_model
        return self.fast_model

    def _audio_part(self, audio_wav):
        b64 = base64.b64encode(audio_wav).decode("ascii")
        return {"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}}

    def transcribe(self, audio_wav=None, memory=""):
        """支持两路听觉：① 原生多模态音频模型（Omni / GPT-4o-audio）直接 input_audio 单跳直传；
        ② 独立 ASR（硅基流动免费 SenseVoiceSmall / Whisper 等）转文字。"""
        if not audio_wav:
            return None
        if self._native_audio:
            try:
                prompt = "请逐字准确听写这段中文/英文语音，只输出用户说的话本身，不要加引号、解释或标点修饰。"
                if memory:
                    prompt = "常用专有名词参考（防听错，不要复述）：\n%s\n\n%s" % (memory[:600], prompt)
                content = [self._audio_part(audio_wav), {"type": "text", "text": prompt}]
                out = self._call_with_model(
                    self._pick_audio_model(), content,
                    "你是精准语音听写器，只输出听到的原话。", 25, 256, 0.0
                )
                if out and out.strip():
                    return out.strip()
            except Exception:
                pass
        if not self._asr_resolved:
            return None
        try:
            return asr_client.transcribe_wav(audio_wav, self._asr_resolved)
        except Exception:
            return None

    def transcribe_route_answer(self, audio_wav=None, image_png=None, has_selection=False,
                                now_str="", memory="", context="", on_answer_delta=None,
                                game_companion_vad=False, wakeword_only=False):
        """原生音频多模态模型（Qwen-Omni / GPT-4o-audio 等）单跳直通：一次请求听声＋看屏＋直答，
        完全跳过云端 ASR 往返；非原生音频模型直接返回 None 交由串行 ASR + 流式 LLM 链执行。"""
        if not self._native_audio or not audio_wav:
            return None
        parts = [self._audio_part(audio_wav)]
        if image_png and self.capabilities.get("vision"):
            parts.append(self._image_part(image_png))
        ctx_hint = []
        if memory:
            ctx_hint.append("背景记忆卡（供理解，不要复述）：\n" + str(memory))
        if context:
            ctx_hint.append(str(context))
        if game_companion_vad and wakeword_only:
            ctx_hint.append("当前为游戏陪玩免热键模式：若音频里只是游戏音效/背景噪音或未呼唤「啵啵/POYO」，请返回 {\"route\":\"ignore\",\"text\":\"\",\"answer\":\"\"}。")
        instr = (
            ("当前时间：%s\n" % now_str if now_str else "")
            + ("\n\n".join(ctx_hint) + "\n\n" if ctx_hint else "")
            + "请听音频并结合屏幕内容，只输出严格 JSON（不要代码块）："
              "{\"text\":\"用户原话\",\"route\":\"screen_explain|computer_use|dictate|polish|ocr|reminder|ignore\","
              "\"arg\":\"\",\"answer\":\"若 route 为 screen_explain 请直接给出简短自然回答，不用 Markdown 符号\"}"
        )
        parts.append({"type": "text", "text": instr})
        try:
            raw_out = self._call_with_model(
                self._pick_audio_model(), parts,
                "你是多模态桌面语音助手 POYO，先听清用户原话再判断意图并回答。", 45, 768, 0.2
            )
            data = json.loads(raw_out[raw_out.index("{"):raw_out.rindex("}") + 1])
            route = str(data.get("route") or "screen_explain").strip()
            ans = str(data.get("answer") or "").strip()
            if route == "screen_explain" and ans and callable(on_answer_delta):
                try:
                    on_answer_delta(ans)
                except Exception:
                    pass
            return {
                "text": str(data.get("text") or "").strip(),
                "route": route,
                "arg": str(data.get("arg") or "").strip(),
                "answer": ans,
            }
        except Exception:
            return None

    def _call_stream(self, user_content, system, timeout=90, max_tokens=1024, temperature=0.2,
                     tier="fast", vision=False, on_delta=None):
        """标准 OpenAI 兼容 SSE 真流式调用：每吐出增量即回调 on_delta(full_text)，
        配合 audio_io.StreamSpeaker 实现「首句抢跑播报 TTS」，大幅降低国产模型语音首字延迟；
        若中转站不支持 SSE，零报错自动回退普通整段调用。"""
        use_model = self._pick_model(tier, vision=vision)
        body = {
            "model": use_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
        }
        payload = json.dumps(body).encode("utf-8")
        headers = self._headers()
        headers["Accept"] = "text/event-stream"
        req = urllib.request.Request(self._chat_url(), data=payload, headers=headers, method="POST")
        t0 = time.time()
        acc = []
        chunks = 0
        t_first_ms = None
        usage_obj = {}
        try:
            with self._urlopen(req, timeout=timeout) as resp:
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if "application/json" in ctype and "event-stream" not in ctype:
                    # 某些中转站忽略 stream=True 直接回整段 JSON
                    data = json.loads(resp.read().decode("utf-8", errors="replace"))
                    out = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                    out = out.strip()
                    if out and callable(on_delta):
                        try:
                            on_delta(out)
                        except Exception:
                            pass
                    usage_obj = data.get("usage") or {}
                    chunks = 1 if out else 0
                    t_first_ms = int((time.time() - t0) * 1000)
                else:
                    for raw_line in resp:
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or line.startswith(":"):
                            continue
                        if line.startswith("data:"):
                            chunk_str = line[5:].strip()
                            if chunk_str == "[DONE]":
                                break
                            try:
                                obj = json.loads(chunk_str)
                            except Exception:
                                continue
                            if isinstance(obj.get("usage"), dict):
                                usage_obj = obj["usage"]
                            ch0 = (obj.get("choices") or [{}])[0]
                            delta = (ch0.get("delta") or {}).get("content")
                            if delta is None and isinstance(ch0.get("message"), dict):
                                delta = ch0["message"].get("content")
                            if delta:
                                acc.append(delta)
                                chunks += 1
                                if t_first_ms is None:
                                    t_first_ms = int((time.time() - t0) * 1000)
                                if callable(on_delta):
                                    try:
                                        on_delta("".join(acc))
                                    except Exception:
                                        pass
                    out = "".join(acc).strip()
        except Exception as e:
            if acc:
                out = "".join(acc).strip()
            else:
                # 握手阶段不支持流式时平滑回退整段调用
                out = self._call(user_content, system, timeout=timeout, max_tokens=max_tokens,
                                 temperature=temperature, tier=tier, vision=vision)
                if out and callable(on_delta):
                    try:
                        on_delta(out)
                    except Exception:
                        pass
                t_first_ms = int((time.time() - t0) * 1000)
                chunks = 1 if out else 0
                self.last_stream_stats = {"chunks": chunks, "t_first_ms": t_first_ms, "fallback": str(e)[:60]}
                return out

        ms = int((time.time() - t0) * 1000)
        self.last_stream_stats = {"chunks": chunks, "t_first_ms": t_first_ms}
        pt = int(usage_obj.get("prompt_tokens") or 0)
        ot = int(usage_obj.get("completion_tokens") or 0)
        tt = int(usage_obj.get("total_tokens") or (pt + ot))
        if tt == 0 and out:
            ot = len(out)
            tt = ot
        usage_store.record_usage(
            self.name, use_model,
            prompt_tokens=pt, output_tokens=ot, total_tokens=tt, latency_ms=ms,
        )
        if not out:
            raise BrainError("%s 返回空正文" % self.display_label)
        return out

    def _call_with_model(self, use_model, user_content, system, timeout, max_tokens, temperature):
        body = {
            "model": use_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        payload = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self._chat_url(), data=payload,
                                     headers=self._headers(), method="POST")
        t0 = time.time()
        try:
            with self._urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise BrainError("%s 接口返回 HTTP %s" % (self.display_label, e.code))
        except Exception as e:
            raise BrainError("%s 调用失败: %r" % (self.display_label, e))
        ms = int((time.time() - t0) * 1000)
        try:
            out = (data["choices"][0]["message"]["content"] or "").strip()
        except Exception:
            raise BrainError("%s 返回结构异常" % self.display_label)
        u = data.get("usage") or {}
        pt = int(u.get("prompt_tokens") or 0)
        ot = int(u.get("completion_tokens") or 0)
        tt = int(u.get("total_tokens") or (pt + ot))
        if tt == 0 and out:
            ot = len(out)
            tt = ot
        usage_store.record_usage(
            self.name, use_model,
            prompt_tokens=pt, output_tokens=ot, total_tokens=tt, latency_ms=ms,
        )
        if not out:
            raise BrainError("%s 返回空正文" % self.display_label)
        return out

    def _image_part(self, image_bytes):
        mime = "image/jpeg" if image_bytes[:2] == b"\xff\xd8" else "image/png"
        b64 = base64.b64encode(image_bytes).decode("ascii")
        return {"type": "image_url", "image_url": {"url": "data:%s;base64,%s" % (mime, b64)}}

    def tidy_text(self, audio_wav=None, raw_text=None, memory=""):
        if not raw_text and audio_wav and self._asr_resolved:
            raw_text = self.transcribe(audio_wav=audio_wav, memory=memory)
        if not raw_text:
            raise BrainError("当前引擎「%s」未启用语音听写，可在设置「灵魂卡 · 器官装配台 → 耳朵 · 听声唤醒」1 秒补配免费 SenseVoice，或切到「国内全能合集 / 海外旗舰全能」" % self.display_label)
        txt = raw_text
        if memory:
            txt = "背景记忆卡（不要复述）：\n%s\n\n请把下面这段草稿整理成正文：\n%s" % (memory, raw_text)
        return self._call(txt, TIDY_SYSTEM, max_tokens=2048)

    def selection_magic(self, action="explain", text="", memory="", on_delta=None):
        """划词轻魔法（解释/翻译/润色/改写）：所有 OpenAI 兼容、国产接口、DeepSeek 与本地 Ollama 全支持真流式。"""
        act_prompts = {
            "explain": "请用最通俗简短的大白话直接解释这段文字的意思（1~4 句话，不废话、不用 Markdown 符号）：",
            "translate": "请把下面内容精准自然地翻译成中文（如果本身是中文则翻译成自然地道的英文；只给译文本身，不用 Markdown 符号）：",
            "polish": "请帮我把下面文字润色得更自然流畅、表达更得体（只给润色后的正文，不加解释与引号）：",
            "summarize": "请用 2~3 句简短要点提炼这段文字的核心结论（不用 Markdown 符号）：",
        }
        prompt = act_prompts.get(str(action or "explain").lower(), act_prompts["explain"])
        user_txt = (
            ("背景记忆卡（不要复述）：\n%s\n\n" % memory if memory else "")
            + prompt + "\n\n" + str(text or "").strip()
        )
        return self._call_stream(user_txt, TEXT_ONLY_SYSTEM, max_tokens=1024, on_delta=on_delta)

    def see_and_answer_stream(self, image_png=None, question="", memory="", context="", on_delta=None):
        """真流式看屏问答：边收 SSE 增量边推气泡＋首句抢跑播报 TTS，让国内兼容 API 也能秒出声。"""
        prefix = []
        if memory:
            prefix.append("背景记忆卡：\n" + memory)
        if context:
            prefix.append(context)
        can_see = bool(self.capabilities.get("vision"))
        q_txt = ("\n\n".join(prefix) + "\n\n" if prefix else "") + (
            question or ("屏幕上现在是什么内容？简短说明。" if can_see else "你好，有什么可以帮我？")
        )
        if image_png and can_see:
            content = [self._image_part(image_png), {"type": "text", "text": q_txt}]
            try:
                return self._call_stream(content, SEE_SYSTEM, max_tokens=512, vision=True, on_delta=on_delta)
            except BrainError:
                return self._call_stream(q_txt, TEXT_ONLY_SYSTEM, max_tokens=512, on_delta=on_delta)
        return self._call_stream(q_txt, TEXT_ONLY_SYSTEM, max_tokens=512, on_delta=on_delta)

    def see_and_answer(self, image_png=None, question="", memory="", context=""):
        prefix = []
        if memory:
            prefix.append("背景记忆卡：\n" + memory)
        if context:
            prefix.append(context)
        can_see = bool(self.capabilities.get("vision"))
        q_txt = ("\n\n".join(prefix) + "\n\n" if prefix else "") + (
            question or ("屏幕上现在是什么内容？简短说明。" if can_see else "你好，有什么可以帮我？")
        )
        if image_png and can_see:
            content = [self._image_part(image_png), {"type": "text", "text": q_txt}]
            try:
                return self._call(content, SEE_SYSTEM, max_tokens=512, vision=True)
            except BrainError:
                # 若所选纯文本模型拒绝 image_url，自动降级为纯文字回答
                return self._call(q_txt, TEXT_ONLY_SYSTEM, max_tokens=512)
        return self._call(q_txt, TEXT_ONLY_SYSTEM, max_tokens=512)

    def ask_file_stream(self, file_info=None, question="", memory="", context="", on_delta=None):
        """拖拽文件直问：所有引擎均支持 Word/Excel/PDF 文本/代码文件总结；视觉引擎额外支持图片。"""
        if not file_info or not file_info.get("ok"):
            raise BrainError("没有可读的文件内容")
        kind = file_info.get("kind")
        fname = file_info.get("name", "")
        q = question or "请用大白话帮我总结这份文件的重点。"
        sys_p = (
            "你是用户的桌面伙伴 POYO。用户刚把一个文件拖给你看，请直接抓住核心回答问题。\n"
            "要求：讲人话、分点清晰、简洁利落（控制在 6–10 行以内，别长篇大论）、不要用 Markdown 符号（不用 ** 或 #）。"
        )
        prefix = []
        if memory:
            prefix.append("背景记忆卡（供理解，不要复述）：\n" + memory)
        if context:
            prefix.append(context)
        hdr = ("\n\n".join(prefix) + "\n\n") if prefix else ""

        if kind == "image" and file_info.get("data_bytes"):
            if not self.capabilities.get("vision"):
                ans = "「%s」当前模型（%s）暂不支持直接看图片哦～可在设置「灵魂卡 · 器官装配台」点「眼睛 · 看屏涂鸦」填入视觉模型，或切到「国内全能合集（硅基流动）」「国产大厂看屏」「海外旗舰全能」即可看图讲解！" % (self.display_label, self.model or self.fast_model)
                if on_delta:
                    try:
                        on_delta(ans)
                    except Exception:
                        pass
                return ans
            content = [
                self._image_part(file_info["data_bytes"]),
                {"type": "text", "text": "%s文件名：%s\n用户的问题：%s" % (hdr, fname, q)},
            ]
            return self._call_stream(content, sys_p, timeout=45, max_tokens=900, tier="fast", vision=True, on_delta=on_delta)
        elif kind == "pdf" and not (file_info.get("text") or "").strip():
            ans = "这份 PDF 似乎是纯图片扫描件，「%s」当前暂不支持直接读原生 PDF 图像；切到设置「海外旗舰全能 · Google Gemini」即可直接看懂扫描 PDF 哦～" % self.display_label
        else:
            body_txt = (file_info.get("text") or "")[:36000]
            if not body_txt.strip():
                raise BrainError("文件里没有提取到可读文字")
            prompt = "%s文件名：%s\n文件内容：\n%s\n\n用户的问题：%s" % (hdr, fname, body_txt, q)
            return self._call_stream(prompt, sys_p, timeout=45, max_tokens=900, tier="fast", on_delta=on_delta)
        if on_delta and ans:
            try:
                on_delta(ans)
            except Exception:
                pass
        return ans

    def polish_text(self, instruction="", original="", memory=""):
        txt = "修改要求：%s\n\n原文：\n%s" % (instruction or "润色一下", original or "")
        if memory:
            txt = "背景记忆卡（不要复述）：\n%s\n\n%s" % (memory, txt)
        return self._call(txt, POLISH_SYSTEM, max_tokens=2048, tier="deep")

    def extract_reminder(self, text="", now_str=""):
        if not text:
            return None
        try:
            out = self._call("当前北京时间：%s\n她的话：%s" % (now_str, text), REMINDER_SYSTEM, max_tokens=256)
            if out.strip() == "null":
                return None
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            if data.get("need_time") and data.get("content"):
                return data
            if data.get("content") and data.get("when_iso"):
                return data
        except Exception:
            pass
        return None

    def locate(self, image_png=None, query="", memory=""):
        if not image_png or not self.capabilities.get("vision"):
            return None
        content = [self._image_part(image_png), {"type": "text", "text": "要找的目标：%s" % (query or "")}]
        try:
            out = self._call(content, LOCATE_SYSTEM, max_tokens=128, vision=True)
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            x, y = int(data["x"]), int(data["y"])
            if x >= 0 and y >= 0:
                return (max(0, min(1000, x)), max(0, min(1000, y)))
        except Exception:
            pass
        return None

    def route_intent(self, text="", has_selection=False, now_str=""):
        hint = "（当前有一段选中的文字）" if has_selection else "（当前没有选中的文字）"
        try:
            out = self._call("现在时间：%s%s\n她的话：%s" % (now_str, hint, text), ROUTE_SYSTEM, max_tokens=256)
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            route = str(data.get("route") or "").strip()
            if route in ("computer_use", "screen_explain", "dictate", "polish", "ocr", "reminder"):
                return {"route": route, "arg": str(data.get("arg") or "")}
        except Exception:
            pass
        return None

    def compose_text(self, raw_text="", memory=""):
        txt = ("背景记忆卡：\n%s\n\n" % memory if memory else "") + "她的口述素材：\n" + (raw_text or "")
        try:
            return self._call(txt, COMPOSE_SYSTEM, timeout=150, max_tokens=3072, tier="deep")
        except Exception:
            return None

    def extract_text(self, image_png=None):
        if not image_png or not self.capabilities.get("vision"):
            return None
        try:
            return self._call([self._image_part(image_png), {"type": "text", "text": "把这张图里的文字原样打出来。"}],
                              OCR_SYSTEM, max_tokens=2048, tier="deep", vision=True)
        except Exception:
            return None

    def plan_action(self, image_png=None, goal="", history=None, memory="", ui_controls="",
                    chat_context="", last_answer=""):
        if not image_png or not self.capabilities.get("vision"):
            return None
        hist = ""
        if history:
            lines = ["%d. %s %s -> %s" % (i, h.get("action"), h.get("arg") or "", h.get("result") or "")
                     for i, h in enumerate(history[-8:], 1)]
            hist = "\n已做过的步骤：\n" + "\n".join(lines)
        extra = ""
        if chat_context:
            extra += "\n" + chat_context
        if (last_answer or "").strip():
            extra += "\n【POYO 刚刚在对话里写好的最新内容】：\n" + last_answer.strip()[:1600]
        if ui_controls:
            extra += "\n当前前台窗口原生 UI 控件：\n" + ui_controls
        txt = "目标：%s%s%s\n决定下一步动作。" % (goal or "", extra, hist)
        try:
            out = self._call([self._image_part(image_png), {"type": "text", "text": txt}],
                             PLAN_SYSTEM, max_tokens=512, tier="fast", vision=True)
            data = json.loads(out[out.index("{"):out.rindex("}") + 1])
            return {
                "action": str(data.get("action") or "").strip(),
                "arg": str(data.get("arg") or ""),
                "x": data.get("x"), "y": data.get("y"),
                "x2": data.get("x2"), "y2": data.get("y2"),
                "enter": bool(data.get("enter", False)),
                "say": str(data.get("say") or ""),
                "risk": "high" if str(data.get("risk")) == "high" else "normal",
            }
        except Exception:
            return None

    def locate_avatars(self, image_png=None, instruction=""):
        if not image_png or not (instruction or "").strip() or not self.capabilities.get("vision"):
            return []
        sys_p = (
            "你是游戏角色头像几何定位器。按用户口述的角色名与位置，输出对应头像的 JSON 数组，不要多余文字："
            "[{\"name\": \"角色名\", \"x\": 0到1000, \"y\": 0到1000, \"r\": 20到90}]；找不到输出 []。"
        )
        try:
            out = self._call(
                [self._image_part(image_png), {"type": "text", "text": "角色名与位置：" + instruction.strip()}],
                sys_p, timeout=20, max_tokens=512, tier="fast", vision=True,
            )
            arr = json.loads(out[out.index("["):out.rindex("]") + 1])
            cleaned = []
            for it in arr if isinstance(arr, list) else []:
                nm = str(it.get("name") or "").strip()
                x = int(round(float(it.get("x", -1))))
                y = int(round(float(it.get("y", -1))))
                r = int(round(float(it.get("r", 34))))
                if nm and 0 <= x <= 1000 and 0 <= y <= 1000:
                    cleaned.append({"name": nm, "x": x, "y": y, "r": max(20, min(95, r))})
            return cleaned
        except Exception:
            return []

    def ask_multi_screen_stream(self, images=None, question="", memory="", context="", on_delta=None):
        """按需智能上翻多屏看上下文（兼容 OpenAI 视觉模型，DeepSeek 纯文本模型自动友好提示）。"""
        imgs = [im for im in (images or []) if im]
        if not imgs:
            return "没有抓到屏幕截图"
        if not self.capabilities.get("vision"):
            return "「%s」当前模型（%s）暂不支持看图翻屏哦～可在设置「灵魂卡 · 器官装配台」点「眼睛 · 看屏涂鸦」填入视觉模型，或切到「国内全能合集（硅基流动）」「国产大厂看屏」「海外旗舰全能」！" % (self.display_label, self.model or self.fast_model)
        content = []
        if memory:
            content.append({"type": "text", "text": "背景记忆卡（不要复述）：\n" + memory})
        if context:
            content.append({"type": "text", "text": context})
        for idx, im in enumerate(imgs, 1):
            content.append({"type": "text", "text": "【第 %d/%d 屏】" % (idx, len(imgs))})
            content.append(self._image_part(im))
        content.append({"type": "text", "text": "用户问题：%s" % (question or "梳理当前话题上下文")})
        sys_p = (
            "你是用户的桌面伙伴 POYO。上面是按从早到晚顺序截取的连续画面。"
            "请先定位当前讨论的话题起点，自动忽略起点之前无关的历史记录，再清晰简洁地回答用户（不用 Markdown 符号）。"
        )
        ans = self._call(content, sys_p, timeout=45, max_tokens=1024, tier="fast", vision=True)
        if on_delta and ans:
            try:
                on_delta(ans)
            except Exception:
                pass
        return ans

    def watch_react(self, image_png=None, recent_notes=None, memory="", chat_context=""):
        if not image_png or not self.capabilities.get("vision"):
            return None
        prompt = "看看最新画面（优先认准屏幕字幕栏真名，没写名字按外貌称呼绝不瞎猜），有新亮点就自然搭一句短话；没啥新变化就只回 SKIP。"
        ctx_blocks = []
        if chat_context:
            ctx_blocks.append("刚刚聊过：\n" + str(chat_context))
        if recent_notes:
            ctx_blocks.append("刚刚陪看说过：\n" + "\n".join("- " + str(x) for x in recent_notes[-5:]))
        if ctx_blocks:
            prompt = "\n\n".join(ctx_blocks) + "\n\n" + prompt
        try:
            out = (self._call([self._image_part(image_png), {"type": "text", "text": prompt}],
                              WATCH_SYSTEM, timeout=12, max_tokens=512, temperature=0.4, vision=True) or "").strip()
            up = out.upper().strip(" .!。！'\"`")
            if not out or up.startswith("SKIP"):
                return None
            if len(out) <= 5 and out[-1] not in "。！？!?~～…」”\"":
                return None
            return out
        except Exception:
            return None

    def list_models(self):
        """拉取当前供应商在线/本地可选模型列表（在线拉通时严格只返回接口真实模型，不乱拼无关预设）。"""
        presets = {
            "deepseek": ["deepseek-chat", "deepseek-reasoner"],
            "openai_compat": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"],
            "local": ["qwen2.5:7b", "llava:latest"],
        }.get(self.name, [])
        found = []
        self.last_models_source = "fallback"
        self.last_models_error = ""
        try:
            req = urllib.request.Request(self._models_url(), headers=self._headers(), method="GET")
            with self._urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if self.name == "local":
                for m in (data.get("models") or []):
                    mid = str(m.get("name") or "").strip()
                    if mid:
                        found.append(mid)
            else:
                for m in (data.get("data") or []):
                    mid = str(m.get("id") or "").strip()
                    if mid:
                        found.append(mid)
            if found:
                self.last_models_source = "live"
        except Exception as e:
            self.last_models_error = str(e)
        out = []
        src = found if found else ([self.model] + presets)
        for m in src:
            if m and m not in out:
                out.append(m)
        return out[:40]

    def check_quota(self):
        """检查连接状态、延迟与剩余额度（DeepSeek/OpenRouter 支持真余额查询）。"""
        t0 = time.time()
        usage = usage_store.get_summary(self.name)
        if self.name == "local":
            try:
                req = urllib.request.Request(self._models_url(), method="GET")
                with self._urlopen(req, timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                n = len(data.get("models") or [])
                return {
                    "ok": True, "connected": True,
                    "latency_ms": int((time.time() - t0) * 1000),
                    "balance_text": "本地 Ollama 免费无限额度（检测到 %d 个本地模型）" % n,
                    "billing_url": "",
                    "usage": usage,
                }
            except Exception:
                return {
                    "ok": False, "connected": False, "latency_ms": None,
                    "balance_text": "未检测到本地 Ollama（请确认 Ollama 正在运行）",
                    "billing_url": "https://ollama.com",
                    "usage": usage,
                }

        if self.name == "deepseek":
            try:
                req = urllib.request.Request(
                    self.base + "/user/balance", headers=self._headers(), method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                infos = data.get("balance_infos") or []
                parts = []
                for bi in infos:
                    cur = bi.get("currency") or "CNY"
                    tot = bi.get("total_balance") or "0"
                    parts.append("%s %s" % (cur, tot))
                bal = "可用余额：" + (" / ".join(parts) if parts else "已连接")
                return {
                    "ok": True, "connected": True,
                    "latency_ms": int((time.time() - t0) * 1000),
                    "balance_text": bal,
                    "billing_url": "https://platform.deepseek.com/usage",
                    "usage": usage,
                }
            except urllib.error.HTTPError as e:
                return {
                    "ok": False, "connected": False, "latency_ms": None,
                    "balance_text": "连接失败（HTTP %s，请检查 API Key 是否有效）" % e.code,
                    "billing_url": "https://platform.deepseek.com/usage",
                    "usage": usage,
                }
            except Exception:
                return {
                    "ok": False, "connected": False, "latency_ms": None,
                    "balance_text": "暂时连不上 DeepSeek，请检查网络或代理",
                    "billing_url": "https://platform.deepseek.com/usage",
                    "usage": usage,
                }

        # OpenAI 兼容 / OpenRouter
        try:
            if "openrouter.ai" in self.base:
                req = urllib.request.Request(
                    "https://openrouter.ai/api/v1/auth/key",
                    headers=self._headers(), method="GET")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    d = (json.loads(resp.read().decode("utf-8")) or {}).get("data") or {}
                used = d.get("usage", 0)
                lim = d.get("limit")
                bal = ("已用 $%.4f" % float(used)) + ((" / 上限 $%.2f" % float(lim)) if lim is not None else "（无固定上限）")
                return {
                    "ok": True, "connected": True,
                    "latency_ms": int((time.time() - t0) * 1000),
                    "balance_text": bal,
                    "billing_url": "https://openrouter.ai/credits",
                    "usage": usage,
                }
            req = urllib.request.Request(self._models_url(), headers=self._headers(), method="GET")
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read(512)
            return {
                "ok": True, "connected": True,
                "latency_ms": int((time.time() - t0) * 1000),
                "balance_text": "API 连接正常（具体余额请以服务商后台为准）",
                "billing_url": "",
                "usage": usage,
            }
        except urllib.error.HTTPError as e:
            return {
                "ok": False, "connected": False, "latency_ms": None,
                "balance_text": "连接失败（HTTP %s，请核对 API Key 与地址）" % e.code,
                "billing_url": "",
                "usage": usage,
            }
        except Exception:
            return {
                "ok": False, "connected": False, "latency_ms": None,
                "balance_text": "暂时连不上接口地址，请检查网络或地址拼写",
                "billing_url": "",
                "usage": usage,
            }
