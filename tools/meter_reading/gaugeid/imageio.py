# -*- coding: utf-8 -*-
"""Unicode-safe image IO plus the small set of contrast variants used for OCR.

OpenCV's imread/imwrite cannot open paths that contain non-ASCII characters on
Windows, so every access goes through numpy + imdecode/imencode.
"""
from __future__ import division

import hashlib
import os

import cv2
import numpy as np


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_bgr(path):
    buf = np.fromfile(path, np.uint8)
    if buf.size == 0:
        raise IOError("empty image file: {0}".format(path))
    img = cv2.imdecode(buf, cv2.IMREAD_COLOR)
    if img is None:
        raise IOError("cannot decode image: {0}".format(path))
    return img


def save_bgr(path, img):
    ok, buf = cv2.imencode(os.path.splitext(path)[1] or ".png", img)
    if not ok:
        raise IOError("cannot encode image: {0}".format(path))
    with open(path, "wb") as f:
        f.write(buf.tobytes())
    return path


def to_gray(img):
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img


def resize_to_width(gray, width, interp=cv2.INTER_CUBIC):
    h, w = gray.shape[:2]
    s = float(width) / float(w)
    return cv2.resize(gray, None, fx=s, fy=s, interpolation=interp), s


def enhance_variants(gray):
    """Contrast variants. Cheap, deterministic, no learned preprocessing."""
    clahe2 = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    clahe4 = cv2.createCLAHE(clipLimit=4.0, tileGridSize=(4, 4)).apply(gray)
    blur = cv2.GaussianBlur(gray, (0, 0), 1.2)
    unsharp = cv2.addWeighted(gray, 1.6, blur, -0.6, 0)
    return {"gray": gray, "clahe2": clahe2, "clahe4": clahe4, "unsharp": unsharp}


def blackhat(gray, kernel=15, target_scale=1.0):
    k = int(max(3, round(kernel * target_scale))) | 1
    se = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    bh = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, se)
    return cv2.normalize(bh, None, 0, 255, cv2.NORM_MINMAX)
