# -*- coding: utf-8 -*-
# Adapted from the local C_classical research implementation, 2026.
# Original SHA256: 9039e616dee18e111e3eac08943b7bb86465a98cde1f4a2443a4096126ff34a3
"""C 角色：固定机位传统视觉仪表读数核心。

设计边界
--------
* 只用逐表 **建档参考图**（role=reference）建立几何档案：转轴、刻度弧、模板。
* 评价图（role=evaluation）只在读数阶段使用，不参与任何参数拟合。
* 没有数值真值，因此本模块只保证“结构可解释 + 失败可拒读”，不声明精度。
* 指针角度约定：图像坐标系 y 向下，角度 = atan2(y-cy, x-cx)（度，0=右，90=下，
  180=左，270=上）。6L2 扇形表的零点在左下，满量程在右上偏右，指针顺时针
  增大时角度增大（约 185°→275°）。

已知的实现取舍
--------------
1. 6L2 的转轴被表壳/透明罩遮挡，指针线段在靠近转轴处消失，不能把可见线
   段端点直接当转轴。本实现先用刻度线的径向延长线交会估计转轴 x/y，再把
   转轴投影到指针中心线上（两者在几何上必须共线）。
2. 刻度弧两端由刻度连通域角度聚类估计；若证据不足（<80° 或 >100°），退化
   为 6L2 家族先验 90°，并在档案中记录 arc_source，绝不静默使用。
3. 参考图指针处于机械零位（未通电），因此 zero_angle 取参考指针角；这是
   “零位假设”，档案里显式记录，不能当成已检定零点。
4. 候选/除零/ROI 边界/非有限值全部显式处理；真实零值使用 accepted+value=0，
   失败使用 unreadable+value=null。
"""
from __future__ import division, unicode_literals
import math
import cv2
import numpy as np

def _ecc(*args):
    # OpenCV 3.3 exposes the six-argument binding. Later versions accept
    # an explicit Gaussian filter size; the board path is tested separately.
    if cv2.__version__.startswith('3.3.'):
        return cv2.findTransformECC(*args[:6])
    return cv2.findTransformECC(*args)

ALGO_VERSION = 'C_classical_geom_v1.0'
PROFILE_VERSION = 'meter-profile-c-v1'
S = 2
BH_KERNEL = 15
BH_TICK_THR = 18
BH_POINTER_THR = 20
LSD_MIN_LEN_FRAC = 0.18
LSD_NEAR_PIVOT_FRAC = 0.16
ARC_MIN_SPAN = 80.0
ARC_MAX_SPAN = 100.0
ARC_FAMILY_SPAN = 90.0
ZERO_SLACK_FRAC = 0.2
ZERO_DEADBAND_DEG = 1.5
OVER_RANGE_FRAC = 0.05
PRIOR_PIVOT = (0.69, 0.72)
REG_ECC_MIN = 0.5
REG_EDGE_MIN = 0.32

def to_gray(img):
    if img.ndim == 3:
        return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return img

def prep(gray):
    g = cv2.resize(gray, None, fx=S, fy=S, interpolation=cv2.INTER_CUBIC)
    return cv2.GaussianBlur(g, (3, 3), 0)

def blackhat(g2):
    """小核 blackhat：突出细线（刻度、指针、文字），抑制大面积暗区。"""
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (BH_KERNEL, BH_KERNEL))
    bh = cv2.morphologyEx(g2, cv2.MORPH_BLACKHAT, k)
    return cv2.normalize(bh, None, 0, 255, cv2.NORM_MINMAX)

def bilinear(img, xs, ys):
    h, w = img.shape[:2]
    xs = np.clip(xs, 0, w - 1.001)
    ys = np.clip(ys, 0, h - 1.001)
    x0 = np.floor(xs).astype(np.int32)
    y0 = np.floor(ys).astype(np.int32)
    fx = xs - x0
    fy = ys - y0
    return img[y0, x0] * (1 - fx) * (1 - fy) + img[y0, x0 + 1] * fx * (1 - fy) + img[y0 + 1, x0] * (1 - fx) * fy + img[y0 + 1, x0 + 1] * fx * fy

def angle_deg(cy, cx, y, x):
    return math.degrees(math.atan2(y - cy, x - cx)) % 360.0

def ang_diff(a, b):
    """两角最小差（0..180）。"""
    d = abs((a - b) % 360.0)
    return min(d, 360.0 - d)

def robust_median(v):
    return float(np.median(v)) if v else None

def _line_fit_intersection(P, D):
    """求到一组直线（点 P_i + t D_i）距离平方和最小的点（线性最小二乘 + 简单剔除）。"""
    if len(P) < 3:
        return None
    N = np.stack([-D[:, 1], D[:, 0]], 1)
    b = (N * P).sum(1)
    keep = np.ones(len(P), bool)
    sol = np.array([np.nan, np.nan])
    for _ in range(3):
        if keep.sum() < 3:
            return None
        sol = np.linalg.lstsq(N[keep], b[keep], rcond=-1.0)[0]
        res = np.abs(N[:, 0] * (sol[0] - P[:, 0]) + N[:, 1] * (sol[1] - P[:, 1]))
        thr = max(2.0, float(np.percentile(res[keep], 80)))
        keep = res <= thr
    return sol

def _tick_components(bh, cx, cy, w2, h2, thr=BH_TICK_THR):
    """在转轴周围的环带内找细长刻度连通域。返回组件列表和黑帽图。"""
    yy, xx = np.mgrid[0:h2, 0:w2]
    rr = np.hypot(xx - cx, yy - cy)
    ph = np.degrees(np.arctan2(yy - cy, xx - cx)) % 360.0
    region = ((rr > 0.24 * w2) & (rr < 0.56 * w2) & (ph > 150) & (ph < 340) & (bh > thr)).astype(np.uint8)
    n, lab, stats, cent = cv2.connectedComponentsWithStats(region, 8)
    comps = []
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        bw = int(stats[i, cv2.CC_STAT_WIDTH])
        bhgt = int(stats[i, cv2.CC_STAT_HEIGHT])
        if not (8 <= area <= 300 and 5 <= max(bw, bhgt) <= 45):
            continue
        ys, xs = np.where(lab == i)
        if len(xs) < 3:
            continue
        pts = np.stack([xs, ys], 1).astype(np.float32)
        mean = pts.mean(0)
        _, sv, vt = np.linalg.svd(pts - mean, full_matrices=False)
        d = vt[0]
        elong = float(sv[0] / (sv[1] + 1e-06))
        if elong < 1.6:
            continue
        rad = mean - np.array([cx, cy], np.float32)
        rn = float(np.linalg.norm(rad))
        if rn < 0.001:
            continue
        rad /= rn
        if abs(float(np.dot(d, rad))) < 0.72:
            continue
        r = np.hypot(xs - cx, ys - cy)
        outer = np.array([xs[int(np.argmax(r))], ys[int(np.argmax(r))]], float)
        comps.append({'center': [float(mean[0]), float(mean[1])], 'dir': (d if np.dot(d, rad) > 0 else -d).astype(float).tolist(), 'radius': float(np.median(r)), 'outer_radius': float(np.max(r)), 'elongation': elong, 'area': area, 'outer': outer.tolist()})
    return (comps, bh)

def _clip(v, lo, hi):
    return max(lo, min(hi, v))

def detect_pointer_line(g2, prior_xy, min_len_frac=LSD_MIN_LEN_FRAC, near_frac=LSD_NEAR_PIVOT_FRAC, angle_window=(140.0, 350.0), y_band=None):
    """LSD 找指针主线段。返回 S 尺度坐标。

    y_band：仅建档时使用。参考图指针处于零位（近水平），用纵向范围排除表盘
    下边缘/表壳阴影；读数阶段指针可在任意角，不能用该先验。
    """
    h2, w2 = g2.shape
    segs = cv2.createLineSegmentDetector(cv2.LSD_REFINE_STD).detect(g2)[0]
    if segs is None:
        return None
    px, py = prior_xy
    min_len = min_len_frac * w2
    max_dist = near_frac * w2
    cands = []
    for s in segs[:, 0]:
        x1, y1, x2, y2 = map(float, s)
        dx, dy = (x2 - x1, y2 - y1)
        length = math.hypot(dx, dy)
        if length < min_len:
            continue
        if y_band is not None:
            ym = 0.5 * (y1 + y2) / h2
            if not y_band[0] <= ym <= y_band[1]:
                continue
        ang_full = math.degrees(math.atan2(dy, dx)) % 360.0
        in_win = any((angle_window[0] - 12.0 <= a <= angle_window[1] + 12.0 for a in (ang_full, (ang_full + 180.0) % 360.0)))
        if not in_win:
            continue
        ang180 = ang_full % 180.0
        nx, ny = (-dy / length, dx / length)
        dist = abs(nx * (px - x1) + ny * (py - y1))
        if dist > max_dist:
            continue
        cands.append({'p1': (x1, y1), 'p2': (x2, y2), 'length': length, 'angle180': ang180, 'dist': dist, 'nx': nx, 'ny': ny})
    if not cands:
        return None
    cands.sort(key=lambda c: c['length'], reverse=True)
    seed = cands[0]

    def ang_close(a, b):
        d = abs((a - b) % 180.0)
        return min(d, 180.0 - d)
    group = [c for c in cands if ang_close(c['angle180'], seed['angle180']) < 5.0 and abs(c['nx'] * (seed['p1'][0] - c['p1'][0]) + c['ny'] * (seed['p1'][1] - c['p1'][1])) < 0.045 * w2]
    pts = []
    for c in group:
        pts.extend([c['p1'], c['p2']])
    pts = np.asarray(pts, np.float32)
    mean = pts.mean(0)
    _, _, vt = np.linalg.svd(pts - mean, full_matrices=False)
    d = vt[0]
    d = d / (np.linalg.norm(d) + 1e-09)
    if d[0] < 0:
        d = -d
    proj = np.dot(pts - mean, d)
    tip = mean + d * float(proj.min())
    other = mean + d * float(proj.max())
    tip = tip if np.linalg.norm(tip - np.array([px, py])) > np.linalg.norm(other - np.array([px, py])) else other
    return {'center': [float(mean[0]), float(mean[1])], 'dir': [float(d[0]), float(d[1])], 'tip': [float(tip[0]), float(tip[1])], 'length': float(np.ptp(proj)), 'n_segments': len(group), 'angle_deg': angle_deg(py, px, float(tip[1]), float(tip[0]))}

def refine_pivot(bh, pointer, prior_xy, w2, h2, iterations=3):
    """刻度线交会 + 指针中心线约束。返回 S 尺度转轴和诊断。"""
    cx, cy = prior_xy
    P = []
    comps = []
    for _ in range(iterations):
        comps, _ = _tick_components(bh, cx, cy, w2, h2)
        if len(comps) < 8:
            break
        P = [c['center'] for c in comps]
        D = [c['dir'] for c in comps]
        sol = _line_fit_intersection(np.asarray(P, float), np.asarray(D, float))
        if sol is None or not np.all(np.isfinite(sol)):
            break
        nx = _clip(float(sol[0]), 0.5 * w2, 0.85 * w2)
        ny = _clip(float(sol[1]), 0.55 * h2, 0.9 * h2)
        cx = 0.5 * (cx + nx)
        cy = 0.5 * (cy + ny)
    source = 'tick_line_intersection'
    if pointer is not None:
        px0, py0 = (float(pointer['center'][0]), float(pointer['center'][1]))
        dx, dy = (float(pointer['dir'][0]), float(pointer['dir'][1]))
        if abs(dx) > 0.0001:
            y_at = py0 + (cx - px0) * dy / dx
            perp = abs((cx - px0) * -dy + (cy - py0) * dx)
            if abs(y_at - cy) < 0.1 * h2 and perp < 0.1 * w2:
                cy = 0.5 * (cy + y_at)
                source = 'tick_line_intersection+pointer_centerline'
            else:
                source = 'tick_line_intersection(pointer_far)'
        else:
            source = 'tick_line_intersection(pointer_vertical)'
    else:
        source = 'tick_line_intersection(no_pointer)'
    return {'pivot_s': [float(cx), float(cy)], 'pivot_source': source, 'n_tick_components': len(comps), 'tick_components': comps}

def _dummy_gray(bh):
    """占位：_tick_components 只用 bh 参数，保留签名清晰。"""
    return bh

def detect_arc(comps, pivot_s, zero_angle):
    """由刻度角度聚类估计弧起止；不足时退化为 6L2 90° 先验。"""
    angles = []
    radii = []
    for c in comps:
        a = angle_deg(pivot_s[1], pivot_s[0], c['center'][1], c['center'][0])
        angles.append(a)
        radii.append(c['radius'])
    if not angles:
        return {'start_angle': zero_angle, 'end_angle': zero_angle + ARC_FAMILY_SPAN, 'span': ARC_FAMILY_SPAN, 'source': 'family_6L2_90deg(no_ticks)', 'tick_angles': [], 'confidence': 0.1}
    r_med = float(np.median(radii))
    keep_idx = [i for i, r in enumerate(radii) if r >= 0.9 * r_med]
    angs = sorted((angles[i] for i in keep_idx if 150 <= angles[i] <= 340))
    clusters = []
    if angs:
        cur = [angs[0]]
        for a in angs[1:]:
            if a - cur[-1] <= 5.0:
                cur.append(a)
            else:
                clusters.append(cur)
                cur = [a]
        clusters.append(cur)
    if not clusters:
        return {'start_angle': zero_angle, 'end_angle': zero_angle + ARC_FAMILY_SPAN, 'span': ARC_FAMILY_SPAN, 'source': 'family_6L2_90deg(no_cluster)', 'tick_angles': [], 'confidence': 0.1}

    def score(cl):
        return cl[-1] - cl[0] + 0.5 * len(cl)
    clusters.sort(key=score, reverse=True)
    cl = clusters[0]
    first, last = (float(cl[0]), float(cl[-1]))
    start_from_pointer = False
    if abs(first - zero_angle) > 8.0 and zero_angle < first:
        first = float(zero_angle)
        start_from_pointer = True
    span = last - first
    if span > 0 and ARC_MIN_SPAN <= span <= ARC_MAX_SPAN and (len(cl) >= 5):
        src = 'tick_comb_end+pointer_zero' if start_from_pointer else 'tick_comb'
        conf = 0.55 if start_from_pointer else min(1.0, 0.45 + 0.02 * len(cl) + 0.003 * span)
        return {'start_angle': float(first), 'end_angle': float(last), 'span': float(span), 'source': src, 'tick_angles': [float(a) for a in cl], 'confidence': round(conf, 3)}
    end = zero_angle + ARC_FAMILY_SPAN
    src = 'family_6L2_90deg'
    if len(cl) >= 6 and abs(last - end) <= 6.0:
        end = last
        src = 'tick_comb_end+family_start'
    span = end - zero_angle
    if span <= 0:
        end = (zero_angle + ARC_FAMILY_SPAN) % 360.0
        span = ARC_FAMILY_SPAN
        src = 'family_6L2_90deg(wrap)'
    return {'start_angle': float(zero_angle), 'end_angle': float(end), 'span': float(span), 'source': src, 'tick_angles': [float(a) for a in cl], 'confidence': 0.35 if src.startswith('tick') else 0.25}

def register(ref_gray, eval_gray):
    """把 eval 配准到 ref 坐标。返回 warp（eval->ref 的逆向映射语义见 OpenCV）、分数和诊断。"""
    h, w = ref_gray.shape
    e = cv2.resize(eval_gray, (w, h), interpolation=cv2.INTER_AREA)
    a = cv2.GaussianBlur(ref_gray, (5, 5), 0)
    b = cv2.GaussianBlur(e, (5, 5), 0)
    mask = np.zeros((h, w), np.uint8)
    mask[int(0.06 * h):int(0.94 * h), int(0.05 * w):int(0.95 * w)] = 255
    warp = np.eye(2, 3, dtype=np.float32)
    cc = None
    err = None
    try:
        cc, warp = _ecc(a, b, warp, cv2.MOTION_EUCLIDEAN, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-06), mask, 5)
        cc, warp = _ecc(a, b, warp, cv2.MOTION_AFFINE, (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 200, 1e-06), mask, 5)
    except cv2.error as exc:
        err = str(exc)[:200]
    if warp is None:
        warp = np.eye(2, 3, dtype=np.float32)
    scale = math.sqrt(abs(float(np.linalg.det(warp[:, :2])))) if warp is not None else 1.0
    rot = math.degrees(math.atan2(float(warp[1, 0]), float(warp[0, 0]))) if warp is not None else 0.0
    warped = cv2.warpAffine(e, warp, (w, h), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP, borderValue=0)
    ea = cv2.Canny(a, 40, 120)
    eb = cv2.Canny(cv2.GaussianBlur(warped, (5, 5), 0), 40, 120)
    ea = (ea > 0).astype(np.float32)
    eb = (eb > 0).astype(np.float32)
    m = mask > 0
    if ea[m].std() > 1e-06 and eb[m].std() > 1e-06:
        edge_corr = float(np.corrcoef(ea[m], eb[m])[0, 1])
    else:
        edge_corr = 0.0
    if not np.isfinite(edge_corr):
        edge_corr = 0.0
    cc_v = float(cc) if cc is not None and np.isfinite(cc) else 0.0
    score = 0.6 * max(0.0, cc_v) + 0.4 * max(0.0, edge_corr)
    ok = cc_v >= REG_ECC_MIN and edge_corr >= REG_EDGE_MIN and (0.9 <= scale <= 1.1) and (abs(rot) <= 6.0)
    reason = 'ok'
    if not ok:
        if cc_v < REG_ECC_MIN:
            reason = 'low_ecc'
        elif edge_corr < REG_EDGE_MIN:
            reason = 'template_mismatch_or_wrong_meter' if cc_v >= 0.85 else 'low_edge_correlation'
        elif not 0.9 <= scale <= 1.1:
            reason = 'scale_out_of_range'
        else:
            reason = 'rotation_out_of_range'
    return {'warp': warp, 'warped': warped, 'ecc': cc_v, 'edge_corr': edge_corr, 'scale': scale, 'rotation_deg': rot, 'score': score, 'ok': bool(ok), 'reason': reason, 'error': err}

def radial_pointer_profile(bh, pivot_s, radius_s, angle_range, n_angle=480, r_lo=0.1, r_hi=0.62):
    """在给定角度范围内做径向黑帽积分，返回峰值/显著性。"""
    cx, cy = pivot_s
    angs = np.linspace(angle_range[0], angle_range[1], n_angle)
    rs = np.arange(r_lo * radius_s, r_hi * radius_s, 0.6)
    prof = np.empty(n_angle, np.float32)
    for i, a in enumerate(angs):
        ar = math.radians(float(a))
        xs = cx + rs * math.cos(ar)
        ys = cy + rs * math.sin(ar)
        prof[i] = float(bilinear(bh, xs, ys).mean())
    sm = np.convolve(prof, np.ones(5) / 5, mode='same')
    i = int(np.argmax(sm))
    peak = float(sm[i])
    med = float(np.median(sm))
    prom = peak - med
    if 0 < i < len(sm) - 1:
        denom = float(sm[i - 1] - 2 * sm[i] + sm[i + 1])
        delta = 0.5 * float(sm[i - 1] - sm[i + 1]) / denom if abs(denom) > 1e-06 else 0.0
        delta = max(-1.0, min(1.0, delta))
    else:
        delta = 0.0
    step = (angle_range[1] - angle_range[0]) / (n_angle - 1)
    ang = float(angs[i] + delta * step)
    return {'angle': ang, 'peak': peak, 'median': med, 'prominence': prom, 'snr': peak / (med + 1e-06), 'profile': sm.tolist(), 'angles': angs.tolist()}

def _radial_support(bh, pivot_s, radius_s, ang):
    cx, cy = pivot_s
    rs = np.arange(0.1 * radius_s, 0.62 * radius_s, 0.6)
    ar = math.radians(ang)
    vals = bilinear(bh, cx + rs * math.cos(ar), cy + rs * math.sin(ar))
    return float(np.mean(vals > 20.0))

def read_pointer(g2, bh, profile, arc_start, arc_end, radius_s):
    """读数阶段：直线优先，径向积分校验/兜底。"""
    pivot_s = tuple(profile['pivot_s'])
    span = arc_end - arc_start
    line = detect_pointer_line(g2, pivot_s, angle_window=(arc_start - 8.0, arc_end + 8.0), near_frac=0.065)
    rad = radial_pointer_profile(bh, pivot_s, radius_s, (arc_start - 10.0, arc_end + 8.0))
    line_angle = None
    line_info = None
    if line is not None:
        line_angle = angle_deg(pivot_s[1], pivot_s[0], line['tip'][1], line['tip'][0])
        if arc_start - 10.0 <= line_angle <= arc_end + 10.0:
            line_info = line
        else:
            line_angle = None
    radial_ok = rad['prominence'] >= 22.0 and rad['snr'] >= 2.5
    chosen = None
    source = 'none'
    if line_angle is not None and ang_diff(line_angle, rad['angle']) <= 8.0:
        chosen = line_angle
        source = 'line+radial'
    elif line_angle is not None and line_info is not None:
        chosen = line_angle
        source = 'line_only'
    elif radial_ok:
        chosen = rad['angle']
        source = 'radial_only'
    tail_ratio = None
    support_frac = None
    if chosen is not None:
        sup_tip = _radial_support(bh, pivot_s, radius_s, chosen)
        sup_tail = _radial_support(bh, pivot_s, radius_s, chosen + 180.0)
        support_frac = float(sup_tip)
        tail_ratio = float(sup_tip / (sup_tail + 1e-06))
        if sup_tail > 1.6 * sup_tip and sup_tail > 0.35:
            alt = (chosen + 180.0) % 360.0
            if arc_start - 10.0 <= alt <= arc_end + 10.0:
                chosen = alt
                source += '+tail_flip'
                support_frac = float(sup_tail)
        if source.startswith('radial') and support_frac < 0.3:
            chosen = None
            source = 'rejected_short_radial_support'
    return {'angle': chosen, 'source': source, 'line': line_info, 'line_angle': line_angle, 'radial': {k: v for k, v in rad.items() if k not in ('profile', 'angles')}, 'radial_profile': rad['profile'], 'radial_angles': rad['angles'], 'line_ok': line_angle is not None, 'tail_ratio': tail_ratio, 'support_frac': support_frac}

def build_profile(ref_gray, dataset_version, instrument_id, reference_sample_id, reference_sha256):
    """从建档参考图建立几何档案。只使用这一张参考图，不读取评价图。"""
    H, W = ref_gray.shape
    g2 = prep(ref_gray)
    bh = blackhat(g2)
    h2, w2 = g2.shape
    prior = (PRIOR_PIVOT[0] * w2, PRIOR_PIVOT[1] * h2)
    pointer = detect_pointer_line(g2, prior, angle_window=(168.0, 205.0), near_frac=0.075, y_band=(0.6, 0.83))
    piv = refine_pivot(bh, pointer, prior, w2, h2)
    pivot_s = tuple(piv['pivot_s'])
    comps = piv['tick_components']
    zero_angle = None
    if pointer is not None:
        zero_angle = angle_deg(pivot_s[1], pivot_s[0], pointer['tip'][1], pointer['tip'][0])
    if zero_angle is None or not np.isfinite(zero_angle):
        rad = radial_pointer_profile(bh, pivot_s, 0.48 * w2, (150.0, 340.0))
        zero_angle = rad['angle']
    if pointer is not None:
        pointer = dict(pointer)
        pointer['angle_deg_at_prior'] = pointer.get('angle_deg')
        pointer['angle_deg'] = float(zero_angle)
    arc = detect_arc(comps, pivot_s, zero_angle)
    outer = [c['outer_radius'] for c in comps]
    radius_s = float(np.median(outer)) if outer else 0.48 * w2
    radius_s = _clip(radius_s, 0.3 * w2, 0.6 * w2)
    invalid = None
    if pointer is None:
        invalid = 'reference_pointer_not_found'
    elif len(comps) < 8:
        invalid = 'reference_ticks_insufficient'
    elif not 0.002 <= float(np.mean(bh > 20)) <= 0.45:
        invalid = 'reference_structure_energy_out_of_range'
    if invalid is None:
        tick_angles = arc.get('tick_angles', [])
        if len(tick_angles) < 5 and arc['source'].startswith('family'):
            invalid = 'reference_arc_not_verified'
    return {'profile_version': PROFILE_VERSION, 'algo_version': ALGO_VERSION, 'dataset_version': dataset_version, 'instrument_id': instrument_id, 'reference_sample_id': reference_sample_id, 'reference_sha256': reference_sha256, 'ref_size': [int(W), int(H)], 'working_scale': S, 'valid': invalid is None, 'invalid_reason': invalid, 'pivot_s': [float(pivot_s[0]), float(pivot_s[1])], 'pivot_norm': [round(float(pivot_s[0]) / w2, 4), round(float(pivot_s[1]) / h2, 4)], 'pivot_source': piv['pivot_source'], 'zero_angle_deg': float(zero_angle), 'arc_start_deg': float(arc['start_angle']), 'arc_end_deg': float(arc['end_angle']), 'arc_span_deg': float(arc['span']), 'arc_source': arc['source'], 'arc_confidence': float(arc['confidence']), 'radius_s': float(radius_s), 'tick_angles_deg': arc.get('tick_angles', []), 'tick_count': len(comps), 'pointer': pointer, 'quality': {'dark_frac': float(np.mean(g2 < 60)), 'clip_frac': float(np.mean(g2 >= 250)), 'std': float(np.std(g2)), 'blackhat_energy': float(np.mean(bh > 20))}, 'thresholds': {'bh_kernel': BH_KERNEL, 'bh_tick_thr': BH_TICK_THR, 'arc_min_span': ARC_MIN_SPAN, 'arc_max_span': ARC_MAX_SPAN, 'zero_slack_frac': ZERO_SLACK_FRAC}, 'calibration_note': '转轴=刻度线径向延长线交会，并约束在指针中心线上；刻度弧由刻度角聚类，证据不足时退回 6L2 家族 90°；零点取建档参考图指针角（机械零位假设，未检定）。'}

def read_sample(eval_gray, ref_gray, profile, range_min, range_max, unit, range_source):
    """对一张已裁剪的仪表图读数。所有失败都返回 status=unreadable/error + 原因。"""
    out = {'status': 'error', 'value': None, 'unit': unit, 'reason': 'not_started', 'angle_deg': None, 'ratio': None, 'range_source': range_source, 'registration': None, 'pointer': None, 'quality': None, 'warnings': []}
    try:
        if not profile.get('valid'):
            out['status'] = 'unreadable'
            out['reason'] = 'profile_invalid:{0}'.format(profile.get('invalid_reason'))
            return out
        H, W = eval_gray.shape[:2]
        g2e = prep(eval_gray)
        bh_e = blackhat(g2e)
        q = {'std': float(np.std(g2e)), 'dark_frac': float(np.mean(g2e < 60)), 'clip_frac': float(np.mean(g2e >= 250)), 'blackhat_energy': float(np.mean(bh_e > 20)), 'size': [int(W), int(H)]}
        out['quality'] = q
        if q['std'] < 8.0 or q['blackhat_energy'] < 0.0035:
            out['status'] = 'unreadable'
            out['reason'] = 'insufficient_detail'
            return out
        reg = register(ref_gray, eval_gray)
        out['registration'] = {k: v for k, v in reg.items() if k != 'warped'}
        out['registration']['warp'] = np.asarray(reg['warp'], float).tolist()
        out['_warped'] = reg['warped']
        if not reg['ok']:
            out['status'] = 'unreadable'
            out['reason'] = 'registration_failed:' + str(reg['reason'])
            return out
        g2w = prep(reg['warped'])
        bh_w = blackhat(g2w)
        ptr = read_pointer(g2w, bh_w, profile, arc_start=float(profile['arc_start_deg']), arc_end=float(profile['arc_end_deg']), radius_s=float(profile['radius_s']))
        out['pointer'] = ptr
        if ptr['angle'] is None:
            out['status'] = 'unreadable'
            out['reason'] = 'no_valid_pointer'
            return out
        ang = float(ptr['angle'])
        out['angle_deg'] = round(ang, 3)
        span = float(profile['arc_end_deg'] - profile['arc_start_deg'])
        out['ratio'] = round((ang - float(profile['arc_start_deg'])) / span, 4)
        if range_min is None or range_max is None:
            out['status'] = 'unreadable'
            out['reason'] = 'range_not_determined'
            return out
        val = value_from_angle(ang, float(profile['arc_start_deg']), float(profile['arc_end_deg']), float(range_min), float(range_max))
        out.update({k: val[k] for k in ('value', 'ratio', 'zero') if k in val})
        if not val['ok']:
            out['status'] = 'unreadable'
            out['reason'] = val['reason']
            return out
        out['status'] = 'accepted'
        out['reason'] = val['reason']
        out['value'] = round(float(val['value']), 3)
        out['unit'] = unit
        reg_s = float(reg.get('score', 0.0))
        arc_c = float(profile.get('arc_confidence', 0.0))
        rad = ptr['radial'] if ptr.get('radial') else {}
        prom = float(rad.get('prominence', 0.0))
        prom_n = min(1.0, prom / 80.0)
        line_n = 1.0 if ptr.get('line_ok') else 0.55
        conf = max(0.0, min(1.0, 0.35 * reg_s + 0.3 * arc_c + 0.2 * prom_n + 0.15 * line_n))
        out['confidence'] = round(conf, 3)
        out['confidence_note'] = '启发式结构分，非校准概率'
        return out
    except Exception as exc:
        out['status'] = 'error'
        out['reason'] = 'exception:{0}:{1}'.format(type(exc).__name__, str(exc)[:160])
        out['value'] = None
        return out

def value_from_angle(angle, start, end, vmin, vmax, zero_slack_frac=ZERO_SLACK_FRAC, over_frac=OVER_RANGE_FRAC, zero_deadband_deg=ZERO_DEADBAND_DEG):
    """角度到数值：线性两端映射；零位附近显式归零；越界显式拒读。

    zero_deadband_deg：参考图与评价图重复拍摄同一静止零位时，指针角仍会有
    约 1° 抖动。把 |角度-起点| <= deadband 明确归零，避免把噪声报成 1–5 V；
    代价是低于该角度的真实微小读数无法分辨，报告中必须写明。
    """
    end_u = float(end)
    if end_u <= start:
        if end_u + 360.0 - start <= 180.0:
            end_u += 360.0
    span = end_u - float(start)
    if not span > 0 or not all(np.isfinite([angle, start, end_u, vmin, vmax])):
        return {'ok': False, 'reason': 'invalid_geometry', 'value': None, 'ratio': None}
    if not vmax > vmin:
        return {'ok': False, 'reason': 'invalid_range', 'value': None, 'ratio': None}
    a = float(angle)
    while a < start - 180.0:
        a += 360.0
    while a > start + 180.0:
        a -= 360.0
    ratio = (a - start) / span
    if ratio < -zero_slack_frac:
        return {'ok': False, 'reason': 'pointer_below_range', 'value': None, 'ratio': round(float(ratio), 4)}
    if ratio > 1.0 + over_frac:
        return {'ok': False, 'reason': 'pointer_above_range', 'value': None, 'ratio': round(float(ratio), 4)}
    clamped = min(1.0, max(0.0, ratio))
    value = vmin + clamped * (vmax - vmin)
    dead_ratio = max(0.0, zero_deadband_deg) / span
    if ratio <= dead_ratio + 1e-09:
        clamped = 0.0
        value = vmin
    zero = clamped <= 0.005
    return {'ok': True, 'reason': 'zero_at_lower_limit' if zero else 'pointer_detected', 'value': float(value), 'ratio': round(float(clamped), 4), 'raw_ratio': round(float(ratio), 4), 'zero': bool(zero), 'zero_deadband_deg': float(zero_deadband_deg)}
