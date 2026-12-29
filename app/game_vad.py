# -*- coding: utf-8 -*-
"""游戏陪玩模式 · 免热键本地语音唤醒（纯音频只读，零键鼠注入，静音零消耗）。

设计目的：
- 像《鸣潮》启动器/客户端以管理员权限全屏运行时，Windows UIPI 会拦截普通权限的
  全局热键（F9）。本模块在用户主动开启「游戏陪玩模式」时，仅读取本地麦克风音频流，
  用极轻量的自适应噪声底噪 + RMS 能量双门槛切出整句语音，直接交给大脑看屏陪聊。
- 严格遵守待机零消耗与反作弊安全：
  1. 仅在 game_companion=True 时运行，关闭后立刻释放麦克风流，0% CPU/麦占用；
  2. 静音或环境底噪期间完全在本地过滤，绝不发任何网络请求；
  3. 绝不挂任何键盘/鼠标钩子，绝不向游戏窗口注入任何键鼠事件。"""
import array
import io
import math
import threading
import time
import wave

from app import audio_io


def pcm16_rms(pcm_bytes):
    """计算 16-bit mono PCM 帧的 RMS 响度（纯标准库，单帧 <0.05ms）。"""
    if not pcm_bytes or len(pcm_bytes) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[: (len(pcm_bytes) // 2) * 2])
    n = len(samples)
    if n <= 0:
        return 0.0
    acc = 0
    for s in samples:
        acc += s * s
    return math.sqrt(acc / float(n))


def pcm_to_wav(pcm_bytes, sample_rate=16000):
    trimmed = audio_io.trim_silence_pcm(pcm_bytes, sample_rate=sample_rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(trimmed)
    return buf.getvalue()


class GameVadListener:
    """轻量本地语音端点检测器（20ms 帧，自适应底噪，状态机可独立单测）。"""

    def __init__(
        self,
        on_utterance,
        is_paused=None,
        device_resolver=None,
        log_fn=None,
        sample_rate=16000,
        frame_ms=20,
        min_speech_s=0.36,
        end_silence_s=1.25,
        short_speech_s=1.25,
        short_end_silence_s=2.1,
        max_utterance_s=12.0,
        min_rms=420.0,
        noise_mult=2.6,
    ):
        self.on_utterance = on_utterance
        self.is_paused = is_paused or (lambda: False)
        self.device_resolver = device_resolver
        self.log = log_fn or (lambda msg: None)
        self.sample_rate = int(sample_rate)
        self.frame_ms = int(frame_ms)
        self.frame_samples = int(self.sample_rate * self.frame_ms / 1000)
        self.min_speech_frames = max(4, int(min_speech_s * 1000 / self.frame_ms))
        self.end_silence_frames = max(10, int(end_silence_s * 1000 / self.frame_ms))
        self.short_speech_frames = max(self.min_speech_frames, int(short_speech_s * 1000 / self.frame_ms))
        self.short_end_silence_frames = max(
            self.end_silence_frames, int(short_end_silence_s * 1000 / self.frame_ms)
        )
        self.max_frames = max(50, int(max_utterance_s * 1000 / self.frame_ms))
        self.pre_roll_frames = max(4, int(240 / self.frame_ms))
        self.min_rms = float(min_rms)
        self.noise_mult = float(noise_mult)

        self._lock = threading.Lock()
        self._stream = None
        self._running = False
        self._active_device = None
        self._noise_floor = 160.0
        self._pre_roll = []
        self._speech_buf = []
        self._in_speech = False
        self._speech_frames = 0
        self._silence_frames = 0
        self._last_trigger_ts = 0.0
        self._cooldown_s = 1.2
        self._last_frame_mono = 0.0
        self._wd_stop = threading.Event()
        self._wd_thread = None
        self._stats = {"frames": 0, "utterances": 0, "dropped_short": 0, "auto_heals": 0}

    @property
    def running(self):
        return self._running

    def status(self):
        return {
            "running": self._running,
            "device": self._active_device,
            "noise_floor": round(self._noise_floor, 1),
            "in_speech": self._in_speech,
            "stats": dict(self._stats),
        }

    def _reset_state(self):
        self._pre_roll = []
        self._speech_buf = []
        self._in_speech = False
        self._speech_frames = 0
        self._silence_frames = 0

    def feed_pcm(self, pcm_bytes, now_ts=None):
        """喂入一帧 16-bit PCM；若检测到完整一句话则返回 WAV bytes，否则返回 None。"""
        self._stats["frames"] += 1
        now = time.time() if now_ts is None else float(now_ts)
        if self.is_paused():
            if self._in_speech or self._speech_buf:
                self._reset_state()
            return None

        rms = pcm16_rms(pcm_bytes)
        thresh = max(self.min_rms, self._noise_floor * self.noise_mult)
        is_voice = rms >= thresh

        if not self._in_speech:
            # 仅在非说话帧缓慢追踪环境底噪（防键盘/风扇稳定底噪误触发）
            if not is_voice:
                self._noise_floor = self._noise_floor * 0.96 + rms * 0.04
                if self._noise_floor < 60.0:
                    self._noise_floor = 60.0
                elif self._noise_floor > 1200.0:
                    self._noise_floor = 1200.0
                self._pre_roll.append(pcm_bytes)
                if len(self._pre_roll) > self.pre_roll_frames:
                    self._pre_roll.pop(0)
                return None

            if (now - self._last_trigger_ts) < self._cooldown_s:
                return None

            # 语音起音
            self._in_speech = True
            self._speech_buf = list(self._pre_roll) + [pcm_bytes]
            self._pre_roll = []
            self._speech_frames = 1
            self._silence_frames = 0
            return None

        # 正在收录说话段
        self._speech_buf.append(pcm_bytes)
        if is_voice:
            self._speech_frames += 1
            self._silence_frames = 0
        else:
            self._silence_frames += 1

        # 自适应尾停静音：极短语音（≤1.25s，多为刚喊完唤醒词「波哟/POYO」）多等 ~2.1s 接下一句，
        # 正常长句等 ~1.25s 切段，防止刚喊完名字就被抢答吞掉真正问题。
        need_silence = (
            self.short_end_silence_frames
            if self._speech_frames <= self.short_speech_frames
            else self.end_silence_frames
        )
        hit_end = self._silence_frames >= need_silence
        hit_max = len(self._speech_buf) >= self.max_frames
        if not hit_end and not hit_max:
            return None

        frames = self._speech_buf
        spoken = self._speech_frames
        self._reset_state()
        if spoken < self.min_speech_frames:
            # 过短（单次敲键盘/咳嗽/鼠标点击），直接丢弃
            self._stats["dropped_short"] += 1
            return None

        self._last_trigger_ts = now
        self._stats["utterances"] += 1
        return pcm_to_wav(b"".join(frames), sample_rate=self.sample_rate)

    def _open_stream_locked(self):
        """在持锁状态下打开 PortAudio 输入流（供首次启动与停滞自愈共用）。"""
        import sounddevice as sd

        dev_idx = None
        dev_name = "系统默认麦克风"
        if self.device_resolver is not None:
            try:
                dev_idx, dev_name = self.device_resolver()
            except Exception as e:
                self.log("game_vad 设备解析异常，回默认: %r" % (e,))
                dev_idx, dev_name = None, "系统默认麦克风"

        self._reset_state()
        self._noise_floor = 160.0

        def _cb(indata, frames, time_info, status):
            if not self._running:
                return
            self._last_frame_mono = time.monotonic()
            try:
                wav = self.feed_pcm(bytes(indata))
                if wav:
                    threading.Thread(
                        target=self._emit, args=(wav,), daemon=True
                    ).start()
            except Exception:
                pass

        last_err = None
        for cand_idx, cand_name in (
            [(dev_idx, dev_name), (None, "系统默认麦克风")]
            if dev_idx is not None
            else [(None, "系统默认麦克风")]
        ):
            try:
                stream = sd.RawInputStream(
                    samplerate=self.sample_rate,
                    blocksize=self.frame_samples,
                    channels=1,
                    dtype="int16",
                    device=cand_idx,
                    callback=_cb,
                )
                stream.start()
                self._stream = stream
                self._running = True
                self._active_device = cand_name
                self._last_frame_mono = time.monotonic()
                return True, cand_name, None
            except Exception as e:
                last_err = e
                self.log("game_vad 打开设备 %r 失败: %r" % (cand_name, e))
        return False, "", last_err

    def _watchdog_loop(self):
        """音频流停滞自愈看门狗：若 USB/无线麦休眠、被游戏/热键抢占或驱动假死导致
        连续 4.5 秒无任何 PCM 回调帧，自动关闭僵尸流并重建新流，杜绝喊啵啵没反应！"""
        while not self._wd_stop.wait(3.0):
            if not self._running:
                break
            stale_s = time.monotonic() - float(self._last_frame_mono or 0.0)
            if stale_s < 4.5:
                continue
            with self._lock:
                if not self._running:
                    break
                stale_s = time.monotonic() - float(self._last_frame_mono or 0.0)
                if stale_s < 4.5:
                    continue
                self.log(
                    "game_vad 检测到音频流停滞 %.1fs（frames=%d），自动重建麦克风流自愈"
                    % (stale_s, self._stats.get("frames", 0))
                )
                old_st = self._stream
                self._stream = None
                if old_st is not None:
                    try:
                        old_st.stop()
                        old_st.close()
                    except Exception:
                        pass
                ok, cand_name, _err = self._open_stream_locked()
                if ok:
                    self._stats["auto_heals"] += 1
                    self.log("game_vad 音频流自愈成功 device=%r" % (cand_name,))
                else:
                    self._last_frame_mono = time.monotonic()

    def start(self):
        with self._lock:
            if self._running:
                return {"ok": True, "running": True, "device": self._active_device}
            ok, cand_name, last_err = self._open_stream_locked()
            if ok:
                self._wd_stop.clear()
                t = threading.Thread(target=self._watchdog_loop, daemon=True)
                self._wd_thread = t
                t.start()
                self.log("game_vad 已启动 device=%r" % (cand_name,))
                return {"ok": True, "running": True, "device": cand_name}
            return {
                "ok": False,
                "running": False,
                "note": "没能打开麦克风，请检查耳机或系统默认麦：%r" % (last_err,),
            }

    def restart(self):
        """休眠唤醒、切换麦克风或热键录音交还麦权时重建音频流。"""
        self.stop()
        return self.start()

    def _emit(self, wav):
        try:
            if self.on_utterance:
                self.on_utterance(wav)
        except Exception as e:
            self.log("game_vad 回调异常: %r" % (e,))

    def stop(self):
        with self._lock:
            self._running = False
            self._wd_stop.set()
            st = self._stream
            self._stream = None
            self._reset_state()
            if st is not None:
                try:
                    st.stop()
                    st.close()
                except Exception:
                    pass
                self.log("game_vad 已停止并释放麦克风")
        return {"ok": True, "running": False}
