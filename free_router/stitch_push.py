"""Move an owned return via and any adjacent isolated stitches as a group."""

from __future__ import annotations

import math
from dataclasses import replace

from . import fit_stitch
from .branch_route import safe_drills
from .return_balance import _movable, _xy
from .route_returns import _annulus, _covered
from .si import PlaneMap
from .spacing import SpacingIndex
from .via_relief import hole, inside


def owners(board, log, ground, allowed):
    """Follow a signal-via exchange through a subsequent reference adjustment."""
    rows = log["pairs"]
    known = {i for i, k, _ in _movable(board, rows, ground) if rows[k]["name"] in allowed}
    ref = log.get("reference_fit") or {}
    exchange = {t["index"]: t["pair"] for t in ref.get("exchange_stitches", ())}
    events = log.get("return_exchange") or {}
    for row in events.get("events", ()):
        if row["ground"] != ground:
            continue
        pt = tuple(row["site"])
        for via in ref.get("vias", ()):
            i = via["index"]
            if via["before"][0] == ground and tuple(via["before"][1:3]) == pt:
                if exchange.get(i) not in allowed:
                    pt = None
                    break
                v = board.vias[i]
                if (
                    via["after"] == [v.net, v.x, v.y, v.d, v.drill]
                    and v.net == ground
                    and via["before"][3:] == [v.d, v.drill]
                ):
                    known.add(i)
                pt = None
                break
        if pt:
            known.update(i for i, v in enumerate(board.vias) if v.net == ground and _xy(v) == pt)
    return known


def _push(board, start, delta, allowed):
    """Close over collisions. An unowned or fourth via cancels the entire push."""
    changed = {}
    todo = [start]
    while todo:
        i = todo.pop()
        if i in changed:
            continue
        if i not in allowed or len(changed) >= 3:
            return
        v = board.vias[i]
        w = replace(v, x=round(v.x + delta[0], 8), y=round(v.y + delta[1], 8))
        changed[i] = w
        for k, t in enumerate(board.vias):
            if k in changed or t.net != w.net:
                continue
            gap = (w.d + t.d) / 2 + board.rules.clearance_of(t.net)
            if math.dist(_xy(w), _xy(t)) < gap - 1e-7:
                todo.append(k)
    return changed


def _distances(board, ground, points):
    fixed = [(p.x, p.y) for p in board.nets()[ground] if p.through]
    sites = [*fixed, *(_xy(v) for v in board.vias if v.net == ground)]
    return [min(math.dist(p, q) for q in sites) for p in points]


def optimize(board, log, si, dp, ground, fills, allowed):
    """For the worst remaining transition, try axial translations toward its centre."""
    targets = {dp["p"], dp["n"]}
    rows = [r for r in si["return_paths"] if r["need"] == "via" and r["plane_nets"] == [ground]]
    points = [r["at"] for r in rows]
    old = _distances(board, ground, points)
    members = [k for k, r in enumerate(rows) if r["net"] in targets]
    if not members:
        return board, []
    focus = max(members, key=old.__getitem__)
    p = points[focus]
    owned = owners(board, log, ground, allowed)
    pm = PlaneMap(board, si["config"])
    index = SpacingIndex(board, octagonal_vias=True, via_track_margin=0.25)
    proposals = []
    for i in sorted(owned):
        v = board.vias[i]
        if abs(math.dist(_xy(v), p) - old[focus]) > 1e-7:
            continue
        for k in (0, 1):
            d = p[k] - _xy(v)[k]
            for step in range(1, math.floor(min(v.d / 2, abs(d)) * 4) + 1):
                delta = [0.0, 0.0]
                delta[k] = math.copysign(step / 4, d)
                move = _push(board, i, delta, owned)
                if not move or any(
                    index.blocker(hole(w))
                    or not inside(board, hole(w))
                    or not _annulus(fills, board.planes[ground], _xy(w), w.d / 2)
                    or not _covered(pm, ground, board.planes[ground], _xy(w), w.d / 2)
                    for w in move.values()
                ):
                    continue
                trial = replace(board, vias=[move.get(j, t) for j, t in enumerate(board.vias)])
                lengths = _distances(trial, ground, points)
                if lengths[focus] >= old[focus] - 1e-6 or any(
                    b > a + 1e-7 for a, b in zip(old, lengths, strict=True)
                ):
                    continue
                proposals.append(((max(lengths[k] for k in members), sum(lengths), len(move)), trial, move))
    for _, trial, move in sorted(proposals, key=lambda row: row[0]):
        sites = {i: fills for i in move}
        try:
            fit_stitch.validate(board, sites, si)
            fit_stitch.validate(trial, sites, si)
            safe_drills(trial, list(move.values()))
        except ValueError:
            continue
        return trial, [
            {"index": i, "before": list(_xy(board.vias[i])), "after": list(_xy(w))}
            for i, w in sorted(move.items())
        ]
    return board, []
