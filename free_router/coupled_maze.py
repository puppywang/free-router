"""Heading-aware paired maze on a common lattice. All public dimensions in mil.

A state lies half a grid step before the next lattice vertex. Each successor
adds both offset traces through one miter, or two simultaneous through vias.
Landing pads are never snapped to the lattice.
"""

from __future__ import annotations

import heapq
import math
from collections import Counter
from dataclasses import dataclass
from itertools import count, product

from .io_easyeda import _dsn_layer
from .model import Seg, Via
from .paired_channel import Route
from .refine import pair_nets
from .spacing import SpacingIndex, separation, trace
from .surface_channel import surface_frame
from .via_relief import hole, inside

DIRS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
T = tuple((x / math.hypot(x, y), y / math.hypot(x, y)) for x, y in DIRS)
N = tuple((-y, x) for x, y in T)


def _add(a, b, k=1.0):
    return a[0] + k * b[0], a[1] + k * b[1]


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _round(a):
    return tuple(round(x, 5) for x in a)


def _lines(name, layer, width, points):
    vertex = []
    for p in map(_round, points):
        if vertex and p == vertex[-1]:
            continue
        if len(vertex) > 1:
            a, b = vertex[-2:]
            u, v = _add(b, a, -1), _add(p, b, -1)
            if _dot(u, v) > 0 and abs(u[0] * v[1] - v[0] * u[1]) <= 2e-5 * max(math.hypot(*u), math.hypot(*v)):
                vertex.pop()
        vertex.append(p)
    return [Seg(name, layer, *a, *b, width) for a, b in zip(vertex, vertex[1:])]


def _compress(route):
    # Runs arrive in search order, grouped by step. Keep vertices at every via.
    lines = []
    for name in sorted({s.net for s in route.segs}):
        layer = width = None
        points = []
        for s in route.segs:
            if s.net != name:
                continue
            if not points or layer != s.layer or width != s.w or points[-1] != (s.x1, s.y1):
                if points:
                    lines.extend(_lines(name, layer, width, points))
                layer, width, points = s.layer, s.w, [(s.x1, s.y1)]
            points.append((s.x2, s.y2))
        if points:
            lines.extend(_lines(name, layer, width, points))
    return Route(lines, route.vias)


def terminals(board, dp):
    ns = board.nets()
    legs = [ns.get(n, ()) for n in pair_nets(dp)]
    if any(len(row) != 2 or row[0].comp == row[1].comp for row in legs):
        raise ValueError("Expected two pads on distinct components per leg")
    common = {p.comp for p in legs[0]} & {p.comp for p in legs[1]}
    if not common:
        raise ValueError("No shared endpoint")
    src = min(common, key=lambda ref: (any(p.through for p in board.comps[ref].pads), ref))
    return tuple(zip(*(sorted(row, key=lambda p: p.comp != src) for row in legs)))


def allowed_layers(board, dp):
    spec = board.source.get("spec", {})
    rules = spec.get("net_rules", {})
    options = set(board.layers) - {l for layers in board.planes.values() for l in layers}
    for n in pair_nets(dp):
        declared = rules.get(n, {}).get("layers", ["Top", "Bottom"])
        options.intersection_update(_dsn_layer(k) for k in declared)
    return [l for l in board.layers if l in options]


def far_side_entry(board, dp):
    """Check whether preserving launch polarity requires wrapping a plated row."""
    source, target = terminals(board, dp)
    if any(p.through for p in source) or not all(p.through for p in target):
        return False
    if source[0].comp != source[1].comp or target[0].comp != target[1].comp:
        return False
    part = board.comps[source[0].comp]
    start, end = [((a.x + b.x) / 2, (a.y + b.y) / 2) for a, b in (source, target)]
    outward = _add(start, (part.x, part.y), -1)

    def tangent(row):
        p, n = row
        return p.y - n.y, n.x - p.x

    return _dot(outward, tangent(source)) * _dot(_add(end, start, -1), tangent(target)) < 0


def diagonal_entry(board, dp):
    """Find a wide row of series pads approached along the row from one side."""
    try:
        f = surface_frame(board, dp)
    except ValueError:
        return None
    pitch = dp["width_mil"] + dp["gap_mil"]
    (x, y), (u, v) = f.start
    if (
        u > x
        and y > v
        and abs((u - x) - (y - v)) < 0.25
        and min(x, -y) > 8 * pitch
        and f.end[1][0] - f.end[0][0] >= 4 * pitch
    ):
        return f
    return None


@dataclass(frozen=True)
class State:
    x: int
    y: int
    direction: int
    side: int
    layer: str

    def advance(self, d, steps=1, layer=None):
        dx, dy = DIRS[d]
        return State(self.x + steps * dx, self.y + steps * dy, d, self.side, layer or self.layer)


class PairMaze:
    def __init__(
        self,
        board,
        dp,
        *,
        budget=40000,
        soft=(),
        movable=(),
        max_blockers=3,
        step=None,
        via_limit=2,
        via_size=None,
        compact_vias=False,
        escape_directions=None,
    ):
        self.board = board
        self.dp = dp
        self.nets = pair_nets(dp)
        self.start, self.end = terminals(board, dp)
        self.escape_directions = escape_directions or {}
        self.origin = tuple(
            (getattr(self.start[0], axis) + getattr(self.start[1], axis)) / 2 for axis in ("x", "y")
        )
        # Reserve import headroom for compact and reference-guarded routes.
        # Standard searches keep the exact design-rule matrix.
        margin = 0.25 if compact_vias or board.source.get("pair_reference_gap") else 0.0
        self.index = SpacingIndex(board, self.nets, via_track_margin=margin)
        self.layers = allowed_layers(board, dp)
        self.width = dp["width_mil"]
        self.gap = max(
            dp["gap_mil"],
            *(board.rules.clearance_of(n) for n in self.nets),
            self.index.gaps.get(("Track", "Track"), 0),
        )
        self.pitch = self.width + self.gap + 0.1
        self.step = step or round(0.66 * self.pitch, 3)
        if self.step < 0.5 * self.pitch:
            raise ValueError("Grid spacing too small for pair miters")
        self.limit = budget
        self.states = 0
        self.stats = Counter()
        self.obstacles = Counter()
        self.routing_obstacles = Counter()
        self.soft = set(soft) - set(self.nets)
        self.stitches = {(board.vias[i].net, (board.vias[i].x, board.vias[i].y)): i for i in movable}
        self.max_blockers = max_blockers
        sizes = {(v.d, v.drill) for v in board.vias}
        self.via = via_size or (next(iter(sizes)) if len(sizes) == 1 else None)
        self.via_limit = via_limit if self.via and len(self.layers) > 1 else 0
        self.compact_vias = compact_vias
        self._cache = {}

    def _check(self, route, *, internal=False):
        if self.states >= self.limit:
            return None
        self.states += 1
        soft = set()
        shapes = []
        for s in [trace(seg) for seg in route.segs] + [hole(v) for v in route.vias]:
            if not inside(self.board, s):
                self.stats["edge"] += 1
                return None
            for other in self.index.blockers(s):
                self.obstacles[other.owner] += 1
                if other.kind in ("Track", "Via"):
                    self.routing_obstacles[other.net] += 1
                if other.kind == "Via" and (other.net, other.points[0]) in self.stitches:
                    soft.add(self.stitches[other.net, other.points[0]])
                    continue
                if other.net not in self.soft or other.kind != "Track":
                    return None
                soft.add(other.net)
            if internal:
                for o in shapes:
                    if s.net == o.net or (s.layer != o.layer and "*" not in (s.layer, o.layer)):
                        continue
                    gap = max(self.gap, self.index.gaps.get((s.kind, o.kind), 0))
                    if self.index.plane_guard:
                        gap = self.index.required(s, o, gap)
                    if separation(s, o) + 1e-7 < gap:
                        return None
                shapes.append(s)
        return frozenset(soft) if len(soft) <= self.max_blockers else None

    def _center(self, state):
        return (
            self.origin[0] + (state.x - 0.5 * DIRS[state.direction][0]) * self.step,
            self.origin[1] + (state.y - 0.5 * DIRS[state.direction][1]) * self.step,
        )

    def _lane(self, state, i):
        return (1 - 2 * i) * state.side * self.pitch / 2

    def _tip(self, state, i):
        return _add(self._center(state), N[state.direction], self._lane(state, i))

    def _access(self, pads, finish):
        # The pad-row normal gives the escape direction. Shift transversely
        # on a 45-degree leg before joining the two common-pitch rails.
        a, b = [(p.x, p.y) for p in pads]
        diff = _add(a, b, -1)
        mid = _add(a, diff, -0.5)
        axis = max(range(8), key=lambda d: _dot(N[d], diff))
        for d in (axis, (axis + 4) % 8):
            side = 1 if _dot(N[d], diff) > 0 else -1
            outward = T[(d + 4) % 8] if finish else T[d]
            if any(
                pad.key in self.escape_directions and self.escape_directions[pad.key] != outward for pad in pads
            ):
                continue
            for layer in self.layers:
                if not all(p.on(layer) for p in pads):
                    continue
                for x, y in self._ports(mid, outward, math.hypot(*diff), d):
                    if self.states >= self.limit:
                        return
                    state = State(x, y, d, side, layer)
                    lines = []
                    for i, pad in enumerate((a, b)):
                        tip = self._tip(state, i)
                        delta = _add(tip, pad, -1)
                        across = abs(_dot(delta, N[d]))
                        available = _dot(delta, outward) - across
                        if available < self.step * 0.45:
                            break
                        # Leave a straight run at the rail. Avoid premature
                        # convergence inside long, narrow IC pads.
                        lead = min(max(0.0, available - self.step * 0.55), max(pads[i].w, pads[i].h) * 0.45)
                        elbow = _add(pad, outward, lead)
                        shoulder = _add(tip, outward, lead - available)
                        path = [pad, elbow, shoulder, tip]
                        lines.extend(_lines(self.nets[i], layer, self.width, path[::-1] if finish else path))
                    else:
                        route = Route(lines, [])
                        hits = self._check(route, internal=True)
                        if hits is not None:
                            yield state, route, hits

    def _ports(self, mid, outward, spread, d):
        step = self.step
        boundary = max(0.0, (spread - self.pitch) / 2)
        seen = set()
        for depth in (1.5, 2.5, 4, 6, 8, 10, 12):
            center = _add(mid, outward, boundary + depth * step)
            for shift in (0, -0.5, 0.5, -1, 1, -2, 2, -3, 3, -4, 4, -6, 6, -8, 8):
                at = _add(center, N[d], shift * step)
                point = tuple(round((v - o) / step + 0.5 * k) for v, k, o in zip(at, DIRS[d], self.origin))
                if point not in seen:
                    seen.add(point)
                    yield point

    def _diagonal(self, f):
        """Join rails outside a wide terminal row, using tangential pad exits.

        The inner pad launches on a diagonal. The other leg takes an extra
        parallel jog to clear its mate. All points are relative to the pads
        and the existing IC grid, including for rotated and mirrored rows.
        """
        if f.layer not in self.layers:
            return
        axis = tuple(a - b for a, b in zip(f.side, f.forward))
        direction = DIRS.index(axis)
        side = (1 if f.nets[0] == self.nets[0] else -1) * (1 if _dot(N[direction], f.side) < 0 else -1)
        origin_x, origin_y = f.local(*self.origin)
        pitch, step = self.pitch, self.step
        first = math.ceil((origin_y + 4.5 * pitch) / step)
        shift = round((f.end[1][0] + 1.7 * pitch - origin_x - origin_y) / step)
        for offset in (0, -1, 1, 2, 3, 4, 5, 6, 7):
            for row in range(first, first + 6):
                col = row + shift + offset
                x, y = (col * a - row * b for a, b in zip(f.side, f.forward))
                state = State(x, y, direction, side, f.layer)
                tips = [f.local(*self._tip(state, self.nets.index(n))) for n in f.nets]
                for lead, drop in product((1.5, 1.0, 0.0, 2.0), (3.7, 3.2, 4.0, 4.4, 2.6)):
                    if self.states >= self.limit:
                        return
                    paths = []
                    for i, ((u, v), (a, b), net) in enumerate(zip(f.end, tips, f.nets)):
                        room = a - u - (v - b)
                        run = room if i else lead * pitch
                        delta = 0 if i else drop * pitch
                        if run < 0 or run > room or v - b - delta < step / 2:
                            break
                        pts = [
                            (u, v),
                            (u + run, v),
                            (u + run + delta, v - delta),
                            (u + room + delta, v - delta),
                            (a, b),
                        ]
                        paths.extend(_lines(net, f.layer, self.width, [f.world(*p) for p in pts]))
                    else:
                        path = Route(paths, [])
                        hits = self._check(path, internal=True)
                        if hits is not None:
                            yield state, path, hits
                            break

    def _turn(self, state, d):
        nxt = state.advance(d)
        old = state.direction
        point = self.origin[0] + state.x * self.step, self.origin[1] + state.y * self.step
        offset = _add(N[old], N[d])
        lines = []
        for i, name in enumerate(self.nets):
            join = _add(point, offset, self._lane(state, i) / (1 + _dot(T[old], T[d])))
            lines.extend(_lines(name, state.layer, self.width, [self._tip(state, i), join, self._tip(nxt, i)]))
        return nxt, Route(lines, [])

    def _cross(self, state, layer):
        diameter, drill = self.via
        d = state.direction
        gap = max(self.gap, self.index.gaps.get(("Via", "Via"), 0), self.index.gaps.get(("Via", "Track"), 0))
        spread = max(diameter + gap + 0.5, self.pitch)
        # The fanouts must also clear the other via's annulus.
        half = (spread - self.pitch) / 2
        unit = self.step * math.hypot(*DIRS[d])
        # Shrink the straight leads, keeping the via pitch, annulus and
        # pair gap unchanged. The complete fanout still passes _check.
        lead = max(self.step / 2, 0.8 * diameter) if self.compact_vias else diameter + gap
        steps = math.ceil(2 * (half + lead) / unit)
        nxt = state.advance(d, steps, layer)
        lines = []
        vias = []
        for i, n in enumerate(self.nets):
            a, b = self._tip(state, i), self._tip(nxt, i)
            center = _add(self._center(state), T[d], steps * unit / 2)
            site = _add(center, N[d], (1 - 2 * i) * state.side * spread / 2)
            vias.append(Via(n, *_round(site), diameter, drill))
            dx = steps * unit / 2 - half - self.step / 2
            lines.extend(
                _lines(
                    n, state.layer, self.width, [a, _add(a, T[d], self.step / 2), _add(site, T[d], -dx), site]
                )
            )
            lines.extend(
                _lines(n, layer, self.width, [site, _add(site, T[d], dx), _add(b, T[d], -self.step / 2), b])
            )
        return nxt, Route(lines, vias)

    def _edges(self, state, can_cross):
        for d in (state.direction, (state.direction + 1) % 8, (state.direction - 1) % 8):
            yield self._cached(state, d, None)
        if can_cross:
            for layer in self.layers:
                if layer != state.layer:
                    yield self._cached(state, state.direction, layer)

    def _cached(self, state, d, layer):
        key = state, d, layer
        if key not in self._cache:
            if self.states >= self.limit:
                return None
            nxt, route = self._cross(state, layer) if layer else self._turn(state, d)
            hits = self._check(route, internal=bool(layer))
            self._cache[key] = None if hits is None else (nxt, route, hits)
        return self._cache[key]

    def _can_transition(self, state, targets):
        """An ordinary paired transition preserves lateral order."""
        return any(side == state.side for side, _ in targets)

    def search(self, *, reverse=False, weight=1.13, compensate=False, diagonal=None):
        """Weighted A* over heading, polarity, layer, transition count and displaced nets."""
        # Keep the lattice registered at the narrow pins in either direction.
        src, dst = (self.end, self.start) if reverse else (self.start, self.end)
        if diagonal is not None and not reverse:
            raise ValueError("Tangential launch requires a reverse search")
        starts = list(self._diagonal(diagonal)) if diagonal is not None else list(self._access(src, False))
        ends = {s: (r, h) for s, r, h in self._access(dst, True)}
        if compensate:
            # When a wide row must wrap round one end, the nearer leg
            # tends to take the inner bends. Spend its extra length on the
            # pad escape, before two launches can coalesce at a maze state.
            distance = [math.dist((p.x, p.y), (q.x, q.y)) for p, q in zip(src, dst)]
            sign = 1 if distance[0] < distance[1] else -1

            def bias(route):
                return sign * sum(s.length if s.net == self.nets[0] else -s.length for s in route.segs)

            preferred = [row for row in starts if bias(row[1]) >= self.pitch * 1.5]
            if preferred and abs(distance[0] - distance[1]) > self.pitch:
                starts = preferred
        self.stats.update(starts=len(starts), ends=len(ends))
        if not starts or not ends:
            return
        center = tuple(sum(getattr(p, k) for p in dst) / 2 for k in ("x", "y"))
        targets = {(s.side, s.layer) for s in ends}

        def estimate(s):
            dx, dy = sorted(abs(a - b) for a, b in zip(self._center(s), center))
            return dy + 0.41421356 * dx

        queue = []
        best = {}
        serial = count()
        crossing_cost = 3 * self.pitch

        def push(state, depth, hits, cost, prior, route):
            key = state, depth, hits
            if cost >= best.get(key, math.inf) - 1e-6 or len(hits) > self.max_blockers:
                return
            if (state.side, state.layer) not in targets:
                if depth >= self.via_limit or not self._can_transition(state, targets):
                    return
            best[key] = cost
            score = cost + estimate(state) * weight
            if (state.side, state.layer) not in targets:
                score += crossing_cost
            if state in ends:
                score -= self.step * 2
            heapq.heappush(queue, (score, next(serial), cost, key, (prior, route)))

        def penalty(hits):
            return self.pitch * sum(0.75 if isinstance(obj, int) else 5 for obj in hits)

        for s, r, h in starts:
            push(s, 0, h, sum(t.length for t in r.segs) / 2 + penalty(h), None, r)
        while queue and self.states < self.limit:
            _, _, cost, key, history = heapq.heappop(queue)
            if cost > best[key] + 1e-6:
                continue
            state, depth, hits = key
            self.stats["expanded"] += 1
            if state in ends:
                tail, extra = ends[state]
                if len(hits | extra) <= self.max_blockers:
                    parts = [tail]
                    link = history
                    while link:
                        link, part = link
                        parts.append(part)
                    path = Route(
                        [s for p in reversed(parts) for s in p.segs],
                        [v for p in reversed(parts) for v in p.vias],
                    )
                    self.stats["paths"] += 1
                    yield _compress(path), hits | extra
            for action in self._edges(state, depth < self.via_limit):
                if not action:
                    continue
                nxt, part, soft = action
                increase = math.dist(self._center(state), self._center(nxt))
                if state.direction != nxt.direction:
                    increase += self.step * 0.65
                if part.vias:
                    increase += crossing_cost
                push(
                    nxt,
                    depth + bool(part.vias),
                    hits | soft,
                    cost + increase + penalty(soft - hits),
                    history,
                    part,
                )
