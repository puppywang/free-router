"""Air-wire (ratsnest) crossings, attributed to components.

Crossing air-wires are the cheapest placement-level predictor of vias and detours:
two nets that cross must change layer or walk around each other. A crossing between
two nets running between the same pair of components ("twisted bundle") usually means
one of the two parts should be rotated / mirrored or its pins swapped.
"""
from __future__ import annotations

from collections import Counter, defaultdict

import numpy as np

from .congestion import mst_edges, routing_nets
from .model import Board


def airwires(board: Board, nets: dict | None = None):
    """[(net, padA, padB)] — MST per routing net."""
    out = []
    for net, pads in (nets if nets is not None else routing_nets(board)).items():
        for i, j, _ in mst_edges([(p.x, p.y) for p in pads]):
            out.append((net, pads[i], pads[j]))
    return out


def _cross_matrix(A, B=None):
    """A: (n, 4), B: (m, 4) arrays of segments [x1, y1, x2, y2] (B defaults to A).
    Returns boolean (n, m) proper-intersection matrix."""
    B = A if B is None else B
    p, q = A[:, None, :2], A[:, None, 2:]
    r, s = B[None, :, :2], B[None, :, 2:]

    def orient(a, b, c):
        return (b[..., 0] - a[..., 0]) * (c[..., 1] - a[..., 1]) - (b[..., 1] - a[..., 1]) * (c[..., 0] - a[..., 0])

    o1, o2 = orient(p, q, r), orient(p, q, s)
    o3, o4 = orient(r, s, p), orient(r, s, q)
    eps = 1e-6
    return (o1 * o2 < -eps) & (o3 * o4 < -eps)


def crossings(board: Board, wires=None):
    wires = airwires(board) if wires is None else wires
    if len(wires) < 2:
        return []
    A = np.array([[a.x, a.y, b.x, b.y] for _, a, b in wires], dtype=float)
    M = _cross_matrix(A)
    iu = np.argwhere(np.triu(M, 1))
    out = []
    for i, j in iu:
        ni, ai, bi = wires[i]
        nj, aj, bj = wires[j]
        if ni == nj:
            continue
        out.append((wires[i], wires[j]))
    return out


def crossing_summary(board: Board, pairs):
    """Per-component crossing counts and twisted bundles."""
    per_comp = Counter()
    bundles = defaultdict(list)  # (compA, compB) -> [(netX, netY)]
    for (n1, a1, b1), (n2, a2, b2) in pairs:
        comps = {a1.comp, b1.comp, a2.comp, b2.comp}
        for c in comps:
            per_comp[c] += 1
        k1 = tuple(sorted((a1.comp, b1.comp)))
        k2 = tuple(sorted((a2.comp, b2.comp)))
        if k1 == k2 and k1[0] != k1[1]:
            bundles[k1].append((n1, n2))
    return per_comp, dict(bundles)


def count_crossings(board: Board) -> int:
    return len(crossings(board))
