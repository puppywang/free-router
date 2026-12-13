"""Joint reassignment of isolated ground stitches after moving a differential transition."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import combinations

from . import fit_stitch
from .layout_relief import source_text
from .model import is_gnd
from .return_balance import _xy
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside


def available(board, report, fixed):
    sites = fit_stitch.available(board, report, fixed)
    if not board.source.get("dsn") or "dsn_to_board_offset" not in board.source:
        return sites
    idx = SpacingIndex(board)
    for j, e in enumerate(report.get("return_exchange", {}).get("events", ())):
        g = e["ground"]
        if not is_gnd(g) or g not in report["ground_targets"] or {g, e["signal"]} & fixed:
            continue
        matches = [i for i, v in enumerate(board.vias) if v.net == g and _xy(v) == tuple(e["site"])]
        if len(matches) != 1:
            continue
        i = matches[0]
        v = board.vias[i]
        same = [o for o in idx.blockers(replace(hole(v), net=""), board.rules.clearance_of(g)) if o.net == g]
        if len(same) != 1 or same[0].kind != "Via" or i in sites:
            continue
        fills = _fills(source_text(board), g, tuple(board.source["dsn_to_board_offset"]))
        if fills and _annulus(fills, board.planes[g], _xy(v), v.d / 2):
            sites[i] = (None, j, fills)
    return sites


def demands(board, si, g):
    sites = [_xy(v) for v in board.vias if v.net == g] + [_xy(p) for p in board.nets().get(g, ()) if p.through]
    return {
        (r["net"], tuple(r["at"])): min(math.dist(r["at"], p) for p in sites)
        for r in si["return_paths"]
        if r["need"] == "via" and r["plane_nets"] == [g]
    }


def _rings(points, inner):
    for pt, r in sorted(points, key=lambda t: t[1]):
        if r < inner:
            continue
        for radius in dict.fromkeys(
            [r - 0.04, inner + 0.3, (r + inner) / 2, r - 0.5, inner + 1.25, r - 1.5, inner + 0.01, r]
        ):
            if not inner <= radius <= r:
                continue
            for k in range(64):
                angle = k * math.tau / 64
                yield round(pt[0] + radius * math.cos(angle), 7), round(pt[1] + radius * math.sin(angle), 7)


def _pool(board, free, needs, choices, pm, counts, limit):
    """A sample covers every reference whose original distance it satisfies."""
    v = board.vias[free[0]]
    g = v.net
    fills = choices[free[0]][2]
    gap = board.rules.clearance_of(g)
    idx = SpacingIndex(
        replace(board, vias=[w for i, w in enumerate(board.vias) if i not in free]),
        octagonal_tracks=True,
        octagonal_vias=True,
        via_track_margin=0.25,
    )
    inner = max(v.d + gap, v.drill + board.source["hole_gap_mil"])
    found = {}
    for pt in _rings(needs, inner):
        if counts["sites"] >= limit:
            break
        counts["sites"] += 1
        obj = hole(replace(v, x=pt[0], y=pt[1]))
        if (
            not inside(board, obj)
            or idx.blocker(obj)
            or any(o.net == g for o in idx.blockers(replace(obj, net=""), gap))
        ):
            continue
        d = [math.dist(pt, p) for p, r in needs]
        mask = sum(1 << j for j, (_, r) in enumerate(needs) if d[j] <= r + 1e-8)
        if not mask:
            continue
        cost = sum(min(0.0, dist - r) for dist, (_, r) in zip(d, needs))
        rows = found.setdefault(mask, [])
        if len(rows) >= 20 and rows[-1][0] <= cost:
            continue
        if not _annulus(fills, board.planes[g], pt, v.d / 2) or not _covered(
            pm, g, board.planes[g], pt, v.d / 2
        ):
            continue
        rows.append((cost, pt))
        rows.sort()
        del rows[20:]
    return {mask: [p for _, p in rows] for mask, rows in found.items() if rows}


def _allocate(board, free, needs, pool):
    mask = (1 << len(needs)) - 1
    first = board.vias[free[0]]
    if len(free) == 1:
        if mask in pool:
            return [pool[mask][0]]
        return
    gap = max(board.rules.clearance_of(first.net), board.source["editor_gaps"].get(("Via", "Via"), 0))
    step = max(first.d + gap, first.drill + board.source["hole_gap_mil"])
    orig = [_xy(board.vias[i]) for i in free]
    best = None
    for a, points in pool.items():
        for b, others in pool.items():
            if a > b or a | b != mask:
                continue
            for p in points:
                for q in others:
                    if math.dist(p, q) < step + 0.01:
                        continue
                    ds = [min(math.dist(p, x), math.dist(q, x)) for x, r in needs]
                    moved = min(
                        (math.dist(orig[0], s) + math.dist(orig[1], t), s, t) for s, t in ((p, q), (q, p))
                    )
                    rank = max(ds), sum(ds), moved
                    if best is None or rank < best:
                        best = rank
    if best:
        return best[-1][1:]


def assign(board, trial, lines, holes, si, choices, counts, limit):
    """Release only owned sites. Preserve every affected return, including unrelated pairs."""
    idx = SpacingIndex(trial, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    by_key = {(v.net, _xy(v)): i for i, v in enumerate(trial.vias)}
    forced = set()
    for obj in [trace(trial.segs[i]) for i in lines] + [hole(trial.vias[i]) for i in holes]:
        if not inside(trial, obj):
            return
        for o in idx.blockers(obj):
            i = by_key.get((o.net, o.points[0])) if o.kind == "Via" else None
            if i not in choices:
                return
            forced.add(i)
    moves = {(board.vias[i].net, _xy(board.vias[i])): _xy(trial.vias[i]) for i in holes}
    grounds = {
        r["plane_nets"][0]
        for r in si["return_paths"]
        if (r["net"], tuple(r["at"])) in moves and len(r["plane_nets"]) == 1
    }
    if len(grounds) != 1:
        return
    g = next(iter(grounds))
    if not is_gnd(g) or any(board.vias[i].net != g for i in forced):
        return
    demand = demands(board, si, g)
    if not moves.keys() <= demand.keys():
        return
    targets = [(moves.get(k, k[1]), r) for k, r in demand.items()]
    placed = [(i, _xy(v)) for i, v in enumerate(board.vias) if v.net == g] + [
        (None, _xy(p)) for p in board.nets().get(g, ()) if p.through
    ]

    def residual(free):
        return [
            (p, r)
            for p, r in targets
            if not any(i not in free and math.dist(p, s) <= r + 1e-8 for i, s in placed)
        ]

    urgent = residual(forced)
    if not forced and not urgent:
        yield trial, []
        return
    if not choices or len(forced) > 2 or counts["sites"] >= limit:
        return
    active = [*moves.values(), *[_xy(board.vias[i]) for i in forced]]
    rank = sorted(
        (min(math.dist(x, _xy(board.vias[i])) for x in active), i)
        for i in choices
        if i not in forced and board.vias[i].net == g
    )
    nearby = [i for d, i in rank if d <= 100][:4]
    pm = PlaneMap(trial, si["config"])
    for size in range(max(1, len(forced)), 3):
        for extra in combinations(nearby, size - len(forced)):
            free = sorted([*forced, *extra])
            if len({(board.vias[i].d, board.vias[i].drill) for i in free}) != 1:
                continue
            needs = residual(free)
            if len(needs) < len(free) or len(needs) > 6:
                continue
            if size == 1 and any(math.dist(a, b) > r + s for (a, r), (b, s) in combinations(needs, 2)):
                continue
            if counts["sites"] >= limit:
                return
            pool = _pool(trial, free, needs, choices, pm, counts, limit)
            pts = _allocate(board, free, needs, pool)
            if pts:
                vias = list(trial.vias)
                for i, (x, y) in zip(free, pts, strict=True):
                    vias[i] = replace(vias[i], x=x, y=y)
                yield replace(trial, vias=vias), free
