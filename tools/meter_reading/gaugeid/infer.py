# -*- coding: utf-8 -*-
"""从 OCR 记号 + 图像几何推断仪表档案：刻度链、量程、单位、表型、读数坐标系。

核心思路（不依赖任何固定量程表）
--------------------------------
1. 刻度数字近似共圆 -> 圆拟合给出转轴；
2. 数字按绕转轴的极角排序，寻找**角度单调 + 数值单调 + 半径一致 + 每度斜率一致**
   的最长子序列，这就是刻度链——不是“最大数字”；
3. 量程端点默认取链的首末标签；只有当刻度环检测独立确认“刻度比标签更长”，
   且标签角间距足够均匀时，才按整格外推到弧端点，并记录外推误差；
4. 读数坐标系（frame）由“刻度链 + 量程端点”反解得到，不再依赖脆弱的刻度线检测。
"""
from __future__ import division

import math

import cv2
import numpy as np

from . import geometry
from . import imageio
from . import tokens as tk


def _odd(v):
    v = int(round(v))
    return v if v % 2 == 1 else v + 1


def _median(v):
    return float(np.median(v)) if len(v) else None


def build_candidates(ocr_tokens):
    """把 OCR 结果分成“数字候选（含拆分）”“单位候选”“其它文字”。"""
    numbers, units, others = [], [], []
    for tok in ocr_tokens:
        info = tk.kind_of(tok)
        row = dict(tok)
        row.update({k: v for k, v in info.items() if k != "text"})
        if info["kind"] == "number":
            numbers.append(row)
            for part in tk.number_splits(tok):
                p = dict(tok)
                p.update(part)
                p["kind"] = "number"
                p["split"] = True
                numbers.append(p)
        elif info["kind"] == "unit":
            units.append(row)
        else:
            others.append(row)
    return numbers, units, others


def _pivot_from_labels(numbers, img_w):
    pts = [(n["cx"], n["cy"]) for n in numbers]
    if len(pts) < 3:
        return None
    fit = geometry.ransac_circle(pts, tol=max(4.0, 0.012 * img_w), iters=800,
                                 min_span=25.0, max_radius_frac=3.0, img_w=img_w)
    if fit is None:
        return None
    inl = sorted(set(fit["inliers"]))
    fit["inlier_tokens"] = [numbers[i]["text"] for i in inl]
    fit["median_radius"] = _median([math.hypot(numbers[i]["cx"] - fit["center"][0],
                                               numbers[i]["cy"] - fit["center"][1]) for i in inl])
    return fit


def _chain_score(seq, slope_limit=2.4, minimum_span=32.):
    """seq: [(value, angle, radius, token)] 已按角度连续。"""
    if len(seq) < 2:
        return None
    vals = [s[0] for s in seq]
    ups = all(vals[i] < vals[i + 1] for i in range(len(vals) - 1))
    downs = all(vals[i] > vals[i + 1] for i in range(len(vals) - 1))
    if not (ups or downs):
        return None
    direction = "cw" if ups else "ccw"
    angles = [s[1] for s in seq]
    dangs = [angles[i + 1] - angles[i] for i in range(len(angles) - 1)]
    if min(dangs) < 1.2:
        return None
    span = angles[-1] - angles[0]
    if span < minimum_span or span > 350.0:
        return None
    radii = [s[2] for s in seq]
    cv_r = float(np.std(radii) / (np.mean(radii) + 1e-6))
    if cv_r > 0.14:
        return None
    slopes = [abs(vals[i + 1] - vals[i]) / dangs[i] for i in range(len(dangs))]
    if min(slopes) <= 0:
        return None
    slope_ratio = max(slopes) / min(slopes)
    if slope_ratio > slope_limit:
        return None
    diffs = [abs(vals[i + 1] - vals[i]) for i in range(len(vals) - 1)]
    step = float(np.median(diffs))
    gap_cv = float(np.std(dangs) / (np.mean(dangs) + 1e-6)) if len(dangs) > 1 else 0.0
    ocr = float(np.mean([s[3].get("score", 0.0) for s in seq]))
    split_penalty = 0.06 * sum(1 for s in seq if s[3].get("split"))
    score = (3.2 * math.log(len(seq), 2) + 0.022 * span + 0.9 * (1.0 - min(cv_r, 0.2) / 0.2) +
             0.55 * (1.0 - min(slope_ratio - 1.0, 1.5) / 1.5) + 0.35 * ocr - split_penalty)
    return {"score": float(score), "direction": direction, "span_deg": float(span),
            "cv_radius": cv_r, "slope_ratio": float(slope_ratio), "step": step,
            "gap_cv": gap_cv, "ocr_mean": ocr, "min_gap_deg": float(min(dangs))}


def select_chain(numbers, pivot, slope_limit=2.4, minimum_span=32.):
    """按角度排序后做束搜索（允许跳过坏候选），选最优刻度链。

    为什么不是“连续角度窗口”：同一标签会被多个 OCR 变体识别，也会出现
    “30 读成 3”“40/50 粘成 4050”这类坏候选。束搜索可以在保持角度单调、
    数值单调、每度斜率一致的前提下跳过它们，而不是被一个坏点截断。
    """
    cx, cy = pivot
    cand = []
    for n in numbers:
        dx, dy = n["cx"] - cx, n["cy"] - cy
        cand.append({"value": float(n["value"]), "angle": geometry.angle_deg(cy, cx, n["cy"], n["cx"]),
                     "radius": float(math.hypot(dx, dy)), "token": n})
    if len(cand) < 2:
        return None, []
    cand.sort(key=lambda c: (c["angle"], -c["token"].get("score", 0.0)))

    def admissible(seq, c):
        last = seq[-1]
        if c["angle"] - last["angle"] < 1.2:
            return False
        if len(seq) >= 2:
            rising = seq[-1]["value"] > seq[-2]["value"]
        else:
            rising = c["value"] > last["value"]
        if rising and c["value"] <= last["value"]:
            return False
        if (not rising) and c["value"] >= last["value"]:
            return False
        if len(seq) >= 2:
            s_prev = abs(seq[-1]["value"] - seq[-2]["value"]) / (seq[-1]["angle"] - seq[-2]["angle"])
            s_new = abs(c["value"] - last["value"]) / (c["angle"] - last["angle"])
            hi, lo = max(s_prev, s_new), min(s_prev, s_new)
            if lo <= 0 or hi / lo > max(2.6,slope_limit):
                return False
        rs = [s["radius"] for s in seq] + [c["radius"]]
        if float(np.std(rs) / (np.mean(rs) + 1e-6)) > 0.14:
            return False
        return True

    beam = [([], 0.0)]
    K = 40
    for c in cand:
        nxt = []
        for seq, sc in beam:
            if not seq or admissible(seq, c):
                nxt.append((seq + [c], sc + c["token"].get("score", 0.0)))
            nxt.append((seq, sc))
        nxt.sort(key=lambda s: (len(s[0]), s[1]), reverse=True)
        beam = nxt[:K]

    results = []
    seen = set()
    for seq, _ in beam:
        if len(seq) < 2:
            continue
        scored = _chain_score([(s["value"], s["angle"], s["radius"], s["token"]) for s in seq],slope_limit=slope_limit,minimum_span=minimum_span)
        if scored is None:
            continue
        key = tuple(sorted(s["token"]["text"] for s in seq))
        if key in seen:
            continue
        seen.add(key)
        scored.update(key=key, seq=seq)
        results.append(scored)
    results.sort(key=lambda r: -r["score"])
    if not results:
        return None, []
    best = results[0]
    alts = [r for r in results[1:] if not set(r["key"]) & set(best["key"])][:3]
    return best, alts


# ---------------------------------------------------------------- 刻度环（可选）

def _ring_curve(bh, pivot, r, n_ang=720):
    angs = np.radians(np.arange(0.0, 360.0, 360.0 / n_ang))
    X = (pivot[0] + r * np.cos(angs)).astype(np.float32).reshape(1, -1)
    Y = (pivot[1] + r * np.sin(angs)).astype(np.float32).reshape(1, -1)
    vals = cv2.remap(bh, X, Y, cv2.INTER_LINEAR).ravel()
    cov = (vals > 26).astype(np.float32)
    k = np.ones(13) / 13.0
    ext = np.concatenate([cov[-30:], cov, cov[:30]])
    return np.convolve(ext, k, mode="same")[30:-30]


def _longest_run(prof, thr):
    on = prof > thr
    n = len(on)
    if on.all():
        return 0, n
    best = (0, 0)
    for i in range(n):
        if on[i] and not on[i - 1]:
            L = 0
            while L < n and on[(i + L) % n]:
                L += 1
            if L > best[1]:
                best = (i, L)
    return best


def detect_tick_arc(bh, pivot, r_label, label_angles, min_span_deg=40.0):
    """在标签外侧寻找“最像一段圆弧”的半径；只用于旁证，不用于读数坐标系。"""
    best = None
    for r in np.arange(0.92, 1.85, 0.04) * r_label:
        prof = _ring_curve(bh, pivot, float(r))
        base = float(np.median(prof))
        p95 = float(np.percentile(prof, 95))
        contrast = p95 - base
        if contrast < 0.15:
            continue
        thr = base + 0.35 * contrast
        i, L = _longest_run(prof, thr)
        if L < 20:
            continue
        span = L * 0.5
        a0 = i * 0.5
        inside = sum(1 for a in label_angles if geometry._within_arc(a0, (a0 + span) % 360, a, tol=6.0))
        if inside < max(2, len(label_angles) - 1):
            continue
        score = contrast * min(span, 130.0) * (inside / max(1, len(label_angles)))
        if best is None or score > best["score"]:
            best = {"score": float(score), "radius_px": float(r), "start_deg": a0,
                    "end_deg": (a0 + span) % 360.0, "span_deg": float(span),
                    "contrast": float(contrast), "labels_inside": int(inside),
                    "source": "ring_scan"}
    return best


# ---------------------------------------------------------------- 量程与外推

def _snap(value, step):
    cand = round(value / step) * step
    return float(cand), abs(float(cand) - value)


def infer_range(chain, arc, decimals, pointer_hint=None):
    """刻度链 + 刻度弧/指针位置 -> 量程端点、来源、置信度、外推诊断。"""
    seq = chain["seq"]
    direction = chain["direction"]
    anchors = sorted([(s["angle"], s["value"]) for s in seq])
    a_first, v_first = anchors[0]
    a_last, v_last = anchors[-1]
    gaps = [anchors[i + 1][0] - anchors[i][0] for i in range(len(anchors) - 1)]
    gap_med = float(np.median(gaps)) if gaps else 0.0
    step = abs(chain["step"]) or abs(v_last - v_first) or 1.0
    if direction == "ccw":
        # 内部统一为“角度增大 -> 数值增大”，输出前翻回真实数值。
        anchors = [(a, -v) for a, v in anchors]
        v_first, v_last = -v_first, -v_last
    kind = "linear"
    if len(anchors) >= 3:
        fit = np.polyfit([a for a, _ in anchors], [v for _, v in anchors], 1)
        resid = max(abs(np.polyval(fit, a) - v) for a, v in anchors)
        if resid > max(0.25 * step, 0.02 * abs(v_last - v_first)):
            kind = "piecewise"

    lower, upper = v_first, v_last
    source = "labels_only"
    warnings = []
    conf = min(1.0, 0.42 + 0.10 * len(anchors)) * (1.0 - min(0.5, chain["cv_radius"] / 0.28)) \
        * (1.0 - min(0.35, (chain["slope_ratio"] - 1.0) / 3.0))
    ext = {"arc_present": bool(arc and arc.get("start_deg") is not None)}
    incomplete = True
    m_lo = (anchors[1][1] - anchors[0][1]) / (anchors[1][0] - anchors[0][0])
    m_hi = (anchors[-1][1] - anchors[-2][1]) / (anchors[-1][0] - anchors[-2][0])
    uniform = chain["gap_cv"] <= 0.12

    def try_lower(a_end, why):
        nonlocal lower, source, incomplete
        k = (a_first - a_end) / gap_med if gap_med else 0.0
        if not (0.30 <= k <= 1.75):
            return False
        v = anchors[0][1] + m_lo * (a_end - anchors[0][0])
        snapped, err = _snap(v, step)
        ext["lower_raw"] = round(float(v), 3)
        ext["lower_gap_fraction"] = round(float(k), 3)
        if err > 0.5 * step:
            warnings.append("lower extrapolation off the label grid")
            return False
        if abs(snapped - lower) < 1e-9:
            return False  # 外推结果与已有端点相同，不算“扩展”
        lower = snapped
        source = why
        incomplete = False
        ext["lower_snap_error"] = round(float(err), 3)
        return True

    def try_upper(a_end, why):
        nonlocal upper, source, incomplete
        k = (a_end - a_last) / gap_med if gap_med else 0.0
        if not (0.30 <= k <= 1.75):
            return False
        v = anchors[-1][1] + m_hi * (a_end - anchors[-1][0])
        snapped, err = _snap(v, step)
        ext["upper_raw"] = round(float(v), 3)
        ext["upper_gap_fraction"] = round(float(k), 3)
        if err > 0.5 * step:
            warnings.append("upper extrapolation off the label grid")
            return False
        if abs(snapped - upper) < 1e-9:
            return False
        upper = snapped
        source = why
        incomplete = False
        ext["upper_snap_error"] = round(float(err), 3)
        return True

    if not uniform:
        warnings.append("label gaps not uniform (perspective?); extrapolation restricted")
        conf = min(conf, 0.55)

    if arc and arc.get("start_deg") is not None and len(anchors) >= 2 and gap_med > 0 and uniform:
        a0 = geometry.unwrap_near(arc["start_deg"], a_first)
        a1 = geometry.unwrap_near(arc["end_deg"], a_last)
        if a1 <= a0:
            a1 += 360.0
        try_lower(a0, "arc_extrapolated")
        try_upper(a1, "arc_extrapolated")
        if source == "arc_extrapolated":
            conf = min(conf, 0.80)
    elif len(anchors) < 2:
        warnings.append("fewer than two labels; range not inferred")

    # 指针停在刻度链之外时，它是“刻度比标签更长”的直接证据：
    # 指针与首标签相差几个标签间隔，就说明刻度向外多出几格。
    # 只用于下端：现场表多为断电零位，指针落在下止点；上端不据指针外推，
    # 避免把“指针指在某一刻度上”误当成满量程。
    if source == "labels_only" and pointer_hint and pointer_hint.get("angle_deg") is not None and gap_med > 0 \
            and pointer_hint.get("confident", True):
        pa = geometry.unwrap_near(pointer_hint["angle_deg"], a_first)
        if pa < a_first - 0.30 * gap_med:
            if try_lower(pa, "pointer_extrapolated"):
                warnings.append("lower endpoint inferred from pointer outside the label chain; "
                                "this assumes the pointer rests on the scale stop, not that it reads zero")
                conf = min(conf, 0.72)

    if direction == "ccw":
        lo_n, hi_n = lower, upper
        lower, upper = -upper, -lower
    else:
        lo_n, hi_n = lower, upper
    if lower > upper:
        lower, upper = upper, lower
    if source == "labels_only":
        warnings.append("range endpoints taken from printed labels; scale may extend beyond them")

    # 反解读数坐标系（锚点此时仍在“数值随角度增大”的空间）
    frame = _frame_from_anchors(anchors, lo_n, hi_n, kind, direction)
    return {
        "range_min": 0.0 if abs(lower) < 1e-9 else float(lower),
        "range_max": float(upper),
        "range_source": source,
        "range_confidence": round(float(max(0.0, min(0.95, conf if source != "labels_only"
                                                       else min(conf, 0.62)))), 3),
        "range_incomplete": bool(incomplete),
        "mapping_kind": kind,
        "label_step": float(step),
        "coverage": round(float(min(1.0, chain["span_deg"] / max(arc.get("span_deg", chain["span_deg"]) if arc else chain["span_deg"], 1e-6))), 3),
        "anchors": [{"angle": round(float(a), 3), "value": round(float(v if direction == "cw" else -v), 6)}
                    for a, v in anchors],
        "extrapolation": ext,
        "frame": frame,
        "range_candidates": _range_candidates(v_first, v_last, step, direction, gap_med, anchors),
        "warnings": warnings,
        "decimals": int(decimals),
    }


def _range_candidates(v_first, v_last, step, direction, gap_med, anchors):
    """给人工确认用的端点候选（不改动自动结论）。"""
    out = []
    los = []
    for k in range(0, 3):
        v = v_first - k * step
        if v < -1e-9:
            continue
        reasons = ["first_printed_label"] if k == 0 else ["step_extended_%d" % k]
        score = 0.55 - 0.10 * k
        if abs(v) < 1e-9:
            score += 0.10
            reasons.append("zero_is_common_start")
        los.append({"value": float(v), "score": round(score, 3), "reasons": reasons})
    his = []
    for k in range(0, 3):
        v = v_last + k * step
        reasons = ["last_printed_label"] if k == 0 else ["step_extended_%d" % k]
        his.append({"value": float(v), "score": round(0.55 - 0.10 * k, 3), "reasons": reasons})
    for lo in los:
        for hi in his:
            if hi["value"] <= lo["value"]:
                continue
            out.append({"range_min": lo["value"], "range_max": hi["value"],
                        "score": round((lo["score"] + hi["score"]) / 2.0, 3),
                        "reasons": lo["reasons"] + hi["reasons"]})
    out.sort(key=lambda c: -c["score"])
    return out[:6]


def _frame_from_anchors(anchors, lower, upper, kind, direction):
    """由标签锚点反推 range_min/range_max 对应的角度，得到读数坐标系。

    合理性检查：坐标系跨度必须与标签跨度同量级（1.15~3.2 倍），否则说明
    端点外推或转轴不可信，宁可不给坐标系，也不要给出错误的读数基准。
    """
    if len(anchors) < 2:
        return None
    angs = [a for a, _ in anchors]
    vals = [v for _, v in anchors]
    label_span = angs[-1] - angs[0]
    s_lo = (vals[1] - vals[0]) / (angs[1] - angs[0])
    s_hi = (vals[-1] - vals[-2]) / (angs[-1] - angs[-2])
    a_lo = angs[0] + (lower - vals[0]) / s_lo if abs(s_lo) > 1e-9 else angs[0]
    a_hi = angs[-1] + (upper - vals[-1]) / s_hi if abs(s_hi) > 1e-9 else angs[-1]
    if a_hi <= a_lo:
        a_hi += 360.0
    span = a_hi - a_lo
    if span <= 0 or span > 350:
        return None
    if label_span > 0 and not (0.95 <= span / label_span <= 3.2):
        return None
    return {"start_deg": float(a_lo % 360.0), "end_deg": float(a_hi % 360.0),
            "span_deg": float(span), "source": "labels_and_range",
            "anchor_offsets_deg": [round(float(a - a_lo), 3) for a in angs],
            "anchor_values": [round(float(v if direction == "cw" else -v), 6) for v in vals]}


def infer_unit_type(units, others, numbers):
    fams = {}
    for u in units:
        fams.setdefault(u["family"], []).append(u)
    pick = None
    if fams:
        ranked = sorted(fams.items(), key=lambda kv: (-len(kv[1]), -max(u["score"] for u in kv[1])))
        fam, toks = ranked[0]
        best = max(toks, key=lambda u: u["score"])
        pick = {"unit": best["unit"], "family": fam, "family_label": tk.UNIT_TABLE[best["unit"]][1],
                "confidence": round(min(0.99, 0.55 + 0.12 * len(toks) + 0.1 * best["score"]), 3),
                "evidence": [{"text": u["text"], "score": u["score"], "cx": u["cx"], "cy": u["cy"]} for u in toks],
                "alternatives": [{"unit": t[0]["unit"], "family": f, "n": len(t)} for f, t in ranked[1:]]}
    else:
        pick = {"unit": None, "family": "unknown", "family_label": "未知", "confidence": 0.0,
                "evidence": [], "alternatives": []}
    mult = None
    for o in others:
        m = tk.find_multiplier(o["text"])
        if m:
            mult = {"factor": m, "text": o["text"], "confidence": 0.7}
            break
    model = None
    for o in others:
        if o.get("kind") == "model":
            model = {"code": o["text"], "fuzzy": bool(o.get("fuzzy")), "score": o.get("score")}
            break
    return {"unit": pick, "multiplier": mult, "model": model}


# ---------------------------------------------------------------- 主入口

def analyze(img_bgr, ocr_tokens, img_sha256=None, ocr_meta=None):
    gray = imageio.to_gray(img_bgr)
    h, w = gray.shape
    numbers, units, others = build_candidates(ocr_tokens)
    diag = {"image_size": [int(w), int(h)], "n_numbers": len(numbers), "n_units": len(units),
            "n_other": len(others), "ocr": ocr_meta or {}}
    warnings = []
    k = _odd(max(7, 0.03 * max(h, w)))
    bh = imageio.blackhat(gray, kernel=k)
    diag["blackhat_kernel"] = k

    fit = _pivot_from_labels(numbers, w)
    fields = {"labels": [], "chain": None, "arc": None, "warnings": warnings,
              "pivot": None, "radius_px": None, "range": None, "unit": None, "multiplier": None,
              "model": None, "non_scale_text": [], "alternative_chains": []}
    if fit is None:
        warnings.append("fewer than three numeric labels; scale not inferred")
        diag["pivot_source"] = "none"
    else:
        pivot = tuple(fit["center"])
        r_label = fit["median_radius"]
        diag["pivot_source"] = "label_circle"
        diag["pivot"] = [round(pivot[0], 2), round(pivot[1], 2)]
        diag["label_circle"] = {kk: (round(vv, 3) if isinstance(vv, float) else vv)
                                for kk, vv in fit.items() if kk not in ("inliers",)}
        fields["pivot"] = [float(pivot[0]), float(pivot[1])]
        fields["radius_px"] = float(1.12 * r_label)
        chain, alts = select_chain(numbers, pivot)
        if chain is not None:
            fields["chain"] = {kk: vv for kk, vv in chain.items() if kk != "seq"}
            fields["chain"]["tokens"] = [s["token"]["text"] for s in chain["seq"]]
            fields["labels"] = [{
                "text": s["token"]["text"],
                "value": round(float(s["value"]), 6),
                "angle_deg": round(float(s["angle"]), 3),
                "radius_px": round(float(s["radius"]), 2),
                "score": s["token"].get("score"),
                "box": s["token"].get("quad"),
                "origin": "ocr_split" if s["token"].get("split") else "ocr",
            } for s in chain["seq"]]
            decimals = max([s["token"].get("decimals", 0) for s in chain["seq"]] or [0])
            label_angles = [s["angle"] for s in chain["seq"]]
            arc = detect_tick_arc(bh, pivot, r_label, label_angles)
            diag["tick_arc"] = arc
            if arc is None:
                warnings.append("tick ring not confirmed; range not extrapolated from ticks")
            gap_med = float(np.median([label_angles[i + 1] - label_angles[i]
                                       for i in range(len(label_angles) - 1)])) if len(label_angles) > 1 else 0.0
            pad = max(25.0, 1.7 * gap_med)
            ptr_hint = geometry.detect_pointer(gray, bh, pivot, min(label_angles) - pad,
                                               max(label_angles) + pad, 1.12 * r_label, work_scale=2.0)
            ptr_hint["confident"] = bool(ptr_hint.get("source", "").startswith("line") and
                                         (ptr_hint.get("support_frac") or 0.0) >= 0.35)
            diag["pointer_for_range"] = {k: v for k, v in ptr_hint.items() if k != "radial"}
            rr = infer_range(chain, arc, decimals,
                             pointer_hint=ptr_hint if ptr_hint.get("angle_deg") is not None else None)
            # 标签贴近裁剪边界时，量程可能被裁掉，不能把“标签首末”当成真实端点
            edge_touch = False
            for s in chain["seq"]:
                q = s["token"].get("quad") or []
                if not q:
                    continue
                xs = [p[0] for p in q]
                ys = [p[1] for p in q]
                if min(xs) <= 0.03 * w or max(xs) >= 0.97 * w or min(ys) <= 0.03 * h or max(ys) >= 0.97 * h:
                    edge_touch = True
            if edge_touch:
                warnings.append("label near crop edge; scale may be truncated by the crop")
                rr["range_incomplete"] = True
                rr["crop_truncation_suspected"] = True
            fields["range"] = rr
            fields["arc"] = {"start_deg": rr["frame"]["start_deg"] if rr.get("frame") else None,
                             "end_deg": rr["frame"]["end_deg"] if rr.get("frame") else None,
                             "span_deg": rr["frame"]["span_deg"] if rr.get("frame") else None,
                             "source": "labels_and_range",
                             "observed_tick_arc": arc}
            warnings.extend(rr["warnings"])
            fields["alternative_chains"] = [
                {"tokens": [s["token"]["text"] for s in a["seq"]], "score": round(a["score"], 3),
                 "span_deg": round(a["span_deg"], 1)} for a in alts]
            if alts and alts[0]["score"] > 0.88 * chain["score"] and not (set(alts[0]["key"]) & set(chain["key"])):
                warnings.append("multiple_scale_chain_candidates")
        else:
            warnings.append("no monotone radial scale chain found")
            fields["range"] = {"range_min": None, "range_max": None, "range_source": "unknown",
                               "range_confidence": 0.0, "range_incomplete": True,
                               "warnings": ["no_scale_chain"]}
            fields["arc"] = {"start_deg": None, "end_deg": None, "span_deg": None,
                             "source": "none", "observed_tick_arc": None}

    ut = infer_unit_type(units, others, numbers)
    fields["unit"] = ut["unit"]
    fields["multiplier"] = ut["multiplier"]
    fields["model"] = ut["model"]
    if ut["unit"]["unit"] is None:
        warnings.append("unit_not_detected")
    if ut["unit"].get("alternatives"):
        warnings.append("multiple_units_present")
    fields["non_scale_text"] = [{"text": o["text"], "kind": o.get("kind"), "score": o.get("score"),
                                 "cx": o["cx"], "cy": o["cy"]} for o in others]
    fields["warnings"] = sorted(set(warnings))
    diag["warnings"] = fields["warnings"]

    have_unit = ut["unit"]["unit"] is not None
    rng = fields["range"] or {}
    have_range = rng.get("range_max") is not None
    if have_unit and have_range and not rng.get("range_incomplete"):
        state = "suggested"
    elif have_unit or have_range:
        state = "uncertain"
    else:
        state = "unreadable"
    fields["state"] = state
    return fields, diag
