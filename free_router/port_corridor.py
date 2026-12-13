"""Reserve a paired entry at a staggered connector shared by two different buses."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import pairwise

from . import transit
from .coupled_maze import _lines
from .link_job import require
from .refine import pair_nets
from .transit import _coord as xy


def _length(path):
    return sum(math.dist(a, b) for a, b in pairwise(path))


def eligible(board, buses, plan):
    """Only reopen the exact planar trunk synthesized by the preceding bus job."""
    from . import side_trees

    try:
        _, branch = side_trees.discover(board)
    except ValueError:
        return set()
    for bus in buses:
        if (
            bus.taps
            or bus.layer != "Bottom"
            or branch.socket not in bus.connectors
            or bus.pair["p"] not in plan.get("buses", {}).get("paths", {})
            or any(v.net in bus.names for v in board.vias)
        ):
            continue
        try:
            original = transit.corridor(board, bus)
        except ValueError:
            continue
        if [s for s in board.segs if s.net in bus.names] == original:
            return bus.names
    return set()


def _outside(bus, start, end, pitch, turn, space, bevel, launch):
    """Move both rails together. Solve the depth of the outer lead for equal copper."""
    (u, v), (m, n) = map(xy, start)
    (l, h), (r, f) = map(xy, end)
    w = bus.pair["width_mil"]
    x0 = (u + m - pitch) / 2
    x1 = x0 + pitch
    x2 = r + space
    x3 = x2 + pitch
    miter = math.ceil(pitch * (math.sqrt(2) - 1))
    corner = math.ceil(pitch * 2 / 3)
    p = [
        (u, v),
        (x0, v - (x0 - u)),
        (x0, turn),
        (x2, turn - (x2 - x0)),
        (x2, h + bevel),
        (x2 - bevel, h),
        (l, h),
    ]
    npath = [(m, n), (x1 + launch, n), (x1, n - launch), (x1, turn + miter), (x3, turn + miter - (x3 - x1))]
    # Vary the launch bevel at the far connector to keep the last
    # diagonal long enough to land directly at the destination pad.
    # The bevel shortens the Manhattan walk by (2-sqrt(2)) times its run.
    depth = (
        _length(p) - _length(npath) - (npath[-1][1] - f) - (x3 - r) + (2 - math.sqrt(2)) * corner
    ) / math.sqrt(2)
    require(
        p[1][1] > turn
        and npath[1][1] > turn + miter
        and p[3][1] > h + bevel
        and m - x1 - launch > start[1].w / 2 + w
        and npath[-1][1] > f - depth + corner
        and depth + corner + w <= x3 - r
        and depth > corner,
        "No balanced outer lead",
    )
    npath.extend([(x3, f - depth + corner), (x3 - corner, f - depth), (r + depth, f - depth), (r, f)])
    pos, neg = pair_nets(bus.pair)
    return _lines(pos, bus.layer, w, p) + _lines(neg, bus.layer, w, npath)


def reserve(board, buses, limit):
    """Consider displacing only a newly selected through bus, never a protected one."""
    from . import side_trees

    try:
        _, branch = side_trees.discover(board)
    except ValueError:
        return board, None
    left, right = transit._pins(board, branch.socket, branch.pair)
    for bus in buses:
        if bus.taps or bus.layer != "Bottom" or branch.socket not in bus.connectors:
            continue
        if any(v.net in bus.names for v in board.vias):
            continue
        try:
            if [s for s in board.segs if s.net in bus.names] != transit.corridor(board, bus):
                continue
        except ValueError:
            continue
        src = next(r for r in bus.connectors if r != branch.socket)
        start, end = [transit._pins(board, r, bus.pair) for r in (src, branch.socket)]
        a, b = end
        pitch = math.ceil(board.rules.pitch_of(a.net))
        if not (
            a.x < b.x
            and a.y > b.y
            and all(abs(p.x - q.x) < 0.1 for p, q in zip(start, end))
            and abs(left.x - a.x) < 0.1
            and abs(right.x - b.x) < 0.1
            and min(p.y for p in start) > left.y > right.y > a.y + pitch
            and abs((left.y - right.y) - (a.y - b.y)) < 0.1
        ):
            continue
        launch = min(p.y for p in board.comps[src].pads if p.through)
        entry = max(p.y for p in board.comps[branch.socket].pads if p.through)
        gap = launch - entry
        if gap <= 0:
            continue
        kept = [s for s in board.segs if s.net not in bus.names]
        old = sum(s.length for s in board.segs if s.net in bus.names)
        options = []
        radius = b.w / 2 + bus.pair["gap_mil"] + bus.pair["width_mil"] / 2
        first = math.ceil((radius + pitch / 2) / pitch) * pitch
        for space in (first, first + pitch / 2, first + pitch):
            travel = space + (b.x - a.x + pitch) / 2
            if gap < travel + 2 * (radius + pitch):
                continue
            turn = round((launch + entry + travel) / 2)
            for launch_bevel in (pitch, math.ceil(2 * pitch / 3)):
                try:
                    lines = _outside(bus, start, end, pitch, turn, space, space - 1.5 * pitch, launch_bevel)
                    trial = replace(board, segs=kept + lines)
                    info = transit.inspect(trial, [bus], limit)[bus.pair["p"]]
                    require(info["uncoupled_mid_mm"] <= 1e-7, "New trunk separation")
                except ValueError:
                    continue
                cost = sum(s.length for s in lines) - old
                # Even removing a complete out-and-back detour on both legs
                # over the row separation would not recover a larger cost.
                if cost >= 4 * (right.y - b.y):
                    continue
                meta = dict(
                    bus=a.net,
                    connector=branch.socket,
                    branch=left.net,
                    added_mm=cost * 0.0254,
                    offset_mil=space,
                    turn_mil=turn,
                    launch_bevel_mil=launch_bevel,
                )
                options.append((cost, trial, meta))
        if options:
            _, changed, meta = min(options, key=lambda row: row[0])
            return changed, meta
    return board, None


def _lanes(board, left, right, x, pitch):
    """Prefer one diagonal, or go through an aligned gap in an intervening pin column."""
    stop = left.x - 6 * pitch
    for j in range(4):
        yield right.y, stop - 2 * j * pitch
    holes = [p for p in board.pads if p.through and x < p.x < stop]
    for lower in sorted(holes, key=lambda p: (p.x, p.y, p.key)):
        if not right.y - 4 * pitch < lower.y < right.y:
            continue
        above = [p.y for p in holes if abs(p.x - lower.x) < 0.1 and p.y > lower.y]
        if not above:
            continue
        rail = (lower.y + min(above) - pitch) / 2
        if right.y < rail < right.y + 2 * pitch:
            yield rail, lower.x - 5 * pitch


def entries(board, tree, low, high):
    """Launch a via pair together and pass the outer leg through the freed row."""
    p, n = pair_nets(tree.pair)
    w = tree.pair["width_mil"]
    pitch = math.ceil(board.rules.pitch_of(p))
    l, r = transit._pins(board, tree.socket, tree.pair)
    x, y = low
    side = x - pitch
    corner = math.ceil(pitch * (math.sqrt(2) - 1))
    offset = 2 * pitch
    neck = math.ceil(pitch * 2 / 3)
    last = l.x - 6 * pitch
    inner = r.y + pitch
    approach = l.x - (l.y - inner)
    if not (l.x < r.x and l.y > inner and high[0] == x and high[1] > y and approach > last + corner):
        return
    for rail, elbow in _lanes(board, l, r, x, pitch):
        stop = rail + elbow - side
        turn = stop + corner
        split = x + turn - rail - pitch
        if not (x < elbow and y - offset - neck - pitch > turn and split < approach):
            continue
        pp = [low, (x, turn), (split, rail + pitch)]
        nn = [
            high,
            (x - offset, high[1] - offset),
            (x - offset, y - offset - neck),
            (side, y - offset - neck - pitch),
            (side, stop),
            (elbow, rail),
        ]
        if rail != r.y:
            if not elbow < last - pitch or last - pitch + corner + rail - r.y >= approach:
                continue
            nn.extend([(last - pitch, rail), (last - pitch + rail - r.y, r.y)])
            pp.extend([(last - pitch + corner, rail + pitch), (last - pitch + corner + rail - r.y, inner)])
        pp.extend([(approach, inner), xy(l)])
        nn.append(xy(r))
        lines = _lines(n, "Bottom", w, nn) + _lines(p, "Bottom", w, pp)
        trial = replace(board, segs=board.segs + lines)
        try:
            transit._spacing(trial, tree.names)
        except ValueError:
            continue
        yield trial, dict(rail_mil=rail, turn_mil=turn)
