# -*- coding: utf-8 -*-
"""建档流水线：图片 -> OCR -> 类型/量程推断 -> 档案（+ 诊断）。"""
from __future__ import division

import os
import time

from . import archive
from . import imageio
from . import infer
from . import ocr


def build_from_image(instrument, image_path, ocr_variants=("gray", "clahe4"), ocr_widths=(900, 1500),
                     engine=None, notes=None):
    t0 = time.time()
    img = imageio.load_bgr(image_path)
    sha = imageio.sha256_file(image_path)
    t1 = time.time()
    tokens, ocr_meta = ocr.read_tokens(img, variants=ocr_variants, widths=ocr_widths, engine=engine)
    t2 = time.time()
    fields, diag = infer.analyze(img, tokens, img_sha256=sha, ocr_meta=ocr_meta)
    t3 = time.time()
    profile = archive.build_profile(instrument, image_path, fields, diag, ocr_meta=ocr_meta, notes=notes)
    profile["source"]["timing_ms"] = {
        "load": round((t1 - t0) * 1000, 1),
        "ocr": round((t2 - t1) * 1000, 1),
        "infer": round((t3 - t2) * 1000, 1),
        "total": round((time.time() - t0) * 1000, 1),
    }
    profile["sha256"] = archive.profile_sha(profile)
    return {"profile": profile, "fields": fields, "tokens": tokens, "ocr_meta": ocr_meta,
            "image": img, "image_sha256": sha, "timing_ms": profile["source"]["timing_ms"]}
