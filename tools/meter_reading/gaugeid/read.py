# -*- coding: utf-8 -*-
"""独立读数接口：档案 + 一张图 -> 数值/单位/状态/诊断。

契约要点
--------
* 只依赖档案与图像；不读采集数据库、不控制相机、不写生产存储。
* 量程未确认时返回 uncalibrated 且 value=null，但角度/比例仍如实返回。
* 量程端点与刻度锚点共同定义读数坐标系；越界在数值域判断，同时保留几何比例。
* 原算法后端只在声明表型与档案一致时作为读数；否则保留原始输出、标 not_applicable，
  绝不把原程序“无候选时落到 0”的结果当读数。
* 所有失败都区分 error_class：input / profile / adapter / algorithm。
"""
from __future__ import division

import math
import time

import numpy as np

from . import READ_SCHEMA
from . import archive
from . import geometry
from . import imageio
from .readers import sst_port

DEFAULT_OPTIONS = {
    "backend": "auto",          # auto | generic_pointer | sst_hough | sst_original
    "sst_function": None,
    "allow_suggested": False,   # 未人工确认的档案是否允许出数
    "zero_slack_deg": None,     # None -> max(2.0, 3% of frame span)
    "over_range_deg": 0.5,
    "value_tolerance_frac": 0.005,
    "work_scale": 2.0,
}


def reading_frame(profile):
    """返回 (start_deg, span_deg)。zero_anchor 存在时以该角为坐标起点。"""
    sc = profile["scale"]
    frame = sc.get("frame") or {}
    start = frame.get("start_deg")
    span = frame.get("span_deg")
    anchor = sc.get("zero_anchor") or {}
    if anchor.get("angle_deg") is not None and start is not None and span is not None:
        a0 = float(anchor["angle_deg"])
        s = (float(frame["end_deg"]) - a0) % 360.0
        if 20.0 < s < 350.0:
            return a0, s
    if start is None or span is None:
        return None, None
    return float(start), float(span)


def mapping_points(profile):
    """[(offset_deg, value)]，首尾强制等于量程端点。"""
    sc = profile["scale"]
    start, span = reading_frame(profile)
    vmin, vmax = sc.get("range_min"), sc.get("range_max")
    if start is None or vmin is None or vmax is None:
        return [], None
    descending = sc.get("chain", {}).get("direction") == "ccw"
    anchors = sc["mapping"].get("anchors", [])
    if len(anchors) >= 2:
        ordered = sorted(anchors, key=lambda a: geometry.unwrap_near(float(a["angle"])-start, span/2.0))
        descending = ordered[-1]["value"] < ordered[0]["value"]
    pts = [(0.0, float(vmax if descending else vmin))]
    for a in sc["mapping"].get("anchors", []):
        off = geometry.unwrap_near(float(a["angle"]) - start, span / 2.0)
        if 0.4 < off < span - 0.4:
            pts.append((float(off), float(a["value"])))
    pts.append((float(span), float(vmin if descending else vmax)))
    pts.sort()
    return pts, float(span)


def value_at(pts, offset):
    if not pts:
        return None
    if len(pts) == 1:
        return float(pts[0][1])
    if offset < pts[0][0]:
        a,b=pts[:2]
        return a[1]+(offset-a[0])*(b[1]-a[1])/(b[0]-a[0])
    if offset > pts[-1][0]:
        a,b=pts[-2:]
        return b[1]+(offset-b[0])*(b[1]-a[1])/(b[0]-a[0])
    return float(np.interp(offset, [p[0] for p in pts], [p[1] for p in pts]))


def _pointer_confidence(ptr):
    src = ptr.get("source") or ""
    base = {"line+radial": 0.88, "line_only": 0.72, "radial_only": 0.58}.get(src, 0.3)
    if "tail_flip" in src:
        base -= 0.05
    sup = ptr.get("support_frac")
    if sup is not None:
        base *= min(1.0, 0.5 + 0.5 * float(sup) / 0.6)
    return max(0.0, min(0.95, base))


def _applicability(profile, fn):
    """原算法函数是否适用于当前档案表型。

    原函数把表型、量程、安装角度都写死在公式里，函数名/注释还互相矛盾，
    因此必须“表型已知 + 量程接近声明值”才允许把它当作读数；否则只保留
    原始输出用于诊断，不冒充本表的读数。
    """
    meta = sst_port.FUNCTIONS.get(fn)
    if not meta:
        return False, "unknown_function"
    sc = profile["scale"]
    fam = profile["display"].get("type")
    declared = meta["declared_unit_family"]
    if declared == "unknown":
        return False, "declared_unit_family_unknown"
    if fam in (None, "unknown"):
        return False, "profile_type_unknown"
    if declared != fam:
        return False, "unit_family_mismatch(%s!=%s)" % (declared, fam)
    vmax = sc.get("range_max")
    dmax = meta["declared_max"]
    if vmax is None or not dmax:
        return False, "profile_incomplete"
    ratio = float(vmax) / dmax
    if not (0.8 <= ratio <= 1.25):
        return False, "range_mismatch(profile_max=%s,declared=%s)" % (vmax, dmax)
    return True, "ok"


def _result(profile, image_sha256, image_path):
    return {
        "schema": READ_SCHEMA,
        "status": "error",
        "value": None,
        "unit": profile["display"].get("unit"),
        "angle_deg": None,
        "ratio": None,
        "backend": None,
        "profile_sha256": profile.get("sha256"),
        "image_sha256": image_sha256,
        "image_path": image_path,
        "instrument_id": profile["instrument"].get("id"),
        "value_verified": False,
        "accuracy_scope": "not_accuracy_validated",
        "error_class": None,
        "reason": "not_started",
        "diagnostics": {},
        "timing_ms": {},
    }


def read_array(profile, img_bgr, image_sha256=None, options=None, image_path=None):
    opt = dict(DEFAULT_OPTIONS)
    opt.update(options or {})
    t_start = time.time()
    try:
        out = _result(profile, image_sha256, image_path)
    except (KeyError, TypeError, AttributeError):
        return {"status":"error", "error_class":"profile", "reason":"invalid_profile_schema", "value":None}
    if img_bgr is None or getattr(img_bgr,"ndim",0) not in (2,3):
        out.update(status="error",error_class="input",reason="invalid_image");return out
    t0 = time.time()
    if not archive.verify(profile)["ok"]:
        out.update(status="error", error_class="profile", reason="profile_sha256_mismatch")
        return out
    sc = profile["scale"]
    if sc.get("range_min") is None or sc.get("range_max") is None:
        out.update(status="uncalibrated", error_class="profile", reason="range_not_determined")
        out["timing_ms"] = {"total": round((time.time() - t_start) * 1000, 1)}
        return out
    if not profile["state"].get("confirmed") and not opt["allow_suggested"]:
        out.update(status="uncalibrated", error_class="profile", reason="profile_not_confirmed")
        out["timing_ms"] = {"total": round((time.time() - t_start) * 1000, 1)}
        return out
    out["timing_ms"]["check"] = round((time.time() - t0) * 1000, 1)

    t0 = time.time()
    size = profile.get("source",{}).get("image_size")
    alignment = {"method":"identity"}
    if opt.get("reference_path"):
        from .registration import register
        try:
            expected=profile.get("source",{}).get("image_sha256")
            if expected and imageio.sha256_file(opt["reference_path"]) != expected:
                raise ValueError("reference_hash_mismatch")
            img_bgr, alignment = register(imageio.load_bgr(opt["reference_path"]),img_bgr)
        except (ValueError, OSError) as exc:
            out.update(status="unreadable",error_class="adapter",reason=str(exc));return out
    elif size and list(img_bgr.shape[1::-1]) != size:
        import cv2
        img_bgr=cv2.resize(img_bgr,tuple(map(int,size)),interpolation=cv2.INTER_AREA)
        alignment={"method":"size_normalization", "assumption":"same_crop_field_of_view"}
    out["diagnostics"]["alignment"]=alignment
    gray = imageio.to_gray(img_bgr)
    h, w = gray.shape
    k = int(max(7, round(0.03 * max(h, w)))) | 1
    bh = imageio.blackhat(gray, kernel=k)
    out["timing_ms"]["preprocess"] = round((time.time() - t0) * 1000, 1)

    center = sc.get("center") or [0.5 * w, 0.5 * h]
    r = float(sc.get("radius_px") or 0.35 * min(h, w))
    backend = opt["backend"]
    if backend == "auto":
        backend = profile.get("reading", {}).get("preferred_backend") or "generic_pointer"
    pts, span = mapping_points(profile)
    start, span = reading_frame(profile)

    t0 = time.time()
    if backend == "sst_original":
        fn = opt.get("sst_function") or profile.get("reading", {}).get("sst_function")
        if not fn:
            out.update(status="error", error_class="adapter", reason="sst_function_not_set")
            out["timing_ms"]["total"] = round((time.time() - t_start) * 1000, 1)
            return out
        ok, why = _applicability(profile, fn)
        original = sst_port.run_original(img_bgr, fn, work_scale=opt.get("work_scale", 1.0))
        original["applicable"] = bool(ok)
        original["applicability"] = why
        out["backend"] = "sst_original:" + fn
        out["diagnostics"]["original"] = original
        out["error_class"] = None
        if not ok:
            out.update(status="unreadable", error_class="adapter",
                       reason="original_backend_not_applicable:" + why, value=None)
        elif original["status"] != "ok":
            out.update(status="unreadable", error_class="algorithm",
                       reason="original_" + str(original.get("reason")))
        else:
            out.update(status="accepted", value=original["value"], reason="original_formula_matched_profile")
        out["timing_ms"]["read"] = round((time.time() - t0) * 1000, 1)
        out["timing_ms"]["total"] = round((time.time() - t_start) * 1000, 1)
        return out

    if span is None or not pts:
        out.update(status="uncalibrated", error_class="profile", reason="reading_frame_missing")
        out["timing_ms"]["total"] = round((time.time() - t_start) * 1000, 1)
        return out

    if backend == "sst_hough":
        ptr = sst_port.pointer_angle(img_bgr, tuple(center), r, work_scale=opt.get("work_scale", 2.0))
        ptr["backend"] = "sst_hough_adapted"
    else:
        ptr = geometry.detect_pointer(gray, bh, tuple(center), start, start + span,
                                      r, work_scale=opt.get("work_scale", 2.0))
        ptr["backend"] = "generic_pointer"
    out["backend"] = ptr["backend"]
    out["diagnostics"]["pointer"] = ptr
    out["timing_ms"]["read"] = round((time.time() - t0) * 1000, 1)

    if ptr.get("angle_deg") is None:
        out.update(status="unreadable", error_class="algorithm",
                   reason="pointer_not_found:" + str(ptr.get("source")))
        out["timing_ms"]["total"] = round((time.time() - t_start) * 1000, 1)
        return out

    offset = geometry.unwrap_near(ptr["angle_deg"] - start, span / 2.0)
    out["angle_deg"] = round(float(ptr["angle_deg"]), 3)
    out["ratio"] = round(float(offset / span), 4)
    out["diagnostics"]["offset_deg"] = round(float(offset), 3)
    out["diagnostics"]["frame"] = {"start_deg": round(start, 3), "span_deg": round(span, 3)}
    out["diagnostics"]["mapping"] = {"points": [[round(x, 3), round(y, 4)] for x, y in pts],
                                     "kind": sc["mapping"].get("kind")}
    raw = value_at(pts, offset)

    vmin, vmax = float(sc["range_min"]), float(sc["range_max"])
    vspan = vmax - vmin
    tol = float(opt["value_tolerance_frac"]) * vspan
    slack = opt["zero_slack_deg"]
    if slack is None:
        # 坐标系端点由标签外推得到，端点自身带有几度的外推不确定度；
        # 5% 跨度（至少 2.5°）用于接受“指针停在下止点”的情形。
        slack = max(2.5, 0.05 * span)
    slack = float(slack)
    over = float(opt["over_range_deg"])
    if offset < -slack or raw < vmin - max(tol, 0.01 * vspan):
        out.update(status="unreadable", error_class="algorithm", reason="pointer_below_range")
        out["diagnostics"]["raw_value"] = round(float(raw), 4)
        out["timing_ms"]["total"] = round((time.time() - t_start) * 1000, 1)
        return out
    if offset > span + over or raw > vmax + max(tol, 0.01 * vspan):
        out.update(status="unreadable", error_class="algorithm", reason="pointer_above_range")
        out["diagnostics"]["raw_value"] = round(float(raw), 4)
        out["timing_ms"]["total"] = round((time.time() - t_start) * 1000, 1)
        return out

    value = min(max(raw, vmin), vmax)
    pin_conf = _pointer_confidence(ptr)
    range_conf = float(sc.get("range_confidence") or 0.0)
    factor = (profile["display"].get("multiplier") or {}).get("factor",1.0)
    if not np.isfinite(factor) or factor <= 0:
        out.update(status="error",error_class="profile",reason="invalid_multiplier");return out
    out["dial_value"] = round(float(value),4)
    out["multiplier"] = factor
    out["value"] = round(float(value)*factor, 4)
    out["status"] = "accepted"
    at_low = abs(value - vmin) <= max(tol, 0.5 * abs(sc.get("mapping", {}).get("label_step") or 0) * 0.02)
    at_high = abs(value - vmax) <= max(tol, 1e-9)
    out["reason"] = "at_lower_limit" if at_low else ("at_upper_limit" if at_high else "pointer_in_range")
    out["confidence"] = round(float(pin_conf * (0.55 + 0.45 * range_conf)), 3)
    out["confidence_note"] = "启发式结构分，非校准概率"
    out["diagnostics"]["raw_value"] = round(float(raw), 4)
    out["diagnostics"]["pointer_confidence"] = round(pin_conf, 3)
    out["diagnostics"]["range_confidence"] = round(range_conf, 3)
    out["diagnostics"]["profile_state"] = profile["state"].get("value")
    out["timing_ms"]["total"] = round((time.time() - t_start) * 1000, 1)
    return out


def read_file(profile, image_path, options=None, expected_sha256=None):
    t0 = time.time()
    try:
        sha = imageio.sha256_file(image_path)
        img = imageio.load_bgr(image_path)
    except (OSError, ValueError) as exc:
        return {"status":"error","error_class":"input","reason":type(exc).__name__,"value":None}
    if expected_sha256 and sha != expected_sha256:
        return {"schema": READ_SCHEMA, "status": "error", "error_class": "input",
                "reason": "image_sha256_mismatch", "value": None,
                "expected_sha256": expected_sha256, "image_sha256": sha,
                "timing_ms": {"total": round((time.time() - t0) * 1000, 1)}}
    img = imageio.load_bgr(image_path)
    return read_array(profile, img, image_sha256=sha, options=options, image_path=image_path)
