"""Minimal Specctra reader with layer-specific copper shapes in DSN mil.

Pad geometry retains the library shape, pin rotation, package placement/mirroring and
local shape offsets. AABB bounds are only conservative metadata, never exact copper.
"""
from __future__ import annotations

import math
import re

from .model import PadShape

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
            stack[-1].append('"')  # a lone quote-character declaration, not a string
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
    while len(stack) > 1:  # legacy parser compatibility
        done = stack.pop()
        stack[-1].append(done)
    root = stack[0]
    return root[0] if len(root) == 1 else root


def _kids(node, name):
    return [c for c in node if isinstance(c, list) and c and
            isinstance(c[0], str) and c[0].lower() == name]


def _kid(node, name):
    k = _kids(node, name)
    return k[0] if k else None


def _unit_scale(root) -> float:
    res = _kid(root, "resolution") or _kid(root, "unit")
    unit = res[1].lower() if res and len(res) > 1 else "mil"
    return {"mil": 1.0, "inch": 1000.0, "mm": 1 / 0.0254,
            "um": 1 / 25.4, "cm": 10 / 0.0254}.get(unit, 1.0)


def _clean_points(points):
    out = []
    for point in points:
        if not out or point != out[-1]:
            out.append(point)
    if len(out) > 1 and out[-1] == out[0]:
        out.pop()
    return tuple(out)


def _pad_shape(shape, scale=1.0):
    if len(shape) < 2:
        return PadShape("unknown", "", (), exact=False)
    kind, layer = str(shape[0]).lower(), str(shape[1])
    if kind not in ("circle", "rect", "polygon", "path"):
        return PadShape(kind, layer, (), exact=False, source_kind=kind)
    try:
        nums = [float(v) * scale for v in shape[2:] if not isinstance(v, list)]
    except (ValueError, TypeError) as exc:
        raise ValueError(f"Invalid DSN {kind} pad shape") from exc
    if not all(math.isfinite(v) for v in nums):
        raise ValueError(f"Non-finite DSN {kind} pad shape")
    # Unknown nested geometry (e.g. a window) must not silently become filled copper.
    exact = not any(isinstance(v, list) for v in shape[2:])
    if kind == "circle":
        if len(nums) not in (1, 3) or nums[0] <= 0:
            raise ValueError("A DSN pad circle needs a positive diameter and optional centre")
        centre = (nums[1], nums[2]) if len(nums) == 3 else (0.0, 0.0)
        return PadShape(kind, layer, (centre,), nums[0] / 2, exact, source_kind=kind)
    if kind == "rect":
        if len(nums) != 4:
            raise ValueError("A DSN pad rectangle needs four coordinates")
        x0, y0, x1, y1 = nums
        x0, x1 = min(x0, x1), max(x0, x1)
        y0, y1 = min(y0, y1), max(y0, y1)
        points = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        return PadShape(kind, layer, points, exact=exact and x1 > x0 and y1 > y0,
                        source_kind=kind)
    if not nums or (len(nums) - 1) % 2:
        raise ValueError(f"A DSN {kind} pad needs an aperture and coordinate pairs")
    aperture = nums[0]
    points = _clean_points(zip(nums[1::2], nums[2::2]))
    if kind == "polygon":
        # Shape.readPolygonScope explicitly skips aperture. Polygon.transformToBoardRel
        # creates the polygon from vertices alone; do not enlarge it by aperture / 2.
        return PadShape(kind, layer, points, exact=exact and len(points) >= 3,
                        aperture=aperture, source_kind=kind)
    if aperture < 0:
        raise ValueError("A DSN path aperture cannot be negative")
    if 1 <= len(points) <= 2 and aperture > 0:
        # PolygonPath.padOvalRel retains exact circle/oval copper for one/two corners.
        return PadShape("path", layer, points, aperture / 2, exact, aperture, "path")
    if len(points) >= 3 and aperture == 0:
        # The local Specctra parser interprets this as a closed, filled polygon.
        return PadShape("polygon", layer, points, exact=exact, source_kind="path")
    # A wide multi-corner PolygonPath uses a bounding-tile approximation in the
    # router. Retain its extent, but do not claim its interior is exact copper.
    return PadShape("path", layer, points, aperture / 2, False, aperture, "path")


def _shape_bbox(shape):
    geometry = _pad_shape(shape)
    return geometry.layer, geometry.bounds()


def _bounds(shapes):
    boxes = [box for shape in shapes if (box := shape.bounds()) is not None]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _rotate(x, y, degrees):
    a = math.radians(degrees)
    ca, sa = round(math.cos(a), 15), round(math.sin(a), 15)
    return x * ca - y * sa, x * sa + y * ca


def read_dsn(text: str) -> dict:
    root = parse_sexpr(text)
    k = _unit_scale(root)
    out = {"layers": [], "boundary": None, "rules": {}, "padstacks": {}, "keepouts": [],
           "pins": [], "nets": {}, "classes": {}, "geometry_warnings": []}
    resolution = _kid(root, "resolution")
    if resolution and len(resolution) > 2 and float(resolution[2]) > 0:
        out["grid_mil"] = k / float(resolution[2])

    st = _kid(root, "structure") or []
    for lay in _kids(st, "layer"):
        out["layers"].append(lay[1])
    for kind in ("keepout", "via_keepout", "wire_keepout"):
        for item in _kids(st, kind):
            label = item[1] if len(item) > 1 and isinstance(item[1], str) else kind
            fields = [f for f in item[1:] if isinstance(f, list)]
            if len(fields) != 1 or not fields[0]:
                geometry = PadShape("unknown", "", (), exact=False)
            else:
                geometry = _pad_shape(fields[0], k)
            out["keepouts"].append((kind, label, geometry))
    b = _kid(st, "boundary")
    if b:
        path = _kid(b, "path") or _kid(b, "rect")
        if path:
            nums = [float(v) * k for v in path[2:] if not isinstance(v, list)]
            if path[0].lower() == "path":
                nums = nums[1:]
            xs, ys = nums[0::2], nums[1::2]
            out["boundary"] = (min(xs), min(ys), max(xs), max(ys))
    for r in _kids(st, "rule"):
        for item in r[1:]:
            if (isinstance(item, list) and len(item) == 2 and
                    item[0].lower() in ("width", "clear", "clearance")):
                out["rules"][item[0].lower()] = float(item[1]) * k

    lib = _kid(root, "library") or []
    for ps in _kids(lib, "padstack"):
        by_layer = {}
        generic = {}
        for sh in _kids(ps, "shape"):
            if len(sh) < 2 or not isinstance(sh[1], list):
                continue
            geometry = _pad_shape(sh[1], k)
            if len(sh) > 2:  # unparsed shape-level windows/geometry extensions
                geometry = PadShape(geometry.kind, geometry.layer, geometry.points,
                                    geometry.radius, False, geometry.aperture,
                                    geometry.source_kind)
            if geometry.layer.lower() in ("pcb", "signal"):
                # Match Library.readPadstackScope's generic/explicit layer precedence.
                for layer in out["layers"]:
                    if not by_layer.get(layer):
                        generic[layer] = True
                    by_layer.setdefault(layer, []).append(geometry.mapped(lambda x, y: (x, y), layer))
            else:
                layer = geometry.layer
                if generic.get(layer):
                    by_layer[layer] = []
                    generic[layer] = False
                by_layer.setdefault(layer, []).append(geometry)
        shapes = tuple(shape for layer in by_layer.values() for shape in layer)
        absolute = _kid(ps, "absolute")
        out["padstacks"][ps[1]] = {
            "layers": set(by_layer), "bbox": _bounds(shapes), "shapes": shapes,
            "absolute": bool(absolute and len(absolute) > 1 and absolute[1].lower() == "on"),
        }
        if not shapes or any(not shape.copper_known for shape in shapes):
            out["geometry_warnings"].append(f"Padstack {ps[1]} has unsupported/ambiguous copper geometry")

    images, bodies = {}, {}
    out["package_outlines"] = {}
    for img in _kids(lib, "image"):
        bodies[img[1]] = [_pad_shape(row[1], k) for row in _kids(img, "outline")
                           if len(row) == 2 and isinstance(row[1], list) and row[1]
                           and row[1][0] in ("polygon", "rect", "circle")]
        pins = []
        for p in _kids(img, "pin"):
            fields = [v for v in p if not isinstance(v, list)]
            if len(fields) != 5:
                raise ValueError(f"Invalid DSN pin fields in image {img[1]!r}: {fields!r}")
            pins.append((fields[1], fields[2], float(fields[3]) * k,
                         float(fields[4]) * k, p))
        images[img[1]] = pins

    placement = _kid(root, "placement") or []
    out["locked_placements"] = []
    flip = _kid(_kid(placement, "place_control") or [], "flip_style")
    rotate_first = bool(flip and len(flip) > 1 and flip[1].lower() == "rotate_first")
    for comp in _kids(placement, "component"):
        img = comp[1]
        for pl in _kids(comp, "place"):
            ref = pl[1]
            if _kid(pl, "lock_type") or _kid(pl, "fixed"):
                out["locked_placements"].append(ref)
            px, py = float(pl[2]) * k, float(pl[3]) * k
            side = pl[4].lower() if len(pl) > 4 else "front"
            rot = float(pl[5]) if len(pl) > 5 and not isinstance(pl[5], list) else 0.0
            mirrored = side == "back"

            def place(x, y):
                if mirrored and not rotate_first:
                    x = -x
                x, y = _rotate(x, y, rot)
                if mirrored and rotate_first:
                    x = -x
                return px + x, py + y

            out["package_outlines"][ref] = tuple(
                shape.mapped(place, "Bottom" if mirrored else "Top")
                for shape in bodies.get(img, []) if shape.copper_known)
            for padstack, pid, x, y, raw in images.get(img, []):
                rr = _kid(raw, "rotate")
                prot = float(rr[1]) if rr else 0.0
                ps = out["padstacks"].get(padstack, {})
                geometry = []
                for shape in ps.get("shapes", ()):
                    layer = shape.layer
                    if mirrored and not ps.get("absolute") and layer in out["layers"]:
                        layer = out["layers"][-1 - out["layers"].index(layer)]

                    def pad_point(sx, sy):
                        sx, sy = _rotate(sx, sy, prot)
                        return place(x + sx, y + sy)

                    geometry.append(shape.mapped(pad_point, layer))
                gx, gy = place(x, y)
                out["pins"].append({"ref": ref, "pin": pid, "padstack": padstack,
                                    "x": gx, "y": gy, "rot": (rot + prot) % 360,
                                    "side": side, "geometry": tuple(geometry),
                                    "pin_rotation": prot, "component_rotation": rot,
                                    "flip_style": "rotate_first" if rotate_first else "mirror_first"})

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
