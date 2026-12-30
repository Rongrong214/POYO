# -*- coding: utf-8 -*-
"""常驻轻量 Edge-TTS 合成子进程（懒启动，消除每次播报 0.8s Python 冷启动开销）。
协议：stdin 逐行 JSON {"id": int, "text": str, "voice": str, "out": str}
      stdout 逐行 JSON {"id": int, "ok": bool, "bytes": int, "err": str}
支持从环境变量或本地 config.json 读取可选 tts_pkg / tts_proxy，零硬编码私人路径。"""
import asyncio
import json
import os
import sys

# 强制 UTF-8 管道编码，避免 Windows 默认 GBK/cp936 导致中文变为代理字符引发 UnicodeEncodeError
try:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_tts_opts():
    pkg = (os.environ.get("POYO_TTS_PKG") or "").strip()
    proxy = (os.environ.get("POYO_TTS_PROXY") or os.environ.get("HTTPS_PROXY") or "").strip()
    try:
        cfg_p = os.path.join(ROOT, "config.json")
        if os.path.isfile(cfg_p):
            with open(cfg_p, "r", encoding="utf-8") as f:
                v = (json.load(f).get("voice") or {})
            if not pkg:
                pkg = str(v.get("tts_pkg") or "").strip()
            if not proxy:
                proxy = str(v.get("tts_proxy") or "").strip()
    except Exception:
        pass
    return pkg, (proxy or None)


_PKG_DIR, _PROXY = _load_tts_opts()
if _PKG_DIR and os.path.isdir(_PKG_DIR) and _PKG_DIR not in sys.path:
    sys.path.insert(0, _PKG_DIR)

try:
    import edge_tts  # noqa: E402
    _IMPORT_ERR = ""
except Exception as e:
    edge_tts = None
    _IMPORT_ERR = repr(e)


async def _synth(text, voice, out_path):
    kwargs = {"proxy": _PROXY} if _PROXY else {}
    comm = edge_tts.Communicate(text, voice, **kwargs)
    await asyncio.wait_for(comm.save(out_path), timeout=8.0)


def main():
    # 就绪握手行
    sys.stdout.write(json.dumps({"ready": edge_tts is not None, "err": _IMPORT_ERR}, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    if edge_tts is None:
        return
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        for raw_line in sys.stdin:
            line = (raw_line or "").strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except Exception:
                continue
            if req.get("cmd") == "quit":
                break
            rid = req.get("id", 0)
            text = str(req.get("text") or "").encode("utf-8", "ignore").decode("utf-8").strip()
            voice = str(req.get("voice") or "zh-CN-XiaoxiaoNeural").strip()
            out_path = str(req.get("out") or "").strip()
            if not text or not out_path:
                sys.stdout.write(json.dumps({"id": rid, "ok": False, "bytes": 0, "err": "empty"}, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue
            try:
                loop.run_until_complete(_synth(text, voice, out_path))
                sz = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
                sys.stdout.write(json.dumps({"id": rid, "ok": sz > 128, "bytes": sz, "err": ""}, ensure_ascii=False) + "\n")
            except Exception as e:
                sys.stdout.write(json.dumps({"id": rid, "ok": False, "bytes": 0, "err": repr(e)[:200]}, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    finally:
        try:
            loop.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
