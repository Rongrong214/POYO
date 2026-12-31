# -*- coding: utf-8 -*-
"""POYO 本地极速免费耳朵（纯 CPU sherpa-onnx + SenseVoiceSmall int8）。

设计原则：
1. 绝不打进绿色便携包，用户按需点击才下载到 %LOCALAPPDATA%\\Poyo\\models\\sensevoice-small-int8\\；
2. 零显卡依赖（纯 CPU ONNX Runtime），不抢游戏帧率，录音完全不出电脑；
3. 懒加载 + 空闲自动卸载（默认 10 分钟无语音自动释放 ~380MB 内存回 0 MB），随时可一键卸载删干净；
4. 国内优先 hf-mirror 直连单文件下载，失败自动回退 HuggingFace 官方与 GitHub Release。
"""
import gc
import io
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import wave


def _model_root_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Poyo", "models", "sensevoice-small-int8")


MODEL_FILE = "model.int8.onnx"
TOKENS_FILE = "tokens.txt"

_DIRECT_SOURCES = [
    (
        "国内镜像 (hf-mirror)",
        "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx",
        "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt",
    ),
    (
        "HuggingFace 官方",
        "https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx",
        "https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt",
    ),
]
_TARBALL_FALLBACK = (
    "GitHub Release",
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2",
)


class LocalSenseVoiceEngine:
    def __init__(self):
        self._lock = threading.RLock()
        self._recognizer = None
        self._last_used = 0.0
        self._idle_unload_min = 10
        self._watchdog_started = False

        self._dl_thread = None
        self._dl_cancel = threading.Event()
        self._dl_state = {
            "downloading": False,
            "percent": 0,
            "phase": "",
            "downloaded_mb": 0.0,
            "total_mb": 228.0,
            "error": "",
        }

    def model_dir(self):
        return _model_root_dir()

    def model_paths(self):
        d = self.model_dir()
        return os.path.join(d, MODEL_FILE), os.path.join(d, TOKENS_FILE)

    def has_sherpa_pkg(self):
        try:
            import sherpa_onnx  # noqa: F401
            return True
        except Exception:
            return False

    def has_model_files(self):
        mp, tp = self.model_paths()
        try:
            return (
                os.path.isfile(mp)
                and os.path.getsize(mp) > 50 * 1024 * 1024
                and os.path.isfile(tp)
                and os.path.getsize(tp) > 10 * 1024
            )
        except Exception:
            return False

    def is_installed(self):
        return self.has_model_files() and self.has_sherpa_pkg()

    def disk_size_mb(self):
        d = self.model_dir()
        if not os.path.isdir(d):
            return 0.0
        total = 0
        for root, _dirs, files in os.walk(d):
            for fn in files:
                try:
                    total += os.path.getsize(os.path.join(root, fn))
                except Exception:
                    pass
        return round(total / (1024.0 * 1024.0), 1)

    def set_idle_unload_min(self, minutes):
        try:
            m = int(minutes)
        except Exception:
            m = 10
        if m not in (0, 5, 10, 30):
            m = max(0, min(120, m))
        self._idle_unload_min = m

    def status(self):
        with self._lock:
            installed = self.is_installed()
            loaded = self._recognizer is not None
            dl = dict(self._dl_state)
            if dl["downloading"]:
                state = "downloading"
            elif not installed:
                state = "not_installed"
            elif loaded:
                state = "ready"
            else:
                state = "sleeping"
            return {
                "ok": True,
                "state": state,
                "installed": installed,
                "loaded": loaded,
                "has_pkg": self.has_sherpa_pkg(),
                "has_files": self.has_model_files(),
                "disk_mb": self.disk_size_mb(),
                "idle_unload_min": self._idle_unload_min,
                "model_dir": self.model_dir(),
                "download": dl,
            }

    def _ensure_watchdog(self):
        if self._watchdog_started:
            return
        self._watchdog_started = True

        def _loop():
            while True:
                time.sleep(20.0)
                try:
                    mins = int(self._idle_unload_min or 0)
                    if mins <= 0:
                        continue
                    with self._lock:
                        if self._recognizer is not None and self._last_used > 0:
                            if (time.time() - self._last_used) >= mins * 60.0:
                                self._recognizer = None
                                gc.collect()
                except Exception:
                    pass

        threading.Thread(target=_loop, daemon=True).start()

    def _ensure_loaded(self):
        with self._lock:
            if self._recognizer is not None:
                self._last_used = time.time()
                return self._recognizer
            if not self.is_installed():
                raise RuntimeError("本地极速免费耳朵尚未下载就绪")
            import sherpa_onnx
            mp, tp = self.model_paths()
            n_threads = min(4, max(2, (os.cpu_count() or 4) // 2))
            self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=mp,
                tokens=tp,
                num_threads=n_threads,
                use_itn=True,
                debug=False,
                provider="cpu",
            )
            self._last_used = time.time()
            self._ensure_watchdog()
            return self._recognizer

    def warmup(self):
        t0 = time.time()
        try:
            self._ensure_loaded()
            return {"ok": True, "ms": int((time.time() - t0) * 1000), "status": self.status()}
        except Exception as e:
            return {"ok": False, "note": str(e), "status": self.status()}

    def unload(self):
        with self._lock:
            self._recognizer = None
        gc.collect()
        return {"ok": True, "note": "已立即释放本地耳朵内存（0 MB）", "status": self.status()}

    def uninstall(self):
        self.cancel_download()
        with self._lock:
            self._recognizer = None
        gc.collect()
        d = self.model_dir()
        if os.path.isdir(d):
            try:
                shutil.rmtree(d, ignore_errors=True)
            except Exception:
                pass
        return {"ok": True, "note": "已卸载本地耳朵权重，硬盘空间已释放", "status": self.status()}

    def transcribe_wav(self, audio_wav):
        if not audio_wav:
            return None
        rec = self._ensure_loaded()
        with wave.open(io.BytesIO(audio_wav), "rb") as wf:
            sr = wf.getframerate() or 16000
            nch = wf.getnchannels() or 1
            sw = wf.getsampwidth() or 2
            frames = wf.readframes(wf.getnframes())
        if not frames or sw != 2:
            return ""
        from array import array
        arr = array("h")
        arr.frombytes(frames[: (len(frames) // 2) * 2])
        if nch > 1:
            mono = [arr[i] / 32768.0 for i in range(0, len(arr), nch)]
        else:
            mono = [x / 32768.0 for x in arr]
        if not mono:
            return ""
        stream = rec.create_stream()
        stream.accept_waveform(sr, mono)
        rec.decode_stream(stream)
        with self._lock:
            self._last_used = time.time()
        text = str(getattr(stream.result, "text", "") or "").strip()
        return text

    def self_test(self):
        """用 0.6s 静音测试帧实测本地纯 CPU 推理延迟（毫秒），不依赖麦克风。"""
        try:
            self._ensure_loaded()
            buf = io.BytesIO()
            with wave.open(buf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(16000)
                wf.writeframes(b"\x00\x00" * 9600)
            t0 = time.time()
            self.transcribe_wav(buf.getvalue())
            ms = int((time.time() - t0) * 1000)
            return {"ok": True, "ms": ms, "note": "实测 %d ms · 纯 CPU · 0 显卡" % ms, "status": self.status()}
        except Exception as e:
            return {"ok": False, "note": "自检失败：%s" % str(e), "status": self.status()}

    def _set_dl(self, **kw):
        with self._lock:
            self._dl_state.update(kw)

    def _download_file(self, url, dst_path, pct_start, pct_end, phase_label):
        req = urllib.request.Request(url, headers={"User-Agent": "POYO/1.1"})
        part = dst_path + ".part"
        with urllib.request.urlopen(req, timeout=30) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            with open(part, "wb") as out:
                while True:
                    if self._dl_cancel.is_set():
                        raise InterruptedError("用户已取消下载")
                    chunk = resp.read(256 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    done += len(chunk)
                    if total > 0:
                        frac = min(1.0, done / float(total))
                        pct = int(pct_start + (pct_end - pct_start) * frac)
                        self._set_dl(
                            percent=pct,
                            phase=phase_label,
                            downloaded_mb=round(done / (1024.0 * 1024.0), 1),
                            total_mb=round(total / (1024.0 * 1024.0), 1),
                        )
        os.replace(part, dst_path)

    def _install_sherpa_pkg(self):
        if self.has_sherpa_pkg():
            return
        self._set_dl(percent=8, phase="① 正在安装 sherpa-onnx 纯 CPU 推理引擎（~25 MB）…")
        cflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmds = [
            [sys.executable, "-m", "pip", "install", "--prefer-binary", "--no-cache-dir",
             "-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "sherpa-onnx"],
            [sys.executable, "-m", "pip", "install", "--prefer-binary", "--no-cache-dir", "sherpa-onnx"],
        ]
        last_err = ""
        for cmd in cmds:
            if self._dl_cancel.is_set():
                raise InterruptedError("用户已取消下载")
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=240, creationflags=cflags)
            if r.returncode == 0 and self.has_sherpa_pkg():
                return
            last_err = (r.stderr or r.stdout or "")[-200:]
        raise RuntimeError("安装 sherpa-onnx 失败：%s" % last_err)

    def _download_worker(self):
        try:
            self._install_sherpa_pkg()
            if self._dl_cancel.is_set():
                raise InterruptedError("用户已取消下载")
            if not self.has_model_files():
                d = self.model_dir()
                os.makedirs(d, exist_ok=True)
                mp, tp = self.model_paths()
                ok = False
                last_err = ""
                for label, m_url, t_url in _DIRECT_SOURCES:
                    try:
                        self._set_dl(percent=15, phase="② 正在从 %s 下载词表…" % label)
                        self._download_file(t_url, tp, 15, 18, "② 正在从 %s 下载词表…" % label)
                        self._set_dl(percent=18, phase="② 正在从 %s 下载 SenseVoiceSmall int8（~228 MB）…" % label)
                        self._download_file(m_url, mp, 18, 94, "② 正在从 %s 下载 SenseVoiceSmall int8…" % label)
                        if self.has_model_files():
                            ok = True
                            break
                    except InterruptedError:
                        raise
                    except Exception as e:
                        last_err = str(e)
                if not ok:
                    label, tb_url = _TARBALL_FALLBACK
                    tb_path = os.path.join(d, "sensevoice.tar.bz2")
                    try:
                        self._set_dl(percent=20, phase="② 正在从 %s 下载备用压缩包…" % label)
                        self._download_file(tb_url, tb_path, 20, 88, "② 正在从 %s 下载备用压缩包…" % label)
                        self._set_dl(percent=90, phase="③ 正在解压模型权重…")
                        with tarfile.open(tb_path, "r:bz2") as tf:
                            for mem in tf.getmembers():
                                bn = os.path.basename(mem.name)
                                if bn in (MODEL_FILE, TOKENS_FILE):
                                    src = tf.extractfile(mem)
                                    if src:
                                        with open(os.path.join(d, bn), "wb") as out:
                                            shutil.copyfileobj(src, out)
                        ok = self.has_model_files()
                    finally:
                        try:
                            if os.path.isfile(tb_path):
                                os.remove(tb_path)
                        except Exception:
                            pass
                if not ok:
                    raise RuntimeError("下载模型权重失败：%s" % (last_err or "网络不可达"))

            self._set_dl(percent=97, phase="③ 校验完整，正在预热纯 CPU 推理引擎…")
            self._ensure_loaded()
            self._set_dl(downloading=False, percent=100, phase="下载完成，本地极速免费耳朵已就绪！", error="")
        except InterruptedError:
            self._set_dl(downloading=False, percent=0, phase="已取消下载", error="")
        except Exception as e:
            self._set_dl(downloading=False, percent=0, phase="", error=str(e))

    def start_download(self):
        with self._lock:
            if self._dl_state["downloading"]:
                return {"ok": True, "already": True, "status": self.status()}
            if self.is_installed():
                return self.warmup()
            self._dl_cancel.clear()
            self._dl_state = {
                "downloading": True,
                "percent": 2,
                "phase": "正在准备下载本地极速免费耳朵…",
                "downloaded_mb": 0.0,
                "total_mb": 228.0,
                "error": "",
            }
            self._dl_thread = threading.Thread(target=self._download_worker, daemon=True)
            self._dl_thread.start()
        return {"ok": True, "status": self.status()}

    def cancel_download(self):
        self._dl_cancel.set()
        self._set_dl(downloading=False, phase="已取消下载")
        return {"ok": True, "status": self.status()}


ENGINE = LocalSenseVoiceEngine()


def is_installed():
    return ENGINE.is_installed()


def transcribe_wav(audio_wav):
    return ENGINE.transcribe_wav(audio_wav)


def status():
    return ENGINE.status()
