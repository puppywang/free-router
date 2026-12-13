"""Route missing ordinary signals as growing trees on a multilayer octilinear grid."""

from __future__ import annotations

import heapq
import math
from collections import Counter
from dataclasses import asdict, replace
from itertools import combinations, count, islice, permutations

from .bundle_job import dogleg
from .control_maze import _distance, _ends
from .copper import CopperGraph
from .coupled_maze import DIRS, _lines, _round
from .fanout_escape import _width
from .io_easyeda import _dsn_layer
from .model import Seg, Via
from .pair_path import _path
from .spacing import Shape, SpacingIndex, separation, trace
from .via_relief import hole, inside


def rules(board, name):
    table = board.source.get("spec", {}).get("net_rules", {})
    cfg = {**table.get("default", {}), **table.get(name, {})}
    width = _width(board, name, cfg.get("width", board.rules.width_of(name)))
    declared = cfg.get("clearance", 0)
    if not math.isfinite(declared) or declared < 0:
        raise ValueError("Invalid signal clearance")
    gap = max(board.rules.clearance_of(name), declared)
    if not math.isfinite(gap) or gap <= 0:
        raise ValueError("Invalid signal clearance")
    allowed = {_dsn_layer(k) for k in cfg.get("layers", board.layers)}
    allowed.difference_update(layer for planes in board.planes.values() for layer in planes)
    return width, gap, tuple(k for k in board.layers if k in allowed)


def _xy(pad):
    return _round((pad.x, pad.y))


def _sort_key(board, pins, name):
    pads = pins[name]
    width, gap, layers = rules(board, name)
    span = max(_distance(_xy(a), _xy(b)) for a, b in combinations(pads, 2))
    return len(layers), min(min(p.w, p.h) for p in pads) / (width + gap), -span, name


def _turns(path):
    # The final off-grid connection must also keep bends at most 45 degrees.
    for a, b, c in zip(path, path[1:], path[2:]):
        u, v = b[0] - a[0], b[1] - a[1]
        x, y = c[0] - b[0], c[1] - b[1]
        if u * x + v * y < abs(u * y - v * x) - 1e-6:
            return False
    return True


class SignalTree:
    def __init__(self, board, name, index, size, via_limit, log, budget, z=None):
        self.board, self.name, self.index = board, name, index
        self.width, self.gap, self.layers = rules(board, name)
        self.size, self.via_limit = size, via_limit if size and len(self.layers) > 1 else 0
        self.log, self.budget = log, budget
        self.z = z if z is not None else dict.fromkeys(self.layers, 0.0)
        self.lines, self.vias = [], []
        self.pads = [
            Shape(name, g.layer, g.points, g.radius, p.key) for p in board.nets()[name] for g in p.geometry
        ]
        self.checked = {}
        self.hit_sites = Counter()

    def clear(self, obj):
        key = obj.layer, obj.points, obj.radius, obj.kind
        if key not in self.checked:
            if self.log["checks"] >= self.budget:
                raise ValueError("Signal budget exhausted")
            self.log["checks"] += 1
            ok = inside(self.board, obj)
            if ok:
                blocker = self.index.blocker(obj, self.gap)
                if blocker:
                    ok = False
                    self.log["obstacles"][blocker.net or blocker.owner] += 1
                    if blocker.kind in ("Track", "Via"):
                        self.log["routing_obstacles"][blocker.net] += 1
                    if blocker.kind == "Via" and blocker.net in self.board.planes:
                        self.hit_sites[(blocker.net, *blocker.points[0])] += 1
            self.checked[key] = ok
        return self.checked[key]

    def via(self, pt, placed):
        obj = hole(Via(self.name, *pt, *self.size))
        if not self.clear(obj):
            return False
        via_gap = max(self.gap, self.index.gaps.get(("Via", "Via"), 0))
        if any(math.dist(pt, (v.x, v.y)) < self.size[0] + via_gap for v in (*self.vias, *placed)):
            return False
        return all(separation(p, obj) > 1e-7 for p in self.pads) and all(
            separation(trace(s), obj) > 1e-7 for s in self.lines
        )

    def targets(self, pins):
        # Existing layer junctions, plus a legal interior tap on each long run.
        goals = {k: set() for k in self.layers}
        for p in pins:
            for k in self.layers:
                if p.on(k):
                    goals[k].add(_xy(p))
        for v in self.vias:
            for k in self.layers:
                goals[k].add((v.x, v.y))
        for s in self.lines:
            a, b = _ends(s)
            goals[s.layer].update((a, b))
            if s.length > 4 * self.width:
                goals[s.layer].add(_round(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)))
        return {k: sorted(v) for k, v in goals.items() if v}

    def tap(self, layer, pt):
        for i, s in enumerate(self.lines):
            a, b = _ends(s)
            if s.layer == layer and pt not in (a, b) and pt == _round(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)):
                self.lines[i : i + 1] = [replace(s, x2=pt[0], y2=pt[1]), replace(s, x1=pt[0], y1=pt[1])]
                return

    def connect(self, start, goals, step, limit, launch=None):
        via_cost = max(50, step * 10)
        queue, best, serial = [], {}, count()
        all_goals = sorted({p for points in goals.values() for p in points})
        if not all_goals:
            return False
        # Distinguish drilling cost from travel inside the barrel. Count the
        # unavoidable remaining vertical distance once, without the XY weight.
        vertical = {k: min(abs(self.z[k] - self.z[t]) for t in goals) / 0.0254 for k in self.layers}

        def push(cost, layer, d, path, lines, vias):
            remaining = self.via_limit - len(vias)
            if not remaining and layer not in goals:
                return
            pt = path[-1]
            key = (pt, layer, d, len(vias))
            if cost >= best.get(key, math.inf) - 1e-6:
                return
            best[key] = cost
            estimate = min(_distance(pt, x) for x in (all_goals if remaining else goals[layer]))
            if layer not in goals:
                estimate += via_cost
            priority = cost + 1.28 * estimate + vertical[layer]
            heapq.heappush(queue, (priority, next(serial), cost, key, path, lines, vias))

        for layer in self.layers:
            if launch and not start.on(layer):
                pt, lines, via = launch
                travel = abs(self.z[lines[0].layer] - self.z[layer]) / 0.0254
                push(via_cost + travel + sum(s.length for s in lines), layer, -1, (pt,), tuple(lines), (via,))
            elif not launch and start.on(layer):
                push(0, layer, -1, (_xy(start),), (), ())
        while queue and self.log["checks"] < limit:
            _, _, cost, key, path, lines, vias = heapq.heappop(queue)
            pt, layer, d, depth = key
            if cost > best[key] + 1e-6:
                continue
            self.log["expanded"] += 1
            if layer in goals:
                for goal in sorted(goals[layer], key=lambda p: _distance(pt, p)):
                    if d >= 0 and _distance(pt, goal) > step * 7:
                        break
                    for rest in (dogleg(pt, goal), dogleg(goal, pt)[::-1]):
                        if not _turns(path[-2:] + tuple(rest[1:])):
                            continue
                        tail = _lines(self.name, layer, self.width, path + tuple(rest[1:]))
                        if not tail or not all(self.clear(trace(s)) for s in tail):
                            continue
                        branch = [*lines, *tail]
                        if self.lines and not self.join(branch, goal, layer):
                            continue
                        if self.board.source.get("plane_feedback") and self._cuts_via(branch, vias):
                            self.log["via_shortcuts"] = self.log.get("via_shortcuts", 0) + 1
                            continue
                        self.tap(layer, goal)
                        self.lines.extend(branch)
                        self.vias.extend(vias)
                        return True
            for turn in range(8) if d < 0 else (d, (d - 1) % 8, (d + 1) % 8):
                dx, dy = DIRS[turn]
                nxt = _round((pt[0] + dx * step, pt[1] + dy * step))
                added = math.dist(pt, nxt) + (step * 0.75 if d >= 0 and d != turn else 0)
                if nxt in path or cost + added >= best.get((nxt, layer, turn, depth), math.inf) - 1e-6:
                    continue
                if self.clear(trace(Seg(self.name, layer, *pt, *nxt, self.width))):
                    push(cost + added, layer, turn, path + (nxt,), lines, vias)
            if d >= 0 and depth < self.via_limit and self.via(pt, vias):
                more = lines + tuple(_lines(self.name, layer, self.width, path))
                holes = vias + (Via(self.name, *pt, *self.size),)
                for other in self.layers:
                    if layer != other:
                        travel = abs(self.z[layer] - self.z[other]) / 0.0254
                        push(cost + via_cost + travel, other, -1, (pt,), more, holes)
        return False

    def _cuts_via(self, branch, vias):
        """Check nonlocal self-contacts before committing a branch or splitting a tap."""
        from .route_pairs import _local_corner

        edges = [trace(s) for s in branch]
        lines = None
        for v in (*self.vias, *vias):
            obj = hole(v)
            for wire in edges:
                if obj.points[0] in wire.points or separation(wire, obj) > 1e-7:
                    continue
                if lines is None:
                    lines = edges + [trace(s) for s in self.lines]
                if not _local_corner(obj, wire, lines):
                    return True
        return False

    def join(self, branch, goal, layer):
        # No implicit copper-body crossings or overlapping runs at a branch.
        for s in branch:
            for old in self.lines:
                if s.layer != old.layer or separation(trace(s), trace(old)) > 1e-7:
                    continue
                if s is not branch[-1] or s.layer != layer:
                    return False
                a, b = _ends(old)
                if goal not in (a, b, _round(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))):
                    return False
                u, v = s.x1 - goal[0], s.y1 - goal[1]
                if any((x - goal[0]) * u + (y - goal[1]) * v > 1e-6 for x, y in (a, b)):
                    return False
        return True

    def route(self, pads, launch=None, first=None):
        step = round(max(self.width, self.gap), 5)
        start = first[0] if first else _start(self.board, pads)
        rest = [p for p in pads if p != start]
        connected = [first[1] if first else min(rest, key=lambda p: (_distance(_xy(start), _xy(p)), p.key))]
        pending = [p for p in pads if p not in connected]
        while pending:
            goals = self.targets(connected)
            if len(connected) > 1:
                start = min(pending, key=lambda p: (min(_distance(_xy(p), _xy(q)) for q in connected), p.key))
            limit = self.log["checks"] + max(1, (self.budget - self.log["checks"]) // (len(pending) + 1))
            if not self.connect(start, goals, step, limit, launch):
                if len(connected) == 1 and not launch:
                    start, connected[0] = connected[0], start
                    pending = [p for p in pads if p not in connected]
                    goals = self.targets(connected)
                if not self.connect(start, goals, round(step * 0.7, 5), self.budget, launch):
                    raise ValueError("No legal signal branch")
            launch = None
            connected.append(start)
            pending.remove(start)
        return self.lines, self.vias


def _start(board, pads):
    # Escape from dense packages first, leaving off-grid tails at the easier end.
    return min(pads, key=lambda p: (-len(board.comps[p.comp].pads), min(p.w, p.h), p.key))


def _escapes(tree, pad, limit, step=None):
    """Enumerate diverse first-via sites from one narrow, fixed pin."""
    layer = next(k for k in tree.layers if pad.on(k))
    step = step or round(max(tree.gap, tree.width) / 2, 5)
    queue = [(0, -1, (_xy(pad),))]
    best = {}
    candidates = []
    while queue and tree.log["checks"] + 16 <= limit and len(candidates) < 56:
        cost, d, path = heapq.heappop(queue)
        pt = path[-1]
        if cost > best.get((pt, d), math.inf) + 1e-6:
            continue
        if (
            d >= 0
            and not any(
                math.dist(pt, q) < step * 2
                and (ls[0].x2 - ls[0].x1) * (path[1][0] - path[0][0])
                + (ls[0].y2 - ls[0].y1) * (path[1][1] - path[0][1])
                >= 0
                for q, ls, _ in candidates
            )
            and tree.via(pt, ())
        ):
            segments = _lines(tree.name, layer, tree.width, path)
            candidates.append((pt, segments, Via(tree.name, *pt, *tree.size)))
        for turn in range(8) if d < 0 else (d, (d - 1) % 8, (d + 1) % 8):
            dx, dy = DIRS[turn]
            nxt = _round((pt[0] + dx * step, pt[1] + dy * step))
            new = cost + math.dist(nxt, pt) + (step if d >= 0 and turn != d else 0)
            if (
                nxt in path
                or new > max(6 * tree.size[0], step * 40)
                or new >= best.get((nxt, turn), math.inf) - 1e-6
            ):
                continue
            if tree.clear(trace(Seg(tree.name, layer, *pt, *nxt, tree.width))):
                best[nxt, turn] = new
                heapq.heappush(queue, (new, turn, path + (nxt,)))
    return candidates


def _clusters(board, pins, names, size):
    # Group surface pins of the same package which have to change layers.
    # Connected components of nearby pins keep independent escapes separable.
    groups = {}
    for n in names:
        p = _start(board, pins[n])
        _, gap, layers = rules(board, n)
        if len(layers) < 2 or p.through or not any(p.on(k) for k in layers):
            continue
        if any(all(q.on(k) for q in pins[n]) for k in layers):
            continue
        groups.setdefault(p.comp, {})[n] = (p, gap)
    for entries in groups.values():
        if len(entries) < 2:
            continue
        pending = set(entries)
        while pending:
            cluster = [min(pending)]
            pending.remove(cluster[0])
            for n in cluster:
                p, gap = entries[n]
                for m in sorted(pending):
                    other, g = entries[m]
                    if math.dist(_xy(p), _xy(other)) <= 2 * (size[0] + max(gap, g)):
                        pending.remove(m)
                        cluster.append(m)
            yield sorted(cluster)


def _assign(candidates, gaps, stats, limit):
    """Forward checking prunes incompatible launch domains before trunk routing."""
    cache = {}
    shapes = {n: [(hole(v), *map(trace, ss)) for _, ss, v in values] for n, values in candidates.items()}

    def compatible(a, b):
        key = tuple(sorted((a, b)))
        if key not in cache:
            if len(cache) >= limit:
                raise ValueError("Escape assignment budget exhausted")
            n, i = a
            m, j = b
            gap = max(gaps[n], gaps[m])
            cache[key] = all(
                x.layer != y.layer and "*" not in (x.layer, y.layer) or separation(x, y) + 1e-7 >= gap
                for x in shapes[n][i]
                for y in shapes[m][j]
            )
            stats["comparisons"] += 1
        return cache[key]

    def choose(options, chosen):
        if not options:
            yield chosen
            return
        n = min(options, key=lambda k: (len(options[k]), k))
        for i in options[n]:
            if stats["nodes"] >= limit:
                raise ValueError("Escape assignment budget exhausted")
            stats["nodes"] += 1
            reduced = {}
            for m, values in options.items():
                if m == n:
                    continue
                reduced[m] = [j for j in values if compatible((n, i), (m, j))]
                if not reduced[m]:
                    break
            else:
                yield from choose(reduced, {**chosen, n: i})

    yield from choose({n: range(len(values)) for n, values in candidates.items()}, {})


def _add(index, lines, vias):
    for s in lines:
        index.add(trace(s))
    for v in vias:
        index.add(hole(v))


def reserve_bias_paths(board, anchors, signals, rails, budget, records):
    """Keep a same-face signal corridor when a rail also lands on the bias resistor."""
    pins = replace(board, comps=anchors).nets()
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    areas = list(board.source.get("keepouts", ()))
    for name in sorted(signals):
        endpoints = pins[name]
        if len(endpoints) != 2 or endpoints[0].layers != endpoints[1].layers or endpoints[0].through:
            continue
        parts = [board.comps[p.comp] for p in endpoints]
        if not any(c.is_ic for c in parts) or not any(
            c.is_two_pin and any(p.net in rails for p in c.pads) for c in parts
        ):
            continue
        tree = SignalTree(board, name, index, None, 0, _record(name), min(budget, 2500))
        try:
            lines, _ = tree.route(endpoints)
        except ValueError:
            continue
        records.append(
            dict(net=name, checks=tree.log["checks"], length_mm=sum(s.length for s in lines) * 0.0254)
        )
        for s in lines:
            areas.append(
                dict(owner=name, layer=s.layer, points=_ends(s), radius=s.w / 2, kind="Track", exact=True)
            )
            index.add(trace(s))
    return replace(board, source=dict(board.source, keepouts=areas))


def reserve_exits(board, anchors, pairs, signals, size, budget, records):
    """Reserve feasible escapes beside a pair before its launch consumes the entire pin row.

    These are geometric obstacles only. The signal pass later solves all
    launches together, without relying on the illustrative drill positions.
    """
    if not size or not signals or not pairs or budget < 1600:
        return board
    pins = replace(board, comps=anchors).nets()
    reservations = []
    index = SpacingIndex(board, octagonal_tracks=True)
    for group in _clusters(board, pins, sorted(signals), size):
        if len(group) < 6:
            continue
        starts = {n: _start(board, pins[n]) for n in group}
        comp = board.comps[starts[group[0]].comp]
        for dp in pairs:
            row = [[p for p in pins[dp[leg]] if p.comp == comp.ref and not p.through] for leg in ("p", "n")]
            if any(len(r) != 1 for r in row):
                continue
            p, q = [r[0] for r in row]
            dx, dy = q.x - p.x, q.y - p.y
            pitch = math.hypot(dx, dy)
            if pitch < 1e-6 or pitch >= size[0] + dp["gap_mil"]:
                continue
            neighbours = [
                n
                for n, s in starts.items()
                if min(math.dist(_xy(s), _xy(t)) for t in (p, q)) <= 2.2 * pitch
                and abs((s.x - p.x) * dy - (s.y - p.y) * dx) <= 0.3 * pitch
            ]
            if len(neighbours) < 2:
                continue
            candidates = {}
            gaps = {}
            stats = dict(pair=dp["name"], nets=neighbours, nodes=0, comparisons=0, sites={})
            records.append(stats)
            for name in neighbours:
                tree = SignalTree(board, name, index, size, 1, _record(name), budget)
                s = starts[name]
                items = _escapes(tree, s, min(16000, budget // 3), tree.width / 2)
                # Prefer a short radial escape outside the projected pair corridor.
                guard = size[0] + 2 * tree.width

                def score(item):
                    pt, lines, _ = item
                    x, y = s.x - comp.x, s.y - comp.y
                    u, v = pt[0] - s.x, pt[1] - s.y
                    delta = min(abs((pt[0] - t.x) * dx + (pt[1] - t.y) * dy) for t in (p, q)) / pitch
                    lateral = abs(x * v - y * u) / max(1.0, math.hypot(x, y))
                    return (
                        20 * max(0, guard - delta)
                        + math.hypot(u, v)
                        + 0.4 * sum(a.length for a in lines)
                        + 2.5 * lateral
                    )

                candidates[name] = sorted(items, key=score)
                gaps[name] = max(
                    tree.gap, index.gaps.get(("Via", "Via"), 0), index.gaps.get(("Via", "Track"), 0)
                )
            try:
                chosen = next(_assign(candidates, gaps, stats, budget), None)
            except ValueError as exc:
                stats["reason"] = str(exc)
                continue
            for name, i in (chosen or {}).items():
                pt, lines, via = candidates[name][i]
                stats["sites"][name] = pt
                for shape in [hole(via), *map(trace, lines)]:
                    index.add(replace(shape, net=""))
                    reservations.append(
                        dict(
                            owner=name,
                            layer=shape.layer,
                            points=shape.points,
                            radius=shape.radius,
                            kind=shape.kind,
                            exact=True,
                        )
                    )
    if not reservations:
        return board
    areas = [*board.source.get("keepouts", ()), *reservations]
    return replace(board, source=dict(board.source, keepouts=areas))


def _reserve(board, pins, order, size, via_limit, logs, budget, records, alternatives=()):
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    result = {}
    if not size or not via_limit or budget < 1600:
        return result
    for group in _clusters(board, pins, order, size):
        if len(group) > 12:
            continue
        # A larger step distributes the bounded candidate list over more
        # staggered rows. Fall back to the minimum legal land only if needed.
        scale = 0.7 if len(group) >= 6 else 0.5
        choices = [(size, scale)]
        choices.extend((alt, scale) for alt in alternatives if alt[0] < size[0])
        if scale != 0.5:
            choices.append((size, 0.5))
        if index.plane_guard and 1 < len(group) < 6:
            # A small phase shift can reach a narrow legal via row missed
            # by the half-width lattice. Re-solve the entire cluster before
            # falling back to independent trees, within each signal's cap.
            choices.extend((size, factor) for factor in (0.55, 0.65))
        assignment = None
        for diameter, factor in choices:
            stats = dict(
                nets=group, domains={}, nodes=0, comparisons=0, sites={}, via_size=diameter, step_scale=factor
            )
            records.append(stats)
            candidates = {}
            gaps = {}
            for n in group:
                tree = SignalTree(board, n, index, diameter, via_limit, logs[n], budget)
                gaps[n] = max(tree.gap, index.gaps.get(("Via", "Via"), 0), index.gaps.get(("Via", "Track"), 0))
                pad = _start(board, pins[n])
                limit = min(logs[n]["checks"] + min(16000, budget // 3), budget // 2)
                sites = _escapes(tree, pad, limit, round(tree.width * factor, 5))
                stats["domains"][n] = len(sites)
                candidates[n] = sites
            try:
                assignment = next(_assign(candidates, gaps, stats, budget), None)
            except ValueError as exc:
                stats["reason"] = str(exc)
            if assignment:
                break
        if not assignment:
            continue
        for n, i in assignment.items():
            result[n] = pt, lines, v = candidates[n][i]
            _add(index, lines, [v])
            stats["sites"][n] = pt
    return result


def _record(n):
    return dict(name=n, checks=0, expanded=0, obstacles=Counter(), routing_obstacles=Counter())


def _paths(board, trial, name, z, growth):
    rows = []
    old_graphs, new_graphs = {}, {}
    for pins in combinations(board.nets()[name], 2):
        curr = _path(trial, pins, z, branched=True, _graphs=new_graphs)
        try:
            old = _path(board, pins, z, branched=True, _graphs=old_graphs)
        except ValueError as exc:
            if not str(exc).startswith(("Disconnected endpoints", "Missing or unsupported signal path")):
                raise
        else:
            curr["before_mm"] = old["mm"]
            if (
                curr["mm"] > old["mm"] + min(1.0, old["mm"] * growth) + 1e-8
                or curr["barrel_mm"] > old["barrel_mm"] + 1e-8
            ):
                raise ValueError("Connected signal branch regression")
        rows.append(curr)
    return rows


def _optimize(board, original, pads, row, z, growth, budget, verify, size, via_limit, launch):
    """Retry alternate roots after all nets are present. Keep other copper frozen."""
    n = row["net"]
    layers = rules(board, n)[2]
    if len(pads) < 3:
        return board, row
    fixed = replace(
        board, segs=[s for s in board.segs if s.net != n], vias=[v for v in board.vias if v.net != n]
    )
    index = SpacingIndex(fixed, octagonal_tracks=True, octagonal_vias=True)
    log = _record(n)
    record = dict(initial_vias=row["vias"], initial_mm=row["length_mm"], checks=0)
    row["tree_retry"] = record
    choices = []
    if any(all(p.on(k) for p in pads) for k in layers):
        choices = sorted(permutations(pads, 2), key=lambda ps: -_distance(*map(_xy, ps)))[:6]
    if row["vias"] >= 2:
        choices.append(None)  # Re-evaluate the trunk including the layer-to-layer barrel distance.
    for pair in choices:
        if log["checks"] >= budget:
            break
        allowance = 900 if pair else 14000
        tree = SignalTree(
            fixed, n, index, size, 0 if pair else via_limit, log, min(budget, log["checks"] + allowance), z
        )
        try:
            lines, vias = tree.route(pads, launch if not pair else None, first=pair)
            verify(replace(fixed, segs=lines, vias=vias), {n}, branched=True)
            trial = replace(fixed, segs=fixed.segs + lines, vias=fixed.vias + vias)
            paths = _paths(original, trial, n, z, growth)
        except ValueError:
            continue
        length = sum(s.length for s in lines) * 0.0254
        if len(vias) > row["vias"] or length > row["length_mm"] + 1e-7:
            continue
        if any(p["mm"] > q["mm"] + min(1.0, growth * q["mm"]) + 1e-7 for p, q in zip(paths, row["paths"])):
            continue
        if (
            len(vias) == row["vias"]
            and sum(p["mm"] for p in paths) >= sum(p["mm"] for p in row["paths"]) - 1e-7
        ):
            continue
        board = trial
        row = dict(row, paths=paths, lines=len(lines), vias=len(vias), length_mm=length)
    record["checks"] = log["checks"]
    return board, row


def _tangent_launches(tree, pads):
    """Sample the first legal ring around fixed drills, off the terminal A* grids."""
    d, drill = tree.size
    gap = max(tree.gap, tree.index.gaps.get(("Via", "Via"), 0))
    hole_gap = tree.board.source.get("hole_gap_mil", 0)
    reach = 6 * d
    starts = [p for p in pads if not p.through and len(p.layers) == 1]
    sites = set()
    for via in tree.board.vias:
        edge = gap
        if tree.index.plane_guard:
            probe = hole(Via(tree.name, via.x, via.y, d, drill))
            edge = tree.index.required(probe, hole(via), gap)
        radius = max((via.d + d) / 2 + edge, (via.drill + drill) / 2 + hole_gap)
        if not any(math.dist(_xy(p), _xy(via)) <= reach + radius + 1 for p in starts):
            continue
        # Project from both axes, rounding away from the obstacle.
        for x, y, vertical in ((via.x, via.y, False), (via.y, via.x, True)):
            for i in range(math.ceil(x - radius), math.floor(x + radius) + 1):
                dy = math.sqrt(max(0, radius**2 - (i - x) ** 2))
                for j in (math.floor(y - dy), math.ceil(y + dy)):
                    sites.add((j, i) if vertical else (i, j))
    options = []
    limit = min(tree.budget, tree.log["checks"] + 6000)
    for p in sorted(starts, key=lambda p: p.key):
        choices = []
        face = next(iter(p.layers))
        for dist, pt in sorted((math.dist(_xy(p), pt), pt) for pt in sites if math.dist(_xy(p), pt) <= reach):
            if tree.log["checks"] + 6 >= limit or len(choices) >= 8:
                break
            if not tree.via(pt, ()):
                continue
            for path in (dogleg(_xy(p), pt), dogleg(pt, _xy(p))[::-1]):
                lines = _lines(tree.name, face, tree.width, path)
                if lines and all(tree.clear(trace(s)) for s in lines):
                    choices.append((pt, lines, Via(tree.name, *pt, *tree.size)))
                    break
        if choices:
            options.append((len(choices), p.key, p, choices))
    for _, _, p, choices in sorted(options, key=lambda row: row[:2]):
        dest = min((q for q in pads if q != p), key=lambda q: (_distance(_xy(q), _xy(p)), q.key))
        for launch in choices:
            yield (p, dest), launch


def _pocket_launches(tree, pads):
    """Escape the most constrained terminal first. Try the longest span as trunk."""
    from .track_pockets import sites

    groups = []
    for p in sorted(pads, key=lambda p: p.key):
        if p.through or len(p.layers) != 1 or not p.layers.intersection(tree.layers):
            continue
        layer = next(iter(p.layers))
        choices = []
        for pt, hits in sites(tree, _xy(p)):
            if tree.log["checks"] + 6 >= tree.budget:
                break
            if not tree.via(pt, ()):
                continue
            for path in (dogleg(_xy(p), pt), dogleg(pt, _xy(p))[::-1]):
                lines = _lines(tree.name, layer, tree.width, path)
                if lines and all(tree.clear(trace(s)) for s in lines):
                    choices.append(((pt, lines, Via(tree.name, *pt, *tree.size)), hits))
                    break
        if choices:
            groups.append((len(choices), p.key, p, choices))
    for _, _, p, choices in sorted(groups, key=lambda group: group[:2]):
        neighbours = sorted((q for q in pads if q != p), key=lambda q: (-_distance(_xy(p), _xy(q)), q.key))
        for launch, hits in choices[:2]:
            for dest in neighbours[:2]:
                yield (p, dest), launch, hits


def _branch_retry(tree, pads, validate=None):
    retry = SignalTree(tree.board, tree.name, tree.index, tree.size, tree.via_limit, tree.log, tree.budget)

    def options():
        if tree.board.source.get("track_pockets", True):
            yield from _pocket_launches(retry, pads)
        for first, launch in _tangent_launches(retry, pads):
            yield first, launch, None

    for first, launch, hits in options():
        if tree.log["checks"] >= tree.budget:
            break
        candidate = SignalTree(
            tree.board,
            tree.name,
            tree.index,
            tree.size,
            tree.via_limit,
            tree.log,
            min(tree.budget, tree.log["checks"] + 14000),
        )
        try:
            result = candidate.route(pads, launch, first)
            if validate:
                validate(*result)
        except ValueError as exc:
            tree.log.setdefault("branch_rejections", Counter())[str(exc)] += 1
            continue
        if hits:
            tree.log["track_pocket"] = dict(
                pin=first[0].key, destination=first[1].key, site=launch[0], size=tree.size, constraints=hits
            )
        else:
            tree.log["tangent_launch"] = dict(pin=first[0].key, site=launch[0])
        return result
    # An apparent connection can fail the same-net copper check. Explore
    # different trunks now, while the checked prefix and budget still exist.
    if validate and (tree.log.get("initial_invalid") or tree.index.plane_guard):
        for first in islice(permutations(sorted(pads, key=lambda p: p.key), 2), 6):
            if tree.log["checks"] >= tree.budget:
                break
            candidate = SignalTree(
                tree.board,
                tree.name,
                tree.index,
                tree.size,
                tree.via_limit,
                tree.log,
                min(tree.budget, tree.log["checks"] + 14000),
            )
            try:
                result = candidate.route(pads, first=first)
                validate(*result)
            except ValueError as exc:
                tree.log.setdefault("branch_rejections", Counter())[str(exc)] += 1
                continue
            tree.log["alternate_trunk"] = [p.key for p in first]
            return result
    raise ValueError("No legal signal branch")


def _selective(order, completed, obstacles, *, path_retry=False):
    """Rebuild prefix snapshots while evicting just the ordinary trees hit by A*."""
    before = order[: len(completed)]
    victims = [n for n in before if obstacles.get(n)]
    if not victims:
        return
    first = before.index(victims[0])
    if len(before) - first == len(victims) and not (path_retry and len(victims) >= 2):
        return
    removed = set(victims)
    # A signal tree may own a coupled change to the ground stitching.
    # Its rollback must restore the original prefix as a whole.
    if any(row["net"] in removed and "stitch_exchange" in row for _, row in completed):
        return
    return _cut(order, completed, victims, first)


def _cut(order, completed, victims, first):
    removed = set(victims)
    preserved = completed[:first]
    for board, row in completed[first:]:
        if row["net"] in removed:
            continue
        stripped = replace(
            board,
            segs=[s for s in board.segs if s.net not in removed],
            vias=[v for v in board.vias if v.net not in removed],
        )
        preserved.append((stripped, row))
    kept = [row["net"] for _, row in preserved]
    failed, *pending = order[len(completed) :]
    return kept + [failed] + victims + pending, preserved, victims, kept[first:]


def _refine(order, completed, log, lines, vias, gap):
    """Put back trees the speculative route never actually crosses, including their vias."""
    candidates = log["rollback"]
    names = set(candidates)
    parent = completed[-1][0]
    old = replace(
        parent,
        comps={},
        segs=[s for s in parent.segs if s.net in names],
        vias=[v for v in parent.vias if v.net in names],
    )
    obstacles = SpacingIndex(old, octagonal_tracks=True, octagonal_vias=True)
    shapes = [*map(trace, lines), *map(hole, vias)]
    blocked = {o.net for shape in shapes for o in obstacles.blockers(shape, gap) if o.net in names}
    drill_gap = parent.source.get("hole_gap_mil", 0.0)
    for v in vias:
        for other in old.vias:
            if math.hypot(v.x - other.x, v.y - other.y) < drill_gap + (v.drill + other.drill) / 2 - 1e-7:
                blocked.add(other.net)
    if not blocked or blocked == names:
        return
    victims = [n for n in candidates if n in blocked]
    candidate = _cut(order, completed, victims, order.index(candidates[0]))
    proof = dict(
        candidates=candidates,
        old_lines=list(map(asdict, old.segs)),
        old_vias=list(map(asdict, old.vias)),
        lines=list(map(asdict, lines)),
        vias=list(map(asdict, vias)),
    )
    return candidate, proof


def _index(board, reservations, pending):
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    for name in pending:
        if name in reservations:
            _, lines, via = reservations[name]
            _add(index, lines, [via])
    return index


def complete(
    board,
    original,
    names,
    z,
    anchors,
    *,
    size,
    via_limit,
    budget,
    retries,
    growth,
    report,
    verify,
    alternatives=(),
    exchange=None,
    selective=True,
    path_retry=True,
):
    """Roll back only affected suffixes. Abandon all copper if any tree fails."""
    pins = replace(board, comps=anchors).nets()
    order = sorted(names, key=lambda n: _sort_key(board, pins, n))
    logs = {n: _record(n) for n in order}
    # Prefer the longest already connected terminal span when rebuilding a
    # partial tree. Its old path still has to pass the growth and barrel checks.
    existing = {}
    partial = {s.net for s in original.segs if s.net in names and len(pins[s.net]) > 2}
    if partial:
        graph = CopperGraph(original)
        for n in partial:
            pairs = [
                pair
                for island in graph.islands(n)
                for pair in combinations([p for p in pins[n] if "pad:" + p.key in island], 2)
            ]
            if pairs:
                existing[n] = max(pairs, key=lambda ps: (_distance(*map(_xy, ps)), ps[0].key, ps[1].key))
    reservations = _reserve(
        board,
        pins,
        [n for n in order if n not in existing],
        size,
        via_limit,
        logs,
        budget,
        report["escapes"],
        alternatives,
    )
    completed = []
    seen = set()
    fallback = None
    speculative = None
    for attempt in range(retries + 1):
        if exchange:
            exchange.rollback(sum("stitch_exchange" in row for _, row in completed))
        seen.add((tuple(order), tuple(sorted(reservations))))
        trial = completed[-1][0] if completed else board
        index = _index(trial, reservations, order[len(completed) :])
        while len(completed) < len(order):
            n = order[len(completed)]
            log = logs.pop(n, None) or _record(n)
            log["round"] = attempt
            log["reserved"] = n in reservations
            report["signal_searches"].append(log)
            tree = SignalTree(trial, n, index, size, via_limit, log, budget)
            recovery = None

            def validate_branch(lines, vias):
                verify(replace(trial, segs=lines, vias=vias), {n}, branched=True)

            try:
                try:
                    lines, vias = tree.route(pins[n], reservations.get(n), existing.get(n))
                    if len(pins[n]) >= 3 and n not in reservations and n not in existing and tree.via_limit:
                        try:
                            validate_branch(lines, vias)
                        except ValueError as exc:
                            log["initial_invalid"] = str(exc)
                            raise
                except ValueError as initial:
                    if n in existing or not tree.via_limit:
                        raise
                    try:
                        if n in reservations or len(pins[n]) < 3 or log["checks"] >= budget:
                            raise initial
                        lines, vias = _branch_retry(tree, pins[n], validate_branch)
                    except ValueError as failed:
                        if not exchange:
                            raise
                        ahead = [reservations[m] for m in order[len(completed) + 1 :] if m in reservations]
                        recovery = exchange.recover(trial, tree, pins[n], ahead, reservations.get(n))
                        if not recovery:
                            raise
                        trial, tree = recovery
                        lines, vias = tree.lines, tree.vias
                        log["stitch_exchange"] = dict(exchange.event, reason=str(failed))
                        index = _index(trial, reservations, order[len(completed) + 1 :])
                if speculative and not recovery:
                    parent_order, parent, failed_log = speculative
                    refined = _refine(parent_order, parent, failed_log, lines, vias, tree.gap)
                    if refined:
                        (candidate, preserved, victims, kept), proof = refined
                        key = tuple(candidate), tuple(sorted(reservations))
                        if key not in seen:
                            seen.add(key)
                            order, completed = candidate, preserved
                            trial = completed[-1][0]
                            index = _index(trial, reservations, order[len(completed) + 1 :])
                            failed_log.update(rollback=victims, retained=kept, path_cut=proof)
                speculative = None
                routed = replace(trial, segs=trial.segs + lines, vias=trial.vias + vias)
                verify(replace(routed, segs=lines, vias=vias), {n}, branched=True)
                paths = _paths(original, routed, n, z, growth)
            except ValueError as exc:
                log["reason"] = str(exc)
                break
            _add(index, lines, vias)
            trial = routed
            completed.append(
                (
                    trial,
                    dict(
                        net=n,
                        **({"stitch_exchange": log["stitch_exchange"]} if recovery else {}),
                        paths=paths,
                        lines=len(lines),
                        vias=len(vias),
                        width_mil=tree.width,
                        length_mm=sum(s.length for s in lines) * 0.0254,
                    ),
                )
            )
        else:
            results = []
            for _, row in completed:
                name = row["net"]
                trial, row = _optimize(
                    trial,
                    original,
                    pins[name],
                    row,
                    z,
                    growth,
                    budget,
                    verify,
                    size,
                    via_limit,
                    reservations.get(name),
                )
                results.append(row)
            from .tree_exchange import improve

            trial, results = improve(
                trial,
                original,
                results,
                pins,
                reservations,
                z,
                size,
                via_limit,
                budget,
                growth,
                verify,
                report.setdefault("tree_exchanges", []),
            )
            # Recheck merged runs and split contacts against all committed
            # copper, independently of launch reservations and the A* cache.
            check = SpacingIndex(trial, octagonal_tracks=True, octagonal_vias=True)
            gaps = {n: rules(trial, n)[1] for n in names}
            shapes = [trace(s) for s in trial.segs if s.net in names] + [
                hole(v) for v in trial.vias if v.net in names
            ]
            for shape in shapes:
                if not inside(trial, shape) or check.blocker(shape, gaps[shape.net]):
                    raise ValueError("Final signal clearance on " + shape.net)
            return trial, results
        speculative = None
        if attempt == retries:
            break
        if fallback is not None:
            restored = fallback[1]
            log["rollback"] = [row["net"] for _, row in completed[len(restored) :]]
            order, completed = fallback
            fallback = None
            log["restore_prefix"] = True
            continue
        before = order[: len(completed)]
        # Try the unsuccessful net before the runs that blocked it. If that is
        # exhausted, release a speculative reservation and retry from scratch.
        obstacles = log["routing_obstacles"]
        positions = [i for i, k in enumerate(before) if obstacles[k]]
        if selective and positions and attempt + 1 < retries:
            partial = _selective(order, completed, obstacles, path_retry=path_retry)
            if partial:
                candidate, preserved, victims, kept = partial
                first = min(positions)
                previous = before[:first] + [n] + before[first:] + order[len(completed) + 1 :]
                if all(
                    (tuple(names_), tuple(sorted(reservations))) not in seen for names_ in (candidate, previous)
                ):
                    # For a contiguous suffix the speculative order already is
                    # the normal retry. Do not repeat it if refinement fails.
                    if kept:
                        fallback = previous, completed[:first]
                        log["retained"] = kept
                    log["rollback"] = victims
                    if path_retry and len(victims) > 1:
                        speculative = order, completed, log
                    order, completed = candidate, preserved
                    continue
        options = []
        if positions:
            options.append((min(positions), reservations))
        if n in reservations:
            options.append((len(completed), {k: v for k, v in reservations.items() if k != n}))
        if before:
            options.append((0, reservations))
        if reservations:
            options.append((0, {}))
        for i, new_reservations in options:
            candidate = before[:i] + [n] + before[i:] + order[len(completed) + 1 :]
            if (tuple(candidate), tuple(sorted(new_reservations))) not in seen:
                log["rollback"] = before[i:]
                order, reservations, completed = candidate, new_reservations, completed[:i]
                break
        else:
            break
    if exchange:
        exchange.rollback()
    raise ValueError("Failed to connect ordinary signal " + n)
