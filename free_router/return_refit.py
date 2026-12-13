"""Retarget router-created ground stitches when both signal transitions move."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import product

from .branch_route import safe_drills
from .control_maze import protected
from .layout_relief import source_text
from .model import is_gnd
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap, run_si
from .spacing import SpacingIndex
from .via_relief import hole, inside


def _returns(si):
    return {(item["net"], tuple(item["at"])): item for item in si["return_paths"]}


def _moved(before, after, si):
    paths = _returns(si)

    def locations(path, key):
        return [tuple(t["xy"]) for t in path[key]["transitions"] if t["kind"] == "via"]

    old, new = before["path"], after["path"]
    left, right = [locations(old, k) for k in ("p", "n")]
    p, n = [locations(new, k) for k in ("p", "n")]
    if not len(left) == len(right) == len(p) == len(n):
        return
    for a, b, x, y in zip(left, right, p, n):
        if x == a or y == b:
            continue
        need = [paths.get((new[k]["net"], xy)) for k, xy in (("p", x), ("n", y))]
        if all(r and not r["missing"] and r["need"] == "via" for r in need):
            yield (a, b), need


def _sites(board, si, via, need):
    """Bound the search to two return disks and refine around the best valid site."""
    ground = via.net
    layers = board.planes[ground]
    pm = PlaneMap(board, si["config"])
    fills = _fills(source_text(board), ground, tuple(board.source["dsn_to_board_offset"]))
    if not fills or ground not in pm.idx:
        return
    index = SpacingIndex(board, octagonal_vias=True, octagonal_tracks=True)
    gap = board.rules.clearance_of(ground)
    # No contact is allowed even with copper on the same net. The old
    # stitch must be isolated before the new location is considered.
    if any(o.net == ground for o in index.blockers(replace(hole(via), net=""), gap)):
        return
    p, q = [r["at"] for r in need]
    center = tuple((a + b) / 2 for a, b in zip(p, q))
    radius = max(r["nearest_mil"] for r in need)
    if radius <= 0 or math.dist(p, q) > 2 * radius:
        return

    def search(origin, step, count, cutoff):
        sites = []
        for i, j in product(range(-count, count + 1), repeat=2):
            point = round(origin[0] + i * step, 4), round(origin[1] + j * step, 4)
            a, b = math.dist(point, p), math.dist(point, q)
            if max(a, b) < cutoff:
                sites.append((max(a, b), a + b, point))
        for cost, _, pt in sorted(sites):
            land = replace(hole(via), points=(pt,))
            if not inside(board, land) or index.blocker(land, gap):
                continue
            if any(o.net == ground for o in index.blockers(replace(land, net=""), gap)):
                continue
            if _covered(pm, ground, layers, pt, land.radius) and _annulus(fills, layers, pt, land.radius):
                return cost, pt
        return None

    step = max(1.0, radius / 90)
    best = search(center, step, math.ceil(radius / step), radius - 0.05)
    if best:
        refined = search(best[1], step / 8, 8, best[0])
        for item in (refined, best):
            if item:
                yield replace(via, x=item[1][0], y=item[1][1])


def distances(si):
    return {k: v["nearest_mil"] for k, v in _returns(si).items()}


def no_regression(old, new):
    a, b = distances(old), distances(new)
    return a.keys() == b.keys() and all(b[k] is not None and (t is None or b[k] <= t) for k, t in a.items())


def retarget(board, si, row, before, grounds, locked):
    """Move only isolated stitches generated in this job, never user-supplied vias."""
    from .route_pairs import _check_si, _open

    if not grounds or not board.source.get("dsn") or not board.source.get("hole_gap_mil"):
        return board, si, row, []
    allowed = set(grounds) - set(locked) - protected(board)
    moves = list(row["moves"])
    changes = []
    used = set()
    for old, need in _moved(before, row["after"], si):
        sites = []
        for i, m in enumerate(moves):
            net = m["net"]
            if i in used or m["reason"] != "stitch" or net not in allowed or not is_gnd(net):
                continue
            if not all(r["plane_nets"] == [net] for r in need):
                continue
            d = max(math.dist(m["after"], point) for point in old)
            if d <= min(r["limit_mil"] for r in need):
                sites.append((d, i))
        for _, i in sorted(sites):
            move = moves[i]
            ids = [j for j, h in enumerate(board.vias) if h.net == move["net"] and [h.x, h.y] == move["after"]]
            if len(ids) != 1:
                continue
            j = ids[0]
            current = board.vias[j]
            fixed = replace(board, vias=board.vias[:j] + board.vias[j + 1 :])
            accepted = False
            for proposed in _sites(fixed, si, current, need):
                holes = list(board.vias)
                holes[j] = proposed
                candidate = replace(board, vias=holes)
                try:
                    safe_drills(candidate, [proposed])
                    check = run_si(candidate)
                    _check_si(si, check, set(row["nets"]))
                    if not no_regression(si, check) or _open(candidate)[0]:
                        continue
                except ValueError:
                    continue
                keys = [(r["net"], tuple(r["at"])) for r in need]
                prior = [distances(si)[k] for k in keys]
                now = [distances(check)[k] for k in keys]
                if max(now) >= max(prior):
                    continue
                landing = [proposed.x, proposed.y]
                changes.append(
                    dict(
                        pair=row["name"],
                        net=current.net,
                        before=move["after"],
                        after=landing,
                        transitions=keys,
                        old_mil=prior,
                        new_mil=now,
                    )
                )
                moves[i] = dict(move, after=landing)
                used.add(i)
                board, si = candidate, check
                accepted = True
                break
            if accepted:
                break
    return board, si, dict(row, moves=moves), changes
