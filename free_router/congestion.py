"""Congestion maps.

* RUDY (Rectangular Uniform wire DensitY) – pre-route demand estimate from net bounding boxes,
  plus a pin-density term. Works on any placement, no routing needed; this is also the
  proxy used by the what-if evaluator.
* Routed density – actual copper usage per cell (tracks + vias), when tracks are present.

All maps are utilisation ratios: demand / capacity, aggregated over routing layers.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .model import Board


@dataclass
class Grid:
    x0: float
    y0: float
    cell: float
    nx: int
    ny: int

    @classmethod
    def for_board(cls, board: Board, cell: float) -> "Grid":
        x0, y0, x1, y1 = board.outline
        return cls(x0, y0, cell, max(1, math.ceil((x1 - x0) / cell)), max(1, math.ceil((y1 - y0) / cell)))

    def zeros(self):
        return np.zeros((self.ny, self.nx))

    def idx(self, x, y):
        return (min(self.ny - 1, max(0, int((y - self.y0) // self.cell))),
                min(self.nx - 1, max(0, int((x - self.x0) // self.cell))))

    def cell_rect(self, iy, ix):
        return (self.x0 + ix * self.cell, self.y0 + iy * self.cell,
                self.x0 + (ix + 1) * self.cell, self.y0 + (iy + 1) * self.cell)

    def patch(self, r, value_per_area):
        """Sparse form of add_rect: (iy0, iy1, ix0, ix1, block) or None if r misses the grid."""
        x0, y0, x1, y1 = r
        if x1 <= x0 or y1 <= y0:
            return None
        c = self.cell
        ix0 = max(0, int((x0 - self.x0) // c))
        ix1 = min(self.nx - 1, int((x1 - self.x0) // c))
        iy0 = max(0, int((y0 - self.y0) // c))
        iy1 = min(self.ny - 1, int((y1 - self.y0) // c))
        if ix1 < ix0 or iy1 < iy0:
            return None
        if ix0 == ix1 and iy0 == iy1:  # common case for pads: one cell
            ox = min(self.x0 + (ix0 + 1) * c, x1) - max(self.x0 + ix0 * c, x0)
            oy = min(self.y0 + (iy0 + 1) * c, y1) - max(self.y0 + iy0 * c, y0)
            return iy0, iy1, ix0, ix1, np.array([[value_per_area * max(ox, 0.0) * max(oy, 0.0) / (c * c)]])
        xs = self.x0 + np.arange(ix0, ix1 + 2) * c
        ys = self.y0 + np.arange(iy0, iy1 + 2) * c
        ox = np.maximum(np.minimum(xs[1:], x1) - np.maximum(xs[:-1], x0), 0.0)
        oy = np.maximum(np.minimum(ys[1:], y1) - np.maximum(ys[:-1], y0), 0.0)
        return iy0, iy1, ix0, ix1, (value_per_area / (c * c)) * np.outer(oy, ox)

    def add_rect(self, m, r, value_per_area):
        """Add value_per_area * overlap_area / cell_area to every cell overlapping rect r."""
        p = self.patch(r, value_per_area)
        if p is not None:
            m[p[0]:p[1] + 1, p[2]:p[3] + 1] += p[4]

    @staticmethod
    def apply(m, patches, sign=1.0):
        for iy0, iy1, ix0, ix1, a in patches:
            m[iy0:iy1 + 1, ix0:ix1 + 1] += sign * a


def mst_edges(pts):
    """Prim's MST over 2-D points (list of (x, y)); returns [(i, j, length)]."""
    n = len(pts)
    if n < 2:
        return []
    if n == 2:
        return [(0, 1, math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]))]
    P = np.asarray(pts, dtype=float)
    inside = np.zeros(n, bool)
    inside[0] = True
    d = np.hypot(P[:, 0] - P[0, 0], P[:, 1] - P[0, 1])
    parent = np.zeros(n, int)
    edges = []
    for _ in range(n - 1):
        dd = np.where(inside, np.inf, d)
        j = int(np.argmin(dd))
        edges.append((int(parent[j]), j, float(dd[j])))
        inside[j] = True
        nd = np.hypot(P[:, 0] - P[j, 0], P[:, 1] - P[j, 1])
        upd = nd < d
        parent[upd] = j
        d = np.minimum(d, nd)
    return edges


def routing_nets(board: Board) -> dict:
    """Nets that need signal routing (>=2 pads, not a plane net)."""
    return {n: ps for n, ps in board.nets().items() if len(ps) >= 2 and not board.is_plane_net(n)}


def layer_capacity(board: Board, plane_factor: float) -> dict:
    caps = {}
    for lay in board.layers:
        caps[lay] = plane_factor if any(lay in ls for ls in board.planes.values()) else 1.0
    return caps


def net_demand_rect(board: Board, net: str, pads, cell: float, mst_len: float | None = None):
    """(rect, wire_area) for the RUDY term of one net."""
    xs = [p.x for p in pads]
    ys = [p.y for p in pads]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    length = mst_len if mst_len is not None else sum(e[2] for e in mst_edges([(p.x, p.y) for p in pads]))
    length = max(length, (x1 - x0) + (y1 - y0) if len(pads) == 2 else length)
    # give degenerate boxes a minimum width of one routing pitch band
    half_min = max(cell / 2, board.rules.pitch_of(net))
    if x1 - x0 < 2 * half_min:
        c = (x0 + x1) / 2
        x0, x1 = c - half_min, c + half_min
    if y1 - y0 < 2 * half_min:
        c = (y0 + y1) / 2
        y0, y1 = c - half_min, c + half_min
    return (x0, y0, x1, y1), length * board.rules.pitch_of(net)


def rudy_map(board: Board, grid: Grid, plane_factor: float = 0.35, pin_weight: float = 1.0, per_net: bool = False):
    """Returns (utilisation map, capacity map, {net: demand map} if per_net)."""
    demand = grid.zeros()
    nets_maps = {}
    for net, pads in routing_nets(board).items():
        rect, area = net_demand_rect(board, net, pads, grid.cell)
        rect_area = (rect[2] - rect[0]) * (rect[3] - rect[1])
        if per_net:
            m = grid.zeros()
            grid.add_rect(m, rect, area / rect_area)
            nets_maps[net] = m
            demand += m
        else:
            grid.add_rect(demand, rect, area / rect_area)
    # pin term: every routed pin consumes local escape resources (one pitch-square per pin)
    if pin_weight:
        for net, pads in routing_nets(board).items():
            pitch = board.rules.pitch_of(net)
            for p in pads:
                r = (p.x - pitch, p.y - pitch, p.x + pitch, p.y + pitch)
                grid.add_rect(demand, r, pin_weight * pitch * pitch * 2 / (4 * pitch * pitch))
    cap = capacity_map(board, grid, plane_factor)
    util = demand / np.maximum(cap, 1e-6)
    return util, cap, nets_maps


def capacity_map(board: Board, grid: Grid, plane_factor: float = 0.35):
    """Routable area fraction per cell, summed over layers (1.0 = one fully free layer)."""
    caps = layer_capacity(board, plane_factor)
    total = grid.zeros() + sum(caps.values())
    x0, y0, x1, y1 = board.outline
    # pads block their layer(s)
    block = grid.zeros()
    for p in board.pads:
        lays = board.layers if p.through else [l for l in p.layers if l in caps]
        f = sum(caps[l] for l in lays)
        grid.add_rect(block, p.rect(board.rules.clearance), f)
    total = np.maximum(total - block, 0.25 * total)  # a pin field is never fully closed (vias, necking)
    # cells partly outside the outline
    inside = grid.zeros()
    grid.add_rect(inside, (x0, y0, x1, y1), 1.0)
    return total * np.clip(inside, 0, 1)


def routed_map(board: Board, grid: Grid, plane_factor: float = 0.35):
    """Actual copper utilisation from routed tracks and vias (signal nets on plane layers count fully)."""
    used = grid.zeros()
    for s in board.segs:
        if board.is_plane_net(s.net) and s.layer in board.planes.get(s.net, []):
            continue
        pitch = s.w + board.rules.clearance_of(s.net)
        n = max(1, int(s.length / (grid.cell / 4)))
        step = s.length / n
        for k in range(n):
            t = (k + 0.5) / n
            x, y = s.x1 + t * (s.x2 - s.x1), s.y1 + t * (s.y2 - s.y1)
            iy, ix = grid.idx(x, y)
            used[iy, ix] += step * pitch / (grid.cell * grid.cell)
    nlay = len(board.layers)
    for v in board.vias:
        a = (v.d + board.rules.clearance) ** 2 / (grid.cell * grid.cell)
        iy, ix = grid.idx(v.x, v.y)
        used[iy, ix] += a * nlay
    cap = capacity_map(board, grid, plane_factor)
    return used / np.maximum(cap, 1e-6), cap


def hotspots(util, grid: Grid, thr: float, min_cells: int = 2):
    """Connected (8-neighbour) regions with util >= thr. Returns list of dicts sorted by overflow."""
    hot = util >= thr
    seen = np.zeros_like(hot)
    out = []
    ny, nx = hot.shape
    for iy in range(ny):
        for ix in range(nx):
            if not hot[iy, ix] or seen[iy, ix]:
                continue
            cells, stack = [], [(iy, ix)]
            seen[iy, ix] = True
            while stack:
                y, x = stack.pop()
                cells.append((y, x))
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        yy, xx = y + dy, x + dx
                        if 0 <= yy < ny and 0 <= xx < nx and hot[yy, xx] and not seen[yy, xx]:
                            seen[yy, xx] = True
                            stack.append((yy, xx))
            if len(cells) < min_cells:
                continue
            ys = [c[0] for c in cells]
            xs = [c[1] for c in cells]
            vals = np.array([util[c] for c in cells])
            r0 = grid.cell_rect(min(ys), min(xs))
            r1 = grid.cell_rect(max(ys), max(xs))
            out.append({"cells": cells, "rect": (r0[0], r0[1], r1[2], r1[3]), "peak": float(vals.max()),
                        "mean": float(vals.mean()), "overflow": float(np.clip(vals - thr, 0, None).sum())})
    out.sort(key=lambda h: -h["overflow"] - 0.01 * len(h["cells"]))
    return out


def total_overflow(util, thr: float = 1.0) -> float:
    return float(np.clip(util - thr, 0, None).sum())
