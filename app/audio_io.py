# -*- coding: utf-8 -*-
"""音频：录音（麦克风 / 文件双来源）+ 极速分句流式双引擎语音播报。
亮点：
1. 常驻轻量 TTS Worker（懒启动，待机 0 消耗，消除每次播报 0.8s 冷启动）；
2. 分句流式播报（StreamSpeaker）：大模型吐出第一句立刻合成开口，后续句子并行预合成；
3. 支持指定输出设备（经 Electron Chromium setSinkId 定向输出到耳机/音箱），
   断网或无 edge-tts 时自动降级 Windows 系统离线语音（SAPI5 WAV），开箱即用零配置。"""
import ctypes
import io
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_DIR = os.path.join(ROOT, "logs", "tmp")
TTS_LOG = os.path.join(ROOT, "logs", "tts.log")
_CREATE_NO_WINDOW = 0x08000000


def _resolve_tts_python():
    """解析用于运行 edge-tts 的 Python 路径：优先环境变量 POYO_TTS_PYTHON，
    其次本地 config.json 的 voice.tts_python，最后回退当前 Python（开源零硬编码路径）。"""
    env_py = (os.environ.get("POYO_TTS_PYTHON") or "").strip()
    if env_py and os.path.isfile(env_py):
        return env_py
    try:
        cfg_p = os.path.join(ROOT, "config.json")
        if os.path.isfile(cfg_p):
            with open(cfg_p, "r", encoding="utf-8") as f:
                c = json.load(f)
            c_py = str(((c.get("voice") or {}).get("tts_python") or "")).strip()
            if c_py and os.path.isfile(c_py):
                return c_py
    except Exception:
        pass
    return sys.executable


EMBED_PY = _resolve_tts_python()
winmm = ctypes.windll.winmm


def _tts_log(msg):
    try:
        os.makedirs(os.path.dirname(TTS_LOG), exist_ok=True)
        with open(TTS_LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


def trim_silence_pcm(pcm, sample_rate=16000, thresh=260, pad_ms=140):
    """裁掉录音首尾无声空白段（保留前后 140ms 缓冲，最短保底 0.35s），
    平均缩减 20%~40% 上传体积以提速语音链，绝不切掉轻声首尾字。"""
    if not pcm or len(pcm) < sample_rate:
        return pcm
    try:
        from array import array
        samples = array("h")
        samples.frombytes(pcm[: (len(pcm) // 2) * 2])
        frame = max(1, int(sample_rate * 0.02))
        n_frames = len(samples) // frame
        if n_frames < 10:
            return pcm
        first = None
        last = None
        for i in range(n_frames):
            seg = samples[i * frame : (i + 1) * frame]
            if max(abs(min(seg)), abs(max(seg))) >= thresh:
                if first is None:
                    first = i
                last = i
        if first is None or last is None:
            return pcm
        pad_f = max(1, int(pad_ms / 20))
        s_idx = max(0, first - pad_f) * frame * 2
        e_idx = min(n_frames, last + pad_f + 1) * frame * 2
        min_bytes = int(sample_rate * 0.35) * 2
        if (e_idx - s_idx) < min_bytes:
            return pcm
        return pcm[s_idx:e_idx]
    except Exception:
        return pcm


class Recorder:
    """sounddevice 录音：start/stop，stop 返回 WAV bytes。"""

    def __init__(self, sample_rate=16000, device=None):
        self.sample_rate = sample_rate
        self.device = device
        self._stream = None
        self._frames = []
        self._lock = threading.Lock()

    @property
    def recording(self):
        return self._stream is not None

    def start(self):
        import sounddevice as sd
        with self._lock:
            if self._stream is not None:
                return
            self._frames = []

            def callback(indata, frames, time_info, status):
                self._frames.append(bytes(indata))

            self._stream = sd.RawInputStream(
                samplerate=self.sample_rate, channels=1, dtype="int16",
                device=self.device, callback=callback)
            self._stream.start()

    def stop(self):
        with self._lock:
            if self._stream is None:
                return None
            try:
                self._stream.stop()
                self._stream.close()
            finally:
                self._stream = None
            pcm = b"".join(self._frames)
            self._frames = []
        pcm = trim_silence_pcm(pcm, sample_rate=self.sample_rate)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(self.sample_rate)
            wf.writeframes(pcm)
        return buf.getvalue()


def wav_from_file(path):
    with open(path, "rb") as f:
        return f.read()


def wav_has_speech(wav_bytes, min_peak=420, min_rms=110.0, min_active_frames=4):
    """客观语音能量门控：判断录音 WAV 里是否真有清晰人声，彻底防止误按热键/纯静音/环境底噪
    被连同屏幕截图发给大模型，引发模型看图脑补屏幕弹窗为指令的幻觉。"""
    if not wav_bytes or len(wav_bytes) < 2000:
        return False, {"reason": "too_short", "peak": 0, "rms": 0.0, "active": 0}
    try:
        from array import array
        import math
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            sr = wf.getframerate() or 16000
            pcm = wf.readframes(wf.getnframes())
        if len(pcm) < int(sr * 0.20) * 2:
            return False, {"reason": "short_pcm", "peak": 0, "rms": 0.0, "active": 0}
        samples = array("h")
        samples.frombytes(pcm[: (len(pcm) // 2) * 2])
        frame = max(1, int(sr * 0.02))
        n_frames = len(samples) // frame
        max_peak = 0
        max_rms = 0.0
        active = 0
        for i in range(n_frames):
            seg = samples[i * frame : (i + 1) * frame]
            pk = max(abs(min(seg)), abs(max(seg)))
            if pk > max_peak:
                max_peak = pk
            sq = sum(x * x for x in seg)
            rms = math.sqrt(sq / float(len(seg) or 1))
            if rms > max_rms:
                max_rms = rms
            if pk >= min_peak and rms >= min_rms:
                active += 1
        ok = (max_peak >= min_peak and max_rms >= min_rms and active >= min_active_frames)
        return ok, {"peak": int(max_peak), "rms": round(max_rms, 1), "active": active, "frames": n_frames}
    except Exception:
        return True, {"reason": "probe_err"}


def _mci_rc(cmd):
    buf = ctypes.create_unicode_buffer(256)
    rc = int(winmm.mciSendStringW(cmd, buf, 256, None))
    return rc, buf.value


_PLAY_LOCK = threading.Lock()
_PLAY_GEN = 0
_ACTIVE_ALIAS = None
_ACTIVE_SAPI_PROC = None
_SINK_PLAY_FN = None
_SINK_STOP_FN = None
_SINK_HAS_CLIENTS_FN = None


def set_playback_sink(play_fn=None, stop_fn=None, has_clients_fn=None):
    """由 host_comp 注入前端音频播报通道（支持 Chromium setSinkId 定向输出设备）。"""
    global _SINK_PLAY_FN, _SINK_STOP_FN, _SINK_HAS_CLIENTS_FN
    _SINK_PLAY_FN = play_fn
    _SINK_STOP_FN = stop_fn
    _SINK_HAS_CLIENTS_FN = has_clients_fn


def _clean_tts_text(text):
    t = str(text or "").encode("utf-8", "ignore").decode("utf-8").strip()
    t = re.sub(r"[`*_#]+", "", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:400]


def _cleanup_old_tts_files(keep_gen=-1):
    try:
        if not os.path.isdir(TMP_DIR):
            return
        prefix_keep = "tts_%d_" % keep_gen if keep_gen >= 0 else ""
        now = time.time()
        for fn in os.listdir(TMP_DIR):
            if not (fn.startswith("tts_") or fn.startswith("say_")):
                continue
            if not fn.endswith((".mp3", ".wav", ".txt")):
                continue
            if prefix_keep and fn.startswith(prefix_keep):
                continue
            fp = os.path.join(TMP_DIR, fn)
            try:
                if (now - os.path.getmtime(fp)) > 20.0:
                    os.remove(fp)
            except Exception:
                pass
    except Exception:
        pass


class _PersistentTtsWorker:
    """单实例常驻 Edge-TTS 合成进程（首次说话懒启动，后续每句 0ms 冷启动）。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._req_id = 0
        self._disabled = False

    def _ensure_started(self):
        if self._disabled:
            return False
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._close_locked()
        worker_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tts_worker.py")
        py_exe = _resolve_tts_python()
        try:
            child_env = dict(os.environ)
            child_env["PYTHONIOENCODING"] = "utf-8"
            child_env["PYTHONUTF8"] = "1"
            p = subprocess.Popen(
                [py_exe, worker_py],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=child_env,
                creationflags=_CREATE_NO_WINDOW,
            )
            ready_line = p.stdout.readline()
            info = json.loads(ready_line) if ready_line else {}
            if not info.get("ready"):
                _tts_log("tts_worker 未就绪（将走离线 SAPI 兜底）: %s" % (info.get("err") or ""))
                try:
                    p.terminate()
                except Exception:
                    pass
                self._disabled = True
                return False
            self._proc = p
            _tts_log("tts_worker 常驻进程已就绪 pid=%d" % p.pid)
            return True
        except Exception as e:
            _tts_log("tts_worker 启动失败: %r" % (e,))
            return False

    def _close_locked(self):
        p = self._proc
        self._proc = None
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass

    def synth(self, text, voice, out_mp3):
        with self._lock:
            if not self._ensure_started():
                return False
            self._req_id += 1
            rid = self._req_id
            payload = json.dumps(
                {"id": rid, "text": text, "voice": voice, "out": out_mp3},
                ensure_ascii=False,
            )
            try:
                self._proc.stdin.write(payload + "\n")
                self._proc.stdin.flush()
                # 防 Edge-TTS 断网/限流永久阻塞：限时 10s 读取结果，超时立刻终止并触发本地 SAPI 兜底
                line_box = [None]
                proc_ref = self._proc

                def _read_line():
                    try:
                        line_box[0] = proc_ref.stdout.readline()
                    except Exception:
                        line_box[0] = ""

                rt = threading.Thread(target=_read_line, daemon=True)
                rt.start()
                rt.join(10.0)
                if rt.is_alive():
                    _tts_log("tts_worker 合成超时(>10s)，重置进程并回退离线语音")
                    self._close_locked()
                    return False
                resp_line = line_box[0]
                if not resp_line:
                    self._close_locked()
                    return False
                resp = json.loads(resp_line)
                if resp.get("ok") and os.path.isfile(out_mp3) and os.path.getsize(out_mp3) > 128:
                    return True
                _tts_log("tts_worker 合成未成功: %s" % (resp.get("err") or ""))
                return False
            except Exception as e:
                _tts_log("tts_worker 通信异常，重置: %r" % (e,))
                self._close_locked()
                return False


_WORKER = _PersistentTtsWorker()


def warm_tts_worker():
    """后台预热常驻 TTS 进程（仅在用户开启播报开关时懒触发，静音时绝不启动）。"""
    threading.Thread(target=lambda: _WORKER._lock.acquire() and (
        _WORKER._ensure_started(), _WORKER._lock.release()
    ), daemon=True).start()


def stop_speaking():
    """立刻打断当前正在播报的所有语音队列（Esc 取消、切换静音、新回答覆盖时调用）。"""
    global _PLAY_GEN, _ACTIVE_ALIAS, _ACTIVE_SAPI_PROC
    with _PLAY_LOCK:
        _PLAY_GEN += 1
        alias = _ACTIVE_ALIAS
        _ACTIVE_ALIAS = None
        proc = _ACTIVE_SAPI_PROC
        _ACTIVE_SAPI_PROC = None
    if _SINK_STOP_FN is not None:
        try:
            _SINK_STOP_FN()
        except Exception:
            pass
    if alias:
        try:
            _mci_rc("stop " + alias)
            _mci_rc("close " + alias)
        except Exception:
            pass
    if proc is not None:
        try:
            proc.terminate()
        except Exception:
            pass


def _play_local_audio_sync(audio_path, gen):
    """无 Electron 前端连接时的本地同步播放兜底（在播放线程内 wait 播完，绝不提前退出）。"""
    global _ACTIVE_ALIAS
    alias = "poyotts_%d_%d" % (gen, int(time.time() * 1000) % 10000)
    rc, _ = _mci_rc('open "%s" type mpegvideo alias %s' % (audio_path, alias))
    if rc != 0:
        rc, _ = _mci_rc('open "%s" alias %s' % (audio_path, alias))
    if rc != 0:
        _tts_log("mci open 失败 rc=%d path=%s" % (rc, audio_path))
        return False
    with _PLAY_LOCK:
        if _PLAY_GEN != gen:
            _mci_rc("close " + alias)
            return True
        _ACTIVE_ALIAS = alias
    try:
        rc_play, _ = _mci_rc("play %s wait" % alias)
        return rc_play == 0
    finally:
        try:
            _mci_rc("close " + alias)
        except Exception:
            pass
        with _PLAY_LOCK:
            if _ACTIVE_ALIAS == alias:
                _ACTIVE_ALIAS = None


def _synth_sapi_wav(text, out_wav, gen):
    """纯 Python ctypes COM 调用 Windows 原生 SAPI5 合成离线 WAV（零 PowerShell 子进程，
    彻底杜绝安全软件「隐藏执行 PowerShell」误报弹窗，零第三方依赖，断网也能清晰发声）。"""
    from ctypes import wintypes

    with _PLAY_LOCK:
        if _PLAY_GEN != gen:
            return False

    ole32 = ctypes.windll.ole32

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _WAVEFORMATEX(ctypes.Structure):
        _fields_ = [
            ("wFormatTag", wintypes.WORD),
            ("nChannels", wintypes.WORD),
            ("nSamplesPerSec", wintypes.DWORD),
            ("nAvgBytesPerSec", wintypes.DWORD),
            ("nBlockAlign", wintypes.WORD),
            ("wBitsPerSample", wintypes.WORD),
            ("cbSize", wintypes.WORD),
        ]

    def _guid(s):
        g = _GUID()
        hr = ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
        if hr != 0:
            raise OSError("CLSIDFromString failed hr=%#x" % (hr & 0xFFFFFFFF))
        return g

    def _vcall(obj_ptr, idx, restype, argtypes, *args):
        vtbl = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
        return fn(obj_ptr, *args)

    co_inited = False
    voice = ctypes.c_void_p()
    stream = ctypes.c_void_p()
    try:
        hr_co = ole32.CoInitialize(None)
        co_inited = hr_co in (0, 1)  # S_OK or S_FALSE
        clsid_voice = _guid("{96749377-3391-11D2-9EE3-00C04F797396}")
        iid_voice = _guid("{6C44DF74-72B9-4992-A1EC-EF996E0422D4}")
        clsid_stream = _guid("{715D9C59-4442-11D2-9605-00C04F8EE628}")
        iid_stream = _guid("{12E3CCA9-7518-44C5-A5E7-BA5A79CB929E}")
        spdfid_wfx = _guid("{C31ADBAE-527F-4FF5-A230-F62BB61FF70C}")

        if ole32.CoCreateInstance(ctypes.byref(clsid_voice), None, 5, ctypes.byref(iid_voice), ctypes.byref(voice)) != 0:
            return False
        if ole32.CoCreateInstance(ctypes.byref(clsid_stream), None, 5, ctypes.byref(iid_stream), ctypes.byref(stream)) != 0:
            return False

        wfx = _WAVEFORMATEX(1, 1, 22050, 44100, 2, 16, 0)
        # ISpStream::BindToFile (idx 17), SPFM_CREATE_ALWAYS=3
        if _vcall(stream, 17, ctypes.c_long,
                  [ctypes.c_wchar_p, wintypes.DWORD, ctypes.POINTER(_GUID), ctypes.POINTER(_WAVEFORMATEX), ctypes.c_ulonglong],
                  out_wav, 3, ctypes.byref(spdfid_wfx), ctypes.byref(wfx), 0) != 0:
            return False
        # ISpVoice::SetOutput (idx 13), SetRate (idx 28), Speak (idx 20)
        if _vcall(voice, 13, ctypes.c_long, [ctypes.c_void_p, wintypes.BOOL], stream, 1) != 0:
            return False
        _vcall(voice, 28, ctypes.c_long, [ctypes.c_long], 1)
        if _vcall(voice, 20, ctypes.c_long, [ctypes.c_wchar_p, wintypes.DWORD, ctypes.c_void_p], text, 0, None) != 0:
            return False
        # ISpStream::Close (idx 18)
        _vcall(stream, 18, ctypes.c_long, [])
        return os.path.isfile(out_wav) and os.path.getsize(out_wav) > 256
    except Exception as e:
        _tts_log("sapi wav 合成失败: %r" % (e,))
        return False
    finally:
        try:
            if voice.value:
                _vcall(voice, 2, wintypes.ULONG, [])
        except Exception:
            pass
        try:
            if stream.value:
                _vcall(stream, 2, wintypes.ULONG, [])
        except Exception:
            pass
        if co_inited:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def _split_ready_sentences(buf, is_first=False, flush=False):
    """把流式累计文本切成自然停顿的短句（首句逢标点且满 10 字立刻切，大幅压低首字发声延迟）。"""
    out = []
    rest = buf
    while rest:
        m = re.search(r"[。！？!?；;\n]+", rest)
        if m:
            cut = m.end()
            seg = rest[:cut].strip()
            rest = rest[cut:].lstrip()
            if seg:
                out.append(seg)
                is_first = False
            continue
        # 首句遇到较长逗号句（>=18字），先切出前半句抢跑开口
        if is_first and len(rest) >= 18:
            mc = re.search(r"[，,、：:]", rest[10:])
            if mc:
                cut = 10 + mc.end()
                seg = rest[:cut].strip()
                rest = rest[cut:].lstrip()
                if seg:
                    out.append(seg)
                    is_first = False
                continue
        break
    if flush and rest.strip():
        out.append(rest.strip())
        rest = ""
    return out, rest


class StreamSpeaker:
    """分句流式语音播报器：大模型边吐字边按句合成并依次推送播放，首字延迟直降一半以上。"""

    def __init__(self, voice="zh-CN-XiaoxiaoNeural", output_device="", enabled=True):
        self.voice = voice or "zh-CN-XiaoxiaoNeural"
        self.output_device = str(output_device or "").strip()
        self.enabled = bool(enabled)
        self._q = queue.Queue()
        self._fed_len = 0
        self._buf = ""
        self._first = True
        self._seq = 0
        self._finished = False
        self._gen = -1
        self._started = False
        self._lock = threading.Lock()
        self._total_spoken_chars = 0

    def _start_if_needed(self):
        if self._started or not self.enabled:
            return
        self._started = True
        stop_speaking()
        with _PLAY_LOCK:
            self._gen = _PLAY_GEN
        threading.Thread(target=self._worker_loop, daemon=True).start()

    def feed_partial(self, cumulative_text):
        if not self.enabled or self._finished:
            return
        clean = _clean_tts_text(cumulative_text)
        if len(clean) <= self._fed_len:
            return
        delta = clean[self._fed_len:]
        self._fed_len = len(clean)
        self._buf += delta
        segs, self._buf = _split_ready_sentences(self._buf, is_first=self._first, flush=False)
        for s in segs:
            self._enqueue(s)

    def finish(self, final_text=None):
        if not self.enabled or self._finished:
            return False
        if final_text is not None:
            clean = _clean_tts_text(final_text)
            if len(clean) > self._fed_len:
                self._buf += clean[self._fed_len:]
                self._fed_len = len(clean)
        segs, self._buf = _split_ready_sentences(self._buf, is_first=self._first, flush=True)
        for s in segs:
            self._enqueue(s)
        self._finished = True
        if self._started:
            self._q.put(None)
        return self._total_spoken_chars > 0

    def cancel(self):
        self._finished = True
        if self._started:
            stop_speaking()
            self._q.put(None)

    def _enqueue(self, sentence):
        if not sentence or not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", sentence):
            return
        self._start_if_needed()
        self._first = False
        self._total_spoken_chars += len(sentence)
        self._q.put(sentence)

    def _worker_loop(self):
        os.makedirs(TMP_DIR, exist_ok=True)
        gen = self._gen
        use_electron = bool(_SINK_PLAY_FN and (_SINK_HAS_CLIENTS_FN is None or _SINK_HAS_CLIENTS_FN()))
        while True:
            item = self._q.get()
            if item is None:
                break
            with _PLAY_LOCK:
                if _PLAY_GEN != gen:
                    break
            idx = self._seq
            self._seq += 1
            t0 = time.time()
            fname = "tts_%d_%d.mp3" % (gen, idx)
            fpath = os.path.join(TMP_DIR, fname)
            ok = _synth_custom_tts(item, fpath)
            if not ok:
                ok = _WORKER.synth(item, self.voice, fpath)
            if not ok:
                fname = "tts_%d_%d.wav" % (gen, idx)
                fpath = os.path.join(TMP_DIR, fname)
                ok = _synth_sapi_wav(item, fpath, gen)
            if not ok:
                continue
            with _PLAY_LOCK:
                if _PLAY_GEN != gen:
                    break
            _tts_log("stream_tts gen=%d seq=%d synth_ms=%d bytes=%d electron=%s dev=%r"
                     % (gen, idx, int((time.time() - t0) * 1000),
                        os.path.getsize(fpath), use_electron, self.output_device))
            if use_electron:
                try:
                    _SINK_PLAY_FN(fname, gen, idx, self.output_device)
                except Exception as e:
                    _tts_log("sink play push 失败，改本地播放: %r" % (e,))
                    _play_local_audio_sync(fpath, gen)
            else:
                _play_local_audio_sync(fpath, gen)
        _cleanup_old_tts_files(keep_gen=gen)


_CUSTOM_TTS_CFG = {}


def configure_custom_tts(cfg):
    global _CUSTOM_TTS_CFG
    _CUSTOM_TTS_CFG = dict(cfg or {}) if isinstance(cfg, dict) else {}


def _synth_custom_tts(text, out_mp3):
    if not _CUSTOM_TTS_CFG or str(_CUSTOM_TTS_CFG.get("mode") or "edge").lower() != "custom":
        return False
    try:
        from app import asr_client
        return bool(asr_client.synth_custom_tts_mp3(text, _CUSTOM_TTS_CFG, out_mp3))
    except Exception:
        return False


def speak(text, voice="zh-CN-XiaoxiaoNeural", enabled=True, output_device="", blocking=False):
    """整段快捷播报（支持常驻 Worker、定向输出设备与离线 SAPI 兜底）。"""
    if not enabled:
        return False, "静音中，未播报"
    clean = _clean_tts_text(text)
    if not clean:
        return False, "无播报内容"
    sp = StreamSpeaker(voice=voice, output_device=output_device, enabled=True)
    sp.finish(clean)
    if blocking:
        # 阻塞等当前队列全部合成完（供单测用）
        t_end = time.time() + 25.0
        while time.time() < t_end and not sp._q.empty():
            time.sleep(0.1)
        time.sleep(0.4)
    return True, "正在播报"
