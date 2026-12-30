# -*- coding: utf-8 -*-
"""纯标准库生成合法 .docx 文档（零第三方依赖，WPS / Microsoft Word 原生秒开）。
支持两套排版模式：
  1. write_docx：日常散文/文章/周报（微软雅黑 + 自动解析 Markdown 标题/加粗/列表）；
  2. write_official_docx：党政机关公文排版全国统一标准（GB/T 9704）：
     - A4 页面，页边距上 3.7cm / 下 3.5cm / 左 2.8cm / 右 2.6cm，每面 22 行×28 字网格
     - 标题：方正小标宋简体 二号 居中，固定行距 34 磅
     - 正文：仿宋_GB2312 三号，首行缩进 2 字符，固定行距 28 磅，英数字 Times New Roman
     - 一级标题（一、）：黑体 三号；二级标题（（一））：楷体_GB2312 三号；三/四级标题：仿宋_GB2312 三号
     - 附件空行左空 2 字；发文机关署名与成文日期规范右空 4 字；页脚四号半角宋体 -1- 页码。"""
import datetime
import os
import re
import zipfile
from xml.sax.saxutils import escape

_CONTENT_TYPES_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '</Types>'
)

_CONTENT_TYPES_OFFICIAL_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/word/document.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
    '<Override PartName="/word/footer1.xml" '
    'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml"/>'
    '</Types>'
)

_RELS_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="word/document.xml"/>'
    '</Relationships>'
)

_DOC_RELS_OFFICIAL_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rIdFooter1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/footer" '
    'Target="footer1.xml"/>'
    '</Relationships>'
)

_FOOTER_OFFICIAL_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<w:ftr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:p><w:pPr><w:jc w:val="right"/><w:ind w:rightChars="100"/></w:pPr>'
    '<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
    '<w:sz w:val="28"/></w:rPr><w:t xml:space="preserve">— </w:t></w:r>'
    '<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
    '<w:sz w:val="28"/></w:rPr><w:fldChar w:fldCharType="begin"/></w:r>'
    '<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
    '<w:sz w:val="28"/></w:rPr><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
    '<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
    '<w:sz w:val="28"/></w:rPr><w:fldChar w:fldCharType="separate"/></w:r>'
    '<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
    '<w:sz w:val="28"/></w:rPr><w:t>1</w:t></w:r>'
    '<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
    '<w:sz w:val="28"/></w:rPr><w:fldChar w:fldCharType="end"/></w:r>'
    '<w:r><w:rPr><w:rFonts w:eastAsia="宋体" w:ascii="Times New Roman" w:hAnsi="Times New Roman"/>'
    '<w:sz w:val="28"/></w:rPr><w:t xml:space="preserve"> —</w:t></w:r>'
    '</w:p></w:ftr>'
)


def drafts_dir():
    try:
        from app import computer_use as _cu
        docs = _cu.get_known_folder("Documents")
    except Exception:
        docs = os.path.join(os.path.expanduser("~"), "Documents")
    base = os.path.join(docs, "POYO_Drafts")
    os.makedirs(base, exist_ok=True)
    return base


def _safe_filename(title):
    t = re.sub(r'[\\/:*?"<>|\r\n#]+', "", str(title or "")).strip()
    t = t[:24] or "POYO文稿"
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return "%s_%s" % (stamp, t)


def _strip_inline_md(s):
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    s = re.sub(r"\*([^*]+)\*", r"\1", s)
    return s.strip()


def _runs_xml(text, sz="24", force_bold=False, east_asia="微软雅黑", ascii_font="Calibri"):
    """把行内 **加粗** 与普通文本拆成干净的 Word <w:r> 节点。"""
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", str(text or ""))
    s = re.sub(r"`([^`]+)`", r"\1", s)
    parts = re.split(r"(\*\*[^*]+\*\*)", s)
    out = []
    for part in parts:
        if not part:
            continue
        is_bold = force_bold
        chunk = part
        if chunk.startswith("**") and chunk.endswith("**") and len(chunk) > 4:
            chunk = chunk[2:-2]
            is_bold = True
        chunk = re.sub(r"\*([^*]+)\*", r"\1", chunk)
        if not chunk:
            continue
        b_xml = "<w:b/>" if is_bold else ""
        out.append(
            '<w:r><w:rPr><w:rFonts w:eastAsia="%s" w:ascii="%s" w:hAnsi="%s"/>'
            '%s<w:sz w:val="%s"/></w:rPr>'
            '<w:t xml:space="preserve">%s</w:t></w:r>'
            % (east_asia, ascii_font, ascii_font, b_xml, sz, escape(chunk))
        )
    return "".join(out)


def write_docx(text, title="", out_dir=None):
    """把多段文本（支持常见 Markdown 标题/加粗/项目符号）写成标准 OOXML .docx 文件，返回绝对路径。"""
    lines = [ln.strip() for ln in str(text or "").replace("\r\n", "\n").split("\n")]
    paras = [ln for ln in lines if ln]
    if not paras:
        paras = [""]

    doc_title = _strip_inline_md(title or "")
    body_paras = paras
    if not doc_title:
        first = paras[0]
        m_h = re.match(r"^#{1,3}\s+(.+)$", first)
        if m_h:
            doc_title = _strip_inline_md(m_h.group(1))
            body_paras = paras[1:]
        elif len(_strip_inline_md(first)) <= 30 and not re.search(r"[。！？.!?]$", first):
            doc_title = _strip_inline_md(first)
            body_paras = paras[1:] if len(paras) > 1 else []

    xml_parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>',
    ]
    if doc_title:
        xml_parts.append(
            '<w:p><w:pPr><w:spacing w:after="240"/></w:pPr>'
            + _runs_xml(doc_title, sz="34", force_bold=True)
            + '</w:p>'
        )
    for p in body_paras:
        if re.fullmatch(r"[-*_]{3,}", p):
            continue
        m_sub = re.match(r"^#{1,6}\s+(.+)$", p)
        if m_sub:
            xml_parts.append(
                '<w:p><w:pPr><w:spacing w:before="180" w:after="120"/></w:pPr>'
                + _runs_xml(m_sub.group(1), sz="28", force_bold=True)
                + '</w:p>'
            )
            continue
        m_li = re.match(r"^[-*•]\s+(.+)$", p)
        p_text = ("• " + m_li.group(1)) if m_li else p
        xml_parts.append(
            '<w:p><w:pPr><w:spacing w:after="160" w:line="340" w:lineRule="auto"/></w:pPr>'
            + _runs_xml(p_text, sz="24", force_bold=False)
            + '</w:p>'
        )
    xml_parts.append('<w:sectPr/></w:body></w:document>')
    doc_xml = "".join(xml_parts)

    target_dir = out_dir or drafts_dir()
    os.makedirs(target_dir, exist_ok=True)
    fname = _safe_filename(doc_title or "POYO成稿") + ".docx"
    fpath = os.path.join(target_dir, fname)
    with zipfile.ZipFile(fpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_XML)
        zf.writestr("_rels/.rels", _RELS_XML)
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return fpath


def write_official_docx(text, title="", out_dir=None):
    """按《党政机关公文排版全国统一标准》（GB/T 9704）生成规范 .docx：
    - 标题：方正小标宋简体 二号(sz=44) 居中，固定行距 34 磅(680)
    - 正文：仿宋_GB2312 三号(sz=32) 首行缩进 2 字符，固定行距 28 磅(560)，英数字 Times New Roman
    - 一级标题（一、）：黑体 三号；二级标题（（一））：楷体_GB2312 三号；三/四级标题：仿宋_GB2312 三号
    - 页边距：上 3.7cm(2098)、下 3.5cm(1984)、左 2.8cm(1587)、右 2.6cm(1474)；页脚四号宋体页码。"""
    raw_lines = [ln.strip() for ln in str(text or "").replace("\r\n", "\n").split("\n")]
    paras = [_strip_inline_md(re.sub(r"^#{1,6}\s+", "", ln)) for ln in raw_lines if ln.strip() and not re.fullmatch(r"[-*_]{3,}", ln.strip())]
    if not paras:
        paras = [""]

    doc_title = _strip_inline_md(title or "")
    body_paras = paras
    if not doc_title and paras:
        doc_title = paras[0]
        body_paras = paras[1:]
    elif doc_title and paras and paras[0].strip() == doc_title.strip():
        body_paras = paras[1:]

    def _p_xml(txt, font_ea="仿宋_GB2312", sz="32", line="560", jc="", indent_2ch=True, right_4ch=False, before="0", after="0"):
        ppr = ['<w:spacing w:before="%s" w:after="%s" w:line="%s" w:lineRule="exact"/>' % (before, after, line)]
        if jc:
            ppr.append('<w:jc w:val="%s"/>' % jc)
        if indent_2ch:
            ppr.append('<w:ind w:firstLineChars="200" w:firstLine="640"/>')
        elif right_4ch:
            ppr.append('<w:ind w:rightChars="400" w:right="1280"/>')
        return '<w:p><w:pPr>%s</w:pPr>%s</w:p>' % (
            "".join(ppr),
            _runs_xml(txt, sz=sz, force_bold=False, east_asia=font_ea, ascii_font="Times New Roman"),
        )

    xml_parts = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><w:body>',
    ]
    if doc_title:
        xml_parts.append(_p_xml(doc_title, font_ea="方正小标宋简体", sz="44", line="680", jc="center", indent_2ch=False, after="280"))

    n_body = len(body_paras)
    for idx, p in enumerate(body_paras):
        # 主送机关（正文第一行且以冒号结尾，顶格）
        if idx == 0 and (p.endswith("：") or p.endswith(":")) and len(p) <= 40:
            xml_parts.append(_p_xml(p, font_ea="仿宋_GB2312", sz="32", line="560", indent_2ch=False))
        # 一级标题：一、二、三、
        elif re.match(r"^[一二三四五六七八九十]+、", p):
            xml_parts.append(_p_xml(p, font_ea="黑体", sz="32", line="560", indent_2ch=True))
        # 二级标题：（一）（二）
        elif re.match(r"^[（(][一二三四五六七八九十]+[）)]", p):
            xml_parts.append(_p_xml(p, font_ea="楷体_GB2312", sz="32", line="560", indent_2ch=True))
        # 附件行：空一行后左空 2 字
        elif re.match(r"^附件[：:]", p):
            xml_parts.append(_p_xml(p, font_ea="仿宋_GB2312", sz="32", line="560", indent_2ch=True, before="560"))
        # 成文日期（末尾行 YYYY年M月D日）：右空 4 字
        elif idx >= n_body - 2 and re.fullmatch(r"\d{4}年\d{1,2}月\d{1,2}日", p):
            xml_parts.append(_p_xml(p, font_ea="仿宋_GB2312", sz="32", line="560", jc="right", indent_2ch=False, right_4ch=True))
        # 发文机关署名（倒数第二行且下一行是日期）：距正文空行，右空 4 字
        elif idx == n_body - 2 and re.fullmatch(r"\d{4}年\d{1,2}月\d{1,2}日", body_paras[-1]) and len(p) <= 28:
            xml_parts.append(_p_xml(p, font_ea="仿宋_GB2312", sz="32", line="560", jc="right", indent_2ch=False, right_4ch=True, before="1120"))
        else:
            xml_parts.append(_p_xml(p, font_ea="仿宋_GB2312", sz="32", line="560", indent_2ch=True))

    # A4 纸 + 上3.7cm 下3.5cm 左2.8cm 右2.6cm + 22行×28字网格 + 页脚页码
    xml_parts.append(
        '<w:sectPr>'
        '<w:footerReference w:type="default" r:id="rIdFooter1"/>'
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="2098" w:right="1474" w:bottom="1984" w:left="1587" w:header="851" w:footer="992" w:gutter="0"/>'
        '<w:docGrid w:type="linesAndChars" w:linePitch="560" w:charSpace="120"/>'
        '</w:sectPr></w:body></w:document>'
    )
    doc_xml = "".join(xml_parts)

    target_dir = out_dir or drafts_dir()
    os.makedirs(target_dir, exist_ok=True)
    fname = _safe_filename((doc_title or "公文成稿") + "_公文标准") + ".docx"
    fpath = os.path.join(target_dir, fname)
    with zipfile.ZipFile(fpath, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", _CONTENT_TYPES_OFFICIAL_XML)
        zf.writestr("_rels/.rels", _RELS_XML)
        zf.writestr("word/_rels/document.xml.rels", _DOC_RELS_OFFICIAL_XML)
        zf.writestr("word/footer1.xml", _FOOTER_OFFICIAL_XML.encode("utf-8"))
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return fpath


def write_txt(text, title="", out_dir=None):
    target_dir = out_dir or drafts_dir()
    os.makedirs(target_dir, exist_ok=True)
    fname = _safe_filename(title or "POYO文稿") + ".txt"
    fpath = os.path.join(target_dir, fname)
    with open(fpath, "w", encoding="utf-8") as f:
        f.write(str(text or ""))
    return fpath
