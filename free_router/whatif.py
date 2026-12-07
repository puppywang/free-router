"""Proxy what-if evaluator: score a set of placement moves without detailed routing.

Proxy = air-wire crossings + MST wire length + RUDY overflow (+ decap distance for caps). The analyser
screens candidates with this and then verifies the best ones by incremental global routing (groute.py).
"""
from __future__ import annotations

from .congestion import Grid, mst_edges, routing_nets, rudy_map, total_overflow
from .crossing import count_crossings
from .model import Board
from .placement import legal, with_moves


def proxy_metrics(board: Board, grid: Grid, rudy_thr: float = 0.6, plane_factor: float = 0.35) -> dict:
    wl = 0.0
    for net, pads in routing_nets(board).items():
        wl += sum(e[2] for e in mst_edges([(p.x, p.y) for p in pads]))
    util, _, _ = rudy_map(board, grid, plane_factor)
    return {"crossings": count_crossings(board), "mst_mm": wl * 0.0254,
            "rudy_overflow": total_overflow(util, rudy_thr), "rudy_peak": float(util.max())}


def evaluate(board: Board, moves: list, grid: Grid, base: dict | None = None, **kw) -> dict:
    base = base or proxy_metrics(board, grid, **kw)
    nb = with_moves(board, moves)
    blocked = {}
    for m in moves:
        ok, bl = legal(nb, nb.comps[m["ref"]])
        if not ok:
            blocked[m["ref"]] = bl or ["outline"]
    after = proxy_metrics(nb, grid, **kw)
    gain = {k: round(after[k] - base[k], 3) for k in ("crossings", "mst_mm", "rudy_overflow")}
    return {"gain": gain, "after": after, "legal": not blocked, "blocked_by": blocked}


def improves(gain: dict, w_cross: float = 1.0, w_mm: float = 0.05, w_over: float = 2.0) -> float:
    """Scalar improvement (positive = better).

    With global-route verification (gr_* keys) the routed estimate dominates: overflow, then vias, then wire;
    air-wire crossings keep a small weight as a tie-breaker for what the detailed router will face.
    """
    if "gr_overflow" in gain:
        return -(3.0 * gain["gr_overflow"] + 1.0 * gain["gr_vias"] + w_mm * gain["gr_wire_mm"]
                 + 0.2 * gain["crossings"] + 5.0 * gain["gr_failed"])
    return -(w_cross * gain["crossings"] + w_mm * gain["mst_mm"] + w_over * gain["rudy_overflow"])
