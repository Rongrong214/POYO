# -*- coding: utf-8 -*-
"""official-doc-gbt9704 技能处理器：薄封装本地 GB/T 9704 国标公文 .docx 生成器。"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from app import docx_writer


def run(text, open_after_save=False):
    """将输入正文按 GB/T 9704 公文格式生成 .docx；返回 {ok, path, note}。"""
    body = str(text or "").strip()
    if not body:
        return {"ok": False, "path": "", "note": "缺少待排版的公文正文"}
    path = docx_writer.write_official_docx(body)
    if open_after_save and path and os.path.isfile(path):
        try:
            os.startfile(path)
        except Exception:
            pass
    return {"ok": True, "path": path, "note": "已按 GB/T 9704 国标公文格式生成文档"}
