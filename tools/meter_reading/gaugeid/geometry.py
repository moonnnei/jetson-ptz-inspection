# -*- coding: utf-8 -*-
"""通用几何：角度、圆拟合、刻度弧、指针。

这些实现按“弧 + 半径”参数化，不含 6L2 专用角度窗口；同一套代码可服务任意
扇形/圆形指针表，只要表盘上有可分辨的径向刻度。
"""
from __future__ import division

import math

import cv2
import numpy as np


def angle_deg(cy, cx, y, x):
    """图像坐标系（y 向下）：0=右，90=下，180=左，270=上。"""
    return math.degrees(math.atan2(y - cy, x - cx)) % 360.0


def ang_diff(a, b):
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)


def unwrap_near(angle, ref):
    """把 angle 平移到 ref 的 ±180 范围内，便于做连续角度运算。"""
    a = float(angle)
    while a - ref > 180.0:
        a -= 360.0
    while a - ref < -180.0:
        a += 360.0
    return a


def fit_circle_ls(points):
    """Kasa 代数圆拟合。points: Nx2。返回 (cx, cy, r) 或 None。"""
    p = np.asarray(points, float)
    if len(p) < 3:
        return None
    x, y = p[:, 0], p[:, 1]
    a = np.stack([x, y, np.ones_like(x)], 1)
    b = x * x + y * y
    try:
        sol = np.linalg.lstsq(a, b, rcond=-1)[0]
    except np.linalg.LinAlgError:
        return None
    cx, cy = sol[0] / 2.0, sol[1] / 2.0
    r2 = sol[2] + cx * cx + cy * cy
    if not np.isfinite(r2) or r2 <= 0:
        return None
    return float(cx), float(cy), float(math.sqrt(r2))


def ransac_circle(points, tol=6.0, iters=400, min_span=25.0, max_radius_frac=3.0, img_w=None):
    """在候选点里找一条“标签弧”：内点最多、角度跨度够大、半径不过分。"""
    p = np.asarray(points, float)
    n = len(p)
    if n < 3:
        return None
    rng = np.random.RandomState(20261028)
    best = None
    max_r = max_radius_frac * (img_w or 1000.0)
    for _ in range(iters):
        idx = rng.choice(n, 3, replace=False)
        c = fit_circle_ls(p[idx])
        if c is None:
            continue
        cx, cy, r = c
        if not (0.02 * max_r < r < max_r):
            continue
        d = np.abs(np.hypot(p[:, 0] - cx, p[:, 1] - cy) - r)
        inl = d <= tol
        if inl.sum() < 3:
            continue
        angs = np.array([angle_deg(cy, cx, q[1], q[0]) for q in p[inl]])
        span = _cluster_span(angs)
        if span < min_span:
            continue
        score = inl.sum() + span / 90.0 - float(np.mean(d[inl])) / max(tol, 1e-6) * 0.5
        if best is None or score > best["score"]:
            c2 = fit_circle_ls(p[inl])
            if c2 is None:
                continue
            cx, cy, r = c2
            d = np.abs(np.hypot(p[:, 0] - cx, p[:, 1] - cy) - r)
            inl = d <= tol
            best = {"center": [cx, cy], "radius": r, "inliers": np.where(inl)[0].tolist(),
                    "inlier_ratio": float(inl.sum()) / n, "tol": tol, "score": float(score),
                    "residual_px": float(np.mean(d[inl])) if inl.any() else None}
    return best


def _cluster_span(angles):
    """角度集合的最大连续跨度（允许跨 0°）。"""
    a = np.sort(np.asarray(angles, float) % 360.0)
    if len(a) < 2:
        return 0.0
    gaps = np.diff(np.concatenate([a, [a[0] + 360.0]]))
    k = int(np.argmax(gaps))
    span = 360.0 - gaps[k]
    return float(span)


def line_components(bh, thr=22, min_area=8, max_area=600, min_elong=2.0,
                    min_len=5.0, max_len_frac=0.22, max_thickness=7.0):
    """全图短细线段（刻度/文字笔画/指针候选）。不依赖转轴先验。"""
    h, w = bh.shape
    region = (bh > thr).astype(np.uint8)
    n, lab, stats, cent = cv2.connectedComponentsWithStats(region, 8)
    comps = []
    max_len = max_len_frac * min(h, w)
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bhh = int(stats[i, cv2.CC_STAT_HEIGHT])
        if not (min_area <= area <= max_area):
            continue
        if min(bw, bhh) > max_thickness:
            continue
        ys, xs = np.where(lab == i)
        if len(xs) < 5:
            continue
        pts = np.stack([xs, ys], 1).astype(np.float32)
        mean = pts.mean(0)
        try:
            _, sv, vt = np.linalg.svd(pts - mean, full_matrices=False)
        except np.linalg.LinAlgError:
            continue
        elong = float(sv[0] / (sv[1] + 1e-6))
        if elong < min_elong:
            continue
        length = float(np.ptp(np.dot(pts - mean, vt[0])) * 1.0)
        if not (min_len <= length <= max_len):
            continue
        d = vt[0]
        comps.append({"center": [float(mean[0]), float(mean[1])], "dir": [float(d[0]), float(d[1])],
                      "length": length, "elongation": elong, "area": area,
                      "thickness": float(area / max(length, 1e-6))})
    return comps


def _line_intersection(c1, d1, c2, d2):
    cross = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(cross) < 0.2:
        return None, 0.0
    dx, dy = c2[0] - c1[0], c2[1] - c1[1]
    t = (dx * d2[1] - dy * d2[0]) / cross
    return (c1[0] + t * d1[0], c1[1] + t * d1[1]), abs(cross)


def vote_pivot(comps, w, h, region=None, max_comps=140, cell=6.0, max_pairs=12000):
    """短线段两两求交，投票找共同转轴。

    透视投影下“过转轴的直线束”仍然交于转轴的像点，所以这个方法不要求
    表盘正对相机，也不使用固定角度窗口。region=(cx, cy, r) 把投票限制在
    表盘附近，避免背景消失点/桌角把结果拉到画面外。
    """
    sel = sorted(comps, key=lambda c: -c["length"])[:max_comps]
    votes = []
    pairs = 0
    for i in range(len(sel)):
        c1, d1 = sel[i]["center"], sel[i]["dir"]
        for j in range(i + 1, len(sel)):
            pairs += 1
            if pairs > max_pairs:
                break
            c2, d2 = sel[j]["center"], sel[j]["dir"]
            p, align = _line_intersection(c1, d1, c2, d2)
            if p is None:
                continue
            if not (-0.15 * w <= p[0] <= 1.15 * w and -0.15 * h <= p[1] <= 1.15 * h):
                continue
            if region is not None:
                if math.hypot(p[0] - region[0], p[1] - region[1]) > region[2]:
                    continue
            weight = min(sel[i]["length"], sel[j]["length"]) * align
            votes.append((p[0], p[1], weight))
    if len(votes) < 20:
        return None
    grid = {}
    for x, y, wt in votes:
        key = (int(x // cell), int(y // cell))
        g = grid.setdefault(key, [0.0, 0.0, 0.0, 0])
        g[0] += wt
        g[1] += wt * x
        g[2] += wt * y
        g[3] += 1
    best_key = max(grid, key=lambda k: grid[k][0])
    bx, by = best_key
    tmp = [v for v in votes
           if abs(v[0] - (grid[best_key][1] / grid[best_key][0])) < 2 * cell and
           abs(v[1] - (grid[best_key][2] / grid[best_key][0])) < 2 * cell]
    tw = sum(v[2] for v in tmp)
    px = sum(v[0] * v[2] for v in tmp) / tw
    py = sum(v[1] * v[2] for v in tmp) / tw
    return {"center": [float(px), float(py)], "votes": float(tw), "n_votes": len(votes),
            "n_support": len(tmp), "n_candidates": len(sel), "pairs": pairs}


def refine_pivot_ls(comps, pivot, tol=3.0, iterations=3):
    """在投票结果附近，用“到直线距离最小”的最小二乘细化转轴。"""
    cx, cy = pivot
    used = []
    for _ in range(iterations):
        used = []
        for c in comps:
            d = np.array(c["dir"], float)
            v = np.array([cx - c["center"][0], cy - c["center"][1]], float)
            dist = abs(v[0] * d[1] - v[1] * d[0])
            if dist <= tol:
                used.append((c, dist))
        if len(used) < 6:
            return {"center": [float(cx), float(cy)], "n_ticks": len(used), "refined": False}
        N = []
        b = []
        for c, _ in used:
            d = np.array(c["dir"], float)
            n = np.array([-d[1], d[0]])
            N.append(n)
            b.append(float(np.dot(n, np.array(c["center"]))))
        try:
            sol = np.linalg.lstsq(np.array(N), np.array(b), rcond=-1)[0]
        except np.linalg.LinAlgError:
            break
        if not np.all(np.isfinite(sol)):
            break
        cx, cy = float(sol[0]), float(sol[1])
        tol = max(1.6, tol * 0.75)
    return {"center": [float(cx), float(cy)], "n_ticks": len(used), "refined": True}


def polarize(comps, pivot):
    cx, cy = pivot
    for c in comps:
        dx, dy = c["center"][0] - cx, c["center"][1] - cy
        c["radius"] = float(math.hypot(dx, dy))
        c["angle"] = angle_deg(cy, cx, c["center"][1], c["center"][0])
        rad = np.array([dx, dy], float)
        n = np.linalg.norm(rad)
        c["radial_cos"] = float(abs(np.dot(np.array(c["dir"], float), rad / n))) if n > 1e-6 else 0.0
    return comps


def tick_ring(comps, pivot, radial_cos=0.62):
    """按半径分布找刻度环：密度峰值 ±22%。返回环内组件与半径峰值。"""
    polarize(comps, pivot)
    radial = [c for c in comps if c["radial_cos"] >= radial_cos and c["radius"] > 4]
    if len(radial) < 6:
        return [], None
    radii = np.array([c["radius"] for c in radial])
    hist, edges = np.histogram(radii, bins=max(8, int(radii.max() - radii.min() + 1)))
    peak = int(np.argmax(hist))
    r_mode = float(0.5 * (edges[peak] + edges[peak + 1]))
    kept = [c for c in radial if abs(c["radius"] - r_mode) <= 0.22 * r_mode]
    if len(kept) >= 4:
        r_mode = float(np.median([c["radius"] for c in kept]))
    return kept, r_mode


def arc_from_ticks(comps, min_span=30.0, max_gap=9.0, expected_window=None):
    """把刻度角聚成主弧。expected_window=(a0,a1) 时只在该角度邻域内聚合。"""
    if len(comps) < 3:
        return None
    angs = sorted(((c["angle"] % 360.0, i) for i, c in enumerate(comps)))
    best = None
    n = len(angs)
    for start in range(n):
        chain = [angs[start]]
        for k in range(1, n):
            a_prev = chain[-1][0]
            a = angs[(start + k) % n][0]
            gap = (a - a_prev) % 360.0
            if gap > max_gap or gap <= 0:
                break
            chain.append((a, angs[(start + k) % n][1]))
        if len(chain) < 4:
            continue
        span = (chain[-1][0] - chain[0][0]) % 360.0
        score = span + 3.0 * len(chain)
        if expected_window is not None:
            mid = (chain[0][0] + span / 2.0) % 360.0
            if not _within_arc(expected_window[0], expected_window[1], mid, tol=25.0):
                score *= 0.25
        if best is None or score > best[0]:
            best = (score, chain, span)
    if best is None:
        return None
    _, chain, span = best
    gaps = [(chain[i + 1][0] - chain[i][0]) % 360.0 for i in range(len(chain) - 1)]
    med_gap = float(np.median(gaps)) if gaps else 0.0
    pad = 0.5 * med_gap
    return {
        "start_deg": (chain[0][0] - pad) % 360.0,
        "end_deg": (chain[-1][0] + pad) % 360.0,
        "span_deg": float(span + med_gap),
        "tick_angles": [float(a) for a, _ in chain],
        "tick_count": len(chain),
        "median_gap_deg": med_gap,
        "source": "ticks",
        "uniform_gap": bool(gaps and (max(gaps) - min(gaps)) < max(1.5, 0.35 * med_gap)),
    }


def radial_profile(bh, pivot, r_scale, a0, a1, n_angle=360, r_lo=0.12, r_hi=0.72):
    cx, cy = pivot
    angs = np.linspace(a0, a1, n_angle)
    rs = np.arange(r_lo * r_scale, r_hi * r_scale, 0.7)
    if len(rs) < 3:
        rs = np.linspace(r_lo * r_scale, r_hi * r_scale, 8)
    prof = np.empty(n_angle, np.float32)
    for i, a in enumerate(angs):
        ar = math.radians(float(a))
        xs = cx + rs * math.cos(ar)
        ys = cy + rs * math.sin(ar)
        xs = np.clip(xs, 0, bh.shape[1] - 1.001)
        ys = np.clip(ys, 0, bh.shape[0] - 1.001)
        prof[i] = float(cv2.remap(bh, xs.astype(np.float32).reshape(1, -1),
                                  ys.astype(np.float32).reshape(1, -1),
                                  cv2.INTER_LINEAR).mean())
    sm = np.convolve(prof, np.ones(5) / 5.0, mode="same")
    i = int(np.argmax(sm))
    peak = float(sm[i])
    med = float(np.median(sm))
    prom = peak - med
    step = (a1 - a0) / (n_angle - 1)
    angle = float(angs[i])
    if 0 < i < len(sm) - 1:
        denom = float(sm[i - 1] - 2 * sm[i] + sm[i + 1])
        if abs(denom) > 1e-6:
            delta = 0.5 * float(sm[i - 1] - sm[i + 1]) / denom
            angle += max(-1.0, min(1.0, delta)) * step
    return {"angle": angle, "peak": peak, "median": med, "prominence": prom,
            "snr": peak / (med + 1e-6), "n": n_angle}


def _support(bh, pivot, r_scale, ang, r_lo=0.12, r_hi=0.72):
    cx, cy = pivot
    rs = np.arange(r_lo * r_scale, r_hi * r_scale, 0.7)
    ar = math.radians(ang)
    xs = np.clip(cx + rs * math.cos(ar), 0, bh.shape[1] - 1)
    ys = np.clip(cy + rs * math.sin(ar), 0, bh.shape[0] - 1)
    xs = xs.astype(np.float32).reshape(1, -1)
    ys = ys.astype(np.float32).reshape(1, -1)
    vals = cv2.remap(bh, xs, ys, cv2.INTER_LINEAR).ravel()
    return float(np.mean(vals > 24.0))


def detect_pointer(gray, bh, pivot, arc_start, arc_end, r_scale, work_scale=2.0,
                   angle_margin=10.0, min_len_frac=0.16, near_frac=0.055):
    """LSD 线段 + 径向积分双证据的指针角度。返回角度或 None + 诊断。"""
    h, w = gray.shape
    g2 = cv2.resize(gray, None, fx=work_scale, fy=work_scale, interpolation=cv2.INTER_CUBIC)
    g2 = cv2.GaussianBlur(g2, (3, 3), 0)
    h2, w2 = g2.shape
    cx, cy = pivot[0] * work_scale, pivot[1] * work_scale
    r2 = r_scale * work_scale
    segs = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(g2)[0]
    cands = []
    if segs is not None:
        for s in segs[:, 0]:
            x1, y1, x2, y2 = map(float, s)
            dx, dy = x2 - x1, y2 - y1
            length = math.hypot(dx, dy)
            if length < min_len_frac * w2:
                continue
            if length > 0.98 * max(w2, h2):
                continue
            ang_full = math.degrees(math.atan2(dy, dx)) % 360.0
            near_arc = any(ang_diff(a, arc_start) <= angle_margin or ang_diff(a, arc_end) <= angle_margin or
                           _within_arc(arc_start, arc_end, a) for a in (ang_full, (ang_full + 180.0) % 360.0))
            if not near_arc:
                continue
            nx, ny = (-dy / length, dx / length)
            dist = abs(nx * (cx - x1) + ny * (cy - y1))
            if dist > near_frac * w2:
                continue
            # 线段必须落在刻度量级半径以内，排除表外框/背景长线。
            far = max(math.hypot(x1 - cx, y1 - cy), math.hypot(x2 - cx, y2 - cy))
            if far > 1.25 * r2:
                continue
            cands.append({"p1": (x1, y1), "p2": (x2, y2), "len": length,
                          "angle": ang_full % 180.0, "dist": dist, "nx": nx, "ny": ny})
    line_angle = None
    line_info = None
    if cands:
        cands.sort(key=lambda c: -c["len"])
        seed = cands[0]

        def close(a, b):
            d = abs((a - b) % 180.0)
            return min(d, 180.0 - d)

        group = [c for c in cands if close(c["angle"], seed["angle"]) < 5.0 and
                 abs(c["nx"] * (seed["p1"][0] - c["p1"][0]) + c["ny"] * (seed["p1"][1] - c["p1"][1])) < 0.05 * w2]
        pts = []
        for c in group:
            pts.extend([c["p1"], c["p2"]])
        pts = np.asarray(pts, float)
        mean = pts.mean(0)
        try:
            _, _, vt = np.linalg.svd(pts - mean, full_matrices=False)
        except np.linalg.LinAlgError:
            vt = np.eye(2)
        d = vt[0] / (np.linalg.norm(vt[0]) + 1e-9)
        if d[0] < 0:
            d = -d
        proj = np.dot(pts - mean, d)
        e1 = mean + d * float(proj.min())
        e2 = mean + d * float(proj.max())
        tip = e1 if math.hypot(e1[0] - cx, e1[1] - cy) > math.hypot(e2[0] - cx, e2[1] - cy) else e2
        line_angle = angle_deg(cy, cx, float(tip[1]), float(tip[0]))
        line_info = {"length": float(np.ptp(proj)) / work_scale, "n_segments": len(group),
                     "tip": [float(tip[0] / work_scale), float(tip[1] / work_scale)]}

    rad = radial_profile(bh, pivot, r_scale, arc_start - angle_margin, arc_end + angle_margin)
    radial_ok = rad["prominence"] >= 20.0 and rad["snr"] >= 2.2
    chosen, source = None, "none"
    if line_angle is not None:
        if not _within_arc(arc_start, arc_end, line_angle, tol=angle_margin + 4.0):
            line_angle = None
    if line_angle is not None and ang_diff(line_angle, rad["angle"]) <= 8.0:
        chosen, source = line_angle, "line+radial"
    elif line_angle is not None:
        chosen, source = line_angle, "line_only"
    elif radial_ok:
        chosen, source = rad["angle"], "radial_only"

    support_frac = None
    tail_ratio = None
    if chosen is not None:
        sup = _support(bh, pivot, r_scale, chosen)
        sup_tail = _support(bh, pivot, r_scale, chosen + 180.0)
        support_frac, tail_ratio = float(sup), float(sup / (sup_tail + 1e-6))
        if sup_tail > 1.6 * sup and sup_tail > 0.35:
            alt = (chosen + 180.0) % 360.0
            if _within_arc(arc_start, arc_end, alt, tol=angle_margin + 4.0):
                chosen = alt
                source += "+tail_flip"
                support_frac = float(sup_tail)
        if source.startswith("radial") and support_frac < 0.30:
            chosen, source = None, "rejected_short_radial_support"
    return {
        "angle_deg": None if chosen is None else round(float(chosen) % 360.0, 3),
        "source": source,
        "line": line_info,
        "line_angle": None if line_angle is None else round(float(line_angle) % 360.0, 3),
        "radial": {k: round(float(v), 3) for k, v in rad.items() if k != "n"},
        "radial_ok": bool(radial_ok),
        "support_frac": support_frac,
        "tail_ratio": None if tail_ratio is None else round(float(tail_ratio), 3),
        "n_line_candidates": len(cands),
    }


def _within_arc(a0, a1, a, tol=0.0):
    """角度 a 是否落在从 a0 顺时针到 a1 的弧内（含容差）。"""
    span = (a1 - a0) % 360.0
    if span == 0:
        span = 360.0
    rel = (a - a0) % 360.0
    return (-tol) <= rel <= (span + tol)
