"""Move 45-degree tuning loops across a paired layer excursion."""

from __future__ import annotations

import math
from itertools import pairwise, product

from . import paired_bends
from .return_corner import _direction

ROOT = math.sqrt(2)


def _length(pts):
    return sum(math.dist(a, b) for a, b in pairwise(pts))


def _banks(run):
    """Straighten a chain of one or more loops with collinear entry and exit."""
    directions = run.directions
    for i, axis in enumerate(directions):
        if not axis:
            continue
        for j in range(i + 4, len(run.ids), 4):
            if directions[j] != axis:
                break
            span = run.section(i, j - i + 1)
            if _direction(span.points[0], span.points[-1]) != axis:
                break
            a, b, c, d, e = directions[j - 4 : j + 1]
            if not (
                a == c == e
                and b
                and d
                and b[0] * d[0] + b[1] * d[1] == 0
                and b[0] * a[0] + b[1] * a[1] > 0
                and d[0] * a[0] + d[1] * a[1] > 0
            ):
                break
            saving = _length(span.points) - math.dist(span.points[0], span.points[-1])
            if saving > 0:
                yield saving, span


def _hosts(run):
    """Pair an orthogonal fanout with a nearby diagonal tuning section."""
    east, up, diagonal = (1, 0), (0, 1), (1, 1)
    dirs = run.directions
    if not dirs or dirs[0] != east:
        return
    for j in range(2, len(run.ids) - 1):
        if dirs[j] != up or dirs[j + 1] != diagonal:
            continue
        entry = run.section(0, j + 1)
        if min(b[0] - a[0] for a, b in pairwise(entry.points)) < -1e-6:
            continue
        for _, neck in _banks(run):
            if neck.ids[0] == run.ids[j + 1]:
                yield entry, neck


def _bend(entry, neck, gain, pitch, width, projection, ramp, shift):
    """Solve the reverse bevel from the residual length, without a length grid."""
    x, y = entry.points[0]
    u, v = (c - shift for c in entry.points[-1])
    a, b = neck.points[-1]
    flat = pitch / ROOT
    extra = _length(entry.points) + _length(neck.points) + gain - (u - x + v - y) - math.dist((u, v), (a, b))
    depth = (extra + (2 - ROOT) * (ramp - projection)) / ROOT
    if min(depth * ROOT, projection, ramp * ROOT) < width + 0.02:
        return
    # Preserve the original direction from the pad. Leave a full-width
    # straight between the reverse and forward bevels.
    lo = x + 2.5 * width
    hi = u - ramp - depth - width - 0.02
    if hi < lo:
        return
    w = u + shift + flat
    h = v + shift + flat
    ends = [
        (u, v),
        (w, h),
        (w + projection, h),
        (w + projection + flat, h + flat),
        (w + projection + flat, h + flat + projection),
        (a, b),
    ]
    if min(a - ends[-2][0], b - ends[-2][1]) < flat:
        return
    for ratio in (0.5, 0.25, 0.75):
        start = lo + ratio * (hi - lo)
        first = [
            (x, y),
            (start, y),
            (start + depth, y - depth),
            (u - ramp, y - depth),
            (u, y - depth + ramp),
            (u, v),
        ]
        yield first, ends


def launches(board, dp):
    from .si import _coverage_intervals

    pitch = dp["width_mil"] + dp["gap_mil"]
    result = {}
    holes = {(v.x, v.y) for v in board.vias}
    for r in paired_bends.chains(board, [dp["p"], dp["n"]]):
        if r.points[0] in holes:
            continue
        mate = dp["p"] if r.line.net == dp["n"] else dp["n"]
        opp = [s for s in board.segs if s.net == mate and s.layer == r.line.layer]

        def first(radius, r=r, opp=opp):
            length = 0.0
            for i, at in zip(r.ids, r.points):
                s = board.segs[i]
                size, intervals = _coverage_intervals(s, opp, [], radius, 0)
                contacts = [
                    (max(lo, 0.0), min(hi, size))
                    for lo, hi in intervals
                    if min(hi, size) > max(lo, 0.0) + 1e-7
                ]
                if contacts:
                    return length + min(lo if at == (s.x1, s.y1) else size - hi for lo, hi in contacts)
                length += size
            return length

        result[r.line.net, r.points[0]] = tuple(first(k) for k in (pitch + 0.5, 2 * pitch, 2 * pitch + 4))
    return result


def _redistribute(neck, gain, pitch, width):
    """Add length downstream of a frozen launch, staying in the old lateral band.

    On a 45-degree run, every mil of orthogonal excursion adds 2-sqrt(2)
    mil to the path. Split that excursion into equal lobes. Both the axial
    span and the old transverse extent bound the admissible lobe count.
    """
    (x, y), (a, b) = neck.points[0], neck.points[-1]
    if neck.directions[0] != (1, 1) or neck.directions[1] != (1, 0):
        return
    extra = _length(neck.points) - math.dist((x, y), (a, b)) + gain
    total = extra / (2 - ROOT)
    bound = max(u - x - (v - y) for u, v in neck.points)
    if bound <= 0:
        return
    flat = max(width + 0.02, pitch / 2) / ROOT
    low = max(1, math.ceil(total / bound - 1e-8))
    high = min(6, math.floor(total / (width + 0.02)), math.floor(((a - x - total) / flat - 1) / 2))
    for count in range(low, high + 1):
        projection = total / count
        free = a - x - total - (2 * count + 1) * flat
        for ratio in (0.5, 0.1, 0.9):
            start = flat + free * ratio
            points = [(x, y), (x + start, y + start)]
            for j in range(count):
                u, v = points[-1]
                w = u + projection
                points.extend([(w, v), (w + flat, v + flat), (w + flat, v + flat + projection)])
                if j + 1 < count:
                    points.append((w + 2 * flat, v + 2 * flat + projection))
            points.append((a, b))
            yield points, {"lobes": count, "start_mil": start, "projection_mil": projection}


def proposals(board, dp, prior, counts, *, fixed_launch=False):
    """Both terminals can source a tuning bank. Keep all via centres fixed."""
    from .turn_transfer import _replace

    width = dp["width_mil"]
    pitch = width + dp["gap_mil"]
    for leg in ("p", "n"):
        transitions = [e for e in prior["path"][leg]["transitions"] if e["kind"] == "via"]
        if len(transitions) < 2:
            continue
        holes = {tuple(e["xy"]) for e in transitions}
        runs = [
            r
            for r in paired_bends.chains(board, [dp[leg]])
            if r.line.w == width and r.points[0] not in holes and r.points[-1] in holes
        ]
        for host, source in product(runs, repeat=2):
            if host.line.layer != source.line.layer or host.points[-1] == source.points[-1]:
                continue
            x = host.directions[0]
            if not x or sum(map(abs, x)) != 1:
                continue
            for y in ((-x[1], x[0]), (x[1], -x[0])):
                receiver = host.rotate(x, y)
                donors = sorted(_banks(source.rotate(x, y)), key=lambda item: -item[0])
                for entry, neck in _hosts(receiver):
                    combined = receiver.section(0, len(entry.ids) + len(neck.ids))
                    for saved, banks in _sets(donors):
                        counts["banks"] += 1
                        simple = [(bank, [bank.points[0], bank.points[-1]]) for bank in banks]
                        if fixed_launch:
                            for points, geometry in _redistribute(neck, saved, pitch, width):
                                try:
                                    t = _replace(board, (x, y), [*simple, (neck, points)])
                                except ValueError:
                                    continue
                                yield (
                                    t,
                                    {
                                        "kind": "fixed_launch",
                                        "leg": leg,
                                        "frame": (x, y),
                                        "saved_mil": saved,
                                        "banks": len(banks),
                                        **geometry,
                                    },
                                )
                            continue
                        for shift, projection, ramp in product(
                            (1.45, ROOT, 1.25, 1, 0.5, 0), (1.39, 1.35, 1.25), (0.71, 1.0, 1.5)
                        ):
                            for first, last in _bend(
                                entry,
                                neck,
                                saved,
                                pitch,
                                width,
                                pitch * projection,
                                pitch * ramp,
                                pitch * shift,
                            ):
                                try:
                                    t = _replace(board, (x, y), [*simple, (combined, first + last[1:])])
                                except ValueError:
                                    continue
                                yield (
                                    t,
                                    {
                                        "kind": "transfer",
                                        "leg": leg,
                                        "frame": (x, y),
                                        "saved_mil": saved,
                                        "banks": len(banks),
                                        "projection_mil": pitch * projection,
                                        "ramp_mil": pitch * ramp,
                                        "shift_mil": pitch * shift,
                                    },
                                )


def _sets(donors):
    """Prefer the largest disjoint transfer, then try the banks separately."""
    used = set()
    choices = []
    total = 0.0
    for length, bank in donors:
        if not used.intersection(bank.ids):
            choices.append(bank)
            used.update(bank.ids)
            total += length
    if len(choices) > 1:
        yield total, choices
    for length, bank in donors:
        yield length, [bank]
