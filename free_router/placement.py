"""Placement geometry: moving / rotating a component, legality checks, board copies for what-if."""
from __future__ import annotations

import copy
import math

from .model import Board, Comp, Pad


def _rot(x, y, deg):
    a = math.radians(deg)
    c, s = round(math.cos(a), 12), round(math.sin(a), 12)
    return x * c - y * s, x * s + y * c


def transformed(comp: Comp, x: float | None = None, y: float | None = None, rot: float | None = None) -> Comp:
    """Return a copy of comp moved to (x, y) with absolute rotation rot (degrees CCW)."""
    nx = comp.x if x is None else float(x)
    ny = comp.y if y is None else float(y)
    nr = comp.rot if rot is None else float(rot) % 360
    d = (nr - comp.rot) % 360
    pads = []
    for p in comp.pads:
        lx, ly = _rot(p.x - comp.x, p.y - comp.y, d)
        w, h = (p.h, p.w) if round(d) % 180 == 90 else (p.w, p.h)
        pads.append(Pad(p.comp, p.num, p.net, nx + lx, ny + ly, w, h, p.layers))
    x0, y0, x1, y1 = comp.bbox
    corners = [_rot(cx - comp.x, cy - comp.y, d) for cx in (x0, x1) for cy in (y0, y1)]
    bbox = (nx + min(c[0] for c in corners), ny + min(c[1] for c in corners),
            nx + max(c[0] for c in corners), ny + max(c[1] for c in corners))
    return Comp(comp.ref, comp.fp, nx, ny, nr, bbox, pads, comp.fixed, comp.side)


def with_moves(board: Board, moves: list) -> Board:
    """Shallow board copy with some components replaced. moves: [{"ref", "x"?, "y"?, "rot"?}]."""
    nb = copy.copy(board)
    nb.comps = dict(board.comps)
    for m in moves:
        c = nb.comps[m["ref"]]
        nb.comps[m["ref"]] = transformed(c, m.get("x"), m.get("y"), m.get("rot"))
    nb.segs, nb.vias, nb.routed = [], [], False  # copper is invalid after a move
    return nb


def rect_overlap(a, b, margin=0.0) -> float:
    w = min(a[2], b[2]) + margin - max(a[0], b[0])
    h = min(a[3], b[3]) + margin - max(a[1], b[1])
    return w * h if w > 0 and h > 0 else 0.0


def blockers(board: Board, ref: str, bbox, margin: float = 8.0) -> list:
    """Components (other than ref) whose body overlaps bbox, same side only."""
    me = board.comps[ref]
    out = []
    for c in board.comps.values():
        if c.ref == ref or c.side != me.side:
            continue
        if rect_overlap(bbox, c.bbox, margin) > 0:
            out.append(c.ref)
    return out


def inside_outline(board: Board, bbox, margin: float | None = None) -> bool:
    m = board.source.get("spec", {}).get("edge_margin", 40) if margin is None else margin
    x0, y0, x1, y1 = board.outline
    return bbox[0] >= x0 + m and bbox[1] >= y0 + m and bbox[2] <= x1 - m and bbox[3] <= y1 - m


def legal(board: Board, comp: Comp, margin: float = 8.0):
    """(ok, blockers) for a transformed comp placed on board (board still holds the old comp)."""
    bl = blockers(board, comp.ref, comp.bbox, margin)
    ok = not bl and inside_outline(board, comp.bbox)
    return ok, bl


def find_legal_near(board: Board, comp: Comp, tx: float, ty: float, rots, step: float = 10.0, radius: float = 200.0,
                    margin: float = 8.0):
    """Search a legal spot for comp near (tx, ty) over the given rotations, nearest first.

    Returns (Comp, distance_from_target) or (None, blockers_at_target)."""
    cands = []
    n = int(radius // step)
    for i in range(-n, n + 1):
        for j in range(-n, n + 1):
            d = math.hypot(i * step, j * step)
            if d <= radius:
                cands.append((d, i * step, j * step))
    cands.sort()
    first_block = None
    for d, dx, dy in cands:
        for r in rots:
            t = transformed(comp, tx + dx, ty + dy, r)
            ok, bl = legal(board, t, margin)
            if ok:
                return t, d
            if first_block is None:
                first_block = bl
    return None, first_block or []
