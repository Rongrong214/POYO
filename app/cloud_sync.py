# -*- coding: utf-8 -*-
"""自带网盘云存档双通道同步引擎（POYO v1.1）。

设计原则（2026-12-29 /grill-me 定稿）：
1. 双通道零服务器：
   - 通道 A（local_folder）：直连电脑里已有的坚果云 / 百度网盘 / 阿里云盘 / OneDrive / iCloud 同步目录；
   - 通道 B（webdav）：纯标准库 urllib WebDAV（坚果云 WebDAV / Alist / 123云盘 / 群晖 NAS / Nextcloud），
     密码严格只读系统用户环境变量 POYO_WEBDAV_PASS，绝不落盘。
2. 绝对零 Key 上云安全红线：
   - 只同步白名单数据：memory/、journals/（配图开关可控）、rosters/、以及严格脱敏后的 profile_sync.json；
   - 严禁上传任何 API Key、WebDAV 密码、logs/、临时缓存。
3. 零静默丢数据冲突策略：
   - memory/*.md 采用按行无损并集合并；
   - 其他并发冲突保留双方并生成 *_conflict_YYYYMMDD_HHMM.* 副本提醒用户。"""
import base64
import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

from app.brain.base import get_api_key
from app import memory_store

FORBIDDEN_KEY_PATTERNS = re.compile(
    r"(api_key|secret|password|token|authorization|AIza[0-9A-Za-z\-_]{20,}|sk-[0-9A-Za-z\-_]{16,})",
    re.IGNORECASE,
)


def _sha256_bytes(data):
    return hashlib.sha256(data or b"").hexdigest()


def sanitize_profile_for_sync(cfg, reminders_list=None):
    """严格白名单脱敏导出可同步配置——绝不包含任何 API Key、密码或本地私有路径。"""
    c = cfg if isinstance(cfg, dict) else {}
    bcfg = c.get("brain") or {}
    provs_clean = {}
    for pname, pval in (bcfg.get("providers") or {}).items():
        if not isinstance(pval, dict):
            continue
        provs_clean[pname] = {
            "base_url": str(pval.get("base_url") or ""),
            "fast_model": str(pval.get("fast_model") or pval.get("model") or ""),
            "deep_model": str(pval.get("deep_model") or ""),
            "vision_model": str(pval.get("vision_model") or ""),
        }
    vcfg = c.get("voice") or {}
    out = {
        "schema": "poyo_profile_sync_v1",
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "ui": dict(c.get("ui") or {}),
        "hotkeys": dict(c.get("hotkeys") or {}),
        "macros": list(c.get("macros") or []),
        "watch": dict(c.get("watch") or {}),
        "voice": {
            "edge_voice": str(vcfg.get("edge_voice") or "zh-CN-XiaoxiaoNeural"),
            "speak": bool(vcfg.get("speak", False)),
            "tts_mode": str(vcfg.get("tts_mode") or "edge"),
            "tts_base_url": str(vcfg.get("tts_base_url") or ""),
            "tts_model": str(vcfg.get("tts_model") or ""),
            "tts_voice": str(vcfg.get("tts_voice") or ""),
        },
        "brain": {
            "provider": str(bcfg.get("provider") or "gemini"),
            "mode": str(bcfg.get("mode") or "auto"),
            "providers": provs_clean,
            "asr": {
                "mode": str(((bcfg.get("asr") or {}).get("mode") or "auto")),
                "base_url": str(((bcfg.get("asr") or {}).get("base_url") or "")),
                "model": str(((bcfg.get("asr") or {}).get("model") or "")),
            },
        },
    }
    if isinstance(reminders_list, list):
        out["reminders"] = reminders_list
    raw = json.dumps(out, ensure_ascii=False, indent=2)
    # 终极熔断：若意外检出任何疑似真实 Key，绝不放行
    if re.search(
        r"(AIza[0-9A-Za-z\-_]{20,}"
        r"|sk-[0-9A-Za-z_\-]{16,}"
        r"|gh[pousr]_[0-9A-Za-z]{20,}"
        r"|AKIA[0-9A-Z]{16}"
        r"|[0-9a-fA-F]{32}\.[0-9A-Za-z]{16}"
        r"|Bearer\s+[A-Za-z0-9\-._~+/]{16,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----)",
        raw,
    ):
        raise ValueError("安全熔断：检测到敏感密钥特征，已中止云存档打包")
    return raw.encode("utf-8")


def _replace_retry(tmp, path):
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.015 * (attempt + 1))


def _safe_join_under(base_dir, rel_subpath):
    """防止云端恶意相对路径（如 ../config.json）逃逸出白名单目录。"""
    if not rel_subpath or "\x00" in rel_subpath:
        return None
    norm = str(rel_subpath).replace("\\", "/").lstrip("/")
    parts = [p for p in norm.split("/") if p]
    if not parts or any(p in (".", "..") or ":" in p for p in parts):
        return None
    abs_base = os.path.abspath(base_dir)
    abs_target = os.path.abspath(os.path.join(abs_base, *parts))
    try:
        if os.path.commonpath([abs_base, abs_target]) != abs_base:
            return None
    except ValueError:
        return None
    return abs_target


class _LocalFolderTransport:
    def __init__(self, folder):
        self.folder = os.path.abspath(folder)
        os.makedirs(self.folder, exist_ok=True)

    def list_files(self):
        out = {}
        for dp, dn, fn in os.walk(self.folder):
            dn[:] = [d for d in dn if not d.startswith(".")]
            for f in fn:
                if f.endswith(".tmp"):
                    continue
                fp = os.path.join(dp, f)
                rel = os.path.relpath(fp, self.folder).replace("\\", "/")
                try:
                    with open(fp, "rb") as fh:
                        out[rel] = _sha256_bytes(fh.read())
                except Exception:
                    pass
        return out

    def get_bytes(self, rel):
        fp = _safe_join_under(self.folder, rel)
        if not fp or not os.path.isfile(fp):
            return None
        with open(fp, "rb") as f:
            return f.read()

    def put_bytes(self, rel, data):
        fp = _safe_join_under(self.folder, rel)
        if not fp:
            raise ValueError("非法同步相对路径: %r" % (rel,))
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        tmp = "%s.%d.tmp" % (fp, threading.get_ident())
        with open(tmp, "wb") as f:
            f.write(data)
        _replace_retry(tmp, fp)


class _WebDAVTransport:
    def __init__(self, base_url, username, password):
        self.base = str(base_url or "").strip().rstrip("/")
        self.user = str(username or "").strip()
        self.pwd = str(password or "").strip()
        token = base64.b64encode(("%s:%s" % (self.user, self.pwd)).encode("utf-8")).decode("ascii")
        self._auth = "Basic " + token

    def _req(self, method, rel_path="", data=None, extra_headers=None, timeout=18):
        clean = str(rel_path or "").lstrip("/")
        quoted = "/".join(urllib.parse.quote(seg) for seg in clean.split("/") if seg)
        url = self.base + ("/" + quoted if quoted else "/")
        headers = {"Authorization": self._auth}
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()

    def _ensure_dir(self, rel_dir):
        parts = [p for p in str(rel_dir or "").strip("/").split("/") if p]
        cur = ""
        for p in parts:
            cur = (cur + "/" + p) if cur else p
            try:
                self._req("MKCOL", cur)
            except urllib.error.HTTPError as e:
                if e.code not in (201, 301, 405, 409):
                    raise
            except Exception:
                pass

    def get_bytes(self, rel):
        try:
            _, data = self._req("GET", rel)
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise

    def put_bytes(self, rel, data):
        parent = os.path.dirname(rel).replace("\\", "/")
        if parent:
            self._ensure_dir(parent)
        self._req("PUT", rel, data=data, extra_headers={"Content-Type": "application/octet-stream"})

    def list_files(self):
        raw = self.get_bytes("manifest.json")
        if not raw:
            return {}
        try:
            d = json.loads(raw.decode("utf-8"))
            return dict(d.get("files") or {}) if isinstance(d, dict) else {}
        except Exception:
            return {}

    def save_manifest(self, files_map):
        payload = json.dumps({
            "schema": "poyo_sync_manifest_v1",
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "files": files_map,
        }, ensure_ascii=False, indent=2).encode("utf-8")
        self.put_bytes("manifest.json", payload)


class CloudSyncManager:
    def __init__(self, root_dir, get_cfg_fn, apply_profile_fn=None, get_reminders_fn=None, rosters_dir=None):
        self.root = root_dir
        self.get_cfg = get_cfg_fn
        self.apply_profile = apply_profile_fn
        self.get_reminders = get_reminders_fn
        self._custom_rosters_dir = rosters_dir
        self.state_path = os.path.join(root_dir, "logs", "cloud_sync_state.json")
        self._lock = threading.Lock()
        self._timer = None
        self.last_status = {
            "ok": True,
            "mode": "off",
            "last_sync_at": "",
            "note": "尚未开启云存档",
            "conflicts": [],
            "pushed": 0,
            "pulled": 0,
            "merged": 0,
        }

    def _sync_cfg(self):
        cfg = self.get_cfg() or {}
        sc = dict(cfg.get("cloud_sync") or {})
        sc.setdefault("mode", "off")
        sc.setdefault("local_folder", "")
        sc.setdefault("webdav_url", "")
        sc.setdefault("webdav_user", "")
        sc.setdefault("webdav_pass_env", "POYO_WEBDAV_PASS")
        sc.setdefault("sync_journal_images", True)
        return sc

    def _load_state(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {"hashes": {}}

    def _save_state(self, st):
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        tmp = "%s.%d.tmp" % (self.state_path, threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False, indent=2)
        _replace_retry(tmp, self.state_path)

    def _rosters_dir(self):
        if self._custom_rosters_dir:
            return self._custom_rosters_dir
        la = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(la, "Poyo", "rosters")

    def _collect_local_files(self, sync_images=True):
        """严格只采集白名单目录文件 + 脱敏 profile_sync.json。"""
        files = {}
        # 1. memory/
        mdir = os.path.join(self.root, "memory")
        if os.path.isdir(mdir):
            for f in os.listdir(mdir):
                if f.endswith(".md") or f in ("index.json", "study_vocab.json"):
                    fp = os.path.join(mdir, f)
                    if os.path.isfile(fp):
                        try:
                            with open(fp, "rb") as fh:
                                files["memory/" + f] = fh.read()
                        except OSError:
                            continue
        # 2. journals/
        jdir = os.path.join(self.root, "journals")
        if os.path.isdir(jdir):
            for dp, _, fn in os.walk(jdir):
                for f in fn:
                    ext = os.path.splitext(f)[1].lower()
                    if ext == ".md" or f == "index.json" or (sync_images and ext in (".jpg", ".jpeg", ".png")):
                        fp = os.path.join(dp, f)
                        rel = "journals/" + os.path.relpath(fp, jdir).replace("\\", "/")
                        try:
                            with open(fp, "rb") as fh:
                                files[rel] = fh.read()
                        except OSError:
                            continue
        # 3. rosters/
        rdir = self._rosters_dir()
        if os.path.isdir(rdir):
            for dp, _, fn in os.walk(rdir):
                for f in fn:
                    fp = os.path.join(dp, f)
                    rel = "rosters/" + os.path.relpath(fp, rdir).replace("\\", "/")
                    try:
                        with open(fp, "rb") as fh:
                            files[rel] = fh.read()
                    except OSError:
                        continue
        # 4. 脱敏 profile_sync.json
        rems = self.get_reminders() if callable(self.get_reminders) else None
        files["profile_sync.json"] = sanitize_profile_for_sync(self.get_cfg(), reminders_list=rems)
        return files

    def _write_local_rel(self, rel, data):
        if rel == "profile_sync.json":
            if callable(self.apply_profile):
                try:
                    self.apply_profile(json.loads(data.decode("utf-8")))
                except Exception:
                    pass
            return
        if rel.startswith("rosters/"):
            target = _safe_join_under(self._rosters_dir(), rel[len("rosters/"):])
        elif rel.startswith("memory/"):
            target = _safe_join_under(os.path.join(self.root, "memory"), rel[len("memory/"):])
        elif rel.startswith("journals/"):
            target = _safe_join_under(os.path.join(self.root, "journals"), rel[len("journals/"):])
        else:
            return
        if not target:
            return
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = "%s.%d.tmp" % (target, threading.get_ident())
        with open(tmp, "wb") as f:
            f.write(data)
        _replace_retry(tmp, target)

    def _make_transport(self, sc):
        mode = str(sc.get("mode") or "off").strip().lower()
        if mode == "local_folder":
            folder = str(sc.get("local_folder") or "").strip()
            if not folder:
                raise ValueError("请先选择一个本地网盘同步文件夹（如坚果云/OneDrive 目录）")
            return mode, _LocalFolderTransport(folder)
        if mode == "webdav":
            url = str(sc.get("webdav_url") or "").strip()
            user = str(sc.get("webdav_user") or "").strip()
            env_name = str(sc.get("webdav_pass_env") or "POYO_WEBDAV_PASS").strip()
            pwd = get_api_key(env_name)
            if not url or not user or not pwd:
                raise ValueError("请先填好 WebDAV 地址、用户名与应用专用密码")
            return mode, _WebDAVTransport(url, user, pwd)
        return "off", None

    def schedule_push(self, delay_s=5.0):
        """防抖 5 秒自动增量推送（仅在已开启云存档时触发）。"""
        sc = self._sync_cfg()
        if str(sc.get("mode") or "off").lower() == "off":
            return
        with self._lock:
            if self._timer is not None:
                try:
                    self._timer.cancel()
                except Exception:
                    pass
            t = threading.Timer(delay_s, self._bg_sync)
            t.daemon = True
            self._timer = t
            t.start()

    def _bg_sync(self):
        try:
            self.sync_now()
        except Exception:
            pass

    def sync_now(self):
        with self._lock:
            sc = self._sync_cfg()
            try:
                mode, tr = self._make_transport(sc)
            except Exception as e:
                self.last_status = {
                    "ok": False, "mode": sc.get("mode") or "off",
                    "last_sync_at": self.last_status.get("last_sync_at") or "",
                    "note": str(e), "conflicts": [], "pushed": 0, "pulled": 0, "merged": 0,
                }
                return dict(self.last_status)
            if mode == "off" or tr is None:
                self.last_status = {
                    "ok": True, "mode": "off", "last_sync_at": "",
                    "note": "云存档未开启", "conflicts": [], "pushed": 0, "pulled": 0, "merged": 0,
                }
                return dict(self.last_status)

            sync_imgs = bool(sc.get("sync_journal_images", True))
            st = self._load_state()
            base_hashes = dict(st.get("hashes") or {})
            try:
                local_files = self._collect_local_files(sync_images=sync_imgs)
                remote_hashes = tr.list_files()
            except Exception as e:
                self.last_status = {
                    "ok": False, "mode": mode,
                    "last_sync_at": self.last_status.get("last_sync_at") or "",
                    "note": "连接云存档失败：" + str(e),
                    "conflicts": [], "pushed": 0, "pulled": 0, "merged": 0,
                }
                return dict(self.last_status)

            all_rels = sorted(set(local_files.keys()) | set(remote_hashes.keys()))
            pushed = pulled = merged = 0
            conflicts = []
            new_hashes = {}
            stamp = datetime.now().strftime("%Y%m%d_%H%M")

            try:
                for rel in all_rels:
                    if rel == "manifest.json":
                        continue
                    if (not sync_imgs) and rel.startswith("journals/") and os.path.splitext(rel)[1].lower() in (".jpg", ".jpeg", ".png"):
                        continue
                    ldata = local_files.get(rel)
                    lh = _sha256_bytes(ldata) if ldata is not None else None
                    rh = remote_hashes.get(rel)
                    bh = base_hashes.get(rel)

                    if lh == rh and lh is not None:
                        new_hashes[rel] = lh
                        continue
                    # 仅本地新增或改动 -> 推送
                    if ldata is not None and (rh is None or rh == bh):
                        tr.put_bytes(rel, ldata)
                        new_hashes[rel] = lh
                        pushed += 1
                        continue
                    # 仅云端新增或改动 -> 拉取
                    if rh is not None and (ldata is None or lh == bh):
                        rdata = tr.get_bytes(rel)
                        if rdata is not None:
                            self._write_local_rel(rel, rdata)
                            new_hashes[rel] = _sha256_bytes(rdata)
                            pulled += 1
                        continue
                    # 双端均改动（并发冲突）-> 绝不静默覆盖！
                    rdata = tr.get_bytes(rel)
                    if rdata is None:
                        tr.put_bytes(rel, ldata)
                        new_hashes[rel] = lh
                        pushed += 1
                        continue
                    if rel.startswith("memory/") and rel.endswith(".md"):
                        # 记忆 Markdown 无损按行并集合并
                        merged_md = memory_store.merge_topic_markdown(
                            ldata.decode("utf-8", errors="replace"),
                            rdata.decode("utf-8", errors="replace"),
                            topic_name=os.path.splitext(os.path.basename(rel))[0],
                        ).encode("utf-8")
                        self._write_local_rel(rel, merged_md)
                        tr.put_bytes(rel, merged_md)
                        new_hashes[rel] = _sha256_bytes(merged_md)
                        merged += 1
                    elif rel == "profile_sync.json" and bh is None:
                        # 新电脑首次接入已有云存档：优先拉取云端已有外观/热键/提醒配置
                        self._write_local_rel(rel, rdata)
                        new_hashes[rel] = _sha256_bytes(rdata)
                        pulled += 1
                    else:
                        # 保留双方：把远端存成 _conflict 副本并保留本地
                        stem, ext = os.path.splitext(rel)
                        c_rel = "%s_conflict_%s%s" % (stem, stamp, ext)
                        self._write_local_rel(c_rel, rdata)
                        tr.put_bytes(c_rel, rdata)
                        tr.put_bytes(rel, ldata)
                        new_hashes[rel] = lh
                        conflicts.append(c_rel)

                if isinstance(tr, _WebDAVTransport):
                    tr.save_manifest(new_hashes)
                self._save_state({"hashes": new_hashes})
            except Exception as e:
                self.last_status = {
                    "ok": False, "mode": mode,
                    "last_sync_at": self.last_status.get("last_sync_at") or "",
                    "note": "云存档同步中断：" + str(e),
                    "conflicts": conflicts, "pushed": pushed, "pulled": pulled, "merged": merged,
                }
                return dict(self.last_status)
            now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            note = "同步完成（上传 %d / 拉取 %d / 合并 %d）" % (pushed, pulled, merged)
            if conflicts:
                note += "，发现 %d 处冲突已保留副本" % len(conflicts)
            self.last_status = {
                "ok": True,
                "mode": mode,
                "last_sync_at": now_s,
                "note": note,
                "conflicts": conflicts,
                "pushed": pushed,
                "pulled": pulled,
                "merged": merged,
            }
            return dict(self.last_status)
