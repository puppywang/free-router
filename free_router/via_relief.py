"""Local via relocation with joint, length-preserving routing of neighbouring traces."""
from __future__ import annotations

from dataclasses import replace
from itertools import product
import math

from .model import ALL_LAYERS, is_gnd
from .spacing import Shape, SpacingIndex, separation, trace


def hole(v):
    return Shape(v.net, ALL_LAYERS, ((v.x, v.y),), v.d / 2, v.net, "Via")


def inside(board, shape):
    x, y, u, v = board.outline
    gap = board.source.get("spec", {}).get("edge_margin", 0.)
    a, b, c, d = shape.bounds(gap)
    return x <= a <= c <= u and y <= b <= d <= v


def tail(board, via):
    """Return directed arms (via first) with their original indices."""
    out = []
    for i, s in enumerate(board.segs):
        if s.net != via.net:
            continue
        if (s.x1, s.y1) == (via.x, via.y):
            out.append((i, s))
        elif (s.x2, s.y2) == (via.x, via.y):
            out.append((i, replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1)))
    return out


def slide_options(board, vi, limit):
    """Only slide a crossing along an existing straight path on both layers."""
    via = board.vias[vi]
    arms = tail(board, via)
    if len(arms) != 2 or arms[0][1].layer == arms[1][1].layer:
        return []
    a, b = sorted([s for _, s in arms], key=lambda s: -s.length)
    dx, dy = a.x2 - a.x1, a.y2 - a.y1
    scale = max(abs(dx), abs(dy))
    if not scale:
        return []
    dx, dy = round(dx / scale), round(dy / scale)
    for s in (a, b):
        if abs((s.x2 - s.x1)*dy - (s.y2 - s.y1)*dx) > .15:
            return []
    if (b.x2 - b.x1)*dx + (b.y2 - b.y1)*dy >= 0:
        return []
    opts = []
    for step in range(-limit, limit + 1):
        x, y = round(via.x + step*dx, 6), round(via.y + step*dy, 6)
        distance = math.hypot(x-via.x, y-via.y)
        if distance > limit:
            continue
        segs = {i: replace(s, x1=x, y1=y) for i, s in arms}
        if any(s.length < s.w for s in segs.values()):
            continue
        if abs(sum(s.length for s in segs.values()) - a.length - b.length) > .01:
            continue
        opts.append((distance, replace(via, x=x, y=y), segs))
    return opts


def _valid(board, index, via, segs):
    changes = [hole(via)] + [trace(s) for s in segs.values()]
    if any(not inside(board, c) or index.blocker(c) for c in changes):
        return False
    # Index.blocker skips same-net copper, but holes cannot be merged or put in a pad.
    for pad in board.nets().get(via.net, []):
        if abs(pad.x-via.x) > pad.w + via.d or abs(pad.y-via.y) > pad.h + via.d:
            continue
        if any(separation(changes[0], Shape(pad.net, g.layer, g.points, g.radius, pad.key)) < 1e-6
               for g in pad.geometry):
            return False
    return True


def _move_group(board, ids, limit):
    arms = {j for i in ids for j, _ in tail(board, board.vias[i])}
    fixed = replace(board, segs=[s for j, s in enumerate(board.segs) if j not in arms],
                    vias=[v for i, v in enumerate(board.vias) if i not in ids])
    index = SpacingIndex(fixed)
    choices = []
    for vi in ids:
        opts = []
        for dist, v, change in slide_options(board, vi, limit):
            if not _valid(board, index, v, change):
                continue
            if any(o.net == v.net and math.hypot(v.x-o.x, v.y-o.y) < (v.d+o.d)/2 for o in fixed.vias):
                continue
            opts.append((dist, v, change))
        if not opts:
            return None
        choices.append(opts)
    # Prefer equal shifts of both junctions to avoid transferring skew between layers.
    def key(group):
        ds = [opt[0] for opt in group]
        return (max(ds) + 3*(max(ds)-min(ds)), sum(ds))

    for group in sorted(product(*choices), key=key):
        if len(group) == 2:
            (_, v, va), (_, u, ua) = group
            if math.hypot(v.x-u.x, v.y-u.y) > max(60., 4*board.rules.pitch_of(v.net)):
                continue
            local = SpacingIndex(replace(board, comps={}, segs=list(va.values()), vias=[v]))
            if any(local.blocker(c) for c in [hole(u)] + [trace(s) for s in ua.values()]):
                continue
        result = replace(board, segs=board.segs.copy(), vias=board.vias.copy())
        for i, (_, v, segs) in zip(ids, group):
            result.vias[i] = v
            for j, s in segs.items():
                result.segs[j] = s
        return result
    return None


def _move_stitch(board, vi, limit, returns, radius):
    v = board.vias[vi]
    if not is_gnd(v.net) or tail(board, v) or len(set(board.planes.get(v.net, []))) < 2:
        return None
    # Segment bodies also tie a stitch to copper, even with no vertex at the hole.
    if any(s.net == v.net and separation(hole(v), trace(s)) < 1e-7 for s in board.segs):
        return None
    fixed = replace(board, vias=board.vias[:vi] + board.vias[vi+1:])
    index = SpacingIndex(fixed)
    other = [(u.x, u.y) for u in fixed.vias if u.net == v.net]
    pads = board.nets().get(v.net, [])
    if any(separation(hole(v), Shape(p.net, g.layer, g.points, g.radius, p.key)) < 1e-7
           for p in pads for g in p.geometry):
        return None
    other += [(p.x, p.y) for p in pads if p.through]
    needs = [p for p in returns if not any(math.dist(p, q) <= radius for q in other)]
    offsets = sorted((dx*dx + dy*dy, dx, dy) for dx in range(-limit, limit+1, 2)
                     for dy in range(-limit, limit+1, 2) if 0 < dx*dx + dy*dy <= limit*limit)
    for _, dx, dy in offsets:
        x, y = v.x + dx, v.y + dy
        if any(math.dist((x, y), p) > radius for p in needs):
            continue
        moved = replace(v, x=x, y=y)
        if any(math.dist((x, y), p) < v.d for p in other):
            continue
        if not _valid(board, index, moved, {}):
            continue
        if any(s.net == v.net and separation(hole(moved), trace(s)) < 1e-7 for s in board.segs):
            continue
        result = replace(board, vias=board.vias.copy())
        result.vias[vi] = moved
        return result
    return None


def relocate(board, ids, locked, returns, radius, limit=40):
    """Move only proven blockers and their mates, with all new signal copper present."""
    mates = {d[k]: d[t] for d in board.diff_pairs for k, t in (("p", "n"), ("n", "p"))}
    completed, history, stitches = set(), [], []
    current = board
    for vi in sorted(ids):
        if vi in completed:
            continue
        v = board.vias[vi]
        if v.net in locked:
            return None, []
        if is_gnd(v.net):
            stitches.append(vi)
            continue
        if v.net not in mates or mates[v.net] in locked:
            return None, []
        nearby = [j for j, u in enumerate(board.vias) if u.net == mates[v.net]
                  and math.hypot(v.x-u.x, v.y-u.y) <= max(60., 4*board.rules.pitch_of(v.net))]
        if len(nearby) != 1 or nearby[0] in completed:
            return None, []
        group = (vi, nearby[0])
        current = _move_group(current, group, limit)
        if current is None:
            return None, []
        completed.update(group)
    for vi in stitches:
        current = _move_stitch(current, vi, limit, returns, radius)
        if current is None:
            return None, []
        completed.add(vi)
    for i in sorted(completed):
        a, b = board.vias[i], current.vias[i]
        if (a.x, a.y) != (b.x, b.y):
            history.append(dict(net=a.net, before=[a.x, a.y], after=[b.x, b.y],
                                reason="blocker" if i in ids else "mate"))
    return current, history
