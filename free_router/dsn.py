"""Minimal Specctra DSN reader: boundary, layers, rules, padstacks, pins, nets, classes.

Only what the analyser needs. Coordinates are returned in DSN units converted to mil.
"""
from __future__ import annotations

import math
import re

_TOKEN = re.compile(r'\s*(\(|\)|"[^"]*"|[^\s()"]+)')


def parse_sexpr(text: str):
    stack: list = [[]]
    pos = 0
    while True:
        m = _TOKEN.match(text, pos)
        if not m:
            break
        t = m.group(1)
        pos = m.end()
        if t.startswith('"') and stack[-1] and stack[-1][-1] == "string_quote":
            stack[-1].append('"')  # (string_quote ") declares the quote character: a lone token, not a string
            pos = m.start(1) + 1
            continue
        if t == "(":
            stack.append([])
        elif t == ")":
            if len(stack) == 1:
                break
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append(t[1:-1] if t.startswith('"') else t)
    while len(stack) > 1:  # tolerate truncated files
        done = stack.pop()
        stack[-1].append(done)
    root = stack[0]
    return root[0] if len(root) == 1 else root


def _kids(node, name):
    return [c for c in node if isinstance(c, list) and c and c[0] == name]


def _kid(node, name):
    k = _kids(node, name)
    return k[0] if k else None


def _unit_scale(root) -> float:
    res = _kid(root, "resolution") or _kid(root, "unit")
    unit = res[1].lower() if res and len(res) > 1 else "mil"
    return {"mil": 1.0, "inch": 1000.0, "mm": 1 / 0.0254, "um": 1 / 25.4, "cm": 10 / 0.0254}.get(unit, 1.0)


def _shape_bbox(shape):
    """shape = ['polygon', layer, aperture, x1, y1, ...] | ['circle', layer, d, (x, y)] | ['rect', layer, x0, y0, x1, y1]."""
    kind, layer = shape[0], shape[1]
    nums = [float(v) for v in shape[2:] if not isinstance(v, list)]
    if kind == "circle":
        d = nums[0]
        cx, cy = (nums[1], nums[2]) if len(nums) >= 3 else (0.0, 0.0)
        return layer, (cx - d / 2, cy - d / 2, cx + d / 2, cy + d / 2)
    if kind == "rect":
        x0, y0, x1, y1 = nums[:4]
        return layer, (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    if kind in ("polygon", "path"):
        aperture, pts = nums[0], nums[1:]
        xs, ys = pts[0::2], pts[1::2]
        a = aperture / 2
        return layer, (min(xs) - a, min(ys) - a, max(xs) + a, max(ys) + a)
    return layer, None


def read_dsn(text: str) -> dict:
    root = parse_sexpr(text)
    k = _unit_scale(root)
    out = {"layers": [], "boundary": None, "rules": {}, "padstacks": {}, "pins": [], "nets": {}, "classes": {}}

    st = _kid(root, "structure") or []
    for lay in _kids(st, "layer"):
        out["layers"].append(lay[1])
    b = _kid(st, "boundary")
    if b:
        path = _kid(b, "path") or _kid(b, "rect")
        if path:
            nums = [float(v) * k for v in path[2:] if not isinstance(v, list)]
            if path[0] == "path":
                nums = nums[1:]
            xs, ys = nums[0::2], nums[1::2]
            out["boundary"] = (min(xs), min(ys), max(xs), max(ys))
    for r in _kids(st, "rule"):
        for item in r[1:]:
            if isinstance(item, list) and item[0] in ("width", "clear", "clearance") and len(item) == 2:
                out["rules"][item[0]] = float(item[1]) * k

    lib = _kid(root, "library") or []
    for ps in _kids(lib, "padstack"):
        layers, box = set(), None
        for sh in _kids(ps, "shape"):
            if len(sh) < 2 or not isinstance(sh[1], list):
                continue
            layer, bb = _shape_bbox(sh[1])
            if bb is None:
                continue
            layers.add(layer)
            bb = tuple(v * k for v in bb)
            box = bb if box is None else (min(box[0], bb[0]), min(box[1], bb[1]), max(box[2], bb[2]), max(box[3], bb[3]))
        out["padstacks"][ps[1]] = {"layers": layers, "bbox": box}

    images = {}
    for img in _kids(lib, "image"):
        pins = []
        for p in _kids(img, "pin"):
            # Specctra permits (rotate ...) before the pin name or after x/y.
            # Read scalar fields separately so both forms retain the pin id/net.
            fields = [v for v in p if not isinstance(v, list)]
            if len(fields) != 5:
                raise ValueError(f"Invalid DSN pin fields in image {img[1]!r}: {fields!r}")
            pins.append((fields[1], fields[2], float(fields[3]) * k,
                         float(fields[4]) * k, p))
        images[img[1]] = pins

    for comp in _kids(_kid(root, "placement") or [], "component"):
        img = comp[1]
        for pl in _kids(comp, "place"):
            ref = pl[1]
            px, py = float(pl[2]) * k, float(pl[3]) * k
            side = pl[4] if len(pl) > 4 else "front"
            rot = float(pl[5]) if len(pl) > 5 and not isinstance(pl[5], list) else 0.0
            a = math.radians(rot)
            ca, sa = math.cos(a), math.sin(a)
            for padstack, pid, x, y, raw in images.get(img, []):
                prot = 0.0
                rr = _kid(raw, "rotate")
                if rr:
                    prot = float(rr[1])
                if side == "back":
                    x = -x
                out["pins"].append({"ref": ref, "pin": pid, "padstack": padstack,
                                    "x": px + x * ca - y * sa, "y": py + x * sa + y * ca,
                                    "rot": (rot + prot) % 360, "side": side})

    net_of = {}
    for net in _kids(_kid(root, "network") or [], "net"):
        pins = _kid(net, "pins") or []
        out["nets"][net[1]] = pins[1:]
        for p in pins[1:]:
            net_of[p] = net[1]
    for cl in _kids(_kid(root, "network") or [], "class"):
        rule = _kid(cl, "rule") or []
        r = {}
        for item in rule[1:]:
            if isinstance(item, list) and len(item) == 2:
                r[item[0]] = float(item[1]) * k
        names = [v for v in cl[2:] if not isinstance(v, list)]
        for n in names:
            out["classes"][n] = r
    for p in out["pins"]:
        p["net"] = net_of.get(f'{p["ref"]}-{p["pin"]}', "")
    return out
