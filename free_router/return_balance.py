"""Allocate isolated, newly routed ground stitches across all measured transitions."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import combinations, product

import numpy as np

from .branch_route import safe_drills
from .control_maze import protected
from .layout_relief import source_text
from .model import is_gnd
from .return_refit import no_regression
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap, run_si
from .spacing import SpacingIndex
from .via_relief import hole, inside


def _xy(via):
    return via.x, via.y


def _movable(board, rows, ground):
    """Only stitches with one job owner and no other touching ground copper."""
    owners = {}
    for i, row in enumerate(rows):
        for j, m in enumerate(row["moves"]):
            if m.get("reason") == "stitch" and m["net"] == ground:
                owners.setdefault(tuple(m["after"]), []).append((i, j))
    index = SpacingIndex(board)
    positions = []
    for k, v in enumerate(board.vias):
        pt = _xy(v)
        if v.net != ground or len(owners.get(pt, ())) != 1:
            continue
        same = [
            o
            for o in index.blockers(replace(hole(v), net=""), board.rules.clearance_of(ground))
            if o.net == ground
        ]
        if len(same) != 1 or same[0].kind != "Via" or same[0].points != (pt,):
            continue
        positions.append((k, *owners[pt][0]))
    return positions


def _rings(board, paths, size, gap):
    """Sample around each via and perpendicular to the chord of nearby via pairs."""
    diameter, drill = size
    signals = {(v.net, _xy(v)): v for v in board.vias}
    radii = []
    for path in paths:
        v = signals[path["net"], tuple(path["at"])]
        radii.append(
            max((v.d + diameter) / 2 + gap, (v.drill + drill) / 2 + board.source["hole_gap_mil"]) + 0.4
        )
    for r, path in zip(radii, paths, strict=True):
        u, v = path["at"]
        for offset in (0, 2, 6, 12, 20, 32, 48, 64):
            if r + offset > path["nearest_mil"] + 0.1:
                break
            for k in range(32):
                ang = k * math.pi / 16
                yield u + (r + offset) * math.cos(ang), v + (r + offset) * math.sin(ang)
    for i, j in combinations(range(len(paths)), 2):
        p, q = paths[i], paths[j]
        a, b = complex(*p["at"]), complex(*q["at"])
        length = abs(a - b)
        if length < 1e-6 or length > p["nearest_mil"] + q["nearest_mil"] + 0.1:
            continue
        start = math.sqrt(max(0, max(radii[i], radii[j]) ** 2 - (length / 2) ** 2))
        for sign, step in product((-1, 1), (0, 1, 3, 6, 10, 16, 24, 36, 48, 64)):
            site = (a + b) / 2 + sign * 1j * (b - a) / length * (start + step)
            yield site.real, site.imag


def _coupled(chosen, places, distances, gaps, pitch, fixed, baseline, score):
    """Solve narrow pockets where either old annulus blocks both new sites.

    Rank complete two-site assignments. Neither intermediate geometry needs to
    be legal, but the two new holes must clear each other and every retained one.
    """
    winner = None
    pairs = sorted(
        (gaps[chosen[i], j], i, j)
        for i, j in combinations(range(len(chosen)), 2)
        if gaps[chosen[i], j] < 2 * pitch
    )
    for _, i, j in pairs[:32]:
        rest = [k for k in range(len(chosen)) if k not in (i, j)]
        nearby = (gaps[:, i] < pitch - 1e-7) & (gaps[:, j] < pitch - 1e-7)
        if rest:
            nearby &= (gaps[:, rest] >= pitch - 1e-7).all(axis=1)
        ids = np.flatnonzero(nearby)
        if len(ids) < 2:
            continue
        # Discard sites that cannot cover even one currently useful disk.
        useful = distances[ids] <= baseline + 1e-7
        ids = ids[useful.any(axis=1)]
        if len(ids) > 64:
            best = np.min(distances[ids] / np.maximum(baseline, 1e-6), axis=1)
            ids = ids[np.argsort(best, kind="stable")[:64]]
        left, right = np.triu_indices(len(ids), 1)
        u, v = ids[left], ids[right]
        legal = np.linalg.norm(places[u] - places[v], axis=1) >= pitch - 1e-7
        if not legal.any():
            continue
        base = np.minimum(fixed, distances[[chosen[k] for k in rest]].min(axis=0)) if rest else fixed
        options = np.minimum(base, np.minimum(distances[u], distances[v]))
        legal &= (options <= baseline + 1e-7).all(axis=1)
        acceptable = np.flatnonzero(legal)
        if not len(acceptable):
            continue
        cost = np.sort(options[acceptable].round(6), axis=1)
        idx = acceptable[np.lexsort(cost.T)[0]]
        value = tuple(sorted(options[idx].round(6), reverse=True))
        a, b = int(u[idx]), int(v[idx])
        if gaps[a, i] + gaps[b, j] > gaps[b, i] + gaps[a, j]:
            a, b = b, a
        trial = (value, i, j, a, b)
        if value < score and (winner is None or trial < winner):
            winner = trial
    return winner


def _search(targets, fixed, sites, chosen, pitch, baseline):
    """Compare complete assignments with a fixed via count. No distance may grow."""
    targets = np.asarray(targets)
    places = np.asarray(sites)
    distances = np.linalg.norm(places[:, None, :] - targets, axis=2)
    gaps = np.linalg.norm(places[:, None, :] - places[chosen], axis=2)

    def measure(selection):
        return np.minimum(fixed, distances[selection].min(axis=0))

    def key(row):
        return tuple(sorted(np.round(row, 6), reverse=True))

    chosen = list(chosen)
    score = key(measure(chosen))
    # Keep an explicit work bound even for large pools of potential sites.
    visits = max(1, min(3 * len(chosen), 32_000_000 // (len(chosen) * len(sites) * len(targets))))
    for _ in range(visits):
        winner = None
        for i in range(len(chosen)):
            rest = chosen[:i] + chosen[i + 1 :]
            old = measure(rest) if rest else fixed
            choices = np.minimum(distances, old)
            legal = (choices <= baseline + 1e-7).all(axis=1)
            legal &= ((gaps >= pitch - 1e-7) | (np.arange(len(chosen)) == i)).all(axis=1)
            legal &= choices.max(axis=1) <= score[0] + 1e-6
            ids = np.flatnonzero(legal)
            if not len(ids):
                continue
            ranked = np.sort(choices[ids].round(6), axis=1)
            order = np.lexsort(ranked.T)
            idx = ids[order[0]]
            next_score = key(choices[idx])
            rank = (next_score, gaps[idx, i], i, int(idx))
            if next_score < score and (winner is None or rank < winner):
                winner = rank
        if winner is None:
            joint = _coupled(chosen, places, distances, gaps, pitch, fixed, baseline, score)
            if not joint:
                break
            score, i, j, a, b = joint
            chosen[i], chosen[j] = a, b
            gaps[:, i] = np.linalg.norm(places - places[a], axis=1)
            gaps[:, j] = np.linalg.norm(places - places[b], axis=1)
            continue
        score, _, i, idx = winner
        chosen[i] = idx
        gaps[:, i] = np.linalg.norm(places - places[idx], axis=1)
    return chosen


def _propose(board, si, rows, net, limit):
    records = _movable(board, rows, net)
    if not records or len(records) > 48:
        return
    paths = [p for p in si["return_paths"] if p["need"] == "via" and p["plane_nets"] == [net]]
    if not paths or len(paths) > 96 or any(p["missing"] for p in paths):
        return
    indices = {t[0] for t in records}
    fixed = replace(board, vias=[v for k, v in enumerate(board.vias) if k not in indices])
    vias = [board.vias[k] for k, _, _ in records]
    sizes = {(v.d, v.drill) for v in vias}
    if len(sizes) != 1:
        return
    size = sizes.pop()
    starts = [_xy(v) for v in vias]
    targets = [tuple(p["at"]) for p in paths]
    other = [_xy(v) for v in fixed.vias if v.net == net] + [(p.x, p.y) for p in board.nets()[net] if p.through]

    def nearest(pts):
        return np.array([min((math.dist(pt, t) for pt in pts), default=math.inf) for t in targets])

    pinned = nearest(other)
    baseline = np.minimum(pinned, nearest(starts))
    layers = board.planes.get(net, ())
    if len(layers) < 2 or any(not {ref.split("/", 1)[0] for ref in r["refs"]} <= set(layers) for r in paths):
        return
    fills = _fills(source_text(board), net, tuple(board.source["dsn_to_board_offset"]))
    pm = PlaneMap(fixed, si["config"])
    if not fills or net not in pm.idx:
        return
    index = SpacingIndex(fixed, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    gap = max(board.rules.clearance_of(net), index.gaps.get(("Via", "Via"), 0))
    pitch = max(size[0] + gap, size[1] + board.source["hole_gap_mil"])
    seen = set(starts)
    sites = list(starts)

    def consider(points, cap):
        for pt in points:
            if len(seen) >= cap + len(starts):
                break
            xy = tuple(round(v, 4) for v in pt)
            if xy in seen:
                continue
            seen.add(xy)
            shape = replace(hole(vias[0]), points=(xy,))
            if not inside(fixed, shape) or index.blocker(shape, gap):
                continue
            if any(o.net == net for o in index.blockers(replace(shape, net=""), gap)):
                continue
            if _covered(pm, net, layers, xy, shape.radius) and _annulus(fills, layers, xy, shape.radius):
                sites.append(xy)

    consider(_rings(board, paths, size, gap), limit * 2 // 3)
    chosen = _search(targets, pinned, sites, list(range(len(starts))), pitch, baseline)
    for step in (2, 0.5, 0.125):
        if len(seen) >= limit + len(starts):
            break
        consider(
            (
                (sites[k][0] + i * step, sites[k][1] + j * step)
                for k in chosen
                for i, j in product(range(-2, 3), repeat=2)
            ),
            limit,
        )
        chosen = _search(targets, pinned, sites, chosen, pitch, baseline)
    ends = [sites[k] for k in chosen]
    after = np.minimum(pinned, nearest(ends))
    if (after > baseline + 1e-7).any() or max(baseline - after) < 0.1:
        return
    return (
        records,
        ends,
        dict(
            net=net,
            eligible=len(starts),
            checks=len(seen) - len(starts),
            sites=len(sites),
            before_max_mil=float(max(baseline)),
            after_max_mil=float(max(after)),
            before_sum_mil=float(sum(baseline)),
            after_sum_mil=float(sum(after)),
        ),
    )


def optimize(board, report, locked, budget):
    """Replace generated stitches as one transaction, retaining the previous route on failure."""
    import hashlib
    import json

    from . import ground_review, plane_access
    from .bundle_job import tracks
    from .route_pairs import _check_si, _open

    if not board.source.get("dsn") or not board.source.get("hole_gap_mil"):
        return
    grounds = set(report.get("ground_targets", {})) - set(locked) - protected(board)
    nets = sorted(n for n in grounds if is_gnd(n))
    if not nets:
        return
    before = run_si(board)
    if any(p["missing"] for p in before["return_paths"]):
        return
    rows = [dict(r, moves=list(r["moves"])) for r in report["pairs"]]
    changes = []
    stats = []
    current = board
    limit = min(16000, budget) // len(nets)
    for n in nets:
        plan = _propose(current, before, rows, n, limit)
        if plan is None:
            continue
        records, ends, meta = plan
        vias = list(current.vias)
        for (k, i, j), point in zip(records, ends, strict=True):
            via = vias[k]
            if point == _xy(via):
                continue
            m = rows[i]["moves"][j]
            changes.append(
                dict(
                    source_pair=rows[i]["name"],
                    move_index=j,
                    via_index=k,
                    net=n,
                    before=m["after"],
                    after=list(point),
                )
            )
            rows[i]["moves"][j] = dict(m, after=list(point))
            vias[k] = replace(via, x=point[0], y=point[1])
        current = replace(current, vias=vias)
        stats.append(meta)
    if not changes:
        return
    drills = safe_drills(current, current.vias)
    if _open(current)[0]:
        raise ValueError("Lost connectivity after return redistribution")
    final = run_si(current)
    _check_si(before, final, {r["net"] for r in before["return_paths"]})
    if not no_regression(before, final):
        raise ValueError("Return distance regression")
    ground_review.review(current, {s["net"] for s in stats})
    for s in stats:
        if not all(plane_access.assess(current, s["net"], cell)["model_connected"] for cell in (2, 1)):
            raise ValueError("New stitch misses a ground plane")
    previous = json.dumps(tracks(board), ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    event = dict(before_sha256=hashlib.sha256(previous).hexdigest(), planes=stats, changes=changes)
    return current, dict(
        report,
        pairs=rows,
        return_balance=event,
        drill_check=drills,
        metrics=final["metrics"],
        issues=final["issues"],
        return_paths=final["return_paths"],
    )
