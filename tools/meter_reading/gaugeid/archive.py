# -*- coding: utf-8 -*-
"""仪表档案（gauge-profile/2）：自动生成、人工纠正、确认、哈希与持久化。

档案只描述“这块表是什么、刻度怎么映射”，不含任何采集/云台字段；
读数模块只依赖本文件与一张图。
"""
from __future__ import division

import io
import copy
import datetime
import hashlib
import json
import os

from . import PROFILE_SCHEMA, PIPELINE, __version__
from . import imageio


def _now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def digest(obj):
    return hashlib.sha256(canonical(obj).encode("utf8")).hexdigest()


TYPE_LABELS = {
    "current": "电流表", "voltage": "电压表", "power": "功率表", "reactive_power": "无功功率表",
    "pressure": "压力表", "temperature": "温度表", "percent": "百分比表", "frequency": "频率表",
    "speed": "转速/速度表", "flow": "流量表", "length": "长度/位移表", "mass": "重量表",
    "force": "测力表", "ph": "pH 表", "resistance": "电阻表", "level": "电平表", "unknown": "未知表型",
}


def build_profile(instrument, image_path, fields, diag, ocr_meta=None, notes=None):
    """组装档案。instrument: {id, name, scene_id?, source?}。"""
    img_sha = imageio.sha256_file(image_path) if os.path.isfile(image_path) else None
    unit = fields.get("unit") or {}
    rng = fields.get("range") or {}
    arc = fields.get("arc") or {}
    chain = fields.get("chain") or {}
    family = unit.get("family", "unknown")
    profile = {
        "schema": PROFILE_SCHEMA,
        "id": "gp-" + (img_sha or digest(instrument))[:16],
        "instrument": {
            "id": instrument.get("id"),
            "name": instrument.get("name"),
            "scene_id": instrument.get("scene_id"),
            "source": instrument.get("source"),
        },
        "source": {
            "image_sha256": img_sha,
            "image_name": os.path.basename(image_path),
            "image_size": diag.get("image_size"),
            "captured_at": instrument.get("captured_at"),
            "ocr": ocr_meta or {},
            "pipeline": PIPELINE,
            "created_at": _now(),
        },
        "display": {
            "type": family,
            "type_label": TYPE_LABELS.get(family, "未知表型"),
            "type_confidence": unit.get("confidence", 0.0),
            "unit": unit.get("unit"),
            "unit_confidence": unit.get("confidence", 0.0),
            "unit_evidence": unit.get("evidence", []),
            "unit_alternatives": unit.get("alternatives", []),
            "model_code": (fields.get("model") or {}).get("code"),
            "model_confidence": 0.55 if (fields.get("model") or {}).get("fuzzy") else 0.75,
            "multiplier": fields.get("multiplier"),
            "non_scale_text": fields.get("non_scale_text", []),
        },
        "scale": {
            "range_candidates": rng.get("range_candidates", []),
            "labels": fields.get("labels", []),
            "chain": chain,
            "alternative_chains": fields.get("alternative_chains", []),
            "mapping": {
                "kind": rng.get("mapping_kind", "linear"),
                "anchors": rng.get("anchors", []),
                "label_step": rng.get("label_step"),
                "coverage": rng.get("coverage"),
                "decimals": rng.get("decimals", 0),
            },
            "frame": rng.get("frame"),
            "center": fields.get("pivot"),
            "radius_px": fields.get("radius_px"),
            "arc_observed": arc.get("observed_tick_arc"),
            "range_min": rng.get("range_min"),
            "range_max": rng.get("range_max"),
            "range_source": rng.get("range_source", "unknown"),
            "range_confidence": rng.get("range_confidence", 0.0),
            "range_incomplete": bool(rng.get("range_incomplete", True)),
            "extrapolation": rng.get("extrapolation"),
        },
        "reading": {
            "preferred_backend": "generic_pointer",
            "sst_function": None,
            "value_verified": False,
            "accuracy_scope": "not_accuracy_validated",
        },
        "state": {
            "value": fields.get("state", "uncertain"),
            "confirmed": False,
            "confirmed_by": None,
            "confirmed_at": None,
            "notes": notes or [],
            "warnings": fields.get("warnings", []),
            "diagnostics": diag,
        },
        "overrides": [],
        "provenance": {"pipeline": PIPELINE, "version": __version__, "created_at": _now()},
    }
    profile["sha256"] = digest(_strip_hash(profile))
    return profile


def _strip_hash(profile):
    p = copy.deepcopy(profile)
    p.pop("sha256", None)
    return p


def profile_sha(profile):
    return digest(_strip_hash(profile))


def verify(profile):
    want = profile.get("sha256")
    got = profile_sha(profile)
    return {"ok": want == got, "expected": want, "computed": got}


def save(path, profile):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=1, allow_nan=False)
    os.replace(tmp, path)
    return path


def load(path):
    with io.open(path, "r", encoding="utf8") as f:
        profile = json.load(f)
    check = verify(profile)
    if not check["ok"]:
        raise ValueError("profile_sha256_mismatch")
    return profile


def frame_from_anchors(anchors, lower, upper):
    """由锚点（角度, 值）与量程端点重建读数坐标系；不合理的跨度返回 None。"""
    pts = sorted([(float(a["angle"]), float(a["value"])) for a in anchors])
    if len(pts) < 2 or lower is None or upper is None:
        return None
    angs = [p[0] for p in pts]
    vals = [p[1] for p in pts]
    label_span = angs[-1] - angs[0]
    s_lo = (vals[1] - vals[0]) / (angs[1] - angs[0]) if angs[1] != angs[0] else 0.0
    s_hi = (vals[-1] - vals[-2]) / (angs[-1] - angs[-2]) if angs[-1] != angs[-2] else 0.0
    if abs(s_lo) < 1e-9 or abs(s_hi) < 1e-9:
        return None
    a_lo = angs[0] + (lower - vals[0]) / s_lo
    a_hi = angs[-1] + (upper - vals[-1]) / s_hi
    if s_lo < 0 and s_hi < 0:
        a_lo, a_hi = a_hi, a_lo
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
            "anchor_values": [round(float(v), 6) for v in vals]}


def confirm(profile, overrides=None, operator="operator", note=None, accept=True, zero_anchor=None):
    """人工确认/纠正。overrides 例：{"unit": "A", "range_min": 0, "range_max": 30}。

    现值来源改为 manual，并保留原始自动值以便审计。
    """
    p = copy.deepcopy(profile)
    overrides = overrides or {}
    applied = {}
    allowed = {"unit", "range_min", "range_max", "type", "multiplier", "decimals", "range_source",
               "preferred_backend", "sst_function"}
    unknown = set(overrides) - allowed
    if unknown:
        raise ValueError("unsupported override keys: %s" % sorted(unknown))
    for key, value in overrides.items():
        if key == "unit":
            old = p["display"]["unit"]
            p["display"]["unit"] = value
            if value != old:
                p["display"]["unit_source"] = "manual"
                applied["unit"] = {"from": old, "to": value}
        elif key == "type":
            old = p["display"]["type"]
            p["display"]["type"] = value
            p["display"]["type_label"] = TYPE_LABELS.get(value, value)
            applied["type"] = {"from": old, "to": value}
        elif key == "range_min":
            applied["range_min"] = {"from": p["scale"]["range_min"], "to": float(value)}
            p["scale"]["range_min"] = float(value)
        elif key == "range_max":
            applied["range_max"] = {"from": p["scale"]["range_max"], "to": float(value)}
            p["scale"]["range_max"] = float(value)
        elif key == "multiplier":
            p["display"]["multiplier"] = None if value is None else {"factor": float(value), "source": "manual"}
            applied["multiplier"] = value
        elif key == "decimals":
            p["scale"]["mapping"]["decimals"] = int(value)
            applied["decimals"] = int(value)
        elif key == "range_source":
            p["scale"]["range_source"] = value
            applied["range_source"] = value
        elif key == "preferred_backend":
            p["reading"]["preferred_backend"] = value
            applied["preferred_backend"] = value
        elif key == "sst_function":
            p["reading"]["sst_function"] = value
            applied["sst_function"] = value
    if applied:
        p["overrides"].append({"at": _now(), "by": operator, "changes": applied, "note": note})
        if "range_min" in applied or "range_max" in applied:
            p["scale"]["range_source"] = "manual"
            p["scale"]["range_confidence"] = 1.0
            p["scale"]["range_incomplete"] = False
            p["scale"]["frame"] = frame_from_anchors(p["scale"]["mapping"].get("anchors", []),
                                                      p["scale"]["range_min"], p["scale"]["range_max"])
    if zero_anchor is not None:
        p["scale"]["zero_anchor"] = {"angle_deg": float(zero_anchor), "source": "operator_confirmed",
                                     "assumes_pointer_at_lower_stop": True}
        applied["zero_anchor"] = float(zero_anchor)
    if accept:
        p["state"]["confirmed"] = True
        p["state"]["confirmed_by"] = operator
        p["state"]["confirmed_at"] = _now()
        p["state"]["value"] = "confirmed"
        if note:
            p["state"]["notes"].append(note)
    else:
        p["state"]["confirmed"] = False
        p["state"]["value"] = "rejected"
        p["state"]["notes"].append(note or "rejected by %s" % operator)
    p["sha256"] = profile_sha(p)
    return p


def summary(profile):
    s = profile["scale"]
    d = profile["display"]
    return {
        "id": profile["instrument"]["id"],
        "type": d["type_label"],
        "unit": d["unit"],
        "range": [s["range_min"], s["range_max"]],
        "range_source": s["range_source"],
        "range_confidence": s["range_confidence"],
        "labels": [l["text"] for l in s["labels"]],
        "state": profile["state"]["value"],
        "confirmed": profile["state"]["confirmed"],
        "warnings": profile["state"]["warnings"],
    }
