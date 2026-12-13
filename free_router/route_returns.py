"""Place local return stitches and verify the result against the modelled planes."""

from __future__ import annotations

import math
from dataclasses import replace
from functools import lru_cache
from itertools import combinations
from pathlib import Path

import numpy as np

from . import critical
from .copper import _point_in_polygon, _polygon_edges, _pt_seg_dist
from .io_easyeda import _dsn_layer
from .model import Via, is_gnd
from .si import PlaneMap, return_via_subset, run_si
from .spacing import SpacingIndex
from .via_relief import hole, inside


@lru_cache(maxsize=4)
def _fills(raw, net, origin):
    """Keep the exported plane voids even after a reroute removes their old via."""
    root = critical._pcb(critical._tree(raw))
    scale = critical._dsn_unit_mil(root)

    def contour(poly):
        atoms = poly.atoms()
        coords = [float(v[0]) * scale for v in atoms[3:]]
        if len(coords) < 6 or len(coords) % 2 or float(atoms[2][0]) != 0:
            raise ValueError("Expected zero-width plane polygons for return checks")
        pts = [(x + origin[0], y + origin[1]) for x, y in zip(coords[::2], coords[1::2])]
        xs, ys = zip(*pts)
        return (min(xs), min(ys), max(xs), max(ys)), pts

    fills = {}
    for struct in root.kids("structure"):
        for plane in struct.kids("plane"):
            if plane.atoms()[1][0].strip('"') != net:
                continue
            if len(plane.kids("polygon")) != 1:
                raise ValueError("Unsupported plane boundary for return via")
            poly = plane.kids("polygon")[0]
            layer = _dsn_layer(poly.atoms()[1][0].strip('"'))
            voids = []
            for window in plane.kids("window"):
                if len(window.kids()) != 1 or not window.kids("polygon"):
                    raise ValueError("Unsupported plane opening for return via")
                voids.append(contour(window.kids()[0]))
            fills.setdefault(layer, []).append((contour(poly), voids))
    return fills


def _annulus(fills, layers, site, r):
    if fills and not set(layers) <= fills.keys():
        return False

    def covers(contour, opening):
        (a, b, c, d), pts = contour
        x, y = site
        if not a - r <= x <= c + r or not b - r <= y <= d + r:
            return opening
        return _point_in_polygon(x, y, pts) != opening and all(
            _pt_seg_dist(x, y, *p, *q)[0] > r for p, q in _polygon_edges(pts)
        )

    return all(
        any(covers(shell, False) and all(covers(v, True) for v in voids) for shell, voids in fills[l])
        for l in layers
        if fills
    )


def _covered(pm, net, layers, site, radius):
    # Require the entire via annulus and a one-cell guard inside the
    # estimated pour. Actual editor fills still require separate readback.
    x, y = site
    count = math.ceil(radius / pm.cell) + 1
    g = np.arange(-count, count + 1) * pm.cell
    a, b = np.meshgrid(g, g)
    mask = a * a + b * b <= (radius + pm.cell) ** 2
    return all(np.all(pm.at(layer, x + a[mask], y + b[mask]) == pm.idx[net]) for layer in layers)


def stitch(board, si, names, locked, size):
    missing = [p for p in si["return_paths"] if p["net"] in names and p["missing"]]
    if not missing:
        return board, si, []
    nets = {n for p in missing for n in p["plane_nets"]}
    if len(nets) != 1 or not size or any(p["need"] != "via" for p in missing):
        raise ValueError("Return path requires different reference nets or a known drill")
    (net,) = nets
    layers = set(board.planes.get(net, ()))
    if net in locked or not is_gnd(net) or len(layers) < 2:
        raise ValueError("Missing unlocked shared reference planes")
    pm = PlaneMap(board, si["config"])
    if net not in pm.idx:
        raise ValueError("No ground copper in model")
    index = SpacingIndex(board, octagonal_vias=True)
    fills = (
        _fills(
            Path(board.source["dsn"]).read_text(encoding="utf-8-sig"),
            net,
            tuple(board.source["dsn_to_board_offset"]),
        )
        if board.source.get("dsn")
        else {}
    )
    d, drill = size
    gap = max(board.rules.clearance_of(net), index.gaps.get(("Via", "Via"), 0))
    separation = d + gap + 0.5
    pts = [tuple(p["at"]) for p in missing]
    centers = pts + [
        ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
        for p, q in combinations(pts, 2)
        if math.dist(p, q) < 4 * separation
    ]
    positions = set()
    for center in centers:
        for scale in (1.1, 1.45, 2, 2.65, 3.5):
            for k in range(16):
                unit = math.cos(k * math.pi / 8), math.sin(k * math.pi / 8)
                positions.add(tuple(round(v + s * separation * scale, 4) for v, s in zip(center, unit)))

    def key(pt):
        within = [math.dist(pt, p["at"]) for p in missing if math.dist(pt, p["at"]) <= p["limit_mil"]]
        return (-len(within), max(within, default=math.inf), sum(within), pt)

    def select(sites):
        chosen = []
        for pt in sorted(sites, key=key):
            if key(pt)[0] == 0:
                break
            if any(math.dist(pt, q) < separation for q in chosen):
                continue
            # Check even same-net holes, pads and traces. These must be isolated stitches.
            copper = hole(Via(net, *pt, d, drill))
            if not index.plane_guard:
                copper = replace(copper, net="")
            if not inside(board, copper) or index.blocker(copper, gap, include_same=True):
                continue
            if not _covered(pm, net, layers, pt, d / 2) or not _annulus(fills, layers, pt, d / 2):
                continue
            chosen.append(pt)
            if len(chosen) >= 128:
                break
        return [chosen[i] for i in return_via_subset(missing, chosen, net, layers)]

    try:
        selected = select(positions)
    except ValueError:
        # Sample an entire return disk when the original angular grid
        # misses a narrow pocket between unrelated pads and copper.
        for need in missing:
            radius = need["limit_mil"]
            spacing = max(pm.cell, radius / 24)
            count = math.floor(radius / spacing)
            for i in range(-count, count + 1):
                for j in range(-count, count + 1):
                    if math.hypot(i, j) * spacing <= radius:
                        positions.add(tuple(round(x + s * spacing, 4) for x, s in zip(need["at"], (i, j))))
        selected = select(positions)
    extra = [Via(net, *point, d, drill) for point in selected]
    candidate = replace(board, vias=board.vias + extra)
    current = run_si(candidate)
    if any(p["missing"] and p["net"] in names for p in current["return_paths"]):
        raise ValueError("Uncovered paired transition")
    return (
        candidate,
        current,
        [dict(net=v.net, reason="stitch", after=[v.x, v.y], planes=sorted(layers)) for v in extra],
    )
