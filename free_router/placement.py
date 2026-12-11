"""Placement geometry: moving / rotating a component, legality checks, board copies for what-if."""
from __future__ import annotations

import copy
import math

import numpy as np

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
        px, py = nx + lx, ny + ly

        def move_shape(gx, gy):
            rx, ry = _rot(gx - comp.x, gy - comp.y, d)
            return nx + rx, ny + ry

        geometry = None if p.geometry is None else tuple(shape.mapped(move_shape) for shape in p.geometry)
        boxes = [box for shape in geometry or () if (box := shape.bounds()) is not None]
        if boxes:
            w = 2 * max(abs(edge - px) for box in boxes for edge in (box[0], box[2]))
            h = 2 * max(abs(edge - py) for box in boxes for edge in (box[1], box[3]))
        else:
            a = math.radians(d)
            ca, sa = abs(round(math.cos(a), 12)), abs(round(math.sin(a), 12))
            w, h = ca * p.w + sa * p.h, sa * p.w + ca * p.h
        pads.append(Pad(p.comp, p.num, p.net, px, py, w, h, p.layers, geometry))
    x0, y0, x1, y1 = comp.bbox
    corners = [_rot(cx - comp.x, cy - comp.y, d) for cx in (x0, x1) for cy in (y0, y1)]
    bbox = (nx + min(c[0] for c in corners), ny + min(c[1] for c in corners),
            nx + max(c[0] for c in corners), ny + max(c[1] for c in corners))
    return Comp(comp.ref, comp.fp, nx, ny, nr, bbox, pads, comp.fixed, comp.side, comp.value)


def with_moves(board: Board, moves: list) -> Board:
    """Shallow board copy with some components replaced. moves: [{"ref", "x"?, "y"?, "rot"?}]."""
    nb = copy.copy(board)
    nb.comps = dict(board.comps)
    for m in moves:
        c = nb.comps[m["ref"]]
        nb.comps[m["ref"]] = transformed(c, m.get("x"), m.get("y"), m.get("rot"))
    nb.segs, nb.vias, nb.arcs, nb.routed = [], [], [], False  # copper is invalid after a move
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


_SPIRAL: dict = {}


def _spiral(step: float, radius: float):
    """Candidate offsets within radius, nearest first (ties by dx, dy): arrays d, dx, dy."""
    key = (step, radius)
    if key not in _SPIRAL:
        n = int(radius // step)
        i, j = np.meshgrid(np.arange(-n, n + 1), np.arange(-n, n + 1), indexing="ij")
        dx, dy = (i * step).ravel().astype(float), (j * step).ravel().astype(float)
        d = np.hypot(dx, dy)
        keep = d <= radius
        d, dx, dy = d[keep], dx[keep], dy[keep]
        o = np.lexsort((dy, dx, d))
        _SPIRAL[key] = (d[o], dx[o], dy[o])
    return _SPIRAL[key]


def find_legal_near(board: Board, comp: Comp, tx: float, ty: float, rots, step: float = 10.0, radius: float = 200.0,
                    margin: float = 8.0):
    """Search a legal spot for comp near (tx, ty) over the given rotations, nearest first.

    Returns (Comp, distance_from_target) or (None, blockers_at_target). All candidates are checked at once against
    every other body (vectorised); only the winner is materialised."""
    d, dx, dy = _spiral(step, radius)
    rots = list(rots)
    others = [c.bbox for c in board.comps.values() if c.ref != comp.ref and c.side == comp.side]
    O = np.asarray(others, dtype=float).reshape(-1, 4)
    em = board.source.get("spec", {}).get("edge_margin", 40)
    x0, y0, x1, y1 = board.outline
    cx, cy = tx + dx, ty + dy
    ok = np.zeros((len(d), len(rots)), bool)
    for k, r in enumerate(rots):
        b = transformed(comp, 0.0, 0.0, r).bbox  # bbox relative to the part origin for this rotation
        bx0, by0, bx1, by1 = cx + b[0], cy + b[1], cx + b[2], cy + b[3]
        inside = (bx0 >= x0 + em) & (by0 >= y0 + em) & (bx1 <= x1 - em) & (by1 <= y1 - em)
        if len(O):
            w = np.minimum(bx1[:, None], O[None, :, 2]) + margin - np.maximum(bx0[:, None], O[None, :, 0])
            h = np.minimum(by1[:, None], O[None, :, 3]) + margin - np.maximum(by0[:, None], O[None, :, 1])
            hit = ((w > 0) & (h > 0)).any(axis=1)
        else:
            hit = np.zeros(len(d), bool)
        ok[:, k] = inside & ~hit
    flat = np.flatnonzero(ok.ravel())
    if len(flat):
        i, k = divmod(int(flat[0]), len(rots))
        return transformed(comp, tx + dx[i], ty + dy[i], rots[k]), float(d[i])
    if not rots:
        return None, []
    return None, legal(board, transformed(comp, tx + dx[0], ty + dy[0], rots[0]), margin)[1]
