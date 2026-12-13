"""Ground launches to dedicated reference planes, with explicit drilled thermal pad permission."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import product

from . import signal_maze as sm
from .control_maze import protected
from .copper import _point_in_polygon, _polygon_edges, _pt_seg_dist
from .layout_relief import source_text
from .model import Via, is_gnd
from .rail_routes import _tails
from .route_returns import _annulus, _fills
from .spacing import SpacingIndex, separation, trace
from .via_relief import hole


def infer(board, names, locked):
    fixed = set(locked) | protected(board) | {s.net for s in board.segs + board.vias}
    fixed.update(d[leg] for d in board.diff_pairs for leg in ("p", "n"))
    rules = board.source.get("spec", {}).get("net_rules", {})
    plan = {}
    for name in sorted((set(names) & set(board.planes)) - fixed):
        cfg = rules.get(name, {})
        top = cfg.get("ground_fanout")
        if (
            not is_gnd(name)
            or not isinstance(top, dict)
            or any(
                type(cfg.get(k)) not in (float, int) or not math.isfinite(cfg[k]) or cfg[k] <= 0
                for k in ("width", "clearance")
            )
        ):
            continue
        layers = set(board.planes[name])
        if len(layers) < 2 or not layers <= set(board.layers) - {"Top", "Bottom"}:
            continue
        if any(layers.intersection(lays) for k, lays in board.planes.items() if k != name):
            continue
        pads = [p for p in board.nets().get(name, ()) if not p.through]
        by_key = {p.key: p for p in pads}
        if (
            not pads
            or len(by_key) != len(pads)
            or any(len(p.layers) != 1 or not p.layers <= {"Top", "Bottom"} for p in pads)
        ):
            continue
        widths = top.get("terminal_widths", {})
        arrays = top.get("thermal_counts", {})
        if not isinstance(widths, dict) or not isinstance(arrays, dict):
            continue
        if any(
            k not in by_key or type(v) not in (float, int) or not math.isfinite(v) or v < cfg["width"]
            for k, v in widths.items()
        ):
            continue
        if any(
            k not in by_key
            or not board.comps[by_key[k].comp].is_ic
            or type(v) != int
            or not 4 <= v <= 64
            or math.isqrt(v) ** 2 != v
            for k, v in arrays.items()
        ):
            continue
        plan[name] = dict(terminal_widths=widths, thermal_counts=arrays)
    return plan


def _build(board, name, anchors, size, budget, log):
    gap = board.source.get("hole_gap_mil", 0)
    if not size or len(size) != 2 or not 0 < size[1] < size[0] < math.inf or not 0 < gap < math.inf:
        raise ValueError("Need a declared via and a drill rule for plane routing")
    pins = replace(board, comps=anchors).nets()[name]
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    tree = sm.SignalTree(board, name, index, size, 0, log, budget)
    if any(not p.through and not p.layers.intersection(tree.layers) for p in pins):
        raise ValueError("Ground breakout on a forbidden layer")
    tree.lands = [p for p in pins if p.through]
    tree.post_keys = {p.key for p in tree.lands}
    tree.fills = (
        _fills(source_text(board), name, tuple(board.source["dsn_to_board_offset"]))
        if board.source.get("dsn")
        else {}
    )
    tree.vias = [v for v in board.vias if v.net == name]
    tree.local = SpacingIndex(replace(board, comps={}, segs=[], vias=[]))
    for shape in tree.pads:
        tree.local.add(shape)
    return tree, {p.key: p for p in pins if not p.through}


def _drill(tree, site, thermal=None):
    via = Via(tree.name, *site, *tree.size)
    obj = hole(via)
    if not tree.clear(obj):
        return
    clearance = max(tree.gap, tree.index.gaps.get(("Via", "Via"), 0))
    spacing = tree.board.source["hole_gap_mil"]
    if any(
        math.dist(site, (v.x, v.y)) < max((via.d + v.d) / 2 + clearance, (via.drill + v.drill) / 2 + spacing)
        for v in tree.vias
    ):
        return
    # Also exclude same-net pads. A large exposed pad is the sole exception,
    # and only when the complete annulus lies inside its authorised outline.
    for other in tree.local.blockers(replace(obj, net=""), max(0.25, spacing)):
        if other.owner == thermal:
            continue
        required = max(0.25, spacing - (via.d - via.drill) / 2) if other.owner in tree.post_keys else 0.25
        if separation(other, obj) <= required:
            return
    if tree.fills and not _annulus(tree.fills, tree.board.planes[tree.name], site, via.d / 2):
        return
    return via


def _array(tree, p, count):
    face = next(iter(p.layers))
    shapes = p.geometry_on(face)
    if len(shapes) != 1 or shapes[0].kind not in ("polygon", "rect") or len(shapes[0].points) != 4:
        raise ValueError("Need a rectangular thermal pad at " + p.key)
    poly = shapes[0].points
    (x, y), (u, v) = poly[:2]
    side = math.hypot(u - x, v - y)
    if side <= 0:
        raise ValueError("Degenerate thermal pad " + p.key)
    dx, dy = (u - x) / side, (v - y) / side
    n = math.isqrt(count)
    first = math.ceil(
        max(
            tree.size[0] + max(tree.gap, tree.index.gaps.get(("Via", "Via"), 0)),
            tree.size[1] + tree.board.source["hole_gap_mil"],
        )
    )
    last = min(3 * int(tree.size[0]), math.floor(side / (n - 1)))
    for pitch in range(last, first - 1, -1):
        points = []
        for i, j in product(range(n), repeat=2):
            a, b = (i - (n - 1) / 2) * pitch, (j - (n - 1) / 2) * pitch
            pt = sm._round((p.x + dx * a - dy * b, p.y + dy * a + dx * b))
            if not _point_in_polygon(*pt, poly) or any(
                _pt_seg_dist(*pt, *r, *s)[0] < tree.size[0] / 2 + 0.25 for r, s in _polygon_edges(poly)
            ):
                break
            via = _drill(tree, pt, p.key)
            if not via:
                break
            points.append(via)
        else:
            tree.vias.extend(points)
            # Register the common land explicitly for centreline readers.
            for site in points:
                if (site.x, site.y) != sm._xy(p):
                    for lines in _tails(sm._xy(p), (site.x, site.y), tree.name, face, tree.width):
                        if all(tree.clear(trace(s)) for s in lines):
                            tree.lines.extend(lines)
                            break
                    else:
                        raise ValueError("Obstructed thermal land " + p.key)
            tree.log["arrays"][p.key] = dict(pitch_mil=pitch, holes=[(v.x, v.y) for v in points])
            return
    raise ValueError("No thermal array at " + p.key)


def _launch(tree, p, width, radius, step, *, grid=False, probe=False):
    start = sm._xy(p)
    layer = next(iter(p.layers))
    nearby = [sm._xy(v) for v in tree.vias + tree.lands if math.dist(start, sm._xy(v)) <= radius]

    def route(pt):
        for lines in _tails(start, pt, tree.name, layer, width):
            if lines and all(tree.clear(trace(s)) for s in lines):
                return lines

    def options():
        for pt in sorted(nearby, key=lambda e: sm._distance(start, e)):
            if lines := route(pt):
                yield sum(s.length for s in lines), lines, None
                break
        if grid:
            # Also allow a bend between the pad and its drill. A narrow
            # pocket outside the eight axial rays may be the only exit.
            offsets = range(-radius, radius + 1, step)
            sites = sorted(
                (sm._distance((0, 0), (i, j)), i, j)
                for i, j in product(offsets, repeat=2)
                if tree.size[0] / 2 < math.hypot(i, j) <= radius
            )
            for distance, i, j in sites:
                pt = sm._round((p.x + i, p.y + j))
                if (lines := route(pt)) and (via := _drill(tree, pt)):
                    yield distance + tree.size[0] * 0.6, lines, via
                    break
            return
        limit = int(radius // step)
        for i in range(1, limit + 1):
            for dx, dy in sm.DIRS:
                pt = sm._round((p.x + dx * i * step, p.y + dy * i * step))
                if (lines := route(pt)) and (via := _drill(tree, pt)):
                    yield sum(s.length for s in lines) + tree.size[0] * 0.6, lines, via

    best = None
    for item in options():
        if probe:
            return True
        if best is None or item[0] < best[0]:
            best = item
    if not best:
        return False
    _, lines, via = best
    tree.lines.extend(lines)
    if via:
        tree.vias.append(via)
    tree.log["launches"][p.key] = dict(
        length_mil=sum(s.length for s in lines), width_mil=width, at=sm._ends(lines[-1])[1], new_via=bool(via)
    )
    return True


def prepare(board, plan, anchors, size, budget, report):
    groups = {}
    for name, top in plan.items():
        log = sm._record(name)
        log.update(ground=True, arrays={}, launches={})
        report.setdefault("ground_searches", []).append(log)
        tree, pins = _build(board, name, anchors, size, budget, log)
        for key, count in top["thermal_counts"].items():
            _array(tree, pins[key], count)
        for p in pins.values():
            if p.key in top["thermal_counts"]:
                continue
            if p.key in top["terminal_widths"] or board.comps[p.comp].is_connector:
                width = top["terminal_widths"].get(p.key, tree.width)
                if not _launch(tree, p, width, 80, 5):
                    raise ValueError("No ground breakout at " + p.key)
        board = replace(board, segs=board.segs + tree.lines, vias=board.vias + tree.vias)
        groups[name] = dict(log=log, checks=log["checks"], launches=log["launches"].copy())
    return board, groups


def reserve(board, plan, groups, anchors, size, budget):
    """Route the scarce ground exits before ordinary tracks seal their pockets."""
    updated = {}
    for name, top in plan.items():
        state = groups[name]
        log = state["log"]
        log.update(checks=state["checks"], launches=state["launches"].copy(), reserved=[])
        tree, pins = _build(board, name, anchors, size, budget, log)
        for p in pins.values():
            if p.key in top["thermal_counts"] or p.key in log["launches"]:
                continue
            if _launch(tree, p, tree.width, 65, 5, probe=True):
                continue
            if _launch(tree, p, tree.width, 101, 3, grid=True) or _launch(tree, p, tree.width, 130, 2):
                log["reserved"].append(p.key)
        board = replace(
            board, segs=board.segs + tree.lines, vias=[v for v in board.vias if v.net != name] + tree.vias
        )
        updated[name] = dict(log=log, checks=log["checks"], launches=log["launches"].copy())
    return board, updated


def complete(board, plan, groups, anchors, size, budget, *, repair=None):
    for name, top in plan.items():
        state = groups[name]
        log = state["log"]
        log.update(checks=state["checks"], launches=state["launches"].copy())
        tree, pins = _build(board, name, anchors, size, budget, log)
        pending = [
            p for p in pins.values() if p.key not in top["thermal_counts"] and p.key not in log["launches"]
        ]
        for p in list(pending):
            if _launch(tree, p, tree.width, 65, 5):
                pending.remove(p)
        for p in list(pending):
            if _launch(tree, p, tree.width, 101, 3, grid=True) or _launch(tree, p, tree.width, 130, 2):
                pending.remove(p)
        board = replace(
            board, segs=board.segs + tree.lines, vias=[v for v in board.vias if v.net != name] + tree.vias
        )
        if pending:
            recovered = repair(board, name, pending, log) if repair else None
            if recovered is None:
                raise ValueError("No ground launch at " + str([p.key for p in pending]))
            board, detail = recovered
            log["launches"].update(detail["launches"])
            log["checks"] = detail["checks"]
    return board
