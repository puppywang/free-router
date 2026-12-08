"""Proxy what-if evaluator: score a set of placement moves without detailed routing.

Proxy = air-wire crossings + MST wire length + RUDY overflow (+ decap distance for caps). The analyser
screens candidates with this and then verifies the best ones by incremental global routing (groute.py).

`ProxyModel` keeps every net's and every part's contribution to the maps, so a candidate move only recomputes
the nets and parts it touches (the full-board `proxy_metrics` / `evaluate` remain as the reference).
"""
from __future__ import annotations

import numpy as np

from .congestion import (Grid, layer_capacity, mst_edges, net_demand_rect, routing_nets, rudy_map,
                         total_overflow)
from .crossing import _cross_matrix, count_crossings
from .model import Board
from .placement import legal, with_moves

MIL2MM = 0.0254


def proxy_metrics(board: Board, grid: Grid, rudy_thr: float = 0.6, plane_factor: float = 0.35) -> dict:
    wl = 0.0
    for net, pads in routing_nets(board).items():
        wl += sum(e[2] for e in mst_edges([(p.x, p.y) for p in pads]))
    util, _, _ = rudy_map(board, grid, plane_factor)
    return {"crossings": count_crossings(board), "mst_mm": wl * MIL2MM,
            "rudy_overflow": total_overflow(util, rudy_thr), "rudy_peak": float(util.max())}


def _legality(nb: Board, moves: list) -> dict:
    blocked = {}
    for m in moves:
        ok, bl = legal(nb, nb.comps[m["ref"]])
        if not ok:
            blocked[m["ref"]] = bl or ["outline"]
    return blocked


def evaluate(board: Board, moves: list, grid: Grid, base: dict | None = None, **kw) -> dict:
    """Reference (full recompute) evaluation. Prefer ProxyModel.evaluate."""
    base = base or proxy_metrics(board, grid, **kw)
    nb = with_moves(board, moves)
    blocked = _legality(nb, moves)
    after = proxy_metrics(nb, grid, **kw)
    gain = {k: round(after[k] - base[k], 3) for k in ("crossings", "mst_mm", "rudy_overflow")}
    return {"gain": gain, "after": after, "legal": not blocked, "blocked_by": blocked}


class ProxyModel:
    """Incremental proxy metrics for one base placement."""

    def __init__(self, board: Board, grid: Grid, rudy_thr: float = 0.6, plane_factor: float = 0.35,
                 pin_weight: float = 1.0):
        self.b, self.g, self.thr, self.pin_weight = board, grid, rudy_thr, pin_weight
        caps = layer_capacity(board, plane_factor)
        self.caps = caps
        self.total0 = float(sum(caps.values()))
        inside = grid.zeros()
        grid.add_rect(inside, board.outline, 1.0)
        self.inside = np.clip(inside, 0, 1)
        self.nets = routing_nets(board)
        self.net_terms = {net: self._net_terms(net, pads) for net, pads in self.nets.items()}
        self.demand = grid.zeros()
        for t in self.net_terms.values():
            grid.apply(self.demand, t["patch"])
        self.comp_terms = {ref: self._comp_terms(c) for ref, c in board.comps.items()}
        self.block = grid.zeros()
        for pin, blk in self.comp_terms.values():
            grid.apply(self.demand, pin)
            grid.apply(self.block, blk)
        # air-wires and their crossing matrix (different nets only)
        names = list(self.net_terms)
        self.net_index = {n: i for i, n in enumerate(names)}
        segs, owner, self.wire_ids = [], [], {}
        for n in names:
            w = self.net_terms[n]["wires"]
            self.wire_ids[n] = np.arange(len(segs), len(segs) + len(w))
            segs += w
            owner += [self.net_index[n]] * len(w)
        self.A = np.asarray(segs, dtype=float).reshape(-1, 4)
        self.owner = np.asarray(owner, dtype=int)
        M = _cross_matrix(self.A) if len(self.A) else np.zeros((0, 0), bool)
        self.M = M & (self.owner[:, None] != self.owner[None, :])
        util = self._util(self.demand, self.block)
        self.mst = sum(t["mst"] for t in self.net_terms.values())
        self.base = {"crossings": int(np.triu(self.M, 1).sum()), "mst_mm": self.mst * MIL2MM,
                     "rudy_overflow": total_overflow(util, rudy_thr), "rudy_peak": float(util.max())}

    # ---- per-net / per-part terms --------------------------------------------------------
    def _net_terms(self, net, pads):
        edges = mst_edges([(p.x, p.y) for p in pads])
        mst = sum(e[2] for e in edges)
        rect, area = net_demand_rect(self.b, net, pads, self.g.cell, mst)
        ra = (rect[2] - rect[0]) * (rect[3] - rect[1])
        p = self.g.patch(rect, area / ra)
        return {"mst": mst, "patch": [p] if p is not None else [],
                "wires": [[pads[i].x, pads[i].y, pads[j].x, pads[j].y] for i, j, _ in edges]}

    def _comp_terms(self, c):
        g, b = self.g, self.b
        pin, blk = [], []
        clr = b.rules.clearance
        for p in c.pads:
            if p.net in self.nets and self.pin_weight:
                pitch = b.rules.pitch_of(p.net)
                q = g.patch((p.x - pitch, p.y - pitch, p.x + pitch, p.y + pitch),
                            self.pin_weight * pitch * pitch * 2 / (4 * pitch * pitch))
                if q is not None:
                    pin.append(q)
            lays = b.layers if p.through else [l for l in p.layers if l in self.caps]
            f = sum(self.caps[l] for l in lays)
            q = g.patch(p.rect(clr), f)
            if q is not None:
                blk.append(q)
        return pin, blk

    def _util(self, demand, block):
        cap = np.maximum(self.total0 - block, 0.25 * self.total0) * self.inside
        return demand / np.maximum(cap, 1e-6)

    # ---- evaluation ------------------------------------------------------------------------
    def evaluate(self, moves: list) -> dict:
        g = self.g
        nb = with_moves(self.b, moves)
        blocked = _legality(nb, moves)
        moved = {m["ref"] for m in moves}
        aff = sorted({p.net for r in moved for p in nb.comps[r].pads if p.net in self.nets})
        demand, block = self.demand.copy(), self.block.copy()
        for r in moved:
            pin, blk = self.comp_terms[r]
            g.apply(demand, pin, -1.0)
            g.apply(block, blk, -1.0)
            pin, blk = self._comp_terms(nb.comps[r])
            g.apply(demand, pin)
            g.apply(block, blk)
        mst = self.mst
        new_w, new_o = [], []
        for net in aff:
            old = self.net_terms[net]
            g.apply(demand, old["patch"], -1.0)
            pads = [p for p in self.nets[net] if p.comp not in moved] + \
                   [p for r in moved for p in nb.comps[r].pads if p.net == net]
            t = self._net_terms(net, pads)
            g.apply(demand, t["patch"])
            mst += t["mst"] - old["mst"]
            new_w += t["wires"]
            new_o += [self.net_index[net]] * len(t["wires"])
        crossings = self.base["crossings"]
        if aff:
            idx = np.concatenate([self.wire_ids[n] for n in aff])
            mask = np.zeros(len(self.A), bool)
            mask[idx] = True
            crossings -= int(self.M[idx][:, ~mask].sum()) + int(np.triu(self.M[np.ix_(idx, idx)], 1).sum())
            if new_w:
                B = np.asarray(new_w, dtype=float)
                bo = np.asarray(new_o, dtype=int)
                rest = ~mask
                if rest.any():
                    crossings += int(_cross_matrix(B, self.A[rest]).sum())
                BB = _cross_matrix(B) & (bo[:, None] != bo[None, :])
                crossings += int(np.triu(BB, 1).sum())
        util = self._util(demand, block)
        after = {"crossings": crossings, "mst_mm": mst * MIL2MM, "rudy_overflow": total_overflow(util, self.thr),
                 "rudy_peak": float(util.max())}
        gain = {k: round(after[k] - self.base[k], 3) for k in ("crossings", "mst_mm", "rudy_overflow")}
        return {"gain": gain, "after": after, "legal": not blocked, "blocked_by": blocked}


def improves(gain: dict, w_cross: float = 1.0, w_mm: float = 0.05, w_over: float = 2.0) -> float:
    """Scalar improvement (positive = better).

    With global-route verification (gr_* keys) the gain is the change of the pre-route estimate `route_cost`
    (analyze.ROUTE_COST_WEIGHTS: global-route wire, air-wire crossings, overflow). The global router's via count is
    left out: the step 2a calibration found it does not rank routed vias (docs/roadmap.md); crossings do.
    """
    if "gr_overflow" in gain:
        from .analyze import ROUTE_COST_WEIGHTS as W  # late: analyze imports this module
        return -(W["gr_overflow"] * gain["gr_overflow"] + W["gr_wire_mm"] * gain["gr_wire_mm"]
                 + W["crossings"] * gain["crossings"] + 5.0 * gain["gr_failed"])
    return -(w_cross * gain["crossings"] + w_mm * gain["mst_mm"] + w_over * gain["rudy_overflow"])
