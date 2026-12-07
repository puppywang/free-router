"""Pin-escape analysis for multi-pin parts (QFP/SOIC/connectors).

For every side of a part: how many signal nets must leave, how much of the escape band
in front of the pins is occupied by *unrelated* parts (parts that share no net with
that side), and the resulting pressure.
"""
from __future__ import annotations

from .model import Board, Comp, is_gnd

SIDES = ("W", "E", "S", "N")


def side_of(comp: Comp, pad) -> str:
    xs = [p.x for p in comp.pads]
    ys = [p.y for p in comp.pads]
    cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    hx = max(1e-6, (max(xs) - min(xs)) / 2)
    hy = max(1e-6, (max(ys) - min(ys)) / 2)
    dx, dy = (pad.x - cx) / hx, (pad.y - cy) / hy
    if abs(dx) >= abs(dy):
        return "E" if dx > 0 else "W"
    return "N" if dy > 0 else "S"


def outward(side: str):
    return {"W": (-1, 0), "E": (1, 0), "S": (0, -1), "N": (0, 1)}[side]


def side_groups(comp: Comp) -> dict:
    g = {}
    for p in comp.pads:
        g.setdefault(side_of(comp, p), []).append(p)
    return g


def _interval_union(iv):
    iv = sorted(iv)
    out = []
    for a, b in iv:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return sum(b - a for a, b in out)


def escape_analysis(board: Board, min_pads: int = 16, depth: float = 150.0) -> list:
    nets = board.nets()
    results = []
    for comp in board.comps.values():
        if len(comp.pads) < min_pads:
            continue
        for side, pads in side_groups(comp).items():
            if len(pads) < 3:
                continue
            horiz = side in ("S", "N")
            along = [p.x if horiz else p.y for p in pads]
            lo, hi = min(along), max(along)
            pitch_pins = (hi - lo) / max(1, len(pads) - 1)
            lo, hi = lo - pitch_pins / 2, hi + pitch_pins / 2
            if side == "W":
                edge = min(p.x - p.w / 2 for p in pads)
                band = (edge - depth, lo, edge, hi)
            elif side == "E":
                edge = max(p.x + p.w / 2 for p in pads)
                band = (edge, lo, edge + depth, hi)
            elif side == "S":
                edge = min(p.y - p.h / 2 for p in pads)
                band = (lo, edge - depth, hi, edge)
            else:
                edge = max(p.y + p.h / 2 for p in pads)
                band = (lo, edge, hi, edge + depth)
            side_nets = {p.net for p in pads if p.net}
            sig = [p for p in pads if p.net and not board.is_plane_net(p.net)
                   and any(q.comp != comp.ref for q in nets.get(p.net, []))]
            plane_pins = [p for p in pads if p.net and board.is_plane_net(p.net)]
            related, unrelated, iv_unrel = [], [], []
            for c in board.comps.values():
                if c.ref == comp.ref or c.side != comp.side:
                    continue
                b = c.bbox
                if b[2] <= band[0] or b[0] >= band[2] or b[3] <= band[1] or b[1] >= band[3]:
                    continue
                c_nets = {p.net for p in c.pads if p.net}
                share = c_nets & side_nets
                # sharing only GND does not make a part "belong" to this side (power-plane decaps do)
                if {n for n in share if not is_gnd(n)}:
                    related.append(c.ref)
                else:
                    unrelated.append(c.ref)
                    a0, a1 = (b[0], b[2]) if horiz else (b[1], b[3])
                    iv_unrel.append((max(a0, lo), min(a1, hi)))
            span = hi - lo
            blocked = _interval_union(iv_unrel) if iv_unrel else 0.0
            pitch = board.rules.pitch_of("")
            free_channels = max(1.0, (span - blocked) / pitch)
            results.append({
                "ref": comp.ref, "side": side, "pins": len(pads), "signal_escapes": len(sig),
                "plane_pins": len(plane_pins), "band": band, "span": span,
                "blocked_unrelated": blocked, "blocked_frac": blocked / span if span > 0 else 0.0,
                "pressure": len(sig) / free_channels, "related": related, "unrelated": unrelated,
            })
    return results
