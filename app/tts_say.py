# -*- coding: utf-8 -*-
"""edge-tts 子进程小帮手：将文本合成为 mp3。
支持从环境变量或本地 config.json 读取可选 tts_pkg / tts_proxy，默认直接走系统环境。
用法: python tts_say.py <text_file_utf8> <out_mp3> <voice>
"""
import asyncio
import json
import os
import sys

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

import edge_tts  # noqa: E402


async def main():
    text_file, out_mp3, voice = sys.argv[1], sys.argv[2], sys.argv[3]
    with open(text_file, "r", encoding="utf-8") as f:
        text = f.read().strip()
    kwargs = {"proxy": _PROXY} if _PROXY else {}
    comm = edge_tts.Communicate(text, voice, **kwargs)
    await comm.save(out_mp3)
    print("TTS_OK", os.path.getsize(out_mp3), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
