"""Place parallel resistor taps between a bus leg and a single IC-controlled side net."""

from __future__ import annotations

import math
from itertools import product

from . import flat_layout, semantic
from .mirrored_link import within_limit
from .placement import rect_overlap, transformed
from .spacing import SpacingIndex, trace
from .transit import _coord as xy


def groups(board, names, locked):
    nets = board.nets()
    for pair in semantic.detect_diff_pairs(board):
        if semantic.pair_speed(board, pair) != "slow":
            continue
        for a, b in (("p", "n"), ("n", "p")):
            n = pair[a]
            if n not in names:
                continue
            parts = [board.comps[p.comp] for p in nets[n] if p.comp.startswith("R")]
            if len(parts) != 2 or any(
                not c.is_two_pin
                or c.fixed
                or c.ref in locked
                or c.side != "Top"
                or any(p.through for p in c.pads)
                for c in parts
            ):
                continue
            refs = tuple(sorted({c.ref for c in parts}))
            side = {p.net for c in parts for p in c.pads if p.net != n}
            if len(side) != 1 or len(refs) != 2:
                continue
            (other,) = side
            if (
                not other
                or other == pair[b]
                or other in semantic.power_nets(board)
                or len(nets.get(other, ())) != 3
            ):
                continue
            endpoint = [p for p in nets[other] if p.comp not in refs]
            if len(endpoint) != 1:
                continue
            host = endpoint[0]
            if host.through or not host.on("Top") or not board.comps[host.comp].is_ic:
                continue
            if not any(p.comp == host.comp for p in nets[pair[b]]):
                continue
            yield n, refs, host


def _pad(c, net):
    (p,) = [p for p in c.pads if p.net == net]
    return p


def options(board, n, refs, host, locked, limit):
    """Align both resistors in a row and score distances to both attachment sites."""
    margin = board.source["spec"]["clearance"]
    taps = [p for p in board.nets()[n] if p.comp not in refs and p.on("Top")]
    old = [board.comps[k] for k in refs]
    if not taps:
        return

    def distance(parts, net, to):
        a, b = [xy(_pad(c, net)) for c in parts]
        return math.dist(a, b) + min(math.dist(t, xy(p)) for t in (a, b) for p in to)

    before = distance(old, n, taps), distance(old, host.net, [host])
    points = set()
    for tap in taps:
        for weight in (0.0, 0.25, 0.5, 0.75, 1.0):
            center = [round((a * weight + b * (1 - weight)) / 20) * 20 for a, b in zip(xy(tap), xy(host))]
            points.update(
                (center[0] + dx, center[1] + dy) for dx, dy in product(range(-140, 141, 20), repeat=2)
            )
    choices = []
    boxes = [c.bbox for c in board.comps.values() if c.ref not in refs and c.side == "Top"]
    for rot in range(0, 360, 90):
        parts = []
        for part in old:
            for angle in range(0, 360, 90):
                c = transformed(part, 0, 0, angle)
                a, b = xy(_pad(c, n)), xy(_pad(c, host.net))
                dx, dy = a[0] - b[0], a[1] - b[1]
                if (dx, dy, -dx, -dy)[rot // 90] > 0 and min(abs(dx), abs(dy)) < 0.1:
                    parts.append(c)
                    break
        if len(parts) != 2:
            continue
        axis = 1 - rot // 90 % 2
        pitch = math.ceil(max(c.bbox[axis + 2] - c.bbox[axis] for c in parts) + margin + 4)
        anchors = []
        for i, c in enumerate(parts):
            at = [0, 0]
            at[axis] = (i - 0.5) * pitch
            anchors.append(transformed(c, *at))
        for x, y in sorted(points):
            if any(
                rect_overlap((c.bbox[0] + x, c.bbox[1] + y, c.bbox[2] + x, c.bbox[3] + y), box, margin) > 1e-7
                for box in boxes
                for c in anchors
            ):
                continue
            move = {c.ref: (x + c.x, y + c.y, c.rot) for c in anchors}
            if not within_limit(board, move, limit):
                continue
            moved = [transformed(c, *move[c.ref]) for c in old]
            d = distance(moved, n, taps), distance(moved, host.net, [host])
            if not all(now < was for now, was in zip(d, before)):
                continue
            travel = sum(math.dist(xy(a), xy(b)) for a, b in zip(old, moved))
            choices.append((d[0] + d[1] + 0.25 * max(d) + 0.04 * travel, move, d))
    accepted = []
    for _, move, d in sorted(choices, key=lambda c: c[0]):
        anchor = move[refs[0]][:2]
        if any(math.dist(anchor, p) < 36 for p in accepted):
            continue
        try:
            q = flat_layout.validate(board, move, locked)
        except ValueError:
            continue
        ix = SpacingIndex(q, octagonal_tracks=True, octagonal_vias=True)
        if any(ix.blocker(trace(s)) for s in q.segs):
            continue
        accepted.append(anchor)
        yield q, move, dict(net=n, host=host.key, refs=refs, before_mil=before, after_mil=d)


def retry_cost(prior, changed, moves, bank, protected):
    """Prefer a nearby return at both ends and avoid disturbing another pair on retry."""
    from .reseed import retain

    _, policy = retain(prior, changed, moves, protected, "whole")
    n = bank["net"]
    others = {dp[k] for dp in semantic.detect_diff_pairs(prior) for k in ("p", "n")} - {n}
    affected = len(others.intersection(policy["obstructed"]))
    planes = {net for net, layers in changed.planes.items() if set(layers) & set(changed.layers[1:-1])}
    caps = [
        xy(c)
        for c in changed.comps.values()
        if len(planes) == 2 and c.ref.startswith("C") and c.is_two_pin and {p.net for p in c.pads} == planes
    ]
    ends = [xy(_pad(changed.comps[ref], n)) for ref in bank["refs"]]
    worst = max(min((math.dist(p, a) for a in caps), default=0.0) for p in ends)
    return affected, sum(bank["after_mil"]) + worst
