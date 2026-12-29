# -*- coding: utf-8 -*-
"""拖拽文件直问解析器（纯标准库 + PIL，零额外第三方依赖）：
支持将桌面上的图片、PDF、Word(.docx)、Excel(.xlsx)、纯文本/代码/Markdown/CSV/JSON
直接拖到 POYO 悬浮胶囊上，立刻提取成多模态输入喂给大脑。"""
import io
import os
import xml.etree.ElementTree as ET
import zipfile

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".json", ".csv", ".tsv", ".log",
    ".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".htm", ".css",
    ".xml", ".yaml", ".yml", ".ini", ".cfg", ".toml", ".sql",
    ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".sh", ".ps1",
    ".srt", ".vtt",
}
MAX_PDF_BYTES = 15 * 1024 * 1024  # 15 MB
MAX_TEXT_CHARS = 42000


def _fmt_size(n):
    if n >= 1024 * 1024:
        return "%.1f MB" % (n / (1024 * 1024))
    if n >= 1024:
        return "%.1f KB" % (n / 1024)
    return "%d B" % n


def _extract_docx(path):
    parts = []
    with zipfile.ZipFile(path, "r") as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    for p in root.findall(".//w:p", ns):
        texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
        if texts:
            parts.append("".join(texts))
    return "\n".join(parts)


def _extract_xlsx(path):
    rows_out = []
    with zipfile.ZipFile(path, "r") as zf:
        shared = []
        if "xl/sharedStrings.xml" in zf.namelist():
            sroot = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sroot.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    ts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared.append("".join(ts))
        sheets = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        for idx, sname in enumerate(sheets[:4], 1):
            rows_out.append("【工作表 %d】" % idx)
            root = ET.fromstring(zf.read(sname))
            row_cnt = 0
            for r in root.iter():
                if not (r.tag.endswith("}row") or r.tag == "row"):
                    continue
                vals = []
                for c in r:
                    if not (c.tag.endswith("}c") or c.tag == "c"):
                        continue
                    ctype = c.attrib.get("t", "")
                    v_el = next((ch for ch in c if ch.tag.endswith("}v") or ch.tag == "v"), None)
                    if v_el is None or v_el.text is None:
                        continue
                    val = v_el.text
                    if ctype == "s":
                        try:
                            val = shared[int(val)]
                        except Exception:
                            pass
                    vals.append(val)
                if vals:
                    rows_out.append(" | ".join(vals))
                    row_cnt += 1
                    if row_cnt >= 200:
                        rows_out.append("…（后续行已略）")
                        break
    return "\n".join(rows_out)


def _read_text_file(path):
    raw = open(path, "rb").read(256 * 1024)
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", "replace")


def ingest_file(path):
    """解析本地文件为可直接送给大脑的结构化字典。
    返回 {ok, name, ext, size_text, kind, mime, data_bytes, text, preview, note}。"""
    p = str(path or "").strip().strip('"')
    if not p or not os.path.isfile(p):
        return {"ok": False, "note": "找不到这个文件，请重新拖一次试试"}
    name = os.path.basename(p)
    ext = os.path.splitext(name)[1].lower()
    size = os.path.getsize(p)
    size_text = _fmt_size(size)

    if ext in IMAGE_EXTS:
        try:
            from PIL import Image
            img = Image.open(p)
            w0, h0 = img.size
            max_side = 1280
            if max(w0, h0) > max_side:
                scale = max_side / float(max(w0, h0))
                img = img.resize((max(1, int(w0 * scale)), max(1, int(h0 * scale))))
            buf = io.BytesIO()
            img.convert("RGB").save(buf, format="JPEG", quality=75, optimize=True)
            data = buf.getvalue()
            return {
                "ok": True, "path": p, "name": name, "ext": ext, "size_text": size_text,
                "kind": "image", "mime": "image/jpeg", "data_bytes": data, "text": "",
                "preview": "图片 %s（%dx%d）" % (name, w0, h0),
            }
        except Exception:
            return {"ok": False, "note": "这张图片格式暂时打不开"}

    if ext == ".pdf":
        if size > MAX_PDF_BYTES:
            return {"ok": False, "note": "这份 PDF 超过 15MB，太大了，建议先拆分几页再拖给我"}
        try:
            data = open(p, "rb").read()
            return {
                "ok": True, "path": p, "name": name, "ext": ext, "size_text": size_text,
                "kind": "pdf", "mime": "application/pdf", "data_bytes": data, "text": "",
                "preview": "PDF 文档 %s（%s）" % (name, size_text),
            }
        except Exception:
            return {"ok": False, "note": "读取 PDF 失败"}

    if ext == ".docx":
        try:
            txt = _extract_docx(p).strip()
            if not txt:
                return {"ok": False, "note": "这份 Word 文档里没有读到文字"}
            return {
                "ok": True, "path": p, "name": name, "ext": ext, "size_text": size_text,
                "kind": "text", "mime": "text/plain", "data_bytes": b"",
                "text": txt[:MAX_TEXT_CHARS],
                "preview": "Word 文档 %s（约 %d 字）" % (name, len(txt)),
            }
        except Exception:
            return {"ok": False, "note": "读取 Word 文档失败（请确认是 .docx 格式）"}

    if ext == ".xlsx":
        try:
            txt = _extract_xlsx(p).strip()
            if not txt:
                return {"ok": False, "note": "这份表格里没有读到数据"}
            return {
                "ok": True, "path": p, "name": name, "ext": ext, "size_text": size_text,
                "kind": "text", "mime": "text/plain", "data_bytes": b"",
                "text": txt[:MAX_TEXT_CHARS],
                "preview": "Excel 表格 %s（%s）" % (name, size_text),
            }
        except Exception:
            return {"ok": False, "note": "读取 Excel 表格失败（请确认是 .xlsx 格式）"}

    if ext in TEXT_EXTS or size <= 256 * 1024:
        try:
            txt = _read_text_file(p).strip()
            if txt and ("\x00" not in txt[:512]):
                return {
                    "ok": True, "path": p, "name": name, "ext": ext, "size_text": size_text,
                    "kind": "text", "mime": "text/plain", "data_bytes": b"",
                    "text": txt[:MAX_TEXT_CHARS],
                    "preview": "文本文件 %s（约 %d 字）" % (name, len(txt)),
                }
        except Exception:
            pass

    return {"ok": False, "note": "暂不支持直接读取 %s 文件（支持图片、PDF、Word、Excel 与常见文本/代码）" % (ext or name)}
