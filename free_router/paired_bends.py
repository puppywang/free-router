"""Local paired 45-degree path generators in the frame of an approach to a via."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from itertools import pairwise, permutations

from .phase import _ends, _links, _next
from .refine import pair_nets
from .return_corner import _direction

BEND = math.sqrt(2) - 1
UP, LEFT, IN, OUT = (0, 1), (-1, 0), (-1, 1), (1, 1)
DOWN_LEFT = (-1, -1)


@dataclass(frozen=True)
class Run:
    ids: tuple
    points: tuple
    line: object

    def section(self, i, n):
        return Run(self.ids[i : i + n], self.points[i : i + n + 1], self.line)

    def rotate(self, x, y):
        return replace(self, points=tuple((a * x[0] + b * x[1], a * y[0] + b * y[1]) for a, b in self.points))

    @property
    def directions(self):
        return tuple(_direction(a, b) for a, b in pairwise(self.points))


def chains(board, nets):
    """Both orientations, independent of input order and stored endpoint directions."""
    links = _links(board)
    lands = {(v.net, (v.x, v.y)) for v in board.vias}
    for i, s in enumerate(board.segs):
        if s.net not in nets or s.arc >= 0 or s.scale != 1:
            continue
        for start, end in permutations(_ends(s)):
            if len(links[s.net, s.layer, start]) == 2 and (s.net, start) not in lands:
                continue
            ids, pts = [i], [start, end]
            while (s.net, pts[-1]) not in lands:
                edge = _next(links, s, ids[-1], pts[-1])
                if not edge:
                    break
                j, p = edge
                t = board.segs[j]
                if j in ids or p in pts or t.w != s.w or t.arc >= 0 or t.scale != 1:
                    break
                ids.append(j)
                pts.append(p)
            yield Run(tuple(ids), tuple(pts), s)


def _matches(runs, dp, pattern):
    for net in pair_nets(dp):
        for r in runs:
            if r.line.net != net or r.line.w != dp["width_mil"]:
                continue
            d = r.directions
            for i in range(len(d) - len(pattern) + 1):
                if d[i : i + len(pattern)] == pattern:
                    yield r.section(i, len(pattern))


def _pitch(dp, value):
    return abs(value - dp["width_mil"] - dp["gap_mil"]) <= 0.5


def approaches(runs, dp, at, mate):
    """A matched outward step can be folded into a later, larger inward step."""
    for r in runs:
        if len(r.ids) < 5 or r.points[-1] != at:
            continue
        y = r.directions[-1]
        if y is None or sum(map(abs, y)) != 1:
            continue
        for x in ((-y[1], y[0]), (y[1], -y[0])):
            local = [t.rotate(x, y) for t in runs]
            ends = {pt: (pt[0] * x[0] + pt[1] * x[1], pt[0] * y[0] + pt[1] * y[1]) for pt in (at, mate)}
            steps = [
                t
                for t in _matches(local, dp, (UP, OUT, UP, IN, UP))
                if t.points[-1] in ends.values()
                and t.points[0][0] > t.points[-1][0]
                and t.line.layer == r.line.layer
            ]
            for u, v in permutations(steps, 2):
                if u.points[-1] != ends[at] or v.points[-1] != ends[mate] or u.line.net == v.line.net:
                    continue
                if _pitch(dp, u.points[0][0] - v.points[0][0]) and _pitch(
                    dp, u.points[2][0] - v.points[2][0]
                ):
                    yield (x, y), local, (u, v)


def fold(arms, advance):
    for run in arms:
        start, *_, corner, end = run.points
        h = corner[1] - advance
        yield run, [start, (start[0], h - abs(start[0] - corner[0])), (corner[0], h), end]


def flanks(runs, dp, center, layer, reach):
    """Two adjacent tracks diverging at their fan-out."""
    for u in _matches(runs, dp, (UP, IN, UP)):
        x, y = u.points[0]
        if u.line.layer != layer or not (
            center[0] < x < center[0] + 2 * reach and y < center[1] < u.points[-1][1]
        ):
            continue
        for v in _matches(runs, dp, (UP, OUT, UP)):
            if (
                v.line.layer == layer
                and v.line.net != u.line.net
                and _pitch(dp, v.points[0][0] - x)
                and v.points[0][1] < center[1] < v.points[-1][1]
            ):
                yield u, v


def sidestep(arms, depth, entry, exit, tail):
    """Miter compensation keeps the two diagonals at the straight pitch."""
    offset = (arms[1].points[0][0] - arms[0].points[0][0]) * BEND
    for k, r in enumerate(arms):
        start, _, _, end = r.points
        x = start[0]
        a, b = entry - k * offset, exit + k * offset
        pts = [start, (x, a), (x + depth, a + depth), (x + depth, b - depth)]
        if k:
            pts.extend([(x, b), (x, tail), (end[0], tail + end[0] - x)])
        else:
            pts.append((end[0], b + x - end[0]))
        yield r, [*pts, end]


def _plateau(points, d, i):
    """Parse zero or more trapezoids and return the last horizontal segment."""
    heights = []
    while d[i + 1 : i + 5] == (DOWN_LEFT, LEFT, IN, LEFT):
        a, b, c, e = points[i + 1 : i + 5]
        if abs(a[1] - e[1]) > 1e-6:
            break
        heights.append((a[1] - b[1], b[0] - c[0]))
        i += 4
    return i, heights


def crossings(runs, dp, center, layer, reach):
    """Recognize a straight outer leg and a possibly tuned inner leg at a crossing."""
    for straight in _matches(runs, dp, (IN, LEFT, DOWN_LEFT)):
        s, a, b, _e = straight.points
        if straight.line.layer == layer or not (b[0] < center[0] < a[0] and 0 < center[1] - a[1] < 2 * reach):
            continue
        for r in runs:
            if (
                r.line.net not in pair_nets(dp)
                or r.line.net == straight.line.net
                or r.line.w != straight.line.w
                or r.line.layer != straight.line.layer
            ):
                continue
            d = r.directions
            for i in range(len(d) - 3):
                if d[i] != LEFT:
                    continue
                j, h1 = _plateau(r.points, d, i)
                if d[j + 1 : j + 3] != (IN, LEFT):
                    continue
                k, h2 = _plateau(r.points, d, j + 2)
                if d[k + 1 : k + 2] != (DOWN_LEFT,):
                    continue
                pts = r.points
                pitch = a[1] - pts[j + 2][1]
                if (
                    not _pitch(dp, pitch)
                    or abs(s[1] - pts[j + 1][1] - pitch) > 0.5
                    or abs(a[0] - pts[j + 2][0] - pitch * BEND) > 0.5
                    or abs(pts[k + 1][0] - b[0] - pitch * BEND) > 0.5
                ):
                    continue
                yield straight, r.section(i, k + 2 - i), j + 1 - i, h1 + h2


def allocations(waves, pitch):
    """Conserve sum of amplitudes, hence the total excess length, on fewer lobes."""
    if not waves:
        yield (), (), pitch
        return
    total = sum(h for h, _ in waves)
    flat = min(f for _, f in waves)
    for count in range(max(1, len(waves) - 1), len(waves) + 1):
        for n in range(count):
            m = count - n
            for first in (pitch, flat, total / count) if n else (0,):
                h = (total - first * n) / m
                if 0 < h < 2 * pitch:
                    yield (first,) * n, (h,) * m, flat


def _lobes(x, y, heights, flat):
    for h in heights:
        yield from [(x, y), (x - h, y - h), (x - h - flat, y - h), (x - 2 * h - flat, y)]
        x -= 2 * h + 2 * flat


def retreat(arms, depth, shoulder, trim, allocation):
    plain, tuned, j, _ = arms
    front, back, flat = allocation
    pitch = plain.points[1][1] - tuned.points[j + 1][1]
    for k, (run, i) in enumerate(((plain, 0), (tuned, j))):
        p = run.points
        a, y = p[i + 1]
        x = shoulder + k * pitch * BEND
        pts = [p[0]]
        if k:
            mid = (p[0][0] + p[i][0]) / 2
            span = 2 * sum(front) + (2 * len(front) - 1) * flat
            pts.extend(_lobes(mid + span / 2, p[0][1], front, flat))
            pts.append(p[i])
        pts.extend([(a + trim, y - trim), (x - trim, y - trim), (x - depth, y - depth)])
        if k:
            pts.extend(_lobes(x - depth - flat, y - depth, back, flat))
        pts.extend([(p[-2][0] - depth, y - depth), p[-1]])
        yield run, pts


def build(paths, frame):
    """Convert back to board coordinates only after checking direction and endpoints."""
    x, y = frame
    changes = {}
    for run, pts in paths:
        directions = [_direction(p, q) for p, q in pairwise(pts)]
        if (
            None in directions
            or pts[0] != run.points[0]
            or pts[-1] != run.points[-1]
            or any(a[0] * b[0] + a[1] * b[1] <= 0 for a, b in pairwise(directions))
            or any(i in changes for i in run.ids)
        ):
            raise ValueError("Invalid paired bend")
        world = [(a * x[0] + b * y[0], a * x[1] + b * y[1]) for a, b in pts]
        world[1:-1] = [(round(a, 8), round(b, 8)) for a, b in world[1:-1]]
        changes.update({i: [] for i in run.ids})
        changes[run.ids[0]] = [
            replace(run.line, x1=a, y1=b, x2=c, y2=d) for (a, b), (c, d) in pairwise(world)
        ]
    return changes
