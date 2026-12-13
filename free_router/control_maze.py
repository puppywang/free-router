"""Repack obstructing ordinary-net chains between fixed copper junctions."""

from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict
from dataclasses import replace
from itertools import count, islice, permutations

from .bundle_job import dogleg
from .coupled_maze import DIRS, _lines
from .fanout_escape import _width, path_changes
from .io_easyeda import _dsn_layer
from .si import SI_DEFAULTS, classify_nets
from .spacing import Shape, SpacingIndex, separation, trace
from .via_relief import hole, inside


def protected(board):
    spec = board.source.get("spec", {})
    pre = spec.get("prewires") or {}
    if not isinstance(pre, dict):
        raise ValueError("Unrecognised prewires")
    return {obj["net"] for kind in ("wires", "vias") for obj in pre.get(kind, ())}


def eligible(board, locked):
    cfg = {**SI_DEFAULTS, **(board.source.get("spec", {}).get("analysis") or {})}
    classes = classify_nets(board, cfg)
    excluded = set(locked) | protected(board) | set(board.planes)
    excluded.update(d[k] for d in board.diff_pairs for k in ("p", "n"))
    return {
        name
        for name, pads in board.nets().items()
        if name not in excluded
        and classes.get(name, {}).get("class") == "normal"
        and not re.search(r"(?:^|_)(?:PWR|VCC|VBUS|VIN|VOUT|VDD|BST|FB|SW|CLK|XTAL)(?:_|$)", name, re.I)
        and len(pads) > 1
        and len({p.key for p in pads}) == len(pads)
    }


def _ends(s):
    return (s.x1, s.y1), (s.x2, s.y2)


def _distance(a, b):
    x, y = sorted([abs(a[0] - b[0]), abs(a[1] - b[1])])
    return y + (math.sqrt(2) - 1) * x


def _chains(board, route, displaced):
    # Freeze pad and via contacts, all forks, changes in layer/width, and
    # junctions along a segment body. Only unambiguous linear runs may change.
    index = SpacingIndex(replace(board, comps={}, segs=route.segs, vias=route.vias))
    remove = set()
    tasks = []
    for net in sorted(displaced):
        contacts = [hole(v) for v in board.vias if v.net == net]
        contacts.extend(
            Shape(net, g.layer, g.points, g.radius, p.key) for p in board.nets()[net] for g in p.geometry
        )
        by_layer = defaultdict(dict)
        for i, s in enumerate(board.segs):
            if s.net == net:
                by_layer[s.layer][i] = s
        found = False
        for layer, lines in by_layer.items():
            refs = defaultdict(list)
            taps = set()
            forbid = set()
            for i, s in lines.items():
                for xy in _ends(s):
                    refs[xy].append(i)
            for i, s in lines.items():
                t = trace(s)
                for o in contacts:
                    if o.layer not in ("*", layer) or separation(o, t) > 1e-7:
                        continue
                    hits = [p for p in _ends(s) if separation(o, replace(t, points=(p,))) <= 1e-7]
                    if hits:
                        taps.update(hits)
                    else:
                        forbid.add(i)
                for j, other in lines.items():
                    if i >= j or set(_ends(s)) & set(_ends(other)):
                        continue
                    if separation(t, trace(other)) <= 1e-7:
                        forbid.update([i, j])
            for i, s in lines.items():
                if i in remove or not index.blocker(trace(s)):
                    continue
                if i in forbid:
                    raise ValueError("Interior control contact")
                allowed = (
                    board.source.get("spec", {}).get("net_rules", {}).get(net, {}).get("layers", board.layers)
                )
                _width(board, net, s.w)
                if layer not in {_dsn_layer(k) for k in allowed}:
                    raise ValueError("Control layer mismatch")
                ids = {i}
                ends = []
                for p in _ends(s):
                    last = i
                    while p not in taps and len(refs[p]) == 2:
                        (following,) = set(refs[p]) - {last}
                        if following in forbid or lines[following].w != s.w:
                            break
                        if following in ids or following in remove:
                            raise ValueError("Looped control")
                        ids.add(following)
                        a, b = _ends(lines[following])
                        p = b if a == p else a
                        last = following
                    ends.append(p)
                if ends[0] == ends[1]:
                    raise ValueError("Closed control run")
                remove.update(ids)
                tasks.append((net, layer, s.w, *ends, sum(lines[j].length for j in ids)))
                found = True
        if not found:
            raise ValueError("Control blocker not found")
    return tasks, remove


def _reroute(board, task, limit):
    name, layer, width, a, b, length = task
    index = SpacingIndex(board, octagonal_tracks=True)
    fixed = [trace(s) for s in board.segs if s.net == name and s.layer == layer]
    fixed.extend(hole(v) for v in board.vias if v.net == name)
    fixed.extend(
        Shape(name, g.layer, g.points, g.radius, p.key)
        for p in board.nets()[name]
        for g in p.geometry_on(layer)
    )

    # Copper originally attached at the two fixed endpoints is allowed there only.
    def valid(s):
        t = trace(s)
        if not inside(board, t) or index.blocker(t):
            return False
        for old in fixed:
            if separation(old, t) > 1e-7:
                continue
            ends = [pt for pt in (a, b) if separation(old, replace(t, points=(pt,))) <= 1e-7]
            if not ends:
                return False
            if len(old.points) == 2:
                for p in ends:
                    if p in old.points and p in t.points:
                        x, y = next(q for q in old.points if q != p)
                        u, v = next(q for q in t.points if q != p)
                        if (x - p[0]) * (u - p[0]) + (y - p[1]) * (v - p[1]) > 1e-6:
                            return False
        return True

    def straight(points):
        for x, y, z in zip(points, points[1:], points[2:]):
            if (y[0] - x[0]) * (z[0] - y[0]) + (y[1] - x[1]) * (z[1] - y[1]) < -1e-6:
                return False
        return True

    step = max(width, board.rules.clearance_of(name))
    queue = []
    best = {}
    idx = count()
    heapq.heappush(queue, (0, next(idx), 0, a, -1, (a,)))
    # 1 mm per endpoint budget is checked exactly after all chains are restored.
    maximum = length + 1 / 0.0254
    for _ in range(limit):
        if not queue:
            break
        _, _, g, pt, d, path = heapq.heappop(queue)
        if g > best.get((pt, d), math.inf):
            continue
        for rest in (dogleg(pt, b), dogleg(b, pt)[::-1]):
            if not straight(path[-2:] + tuple(rest[1:])):
                continue
            if all(valid(s) for s in _lines(name, layer, width, rest)):
                lines = _lines(name, layer, width, path + tuple(rest[1:]))
                if lines and all(valid(s) for s in lines):
                    return lines
        for turn in range(8) if d < 0 else (d, (d + 1) % 8, (d - 1) % 8):
            dx, dy = DIRS[turn]
            nxt = round(pt[0] + step * dx, 5), round(pt[1] + step * dy, 5)
            cost = g + math.dist(pt, nxt)
            heuristic = _distance(nxt, b)
            if (
                nxt in path
                or cost + heuristic > maximum + 1e-6
                or cost >= best.get((nxt, turn), math.inf) - 1e-6
            ):
                continue
            if not valid(_lines(name, layer, width, [pt, nxt])[0]):
                continue
            best[nxt, turn] = cost
            heapq.heappush(
                queue, (cost + heuristic * 1.1 + step * (d != turn), next(idx), cost, nxt, turn, path + (nxt,))
            )
    raise ValueError("Control reroute exhausted")


def repack(board, route, displaced, z, growth, *, budget=1600):
    if not displaced:
        return board, []
    tasks, remove = _chains(board, route, displaced)
    # Simultaneous rip-up allows a chain to use a corridor another one vacates.
    fixed = replace(
        board,
        segs=[s for i, s in enumerate(board.segs) if i not in remove] + route.segs,
        vias=board.vias + route.vias,
    )
    if len(tasks) > 8:
        raise ValueError("Too many interacting runs")
    for order in islice(permutations(sorted(tasks, key=lambda t: t[-1])), 6):
        trial = fixed
        try:
            for task in order:
                wires = _reroute(trial, task, budget)
                trial = replace(trial, segs=trial.segs + wires)
            paths = [p for name in sorted(displaced) for p in path_changes(board, trial, name, z, growth)]
            return replace(
                trial, segs=[s for s in trial.segs if s.net not in {r.net for r in route.segs}], vias=board.vias
            ), paths
        except ValueError:
            continue
    raise ValueError("No legal control order")
