"""Transfer copper between two routing layers by changing via approaches."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from itertools import islice

from .phase import _ends, _links, _next
from .refine import pair_nets
from .return_corner import _direction
from .via_relief import tail

ROOT = math.sqrt(2)


def _add(p, a, x, b=(0, 0), y=0):
    return tuple(round(c + t * x + s * y, 9) for c, t, s in zip(p, a, b, strict=True))


def _unit(s):
    x, y = _direction(*_ends(s))
    d = math.hypot(x, y)
    return x / d, y / d


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _line(s, p, q):
    return replace(s, x1=p[0], y1=p[1], x2=q[0], y2=q[1])


def _orient(board, i, old, p, q):
    if _ends(board.segs[i])[0] != old:
        p, q = q, p
    return _line(board.segs[i], p, q)


def _walk(board, links, lands, arm, count):
    i, s = arm
    ids = [i]
    pts = list(_ends(s))
    while len(ids) < count and (s.net, pts[-1]) not in lands:
        hit = _next(links, s, ids[-1], pts[-1])
        if not hit or hit[0] in ids:
            break
        j, p = hit
        if board.segs[j].w != s.w:
            break
        ids.append(j)
        pts.append(p)
    return ids, pts


def _accordions(board, net, layer, links, lands):
    """Find existing 45-degree length compensators that can be shallowed."""
    for i, s in enumerate(board.segs):
        if (s.net, s.layer) != (net, layer):
            continue
        for p, q in [_ends(s), _ends(s)[::-1]]:
            ids, pts = _walk(board, links, lands, (i, _line(s, p, q)), 5)
            if len(ids) != 5 or ids[0] > ids[-1]:
                continue
            dirs = [_unit(_line(s, a, b)) for a, b in zip(pts, pts[1:])]
            a, u, mid, v, end = dirs
            if not (a == mid == end and abs(_dot(u, v)) < 1e-6 and min(_dot(a, u), _dot(a, v)) > 0.7):
                continue
            room = min(board.segs[j].length for j in (ids[1], ids[3])) - s.w - 0.05
            if room > 0:
                yield room / ROOT, ids, pts, a, u, v


def _trim(board, tuning, cost, used):
    depth = cost / (2 * (ROOT - 1))
    if abs(depth) < 1e-8:
        return {}
    if depth < 0:
        return
    for room, ids, pts, a, u, v in tuning:
        if depth > room or not used.isdisjoint(ids):
            continue
        left = _add(pts[2], u, -ROOT * depth)
        right = _add(pts[3], v, ROOT * depth)
        return {
            j: _orient(board, j, pts[k + 1], p, q)
            for k, (j, p, q) in enumerate(
                zip(ids[1:4], (pts[1], left, right), (left, right, pts[4]), strict=True)
            )
        }


@dataclass(frozen=True)
class Approach:
    via: int
    opposite: tuple
    ids: list
    pts: list
    exit_id: int
    exit_tip: tuple
    a: tuple
    b: tuple
    pitch: float

    def room(self, board):
        # The transferred section used to be on the longer layer.
        # Limit phase stagger using the partner via on this transition.
        v = board.vias[self.via]
        diff = (self.pts[0][0] - self.opposite[0], self.pts[0][1] - self.opposite[1])
        along = _dot(diff, self.a)
        radius = 2 * self.pitch + 4 - 0.01
        radicand = radius**2 - _dot(diff, diff) + along**2
        if radicand < 0:
            return 0.0
        s = board.segs[self.ids[0]]
        return min(-along + math.sqrt(radicand), s.length - s.w - 0.05, 2 * v.d)

    def split(self, board, amount):
        """Add a new turn before the via. Slide the following jog if the land needs room."""
        v = board.vias[self.via]
        i = self.ids[0]
        p, q = self.pts[:2]
        s = board.segs[i]
        if amount < max(s.w, v.d / 2 + s.w / 2 + 0.1) or amount > self.room(board) + 1e-7:
            return
        at = _add(p, self.a, amount)
        # At a 45-degree bend, new copper outside the straight's width
        # starts half a width times tan(22.5 degrees) before the vertex.
        # Keep that entire region beyond the annulus.
        half = s.w / 2
        if len(self.pts) > 2 and abs(_dot(self.a, _unit(_line(s, q, self.pts[2]))) - 1 / ROOT) < 1e-6:
            half *= ROOT - 1
        push = v.d / 2 + half + 0.1 - (s.length - amount)
        edits = {}
        if push > 0:
            if len(self.ids) < 3:
                return
            j, k = self.ids[1:3]
            c, d = self.pts[2:4]
            if _unit(_line(s, c, d)) != self.a or board.segs[k].length < push + s.w + 0.05:
                return
            q1, c1 = _add(q, self.a, push), _add(c, self.a, push)
            edits[j] = _orient(board, j, q, q1, c1)
            edits[k] = _orient(board, k, c, c1, d)
            q = q1
        edits[i] = _orient(board, i, p, at, q)
        new = _line(board.segs[self.exit_id], p, at)
        return edits, {self.via: replace(v, x=at[0], y=at[1])}, [new]

    def bevel(self, board, amount, side, tuning, used):
        """Trade part of a perpendicular via exit for a diagonal and trim the compensator."""
        if len(self.ids) < 2:
            return
        p, q, c = self.pts[:3]
        i, j = self.ids[:2]
        k = self.exit_id
        v = board.vias[self.via]
        s, t = board.segs[i], board.segs[k]
        bend = _unit(_line(s, q, c))
        if any(abs(_dot(bend, axis) - 1 / ROOT) > 1e-6 for axis in (self.a, self.b)):
            return
        shift = amount + (ROOT - 1) * side
        if min(s.length - shift - side, t.length + side - shift, ROOT * shift) < v.d / 2 + s.w / 2 + 0.1:
            return
        at = _add(p, self.a, shift, self.b, -side)
        if math.dist(at, self.opposite) > 2 * self.pitch + 4 - 0.01 or math.dist(
            at, self.opposite
        ) < v.d + board.rules.clearance_of(v.net):
            return
        q1 = _add(q, self.a, -side, self.b, -side)
        end = _add(p, self.b, shift - side)
        if not used.isdisjoint((i, j, k)):
            return
        edits = _trim(board, tuning, ROOT * side - (2 - ROOT) * shift, used | {i, j, k})
        if edits is None:
            return
        edits.update(
            {
                i: _orient(board, i, p, at, q1),
                j: _orient(board, j, q, q1, c),
                k: _orient(board, k, p, end, self.exit_tip),
            }
        )
        return edits, {self.via: replace(v, x=at[0], y=at[1])}, [_line(t, at, end)]


def _arms(board, dp, net, layer, prior, links, lands):
    match = {}
    legs = prior["path"]
    for p, n in zip(
        *[[tuple(t["xy"]) for t in legs[k]["transitions"] if t["kind"] == "via"] for k in ("p", "n")],
        strict=True,
    ):
        match[p] = n
        match[n] = p
    for i, v in enumerate(board.vias):
        pt = v.x, v.y
        if v.net != net or pt not in match:
            continue
        arms = tail(board, v)
        if len(arms) != 2 or arms[0][1].layer == arms[1][1].layer:
            continue
        long, short = sorted(arms, key=lambda t: t[1].layer != layer)
        if long[1].layer != layer or short[1].w != long[1].w:
            continue
        ids, pts = _walk(board, links, lands, long, 3)
        yield Approach(
            i,
            match[pt],
            ids,
            pts,
            short[0],
            _ends(short[1])[1],
            _unit(long[1]),
            _unit(short[1]),
            dp["width_mil"] + dp["gap_mil"],
        )


def _combined(board, first, second=None):
    lines, holes, added = first
    if second:
        lines = lines | second[0]
        holes = holes | second[1]
        added = added + second[2]
    return (
        replace(
            board,
            segs=[lines.get(i, s) for i, s in enumerate(board.segs)] + added,
            vias=[holes.get(i, v) for i, v in enumerate(board.vias)],
        ),
        sorted(lines),
        sorted(holes),
    )


def _variants(board, dp, prior, links, lands, net, layer, gap):
    arms = list(_arms(board, dp, net, layer, prior, links, lands))
    slides = [a for a in arms if abs(_dot(a.a, a.b) + 1 / ROOT) < 1e-6]
    corners = [a for a in arms if abs(_dot(a.a, a.b)) < 1e-6]
    tuning = sorted(
        _accordions(
            board, net, next(s.layer for s in board.segs if s.net == net and s.layer != layer), links, lands
        ),
        key=lambda c: -c[0],
    )
    for arm in slides:
        if first := arm.split(board, gap):
            yield _combined(board, first), "split"
    for arm in slides:
        for step in (0, 0.5, 1, 2, 4, 6, 8):
            d = min(arm.room(board), gap) - step
            first = arm.split(board, d)
            if not first:
                continue
            for other in slides:
                if other.via == arm.via:
                    continue
                second = other.split(board, gap - d)
                if second and first[0].keys().isdisjoint(second[0]):
                    yield _combined(board, first, second), "two-splits"
            for other in corners:
                for j in range(1, 33):
                    second = other.bevel(board, gap - d, j * 0.5, tuning, set(first[0]))
                    if second:
                        yield _combined(board, first, second), "split-bevel"
    for arm in corners:
        for j in range(1, 33):
            if first := arm.bevel(board, gap, j * 0.5, tuning, set()):
                yield _combined(board, first), "bevel"
    for arm in slides:
        for step in (0, 0.5, 1, 2, 3, 4, 4.5, 5, 6, 8):
            d = min(arm.room(board), gap) - step
            if d < gap - 0.01 and (first := arm.split(board, d)):
                yield _combined(board, first), "partial"


def proposals(board, dp, prior):
    """Try moving either polarity toward its shorter layer, with exact transfers first."""
    nets = pair_nets(dp)
    delta = Counter()
    for s in board.segs:
        if s.net not in nets:
            continue
        if s.arc >= 0 or s.scale != 1 or not _direction(*_ends(s)):
            return
        delta[s.layer] += s.length * (1 if s.net == nets[0] else -1)
    if len(delta) != 2 or min(delta.values()) >= 0 or max(delta.values()) <= 0:
        return
    gap = sum(abs(d) for d in delta.values()) / 2
    links = _links(board)
    lands = {(v.net, (v.x, v.y)) for v in board.vias} | {(p.net, (p.x, p.y)) for p in board.pads}
    groups = [
        list(islice(_variants(board, dp, prior, links, lands, net, layer, gap), 96))
        for net, layer in zip(nets, sorted(delta, key=delta.get, reverse=True), strict=True)
    ]
    for partial in (False, True):
        for group in groups:
            for (trial, lines, holes), mode in group:
                if (mode == "partial") == partial:
                    yield trial, lines, holes, mode
