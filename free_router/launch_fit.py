"""Bound the trace length from each terminal to the first same-layer pair contact."""

from __future__ import annotations

from itertools import pairwise

import numpy as np

from .copper import _pt_seg_dist
from .link_job import require
from .paired_bends import chains
from .phase import _ends
from .refine import pair_nets
from .tuning_transfer import launches


def _rows(run, opposite, radius, model):
    """At fixed distance along the leg, keep the first contact moving inward.

    Changes in distance along the preceding bends move the sample backwards
    on its segment. Project relative motion onto the boundary normal and add
    a small reserve for transverse travel. This guides the LP only. A bend
    may leave the sampled segment, so verify actual contact intervals later.
    """
    from .transition_balance import _windows

    cost, _, _, free, copper, _ = model
    zero = np.zeros((2, len(cost)))
    prefix = zero[0].copy()
    for i, (a, b) in zip(run.ids, pairwise(run.points), strict=True):
        s = copper[i]
        u, v = (free.get((s.net, pt), zero) for pt in (a, b))
        axis = np.subtract(b, a) / s.length
        windows = list(_windows(s, opposite, radius))
        if not windows:
            prefix += axis @ (v - u)
            continue
        if a == _ends(s)[0]:
            h, t = windows[0][:2]
        else:
            h, t = s.length - windows[-1][2], windows[-1][-1]
        if h <= 1e-6:
            return
        x = a + axis * h
        c, d = _ends(t)
        _, k = _pt_seg_dist(*x, *c, *d)
        normal = x - (c + np.subtract(d, c) * k)
        left, right = (free.get((t.net, p), zero) for p in (c, d))
        shift = u - (1 - k) * left - k * right
        row = normal @ shift - float(normal @ axis) * prefix
        if abs(normal @ axis) > 1e-6 and np.linalg.norm(row) > 1e-8:
            tangent = np.array([-normal[1], normal[0]]) @ (shift - np.outer(axis, prefix))
            for sign in (-1, 1):
                yield (row + sign * 0.05 * tangent) / radius, 0.0
        return


def constrain(board, dp, model):
    _, _, limits, _, copper, _ = model
    pitch = dp["width_mil"] + dp["gap_mil"]
    holes = {(h.x, h.y) for h in board.vias}
    for run in chains(board, pair_nets(dp)):
        if run.points[0] in holes:
            continue
        opposite = [s for s in copper.values() if s.net != run.line.net and s.layer == run.line.layer]
        for r in (pitch + 0.5, 2 * pitch, 2 * pitch + 4):
            limits.extend(_rows(run, opposite, r, model))


def check(before, after, dp):
    old, new = (launches(b, dp) for b in (before, after))
    require(old.keys() == new.keys() and len(old) == 4, "Missing differential terminal")
    require(
        all(b <= a + 1e-6 for k in old for a, b in zip(old[k], new[k], strict=True)),
        "Longer uncoupled breakout",
    )
