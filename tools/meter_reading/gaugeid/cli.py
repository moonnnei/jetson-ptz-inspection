# -*- coding: utf-8 -*-
"""命令行入口：建档 / 确认 / 读数 / 查看。

    python -m gaugeid.cli build   --image 图.jpg --id M0103 --out p.json
    python -m gaugeid.cli confirm --profile p.json --out q.json --range 0,30 --unit A
    python -m gaugeid.cli read    --profile q.json --image 图.jpg
"""
from __future__ import division

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, os.path.dirname(HERE))

from gaugeid import archive, diagnostics, imageio, ocr, pipeline, read  # noqa: E402


def _pair(text):
    a, b = text.replace("，", ",").split(",")
    return float(a), float(b)


def cmd_build(args):
    res = pipeline.build_from_image({"id": args.id, "name": args.name or args.id,
                                     "captured_at": args.captured_at}, args.image)
    prof = res["profile"]
    archive.save(args.out, prof)
    if args.diagnostics:
        os.makedirs(args.diagnostics, exist_ok=True)
        diagnostics.render(prof, res["image"], res["tokens"], None,
                          out_path=os.path.join(args.diagnostics, args.id + ".png"))
    print(json.dumps(archive.summary(prof), ensure_ascii=False, indent=1))
    print("saved", args.out, "sha256", prof["sha256"])


def cmd_confirm(args):
    prof = archive.load(args.profile)
    overrides = {}
    if args.range:
        lo, hi = _pair(args.range)
        overrides["range_min"], overrides["range_max"] = lo, hi
    if args.unit:
        overrides["unit"] = args.unit
    if args.type:
        overrides["type"] = args.type
    if args.decimals is not None:
        overrides["decimals"] = args.decimals
    if args.backend:
        overrides["preferred_backend"] = args.backend
    if args.sst_function:
        overrides["sst_function"] = args.sst_function
    anchor = None
    if args.zero_anchor:
        if args.zero_anchor == "pointer":
            anchor = ((prof.get("state", {}).get("diagnostics") or {})
                      .get("pointer_for_range") or {}).get("angle_deg")
            if anchor is None:
                raise SystemExit("no pointer angle stored in this profile; pass a number instead")
        else:
            anchor = float(args.zero_anchor)
    out = archive.confirm(prof, overrides=overrides, operator=args.by, note=args.note,
                          accept=not args.reject, zero_anchor=anchor)
    archive.save(args.out, out)
    print(json.dumps(archive.summary(out), ensure_ascii=False, indent=1))
    print("saved", args.out, "sha256", out["sha256"])


def cmd_read(args):
    prof = archive.load(args.profile)
    r = read.read_file(prof, args.image, options={"backend": args.backend,
                                                  "allow_suggested": args.allow_suggested,
                                                  "reference_path": args.reference,
                                                  "sst_function": args.sst_function})
    r.pop("diagnostics", None) if args.brief else None
    print(json.dumps(r, ensure_ascii=False, indent=1))
    if args.diagnostics:
        img = imageio.load_bgr(args.image)
        tokens, _ = ocr.read_tokens(img)
        diagnostics.render(prof, img, tokens, r, out_path=args.diagnostics)
        print("diagnostics ->", args.diagnostics)


def cmd_show(args):
    prof = archive.load(args.profile)
    print(json.dumps(archive.summary(prof), ensure_ascii=False, indent=1))
    print("frame:", json.dumps(prof["scale"].get("frame"), ensure_ascii=False))
    print("zero_anchor:", json.dumps(prof["scale"].get("zero_anchor"), ensure_ascii=False))
    print("warnings:", json.dumps(prof["state"]["warnings"], ensure_ascii=False))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gaugeid")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="从一张裁剪图自动建立仪表档案")
    b.add_argument("--image", required=True)
    b.add_argument("--id", required=True)
    b.add_argument("--name")
    b.add_argument("--captured-at")
    b.add_argument("--out", required=True)
    b.add_argument("--diagnostics")
    b.set_defaults(func=cmd_build)

    c = sub.add_parser("confirm", help="人工纠正/确认档案")
    c.add_argument("--profile", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--range", help="下限,上限")
    c.add_argument("--unit")
    c.add_argument("--type")
    c.add_argument("--decimals", type=int)
    c.add_argument("--backend", choices=["generic_pointer", "sst_hough", "sst_original"])
    c.add_argument("--sst-function")
    c.add_argument("--zero-anchor", help="'pointer' 或角度值")
    c.add_argument("--by", default="operator")
    c.add_argument("--note")
    c.add_argument("--reject", action="store_true")
    c.set_defaults(func=cmd_confirm)

    r = sub.add_parser("read", help="用档案读一张图")
    r.add_argument("--profile", required=True)
    r.add_argument("--image", required=True)
    r.add_argument("--reference", help="建档参考图：对齐不同裁剪位置与尺寸")
    r.add_argument("--backend", default="auto",
                   choices=["auto", "generic_pointer", "sst_hough", "sst_original"])
    r.add_argument("--sst-function")
    r.add_argument("--allow-suggested", action="store_true")
    r.add_argument("--brief", action="store_true")
    r.add_argument("--diagnostics")
    r.set_defaults(func=cmd_read)

    s = sub.add_parser("show", help="查看档案摘要")
    s.add_argument("--profile", required=True)
    s.set_defaults(func=cmd_show)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    main()
