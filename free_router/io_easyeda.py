"""Load an EasyEDA Pro pcb-flow work directory into a Board.

Expected layout (as written by easyeda-all-in-one-mcp `pcb-flow`):
    <dir>/floorplan.json          board spec (optional but recommended)
    <dir>/work/board.json         components + pins (required)
    <dir>/work/tracks.json        routed copper (optional -> pre-route analysis only): "lines"
                                  [net, layer, x1, y1, x2, y2, width], "arcs" [net, layer, x1, y1, x2, y2,
                                  sweep_deg, width] (sweep > 0 = counter-clockwise, y up), "vias"; a Specctra session
                                  (.ses) from Freerouting / fastroute works too, without importing it first
    <dir>/work/route.dsn          Specctra export (optional -> exact pad shapes/layers)
    <dir>/work/sch.json           schematic parts snapshot (optional -> component values and which IC a
                                  decoupling cap belongs to, by schematic proximity)
"""
from __future__ import annotations

import json
import math
import os
from statistics import median

from .dsn import read_dsn
from .ses import read_ses
from .model import ALL_LAYERS, Board, Comp, Pad, Rules, Seg, Via, check_arc

EASYEDA_LAYER = {1: "Top", 2: "Bottom"}
for _i in range(15, 47):
    EASYEDA_LAYER[_i] = f"Inner{_i - 14}"

DSN_LAYER = {"TopLayer": "Top", "BottomLayer": "Bottom", "F.Cu": "Top", "B.Cu": "Bottom"}


def _dsn_layer(name: str) -> str:
    if name in DSN_LAYER:
        return DSN_LAYER[name]
    if name.startswith("In") and name.endswith(".Cu"):  # KiCad In1.Cu
        return f"Inner{name[2:-3]}"
    return name


def _keepouts(dsn, dx, dy):
    """Translate board-level Specctra restrictions to the same frame as pads."""
    result = []
    for kind, label, shape in (dsn or {}).get("keepouts", ()):
        layer = ALL_LAYERS if shape.layer.lower() in ("pcb", "signal") else _dsn_layer(shape.layer)
        result.append(dict(kind=kind, owner=label, layer=layer, radius=shape.radius,
                           points=tuple((x + dx, y + dy) for x, y in shape.points),
                           exact=shape.copper_known))
    return result


def _layer_sort_key(name: str):
    if name == "Top":
        return (0, 0)
    if name == "Bottom":
        return (2, 0)
    digits = "".join(ch for ch in name if ch.isdigit())
    return (1, int(digits) if digits else 0)


def find_inputs(work: str) -> dict:
    """Resolve input files from a pcb_work directory (or its work/ subdir)."""
    base = work
    sub = os.path.join(work, "work")
    if not os.path.isdir(sub) and os.path.basename(os.path.normpath(work)) == "work":
        sub, base = work, os.path.dirname(os.path.normpath(work))

    def pick(*names):
        for d in (sub, base):
            for n in names:
                p = os.path.join(d, n)
                if os.path.isfile(p):
                    return p
        return None

    return {
        "board": pick("board.json"),
        "tracks": pick("tracks.json"),
        "floorplan": pick("floorplan.json"),
        "dsn": pick("route.dsn", "route_raw.dsn", "stitch_raw.dsn"),
        "sch": pick("sch.json", "sch_geometry.json"),
        "drc_rules": pick("drc_rules.json"),  # the editor's DRC rule configuration (MCP pcb_flow_drc_gate)
    }


def read_sch(path: str) -> dict:
    """Schematic snapshot -> {ref: {"value", "x", "y", "pins": {num: (x, y)}, optional "pageUuid"}}.

    Accepts the MCP `sch_get_components` list ([{designator, name, x, y, pins: [{num, x, y}]}]), a
    {"parts": {ref: {..., pins: [{num, dx, dy}]}}} geometry dump (pins relative to the part), or {ref: {...}}.
    Keep each part's pageUuid when present; component and pin coordinates remain local to that page.
    """
    raw = _read_json(path)
    if isinstance(raw, dict) and isinstance(raw.get("result"), list):
        raw = raw["result"]
    items = []
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        parts = raw.get("parts", raw)
        items = list(parts.values()) if isinstance(parts, dict) else list(parts)
        for v in raw.values():  # stray single parts next to "parts" (e.g. a big MCU dumped separately)
            if isinstance(v, dict) and v.get("designator") and v not in items:
                items.append(v)
    out = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        ref = it.get("designator") or it.get("ref")
        if not ref or "x" not in it:
            continue
        x, y = float(it["x"]), float(it["y"])
        pins = {}
        for p in it.get("pins") or []:
            num = str(p.get("num", p.get("number", "")))
            if "x" in p and "y" in p:
                pins[num] = (float(p["x"]), float(p["y"]))
            elif "dx" in p:
                pins[num] = (x + float(p["dx"]), y + float(p.get("dy", 0)))
        out[ref] = {"value": str(it.get("value") or it.get("name") or ""), "x": x, "y": y, "pins": pins}
        if it.get("pageUuid"):
            out[ref]["pageUuid"] = it["pageUuid"]
    return out


def _dsn_to_board_offset(raw: dict, dsn: dict | None, spec: dict) -> tuple[float, float]:
    """Translate DSN coordinates into the editor frame using matching net/pad geometry.

    EasyEDA exports from the lower-left board corner, while the editor origin is arbitrary.
    The old centre-only transform silently misplaced every pad and SES trace on imported boards.
    Small equal-cardinality nets provide independent translation observations; large plane nets
    are excluded. A declared offset is the editor-to-DSN direction, hence the minus sign here.
    """
    if "dsn_offset_x" in spec and "dsn_offset_y" in spec:
        return -float(spec["dsn_offset_x"]), -float(spec["dsn_offset_y"])
    if not dsn:
        return 0.0, 0.0
    editor, exported = {}, {}
    for c in raw.get("comps", []):
        for p in c.get("pins", []):
            if p.get("net"):
                editor.setdefault(p["net"], []).append((float(p["x"]), float(p["y"])))
    for p in dsn.get("pins", []):
        if p.get("net"):
            exported.setdefault(p["net"], []).append((float(p["x"]), float(p["y"])))
    deltas = []
    for net, ep in editor.items():
        dp = exported.get(net, [])
        if 0 < len(ep) == len(dp) <= 12:
            deltas.extend((a[0] - b[0], a[1] - b[1]) for a, b in zip(sorted(ep), sorted(dp)))
    if deltas:
        dx, dy = median(p[0] for p in deltas), median(p[1] for p in deltas)
        agree = sum(abs(x - dx) <= 0.25 and abs(y - dy) <= 0.25 for x, y in deltas)
        if agree >= 2 and agree >= 0.75 * len(deltas):
            return dx, dy
    boundary = dsn.get("boundary") or (0, 0, 0, 0)
    return (float(spec.get("board_center_x", 0)) - (boundary[0] + boundary[2]) / 2,
            float(spec.get("board_center_y", 0)) - (boundary[1] + boundary[3]) / 2)


def load_board(board_path: str, tracks_path: str | None = None, floorplan_path: str | None = None,
               dsn_path: str | None = None, sch_path: str | None = None) -> Board:
    raw = _read_json(board_path)
    sch = read_sch(sch_path) if sch_path else {}
    spec = _read_json(floorplan_path) if floorplan_path else {}
    dsn = None
    if dsn_path:
        with open(dsn_path, encoding="utf-8", errors="replace") as f:
            dsn = read_dsn(f.read())
    ses = None
    if tracks_path and tracks_path.lower().endswith(".ses"):
        with open(tracks_path, encoding="utf-8", errors="replace") as f:
            ses = read_ses(f.read())
        tracks = None
    else:
        tracks = _read_json(tracks_path) if tracks_path else None

    # Keep all geometry in the live editor frame, including non-centred imported projects.
    dsn_dx, dsn_dy = _dsn_to_board_offset(raw, dsn, spec)

    # ---- outline ---------------------------------------------------------
    if "board_half_x" in spec or "board_half" in spec:
        hx = spec.get("board_half_x", spec.get("board_half"))
        hy = spec.get("board_half_y", spec.get("board_half"))
        boundary = dsn.get("boundary") if dsn else None
        inferred_cx = (boundary[0] + boundary[2]) / 2 + dsn_dx if boundary else 0.0
        inferred_cy = (boundary[1] + boundary[3]) / 2 + dsn_dy if boundary else 0.0
        cx = float(spec.get("board_center_x", inferred_cx))
        cy = float(spec.get("board_center_y", inferred_cy))
        outline = (cx - hx, cy - hy, cx + hx, cy + hy)
    elif dsn and dsn["boundary"]:
        b = dsn["boundary"]
        outline = (b[0] + dsn_dx, b[1] + dsn_dy, b[2] + dsn_dx, b[3] + dsn_dy)
    else:
        xs = [v for c in raw["comps"] for v in (c["bbox"]["minX"], c["bbox"]["maxX"])]
        ys = [v for c in raw["comps"] for v in (c["bbox"]["minY"], c["bbox"]["maxY"])]
        outline = (min(xs) - 100, min(ys) - 100, max(xs) + 100, max(ys) + 100)

    # Legacy snapshots may contain a placeholder DSN with neither boundary nor pins.
    # Its SES still uses the lower-left origin; preserve that fallback in the recorded transform.
    if (dsn and not dsn.get("boundary") and not dsn.get("pins")
            and not ("dsn_offset_x" in spec and "dsn_offset_y" in spec)):
        dsn_dx, dsn_dy = outline[0], outline[1]

    # ---- DSN copper, already placed by the DSN pin/package transform ------
    # Do not rotate a baked polygon again using the editor component angle.
    dsn_pins = []
    if dsn:
        for p in dsn["pins"]:
            geometry = tuple(shape.mapped(lambda x, y: (x + dsn_dx, y + dsn_dy),
                                          _dsn_layer(shape.layer))
                             for shape in p.get("geometry", ()))
            lays = {shape.layer for shape in geometry}
            dsn_pins.append({"x": p["x"] + dsn_dx, "y": p["y"] + dsn_dy,
                             "net": p.get("net", ""), "geometry": geometry,
                             "layers": lays})
    dsn_layers = {_dsn_layer(layer) for layer in dsn["layers"]} if dsn else set()

    def match(x, y, net):
        best, bd, ambiguous = None, 3.0, False
        for q in dsn_pins:
            if q["net"] != net:
                continue
            d = abs(q["x"] - x) + abs(q["y"] - y)
            if d < bd - 1e-9:
                best, bd, ambiguous = q, d, False
            elif best is not None and abs(d - bd) <= 1e-9 and q["geometry"] != best["geometry"]:
                ambiguous = True
        return None if ambiguous else best

    # ---- layers ----------------------------------------------------------
    layer_set = set()
    if dsn and dsn["layers"]:
        layer_set = {_dsn_layer(l) for l in dsn["layers"]}
    if tracks:
        layer_set |= {EASYEDA_LAYER.get(int(l[1]), str(l[1]))
                      for l in (*tracks.get("lines", []), *tracks.get("arcs", []))}
    if ses:
        layer_set |= {_dsn_layer(w[1]) for w in ses["wires"]}
    for pour in spec.get("pours", []):
        layer_set |= {EASYEDA_LAYER.get(int(l), str(l)) for l in pour.get("layers", [])}
    layer_set |= {"Top", "Bottom"}
    layers = sorted(layer_set, key=_layer_sort_key)

    # ---- components ------------------------------------------------------
    fixed = set(spec.get("fixed", {})) | set((dsn or {}).get("locked_placements", ()))
    fixed.update(c["des"] for c in raw["comps"] if c.get("fixed") or c.get("locked") or c.get("groupId"))
    comps = {}
    geometry_unmatched = []
    pin_origins = {}
    for c in raw["comps"]:
        side = "Bottom" if c.get("layer") == 2 else "Top"
        bb = c["bbox"]
        pads = []
        for pin in c["pins"]:
            px, py = float(pin["x"]), float(pin["y"])
            net = pin.get("net") or ""
            m = match(px, py, net) if dsn_pins else None
            if m:
                # Route to the DSN contact rather than a rounded editor anchor.
                # Duplicate designators cannot identify one physical landing.
                key = f"{c['des']}.{pin['n']}"
                pin_origins[key] = None if key in pin_origins else (m["x"], m["y"])
                geometry, lays = m["geometry"], m["layers"]
                boxes = [box for shape in geometry if (box := shape.bounds()) is not None]
                if boxes:
                    # w/h still describe a conservative box centred on the native pin anchor,
                    # including asymmetric library-shape offsets and native coordinate rounding.
                    w = 2 * max(abs(edge - px) for box in boxes for edge in (box[0], box[2]))
                    h = 2 * max(abs(edge - py) for box in boxes for edge in (box[1], box[3]))
                else:
                    w = h = 20.0
                if dsn_layers and dsn_layers.issubset(lays):
                    lays = {ALL_LAYERS}
            else:
                w = h = 20.0
                th = "TH" in c["fp"].upper().split("_")[0] or "-TH" in c["fp"].upper()
                lays = {ALL_LAYERS} if th else {side}
                geometry = () if dsn_pins else None
                if dsn_pins:
                    geometry_unmatched.append(f"{c['des']}.{pin['n']}")
            pads.append(Pad(c["des"], str(pin["n"]), net, px, py,
                            float(w), float(h), frozenset(lays), geometry))
        if not dsn_pins:
            _estimate_pad_sizes(pads)
        value = str(c.get("value") or sch.get(c["des"], {}).get("value", ""))
        comps[c["des"]] = Comp(c["des"], c.get("fp", ""), float(c["x"]), float(c["y"]), float(c.get("rot", 0)),
                               (bb["minX"], bb["minY"], bb["maxX"], bb["maxY"]), pads, c["des"] in fixed, side, value)

    # ---- rules -----------------------------------------------------------
    rules = Rules()
    if dsn:
        rules.width = dsn["rules"].get("width", rules.width)
        rules.clearance = dsn["rules"].get("clear", dsn["rules"].get("clearance", rules.clearance))
        for net, r in dsn["classes"].items():
            rules.per_net[net] = {"width": r.get("width", rules.width), "clearance": r.get("clearance", rules.clearance)}
    nr = spec.get("net_rules", {})
    if "default" in nr:
        rules.width = nr["default"].get("width", rules.width)
        rules.clearance = nr["default"].get("clearance", rules.clearance)
    for net, r in nr.items():
        if net != "default":
            rules.per_net[net] = {"width": r.get("width", rules.width), "clearance": r.get("clearance", rules.clearance)}

    # ---- planes ----------------------------------------------------------
    planes: dict = {}
    for pour in spec.get("pours", []):
        lays = [EASYEDA_LAYER.get(int(l), str(l)) for l in pour.get("layers", [])] or ["Top", "Bottom"]
        planes.setdefault(pour["net"], [])
        planes[pour["net"]] += [l for l in lays if l not in planes[pour["net"]]]

    # ---- copper ----------------------------------------------------------
    segs, vias, arcs = [], [], []
    if tracks:
        for l in tracks.get("lines", []):
            net, lay, x1, y1, x2, y2 = l[0], int(l[1]), *map(float, l[2:6])
            w = float(l[6]) if len(l) > 6 else rules.width_of(net)
            segs.append(Seg(net or "", EASYEDA_LAYER.get(lay, str(lay)), x1, y1, x2, y2, w))
        for a in tracks.get("arcs", []):
            if len(a) < 7:
                raise ValueError(f"arc record needs [net, layer, x1, y1, x2, y2, sweep_deg, width?]: {a}")
            net, lay = a[0] or "", int(a[1])
            w = float(a[7]) if len(a) > 7 else rules.width_of(net)
            arc = check_arc(net, EASYEDA_LAYER.get(lay, str(lay)), *a[2:7], w)
            pts = arc.points()
            chords = [math.dist(p, q) for p, q in zip(pts, pts[1:])]
            scale = arc.length / sum(chords)
            segs += [Seg(arc.net, arc.layer, *p, *q, arc.w, len(arcs), scale) for p, q in zip(pts, pts[1:])]
            arcs.append(arc)
        for v in tracks.get("vias", []):
            vias.append(Via(v[0] or "", float(v[1]), float(v[2]), float(v[3]) if len(v) > 3 else 24.0,
                            float(v[4]) if len(v) > 4 else 12.0))
    if ses:
        # Use the same transform for SES copper and DSN pins; never assume a centred editor origin.
        if dsn:
            sx, sy = -dsn_dx, -dsn_dy
        else:  # EasyEDA exports with the origin at the board's lower-left corner
            sx, sy = -outline[0], -outline[1]
        for net, lay, w, pts in ses["wires"]:
            for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
                segs.append(Seg(net, _dsn_layer(lay), x1 - sx, y1 - sy, x2 - sx, y2 - sy, w))
        for net, ps, x, y in ses["vias"]:
            vias.append(Via(net, x - sx, y - sy, ses["via_d"].get(ps, 24.0)))

    board = Board(outline=outline, layers=layers, comps=comps, segs=segs, vias=vias, rules=rules, planes=planes,
                 diff_pairs=list(spec.get("diff_pairs", [])), routed=tracks is not None or ses is not None,
                 source={"board": board_path, "tracks": tracks_path, "floorplan": floorplan_path, "dsn": dsn_path,
                         "sch": sch_path, "spec": spec, "dsn_to_board_offset": [dsn_dx, dsn_dy],
                         "keepouts": _keepouts(dsn, dsn_dx, dsn_dy),
                         "dsn_pad_origins": pin_origins,
                         "pad_geometry": {"schema": "dsn-pad-copper/v1",
                                          "frame": "editor mil; DSN transforms already applied",
                                          "unmatched": geometry_unmatched,
                                          "warnings": dsn.get("geometry_warnings", []) if dsn else [],
                                          "estimated": not bool(dsn_pins)}},
                 sch={k: v for k, v in sch.items() if k in comps}, arcs=arcs)
    if "plane_feedback" in spec:
        from .plane_feedback import validate

        board.source["plane_feedback"] = validate(spec["plane_feedback"], planes)
    return board


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _estimate_pad_sizes(pads):
    for p in pads:
        nn = min((math.hypot(p.x - q.x, p.y - q.y) for q in pads if q is not p), default=60.0)
        p.w = p.h = max(8.0, min(60.0, 0.6 * nn))


def load_workdir(work: str) -> Board:
    f = find_inputs(work)
    if not f["board"]:
        raise FileNotFoundError(f"board.json not found under {work}")
    return load_board(f["board"], f["tracks"], f["floorplan"], f["dsn"], f["sch"])
