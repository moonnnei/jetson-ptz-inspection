# -*- coding: utf-8 -*-
"""诊断可视化：OCR 框、刻度链、转轴、读数坐标系、指针与结论。

图内文字用 ASCII（OpenCV 自带字体不含中文）；中文结论写在 JSON/CSV/Markdown 中。
"""
from __future__ import division

import math

import cv2
import numpy as np

from . import imageio

C_SCALE = (60, 200, 60)
C_UNIT = (230, 140, 30)
C_OTHER = (120, 120, 120)
C_PIVOT = (0, 0, 255)
C_ARC = (0, 200, 230)
C_PTR = (255, 0, 255)


def _put(img, text, org, color, scale=0.5, thick=1):
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(img, text, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thick, cv2.LINE_AA)


def render(profile, img_bgr, tokens=None, read_result=None, scale=2.0, out_path=None):
    h, w = img_bgr.shape[:2]
    canvas = cv2.resize(img_bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_CUBIC)
    sc = profile["scale"]
    center = sc.get("center")
    frame = sc.get("frame") or {}
    start, span = frame.get("start_deg"), frame.get("span_deg")
    r = float(sc.get("radius_px") or 0) * scale
    pivot = (float(center[0]) * scale, float(center[1]) * scale) if center else None

    chain_texts = {l["text"] for l in sc["labels"]}
    unit_texts = {e["text"] for e in profile["display"].get("unit_evidence", [])}
    for tok in tokens or []:
        q = np.array(tok["quad"], np.float32) * scale
        if tok["text"] in chain_texts:
            color, thick = C_SCALE, 2
        elif tok["text"] in unit_texts:
            color, thick = C_UNIT, 2
        else:
            color, thick = C_OTHER, 1
        cv2.polylines(canvas, [q.astype(np.int32)], True, color, thick, cv2.LINE_AA)
        _put(canvas, tok["text"], (int(q[:, 0].min()), int(q[:, 1].min()) - 4), color, 0.42)

    # 观测到的刻度环（旁证，虚线段）
    arc = sc.get("arc_observed") or {}
    if pivot and arc.get("start_deg") is not None:
        rr = float(arc["radius_px"]) * scale
        for k in range(0, 60, 2):
            a1 = math.radians(arc["start_deg"] + arc["span_deg"] * k / 60.0)
            a2 = math.radians(arc["start_deg"] + arc["span_deg"] * (k + 1) / 60.0)
            cv2.line(canvas, (int(pivot[0] + rr * math.cos(a1)), int(pivot[1] + rr * math.sin(a1))),
                     (int(pivot[0] + rr * math.cos(a2)), int(pivot[1] + rr * math.sin(a2))),
                     (0, 140, 255), 2, cv2.LINE_AA)

    # 读数坐标系
    if pivot and start is not None and span:
        pts = []
        for i in range(81):
            a = math.radians(start + span * i / 80.0)
            pts.append([int(pivot[0] + r * math.cos(a)), int(pivot[1] + r * math.sin(a))])
        cv2.polylines(canvas, [np.array(pts, np.int32)], False, C_ARC, 2, cv2.LINE_AA)
        for ang, col in ((start, C_ARC), (start + span, (0, 120, 255))):
            ar = math.radians(ang)
            cv2.line(canvas, (int(pivot[0]), int(pivot[1])),
                     (int(pivot[0] + r * 1.05 * math.cos(ar)), int(pivot[1] + r * 1.05 * math.sin(ar))),
                     col, 1, cv2.LINE_AA)
        _put(canvas, "frame %.1f..%.1f" % (start % 360, (start + span) % 360),
             (int(pivot[0] + r * 0.3), int(pivot[1] - r * 0.15)), C_ARC, 0.42)

    if pivot:
        cv2.drawMarker(canvas, (int(pivot[0]), int(pivot[1])), C_PIVOT, cv2.MARKER_CROSS, 18, 2)

    ptr = (read_result or {}).get("diagnostics", {}).get("pointer") or {}
    ang = (read_result or {}).get("angle_deg")
    if pivot and ang is None:
        ang = ptr.get("line_angle")
    if pivot and ang is not None:
        ar = math.radians(float(ang))
        tip = (int(pivot[0] + r * 0.98 * math.cos(ar)), int(pivot[1] + r * 0.98 * math.sin(ar)))
        cv2.line(canvas, (int(pivot[0]), int(pivot[1])), tip, C_PTR, 2, cv2.LINE_AA)

    for lab in sc["labels"]:
        if not pivot:
            break
        a = math.radians(float(lab["angle_deg"]))
        p = (int(pivot[0] + r * 0.9 * math.cos(a)), int(pivot[1] + r * 0.9 * math.sin(a)))
        cv2.circle(canvas, p, 4, C_SCALE, -1)
        _put(canvas, str(lab["value"]), (p[0] + 5, p[1] + 4), C_SCALE, 0.45)

    head = ["%s  type=%s unit=%s range=%s..%s (%s, incomplete=%s)" % (
        profile["instrument"].get("id"), profile["display"].get("type"),
        profile["display"].get("unit"), sc.get("range_min"), sc.get("range_max"),
        sc.get("range_source"), sc.get("range_incomplete"))]
    if read_result:
        head.append("read: %s value=%s angle=%s conf=%s reason=%s" % (
            read_result.get("status"), read_result.get("value"), read_result.get("angle_deg"),
            read_result.get("confidence"), read_result.get("reason")))
    else:
        head.append("labels=%s conf=%s" % ([l["text"] for l in sc["labels"]], sc.get("range_confidence")))
    y = 20
    for line in head:
        _put(canvas, line, (8, y), (255, 255, 255), 0.5)
        y += 20
    _put(canvas, "chain=green unit=blue pivot=red frame=cyan ticks=orange pointer=magenta",
         (8, canvas.shape[0] - 10), (200, 200, 200), 0.42)

    if out_path:
        imageio.save_bgr(out_path, canvas)
    return canvas
