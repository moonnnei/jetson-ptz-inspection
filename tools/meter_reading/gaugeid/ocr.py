# -*- coding: utf-8 -*-
"""OCR backend (RapidOCR / PP-OCR ONNX, CPU) and token merging.

The engine is the one already present in the project's research venv; nothing is
downloaded here. Every token keeps the variant, box and score that produced it so
a profile can be audited later.
"""
from __future__ import division

import os
import time

import cv2
import numpy as np

from . import imageio

_ENGINE = None


def get_engine(model_dir=None):
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        # Keep capture/NCNN and the web service responsive on a six-core TX2.
        # These limits configure ONNX Runtime, not just OpenMP's thread pool.
        threads=max(1,min(4,int(os.environ.get('INSPECTION_OCR_THREADS','2'))))
        _ENGINE = RapidOCR(intra_op_num_threads=threads,inter_op_num_threads=1)
    return _ENGINE


def _quad_iou(a, b):
    ax1, ay1 = min(p[0] for p in a), min(p[1] for p in a)
    ax2, ay2 = max(p[0] for p in a), max(p[1] for p in a)
    bx1, by1 = min(p[0] for p in b), min(p[1] for p in b)
    bx2, by2 = max(p[0] for p in b), max(p[1] for p in b)
    ix = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    iy = max(0.0, min(ay2, by2) - max(ay1, by1))
    inter = ix * iy
    ua = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    ub = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    return inter / (ua + ub - inter + 1e-9)


def _token(box, text, score, variant, scale):
    pts = [(float(p[0]) / scale, float(p[1]) / scale) for p in box]
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return {
        "text": text,
        "score": round(float(score), 4),
        "quad": [[round(x, 2), round(y, 2)] for x, y in pts],
        "cx": round(sum(xs) / 4.0, 2),
        "cy": round(sum(ys) / 4.0, 2),
        "w": round(max(xs) - min(xs), 2),
        "h": round(max(ys) - min(ys), 2),
        "angle": round(float(np.degrees(np.arctan2(pts[1][1] - pts[0][1], pts[1][0] - pts[0][0]))), 2),
        "variant": variant,
    }


def read_tokens(img_bgr, variants=("gray", "clahe4"), widths=(900, 1500), engine=None):
    """Run OCR over a few contrast/size variants and merge duplicate boxes.

    Returns (tokens, diagnostics). Tokens are in original-image coordinates.
    """
    engine = engine or get_engine()
    gray = imageio.to_gray(img_bgr)
    enh = imageio.enhance_variants(gray)
    raw = []
    timings = []
    for name in variants:
        base = enh[name]
        for width in widths:
            big, scale = imageio.resize_to_width(base, width)
            t0 = time.time()
            result, _ = engine(cv2.cvtColor(big, cv2.COLOR_GRAY2BGR))
            timings.append({"variant": name, "width": width, "ms": round((time.time() - t0) * 1000, 1),
                            "n": len(result or [])})
            for box, text, score in result or []:
                raw.append(_token(box, text, score, name, scale))

    # De-duplicate only identical readings of the same box. Different readings that
    # overlap are kept on purpose: a merged "400500" plus its two halves "400"/"500"
    # must both survive so the arc-chain stage can arbitrate with geometry instead
    # of trusting whichever OCR variant happened to score higher.
    merged = []
    for tok in sorted(raw, key=lambda t: -t["score"]):
        dup = False
        for m in merged:
            if m["text"].strip() == tok["text"].strip() and _quad_iou(tok["quad"], m["quad"]) > 0.55:
                dup = True
                break
        if not dup:
            merged.append(tok)
    merged.sort(key=lambda t: (t["cy"], t["cx"]))
    return merged, {"attempts": timings, "raw": len(raw), "merged": len(merged)}


def round_dial_tokens(image, tokens, stats):
    """Try angled scale labels once when learning a circular dial profile."""
    height, width = image.shape[:2]
    extra = []
    for angle in (-24, 24):
        matrix = cv2.getRotationMatrix2D((width / 2., height / 2.), angle, 1.)
        co, si = abs(matrix[0, 0]), abs(matrix[0, 1])
        rotated_size = (int(np.ceil(width * co + height * si)), int(np.ceil(width * si + height * co)))
        matrix[:, 2] += (np.asarray(rotated_size) - [width, height]) * .5
        rotated = cv2.warpAffine(image, matrix, rotated_size, borderValue=(230, 230, 230))
        detected, report = read_tokens(rotated, variants=('gray',), widths=(1100,))
        inverse = cv2.invertAffineTransform(matrix)
        for item in detected:
            quad = cv2.transform(np.asarray([item['quad']], np.float32), inverse)[0]
            mapped = _token(quad, item['text'], item['score'], 'rotate_%d' % angle, 1.)
            extra.append(mapped)
        stats['attempts'].extend(dict(attempt, angle=angle) for attempt in report['attempts'])
        stats['raw'] += report['raw']
    merged = []
    for token in sorted(tokens + extra, key=lambda token: -token['score']):
        if not any(other['text']==token['text'] and _quad_iou(other['quad'], token['quad'])>.55 for other in merged):
            merged.append(token)
    stats['merged'] = len(merged)
    return merged
