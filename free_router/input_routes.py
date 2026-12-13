"""Route a mixed-contact power inlet, local same-face bypasses and a shared distribution tree."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import replace

from . import signal_maze as sm
from .control_maze import protected
from .copper import CopperGraph
from .model import Seg
from .rail_routes import _join, _tails
from .semantic import _is_cap, gnd_nets, power_nets
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside


def infer(board, names, locked):
    if not names:
        return {}
    spec = board.source.get("spec", {})
    analysis = spec.get("analysis") or {}
    owners = analysis.get("decap_owner", {})
    fixed = set(locked) | protected(board) | set(board.planes)
    fixed.update(s.net for s in board.segs + board.vias)
    fixed.update(d[k] for d in board.diff_pairs for k in ("p", "n"))
    nets, ground = board.nets(), gnd_nets(board)
    result = {}
    for name in sorted((set(names) & power_nets(board)) - fixed):
        cfg = spec.get("net_rules", {}).get(name, {})
        widths = cfg.get("connector_escape_widths")
        if not isinstance(widths, dict) or not widths or not cfg.get("width") or not cfg.get("clearance"):
            continue
        if any(re.search(rx, name, re.I) for rx in analysis.get("si_critical") or ()):
            continue
        width, gap, layers = sm.rules(board, name)
        pins = {p.key: p for p in nets[name]}
        if len(pins) != len(nets[name]) or not {"Top", "Bottom"} < set(layers):
            continue
        connector = [p for p in pins.values() if board.comps[p.comp].is_connector]
        if set(widths) != {p.key for p in connector} or len({p.comp for p in connector}) != 1:
            continue
        if any(
            type(w) not in (int, float) or not 0 < w < width or w < spec.get("min_width", 0)
            for w in widths.values()
        ):
            continue
        sockets = [p for p in connector if p.through]
        contacts = [p for p in connector if not p.through]
        if len(sockets) != 2 or len(contacts) != 2 or contacts[0].layers != contacts[1].layers:
            continue
        if any(
            (p.through and p not in sockets) or (not p.through and sum(p.on(k) for k in layers) != 1)
            for p in pins.values()
        ):
            continue
        pairs = {}
        for p in contacts:
            q = min(sockets, key=lambda q: (math.dist(sm._xy(p), sm._xy(q)), q.key))
            if math.dist(sm._xy(p), sm._xy(q)) > 2 * max(p.h, p.w, q.h, q.w):
                break
            pairs[p.key] = q.key
        if len(set(pairs.values())) != len(sockets):
            continue
        groups = defaultdict(list)
        bypasses = {}
        for p in pins.values():
            c = board.comps[p.comp]
            if c.is_connector:
                continue
            if c.is_ic:
                groups[p.comp].append(p.key)
            elif _is_cap(c):
                owner = owners.get(p.comp)
                if (
                    owner not in pins
                    or not board.comps[pins[owner].comp].is_ic
                    or pins[owner].layers != p.layers
                    or not any(q.net in ground for q in c.pads)
                ):
                    break
                bypasses[p.key] = owner
                groups[pins[owner].comp].append(p.key)
            elif c.is_two_pin:
                groups[p.comp].append(p.key)
            else:
                break
        else:
            loads = {pins[k].comp for k in bypasses.values()}
            if len(loads) >= 2 and all(not board.comps[k].is_ic or k in loads for k in groups):
                result[name] = dict(contacts=pairs, widths=widths, bypasses=bypasses, loads=dict(groups))
    return result


def _inlet(tree, top, pins):
    """Join both rows and collect the two plated contacts at full width outside the footprint."""
    legs = []
    sockets = []
    for a, b in top["contacts"].items():
        p, q = pins[a], pins[b]
        face = next(k for k in tree.layers if p.on(k))
        for lines in _tails(sm._xy(p), sm._xy(q), tree.name, face, top["widths"][a]):
            if all(tree.clear(trace(s)) for s in lines):
                legs.extend(lines)
                break
        else:
            raise ValueError("No legal connector bridge at " + a)
        sockets.append(q)
    dx = sum(pins[a].x - pins[b].x for a, b in top["contacts"].items())
    dy = sum(pins[a].y - pins[b].y for a, b in top["contacts"].items())
    axis = max(((1, 0), (-1, 0), (0, 1), (0, -1)), key=lambda d: d[0] * dx + d[1] * dy)
    width = tree.width
    for layer in tree.layers:
        if layer in ("Top", "Bottom"):
            continue
        for step in (1, 1.5, 2, 2.5, 3, 4):
            lines = list(legs)
            ends = []
            for p in sockets:
                start = sm._xy(p)
                neck = math.ceil(max(p.w, p.h))
                mid = sm._round((p.x + axis[0] * neck, p.y + axis[1] * neck))
                end = sm._round((mid[0] + axis[0] * step * width, mid[1] + axis[1] * step * width))
                lines.extend(
                    [
                        Seg(tree.name, layer, *start, *mid, top["widths"][p.key]),
                        Seg(tree.name, layer, *mid, *end, width),
                    ]
                )
                ends.append(end)
            for bar in _tails(*ends, tree.name, layer, width):
                if all(tree.clear(trace(s)) for s in lines + bar):
                    tree.lines = lines + bar
                    tree.log.update(layer=layer, bar=ends)
                    return
    raise ValueError("No legal input bus")


def prepare(board, plan, anchors, z, size, via_limit, budget, report):
    if not plan:
        return board, {}
    if not size or not via_limit:
        raise ValueError("Input distribution requires vias")
    nets = replace(board, comps=anchors).nets()
    groups = {}
    for name, top in plan.items():
        pins = {p.key: p for p in nets[name]}
        log = sm._record(name)
        log.update(distribution=top, round=0, joins=[], reserved=True)
        report["signal_searches"].append(log)
        index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
        tree = sm.SignalTree(board, name, index, size, via_limit, log, budget, z)
        _inlet(tree, top, pins)
        board = replace(board, segs=board.segs + tree.lines)
        groups[name] = dict(log=log, pins=pins, prepared_checks=log["checks"])
    return board, groups


def _local(tree, terminals):
    group = sm.SignalTree(tree.board, tree.name, tree.index, tree.size, 0, tree.log, tree.budget, tree.z)
    group.checked = tree.checked
    pending = list(terminals)
    connected = [
        min(
            pending,
            key=lambda p: (min((math.dist(sm._xy(p), sm._xy(q)) for q in pending if q != p), default=0), p.key),
        )
    ]
    pending.remove(connected[0])
    while pending:
        goals = group.targets(connected)
        for p in sorted(
            pending, key=lambda p: (min(sm._distance(sm._xy(p), sm._xy(q)) for q in connected), p.key)
        ):
            if _join(group, p, goals, min(tree.budget, tree.log["checks"] + 2500)):
                connected.append(p)
                pending.remove(p)
                break
        else:
            raise ValueError("No legal input bypass at " + pending[0].key)
    return group.lines


def _clusters(tree, top, pins):
    clusters = {k: [pins[p] for p in values] for k, values in top["loads"].items()}
    for key, group in list(clusters.items()):
        for p in list(group):
            if p.key in top["bypasses"] and min(
                math.dist(sm._xy(p), sm._xy(q)) for q in group if p != q
            ) > 5 * max(p.w, p.h):
                clusters[p.key] = [p]
                group.remove(p)
    return clusters, {k: _local(tree, ps) for k, ps in clusters.items()}


def reserve(board, plan, groups, z, size, budget):
    """Keep the switched output from crossing its own input bypass."""
    for name, top in plan.items():
        state = groups[name]
        index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
        tree = sm.SignalTree(board, name, index, size, 0, state["log"], budget, z)
        tree.log["checks"] = state["prepared_checks"]
        clusters, segments = _clusters(tree, top, state["pins"])
        state.update(clusters=clusters, segments=segments, local_checks=tree.log["checks"])
        board = replace(board, segs=board.segs + [s for group in segments.values() for s in group])
    return board


def _merge(tree, clusters, segments, verify):
    clusters = clusters.copy()
    connected = []
    while clusters:
        goals = tree.targets(connected)
        # A new branch cannot attach to a reduced width connector neck.
        for k in list(goals):
            legal = {pt for s in tree.lines if s.layer == k and s.w >= tree.width for pt in sm._ends(s)}
            goals[k] = [pt for pt in goals[k] if pt in legal]
            if not goals[k]:
                del goals[k]

        def order(p):
            return min(sm._distance(sm._xy(p), pt) for points in goals.values() for pt in points), p.key

        for key in sorted(clusters, key=lambda k: min(map(order, clusters[k]))):
            for p in sorted(clusters[key], key=order):
                prior = tree.lines.copy(), tree.vias.copy()
                if _join(tree, p, goals, min(tree.budget, tree.log["checks"] + 6000)):
                    # An escape may not double back over the as yet
                    # disconnected input branch or put a drill through it.
                    tree.lines.extend(segments[key])
                    try:
                        verify(replace(tree.board, segs=tree.lines, vias=tree.vias), {tree.name}, branched=True)
                    except ValueError:
                        tree.lines, tree.vias = prior
                        continue
                    tree.log["joins"].append(p.key)
                    connected.extend(clusters.pop(key))
                    break
            else:
                continue
            break
        else:
            raise ValueError("No input connection at " + str(sorted(clusters)))


def _load_sites(board, name, lines, vias):
    """Map each used barrel to its nearest load for ranking inner-layer shortcuts.

    The graph here only ranks proposals. A shortcut still has to improve
    independently measured terminal paths including the actual layer spans.
    """
    graph = CopperGraph(replace(board, segs=lines, vias=vias))
    nearest = {}
    for pin in board.nets()[name]:
        if board.comps[pin.comp].is_connector:
            continue
        route = graph.shortest("pad:" + pin.key, lambda key: key.startswith("via:"))
        if route:
            distance, _, target = route
            nearest[target] = min(nearest.get(target, (math.inf, "")), (distance, pin.key))
    return {key: graph.node_xy[target] for target, (_, key) in nearest.items()}


def complete(board, plan, groups, z, size, via_limit, budget, verify):
    rows = []
    for name, top in plan.items():
        log = groups[name]["log"]
        state = groups[name]
        log.update(joins=[], checks=state["local_checks"])
        base = replace(board, segs=[s for s in board.segs if s.net != name])
        index = SpacingIndex(base, octagonal_tracks=True, octagonal_vias=True)
        tree = sm.SignalTree(base, name, index, size, via_limit, log, budget, z)
        local = [s for ss in state["segments"].values() for s in ss]
        tree.lines = [s for s in board.segs if s.net == name and s not in local]
        _merge(tree, state["clusters"], state["segments"], verify)
        lines, vias = tree.lines, tree.vias
        verify(replace(base, segs=lines, vias=vias), {name}, branched=True)
        if any(
            index.blocker(obj, tree.gap) or not inside(base, obj)
            for obj in [*map(trace, lines), *map(hole, vias)]
        ):
            raise ValueError("Input bus clearance")
        board = replace(base, segs=base.segs + lines, vias=base.vias + vias)
        paths = sm._paths(base, board, name, z, 0.0)
        log["sites"] = _load_sites(board, name, lines, vias)
        rows.append(
            dict(
                net=name,
                distribution=top,
                paths=paths,
                width_mil=tree.width,
                lines=len(lines),
                vias=len(vias),
                length_mm=sum(s.length for s in lines) * 0.0254,
            )
        )
    return board, rows
