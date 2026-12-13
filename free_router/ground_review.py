"""Reconstruct plane launches from the delivered copper, independently of search logs."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from .copper import _point_in_polygon, _polygon_edges, _pt_seg_dist
from .layout_relief import source_text
from .model import is_gnd
from .plane_access import assess
from .route_returns import _annulus, _fills
from .signal_maze import rules
from .spacing import trace
from .via_contacts import audit
from .via_relief import inside


def _thermal(board, name, expected, contacts):
    count = Counter()
    for row in contacts:
        if row["net"] != name or not row["pads"]:
            continue
        if len(row["pads"]) != 1:
            raise ValueError("Ground annulus touches several pads")
        pad = row["pads"][0]
        key = pad["key"]
        if key not in expected or pad["through"] or not pad["drill_touches"]:
            raise ValueError("Undeclared ground via in pad " + key)
        land = board.pad(key)
        shapes = land.geometry_on(pad["layer"])
        via = board.vias[row["index"]]
        if (
            land.net != name
            or not board.comps[land.comp].is_ic
            or len(shapes) != 1
            or len(shapes[0].points) != 4
        ):
            raise ValueError("Invalid exposed pad " + key)
        poly = shapes[0].points
        if not _point_in_polygon(via.x, via.y, poly) or any(
            _pt_seg_dist(via.x, via.y, *a, *b)[0] < via.d / 2 for a, b in _polygon_edges(poly)
        ):
            raise ValueError("Incomplete thermal land " + key)
        count[key] += 1
    if dict(count) != expected:
        raise ValueError("Incorrect thermal via counts")
    return dict(count)


def launches(board, name, contacts):
    """Require a full-width endpoint path from each land to a plated centre."""
    cfg = board.source["spec"]["net_rules"][name]["ground_fanout"]
    widths = cfg.get("terminal_widths", {})
    arrays = _thermal(board, name, cfg.get("thermal_counts", {}), contacts)
    width, _, allowed = rules(board, name)
    pads = board.nets()[name]
    smd = [p for p in pads if not p.through]
    holes = [v for v in board.vias if v.net == name]
    plated = {(v.x, v.y) for v in holes}
    fills = _fills(source_text(board), name, tuple(board.source["dsn_to_board_offset"]))
    if not fills or any(not _annulus(fills, board.planes[name], (v.x, v.y), v.d / 2) for v in holes):
        raise ValueError("No full ground via land in DSN planes")
    graph = defaultdict(list)
    for s in board.segs:
        if s.net != name:
            continue
        if s.layer not in allowed or s.arc >= 0 or s.w < width or not inside(board, trace(s)):
            raise ValueError("Invalid ground trace")
        a, b = (s.layer, s.x1, s.y1), (s.layer, s.x2, s.y2)
        graph[a].append((b, s.w))
        graph[b].append((a, s.w))
    reached = {}
    for gauge in {width, *widths.values()}:
        # The DSN grid and the editor snapshot round pin origins differently.
        # Via positions have the same precision as the line endpoints.
        todo = [
            node
            for node in graph
            if node[1:] in plated or any(p.through and math.dist(node[1:], (p.x, p.y)) <= 0.101 for p in pads)
        ]
        seen = set(todo)
        while todo:
            for nxt, w in graph[todo.pop()]:
                if nxt not in seen and w >= gauge:
                    todo.append(nxt)
                    seen.add(nxt)
        reached[gauge] = seen
    for p in smd:
        gauge = widths.get(p.key, width)
        if not any(p.on(layer) and math.hypot(x - p.x, y - p.y) <= 0.101 for layer, x, y in reached[gauge]):
            raise ValueError("No explicit full-width ground path at " + p.key)
    return dict(
        surface_pads=len(smd),
        through_pads=len(pads) - len(smd),
        vias=len(holes),
        thermal_counts=arrays,
        terminal_widths=widths,
    )


def declared(board):
    """Identify constrained ground planes for readback, without permission to edit them."""
    spec = board.source.get("spec", {}).get("net_rules", {})
    return {n for n in board.planes if is_gnd(n) and "ground_fanout" in spec.get(n, {})}


def review(board, names):
    contacts = audit(board)["contacts"]
    result = {}
    for name in sorted(names):
        row = launches(board, name, contacts)
        row["planes"] = [assess(board, name, cell) for cell in (2.0, 1.0)]
        if not all(grid["model_connected"] for grid in row["planes"]):
            raise ValueError("Unreachable ground on " + name)
        result[name] = row
    return result
