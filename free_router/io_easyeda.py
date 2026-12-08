"""Load an EasyEDA Pro pcb-flow work directory into a Board.

Expected layout (as written by easyeda-all-in-one-mcp `pcb-flow`):
    <dir>/floorplan.json          board spec (optional but recommended)
    <dir>/work/board.json         components + pins (required)
    <dir>/work/tracks.json        routed copper (optional -> pre-route analysis only); a Specctra session
                                  (.ses) from Freerouting / fastroute works too, without importing it first
    <dir>/work/route.dsn          Specctra export (optional -> exact pad shapes/layers)
    <dir>/work/sch.json           schematic parts snapshot (optional -> component values and which IC a
                                  decoupling cap belongs to, by schematic proximity)
"""
from __future__ import annotations

import json
import math
import os

from .dsn import read_dsn
from .ses import read_ses
from .model import ALL_LAYERS, Board, Comp, Pad, Rules, Seg, Via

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
    """Schematic snapshot -> {ref: {"value", "x", "y", "pins": {num: (x, y)}}}.

    Accepts the MCP `sch_get_components` list ([{designator, name, x, y, pins: [{num, x, y}]}]), a
    {"parts": {ref: {..., pins: [{num, dx, dy}]}}} geometry dump (pins relative to the part), or {ref: {...}}.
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
    return out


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

    # ---- outline ---------------------------------------------------------
    if "board_half_x" in spec or "board_half" in spec:
        hx = spec.get("board_half_x", spec.get("board_half"))
        hy = spec.get("board_half_y", spec.get("board_half"))
        outline = (-hx, -hy, hx, hy)
    elif dsn and dsn["boundary"]:
        b = dsn["boundary"]
        w, h = b[2] - b[0], b[3] - b[1]
        outline = (-w / 2, -h / 2, w / 2, h / 2)
    else:
        xs = [v for c in raw["comps"] for v in (c["bbox"]["minX"], c["bbox"]["maxX"])]
        ys = [v for c in raw["comps"] for v in (c["bbox"]["minY"], c["bbox"]["maxY"])]
        outline = (min(xs) - 100, min(ys) - 100, max(xs) + 100, max(ys) + 100)

    # ---- DSN pin geometry, matched to board.json pins by position ---------
    dsn_pins = []
    if dsn:
        b = dsn["boundary"] or (0, 0, 0, 0)
        ox, oy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        for p in dsn["pins"]:
            ps = dsn["padstacks"].get(p["padstack"], {})
            bb = ps.get("bbox")
            if not bb:
                continue
            w, h = bb[2] - bb[0], bb[3] - bb[1]
            if round(p["rot"]) % 180 == 90:
                w, h = h, w
            lays = {_dsn_layer(l) for l in ps.get("layers", ())}
            dsn_pins.append((p["x"] - ox, p["y"] - oy, w, h, lays))
    n_dsn_layers = len(dsn["layers"]) if dsn else 0

    def match(x, y):
        best, bd = None, 3.0
        for q in dsn_pins:
            d = abs(q[0] - x) + abs(q[1] - y)
            if d < bd:
                best, bd = q, d
        return best

    # ---- layers ----------------------------------------------------------
    layer_set = set()
    if dsn and dsn["layers"]:
        layer_set = {_dsn_layer(l) for l in dsn["layers"]}
    if tracks:
        layer_set |= {EASYEDA_LAYER.get(int(l[1]), str(l[1])) for l in tracks.get("lines", [])}
    if ses:
        layer_set |= {_dsn_layer(w[1]) for w in ses["wires"]}
    for pour in spec.get("pours", []):
        layer_set |= {EASYEDA_LAYER.get(int(l), str(l)) for l in pour.get("layers", [])}
    layer_set |= {"Top", "Bottom"}
    layers = sorted(layer_set, key=_layer_sort_key)

    # ---- components ------------------------------------------------------
    fixed = set(spec.get("fixed", {}))
    comps = {}
    for c in raw["comps"]:
        side = "Bottom" if c.get("layer") == 2 else "Top"
        bb = c["bbox"]
        pads = []
        for pin in c["pins"]:
            m = match(pin["x"], pin["y"]) if dsn_pins else None
            if m:
                w, h, lays = m[2], m[3], m[4]
                if n_dsn_layers and len(lays) >= n_dsn_layers:
                    lays = {ALL_LAYERS}
            else:
                w = h = 20.0
                th = "TH" in c["fp"].upper().split("_")[0] or "-TH" in c["fp"].upper()
                lays = {ALL_LAYERS} if th else {side}
            pads.append(Pad(c["des"], str(pin["n"]), pin.get("net") or "", float(pin["x"]), float(pin["y"]),
                            float(w), float(h), frozenset(lays)))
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
    segs, vias = [], []
    if tracks:
        for l in tracks.get("lines", []):
            net, lay, x1, y1, x2, y2 = l[0], int(l[1]), *map(float, l[2:6])
            w = float(l[6]) if len(l) > 6 else rules.width_of(net)
            segs.append(Seg(net or "", EASYEDA_LAYER.get(lay, str(lay)), x1, y1, x2, y2, w))
        for v in tracks.get("vias", []):
            vias.append(Via(v[0] or "", float(v[1]), float(v[2]), float(v[3]) if len(v) > 3 else 24.0,
                            float(v[4]) if len(v) > 4 else 12.0))
    if ses:
        # session coordinates are in the DSN frame: shift to the board centre like the DSN pins above
        if dsn and dsn["boundary"]:
            b = dsn["boundary"]
            sx, sy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
        else:  # EasyEDA exports with the origin at the board's lower-left corner
            sx, sy = -outline[0], -outline[1]
        for net, lay, w, pts in ses["wires"]:
            for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
                segs.append(Seg(net, _dsn_layer(lay), x1 - sx, y1 - sy, x2 - sx, y2 - sy, w))
        for net, ps, x, y in ses["vias"]:
            vias.append(Via(net, x - sx, y - sy, ses["via_d"].get(ps, 24.0)))

    return Board(outline=outline, layers=layers, comps=comps, segs=segs, vias=vias, rules=rules, planes=planes,
                 diff_pairs=list(spec.get("diff_pairs", [])), routed=tracks is not None or ses is not None,
                 source={"board": board_path, "tracks": tracks_path, "floorplan": floorplan_path, "dsn": dsn_path,
                         "sch": sch_path, "spec": spec},
                 sch={k: v for k, v in sch.items() if k in comps})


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
