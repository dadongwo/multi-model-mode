#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compact numbered thumbnail contact-sheet builder (prevents 68MB+ raw PNG 504 crashes)."""

import argparse
import io
import json
import math
import os
import re
import sys

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def _natural_key(path):
    parts = re.split(r"(\d+)", os.path.basename(path).lower())
    return [int(p) if p.isdigit() else p for p in parts]


def _norm_key(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _sample_preserving_ends(items, limit):
    n = len(items)
    if limit <= 0 or n <= limit:
        return list(items), False
    if limit == 1:
        return [items[0]], True
    indices = []
    seen = set()
    for i in range(limit):
        idx = int(round(i * (n - 1) / float(limit - 1)))
        if idx not in seen:
            seen.add(idx)
            indices.append(idx)
    return [items[i] for i in indices], True


def collect_images(inputs, recursive=False, max_images=24, return_meta=False, exclude_paths=None):
    excluded = {_norm_key(p) for p in (exclude_paths or []) if p}
    found = []
    seen = set()
    for raw in inputs:
        p = os.path.abspath(raw)
        if os.path.isfile(p):
            ext = os.path.splitext(p)[1].lower()
            nk = _norm_key(p)
            if ext in IMAGE_EXTS and nk not in seen and nk not in excluded:
                seen.add(nk)
                found.append(p)
        elif os.path.isdir(p):
            if recursive:
                for dp, dn, fns in os.walk(p):
                    dn[:] = sorted(d for d in dn if d not in (".git", ".godot", "__pycache__", "node_modules"))
                    for fn in sorted(fns, key=_natural_key):
                        ext = os.path.splitext(fn)[1].lower()
                        full = os.path.join(dp, fn)
                        nk = _norm_key(full)
                        if ext in IMAGE_EXTS and nk not in seen and nk not in excluded:
                            seen.add(nk)
                            found.append(full)
            else:
                for fn in sorted(os.listdir(p), key=_natural_key):
                    full = os.path.join(p, fn)
                    ext = os.path.splitext(fn)[1].lower()
                    nk = _norm_key(full)
                    if os.path.isfile(full) and ext in IMAGE_EXTS and nk not in seen and nk not in excluded:
                        seen.add(nk)
                        found.append(full)
    total_found = len(found)
    selected, sampled = _sample_preserving_ends(found, max_images)
    if return_meta:
        return selected, total_found, sampled
    return selected


def build_contact_sheet(images, out_path, cols=3, cell_width=480, max_kb=350, pad=8, header_h=24):
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError("Pillow (PIL) is required to build contact sheets: %s" % exc)

    if not images:
        raise ValueError("No valid image files found.")

    cols = max(1, int(cols))
    cell_width = max(120, int(cell_width))
    loaded = []
    for idx, img_path in enumerate(images, 1):
        with Image.open(img_path) as im:
            rgb = im.convert("RGB")
            w, h = rgb.size
            scale = cell_width / float(max(1, w))
            nh = max(60, int(round(h * scale)))
            thumb = rgb.resize((cell_width, nh), Image.Resampling.LANCZOS)
            loaded.append((idx, os.path.basename(img_path), thumb))

    cell_h = max(t.size[1] for _, _, t in loaded)
    rows = int(math.ceil(len(loaded) / float(cols)))
    canvas_w = pad + cols * (cell_width + pad)
    canvas_h = pad + rows * (cell_h + header_h + pad)
    sheet = Image.new("RGB", (canvas_w, canvas_h), (24, 28, 34))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()

    index_map = []
    for pos, (idx, name, thumb) in enumerate(loaded):
        r = pos // cols
        c = pos % cols
        x0 = pad + c * (cell_width + pad)
        y0 = pad + r * (cell_h + header_h + pad)
        draw.rectangle([x0, y0, x0 + cell_width, y0 + header_h], fill=(38, 46, 56))
        label = "#%02d %s" % (idx, name[:48])
        draw.text((x0 + 6, y0 + 6), label, fill=(242, 236, 222), font=font)
        y_img = y0 + header_h + max(0, (cell_h - thumb.size[1]) // 2)
        sheet.paste(thumb, (x0, y_img))
        index_map.append({"index": idx, "name": name})

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    max_bytes = max(32, int(max_kb)) * 1024
    best_bytes = None
    best_quality = 84
    best_size = sheet.size
    cur_sheet = sheet

    for _shrink_step in range(10):
        for q in (84, 74, 64, 52, 42, 34):
            buf = io.BytesIO()
            cur_sheet.save(buf, format="JPEG", quality=q, optimize=True)
            data = buf.getvalue()
            best_bytes = data
            best_quality = q
            best_size = cur_sheet.size
            if len(data) <= max_bytes:
                break
        if len(best_bytes) <= max_bytes:
            break
        nw = max(160, int(cur_sheet.size[0] * 0.78))
        nh = max(120, int(cur_sheet.size[1] * 0.78))
        if (nw, nh) == cur_sheet.size:
            break
        cur_sheet = cur_sheet.resize((nw, nh), Image.Resampling.LANCZOS)

    if len(best_bytes) > max_bytes:
        raise RuntimeError(
            "Unable to compress contact sheet under %d KB (smallest achieved: %.1f KB at %dx%d)"
            % (int(max_kb), len(best_bytes) / 1024.0, best_size[0], best_size[1])
        )

    with open(out_path, "wb") as fh:
        fh.write(best_bytes)

    return {
        "ok": True,
        "out": os.path.abspath(out_path),
        "count": len(loaded),
        "width": best_size[0],
        "height": best_size[1],
        "size_kb": round(len(best_bytes) / 1024.0, 1),
        "quality": best_quality,
        "items": index_map,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build a compact numbered thumbnail contact sheet.")
    ap.add_argument("inputs", nargs="+", help="Image files or directories containing screenshots.")
    ap.add_argument("-o", "--out", required=True, help="Output JPEG path.")
    ap.add_argument("--cols", type=int, default=3, help="Grid columns (default: 3).")
    ap.add_argument("--cell-width", type=int, default=480, help="Width per thumbnail cell in px (default: 480).")
    ap.add_argument("--max-images", type=int, default=24, help="Max images to include; 0 means unlimited (default: 24).")
    ap.add_argument("--max-kb", type=int, default=350, help="Target max file size in KB (default: 350).")
    ap.add_argument("--recursive", action="store_true", help="Scan input directories recursively.")
    ap.add_argument("--json", action="store_true", help="Emit JSON result.")
    args = ap.parse_args(argv)

    imgs, total_found, sampled = collect_images(
        args.inputs,
        recursive=args.recursive,
        max_images=args.max_images,
        return_meta=True,
        exclude_paths=[args.out],
    )
    if not imgs:
        msg = "No images found in: %s" % (", ".join(args.inputs),)
        if args.json:
            print(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
        else:
            print(msg, file=sys.stderr)
        return 1

    try:
        res = build_contact_sheet(
            imgs,
            args.out,
            cols=args.cols,
            cell_width=args.cell_width,
            max_kb=args.max_kb,
        )
        res["total_found"] = total_found
        res["sampled"] = sampled
    except Exception as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print("ERROR: %s" % exc, file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if not sampled:
            note = ""
        elif res["count"] == 1:
            note = " (sampled first of %d)" % total_found
        else:
            note = " (uniformly sampled from %d, first & last preserved)" % total_found
        print(
            "[mmm_thumb] %d images%s -> %s (%dx%d, %.1f KB, q=%d)"
            % (res["count"], note, res["out"], res["width"], res["height"], res["size_kb"], res["quality"])
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
