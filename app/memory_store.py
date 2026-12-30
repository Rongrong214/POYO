# -*- coding: utf-8 -*-
"""分主题长期记忆管理器（POYO v1.1）。

设计原则（2026-12-29 /grill-me 定稿）：
1. 本地根目录 memory/ 文件夹按主题存独立 .md 文件（global.md / work.md / game.md / 自定义）+ index.json，
   人眼可直接编辑，天然适配网盘分文件无损同步，整目录 .gitignore 绝不误传开源仓库。
2. 首次启动自动将旧版 memory.txt 无损迁移至 memory/global.md。
3. 召回策略：global 必带 ＋ 按前台进程/关键词自动挂载 1~2 个相关主题 ＋ 手动钉选/开关，
   严格封顶总注入字数（默认 750 字）省 Token。
4. 防膨胀策略：每条支持 [pin] 置顶锁（永不被压缩）；单主题非置顶条数 >= 30 时给出
   needs_compress 提示，先预览再由用户确认合并，绝不静默删记忆。"""
import json
import os
import re
import threading
import time
from datetime import datetime

DEFAULT_TOPICS = [
    {
        "id": "global",
        "name": "全局偏好",
        "icon": "🌟",
        "enabled": True,
        "always_on": True,
        "pinned": True,
        "processes": [],
        "keywords": [],
    },
    {
        "id": "work",
        "name": "工作与公文",
        "icon": "📝",
        "enabled": True,
        "always_on": False,
        "pinned": False,
        "processes": ["wps.exe", "winword.exe", "et.exe", "excel.exe", "powerpnt.exe", "code.exe", "notion.exe"],
        "keywords": ["公文", "排版", "汇报", "文档", "通知", "总结", "WPS", "Word", "简历", "邮件", "PPT", "Excel", "周报"],
    },
    {
        "id": "game",
        "name": "游戏陪玩",
        "icon": "🎮",
        "enabled": True,
        "always_on": False,
        "pinned": False,
        "processes": ["client-win64-shipping.exe", "wuthering waves.exe", "yuanshen.exe", "starrail.exe", "zenlesszonezero.exe"],
        "keywords": ["鸣潮", "声骸", "配队", "共鸣", "抽卡", "爱弥斯", "守岸人", "今汐", "长离", "剧情", "副本", "深塔", "陪玩", "游戏", "漂泊者", "玩家", "主角", "角色", "过场", "技能", "大招"],
    },
    {
        "id": "daily",
        "name": "日常与兴趣",
        "icon": "🫧",
        "enabled": True,
        "always_on": False,
        "pinned": False,
        "processes": [],
        "keywords": ["喝水", "电影", "动漫", "番剧", "音乐", "美食", "穿搭", "旅行", "提醒", "习惯", "小红书", "B站"],
    },
]

_LINE_RE = re.compile(
    r"^\s*-\s*(?:\[(\d{4}-\d{2}-\d{2})\]\s*)?(?:(\[pin\])\s*)?(.*)$",
    re.IGNORECASE,
)


def parse_memory_lines(md_text):
    """解析主题 .md 里的条目列表，返回 [{'text','date','pinned'}]。"""
    items = []
    for raw in str(md_text or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        m = _LINE_RE.match(raw)
        if m:
            dt = (m.group(1) or "").strip()
            pinned = bool(m.group(2))
            txt = (m.group(3) or "").strip()
        else:
            dt, pinned, txt = "", False, s
        if txt:
            items.append({"text": txt, "date": dt, "pinned": pinned})
    return items


def format_memory_md(topic_name, items):
    lines = ["# POYO 记忆主题：%s" % (topic_name or "记忆"), ""]
    today = datetime.now().strftime("%Y-%m-%d")
    for it in items:
        txt = str(it.get("text") or "").strip().replace("\r", " ").replace("\n", " ")
        if not txt:
            continue
        dt = str(it.get("date") or today).strip()
        pin = " [pin]" if it.get("pinned") else ""
        lines.append("- [%s]%s %s" % (dt, pin, txt))
    return "\n".join(lines) + "\n"


def merge_topic_markdown(local_md, remote_md, topic_name="记忆"):
    """无损按行并集合并两份主题 Markdown 记忆（保留双方新增条目与置顶锁，去重相同正文）。"""
    loc = parse_memory_lines(local_md)
    rem = parse_memory_lines(remote_md)
    by_norm = {}
    order = []

    def _norm(s):
        return re.sub(r"\s+", " ", str(s or "").strip()).lower()

    for src in (loc, rem):
        for it in src:
            k = _norm(it["text"])
            if not k:
                continue
            if k not in by_norm:
                by_norm[k] = dict(it)
                order.append(k)
            else:
                # 若任一端置顶则保留置顶，日期取较新
                if it.get("pinned"):
                    by_norm[k]["pinned"] = True
                if it.get("date", "") > by_norm[k].get("date", ""):
                    by_norm[k]["date"] = it["date"]
    merged = [by_norm[k] for k in order]
    return format_memory_md(topic_name, merged)


class TopicMemoryStore:
    COMPRESS_THRESHOLD = 30

    def __init__(self, root_dir, on_change=None):
        self.root = root_dir
        self.dir = os.path.join(root_dir, "memory")
        self.index_path = os.path.join(self.dir, "index.json")
        self.legacy_path = os.path.join(root_dir, "memory.txt")
        self.on_change = on_change
        self._lock = threading.RLock()
        self._ensure_initialized()

    def _notify(self):
        if callable(self.on_change):
            try:
                self.on_change("memory")
            except Exception:
                pass

    def _topic_path(self, tid):
        safe = re.sub(r"[^a-zA-Z0-9_\-]", "_", str(tid or "global")).strip("_") or "global"
        return os.path.join(self.dir, safe + ".md")

    def _replace_retry(self, tmp, path):
        for attempt in range(6):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.015 * (attempt + 1))

    def _write_json_atomic(self, path, data):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.tmp" % (path, threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        self._replace_retry(tmp, path)

    def _write_text_atomic(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = "%s.%d.tmp" % (path, threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        self._replace_retry(tmp, path)

    def _ensure_initialized(self):
        with self._lock:
            os.makedirs(self.dir, exist_ok=True)
            if not os.path.isfile(self.index_path):
                self._write_json_atomic(self.index_path, {"version": 1, "topics": DEFAULT_TOPICS})
            # 首次升级无损迁移旧版 memory.txt -> memory/global.md
            gpath = self._topic_path("global")
            if not os.path.isfile(gpath):
                legacy_items = []
                if os.path.isfile(self.legacy_path):
                    try:
                        with open(self.legacy_path, "r", encoding="utf-8") as f:
                            legacy_items = parse_memory_lines(f.read())
                    except Exception:
                        legacy_items = []
                self._write_text_atomic(gpath, format_memory_md("全局偏好", legacy_items))
            for t in self._load_index():
                tp = self._topic_path(t["id"])
                if not os.path.isfile(tp):
                    self._write_text_atomic(tp, format_memory_md(t.get("name") or t["id"], []))

    def _load_index(self):
        try:
            with open(self.index_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            topics = data.get("topics") if isinstance(data, dict) else None
            if isinstance(topics, list):
                clean = [t for t in topics if isinstance(t, dict) and str(t.get("id") or "").strip()]
                if clean:
                    return clean
        except Exception:
            pass
        return [dict(t) for t in DEFAULT_TOPICS]

    def _save_index(self, topics):
        self._write_json_atomic(self.index_path, {"version": 1, "topics": topics})

    def _read_topic_items(self, tid):
        p = self._topic_path(tid)
        if not os.path.isfile(p):
            return []
        try:
            with open(p, "r", encoding="utf-8") as f:
                return parse_memory_lines(f.read())
        except Exception:
            return []

    def _write_topic_items(self, tid, name, items):
        self._write_text_atomic(self._topic_path(tid), format_memory_md(name, items))
        # 同步写一份扁平 memory.txt 兼容旧逻辑（仅同步 global + 置顶条目，绝不含密钥）
        if tid == "global":
            try:
                lines = ["# POYO 记忆卡（已升级至 memory/ 分主题目录，本文件自动镜像全局偏好）"]
                for it in items:
                    lines.append("- " + it["text"])
                self._write_text_atomic(self.legacy_path, "\n".join(lines) + "\n")
            except Exception:
                pass
        self._notify()

    def list_topics(self):
        with self._lock:
            topics = self._load_index()
            out = []
            for t in topics:
                items = self._read_topic_items(t["id"])
                non_pinned = sum(1 for x in items if not x.get("pinned"))
                row = dict(t)
                row["items"] = items
                row["count"] = len(items)
                row["pinned_count"] = len(items) - non_pinned
                row["needs_compress"] = non_pinned >= self.COMPRESS_THRESHOLD
                out.append(row)
            return out

    def create_topic(self, name, icon="📌", keywords=None, topic_id=None):
        nm = str(name or "").strip()[:24]
        if not nm:
            return {"ok": False, "note": "主题名不能为空"}
        with self._lock:
            topics = self._load_index()
            slug = ""
            if topic_id is not None and str(topic_id).strip():
                slug = re.sub(r"[^a-zA-Z0-9_\-]+", "_", str(topic_id).strip()).strip("_").lower()[:32]
            if not slug:
                slug = re.sub(r"[^a-zA-Z0-9]+", "_", nm).strip("_").lower()
            if not slug:
                slug = "topic_%d" % int(time.time() % 100000)
            existing = {t["id"] for t in topics}
            base_slug = slug
            n = 2
            while slug in existing:
                slug = "%s_%d" % (base_slug, n)
                n += 1
            kws = [str(k).strip() for k in (keywords or []) if str(k).strip()]
            if nm not in kws:
                kws.append(nm)
            t_obj = {
                "id": slug,
                "name": nm,
                "icon": str(icon or "📌")[:4],
                "enabled": True,
                "always_on": False,
                "pinned": False,
                "processes": [],
                "keywords": kws[:20],
            }
            topics.append(t_obj)
            self._save_index(topics)
            self._write_topic_items(slug, nm, [])
            return {"ok": True, "topic": t_obj, "topics": self.list_topics()}

    def update_topic(self, tid, enabled=None, pinned=None, name=None, keywords=None):
        with self._lock:
            topics = self._load_index()
            hit = None
            for t in topics:
                if t["id"] == tid:
                    hit = t
                    break
            if not hit:
                return {"ok": False, "note": "未找到该记忆主题"}
            if enabled is not None and not hit.get("always_on"):
                hit["enabled"] = bool(enabled)
            if pinned is not None and not hit.get("always_on"):
                hit["pinned"] = bool(pinned)
            if name and str(name).strip():
                hit["name"] = str(name).strip()[:24]
            if isinstance(keywords, list):
                hit["keywords"] = [str(k).strip() for k in keywords if str(k).strip()][:24]
            self._save_index(topics)
            self._notify()
            return {"ok": True, "topics": self.list_topics()}

    def delete_topic(self, tid):
        if tid in ("global",):
            return {"ok": False, "note": "全局偏好主题不可删除"}
        with self._lock:
            topics = self._load_index()
            new_t = [t for t in topics if t["id"] != tid]
            if len(new_t) == len(topics):
                return {"ok": False, "note": "未找到该主题"}
            self._save_index(new_t)
            tp = self._topic_path(tid)
            try:
                if os.path.isfile(tp):
                    os.remove(tp)
            except Exception:
                pass
            self._notify()
            return {"ok": True, "topics": self.list_topics()}

    def guess_topic_for_text(self, text, foreground_proc=""):
        low_txt = str(text or "").lower()
        low_proc = str(foreground_proc or "").lower()
        topics = self._load_index()
        best_id, best_score = "global", 0
        for t in topics:
            if t["id"] == "global" or not t.get("enabled", True):
                continue
            sc = 0
            for kw in (t.get("keywords") or []):
                if kw and str(kw).lower() in low_txt:
                    sc += 2
            if low_proc and low_proc in [str(p).lower() for p in (t.get("processes") or [])]:
                sc += 1
            if sc > best_score:
                best_id, best_score = t["id"], sc
        return best_id

    def add_item(self, text, topic_id=None, pinned=False, foreground_proc=""):
        s = str(text or "").strip().replace("\r", " ").replace("\n", " ")
        if not s:
            return {"ok": False, "note": "记忆内容不能为空"}
        with self._lock:
            topics = self._load_index()
            by_id = {t["id"]: t for t in topics}
            tid = topic_id if (topic_id and topic_id in by_id) else self.guess_topic_for_text(s, foreground_proc)
            if tid not in by_id:
                tid = "global"
            items = self._read_topic_items(tid)
            if any(x["text"].strip() == s for x in items):
                return {"ok": True, "topic_id": tid, "duplicate": True, "note": "这条已经记过啦", "topics": self.list_topics()}
            items.append({
                "text": s,
                "date": datetime.now().strftime("%Y-%m-%d"),
                "pinned": bool(pinned),
            })
            self._write_topic_items(tid, by_id[tid].get("name") or tid, items)
            non_pin = sum(1 for x in items if not x.get("pinned"))
            return {
                "ok": True,
                "topic_id": tid,
                "topic_name": by_id[tid].get("name") or tid,
                "needs_compress": non_pin >= self.COMPRESS_THRESHOLD,
                "note": "已收进「%s」记忆主题" % (by_id[tid].get("name") or tid),
                "topics": self.list_topics(),
            }

    def update_item(self, topic_id, idx, new_text=None, pinned=None):
        if isinstance(idx, bool):
            return {"ok": False, "note": "记忆序号无效"}
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            return {"ok": False, "note": "记忆序号无效"}
        with self._lock:
            topics = self._load_index()
            by_id = {t["id"]: t for t in topics}
            if topic_id not in by_id:
                return {"ok": False, "note": "主题不存在"}
            items = self._read_topic_items(topic_id)
            if idx < 0 or idx >= len(items):
                return {"ok": False, "note": "记忆序号越界"}
            if new_text is not None:
                s = str(new_text).strip().replace("\r", " ").replace("\n", " ")
                if not s:
                    return {"ok": False, "note": "内容不能为空"}
                items[idx]["text"] = s
            if pinned is not None:
                items[idx]["pinned"] = bool(pinned)
            self._write_topic_items(topic_id, by_id[topic_id].get("name") or topic_id, items)
            return {"ok": True, "topics": self.list_topics()}

    def delete_item(self, topic_id, idx):
        if isinstance(idx, bool):
            return {"ok": False, "note": "记忆序号无效"}
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            return {"ok": False, "note": "记忆序号无效"}
        with self._lock:
            topics = self._load_index()
            by_id = {t["id"]: t for t in topics}
            if topic_id not in by_id:
                return {"ok": False, "note": "主题不存在"}
            items = self._read_topic_items(topic_id)
            if idx < 0 or idx >= len(items):
                return {"ok": False, "note": "记忆序号越界"}
            removed = items.pop(idx)
            self._write_topic_items(topic_id, by_id[topic_id].get("name") or topic_id, items)
            return {"ok": True, "removed": removed["text"], "topics": self.list_topics()}

    def move_item(self, src_topic_id, idx, dst_topic_id):
        """将某条记忆从一个主题无损移动到另一个主题（保留日期与 [pin] 置顶状态）。"""
        if isinstance(idx, bool):
            return {"ok": False, "note": "记忆序号无效"}
        try:
            idx = int(idx)
        except (TypeError, ValueError):
            return {"ok": False, "note": "记忆序号无效"}
        if src_topic_id == dst_topic_id:
            return {"ok": True, "note": "已经在当前主题里啦", "topics": self.list_topics()}
        with self._lock:
            topics = self._load_index()
            by_id = {t["id"]: t for t in topics}
            if src_topic_id not in by_id or dst_topic_id not in by_id:
                return {"ok": False, "note": "源主题或目标主题不存在"}
            src_items = self._read_topic_items(src_topic_id)
            if idx < 0 or idx >= len(src_items):
                return {"ok": False, "note": "记忆序号越界"}
            item = src_items.pop(idx)
            dst_items = self._read_topic_items(dst_topic_id)
            if not any(x["text"].strip() == item["text"].strip() for x in dst_items):
                dst_items.append(item)
            self._write_topic_items(src_topic_id, by_id[src_topic_id].get("name") or src_topic_id, src_items)
            self._write_topic_items(dst_topic_id, by_id[dst_topic_id].get("name") or dst_topic_id, dst_items)
            return {
                "ok": True,
                "note": "已移至「%s」主题" % (by_id[dst_topic_id].get("name") or dst_topic_id),
                "topics": self.list_topics(),
            }

    def auto_sort_global(self):
        """一键智能分拣：将 global.md 里明显属于工作/公文、游戏陪玩、日常兴趣的条目自动归入对应主题，
        既释放全局 Token 预算，又完整保留原有日期与置顶标记。"""
        with self._lock:
            topics = self._load_index()
            by_id = {t["id"]: t for t in topics}
            g_items = self._read_topic_items("global")
            kept_global = []
            moved_map = {}
            moved_count = 0
            for it in g_items:
                dst = self.guess_topic_for_text(it["text"])
                if dst != "global" and dst in by_id:
                    moved_map.setdefault(dst, []).append(it)
                    moved_count += 1
                else:
                    kept_global.append(it)
            if not moved_count:
                return {"ok": True, "moved": 0, "note": "全局偏好里的条目都很纯粹，暂无需分拣～", "topics": self.list_topics()}
            self._write_topic_items("global", by_id["global"].get("name") or "全局偏好", kept_global)
            for dst, add_list in moved_map.items():
                dst_items = self._read_topic_items(dst)
                existing = {x["text"].strip() for x in dst_items}
                for it in add_list:
                    if it["text"].strip() not in existing:
                        dst_items.append(it)
                        existing.add(it["text"].strip())
                self._write_topic_items(dst, by_id[dst].get("name") or dst, dst_items)
            return {
                "ok": True,
                "moved": moved_count,
                "note": "已智能分拣 %d 条记忆到对应专业主题（更省 Token！）" % moved_count,
                "topics": self.list_topics(),
            }

    def remove_by_query(self, query):
        q = str(query or "").strip().lower()
        if not q:
            return {"ok": False, "note": "请说明要忘掉哪条记忆"}
        with self._lock:
            topics = self._load_index()
            removed = []
            for t in topics:
                items = self._read_topic_items(t["id"])
                kept = []
                for it in items:
                    if q in it["text"].lower():
                        removed.append(it["text"])
                    else:
                        kept.append(it)
                if len(kept) != len(items):
                    self._write_topic_items(t["id"], t.get("name") or t["id"], kept)
            if not removed:
                return {"ok": False, "note": "各主题记忆里都没找到相关内容"}
            return {"ok": True, "removed": removed, "note": "已忘掉 %d 条相关记忆" % len(removed), "topics": self.list_topics()}

    def preview_compress(self, topic_id, brain=None):
        """生成主题记忆智能压缩合并预览（[pin] 置顶条目 100% 保留不动，绝不静默删数据）。"""
        with self._lock:
            topics = self._load_index()
            by_id = {t["id"]: t for t in topics}
            if topic_id not in by_id:
                return {"ok": False, "note": "未找到该主题"}
            items = self._read_topic_items(topic_id)
        pinned = [x for x in items if x.get("pinned")]
        normal = [x for x in items if not x.get("pinned")]
        if len(normal) < 5:
            return {"ok": False, "note": "该主题普通记忆还不多，暂无需压缩"}

        # 本地先做精确去重；有大脑时请模型归并同类表达
        merged_normal = []
        if brain is not None:
            raw_list = "\n".join("- " + x["text"] for x in normal)
            prompt = (
                "请帮我把下面属于「%s」主题的零碎记忆做去重和同类合并，整理成 8~15 条简洁准确的要点。"
                "规则：1) 每行以「- 」开头，不要其他开场白或结语；2) 保留所有关键人名、数值、习惯，绝不杜撰新信息。\n\n%s"
                % (by_id[topic_id].get("name") or topic_id, raw_list)
            )
            try:
                out = brain.see_and_answer(image_png=None, question=prompt, memory="", context="")
                parsed = parse_memory_lines(out or "")
                if parsed and len(parsed) < len(normal):
                    merged_normal = [{"text": x["text"], "date": datetime.now().strftime("%Y-%m-%d"), "pinned": False} for x in parsed]
            except Exception:
                merged_normal = []
        if not merged_normal:
            seen = set()
            for x in normal:
                k = re.sub(r"[\s，。！？,!.]+", "", x["text"].lower())
                if k not in seen:
                    seen.add(k)
                    merged_normal.append(x)
        return {
            "ok": True,
            "topic_id": topic_id,
            "topic_name": by_id[topic_id].get("name") or topic_id,
            "before_count": len(items),
            "after_count": len(pinned) + len(merged_normal),
            "pinned_kept": [x["text"] for x in pinned],
            "merged_normal": [x["text"] for x in merged_normal],
        }

    def apply_compress(self, topic_id, merged_normal_texts):
        with self._lock:
            topics = self._load_index()
            by_id = {t["id"]: t for t in topics}
            if topic_id not in by_id:
                return {"ok": False, "note": "主题不存在"}
            items = self._read_topic_items(topic_id)
            pinned = [x for x in items if x.get("pinned")]
            today = datetime.now().strftime("%Y-%m-%d")
            new_normal = []
            for t in (merged_normal_texts or []):
                s = str(t or "").strip().replace("\r", " ").replace("\n", " ")
                if s:
                    new_normal.append({"text": s, "date": today, "pinned": False})
            self._write_topic_items(topic_id, by_id[topic_id].get("name") or topic_id, pinned + new_normal)
            return {"ok": True, "note": "已完成合并整理（%d 条置顶记忆原样保留）" % len(pinned), "topics": self.list_topics()}

    def build_prompt_memory(self, foreground_proc="", question="", max_chars=750):
        """按「全局必带 + 进程/关键词自动挂载 1~2 主题 + 手动钉选」拼装记忆文本，严格控字数省 Token。"""
        with self._lock:
            topics = self._load_index()
            low_proc = str(foreground_proc or "").lower()
            low_q = str(question or "").lower()
            selected = []
            scored = []
            for t in topics:
                if not t.get("enabled", True):
                    continue
                if t.get("always_on") or t["id"] == "global":
                    selected.append(t)
                    continue
                if t.get("pinned"):
                    selected.append(t)
                    continue
                sc = 0
                if low_proc and low_proc in [str(p).lower() for p in (t.get("processes") or [])]:
                    sc += 5
                for kw in (t.get("keywords") or []):
                    if kw and str(kw).lower() in low_q:
                        sc += 3
                if sc > 0:
                    scored.append((sc, t))
            scored.sort(key=lambda x: -x[0])
            for _, t in scored[:2]:
                if t not in selected:
                    selected.append(t)

            blocks = []
            used = 0
            for t in selected:
                items = self._read_topic_items(t["id"])
                if not items:
                    continue
                # 置顶优先，其次最近条目
                ordered = [x for x in items if x.get("pinned")] + list(reversed([x for x in items if not x.get("pinned")]))
                hdr = "【%s】" % (t.get("name") or t["id"])
                lines = []
                for it in ordered:
                    ln = "- " + it["text"]
                    if used + len(ln) + len(hdr) + 4 > max_chars:
                        break
                    lines.append(ln)
                    used += len(ln) + 1
                if lines:
                    blocks.append(hdr + "\n" + "\n".join(lines))
                if used >= max_chars - 24:
                    break
            return "\n".join(blocks).strip()
