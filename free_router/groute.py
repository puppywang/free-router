"""Global router: negotiated-congestion (PathFinder-style) routing on a gcell grid.

Model
-----
* Grid of gcells (default 50 mil) × copper layers. Wire edges join 4-neighbour gcells on one layer;
  via edges join the same gcell on adjacent layers.
* Edge capacity = tracks that fit across the gcell boundary (cell / default pitch), reduced by pad blockage on
  that layer, scaled down on plane layers, floored in pin cells so every pin can escape.
  Via capacity per gcell = (cell / via pitch)^2, reduced by blockage; plane-net SMD pads pre-load one via each.
* A net is routed as a tree: pins are joined one at a time (Prim order) by A* from the new pin to the existing tree.
  Wide nets occupy proportionally more capacity (weight = net pitch / default pitch).
* Negotiation: cost = (base + history) * (1 + pres * over), only nets touching overflowed edges are re-routed,
  pres grows geometrically, history accumulates overflow.

Results: per-net wirelength / vias / overflowed edges, total overflow, congestion maps, and an incremental what-if
(`evaluate_moves`) that re-routes only nets on moved components.

Performance: state lives in numpy arrays; A* runs in the optional native core (free_router/native, C via ctypes)
and falls back to an identical pure-Python search. A what-if updates capacity only for the moved parts' pads and
rebuilds only the nets on them.
"""
from __future__ import annotations

import heapq
import math
import time

import numpy as np

from . import native
from .congestion import Grid, mst_edges, routing_nets
from .model import Board

MIL2MM = 0.0254


class GlobalRouter:
    def __init__(self, board: Board, cell: float = 50.0, via_cost: float = 4.0, plane_cost: float = 2.5,
                 plane_factor: float = 0.35, margin: int = 8, max_iters: int = 30, pres0: float = 0.6,
                 pres_mult: float = 1.6, hist_fac: float = 0.8, blk_factor: float = 0.85,
                 wrong_way: float = 2.5, layer_dirs: dict | None = None, use_native: bool | None = None):
        self.b = board
        self.cfg = dict(cell=cell, via_cost=via_cost, plane_cost=plane_cost, plane_factor=plane_factor, margin=margin,
                        max_iters=max_iters, pres0=pres0, pres_mult=pres_mult, hist_fac=hist_fac, blk_factor=blk_factor,
                        wrong_way=wrong_way)
        self.grid = Grid.for_board(board, cell)
        self.nx, self.ny = self.grid.nx, self.grid.ny
        self.layers = list(board.layers)
        self.L = len(self.layers)
        self.plane_layers = {l for ls in board.planes.values() for l in ls}
        # preferred routing direction per layer (alternating H/V); wrong-way wiring costs `wrong_way` x.
        # Without it a global router lets two nets cross on one layer for free and under-counts vias.
        self.layer_dirs = dict(layer_dirs or {l: ("H" if i % 2 == 0 else "V") for i, l in enumerate(self.layers)})
        base = [self.cfg["plane_cost"] if l in self.plane_layers else 1.0 for l in self.layers]
        self.lcH = [b * (1.0 if self.layer_dirs.get(l, "H") == "H" else wrong_way) for b, l in zip(base, self.layers)]
        self.lcV = [b * (1.0 if self.layer_dirs.get(l, "V") == "V" else wrong_way) for b, l in zip(base, self.layers)]
        self.nH = self.L * self.ny * (self.nx - 1)
        self.nV = self.L * (self.ny - 1) * self.nx
        self.nC = self.ny * self.nx
        self.rnets = routing_nets(board)
        self._init_raw()
        self._cap_from_raw()
        self._build_nets()
        self.pres = pres0
        self.histH, self.histV, self.histC = np.zeros(self.nH), np.zeros(self.nV), np.zeros(self.nC)
        self.occH, self.occV = np.zeros(self.nH), np.zeros(self.nV)
        self.occC = self.base_via.copy()
        self.routes: dict = {}   # net -> {H, V, C (index lists), vias, failed, cells}
        self.stats: dict = {}
        self._base_summary = None
        self.use_native = native.available() if use_native is None else (use_native and native.available())
        self._astar_native = None
        self._bind_native()

    # ------------------------------------------------------------------ setup
    def _arrays(self):
        return {"capH": self.capH, "capV": self.capV, "capC": self.capC, "occH": self.occH, "occV": self.occV,
                "occC": self.occC, "histH": self.histH, "histV": self.histV, "histC": self.histC}

    def _bind_native(self):
        if not self.use_native:
            self._astar_native = None
            return
        if self._astar_native is None:
            self._astar_native = native.AStar(self.L, self.ny, self.nx, self._arrays(), self.lcH, self.lcV,
                                              self.cfg["via_cost"])
        else:
            self._astar_native.rebind(self._arrays())

    def _pad_terms(self, c):
        """Per part: blockage patches [(layer, patch)], routed-pin cells [(layer, iy, ix)], plane fan-out cells."""
        g, b = self.grid, self.b
        clr = b.rules.clearance
        blk, pins, fan = [], [], []
        for p in c.pads:
            lays = range(self.L) if p.through else [i for i, l in enumerate(self.layers) if l in p.layers]
            q = g.patch(p.rect(clr), 1.0)
            if q is not None:
                blk += [(li, q) for li in lays]
            iy, ix = g.idx(p.x, p.y)
            if p.net in self.rnets:
                pins += [(li, iy, ix) for li in lays]
            pl = b.planes.get(p.net)
            if pl and not p.through and not any(l in p.layers for l in pl):
                fan.append((iy, ix))  # each SMD pad of a plane net needs a via to reach its plane
        return blk, pins, fan

    def _apply_terms(self, terms, sign):
        blk, pins, fan = terms
        for li, (iy0, iy1, ix0, ix1, a) in blk:
            self.blk_raw[li, iy0:iy1 + 1, ix0:ix1 + 1] += sign * a
        for li, iy, ix in pins:
            self.pins[li, iy, ix] += sign
        for iy, ix in fan:
            self.base[iy, ix] += sign

    def _init_raw(self):
        L, ny, nx = self.L, self.ny, self.nx
        self.blk_raw = np.zeros((L, ny, nx))
        self.pins = np.zeros((L, ny, nx))
        self.base = np.zeros((ny, nx))
        self.terms = {ref: self._pad_terms(c) for ref, c in self.b.comps.items()}
        for t in self.terms.values():
            self._apply_terms(t, +1)
        inside = self.grid.zeros()
        self.grid.add_rect(inside, self.b.outline, 1.0)
        self.inside = inside >= 0.5

    def _cap_from_raw(self):
        g, cfg = self.grid, self.cfg
        blk = np.clip(self.blk_raw, 0, 1)
        inside = self.inside
        pitch = self.b.rules.pitch_of("")
        tracks = g.cell / pitch
        lf = np.array([cfg["plane_factor"] if l in self.plane_layers else 1.0 for l in self.layers])[:, None, None]
        cc = tracks * (1 - cfg["blk_factor"] * blk) * lf
        capH = (cc[:, :, :-1] + cc[:, :, 1:]) / 2
        capV = (cc[:, :-1, :] + cc[:, 1:, :]) / 2
        # pin cells: every pin gets its own escape channel
        pf = np.minimum(np.maximum(self.pins, 0), tracks)
        capH = np.maximum(capH, np.maximum(pf[:, :, :-1], pf[:, :, 1:]))
        capV = np.maximum(capV, np.maximum(pf[:, :-1, :], pf[:, 1:, :]))
        capH = capH * (inside[None, :, :-1] & inside[None, :, 1:])
        capV = capV * (inside[None, :-1, :] & inside[None, 1:, :])
        via_pitch = 24.0 + self.b.rules.clearance
        vcap = (g.cell / via_pitch) ** 2 * (1 - cfg["blk_factor"] * blk.mean(axis=0))
        vcap = np.where(inside, np.maximum(vcap, 1.0), 0.0)
        self.capH = np.ascontiguousarray(capH.ravel(), dtype=np.float64)
        self.capV = np.ascontiguousarray(capV.ravel(), dtype=np.float64)
        self.capC = np.ascontiguousarray(vcap.ravel(), dtype=np.float64)
        self.blk = blk
        self.base_via = np.ascontiguousarray(np.round(self.base).ravel(), dtype=np.float64)
        self.plane_vias = int(self.base_via.sum())

    def _net_info(self, net, pads):
        g = self.grid
        pins, seen = [], set()
        for p in pads:
            iy, ix = g.idx(p.x, p.y)
            lays = range(self.L) if p.through else [i for i, l in enumerate(self.layers) if l in p.layers]
            acc = tuple(self.node(li, iy, ix) for li in lays)
            if acc and acc not in seen:
                seen.add(acc)
                pins.append((acc, iy, ix, p.comp))
        if len(pins) < 2:
            return None
        order = mst_edges([(ix, iy) for _, iy, ix, _ in pins])
        ys = [q[1] for q in pins]
        xs = [q[2] for q in pins]
        return {"pins": pins, "order": order, "w": max(1.0, self.b.rules.pitch_of(net) / self.b.rules.pitch_of("")),
                "bbox": (min(xs), min(ys), max(xs), max(ys)), "comps": {q[3] for q in pins},
                "mst_cells": sum(abs(pins[i][2] - pins[j][2]) + abs(pins[i][1] - pins[j][1]) for i, j, _ in order)}

    def _build_nets(self):
        self.nets: dict = {}
        for net, pads in self.rnets.items():
            info = self._net_info(net, pads)
            if info:
                self.nets[net] = info

    # ------------------------------------------------------------------ indexing
    def node(self, l, iy, ix):
        return (l * self.ny + iy) * self.nx + ix

    def decode(self, n):
        l, r = divmod(n, self.ny * self.nx)
        iy, ix = divmod(r, self.nx)
        return l, iy, ix

    # ------------------------------------------------------------------ search
    def _astar(self, sources, targets, goal, bbox, w):
        """A* from any source node to any node in `targets` (a set; mirrored in the native target mask)."""
        if self._astar_native is not None:
            return self._astar_native(sources, goal, bbox, w, self.pres)
        return self._astar_py(sources, targets, goal, bbox, w)

    def _astar_py(self, sources, targets, goal, bbox, w):
        """Pure-Python A*. Returns node path (target first) or None. Kept identical to frcore.c."""
        nx, ny, L = self.nx, self.ny, self.L
        nynx = nx * ny
        gx, gy = goal
        x0, y0, x1, y1 = bbox
        capH, capV, capC = memoryview(self.capH), memoryview(self.capV), memoryview(self.capC)
        occH, occV, occC = memoryview(self.occH), memoryview(self.occV), memoryview(self.occC)
        hH, hV, hC = memoryview(self.histH), memoryview(self.histV), memoryview(self.histC)
        pres = self.pres
        via_cost = self.cfg["via_cost"]
        lcH, lcV = self.lcH, self.lcV
        nH1 = nx - 1
        best = {}
        parent = {}
        heap = []
        for s in sources:
            best[s] = 0.0
            parent[s] = -1
            l, r = divmod(s, nynx)
            iy, ix = divmod(r, nx)
            heapq.heappush(heap, (abs(ix - gx) + abs(iy - gy), 0.0, s))
        push, pop = heapq.heappush, heapq.heappop
        while heap:
            f, gc, n = pop(heap)
            if gc > best.get(n, 1e18) + 1e-9:
                continue
            if n in targets:
                path = [n]
                while parent[path[-1]] != -1:
                    path.append(parent[path[-1]])
                return path
            l, r = divmod(n, nynx)
            iy, ix = divmod(r, nx)
            lh, lv = lcH[l], lcV[l]
            if ix < x1:
                e = (l * ny + iy) * nH1 + ix
                cap = capH[e]
                if cap > 0:
                    over = occH[e] + w - cap
                    c = (lh + hH[e]) * (1.0 + pres * over if over > 0 else 1.0)
                    m, ng = n + 1, gc + c
                    if ng < best.get(m, 1e18):
                        best[m] = ng
                        parent[m] = n
                        push(heap, (ng + abs(ix + 1 - gx) + abs(iy - gy), ng, m))
            if ix > x0:
                e = (l * ny + iy) * nH1 + ix - 1
                cap = capH[e]
                if cap > 0:
                    over = occH[e] + w - cap
                    c = (lh + hH[e]) * (1.0 + pres * over if over > 0 else 1.0)
                    m, ng = n - 1, gc + c
                    if ng < best.get(m, 1e18):
                        best[m] = ng
                        parent[m] = n
                        push(heap, (ng + abs(ix - 1 - gx) + abs(iy - gy), ng, m))
            if iy < y1:
                e = (l * (ny - 1) + iy) * nx + ix
                cap = capV[e]
                if cap > 0:
                    over = occV[e] + w - cap
                    c = (lv + hV[e]) * (1.0 + pres * over if over > 0 else 1.0)
                    m, ng = n + nx, gc + c
                    if ng < best.get(m, 1e18):
                        best[m] = ng
                        parent[m] = n
                        push(heap, (ng + abs(ix - gx) + abs(iy + 1 - gy), ng, m))
            if iy > y0:
                e = (l * (ny - 1) + iy - 1) * nx + ix
                cap = capV[e]
                if cap > 0:
                    over = occV[e] + w - cap
                    c = (lv + hV[e]) * (1.0 + pres * over if over > 0 else 1.0)
                    m, ng = n - nx, gc + c
                    if ng < best.get(m, 1e18):
                        best[m] = ng
                        parent[m] = n
                        push(heap, (ng + abs(ix - gx) + abs(iy - 1 - gy), ng, m))
            if L > 1:
                cidx = r
                cap = capC[cidx]
                if cap > 0:
                    over = occC[cidx] + 1 - cap
                    c = (via_cost + hC[cidx]) * (1.0 + pres * over if over > 0 else 1.0)
                    hh = f - gc
                    if l + 1 < L:
                        m, ng = n + nynx, gc + c
                        if ng < best.get(m, 1e18):
                            best[m] = ng
                            parent[m] = n
                            push(heap, (ng + hh, ng, m))
                    if l > 0:
                        m, ng = n - nynx, gc + c
                        if ng < best.get(m, 1e18):
                            best[m] = ng
                            parent[m] = n
                            push(heap, (ng + hh, ng, m))
        return None

    # ------------------------------------------------------------------ net routing
    def _commit(self, net, H, V, C, sign):
        w = self.nets[net]["w"]
        if H:
            self.occH[H] += sign * w
        if V:
            self.occV[V] += sign * w
        if C:
            self.occC[C] += sign

    def ripup(self, net):
        r = self.routes.pop(net, None)
        if r:
            self._commit(net, r["H"], r["V"], r["C"], -1)

    def route_net(self, net):
        info = self.nets[net]
        pins, w = info["pins"], info["w"]
        m = self.cfg["margin"]
        bx0, by0, bx1, by1 = info["bbox"]
        bbox = (max(0, bx0 - m), max(0, by0 - m), min(self.nx - 1, bx1 + m), min(self.ny - 1, by1 + m))
        tree = set(pins[0][0])
        nat = self._astar_native
        if nat is not None:
            nat.target[list(tree)] = 1
        H, V, C = set(), set(), set()
        vias = 0
        failed = []
        nynx = self.nx * self.ny
        try:
            for i, j, _ in info["order"]:
                src, tgt = (pins[j], pins[i])  # pins[i] is already in the tree (Prim order)
                if any(s in tree for s in src[0]):
                    continue
                path = self._astar(src[0], tree, (tgt[2], tgt[1]), bbox, w)
                if path is None:  # retry on the whole board
                    path = self._astar(src[0], tree, (tgt[2], tgt[1]), (0, 0, self.nx - 1, self.ny - 1), w)
                if path is None:
                    failed.append(j)
                    continue
                prev_via = False
                for a, c in zip(path, path[1:]):
                    d = c - a
                    if abs(d) == nynx:
                        C.add(a % nynx)
                        if not prev_via:
                            vias += 1
                        prev_via = True
                        continue
                    prev_via = False
                    la, ra = divmod(a, nynx)
                    ya, xa = divmod(ra, self.nx)
                    if abs(d) == 1:
                        H.add((la * self.ny + ya) * (self.nx - 1) + min(xa, xa + d))
                    else:
                        step = 1 if d > 0 else -1
                        V.add((la * (self.ny - 1) + min(ya, ya + step)) * self.nx + xa)
                tree.update(path)
                if nat is not None:
                    nat.target[path] = 1
        finally:
            if nat is not None:
                nat.target[list(tree)] = 0
        H, V, C = sorted(H), sorted(V), sorted(C)
        self._commit(net, H, V, C, +1)
        self.routes[net] = {"H": H, "V": V, "C": C, "vias": vias, "failed": failed,
                            "cells": len(H) + len(V)}

    # ------------------------------------------------------------------ negotiation
    def overflowed(self):
        oH = np.flatnonzero(self.occH > self.capH + 1e-9).tolist()
        oV = np.flatnonzero(self.occV > self.capV + 1e-9).tolist()
        oC = np.flatnonzero(self.occC > np.maximum(self.capC, self.base_via) + 1e-9).tolist()
        return oH, oV, oC

    def total_overflow(self):
        """Overflow the router could resolve (plane fanout vias above a cell's via capacity are excluded)."""
        s = float(np.maximum(self.occH - self.capH, 0).sum())
        s += float(np.maximum(self.occV - self.capV, 0).sum())
        s += float(np.maximum(self.occC - np.maximum(self.capC, self.base_via), 0).sum())
        return s

    def fanout_overflow(self):
        """Plane-net fanout vias that cannot fit in their gcell: a placement / pin-density problem."""
        return float(np.maximum(self.base_via - self.capC, 0).sum())

    def _nets_on(self, oH, oV, oC, among=None):
        mH = np.zeros(self.nH, bool)
        mV = np.zeros(self.nV, bool)
        mC = np.zeros(self.nC, bool)
        mH[oH] = True
        mV[oV] = True
        mC[oC] = True
        out = []
        for net, r in self.routes.items():
            if among is not None and net not in among:
                continue
            if mH[r["H"]].any() or mV[r["V"]].any() or mC[r["C"]].any():
                out.append(net)
        return out

    def _negotiate(self, iters, among=None):
        hf = self.cfg["hist_fac"]
        done = 0
        for _ in range(iters):
            oH, oV, oC = self.overflowed()
            if not (oH or oV or oC):
                break
            if oH:
                self.histH[oH] += hf * (self.occH[oH] - self.capH[oH])
            if oV:
                self.histV[oV] += hf * (self.occV[oV] - self.capV[oV])
            if oC:
                self.histC[oC] += hf * (self.occC[oC] - self.capC[oC])
            self.pres *= self.cfg["pres_mult"]
            todo = self._nets_on(oH, oV, oC, among)
            if not todo:
                break
            todo.sort(key=lambda n: self.nets[n]["mst_cells"])
            for net in todo:
                self.ripup(net)
                self.route_net(net)
            done += 1
        return done

    def run(self):
        t0 = time.time()
        order = sorted(self.nets, key=lambda n: self.nets[n]["mst_cells"])
        for net in order:
            self.route_net(net)
        first = self.total_overflow()
        iters = self._negotiate(self.cfg["max_iters"])
        self.stats = {"seconds": round(time.time() - t0, 3), "iterations": iters, "overflow_first_pass": round(first, 2),
                      "native": self._astar_native is not None}
        self._base_summary = None
        self._base_summary = self.summary()
        return self._base_summary

    # ------------------------------------------------------------------ results
    def summary(self) -> dict:
        cell = self.grid.cell
        wire = sum(r["cells"] for r in self.routes.values()) * cell
        vias = sum(r["vias"] for r in self.routes.values())
        oH, oV, oC = self.overflowed()
        return {"nets": len(self.nets), "wire_mm": round(wire * MIL2MM, 1), "vias_signal": vias,
                "vias_plane": self.plane_vias, "overflow": round(self.total_overflow(), 2),
                "overflow_fanout": round(self.fanout_overflow(), 2),
                "overflow_edges": len(oH) + len(oV), "overflow_via_cells": len(oC),
                "failed_nets": sorted(n for n, r in self.routes.items() if r["failed"]), **self.stats}

    def net_report(self) -> dict:
        cell = self.grid.cell
        oH, oV, oC = map(set, self.overflowed())
        out = {}
        for net, r in self.routes.items():
            info = self.nets[net]
            over = len(oH.intersection(r["H"])) + len(oV.intersection(r["V"])) + len(oC.intersection(r["C"]))
            out[net] = {"wire_mm": round(r["cells"] * cell * MIL2MM, 1), "vias": r["vias"],
                        "ideal_mm": round(info["mst_cells"] * cell * MIL2MM, 1),
                        "detour": round(r["cells"] / info["mst_cells"], 2) if info["mst_cells"] else 1.0,
                        "overflow_edges": over, "failed": len(r["failed"])}
        return out

    def maps(self):
        """(utilisation map (ny, nx) = max occ/cap over incident edges and layers, overflow map (ny, nx))."""
        L, ny, nx = self.L, self.ny, self.nx
        oH = np.array(self.occH).reshape(L, ny, nx - 1)
        cH = np.array(self.capH).reshape(L, ny, nx - 1)
        oV = np.array(self.occV).reshape(L, ny - 1, nx)
        cV = np.array(self.capV).reshape(L, ny - 1, nx)
        oC = np.array(self.occC).reshape(ny, nx)
        # same effective via capacity as overflowed(): unavoidable plane fan-out is not routing congestion
        cC = np.maximum(np.array(self.capC), np.array(self.base_via)).reshape(ny, nx)
        with np.errstate(divide="ignore", invalid="ignore"):
            uH = np.where(cH > 0, oH / cH, 0.0)
            uV = np.where(cV > 0, oV / cV, 0.0)
            uC = np.where(cC > 0, oC / cC, 0.0)
        util = np.zeros((ny, nx))
        over = np.zeros((ny, nx))
        mH, mV = uH.max(axis=0), uV.max(axis=0)
        util[:, :-1] = np.maximum(util[:, :-1], mH)
        util[:, 1:] = np.maximum(util[:, 1:], mH)
        util[:-1, :] = np.maximum(util[:-1, :], mV)
        util[1:, :] = np.maximum(util[1:, :], mV)
        util = np.maximum(util, uC)
        xH = np.clip(oH - cH, 0, None).sum(axis=0) / 2
        xV = np.clip(oV - cV, 0, None).sum(axis=0) / 2
        over[:, :-1] += xH
        over[:, 1:] += xH
        over[:-1, :] += xV
        over[1:, :] += xV
        over += np.clip(oC - cC, 0, None)
        return util, over

    def nets_in_cells(self, cells) -> dict:
        """Overflow-weighted usage of the given gcells by each net: {net: weight}."""
        cells = set(cells)
        ny, nx = self.ny, self.nx
        out = {}
        for net, r in self.routes.items():
            k = 0.0
            for e in r["H"]:
                l, rem = divmod(e, ny * (nx - 1))
                iy, ix = divmod(rem, nx - 1)
                if (iy, ix) in cells or (iy, ix + 1) in cells:
                    k += 1.0 + max(0.0, self.occH[e] - self.capH[e])
            for e in r["V"]:
                l, rem = divmod(e, (ny - 1) * nx)
                iy, ix = divmod(rem, nx)
                if (iy, ix) in cells or (iy + 1, ix) in cells:
                    k += 1.0 + max(0.0, self.occV[e] - self.capV[e])
            for c in r["C"]:
                if divmod(c, nx) in cells:
                    k += 1.0 + max(0.0, self.occC[c] - self.capC[c])
            if k:
                out[net] = k
        return out

    # ------------------------------------------------------------------ what-if
    def evaluate_moves(self, board_after: Board, moved_refs, iters: int = 3, keep_router: bool = False) -> dict:
        """Re-route only nets touching moved parts on a board with those parts moved. Returns summary + deltas.

        Incremental: capacity changes only by the moved parts' pads, nets are rebuilt only where they touch a moved
        part, and the occupancy of every other net is kept as routed."""
        base = self._base_summary or self.summary()
        moved = set(moved_refs)
        gr = GlobalRouter.__new__(GlobalRouter)
        gr.__dict__.update(self.__dict__)
        gr.b = board_after
        gr._astar_native = None
        gr._base_summary = None
        # capacity: swap the moved parts' pad terms
        gr.blk_raw, gr.pins, gr.base = self.blk_raw.copy(), self.pins.copy(), self.base.copy()
        gr.terms = dict(self.terms)
        for ref in moved:
            gr._apply_terms(self.terms[ref], -1)
            gr.terms[ref] = gr._pad_terms(board_after.comps[ref])
            gr._apply_terms(gr.terms[ref], +1)
        gr._cap_from_raw()
        # nets: rebuild only those on moved parts
        affected = {n for n, pads in self.rnets.items() if any(p.comp in moved for p in pads)}
        gr.nets = dict(self.nets)
        nets_after = board_after.nets()
        for n in affected:
            info = gr._net_info(n, nets_after.get(n, []))
            if info:
                gr.nets[n] = info
            else:
                gr.nets.pop(n, None)
        gr.histH, gr.histV, gr.histC = self.histH.copy(), self.histV.copy(), self.histC.copy()
        gr.pres = self.pres
        # occupancy of the untouched nets, as routed; plane fan-out from the new pad positions
        gr.occH, gr.occV = self.occH.copy(), self.occV.copy()
        gr.occC = self.occC - self.base_via + gr.base_via
        gr.routes = {}
        for net, r in self.routes.items():
            if net in affected:
                w = self.nets[net]["w"]  # routes only exist for nets in self.nets
                if r["H"]:
                    gr.occH[r["H"]] -= w
                if r["V"]:
                    gr.occV[r["V"]] -= w
                if r["C"]:
                    gr.occC[r["C"]] -= 1
            else:
                gr.routes[net] = r
        gr._bind_native()
        for net in sorted((n for n in affected if n in gr.nets), key=lambda n: gr.nets[n]["mst_cells"]):
            gr.route_net(net)
        # let the neighbourhood re-negotiate a little
        if iters:
            near = set(affected)
            boxes = [gr.nets[n]["bbox"] for n in affected if n in gr.nets]
            for net, info in gr.nets.items():
                bx = info["bbox"]
                if any(bx[0] <= q[2] and q[0] <= bx[2] and bx[1] <= q[3] and q[1] <= bx[3] for q in boxes):
                    near.add(net)
            gr._negotiate(iters, among=near)
        after = gr.summary()
        gain = {"gr_overflow": round(after["overflow"] - base["overflow"], 2),
                "gr_wire_mm": round(after["wire_mm"] - base["wire_mm"], 1),
                "gr_vias": after["vias_signal"] - base["vias_signal"],
                "gr_failed": len(after["failed_nets"]) - len(base["failed_nets"])}
        out = {"gain": gain, "after": after, "rerouted": len(affected)}
        if keep_router:
            out["router"] = gr
        return out
