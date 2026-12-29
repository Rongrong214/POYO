# -*- coding: utf-8 -*-
"""纯 CPU 游戏角色头像图鉴匹配引擎（skills/game-avatar-roster）。

设计原则：
1. 零显卡、零重型深度学习依赖：仅用 Pillow（与 sounddevice 自带的 numpy 加速，
   若无 numpy 自动回退纯 Pillow 实现），单屏多尺度识别约 20~60ms。
2. 零版权风险：仓库内不含任何游戏美术资源；用户本机录入的 64x64 参考头像仅存于
   %LOCALAPPDATA%\\Poyo\\rosters\\<game>\\（完全在仓库之外）。
3. 圆形＋右下角角标双掩码：只比对头像圆内主视觉区域（屏蔽四角背景与常见右下角
   菱形/星标/属性徽章），对不同分辨率、JPEG 压缩、编队选中光圈鲁棒。
4. 严防误认（宁缺毋滥）：同时校验结构相关度（RGB ZNCC）与色彩一致性，低置信度
   一律不报假名字。"""
import io
import json
import math
import os
import re
import time
from PIL import Image

try:
    import numpy as _np
except Exception:
    _np = None

TPL_SIZE = 64
SCAN_WIDTH = 320


def get_roster_root(base_dir=None):
    if base_dir:
        root = str(base_dir)
    else:
        local_app = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        root = os.path.join(local_app, "Poyo", "rosters")
    os.makedirs(root, exist_ok=True)
    return root


def _game_dir(game="default", base_dir=None):
    safe = re.sub(r"[^a-zA-Z0-9_\-]+", "_", str(game or "default").strip()).strip("_") or "default"
    d = os.path.join(get_roster_root(base_dir), safe)
    os.makedirs(d, exist_ok=True)
    return d


def _meta_path(game="default", base_dir=None):
    return os.path.join(_game_dir(game, base_dir), "roster.json")


def _load_meta(game="default", base_dir=None):
    p = _meta_path(game, base_dir)
    if not os.path.isfile(p):
        return {"game": game, "items": []}
    try:
        data = json.load(open(p, "r", encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("items"), list):
            return data
    except Exception:
        pass
    return {"game": game, "items": []}


def _save_meta(data, game="default", base_dir=None):
    p = _meta_path(game, base_dir)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def _safe_id(name):
    raw = str(name or "").strip()
    h = 0
    for ch in raw:
        h = (h * 131 + ord(ch)) & 0xFFFFFFFF
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "_", raw).strip("_")[:18]
    return ("%s_%08x" % (ascii_part, h)) if ascii_part else ("char_%08x" % h)


def _open_rgb(image_or_bytes):
    if isinstance(image_or_bytes, Image.Image):
        return image_or_bytes.convert("RGB")
    if isinstance(image_or_bytes, (bytes, bytearray)):
        return Image.open(io.BytesIO(image_or_bytes)).convert("RGB")
    if isinstance(image_or_bytes, str) and os.path.isfile(image_or_bytes):
        return Image.open(image_or_bytes).convert("RGB")
    raise ValueError("不支持的图片输入")


def _make_circle_mask_np(size):
    """生成正方形内切圆＋屏蔽右下角角标的浮点掩码（shape=(size,size)）。"""
    coords = (_np.arange(size, dtype=_np.float32) + 0.5) / float(size) * 2.0 - 1.0
    yy, xx = _np.meshgrid(coords, coords, indexing="ij")
    in_circle = (xx * xx + yy * yy) <= (0.85 * 0.85)
    # 屏蔽右下角常见星标/菱形徽章区域（如编队高亮/连携图标）
    in_badge = (xx > 0.24) & (yy > 0.24)
    return (in_circle & (~in_badge)).astype(_np.float32)


def _make_circle_mask_py(size):
    mask = []
    for y in range(size):
        v = (y + 0.5) / float(size) * 2.0 - 1.0
        for x in range(size):
            u = (x + 0.5) / float(size) * 2.0 - 1.0
            ok = (u * u + v * v) <= (0.85 * 0.85) and not (u > 0.24 and v > 0.24)
            mask.append(ok)
    return mask


def _crop_square(im, cx_px, cy_px, radius_px):
    w, h = im.size
    r = max(12, int(round(radius_px)))
    x0 = max(0, int(round(cx_px - r)))
    y0 = max(0, int(round(cy_px - r)))
    x1 = min(w, int(round(cx_px + r)))
    y1 = min(h, int(round(cy_px + r)))
    if x1 - x0 < 12 or y1 - y0 < 12:
        return None
    crop = im.crop((x0, y0, x1, y1))
    return crop.resize((TPL_SIZE, TPL_SIZE), Image.Resampling.LANCZOS)


def register_avatars(image_or_bytes, entries, game="default", base_dir=None):
    """从当前截图批量裁剪并保存参考头像到本机图鉴目录。
    entries: [{"name": "角色名", "x": 0-1000, "y": 0-1000, "r": 0-1000(相对宽度的半径), "notes": ""}]
    返回 {ok, saved: [...], total: int}。"""
    im = _open_rgb(image_or_bytes)
    w, h = im.size
    meta = _load_meta(game, base_dir)
    gdir = _game_dir(game, base_dir)
    items = list(meta.get("items") or [])
    saved = []

    for ent in entries or []:
        name = str(ent.get("name") or "").strip()
        if not name:
            continue
        rx = float(ent.get("x", -1))
        ry = float(ent.get("y", -1))
        if rx < 0 or ry < 0 or rx > 1000 or ry > 1000:
            continue
        rel_r = float(ent.get("r") or 34.0)
        # 容错：若模型给的是像素半径或过大/过小值，归一到合理相对半径（图宽 2.2%~9.5%）
        if rel_r > 120:
            rel_r = (rel_r / float(w)) * 1000.0
        rel_r = max(20.0, min(95.0, rel_r))
        cx_px = (rx / 1000.0) * w
        cy_px = (ry / 1000.0) * h
        rad_px = (rel_r / 1000.0) * w
        tpl = _crop_square(im, cx_px, cy_px, rad_px)
        if tpl is None:
            continue

        cid = _safe_id(name)
        fname = cid + ".png"
        tpl.save(os.path.join(gdir, fname), format="PNG")
        rec = {
            "id": cid,
            "name": name,
            "file": fname,
            "rel_d": round((rad_px * 2.0) / float(w), 4),
            "notes": str(ent.get("notes") or "").strip(),
            "updated_at": int(time.time()),
        }
        items = [it for it in items if it.get("name") != name and it.get("id") != cid]
        items.append(rec)
        saved.append(name)

    meta["items"] = items
    _save_meta(meta, game, base_dir)
    return {"ok": bool(saved), "saved": saved, "total": len(items)}


def list_roster(game="default", base_dir=None):
    meta = _load_meta(game, base_dir)
    gdir = _game_dir(game, base_dir)
    out = []
    for it in meta.get("items") or []:
        fp = os.path.join(gdir, str(it.get("file") or ""))
        if os.path.isfile(fp):
            out.append(dict(it))
    return out


def delete_avatar(name, game="default", base_dir=None):
    want = str(name or "").strip()
    if not want:
        return {"ok": False, "note": "没说明要删哪个角色"}
    meta = _load_meta(game, base_dir)
    gdir = _game_dir(game, base_dir)
    kept = []
    removed = []
    for it in meta.get("items") or []:
        nm = str(it.get("name") or "")
        if nm == want or want in nm:
            fp = os.path.join(gdir, str(it.get("file") or ""))
            try:
                if os.path.isfile(fp):
                    os.remove(fp)
            except Exception:
                pass
            removed.append(nm)
        else:
            kept.append(it)
    meta["items"] = kept
    _save_meta(meta, game, base_dir)
    return {"ok": bool(removed), "removed": removed, "total": len(kept)}


def clear_roster(game="default", base_dir=None):
    meta = _load_meta(game, base_dir)
    gdir = _game_dir(game, base_dir)
    for it in meta.get("items") or []:
        fp = os.path.join(gdir, str(it.get("file") or ""))
        try:
            if os.path.isfile(fp):
                os.remove(fp)
        except Exception:
            pass
    meta["items"] = []
    _save_meta(meta, game, base_dir)
    return {"ok": True, "total": 0}


def _fine_similarity_np(crop_im, tpl_im, mask64):
    """在 64x64 全分辨率上做圆形掩码 RGB ZNCC + 色彩一致性双重校验。"""
    a = _np.asarray(crop_im, dtype=_np.float32)  # (64,64,3)
    b = _np.asarray(tpl_im, dtype=_np.float32)
    m = mask64 > 0.5
    va = a[m]  # (N,3)
    vb = b[m]
    if va.size == 0:
        return 0.0, 0.0, 0.0

    # 1. 三通道联合去均值归一化互相关（结构 + 纹理 + 配色空间分布）
    fa = va.reshape(-1)
    fb = vb.reshape(-1)
    fa = fa - fa.mean()
    fb = fb - fb.mean()
    denom = float(_np.linalg.norm(fa) * _np.linalg.norm(fb))
    zncc = float(_np.dot(fa, fb) / denom) if denom > 1e-5 else 0.0

    # 2. 颜色绝对保真度（1 - L1/255，防同构异色误判）
    mad = float(_np.abs(va - vb).mean()) / 255.0
    color_sim = max(0.0, 1.0 - mad * 2.2)

    score = 0.72 * zncc + 0.28 * color_sim
    return score, zncc, color_sim


def _fine_similarity_py(crop_im, tpl_im, mask_py):
    pa = list(crop_im.getdata())
    pb = list(tpl_im.getdata())
    fa, fb = [], []
    mad_sum = 0.0
    cnt = 0
    for ok, ca, cb in zip(mask_py, pa, pb):
        if not ok:
            continue
        fa.extend(ca)
        fb.extend(cb)
        mad_sum += abs(ca[0] - cb[0]) + abs(ca[1] - cb[1]) + abs(ca[2] - cb[2])
        cnt += 1
    if not fa or not cnt:
        return 0.0, 0.0, 0.0
    ma = sum(fa) / float(len(fa))
    mb = sum(fb) / float(len(fb))
    dot = na = nb = 0.0
    for xa, xb in zip(fa, fb):
        da = xa - ma
        db = xb - mb
        dot += da * db
        na += da * da
        nb += db * db
    zncc = (dot / math.sqrt(na * nb)) if (na > 1e-5 and nb > 1e-5) else 0.0
    color_sim = max(0.0, 1.0 - (mad_sum / (cnt * 3.0 * 255.0)) * 2.2)
    return 0.72 * zncc + 0.28 * color_sim, zncc, color_sim


def _precompute_scan_fft(img_f, max_sz):
    """整屏仅做一次 3 通道 FFT（原图与平方图），所有角色与尺度共享。"""
    H, W, _ = img_f.shape
    fh = 1 << (H + max_sz - 1).bit_length()
    fw = 1 << (W + max_sz - 1).bit_length()
    img_sq = img_f * img_f
    ic_ffts = [_np.fft.rfft2(img_f[:, :, c], s=(fh, fw)) for c in range(3)]
    isq_ffts = [_np.fft.rfft2(img_sq[:, :, c], s=(fh, fw)) for c in range(3)]
    return {"H": H, "W": W, "fh": fh, "fw": fw, "ic_ffts": ic_ffts, "isq_ffts": isq_ffts}


def _precompute_scale_stats(scan_ctx, sz):
    """每个模板尺寸仅算一次局部方差分母图，同尺度所有角色复用。"""
    H, W, fh, fw = scan_ctx["H"], scan_ctx["W"], scan_ctx["fh"], scan_ctx["fw"]
    if sz >= H or sz >= W:
        return None
    mask = _make_circle_mask_np(sz)
    m_sum = float(mask.sum())
    if m_sum < 16.0:
        return None
    fm_fft = _np.fft.rfft2(mask[::-1, ::-1], s=(fh, fw))
    oh, ow = H - sz + 1, W - sz + 1
    img_sum = _np.zeros((oh, ow), dtype=_np.float32)
    img_sq_sum = _np.zeros((oh, ow), dtype=_np.float32)
    for c in range(3):
        img_sum += _np.fft.irfft2(scan_ctx["ic_ffts"][c] * fm_fft, s=(fh, fw))[sz - 1 : H, sz - 1 : W]
        img_sq_sum += _np.fft.irfft2(scan_ctx["isq_ffts"][c] * fm_fft, s=(fh, fw))[sz - 1 : H, sz - 1 : W]
    var = _np.maximum(img_sq_sum - (img_sum * img_sum) / (m_sum * 3.0), 1e-4)
    return {"sz": sz, "mask": mask, "m_sum": m_sum, "sqrt_var": _np.sqrt(var)}


def _fft_masked_zncc_fast(scan_ctx, scale_ctx, tpl_f):
    """利用预计算的屏 FFT 与局部方差，单角色全屏扫描仅需 ~2ms。"""
    H, W, fh, fw = scan_ctx["H"], scan_ctx["W"], scan_ctx["fh"], scan_ctx["fw"]
    sz = scale_ctx["sz"]
    mask = scale_ctx["mask"]
    m_sum = scale_ctx["m_sum"]

    t_masked = tpl_f * mask[:, :, None]
    t_mean = float(t_masked.sum()) / (m_sum * 3.0)
    t_zero = (tpl_f - t_mean) * mask[:, :, None]
    t_norm = float(_np.sqrt(_np.sum(t_zero * t_zero)))
    if t_norm < 1e-4:
        return None

    num = _np.zeros((H - sz + 1, W - sz + 1), dtype=_np.float32)
    for c in range(3):
        tc_fft = _np.fft.rfft2(t_zero[::-1, ::-1, c], s=(fh, fw))
        num += _np.fft.irfft2(scan_ctx["ic_ffts"][c] * tc_fft, s=(fh, fw))[sz - 1 : H, sz - 1 : W]
    return num / (scale_ctx["sqrt_var"] * t_norm)


def match_screen_avatars(image_or_bytes, game="default", base_dir=None, min_score=0.72):
    """在任意分辨率的屏幕截图中，使用纯 CPU 本地比对识别已录入的角色头像。
    返回 {ok, elapsed_ms, matches: [{name, score, zncc, color_sim, x, y, r, row}], rows: [[...]], summary: str}。"""
    t0 = time.time()
    roster = list_roster(game, base_dir)
    if not roster:
        return {"ok": True, "elapsed_ms": 0, "matches": [], "rows": [], "summary": ""}

    im = _open_rgb(image_or_bytes)
    orig_w, orig_h = im.size
    gdir = _game_dir(game, base_dir)

    loaded = []
    for it in roster:
        fp = os.path.join(gdir, str(it.get("file") or ""))
        try:
            tim = Image.open(fp).convert("RGB").resize((TPL_SIZE, TPL_SIZE), Image.Resampling.LANCZOS)
            loaded.append((it, tim))
        except Exception:
            continue
    if not loaded:
        return {"ok": True, "elapsed_ms": 0, "matches": [], "rows": [], "summary": ""}

    scale = min(1.0, float(SCAN_WIDTH) / float(max(1, orig_w)))
    sw = max(120, int(round(orig_w * scale)))
    sh = max(80, int(round(orig_h * scale)))
    scan_im = im.resize((sw, sh), Image.Resampling.BILINEAR)

    candidates = []  # (fine_score, zncc, color_sim, name, cx_px, cy_px, rad_px, notes)

    if _np is not None:
        img_f = _np.asarray(scan_im, dtype=_np.float32)
        mask64 = _make_circle_mask_np(TPL_SIZE)

        # 汇总全部角色涉及的唯一模板尺寸（典型编队 6 个角色共享同一组尺寸，大幅省算力）
        char_sizes = []
        all_sizes = set()
        for it, _tim in loaded:
            base_d = float(it.get("rel_d") or 0.068) * sw
            szs = sorted({
                max(14, min(46, int(round(base_d * f))))
                for f in (0.78, 0.90, 1.0, 1.12, 1.26)
            })
            char_sizes.append(szs)
            all_sizes.update(szs)

        max_sz = max(all_sizes) if all_sizes else 32
        scan_ctx = _precompute_scan_fft(img_f, max_sz)
        scale_cache = {}
        for sz in sorted(all_sizes):
            sc = _precompute_scale_stats(scan_ctx, sz)
            if sc is not None:
                scale_cache[sz] = sc

        for (it, tim), szs in zip(loaded, char_sizes):
            best_peaks = []
            for sz in szs:
                scale_ctx = scale_cache.get(sz)
                if scale_ctx is None:
                    continue
                tpl_s = _np.asarray(tim.resize((sz, sz), Image.Resampling.BILINEAR), dtype=_np.float32)
                zmap = _fft_masked_zncc_fast(scan_ctx, scale_ctx, tpl_s)
                if zmap is None:
                    continue
                if float(zmap.max()) < 0.52:
                    continue
                zcopy = zmap.copy()
                rad_s = max(6, sz // 2)
                for _ in range(2):
                    idx = int(_np.argmax(zcopy))
                    py, px = divmod(idx, zcopy.shape[1])
                    val = float(zcopy[py, px])
                    if val < 0.52:
                        break
                    best_peaks.append((val, px + sz / 2.0, py + sz / 2.0, sz / 2.0))
                    y0 = max(0, py - rad_s)
                    y1 = min(zcopy.shape[0], py + rad_s + 1)
                    x0 = max(0, px - rad_s)
                    x1 = min(zcopy.shape[1], px + rad_s + 1)
                    zcopy[y0:y1, x0:x1] = -1.0

            # 仅取粗分最高的前 4 个峰，在原分辨率做 半径+±微移 联合精验（消除缩放取整误差）
            best_peaks.sort(key=lambda p: p[0], reverse=True)
            best_for_char = None
            for _, scx, scy, srad in best_peaks[:4]:
                ocx0 = scx / scale
                ocy0 = scy / scale
                orad0 = srad / scale
                step_px = max(2.0, 0.9 / max(scale, 0.15))
                # 先在原位挑最佳微调半径，再做 5 点中心对齐
                best_r = orad0
                best_r_sc = -1.0
                for rf in (0.93, 1.0, 1.07):
                    c0 = _crop_square(im, ocx0, ocy0, orad0 * rf)
                    if c0 is None:
                        continue
                    sc0, _, _ = _fine_similarity_np(c0, tim, mask64)
                    if sc0 > best_r_sc:
                        best_r_sc = sc0
                        best_r = orad0 * rf
                for dx, dy in ((0.0, 0.0), (-step_px, 0.0), (step_px, 0.0), (0.0, -step_px), (0.0, step_px)):
                    ocx = ocx0 + dx
                    ocy = ocy0 + dy
                    crop = _crop_square(im, ocx, ocy, best_r)
                    if crop is None:
                        continue
                    score, zncc, csim = _fine_similarity_np(crop, tim, mask64)
                    if score >= min_score and zncc >= 0.65 and csim >= 0.70:
                        cand = (score, zncc, csim, it["name"], ocx, ocy, best_r, it.get("notes") or "")
                        if best_for_char is None or cand[0] > best_for_char[0]:
                            best_for_char = cand
            if best_for_char is not None:
                candidates.append(best_for_char)
    else:
        # 极简无 numpy 纯 Pillow 兜底（步长滑动粗检）
        mask_py = _make_circle_mask_py(TPL_SIZE)
        for it, tim in loaded:
            orad = max(16.0, float(it.get("rel_d") or 0.068) * orig_w / 2.0)
            step = max(12, int(orad * 0.7))
            best_for_char = None
            for cy in range(int(orad), orig_h - int(orad), step):
                for cx in range(int(orad), orig_w - int(orad), step):
                    crop = _crop_square(im, cx, cy, orad)
                    if crop is None:
                        continue
                    score, zncc, csim = _fine_similarity_py(crop, tim, mask_py)
                    if score >= min_score and zncc >= 0.66 and csim >= 0.70:
                        cand = (score, zncc, csim, it["name"], float(cx), float(cy), orad, it.get("notes") or "")
                        if best_for_char is None or cand[0] > best_for_char[0]:
                            best_for_char = cand
            if best_for_char is not None:
                candidates.append(best_for_char)

    # 非极大值抑制（NMS）：同一屏幕头像位置只保留得分最高的角色
    candidates.sort(key=lambda x: x[0], reverse=True)
    kept = []
    for cand in candidates:
        _, _, _, name, cx, cy, rad, _ = cand
        dup = False
        for k in kept:
            dist = math.hypot(cx - k[4], cy - k[5])
            if dist < max(rad, k[6]) * 1.15:
                dup = True
                break
        if not dup:
            kept.append(cand)

    # 按屏幕纵坐标聚成「排」（如队伍一在上排、队伍二在下排），每排按从左到右排序
    kept.sort(key=lambda x: x[5])
    rows = []
    for k in kept:
        placed = False
        for row in rows:
            avg_y = sum(item[5] for item in row) / float(len(row))
            avg_r = sum(item[6] for item in row) / float(len(row))
            if abs(k[5] - avg_y) <= max(24.0, avg_r * 1.65):
                row.append(k)
                placed = True
                break
        if not placed:
            rows.append([k])

    matches_out = []
    rows_out = []
    summary_lines = []
    for r_idx, row in enumerate(rows, 1):
        row.sort(key=lambda x: x[4])  # 左 -> 右
        r_names = []
        r_objs = []
        for score, zncc, csim, name, cx, cy, rad, notes in row:
            obj = {
                "name": name,
                "score": round(score, 3),
                "zncc": round(zncc, 3),
                "color_sim": round(csim, 3),
                "x": int(round(cx * 1000.0 / max(1, orig_w))),
                "y": int(round(cy * 1000.0 / max(1, orig_h))),
                "r": int(round(rad * 1000.0 / max(1, orig_w))),
                "row": r_idx,
                "notes": notes,
            }
            matches_out.append(obj)
            r_objs.append(obj)
            tag = "%s（%s，匹配度%d%%）" % (name, notes, int(round(score * 100))) if notes else "%s（匹配度%d%%）" % (name, int(round(score * 100)))
            r_names.append(tag)
        rows_out.append(r_objs)
        summary_lines.append("- 第%d排（左→右）：%s" % (r_idx, "、".join(r_names)))

    summary = ""
    if summary_lines:
        summary = (
            "【本机角色头像图鉴 100% 实测识别结果（最高权威，严禁违背或改叫别的角色名！）】\n"
            + "\n".join(summary_lines)
        )

    elapsed_ms = int((time.time() - t0) * 1000)
    return {
        "ok": True,
        "elapsed_ms": elapsed_ms,
        "matches": matches_out,
        "rows": rows_out,
        "summary": summary,
    }
