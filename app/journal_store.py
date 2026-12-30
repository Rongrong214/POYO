# -*- coding: utf-8 -*-
"""陪看手帐总结模块（POYO v1.1 · 6 套皮肤 1:1 联动 ＋ 2 小时多章节双人微气泡 ＋ 长图/小红书 3:4 套图双导出）。

设计原则（2026-12-29 用户拍板）：
1. 默认自动跟随当前桌面皮肤（a1 薄荷奶油活页 / b1 复古像素掌机 / b2 牛皮手帐 / b3 水晶扭蛋 /
   c1 暗夜胶片票根 / d1 波普杂志画报），零选择困难，亦可随时手动切另外 5 款；
2. 支持 2 小时以上长陪看：自动按剧情推进拆成 2~4 个高能章节（每章配定格图 + 双人对话微气泡），
   同时把全部原始对话完整归档进 .md 底部，一句不丢；
3. 双导出形态：
   - export_share_png：一图流精华长图（多图自动 2 列拼图墙，控制高度绝不糊图，文件名带时间戳防覆盖）；
   - export_xhs_cards：小红书/B站 3:4 多图套图（自动拆成 1080x1440 封面页 + 章节页 + 纪念尾页）；
4. 全部使用纯 Pillow 矢量图形 + 内置 CJK 字体，严格零方框乱码、零额外 pip 依赖。"""
import io
import json
import os
import re
import threading
import uuid
from datetime import datetime

SKIN_TEMPLATE_META = {
    "a1": {"id": "a1", "name": "奶油薄荷活页（薄荷小岛）", "en": "Mint Cream Journal"},
    "b1": {"id": "b1", "name": "像素掌机存档（复古像素）", "en": "Retro Pixel Cartridge"},
    "b2": {"id": "b2", "name": "复古牛皮手帐（活页手帐）", "en": "Craft Paper Journal"},
    "b3": {"id": "b3", "name": "梦幻水晶马卡龙（水晶扭蛋）", "en": "Crystal Gacha Pastel"},
    "c1": {"id": "c1", "name": "暗夜胶片票根（极光玻璃）", "en": "Cinema Film Ticket"},
    "d1": {"id": "d1", "name": "波普杂志拼贴（波普贴布）", "en": "Pop Zine Collage"},
}

SKIN_PALETTES = {
    "a1": {
        "outer": "#eaf7f2", "card": "#fffdf8", "border": "#9edec7", "shadow": "#cbece0",
        "grid": "#e2f0ea", "accent": "#2ec49c", "accent2": "#ff8ec0", "accent_soft": "#e6faf3",
        "tag_bg": "#ffe5ef", "tag_fg": "#c84c7e", "ink": "#222926", "muted": "#6e7f78",
        "quote_bg": "#fff7e6", "quote_border": "#f0d6a4", "quote_fg": "#5d4a2c",
        "user_bg": "#e4f7f0", "bot_bg": "#ffeef5", "dark": False, "style": "looseleaf",
    },
    "b1": {
        "outer": "#d9e0f2", "card": "#f4f6fc", "border": "#222638", "shadow": "#9aa6c8",
        "grid": "#e1e6f4", "accent": "#4c6ef5", "accent2": "#f06595", "accent_soft": "#e7edff",
        "tag_bg": "#222638", "tag_fg": "#ffffff", "ink": "#1a1e2e", "muted": "#5c6480",
        "quote_bg": "#e7edff", "quote_border": "#222638", "quote_fg": "#1a1e2e",
        "user_bg": "#dce6ff", "bot_bg": "#ffe3ee", "dark": False, "style": "pixel",
    },
    "b2": {
        "outer": "#efe5d4", "card": "#fdf9f0", "border": "#c9b393", "shadow": "#dfd1ba",
        "grid": "#eadfce", "accent": "#c97a40", "accent2": "#d96b88", "accent_soft": "#f7ebd8",
        "tag_bg": "#f5e3c8", "tag_fg": "#8a4f22", "ink": "#2e241b", "muted": "#7d6a58",
        "quote_bg": "#f8efe0", "quote_border": "#d9be98", "quote_fg": "#59412b",
        "user_bg": "#f5e8d6", "bot_bg": "#fce9ee", "dark": False, "style": "looseleaf",
    },
    "b3": {
        "outer": "#f6ecfa", "card": "#ffffff", "border": "#e4c2f0", "shadow": "#e8d6f5",
        "grid": "#f2e6f8", "accent": "#9a7af6", "accent2": "#ff8ec0", "accent_soft": "#f5efff",
        "tag_bg": "#ffe8f3", "tag_fg": "#c84c88", "ink": "#282236", "muted": "#7b7091",
        "quote_bg": "#f8f0ff", "quote_border": "#dec4f7", "quote_fg": "#523c73",
        "user_bg": "#eee8ff", "bot_bg": "#ffeaf4", "dark": False, "style": "crystal",
    },
    "c1": {
        "outer": "#11121a", "card": "#1a1c28", "border": "#353952", "shadow": "#090a10",
        "grid": "#24273a", "accent": "#ff8ec0", "accent2": "#66e0be", "accent_soft": "#262a3f",
        "tag_bg": "#ff8ec0", "tag_fg": "#161822", "ink": "#f2f4fc", "muted": "#9399ba",
        "quote_bg": "#24273a", "quote_border": "#464c6e", "quote_fg": "#ffd4e7",
        "user_bg": "#28364a", "bot_bg": "#362842", "dark": True, "style": "film",
    },
    "d1": {
        "outer": "#fdf9ee", "card": "#fdf9ee", "border": "#16161a", "shadow": "#16161a",
        "grid": "#efe7d3", "accent": "#52e0ba", "accent2": "#ffe169", "accent_soft": "#ffeef4",
        "tag_bg": "#ff9ec0", "tag_fg": "#16161a", "ink": "#16161a", "muted": "#504d58",
        "quote_bg": "#c4b0f0", "quote_border": "#16161a", "quote_fg": "#16161a",
        "user_bg": "#fff6c2", "bot_bg": "#e4fbf4", "dark": False, "style": "pop",
    },
}


def _compress_thumb_jpeg(img_bytes, max_w=800, quality=72):
    from PIL import Image
    im = Image.open(io.BytesIO(img_bytes))
    if im.mode != "RGB":
        im = im.convert("RGB")
    w, h = im.size
    if w > max_w:
        nh = max(1, int(round(h * max_w / float(w))))
        im = im.resize((max_w, nh), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return buf.getvalue()


def _safe_slug(text):
    s = re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]+", "_", str(text or "")).strip("_")
    return (s[:18] or "watch_journal")


_NO_START_PUNCT = set("，。、！？；：”’》）】～…·.,!?;:)]}")


def _strip_emoji_boxes(text):
    """过滤 CJK 字体无法渲染的彩色 Emoji、变体选择符与零宽连字，杜绝导出 PNG 出现方框乱码。"""
    s = str(text or "")
    out = []
    for ch in s:
        cp = ord(ch)
        if (
            0x1F000 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x27BF
            or 0x2300 <= cp <= 0x23FF
            or 0x2B00 <= cp <= 0x2BFF
            or 0xFE00 <= cp <= 0xFE0F
            or 0xE0020 <= cp <= 0xE007F
            or cp in (0x200D, 0x20E3)
        ):
            continue
        out.append(ch)
    return "".join(out).strip()


def _draw_paw(draw, cx, cy, r, fill):
    draw.ellipse([cx - r * 0.52, cy - r * 0.12, cx + r * 0.52, cy + r * 0.62], fill=fill)
    tr = r * 0.21
    for dx, dy in ((-0.56, -0.22), (-0.22, -0.52), (0.22, -0.52), (0.56, -0.22)):
        draw.ellipse([cx + dx * r - tr, cy + dy * r - tr * 1.15,
                      cx + dx * r + tr, cy + dy * r + tr * 1.15], fill=fill)


def _draw_star4(draw, cx, cy, r, fill):
    draw.polygon([
        (cx, cy - r), (cx + r * 0.35, cy - r * 0.35), (cx + r, cy),
        (cx + r * 0.35, cy + r * 0.35), (cx, cy + r),
        (cx - r * 0.35, cy + r * 0.35), (cx - r, cy), (cx - r * 0.35, cy - r * 0.35),
    ], fill=fill)


class JournalStore:
    def __init__(self, root_dir, on_change=None):
        self.root = root_dir
        self.dir = os.path.join(root_dir, "journals")
        self.index_path = os.path.join(self.dir, "index.json")
        self.on_change = on_change
        self._lock = threading.RLock()
        os.makedirs(self.dir, exist_ok=True)
        if not os.path.isfile(self.index_path):
            self._save_index([])

    def _notify(self):
        if callable(self.on_change):
            try:
                self.on_change("journals")
            except Exception:
                pass

    def _load_index(self):
        try:
            with open(self.index_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("entries"), list):
                return data["entries"]
            if isinstance(data, list):
                return data
        except Exception:
            pass
        return []

    def _save_index(self, entries):
        import time as _time
        os.makedirs(self.dir, exist_ok=True)
        tmp = "%s.%d.tmp" % (self.index_path, threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": 2, "entries": entries}, f, ensure_ascii=False, indent=2)
        for attempt in range(6):
            try:
                os.replace(tmp, self.index_path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                _time.sleep(0.015 * (attempt + 1))

    def list_journals(self):
        with self._lock:
            return list(self._load_index())

    def get_journal(self, jid):
        with self._lock:
            for e in self._load_index():
                if e.get("id") == jid:
                    out = dict(e)
                    md_path = os.path.join(self.dir, str(e.get("md_rel") or "").replace("/", os.sep))
                    if os.path.isfile(md_path):
                        try:
                            with open(md_path, "r", encoding="utf-8") as f:
                                out["markdown"] = f.read()
                        except Exception:
                            out["markdown"] = ""
                    return out
        return None

    def update_journal(self, jid, title=None, closing=None, highlights=None):
        """支持用户直接编辑手帐标题、收尾语或高能瞬间（CRUD 完整闭环）。"""
        with self._lock:
            entries = self._load_index()
            hit = None
            for e in entries:
                if e.get("id") == jid:
                    hit = e
                    break
            if not hit:
                return {"ok": False, "note": "未找到该页手帐"}
            if title is not None and str(title).strip():
                hit["title"] = str(title).strip()[:40]
            if closing is not None and str(closing).strip():
                hit["closing"] = str(closing).strip()[:160]
            if isinstance(highlights, list):
                hl = [str(x).strip() for x in highlights if str(x).strip()]
                if hl:
                    hit["highlights"] = hl[:12]
            self._save_index(entries)
            # 同步重写 .md 保持磁盘一致
            md_path = os.path.join(self.dir, str(hit.get("md_rel") or "").replace("/", os.sep))
            if os.path.isfile(md_path):
                try:
                    with open(md_path, "r", encoding="utf-8") as f:
                        old_md = f.read()
                    new_md = re.sub(r"^# .+$", lambda _m: "# " + hit["title"], old_md, count=1, flags=re.M)
                    with open(md_path, "w", encoding="utf-8") as f:
                        f.write(new_md)
                except Exception:
                    pass
        self._notify()
        return {"ok": True, "entry": hit, "entries": self.list_journals(), "note": "手帐已更新"}

    def create_journal(self, notes, frames=None, brain=None, topic_hint="game",
                       duration_min=0, dialog=None, skin="a1"):
        """把短陪看或 2 小时多轮陪看整理成分章节图文手帐，同时在 .md 底部完整归档原始对话。"""
        clean_notes = [str(x).strip() for x in (notes or []) if str(x).strip()]
        clean_dialog = [
            {"role": str(d.get("role") or "assistant"), "text": str(d.get("text") or "").strip()}
            for d in (dialog or []) if isinstance(d, dict) and str(d.get("text") or "").strip()
        ]
        if not clean_notes and not clean_dialog:
            return {"ok": False, "note": "这次陪看还没有记下有效吐槽或互动哦"}
        if not clean_notes:
            clean_notes = [d["text"] for d in clean_dialog if d["role"] == "assistant"][-12:] or [d["text"] for d in clean_dialog[-8:]]

        now = datetime.now()
        ym = now.strftime("%Y-%m")
        stamp = now.strftime("%Y%m%d_%H%M%S")
        jid = "j_" + stamp + "_" + uuid.uuid4().hex[:4]

        # 1. 保存最多 6 张压缩缩略图（<65KB/张，短陪看 1~3 张，长陪看最多 6 张）
        month_dir = os.path.join(self.dir, ym)
        assets_dir = os.path.join(month_dir, "assets")
        os.makedirs(assets_dir, exist_ok=True)
        img_rels = []
        raw_frames = [b for b in (frames or []) if b]
        max_keep = 6 if (duration_min >= 45 or len(clean_notes) >= 8) else 3
        if len(raw_frames) > max_keep:
            step = float(len(raw_frames) - 1) / float(max_keep - 1)
            chosen = [raw_frames[int(round(i * step))] for i in range(max_keep)]
        else:
            chosen = raw_frames
        for idx, fb in enumerate(chosen, 1):
            try:
                jpg = _compress_thumb_jpeg(fb, max_w=800, quality=72)
                fname = "%s_%02d.jpg" % (stamp, idx)
                with open(os.path.join(assets_dir, fname), "wb") as f:
                    f.write(jpg)
                img_rels.append("%s/assets/%s" % (ym, fname))
            except Exception:
                pass

        # 2. 按时长构建分章节结构（AI 提炼 + 本地确定性保底）
        title = "陪看小手帐 · " + now.strftime("%m/%d %H:%M")
        highlights = clean_notes[:5]
        closing = "这段一起看的时光真开心，下次有好剧情继续喊我陪你看呀～"
        chapters = []
        pending_raw = []

        is_long = (duration_min >= 40 or len(clean_notes) >= 7 or len(clean_dialog) >= 8)
        if brain is not None:
            src_lines = []
            if clean_dialog:
                for d in clean_dialog[-24:]:
                    who = "我" if d["role"] == "user" else "POYO"
                    src_lines.append("%s: %s" % (who, d["text"][:120]))
            else:
                for n in clean_notes[-18:]:
                    src_lines.append("POYO: " + n[:120])
            ch_hint = "2到4个剧情章节（chapters）" if is_long else "1到2个精选章节（chapters）"
            prompt = (
                "你是桌面搭档 POYO。刚刚陪用户看完一段内容，请把下面的互动整理成结构化「陪看手帐」，"
                "严格输出单个 JSON 对象，不要多余文字：\n"
                "{\"title\": \"14字以内可爱标题\", "
                "\"highlights\": [\"3到5条高能瞬间短句\"], "
                "\"chapters\": [{\"title\": \"章节名\", \"summary\": \"一句话章节感言\", "
                "\"dialog\": [{\"role\": \"user或assistant\", \"text\": \"精选有趣的一句对话\"}]}], "
                "\"closing\": \"一句暖心收尾碎碎念\", "
                "\"pending_memories\": [{\"topic\": \"game或daily或work\", \"text\": \"值得长期记住的1条偏好或事件\"}]}\n"
                "要求：按时间顺序拆成 %s，每章 dialog 保留 2~3 条最生动的双人微气泡对话；pending_memories 最多 2 条。\n\n"
                "原始互动记录：\n%s" % (ch_hint, "\n".join(src_lines))
            )
            try:
                out = brain.see_and_answer(image_png=None, question=prompt, memory="", context="")
                if out and "{" in out and "}" in out:
                    data = json.loads(out[out.index("{"):out.rindex("}") + 1])
                    if str(data.get("title") or "").strip():
                        title = str(data["title"]).strip()[:34]
                    if isinstance(data.get("highlights"), list) and data["highlights"]:
                        highlights = [str(x).strip() for x in data["highlights"] if str(x).strip()][:6]
                    if str(data.get("closing") or "").strip():
                        closing = str(data["closing"]).strip()[:140]
                    if isinstance(data.get("chapters"), list):
                        for ci, ch in enumerate(data["chapters"][:4]):
                            if not isinstance(ch, dict):
                                continue
                            ct = str(ch.get("title") or ("第 %d 章" % (ci + 1))).strip()[:24]
                            cs = str(ch.get("summary") or "").strip()[:100]
                            cd = []
                            for dm in (ch.get("dialog") or [])[:4]:
                                if isinstance(dm, dict) and str(dm.get("text") or "").strip():
                                    cd.append({
                                        "role": "user" if str(dm.get("role")).lower() in ("user", "me", "我") else "assistant",
                                        "text": str(dm["text"]).strip()[:90],
                                    })
                            chapters.append({
                                "title": ct,
                                "summary": cs,
                                "dialog": cd,
                                "image": img_rels[ci] if ci < len(img_rels) else "",
                            })
                    if isinstance(data.get("pending_memories"), list):
                        for pm in data["pending_memories"][:2]:
                            if isinstance(pm, dict) and str(pm.get("text") or "").strip():
                                pending_raw.append({
                                    "id": "pm_" + uuid.uuid4().hex[:6],
                                    "topic": str(pm.get("topic") or topic_hint or "game").strip().lower(),
                                    "text": str(pm["text"]).strip()[:120],
                                    "saved": False,
                                })
            except Exception:
                pass

        # 本地确定性分章兜底（无大脑/离线照样生成高质量分章节结构！）
        if not chapters:
            n_ch = min(4, max(1, (len(clean_notes) + 2) // 3)) if is_long else 1
            chunk_sz = max(1, (len(clean_notes) + n_ch - 1) // n_ch)
            for ci in range(n_ch):
                seg = clean_notes[ci * chunk_sz:(ci + 1) * chunk_sz]
                if not seg:
                    continue
                dlg = []
                if clean_dialog:
                    d_chunk = max(1, (len(clean_dialog) + n_ch - 1) // n_ch)
                    dlg = clean_dialog[ci * d_chunk:ci * d_chunk + 3]
                else:
                    dlg = [{"role": "assistant", "text": s[:90]} for s in seg[:3]]
                chapters.append({
                    "title": ("第 %d 幕 · 高能时刻" % (ci + 1)) if n_ch > 1 else "今日高能瞬间",
                    "summary": seg[0][:80],
                    "dialog": dlg,
                    "image": img_rels[ci] if ci < len(img_rels) else "",
                })
        if not pending_raw and clean_notes:
            pending_raw.append({
                "id": "pm_" + uuid.uuid4().hex[:6],
                "topic": topic_hint or "game",
                "text": "%s 陪看记录：%s" % (now.strftime("%Y-%m-%d"), clean_notes[-1][:60]),
                "saved": False,
            })

        # 3. 写结构化 Markdown（含完整对话实录折叠归档，2 小时一句不丢！）
        md_name = "%s_%s.md" % (stamp, _safe_slug(title))
        md_rel = "%s/%s" % (ym, md_name)
        md_path = os.path.join(month_dir, md_name)
        md_lines = [
            "# %s" % title,
            "",
            "- 时间：%s" % now.strftime("%Y-%m-%d %H:%M"),
            "- 互动条数：%d 条" % max(len(clean_notes), len(clean_dialog)),
        ]
        if duration_min:
            md_lines.append("- 陪看时长：约 %d 分钟" % int(duration_min))
        md_lines += ["", "## 高能瞬间", ""]
        for h in highlights:
            md_lines.append("- " + h)
        for ci, ch in enumerate(chapters, 1):
            md_lines += ["", "### %02d %s" % (ci, ch.get("title") or "")]
            if ch.get("image"):
                md_lines.append("![](assets/%s)" % os.path.basename(ch["image"]))
            if ch.get("summary"):
                md_lines.append(ch["summary"])
            for dm in (ch.get("dialog") or []):
                who = "我" if dm.get("role") == "user" else "POYO"
                md_lines.append("- **%s**：%s" % (who, dm.get("text")))
        md_lines += ["", "## POYO 碎碎念", "", "> " + closing, ""]
        if pending_raw:
            md_lines += ["## 待审记忆精华", ""]
            for pm in pending_raw:
                md_lines.append("- [%s] %s" % (pm["topic"], pm["text"]))
            md_lines.append("")
        # 完整原始对话归档（绝不丢失任何一句珍贵对话）
        if clean_dialog or len(clean_notes) > len(highlights):
            md_lines += ["<details>", "<summary>完整陪看对话实录</summary>", ""]
            if clean_dialog:
                for d in clean_dialog:
                    who = "我" if d["role"] == "user" else "POYO"
                    md_lines.append("- %s：%s" % (who, d["text"]))
            else:
                for n in clean_notes:
                    md_lines.append("- POYO：%s" % n)
            md_lines += ["", "</details>", ""]

        md_text = "\n".join(md_lines)
        with open(md_path, "w", encoding="utf-8") as f:
            f.write(md_text)

        entry = {
            "id": jid,
            "title": title,
            "created_at": now.strftime("%Y-%m-%d %H:%M"),
            "month": ym,
            "topic": topic_hint or "game",
            "skin": skin if skin in SKIN_PALETTES else "a1",
            "duration_min": int(duration_min or 0),
            "notes_count": max(len(clean_notes), len(clean_dialog)),
            "highlights": highlights,
            "chapters": chapters,
            "closing": closing,
            "images": img_rels,
            "md_rel": md_rel,
            "pending_memories": pending_raw,
        }
        with self._lock:
            entries = self._load_index()
            entries.insert(0, entry)
            self._save_index(entries)
        self._notify()
        return {"ok": True, "entry": entry, "markdown": md_text}

    def promote_pending_memory(self, jid, pid, mem_store):
        with self._lock:
            entries = self._load_index()
            target_e = target_p = None
            for e in entries:
                if e.get("id") == jid:
                    target_e = e
                    for pm in (e.get("pending_memories") or []):
                        if pm.get("id") == pid:
                            target_p = pm
                            break
                    break
            if not target_e or not target_p:
                return {"ok": False, "note": "未找到这条手帐精华"}
            if target_p.get("saved"):
                return {"ok": True, "already": True, "note": "这条已经收进记忆卡啦", "entries": entries}
            r = mem_store.add_item(target_p["text"], topic_id=target_p.get("topic") or "game")
            if not r.get("ok"):
                return r
            target_p["saved"] = True
            self._save_index(entries)
        self._notify()
        return {"ok": True, "note": r.get("note") or "已收进主题记忆", "entries": self.list_journals(), "topics": r.get("topics")}

    def delete_journal(self, jid):
        with self._lock:
            entries = self._load_index()
            target = None
            kept = []
            for e in entries:
                if e.get("id") == jid:
                    target = e
                else:
                    kept.append(e)
            if not target:
                return {"ok": False, "note": "未找到该页手帐"}
            self._save_index(kept)
            for rel in ([target.get("md_rel")] + list(target.get("images") or [])):
                if not rel:
                    continue
                p = os.path.join(self.dir, str(rel).replace("/", os.sep))
                try:
                    if os.path.isfile(p):
                        os.remove(p)
                except Exception:
                    pass
        self._notify()
        return {"ok": True, "entries": self.list_journals()}

    def _load_font(self, name, size):
        from PIL import ImageFont
        fdir = os.path.join(self.root, "ui_electron", "renderer", "fonts")
        module_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        mfdir = os.path.join(module_root, "ui_electron", "renderer", "fonts")
        candidates = [
            os.path.join(fdir, name),
            os.path.join(mfdir, name),
            os.path.join(fdir, "lxgw-wenkai.ttf"),
            os.path.join(mfdir, "lxgw-wenkai.ttf"),
            r"C:\Windows\Fonts\msyh.ttc",
        ]
        for fp in candidates:
            if os.path.isfile(fp):
                try:
                    return ImageFont.truetype(fp, size)
                except Exception:
                    continue
        return ImageFont.load_default()

    def _wrap_text(self, draw, text, font, max_w):
        """中文排版避头点自动换行：绝不让逗号/句号/感叹号掉在行首。"""
        lines, cur = [], ""
        for ch in _strip_emoji_boxes(text):
            if ch == "\n":
                lines.append(cur)
                cur = ""
                continue
            test = cur + ch
            bbox = draw.textbbox((0, 0), test, font=font)
            if (bbox[2] - bbox[0]) > max_w and cur:
                if ch in _NO_START_PUNCT:
                    if len(cur) >= 2 and cur[-1] not in _NO_START_PUNCT:
                        lines.append(cur[:-1])
                        cur = cur[-1] + ch
                    else:
                        lines.append(cur + ch)
                        cur = ""
                else:
                    lines.append(cur)
                    cur = ch
            else:
                cur = test
        if cur:
            lines.append(cur)
        return lines or [""]

    def _draw_skin_backdrop(self, canvas, draw, W, H, pal):
        style = pal["style"]
        if style == "pop":
            draw.rounded_rectangle([42, 42, W - 26, H - 26], radius=24, fill=pal["shadow"])
            draw.rounded_rectangle([32, 32, W - 36, H - 36], radius=24, fill=pal["card"], outline=pal["border"], width=4)
            return 66, W - 136
        if style == "film":
            draw.rounded_rectangle([38, 34, W - 38, H - 34], radius=26, fill=pal["card"], outline=pal["border"], width=2)
            for sy in range(88, H - 180, 56):
                draw.rounded_rectangle([54, sy, 74, sy + 26], radius=6, fill=pal["outer"], outline=pal["border"], width=1)
                draw.rounded_rectangle([W - 74, sy, W - 54, sy + 26], radius=6, fill=pal["outer"], outline=pal["border"], width=1)
            return 104, W - 208
        if style == "pixel":
            draw.rectangle([42, 42, W - 28, H - 28], fill=pal["shadow"])
            draw.rectangle([32, 32, W - 38, H - 38], fill=pal["card"], outline=pal["border"], width=4)
            # Pixel window top bar
            draw.rectangle([32, 32, W - 38, 76], fill=pal["accent"], outline=pal["border"], width=4)
            for i, col in enumerate(("#ff8ec0", "#ffe169", "#52e0ba")):
                draw.rectangle([W - 140 + i * 30, 44, W - 120 + i * 30, 64], fill=col, outline=pal["border"], width=2)
            return 66, W - 136
        if style == "crystal":
            draw.rounded_rectangle([40, 40, W - 32, H - 32], radius=30, fill=pal["shadow"])
            draw.rounded_rectangle([32, 32, W - 40, H - 40], radius=30, fill=pal["card"], outline=pal["border"], width=3)
            for cx, cy, rr, col in ((110, 100, 46, "#fff0f8"), (W - 110, 120, 54, "#f2ebff"), (W - 130, H - 130, 60, "#e9fbf5")):
                draw.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=col)
            return 72, W - 148
        # looseleaf (a1 mint / b2 craft)
        draw.rounded_rectangle([54, 42, W - 34, H - 34], radius=28, fill=pal["shadow"])
        draw.rounded_rectangle([46, 34, W - 42, H - 42], radius=28, fill=pal["card"], outline=pal["border"], width=2)
        for gx in range(118, W - 64, 28):
            for gy in range(74, H - 64, 28):
                draw.ellipse([gx - 1, gy - 1, gx + 1, gy + 1], fill=pal["grid"])
        for ry in range(120, H - 100, 92):
            draw.ellipse([66, ry - 11, 88, ry + 11], fill=pal["outer"], outline=pal["border"], width=2)
            draw.rounded_rectangle([32, ry - 5, 78, ry + 5], radius=5, fill=pal["border"], outline=pal["muted"], width=1)
        return 120, W - 194

    def _load_thumb_fit(self, rel, w, h):
        from PIL import Image, ImageOps
        fp = os.path.join(self.dir, str(rel or "").replace("/", os.sep))
        if not rel or not os.path.isfile(fp):
            return None
        try:
            with Image.open(fp) as raw_im:
                im = raw_im.convert("RGB")
                resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
                return ImageOps.fit(im, (w, h), method=resample)
        except Exception:
            return None

    def export_share_png(self, jid, out_dir=None, skin=None):
        """一键渲染 6 套皮肤联动精华长图（多图自动 2 列拍立得网格 + 双人对话微气泡 + 防覆盖时间戳）。"""
        from PIL import Image, ImageDraw
        entry = self.get_journal(jid)
        if not entry:
            return {"ok": False, "note": "未找到该页手帐"}
        sk = skin if (skin in SKIN_PALETTES) else (entry.get("skin") if entry.get("skin") in SKIN_PALETTES else "a1")
        pal = SKIN_PALETTES[sk]
        W = 900
        f_title = self._load_font("dotgothic16.ttf" if sk == "b1" else "lxgw-marker-gothic.ttf", 36)
        f_sec = self._load_font("lxgw-marker-gothic.ttf", 22)
        f_body = self._load_font("lxgw-wenkai.ttf", 21)
        f_sm = self._load_font("lxgw-wenkai.ttf", 17)
        f_code = self._load_font("fredoka-600.ttf", 18)

        # Pre-measure layout height accurately per skin geometry
        dummy = Image.new("RGB", (W, 200), pal["card"])
        d0 = ImageDraw.Draw(dummy)
        style_geo = {
            "looseleaf": (120, W - 194, 68),
            "film": (104, W - 208, 68),
            "crystal": (72, W - 148, 68),
            "pixel": (66, W - 136, 94),
            "pop": (66, W - 136, 68),
        }
        x0, cw, top_y = style_geo.get(pal["style"], (66, W - 136, 68))

        title_clean = _strip_emoji_boxes(entry.get("title") or "") or "陪看小手帐"
        title_lines = self._wrap_text(d0, title_clean, f_title, cw)[:2]

        imgs = [rel for rel in (entry.get("images") or []) if os.path.isfile(os.path.join(self.dir, rel.replace("/", os.sep)))]
        cover_h = int((cw - 16) * 9 / 16) + 46 if imgs else 0
        extra_imgs = imgs[1:5]
        grid_rows = (len(extra_imgs) + 1) // 2
        grid_cell_w = (cw - 24) // 2
        grid_cell_h = int(grid_cell_w * 9 / 16)
        grid_h = grid_rows * (grid_cell_h + 24) + (18 if grid_rows else 0)

        chapters = entry.get("chapters") or []
        if not chapters:
            chapters = [{"title": "今日高能瞬间", "summary": "", "dialog": [{"role": "assistant", "text": h} for h in (entry.get("highlights") or [])[:5]]}]

        bubble_text_w = max(160, cw - 124)
        ch_heights = []
        for ci, ch in enumerate(chapters[:4], 1):
            ct_clean = _strip_emoji_boxes(ch.get("title") or "") or ("第 %d 幕" % ci)
            ct_lines = self._wrap_text(d0, "%02d  %s" % (ci, ct_clean), f_sec, cw - 32)[:2]
            h_est = len(ct_lines) * 30 + 12
            for dm in (ch.get("dialog") or [])[:3]:
                ls = self._wrap_text(d0, dm.get("text") or "", f_body, bubble_text_w)
                h_est += len(ls) * 30 + 26
            ch_heights.append(h_est + 12)

        cl_lines = self._wrap_text(d0, "“" + (entry.get("closing") or "") + "”", f_body, cw - 52)
        qh = len(cl_lines) * 32 + 32
        content_h = top_y + 54 + len(title_lines) * 46 + 44 + cover_h + grid_h + sum(ch_heights) + qh + 110
        H = max(920, content_h)

        canvas = Image.new("RGB", (W, H), pal["outer"])
        draw = ImageDraw.Draw(canvas)
        x0, cw = self._draw_skin_backdrop(canvas, draw, W, H, pal)
        y = top_y

        # Header pill
        draw.rounded_rectangle([x0, y, x0 + 210, y + 36], radius=18, fill=pal["tag_bg"])
        _draw_paw(draw, x0 + 22, y + 18, 11, pal["tag_fg"])
        draw.text((x0 + 40, y + 8), "POYO 陪看手帐", fill=pal["tag_fg"], font=f_sm)
        draw.text((x0 + cw - 165, y + 9), entry.get("created_at") or "", fill=pal["muted"], font=f_sm)
        y += 54

        # Title (wrapped cleanly, zero horizontal overflow)
        if pal["style"] == "looseleaf":
            draw.rounded_rectangle([x0 - 4, y + 24, min(x0 + cw, x0 + 460), y + 44], radius=7, fill=pal["accent_soft"])
        for tln in title_lines:
            draw.text((x0, y), tln, fill=pal["ink"], font=f_title)
            y += 46
        y += 6
        meta_s = "互动 %d 条" % int(entry.get("notes_count") or len(entry.get("highlights") or []))
        if entry.get("duration_min"):
            meta_s = ("陪看 %d 分钟  ·  " % int(entry["duration_min"])) + meta_s
        meta_s += "  ·  " + SKIN_TEMPLATE_META[sk]["name"].split("（")[0]
        draw.text((x0, y), meta_s, fill=pal["muted"], font=f_sm)
        y += 38

        # Hero Cover Photo
        if imgs:
            pw, ph = cw - 16, int((cw - 16) * 9 / 16)
            px = x0 + 8
            if pal["style"] == "pop":
                draw.rounded_rectangle([px + 6, y + 6, px + pw + 6, y + ph + 6], radius=14, fill=pal["shadow"])
            draw.rounded_rectangle([px - 6, y - 6, px + pw + 6, y + ph + 30], radius=14,
                                   fill=("#0c0d14" if pal["dark"] else "#ffffff"), outline=pal["border"], width=2)
            im0 = self._load_thumb_fit(imgs[0], pw, ph)
            if im0:
                canvas.paste(im0, (px, y))
            if pal["style"] == "looseleaf":
                draw.rounded_rectangle([px - 14, y - 14, px + 76, y + 6], radius=4, fill=pal["accent_soft"], outline=pal["border"], width=1)
                draw.rounded_rectangle([px + pw - 76, y - 14, px + pw + 14, y + 6], radius=4, fill=pal["tag_bg"], outline=pal["border"], width=1)
            draw.text((px + 8, y + ph + 6), "COVER FRAME · 01", fill=pal["muted"], font=f_code)
            y += ph + 46

        # 2-column Polaroid collage grid for extra highlight images (2-hour sessions!)
        if extra_imgs:
            for i, rel in enumerate(extra_imgs):
                col_i = i % 2
                row_i = i // 2
                gx = x0 + col_i * (grid_cell_w + 16)
                gy = y + row_i * (grid_cell_h + 22)
                draw.rounded_rectangle([gx - 4, gy - 4, gx + grid_cell_w + 4, gy + grid_cell_h + 12],
                                       radius=10, fill=("#10121c" if pal["dark"] else "#ffffff"), outline=pal["border"], width=2)
                imk = self._load_thumb_fit(rel, grid_cell_w, grid_cell_h)
                if imk:
                    canvas.paste(imk, (gx, gy))
            y += grid_h

        # Chaptered two-person mini chat bubbles
        for ci, ch in enumerate(chapters[:4], 1):
            _draw_star4(draw, x0 + 10, y + 14, 9, pal["accent"])
            ct_clean = _strip_emoji_boxes(ch.get("title") or "") or ("第 %d 幕" % ci)
            ct_lines = self._wrap_text(draw, "%02d  %s" % (ci, ct_clean), f_sec, cw - 32)[:2]
            for cln in ct_lines:
                draw.text((x0 + 28, y), cln, fill=pal["accent"], font=f_sec)
                y += 30
            y += 8
            for dm in (ch.get("dialog") or [])[:3]:
                is_user = dm.get("role") == "user"
                ls = self._wrap_text(draw, dm.get("text") or "", f_body, bubble_text_w)
                bh = len(ls) * 30 + 18
                bx = (x0 + 54) if is_user else x0
                bw = cw - 54
                fill_b = pal["user_bg"] if is_user else pal["bot_bg"]
                draw.rounded_rectangle([bx, y, bx + bw, y + bh], radius=14, fill=fill_b, outline=pal["border"], width=2 if pal["style"] in ("pop", "pixel") else 1)
                lbl = "我" if is_user else "POYO"
                draw.text((bx + 12, y + 7), lbl + ":", fill=pal["accent"] if not is_user else pal["muted"], font=f_sm)
                ty = y + 8
                for li, ln in enumerate(ls):
                    draw.text((bx + (62 if li == 0 else 16), ty), ln, fill=pal["ink"], font=f_body)
                    ty += 30
                y += bh + 8
            y += 10

        # Closing quote card
        if pal["style"] == "pop":
            draw.rounded_rectangle([x0 + 5, y + 5, x0 + cw + 5, y + qh + 5], radius=16, fill=pal["shadow"])
        draw.rounded_rectangle([x0, y, x0 + cw, y + qh], radius=16, fill=pal["quote_bg"], outline=pal["quote_border"], width=2)
        cy = y + 15
        for ln in cl_lines:
            draw.text((x0 + 22, cy), ln, fill=pal["quote_fg"], font=f_body)
            cy += 32

        # Footer
        draw.text((x0, H - 72), "POYO v1.1 · %s · MIT Open Source" % SKIN_TEMPLATE_META[sk]["name"].split("（")[0], fill=pal["muted"], font=f_sm)
        _draw_paw(draw, x0 + cw - 18, H - 64, 15, pal["accent2"])

        target_dir = out_dir or os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(target_dir):
            target_dir = self.dir
        ts_s = datetime.now().strftime("%H%M%S")
        out_name = "POYO_手帐_%s_%s_%s.png" % (_safe_slug(entry.get("title") or jid), sk, ts_s)
        out_path = os.path.join(target_dir, out_name)
        canvas.save(out_path, format="PNG", optimize=True)
        return {"ok": True, "path": out_path, "skin": sk, "note": "已导出「%s」手帐长图：%s" % (SKIN_TEMPLATE_META[sk]["name"].split("（")[0], out_name)}

    def export_xhs_cards(self, jid, out_dir=None, skin=None):
        """一键导出小红书/B站 3:4 多图套图（1080x1440，自动拆成封面页 + 章节页 + 纪念尾页）。"""
        from PIL import Image, ImageDraw
        entry = self.get_journal(jid)
        if not entry:
            return {"ok": False, "note": "未找到该页手帐"}
        sk = skin if (skin in SKIN_PALETTES) else (entry.get("skin") if entry.get("skin") in SKIN_PALETTES else "a1")
        pal = SKIN_PALETTES[sk]
        W, H = 1080, 1440
        max_y = H - 118  # 严守底部安全区，绝不压盖页码和落款

        f_big = self._load_font("dotgothic16.ttf" if sk == "b1" else "lxgw-marker-gothic.ttf", 48)
        f_sec = self._load_font("lxgw-marker-gothic.ttf", 30)
        f_body = self._load_font("lxgw-wenkai.ttf", 28)
        f_sm = self._load_font("lxgw-wenkai.ttf", 22)

        base_dir = out_dir or os.path.join(os.path.expanduser("~"), "Desktop")
        if not os.path.isdir(base_dir):
            base_dir = self.dir
        ts_s = datetime.now().strftime("%Y%m%d_%H%M%S")
        folder = os.path.join(base_dir, "POYO_小红书套图_%s_%s" % (_safe_slug(entry.get("title") or jid), ts_s))
        os.makedirs(folder, exist_ok=True)

        chapters = entry.get("chapters") or [
            {"title": "今日高能瞬间", "summary": "", "dialog": [{"role": "assistant", "text": h} for h in (entry.get("highlights") or [])[:4]],
             "image": (entry.get("images") or [""])[0]}
        ]
        saved = []
        total_pages = 1 + len(chapters[:4]) + 1

        def new_page(page_no):
            im = Image.new("RGB", (W, H), pal["outer"])
            d = ImageDraw.Draw(im)
            x0, cw = self._draw_skin_backdrop(im, d, W, H, pal)
            d.text((x0 + cw - 92, H - 84), "%02d / %02d" % (page_no, total_pages), fill=pal["muted"], font=f_sm)
            d.text((x0, H - 84), "POYO 陪看手帐 · %s" % SKIN_TEMPLATE_META[sk]["name"].split("（")[0], fill=pal["muted"], font=f_sm)
            return im, d, x0, cw

        # Page 1: Cover Card
        im1, d1, x0, cw = new_page(1)
        y = 110
        d1.rounded_rectangle([x0, y, x0 + 250, y + 48], radius=24, fill=pal["tag_bg"])
        _draw_paw(d1, x0 + 28, y + 24, 14, pal["tag_fg"])
        d1.text((x0 + 52, y + 10), "POYO 陪看日记", fill=pal["tag_fg"], font=f_sm)
        y += 80
        cov_title = _strip_emoji_boxes(entry.get("title") or "") or "陪看小手帐"
        for ln in self._wrap_text(d1, cov_title, f_big, cw)[:2]:
            d1.text((x0, y), ln, fill=pal["ink"], font=f_big)
            y += 64
        y += 14
        d1.text((x0, y), (entry.get("created_at") or "") + "  ·  共 %d 幕高能章节" % len(chapters[:4]), fill=pal["muted"], font=f_sm)
        y += 56
        imgs = entry.get("images") or []
        if imgs:
            pw, ph = cw, int(cw * 9 / 16)
            im_cov = self._load_thumb_fit(imgs[0], pw, ph)
            if im_cov:
                d1.rounded_rectangle([x0 - 6, y - 6, x0 + pw + 6, y + ph + 6], radius=16, fill=pal["border"])
                im1.paste(im_cov, (x0, y))
                y += ph + 44
        for hi, hl in enumerate((entry.get("highlights") or [])[:3], 1):
            for ln in self._wrap_text(d1, "%d. %s" % (hi, hl), f_body, cw - 12):
                if y + 40 > max_y:
                    break
                d1.text((x0, y), ln, fill=pal["ink"], font=f_body)
                y += 40
            y += 10
            if y + 40 > max_y:
                break
        p1 = os.path.join(folder, "01_封面.png")
        im1.save(p1, format="PNG", optimize=True)
        saved.append(p1)

        # Chapter Cards
        for ci, ch in enumerate(chapters[:4], 1):
            imc, dc, x0, cw = new_page(ci + 1)
            y = 104
            dc.rounded_rectangle([x0, y, x0 + 180, y + 44], radius=22, fill=pal["accent"])
            dc.text((x0 + 24, y + 8), "SCENE %02d" % ci, fill="#ffffff" if not pal["dark"] else "#161822", font=f_sm)
            y += 68
            ch_title = _strip_emoji_boxes(ch.get("title") or "") or ("第 %d 幕" % ci)
            for tln in self._wrap_text(dc, ch_title, f_big, cw)[:2]:
                dc.text((x0, y), tln, fill=pal["ink"], font=f_big)
                y += 62
            y += 12
            c_img = ch.get("image") or (imgs[ci] if ci < len(imgs) else "")
            if c_img:
                pw, ph = cw, int(cw * 9 / 16)
                imf = self._load_thumb_fit(c_img, pw, ph)
                if imf:
                    dc.rounded_rectangle([x0 - 5, y - 5, x0 + pw + 5, y + ph + 5], radius=14, fill=pal["border"])
                    imc.paste(imf, (x0, y))
                    y += ph + 34
            for dm in (ch.get("dialog") or [])[:4]:
                is_u = dm.get("role") == "user"
                ls = self._wrap_text(dc, dm.get("text") or "", f_body, cw - 154)
                bh = len(ls) * 38 + 26
                if y + bh > max_y:
                    break
                bx = (x0 + 60) if is_u else x0
                bw = cw - 60
                dc.rounded_rectangle([bx, y, bx + bw, y + bh], radius=18, fill=pal["user_bg"] if is_u else pal["bot_bg"], outline=pal["border"], width=2)
                dc.text((bx + 18, y + 10), "我:" if is_u else "POYO:", fill=pal["accent"], font=f_sm)
                ty = y + 12
                for li, ln in enumerate(ls):
                    dc.text((bx + (84 if li == 0 else 20), ty), ln, fill=pal["ink"], font=f_body)
                    ty += 38
                y += bh + 18
            pc = os.path.join(folder, "%02d_章节%d.png" % (ci + 1, ci))
            imc.save(pc, format="PNG", optimize=True)
            saved.append(pc)

        # Final Closing Card
        imf, df, x0, cw = new_page(total_pages)
        y = 180
        _draw_paw(df, W // 2, y, 42, pal["accent"])
        y += 96
        df.text((x0, y), "POYO 陪看纪念碎碎念", fill=pal["accent"], font=f_sec)
        y += 58
        cl_ls = self._wrap_text(df, "“" + (entry.get("closing") or "") + "”", f_big, cw - 48)[:6]
        bh = len(cl_ls) * 64 + 60
        df.rounded_rectangle([x0, y, x0 + cw, y + bh], radius=24, fill=pal["quote_bg"], outline=pal["quote_border"], width=3)
        cy = y + 30
        for ln in cl_ls:
            df.text((x0 + 26, cy), ln, fill=pal["quote_fg"], font=f_big)
            cy += 64
        y += bh + 48
        for pm in (entry.get("pending_memories") or [])[:2]:
            p_ls = self._wrap_text(df, "记忆精华：" + (pm.get("text") or ""), f_body, cw - 44)[:3]
            ph = len(p_ls) * 38 + 30
            if y + ph > max_y:
                break
            df.rounded_rectangle([x0, y, x0 + cw, y + ph], radius=16, fill=pal["accent_soft"], outline=pal["border"], width=2)
            py = y + 14
            for ln in p_ls:
                df.text((x0 + 22, py), ln, fill=pal["ink"], font=f_body)
                py += 38
            y += ph + 18
        pf = os.path.join(folder, "%02d_纪念尾页.png" % total_pages)
        imf.save(pf, format="PNG", optimize=True)
        saved.append(pf)
        return {"ok": True, "folder": folder, "files": saved, "count": len(saved),
                "note": "已导出 %d 张小红书 3:4 套图到桌面文件夹！" % len(saved)}
