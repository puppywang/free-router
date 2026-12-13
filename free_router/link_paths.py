"""Independent centreline paths through an inline protection part and two series resistors."""

from __future__ import annotations

import math
from collections import defaultdict

from .refine import pair_nets


def _tree(board, name, layer="Top"):
    adj = defaultdict(list)
    count = 0
    for s in board.segs:
        if s.net != name:
            continue
        if s.layer != layer or s.length <= 0 or s.arc >= 0:
            raise ValueError("Expected planar straight copper")
        u, v = (s.x1, s.y1), (s.x2, s.y2)
        adj[u].append(v)
        adj[v].append(u)
        count += 1
    if not count or len(adj) != count + 1 or any(v.net == name for v in board.vias):
        raise ValueError("Missing, cyclic or nonplanar link")
    pads = {}
    for pad in board.nets()[name]:
        if not pad.on(layer):
            raise ValueError("Terminal absent on the selected layer")
        near = [pt for pt in adj if math.hypot(pt[0] - pad.x, pt[1] - pad.y) <= 0.101]
        if len(near) != 1 or pad.key in pads:
            raise ValueError("No unique vertex at " + pad.key)
        pads[pad.key] = near[0]
    if len(set(pads.values())) != len(pads) or any(
        p not in pads.values() and len(v) == 1 for p, v in adj.items()
    ):
        raise ValueError("Dangling or repeated link terminal")

    def path(start, end, through=None):
        dist = {}
        visits = {}
        stack = [(pads[start], 0.0, False)]
        while stack:
            pt, cost, inline = stack.pop()
            if pt in dist:
                continue
            dist[pt] = cost
            visits[pt] = inline or through is None or pads[through] == pt
            stack.extend((q, cost + math.dist(pt, q), visits[pt]) for q in adj[pt] if q not in dist)
        if len(dist) != len(adj) or not visits[pads[end]]:
            raise ValueError("Disconnected path or protection bypass")
        return dist[pads[end]] * 0.0254

    return path


def measure(board, link):
    """Measure every straight segment up to the actual terminal vertex, including in-pad runs."""
    host = []
    outside = []
    for i, (a, b, ref) in enumerate(zip(pair_nets(link.inner), pair_nets(link.outer), link.series)):
        inner = _tree(board, a)
        outer = _tree(board, b)

        def pin(net, component):
            (p,) = [p.key for p in board.nets()[net] if p.comp == component]
            return p

        host.append(inner(pin(a, link.controller), pin(a, ref)))
        row = sorted(
            (p for p in board.nets()[b] if p.comp == link.connector),
            key=lambda p: link.local(p)[1],
            reverse=bool(i),
        )
        if len(row) != 2:
            raise ValueError("Missing mirrored contacts")
        outside.append([(p.key, outer(pin(b, ref), p.key, pin(b, link.clamp))) for p in row])
    if abs(host[0] - host[1]) > link.inner["max_skew_mm"] + 1e-7:
        raise ValueError("Series centreline skew")
    result = []
    for p, n in zip(*outside):
        legs = []
        for base, (terminal, mm) in zip(host, (p, n)):
            legs.append(dict(terminal=terminal, host_mm=base, outer_mm=mm, total_mm=base + mm))
        skew = abs(legs[0]["total_mm"] - legs[1]["total_mm"])
        if max(abs(p[1] - n[1]), skew) > link.outer["max_skew_mm"] + 1e-7:
            raise ValueError("Full-channel centreline skew")
        result.append(dict(p=legs[0], n=legs[1], skew_mm=skew))
    return result
