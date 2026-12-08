# -*- coding: utf-8 -*-
"""把 OCR 文本变成可判定的记号：单位、刻度数字、型号、年份、变比、精度等级。

设计原则
--------
* 文本只提供“候选”，是否属于刻度由几何证据（弧上位置、单调性、间距）决定；
  这里绝不用“最大数字 = 量程”这类规则。
* 每个判定都带 evidence 字段，便于人工复核与报告引用。
"""
from __future__ import division

import math
import re
import unicodedata

# 单位表：symbol -> (family, 中文名)。只收常见工业指针表单位。
UNIT_TABLE = {
    "A": ("current", "电流"),
    "mA": ("current", "电流"),
    "uA": ("current", "电流"),
    "kA": ("current", "电流"),
    "V": ("voltage", "电压"),
    "mV": ("voltage", "电压"),
    "kV": ("voltage", "电压"),
    "W": ("power", "功率"),
    "kW": ("power", "功率"),
    "MW": ("power", "功率"),
    "var": ("reactive_power", "无功功率"),
    "kvar": ("reactive_power", "无功功率"),
    "Pa": ("pressure", "压力"),
    "hPa": ("pressure", "压力"),
    "kPa": ("pressure", "压力"),
    "MPa": ("pressure", "压力"),
    "bar": ("pressure", "压力"),
    "mbar": ("pressure", "压力"),
    "psi": ("pressure", "压力"),
    "kgf/cm2": ("pressure", "压力"),
    "mmH2O": ("pressure", "压力"),
    "C": ("temperature", "温度"),
    "F": ("temperature", "温度"),
    "mPa": ("pressure", "压力"),
    "K": ("temperature", "温度"),
    "%": ("percent", "百分比"),
    "Hz": ("frequency", "频率"),
    "kHz": ("frequency", "频率"),
    "rpm": ("speed", "转速"),
    "r/min": ("speed", "转速"),
    "m/s": ("speed", "速度"),
    "m3/h": ("flow", "流量"),
    "L/min": ("flow", "流量"),
    "L/h": ("flow", "流量"),
    "t/h": ("flow", "流量"),
    "mm": ("length", "长度/位移"),
    "cm": ("length", "长度/位移"),
    "m": ("length", "长度/位移"),
    "kg": ("mass", "重量"),
    "t": ("mass", "重量"),
    "N": ("force", "力"),
    "kN": ("force", "力"),
    "pH": ("ph", "酸碱度"),
    "Ohm": ("resistance", "电阻"),
    "kOhm": ("resistance", "电阻"),
    "MOhm": ("resistance", "电阻"),
    "dB": ("level", "电平"),
}

# OCR 常见形近字符 -> 规范单位符号。只在 token 本身就是单位候选时使用。
UNIT_ALIASES = {
    "Α": "A", "А": "A", "a": "A",
    "Ⅴ": "V", "v": "V", "ν": "V",
    "ＭＰａ": "MPa", "Mpa": "MPa", "MPA": "MPa",
    "kpa": "kPa", "KPa": "kPa", "KPA": "kPa",
    "bar": "bar", "Bar": "bar", "BAR": "bar",
    "pai": "psi", "PSI": "psi",
    "℃": "C", "°C": "C", "°c": "C", "OC": "C",
    "％": "%", "o/o": "%",
}

MODEL_PATTERNS = [
    re.compile(r"^\d{1,2}[LCTDPQ]\d{1,2}(-[A-Z0-9]{1,4})?$"),
    re.compile(r"^[LCTDPQ]\d{1,2}$"),
    # 6L2 常被读成 GL2/BL2/SL2/6LZ/612/6l2；记录 fuzzy 证据，不当成刻度数字。
    re.compile(r"^[6GBS][LI1][2Zz]$"),
    re.compile(r"^6[LI1]2$"),
]
# 单字母单位：只接受 A / V（本类表最常见的电流/电压标识）。
# 温度必须带“°”或“℃”才算，避免把型号里的 C 当成摄氏度。
SINGLE_LETTER_UNITS = {"A", "V", "W", "K", "N", "M", "T", "%"}
TEMP_MARKS = ("°", "℃", "˚")
RATIO_PATTERN = re.compile(r"^\d{1,4}\s*[/:]\s*\d{1,4}\s*A?$")
YEAR_PATTERN = re.compile(r"^(19|20)\d{2}$")
CLASS_VALUES = {0.1, 0.2, 0.5, 1.0, 1.5, 2.5, 5.0}
AUX_PATTERN = re.compile(r"^(AC|DC)?\s*\d{2,3}\s*V$", re.IGNORECASE)
MULT_PATTERN = re.compile(r"(?:[xX×*]\s*(10|100|1000))|(?:(10|100|1000)\s*[xX×*])")


def normalize(text):
    if text is None:
        return ""
    s = unicodedata.normalize("NFKC", str(text))
    s = s.replace("\u3000", " ")
    s = re.sub(r"\s+", "", s)
    return s.strip()


def canon_unit(text):
    s = normalize(text)
    if s in UNIT_TABLE:
        return s
    if s in UNIT_ALIASES:
        return UNIT_ALIASES[s]
    # 允许 "0-1.6MPa" 这类与数字连写的单位：只在明确多字符单位时抽取。
    for sym in sorted(UNIT_TABLE, key=len, reverse=True):
        if len(sym) >= 2 and s.endswith(sym):
            return sym
        if len(sym) >= 3 and sym in s:
            return sym
    return None


def _digit_fix(s):
    """把数字串里的形近字母改回数字；只有原本已含数字才做。"""
    if not re.search(r"\d", s):
        return s
    table = {"O": "0", "o": "0", "D": "0", "I": "1", "l": "1", "|": "1", "Z": "2", "S": "5", "B": "8"}
    out = "".join(table.get(ch, ch) for ch in s)
    return out


def parse_number(text):
    """返回 (value, decimals, cleaned_text) 或 None。"""
    s = normalize(text)
    if not s:
        return None
    s2 = _digit_fix(s)
    s2 = s2.replace("，", ".").replace(",", ".")
    m = re.fullmatch(r"([+-]?)(\d+)(?:\.(\d+))?", s2)
    if not m:
        return None
    sign, whole, frac = m.group(1), m.group(2), m.group(3)
    if len(whole) > 1 and whole.startswith("0"):
        return None
    try:
        val = float((whole + ("." + frac if frac else "")))
    except ValueError:
        return None
    if sign == "-":
        val = -val
    return val, (len(frac) if frac else 0), s2


def kind_of(token):
    """纯文本层面的记号类型；几何阶段还会再筛。"""
    t = normalize(token.get("text", ""))
    raw = str(token.get("text", ""))
    if not t:
        return {"kind": "empty", "text": t}
    if any(m in raw for m in TEMP_MARKS) and re.search(r"[Ff]", raw):
        return {"kind": "unit", "text": t, "unit": "F", "family": "temperature", "family_label": "温度"}
    if any(m in raw for m in TEMP_MARKS) and re.search(r"[Cc℃]", raw):
        return {"kind": "unit", "text": t, "unit": "C", "family": "temperature",
                "family_label": "温度"}
    num = parse_number(t)
    if num is not None:
        val, dec, clean = num
        out = {"kind": "number", "text": t, "value": val, "decimals": dec, "clean": clean}
        if YEAR_PATTERN.match(clean):
            out["year_like"] = True
        if val in CLASS_VALUES:
            out["class_like"] = True
        # 形近型号的纯数字（612 实为 6L2）不参与刻度链
        if re.match(r"^6[LI1]2$", clean):
            return {"kind": "model", "text": t, "fuzzy": True}
        return out
    unit = canon_unit(t)
    if unit is not None:
        if len(unit) == 1 and unit.upper() not in SINGLE_LETTER_UNITS:
            return {"kind": "text", "text": t}
        unit = unit.upper() if len(unit) == 1 and unit.upper() in UNIT_TABLE else unit
        fam, label = UNIT_TABLE[unit]
        return {"kind": "unit", "text": t, "unit": unit, "family": fam, "family_label": label}
    if RATIO_PATTERN.match(t):
        return {"kind": "ratio", "text": t}
    for pat in MODEL_PATTERNS:
        if pat.match(t):
            fuzzy = bool(re.match(r"^[6GBS][LI1][2Zz]$", t))
            return {"kind": "model", "text": t, "fuzzy": fuzzy}
    if AUX_PATTERN.match(t):
        return {"kind": "aux_voltage", "text": t}
    if re.fullmatch(r"[A-Za-z][A-Za-z\-\.]{2,}", t):
        return {"kind": "word", "text": t}
    return {"kind": "text", "text": t}


def find_multiplier(text):
    s = normalize(text)
    m = MULT_PATTERN.search(s)
    if not m:
        return None
    return float(m.group(1) or m.group(2))


def number_splits(token):
    """合并数字的拆分候选（如 '4050' -> 40/50，'400500' -> 400/500）。

    支持 810→8/10、4050→40/50 及 400500→400/500 等粘连。
    每段不得有前导零、必须严格递增；不凭拆分候选直接确认量程。
    位置沿文字框长边按段中心偏移，交给几何阶段判定。
    """
    t = normalize(token.get("text", ""))
    s = _digit_fix(t)
    if not re.fullmatch(r"\d{3}|\d{4}|\d{5}|\d{6}", s):
        return []
    schemes = {3:[(1,2)],4:[(2,2)],5:[(2,3),(3,2)],6:[(3,3),(2,2,2)]}[len(s)]
    out = []
    for widths in schemes:
        if sum(widths) != len(s):
            continue
        parts, pos = [], 0
        ok = True
        for w in widths:
            p = s[pos:pos + w]
            pos += w
            if len(p) > 1 and p.startswith("0"):
                ok = False
                break
            parts.append(p)
        if not ok:
            continue
        vals = [float(p) for p in parts]
        if len(set(vals)) != len(vals) or any(vals[i] >= vals[i + 1] for i in range(len(vals) - 1)):
            continue
        ang = float(token.get("angle", 0.0)) or 0.0
        dx, dy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
        length = max(token.get("w", 0.0), token.get("h", 0.0))
        for i, p in enumerate(parts):
            frac = (sum(widths[:i])+widths[i]/2.0)/sum(widths)-.5
            out.append({
                "text": p,
                "value": vals[i],
                "decimals": 0,
                "cx": token["cx"] + dx * frac * length,
                "cy": token["cy"] + dy * frac * length,
                "w": token.get("w", 0.0) / len(parts),
                "h": token.get("h", 0.0),
                "angle": ang,
                "score": token.get("score", 0.0) * 0.9,
                "split_of": t,
                "split_index": i,
            })
    return out
