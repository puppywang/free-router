"""Clear a newly routed ordinary via by moving its junction and intersecting adjacent bends."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import product

from . import si
from . import via_relief as vr
from .branch_route import safe_drills
from .spacing import SpacingIndex, separation, trace
from .transit import _spacing


def _vector(s):
    x, y = s.x2 - s.x1, s.y2 - s.y1
    length = max(abs(x), abs(y))
    if not length or min(abs(x), abs(y), abs(abs(x) - abs(y))) > 1e-6:
        return None
    return round(x / length), round(y / length)


def _adjacent(b, idx, arm):
    """Return the unique continuation at an ordinary corner, never move a pad or tee."""
    node = (arm.x2, arm.y2)
    if any(math.dist(node, (v.x, v.y)) <= v.d / 2 for v in b.vias if v.net == arm.net):
        return
    if any(abs(p.x - node[0]) <= p.w / 2 and abs(p.y - node[1]) <= p.h / 2 for p in b.nets()[arm.net]):
        return
    links = []
    for j, s in enumerate(b.segs):
        if j == idx or s.net != arm.net or s.layer != arm.layer:
            continue
        if node == (s.x1, s.y1):
            links.append((j, s))
        if node == (s.x2, s.y2):
            links.append((j, replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1)))
    if len(links) == 1:
        return links[0]


def _bends(b, arms, dx, dy):
    changes = {}
    for i, s in arms:
        v = _vector(s)
        if not v or i in changes:
            return
        x, y = round(s.x1 + dx, 6), round(s.y1 + dy, 6)
        first = replace(s, x1=x, y1=y)
        if _vector(first) != v:
            row = _adjacent(b, i, s)
            if not row:
                return
            j, t = row
            w = _vector(t)
            if not w or j in changes:
                return
            det = v[0] * w[1] - v[1] * w[0]
            if not det:
                return
            step = ((t.x1 - x) * w[1] - (t.y1 - y) * w[0]) / det
            u, z = round(x + step * v[0], 6), round(y + step * v[1], 6)
            first = replace(first, x2=u, y2=z)
            second = replace(t, x1=u, y1=z)
            if _vector(second) != w or second.length < min(t.w / 3, t.length):
                return
            changes[j] = second
        if _vector(first) != v or first.length < s.w:
            return
        changes[i] = first
    return changes


def shift(b, i):
    via = b.vias[i]
    arms = vr.tail(b, via)
    if not (2 <= len(arms) <= 4 and len({s.layer for _, s in arms}) == 2):
        return
    touches = {j for j, s in enumerate(b.segs) if s.net == via.net and separation(vr.hole(via), trace(s)) <= 0}
    ix = SpacingIndex(b, octagonal_tracks=True, octagonal_vias=True)
    for dx, dy in sorted(product(range(-4, 5), repeat=2), key=lambda xy: math.hypot(*xy)):
        if not 0 < math.hypot(dx, dy) <= 4:
            continue
        new = replace(via, x=round(via.x + dx, 6), y=round(via.y + dy, 6))
        if ix.blocker(vr.hole(new)):
            continue
        changes = _bends(b, arms, dx, dy)
        if not changes or not touches <= changes.keys() or not vr._valid(b, ix, new, changes):
            continue
        trial = replace(b, segs=list(b.segs), vias=list(b.vias))
        trial.vias[i] = new
        for j, s in changes.items():
            trial.segs[j] = s
        try:
            safe_drills(trial, [new])
            _spacing(trial, {via.net})
        except ValueError:
            continue
        return trial, dict(net=via.net, index=i, delta_mil=[dx, dy], adjusted=sorted(changes))


def refine(board, fixed):
    """Move only ordinary residual vias implicated by a frozen signal. Fail closed at final DRC."""
    protected = {s.net for s in fixed.segs} | set(board.planes)
    classes = si.classify_nets(board, si.SI_DEFAULTS)
    changes = []
    for _ in range(6):
        ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
        blocked = {
            (shape.net, shape.points[0])
            for s in fixed.segs
            if s.net not in board.planes
            for shape in ix.blockers(trace(s))
            if shape.kind == "Via"
        }
        for i, v in enumerate(board.vias):
            if v.net in protected or (v.net, (v.x, v.y)) not in blocked:
                continue
            if classes.get(v.net, {}).get("class") != "normal":
                continue
            result = shift(board, i)
            if not result:
                continue
            board, move = result
            changes.append(move)
            break
        else:
            break
    return board, changes
