"""Check first approach by traversing copper and bisecting point-to-segment distance."""

from __future__ import annotations

import math
from collections import defaultdict

from free_router.copper import _pt_seg_dist
from free_router.tuning_transfer import launches

from .audit_pair_trial import require
from .refine_return_windows import load


def entry(a, b, c, d, radius):
    """First interior sample against one straight, parameterized from a to b."""
    dx, dy = b[0] - a[0], b[1] - a[1]

    def distance(t):
        return _pt_seg_dist(a[0] + t * dx, a[1] + t * dy, *c, *d)[0]

    # The minimum of the convex distance is at an endpoint, at an
    # endpoint projection, or at the intersection of the supporting lines.
    if distance(0) < radius - 1e-9:
        return 0.0
    samples = [1.0, *(_pt_seg_dist(*p, *a, *b)[1] for p in (c, d))]
    u, v = d[0] - c[0], d[1] - c[1]
    det = dx * v - dy * u
    if det:
        t = ((c[0] - a[0]) * v - (c[1] - a[1]) * u) / det
        if 0 < t < 1:
            samples.append(t)
    hi = min(samples, key=distance)
    if distance(hi) > radius - 1e-9:
        return math.inf
    lo = 0.0
    for _ in range(48):
        mid = (lo + hi) / 2
        if distance(mid) < radius:
            hi = mid
        else:
            lo = mid
    return hi * math.hypot(dx, dy)


def _first(chain, opposite, radius):
    distance = 0.0
    for a, b in chain:
        h = min((entry(a, b, c, d, radius) for c, d in opposite), default=math.inf)
        if math.isfinite(h):
            return distance + h
        distance += math.dist(a, b)
    return distance


def measure(board, dp):
    wires = defaultdict(list)
    for s in board.segs:
        if s.net in (dp["p"], dp["n"]):
            require(s.scale == 1 and s.arc < 0 and s.length > 0, "Expected straight segments")
            wires[s.net, s.layer].append(((s.x1, s.y1), (s.x2, s.y2)))
    pitch = dp["width_mil"] + dp["gap_mil"]
    holes = {(v.net, (v.x, v.y)) for v in board.vias}
    measured = {}
    for (net, layer), edges in wires.items():
        graph = defaultdict(list)
        for a, b in edges:
            graph[a].append(b)
            graph[b].append(a)
        opposite = wires.get((dp["n"] if dp["p"] == net else dp["p"], layer), [])
        for start, adjacent in graph.items():
            if len(adjacent) != 1 or (net, start) in holes:
                continue
            chain = [(start, adjacent[0])]
            while len(chain) <= len(edges):
                a, b = chain[-1]
                if (net, b) in holes or len(graph[b]) == 1:
                    break
                require(len(graph[b]) == 2 and graph[b][0] != graph[b][1], "Ambiguous launch")
                chain.append((b, next(p for p in graph[b] if p != a)))
            require(len(chain) <= len(edges), "Cycle in launch")
            measured[net, start] = tuple(
                _first(chain, opposite, r) for r in (pitch + 0.5, 2 * pitch, 2 * pitch + 4)
            )
    reference = launches(board, dp)
    require(
        measured.keys() == reference.keys()
        and len(measured) == 4
        and all(
            abs(u - v) <= 1e-6 for k in measured for u, v in zip(measured[k], reference[k], strict=True)
        ),
        "Independent breakout distance mismatch",
    )
    return measured


def review(before, after, report):
    require(report["plan"]["protect_launches"], "Missing terminal protection")
    a, b = (load(folder, report["reference_gap"]) for folder in (before, after))
    definitions = {d["name"]: d for d in a.diff_pairs}
    rows = []
    for g in report["plan"]["groups"]:
        d = definitions[g["pair"]]
        old, new = (measure(board, d) for board in (a, b))
        require(old.keys() == new.keys(), "Changed terminals")
        for (net, pt), values in sorted(old.items()):
            now = new[net, pt]
            require(all(y <= x + 1e-6 for x, y in zip(values, now, strict=True)), "Later first approach")
            rows.append({"pair": d["name"], "net": net, "at": pt, "old_mil": values, "new_mil": now})
    return rows
