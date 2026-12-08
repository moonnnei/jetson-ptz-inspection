# -*- coding: utf-8 -*-
"""SST 原始读数函数（detect_core.cpp）的 Python 移植与诊断。

保留的内容
----------
* 同样的预处理链：灰度 -> 直方图均衡 -> 取反 -> 中值 3 -> 固定阈值 180 ->
  中值 5 -> Rosenfeld 细化 -> HoughLinesP（同样的阈值/最小长度/最大间隔）。
* 每个表型函数的分段角度公式、分支顺序、容差与 tilt 偏移 `a`。
* 原始返回语义：无合格候选时，原程序算出 0/0 后落到 `result=0`。

修正的缺陷（全部显式记录，不保留未定义行为）
------------------------------------------
1. `float tem[20]` 按候选线下标写入，候选多于 20 条时越界；这里用 list，不设上限。
2. `temp = temp / n` 且 n==0 时为 0/0。这里返回 status=no_candidate 且 value=None，
   同时把原程序实际会得到的 0.0 记在 legacy_value，绝不当作真实读数。
3. 细化规则里 `p3 == 9` 的笔误应为 `p3 == 1`。
4. 垂直线（x1==x2）时 k 为 inf；这里按 atan(+inf)=90 / atan(-inf)=-90 处理。

适配（非原算法）
----------------
`pointer_angle()` 只复用“细化 + Hough”的前端，把候选线按档案转轴筛选后取真实
图像角度；它不套用任何原分段公式，输出标 backend=sst_hough_adapted。
"""
from __future__ import division

import math

import cv2
import numpy as np

FUNCTIONS = {
    "ddy_dianliu_0_3": {"declared_max": 3.0, "declared_unit_family": "current",
                        "source": "detect_core.cpp", "note": "0–3 A 量程段"},
    "ddy_dianya_0_12_xiaoyu37": {"declared_max": 12.0, "declared_unit_family": "voltage",
                                 "source": "detect_core.cpp", "note": "0–12 V，原现场指针 <37°"},
    "ddy_dianya_0_12_dayu37": {"declared_max": 12.0, "declared_unit_family": "voltage",
                               "source": "detect_core.cpp", "note": "0–12 V，原现场指针 >37°"},
    "ddy_dianliu_0_600": {"declared_max": 600.0, "declared_unit_family": "current",
                          "source": "detect_core.cpp", "note": "0–600 A 量程段"},
    "ddy_dianya_0_130": {"declared_max": 130.0, "declared_unit_family": "voltage",
                         "source": "detect_core.cpp", "note": "0–130 V 量程段"},
    "ddy_xdlb_0_150": {"declared_max": 150.0, "declared_unit_family": "unknown",
                       "source": "detect_core.cpp", "note": "函数名与注释不一致，单位不从名称推断"},
    "ddy_xdlb_0_75": {"declared_max": 75.0, "declared_unit_family": "unknown",
                      "source": "detect_core.cpp", "note": "函数名与注释不一致，单位不从名称推断"},
}


def thin(binary, max_iter=80):
    """Rosenfeld 细化（numpy 向量化，逐方向、同步更新，等价于原逐像素写入）。"""
    fg = binary > 0
    h, w = fg.shape
    it = 0
    for it in range(max_iter):
        changed = False
        for direction in ("up", "down", "right", "left"):
            p = np.pad(fg, 1, constant_values=False)
            c = p[1:-1, 1:-1]
            p2 = p[0:-2, 1:-1]
            p3 = p[0:-2, 2:]
            p4 = p[1:-1, 2:]
            p5 = p[2:, 2:]
            p6 = p[2:, 1:-1]
            p7 = p[2:, 0:-2]
            p8 = p[1:-1, 0:-2]
            p9 = p[0:-2, 0:-2]
            nb = {"up": p2, "down": p6, "right": p4, "left": p8}[direction]
            boundary = c & (~nb)
            is8simple = np.ones_like(c, bool)
            m = (p2 == 0) & (p6 == 0) & (((p9 == 1) | (p8 == 1) | (p7 == 1)) & ((p3 == 1) | (p4 == 1) | (p5 == 1)))
            is8simple &= ~m
            m = (p4 == 0) & (p8 == 0) & (((p9 == 1) | (p2 == 1) | (p3 == 1)) & ((p5 == 1) | (p6 == 1) | (p7 == 1)))
            is8simple &= ~m
            m = (p8 == 0) & (p2 == 0) & ((p9 == 1) & ((p3 == 1) | (p4 == 1) | (p5 == 1) | (p6 == 1) | (p7 == 1)))
            is8simple &= ~m
            m = (p4 == 0) & (p2 == 0) & ((p3 == 1) & ((p5 == 1) | (p6 == 1) | (p7 == 1) | (p8 == 1) | (p9 == 1)))
            is8simple &= ~m
            # 原代码此处为 p3 == 9（笔误，恒不成立）；按意图修正为 p3 == 1。
            m = (p8 == 0) & (p6 == 0) & ((p7 == 1) & ((p3 == 1) | (p2 == 1) | (p4 == 1) | (p5 == 1)))
            is8simple &= ~m
            m = (p4 == 0) & (p6 == 0) & ((p5 == 1) & ((p7 == 1) | (p8 == 1) | (p9 == 1) | (p2 == 1) | (p3 == 1)))
            is8simple &= ~m
            adjsum = (p2.astype(np.uint8) + p3 + p4 + p5 + p6 + p7 + p8 + p9)
            remove = boundary & (adjsum != 0) & (adjsum != 1) & is8simple
            remove[0, :] = False
            remove[-1, :] = False
            remove[:, 0] = False
            remove[:, -1] = False
            if remove.any():
                fg = fg & (~remove)
                changed = True
        if not changed:
            break
    return (fg.astype(np.uint8) * 255), it + 1


def _degree(x1, y1, x2, y2):
    dx = x2 - x1
    dy = y2 - y1
    if abs(dx) < 1e-12:
        return 90.0 if dy >= 0 else -90.0
    return math.degrees(math.atan(dy / dx))


def _xwb(deg, center, origin, ratio):
    origin = int(origin)  # Preserve C++ parameter conversion (towards zero).
    if deg > 0:
        return center - (origin - deg) * ratio
    if deg < 0:
        return center + (origin + deg) * ratio
    return 0.0


def _branch_0_3(deg, a):
    if 20 + a < deg < 90:
        return _xwb(deg, 3, 90, 0.03), ">20+a"
    if 6 + a <= deg <= 20 + a:
        return _xwb(deg, 1, 20 + a, 0.07), "6+a..20+a"
    if 0 <= deg < 6 + a:
        return 0.0, "0..6+a"
    if -90 < deg < -75:
        return 3.0, "full_scale"
    return None, None


def _branch_0_12_lt37(deg, a):
    if deg <= 90 and deg > 20.44 + a:
        return _xwb(deg, 12, 90, 0.110), ">20.44+a"
    if 6 + a <= deg <= 20.44 + a:
        return _xwb(deg, 4, 20.44 + a, 0.278), "6+a..20.44+a"
    if a <= deg < 6 + a:
        return 0.0, "a..6+a"
    if -90 < deg < -75:
        return 12.0, "full_scale"
    return None, None


def _branch_0_12_gt37(deg, a):
    if deg <= 90 and deg > 11.6 + a:
        return _xwb(deg, 12, 90, 0.12), ">11.6+a"
    if a <= deg <= 11.6 + a:
        return _xwb(deg, 2, 11.6 + a, 0.172), "a..11.6+a"
    if a <= deg < 6 + a:
        return 0.0, "a..6+a"
    if -90 < deg < -75:
        return 12.0, "full_scale"
    return None, None


def _branch_0_600(deg, a):
    if 65.16 + a < deg < 90:
        return _xwb(deg, 600, 90, 12.5), ">65.16+a"
    if -90 < deg < -75:
        return 600.0, "full_scale"
    if 44.06 + a < deg <= 65.16 + a:
        return _xwb(deg, 300, 65.16 + a, 4.739), "44.06+a..65.16+a"
    if 17.323 + a < deg <= 44.06 + a:
        return _xwb(deg, 200, 44.06 + a, 3.74), "17.323+a..44.06+a"
    if 5.564 + a < deg <= 17.323 + a:
        return _xwb(deg, 100, 17.323 + a, 8.504), "5.564+a..17.323+a"
    if a <= deg < 5.564 + a:
        return 0.0, "a..5.564+a"
    return None, None


def _branch_0_130(deg, a):
    if 13.93 + a < deg < 90:
        return _xwb(deg, 130, 90, 1.04), ">13.93+a"
    if 0 <= deg <= 15.11 + a:
        return _xwb(deg, 50, 13.93 + a, 3.31), "0..15.11+a"
    if -90 < deg < -75:
        return 130.0, "full_scale"
    if deg < 0:
        return 0.0, "negative"
    return None, None


def _branch_xdlb_150(deg, a):
    v = _xwb(deg, 150, 90, 150.0 / (90 - a)) if abs(90 - a) > 1e-9 else 0.0
    if -90 < deg < -75:
        v = 150.0
    return v, "linear_150"


def _branch_xdlb_75(deg, a):
    v = _xwb(deg, 75, 90, 75.0 / (90 - a)) if abs(90 - a) > 1e-9 else 0.0
    if -90 < deg < -75:
        v = 75.0
    return v, "linear_75"


BRANCHES = {
    "ddy_dianliu_0_3": (_branch_0_3, 0.0, 3.0, "strict"),
    "ddy_dianya_0_12_xiaoyu37": (_branch_0_12_lt37, 0.0, 12.0, "strict"),
    "ddy_dianya_0_12_dayu37": (_branch_0_12_gt37, 0.0, 12.0, "strict"),
    "ddy_dianliu_0_600": (_branch_0_600, 0.0, 600.0, "inclusive"),
    "ddy_dianya_0_130": (_branch_0_130, 0.0, 130.0, "strict"),
    "ddy_xdlb_0_150": (_branch_xdlb_150, 0.0, 150.0, "strict"),
    "ddy_xdlb_0_75": (_branch_xdlb_75, 0.0, 75.0, "strict"),
}


def preprocess(gray_bgr):
    """与 detect_core.cpp 相同的预处理，返回 (thinned, stages)。"""
    gray = cv2.cvtColor(gray_bgr, cv2.COLOR_BGR2GRAY) if gray_bgr.ndim == 3 else gray_bgr
    eq = cv2.equalizeHist(gray)
    inv = cv2.bitwise_not(eq)
    blur = cv2.medianBlur(inv, 3)
    _, two = cv2.threshold(blur, 180, 255, cv2.THRESH_BINARY)
    two = cv2.medianBlur(two, 5)
    thinned, iters = thin(two)
    return thinned, {"shape": list(gray.shape), "thinning_iterations": iters,
                     "fg_frac": float(np.mean(thinned > 0))}


def _hough(img, threshold, min_len, max_gap):
    lines = cv2.HoughLinesP(img, 1, math.pi / 360.0, threshold, minLineLength=min_len, maxLineGap=max_gap)
    if lines is None:
        return []
    return [tuple(map(float, l[0])) for l in lines]


def run_original(gray_bgr, fn_name, roi_frac=(0.20, 0.20, 0.67, 0.66), hough=(50, 40, 100),
                 tilt_hough=(50, 50, 100), work_scale=1.0):
    """忠实执行原表型函数。返回候选、tilt、结果与失败原因。"""
    if fn_name not in FUNCTIONS:
        return {"status": "error", "reason": "unknown_function", "value": None}
    img = gray_bgr
    if work_scale != 1.0:
        img = cv2.resize(img, None, fx=work_scale, fy=work_scale, interpolation=cv2.INTER_CUBIC)
    thinned, stages = preprocess(img)
    h, w = thinned.shape
    tilt_lines = _hough(thinned, *tilt_hough)
    a = 0.0
    tilt_found = False
    tilt_degrees = []
    for (x1, y1, x2, y2) in tilt_lines:
        deg = _degree(x1, y1, x2, y2)
        tilt_degrees.append(deg)
        if 0 < abs(deg) < 15:
            a = deg
            tilt_found = True
            break
    x0 = int(roi_frac[0] * w)
    y0 = int(roi_frac[1] * h)
    rw = int(roi_frac[2] * w)
    rh = int(roi_frac[3] * h)
    x1r, y1r = min(w, x0 + rw), min(h, y0 + rh)
    roi = thinned[y0:y1r, x0:x1r]
    lines = _hough(roi, *hough)
    retry = False
    if not lines:
        retry = True
        lines = _hough(roi, 20, 20, 100)
    fn, lo, hi, accept = BRANCHES[fn_name]
    cands = []
    total = 0.0
    n = 0
    for (x1, y1, x2, y2) in lines:
        deg = _degree(x1, y1, x2, y2)
        val, branch = fn(deg, a)
        if val is None:
            cands.append({"deg": round(deg, 3), "value": None, "branch": None,
                          "length": round(math.hypot(x2 - x1, y2 - y1), 1), "accepted": False})
            continue
        ok = (lo < val <= hi) if accept == "strict" else (lo <= val <= hi)
        if ok:
            total += val
            n += 1
        cands.append({"deg": round(deg, 3), "value": round(float(val), 4), "branch": branch,
                      "length": round(math.hypot(x2 - x1, y2 - y1), 1), "accepted": bool(ok)})
    status = "ok" if n > 0 else "no_candidate"
    value = round(total / n, 4) if n > 0 else None
    return {
        "status": status,
        "reason": None if n > 0 else "no_accepted_line_candidate",
        "value": value,
        "legacy_value": 0.0 if n == 0 else value,
        "legacy_note": "原程序在无合格候选时因 0/0 落入 result=0，此 0 不是读数" if n == 0 else None,
        "function": fn_name,
        "declared_max": FUNCTIONS[fn_name]["declared_max"],
        "tilt_deg": round(float(a), 3),
        "tilt_source": "first_line_abs_deg_lt15" if tilt_found else "none",
        "n_lines": len(lines),
        "n_candidates": len(cands),
        "n_accepted": n,
        "hough_retry": retry,
        "roi": [x0, y0, x1r, y1r],
        "roi_frac": list(roi_frac),
        "stages": stages,
        "candidates": cands[:40],
        "candidate_values": [c["value"] for c in cands if c["accepted"]],
    }


def pointer_angle(gray_bgr, pivot, radius_px, angle_tol=25.0, work_scale=1.0):
    """适配版：复用细化 + HoughLinesP，用档案转轴筛出指针线并给出真实图像角度。

    这不是原算法：原算法把线角度代入固定分段公式，这里只借用它的前端。
    """
    img = gray_bgr
    if work_scale != 1.0:
        img = cv2.resize(img, None, fx=work_scale, fy=work_scale, interpolation=cv2.INTER_CUBIC)
    thinned, stages = preprocess(img)
    h, w = thinned.shape
    cx, cy = pivot[0] * work_scale, pivot[1] * work_scale
    r = radius_px * work_scale
    lines = _hough(thinned, 30, max(18, int(0.18 * r)), 60)
    cands = []
    for (x1, y1, x2, y2) in lines:
        length = math.hypot(x2 - x1, y2 - y1)
        d1 = math.hypot(x1 - cx, y1 - cy)
        d2 = math.hypot(x2 - cx, y2 - cy)
        # 线段延长线到转轴的距离
        nx, ny = (-(y2 - y1) / length, (x2 - x1) / length)
        dist = abs(nx * (cx - x1) + ny * (cy - y1))
        if dist > 0.07 * max(w, h):
            continue
        tip = (x1, y1) if d1 > d2 else (x2, y2)
        ang = math.degrees(math.atan2(tip[1] - cy, tip[0] - cx)) % 360.0
        far = max(d1, d2)
        if far > 1.2 * r:
            continue
        cands.append({"angle": ang, "length": length / work_scale, "dist": dist / work_scale,
                      "tip": [tip[0] / work_scale, tip[1] / work_scale]})
    if not cands:
        return {"angle_deg": None, "source": "sst_hough_adapted", "reason": "no_line_near_pivot",
                "n_lines": len(lines), "stages": stages}
    cands.sort(key=lambda c: -c["length"])
    ref = cands[0]["angle"]
    group = [c for c in cands if min(abs(c["angle"] - ref), 360 - abs(c["angle"] - ref)) <= 6.0]
    angs = sorted(c["angle"] for c in group)
    med = float(np.median(angs))
    return {"angle_deg": round(med, 3), "source": "sst_hough_adapted",
            "n_lines": len(lines), "n_candidates": len(cands), "n_group": len(group),
            "spread_deg": round(float(np.ptp(angs)), 3) if len(angs) > 1 else 0.0,
            "stages": stages, "reason": None}
