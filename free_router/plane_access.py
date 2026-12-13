"""Diagnostic continuity of a DSN plane after regenerating routes and via clearances.

A grid point represents modelled solid copper. This does not model thermal
reliefs, the bore of a plated pad or regenerated editor fill polygons.
"""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

from .explicit_graph import contact_groups
from .layout_relief import source_text
from .route_returns import _fills
from .si import PlaneMap, _in_poly, pour_shapes


def _largest(mask):
    """Label horizontal runs, joining only overlapping runs in adjacent rows."""
    if mask.ndim != 2 or not mask.size:
        raise ValueError("Empty plane grid")
    runs, parents, previous = [], [], []

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for y, row in enumerate(mask):
        spans = np.flatnonzero(np.diff(row.astype(np.int8), prepend=0, append=0)).reshape(-1, 2)
        current = []
        j = 0
        for left, right in spans:
            i = len(parents)
            parents.append(i)
            while j < len(previous) and previous[j][1] <= left:
                j += 1
            k = j
            while k < len(previous) and previous[k][0] < right:
                parents[root(previous[k][2])] = root(i)
                k += 1
            current.append((left, right, i))
            runs.append((y, left, right))
        previous = current
    if not runs:
        raise ValueError("Empty plane copper")
    counts = Counter()
    for i, (_, left, right) in enumerate(runs):
        counts[root(i)] += int(right - left)
    main, area = counts.most_common(1)[0]
    connected = np.zeros_like(mask, dtype=bool)
    for i, (y, left, right) in enumerate(runs):
        if root(i) == main:
            connected[y, left:right] = True
    return connected, dict(regions=len(counts), main_cells=area, other_cells=sum(counts.values()) - area)


def _layer(board, net, layer, boundary, windows, cell, clear):
    pm = PlaneMap(
        board, dict(si_cell_mil=cell, si_plane_clear_mil=clear), [dict(net=net, layer=layer, poly=boundary[1])]
    )
    mask = pm.layers[layer] == pm.idx[net]
    for (x, y, u, v), poly in windows:
        i, j = pm._span(x, u, 0)
        k, l = pm._span(y, v, 1)
        if j > i and l > k:
            mask[k:l, i:j] &= ~_in_poly(*pm._centres(i, j, k, l), poly)
    main, stats = _largest(mask)
    stats.update(windows=len(windows), vias=0, through_pads=0, unreached=[])

    def check(kind, key, x, y):
        stats[kind] += 1
        i, j = math.floor((x - pm.x0) / cell), math.floor((y - pm.y0) / cell)
        if not (0 <= j < pm.ny and 0 <= i < pm.nx and main[j, i]):
            stats["unreached"].append(dict(key=key, xy_mil=(x, y)))

    for i, via in enumerate(board.vias):
        if via.net == net:
            check("vias", "via:" + str(i), via.x, via.y)
    for p in board.nets().get(net, ()):
        if p.through:
            check("through_pads", p.key, p.x, p.y)
    return stats


def assess(board, net, cell=2.0):
    """Require a single declared plane shell per layer, retaining all original cutouts."""
    if not math.isfinite(cell) or cell <= 0:
        raise ValueError("Positive finite plane grid required")
    x, y, u, v = board.outline
    if math.ceil((u - x) / cell) * math.ceil((v - y) / cell) > 8_000_000:
        raise ValueError("Plane grid exceeds cell limit")
    layers = board.planes.get(net, ())
    if not layers or any(p["net"] != net and p["layer"] in layers for p in pour_shapes(board)):
        raise ValueError("Need dedicated plane layers")
    fills = _fills(source_text(board), net, tuple(board.source["dsn_to_board_offset"]))
    if any(len(fills.get(layer, ())) != 1 for layer in layers):
        raise ValueError("Need one DSN plane shell per layer")
    objects = contact_groups(board, {net}).get(net, [])
    if not objects:
        raise ValueError("Plane has no explicit copper")
    unsupported = [g for g in objects if not g["through_pad"] and not g["via_count"]]
    cfg = board.source.get("spec", {}).get("net_rules", {}).get(net, {})
    clear = max(board.rules.clearance_of(net), cfg.get("clearance", 0))
    feedback = board.source.get("plane_feedback", {})
    if net == feedback.get("net"):
        clear = max(clear, feedback["clearance_mil"])
    result = {layer: _layer(board, net, layer, *fills[layer][0], cell, clear) for layer in layers}
    return dict(
        cell_mil=cell,
        clearance_mil=clear,
        groups=len(objects),
        missing_access=unsupported,
        layers=result,
        model_connected=not unsupported
        and all(not g["unreached"] and g["vias"] + g["through_pads"] for g in result.values()),
        scope="Four-neighbour grid at plated centres using solid pads, DSN shells, original windows and current foreign copper. Editor repour pending.",
    )
