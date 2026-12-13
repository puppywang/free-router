"""Refit both layers of a differential corner, its via pair and a shared return."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass, replace
from itertools import pairwise, product

import numpy as np

from . import branch_route, ground_review
from .bundle_job import tracks
from .control_maze import protected
from .layout_relief import source_text
from .model import is_gnd
from .pair_path import channels
from .phase import _ends, _links, _next
from .refine import pair_nets, quality, reasons
from .return_balance import _xy
from .return_corridor import _needs, _sites
from .return_slide import _valid_returns
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap, run_si
from .spacing import SpacingIndex, octagonal_track_gap, trace
from .via_relief import hole, inside, tail

ROOT = math.sqrt(2)


def _add(p, x, y, u, h):
    return tuple(round(a + u * b + h * c, 6) for a, b, c in zip(p, x, y, strict=True))


def _direction(p, q):
    dx, dy = q[0] - p[0], q[1] - p[1]
    step = max(abs(dx), abs(dy))
    if step < 1e-6:
        return
    a, b = round(dx / step), round(dy / step)
    if abs(dx - step * a) > 1e-6 or abs(dy - step * b) > 1e-6:
        return
    return a, b


def _walk(board, links, lands, first):
    """Walk outwards from the plated centre up to the next fixed feature."""
    i, s = first
    a, b = _ends(s)
    points = [a, b]
    ids = [i]
    while len(ids) < 5 and (s.net, points[-1]) not in lands:
        edge = _next(links, s, ids[-1], points[-1])
        if not edge:
            break
        j, p = edge
        if j in ids or p in points or board.segs[j].arc >= 0 or board.segs[j].w != s.w:
            break
        points.append(p)
        ids.append(j)
    return ids, points


@dataclass(frozen=True)
class Corner:
    via: int
    x: tuple
    y: tuple
    entry: tuple
    exit: tuple
    diagonal: bool

    def draw(self, board, u, h, w, m):
        # Positive u pulls the via back from the outgoing straight.
        # Contract the entry jog by w and extend the exit bevel by m.
        def edit(arm, offsets):
            ids, points = arm
            moved = [_add(p, self.x, self.y, *off) for p, off in zip(points[:-1], offsets, strict=True)] + [
                points[-1]
            ]
            for i, (a, b), (p, q) in zip(ids, pairwise(points), pairwise(moved), strict=True):
                s = board.segs[i]
                if _direction(a, b) != _direction(p, q) or math.dist(p, q) < min(s.w, s.length) - 1e-6:
                    raise ValueError("collapsed corner")
                if _ends(s)[0] != a:
                    p, q = q, p
                yield i, replace(s, x1=p[0], y1=p[1], x2=q[0], y2=q[1])

        shift = (-u, h)
        legs = [shift, (-u, u - w), (-w, 0), (-w, -w)]
        out = [shift] * (1 + self.diagonal) + [(-m, h), (0, h + m)]
        return dict((*edit(self.entry, legs), *edit(self.exit, out)))

    def room(self, board, u, h):
        def spare(i):
            s = board.segs[i]
            return max(0, s.length - s.w)

        a = self.entry[0]
        b = self.exit[0]
        w = min(spare(a[3]) / ROOT, spare(a[1]) / ROOT + u)
        m = min(spare(b[-1]) - h, spare(b[-3]) + u)
        return w, m


def _corners(board, vi, links, lands):
    """Detect a coupled approach with a jog, and an outgoing bevel on a different layer."""
    arms = tail(board, board.vias[vi])
    if len(arms) != 2 or arms[0][1].layer == arms[1][1].layer or any(s.arc >= 0 for _, s in arms):
        return
    for start, end in (arms, arms[::-1]):
        a, p = _walk(board, links, lands, start)
        b, q = _walk(board, links, lands, end)
        if len(a) < 4 or len(b) < 3:
            continue
        y = _direction(p[1], p[0])
        x = _direction(p[2], p[1])
        if not x or not y or sum(map(abs, y)) != 1:
            continue
        # Travelling into the via, the first bevel is Y - X.
        x = tuple(i - j for i, j in zip(y, x, strict=True))
        if sum(map(abs, x)) != 1 or sum(i * j for i, j in zip(x, y, strict=True)):
            continue
        forward = tuple(i + j for i, j in zip(x, y, strict=True))
        if _direction(p[3], p[2]) != y or _direction(p[4], p[3]) != forward:
            continue
        diag = _direction(q[0], q[1]) == forward
        if len(b) < 3 + diag:
            continue
        if [_direction(s, t) for s, t in pairwise(q[diag : diag + 4])] != [x, forward, y]:
            continue
        yield Corner(vi, x, y, (a[:4], p[:5]), (b[: 3 + diag], q[: 4 + diag]), diag)


def _coupled(board, ids, dp):
    links = _links(board)
    lands = {(v.net, _xy(v)) for v in board.vias} | {(p.net, _xy(p)) for p in board.pads}
    pitch = dp["width_mil"] + dp["gap_mil"]
    for a, b in product(*(_corners(board, i, links, lands) for i in ids)):
        if (a.x, a.y) != (b.x, b.y):
            continue
        for arm1, arm2 in ((a.entry, b.entry), (a.exit, b.exit)):
            if board.segs[arm1[0][0]].layer != board.segs[arm2[0][0]].layer:
                break
            if any(math.dist(p, q) > 3 * pitch for p, q in zip(arm1[1][-3:-1], arm2[1][-3:-1], strict=True)):
                break
        else:
            yield a, b


def _landings(board, fixed, idx, si, via, need, ds, pitch):
    """Keep the incumbent as an option. Screen nearby sites against both plane contours."""
    g = via.net
    fills = _fills(source_text(board), g, tuple(board.source["dsn_to_board_offset"]))
    if not fills:
        return []
    pm = PlaneMap(fixed, si["config"])
    gap = max(fixed.rules.clearance_of(g), idx.gaps.get(("Via", "Via"), 0))
    layers = board.planes[g]

    def sites():
        yield _xy(via)
        for step, extent in ((0.5, 5), (max(1, pitch / 6), 10)):
            for i, j in product(range(-extent, extent + 1), repeat=2):
                yield via.x + step * i, via.y + step * j
        yield from _sites(board, need, ds, via, gap)

    points = set()
    for p in sites():
        pt = tuple(round(a, 4) for a in p)
        if pt in points or math.dist(pt, _xy(via)) > 2 * pitch:
            continue
        obj = replace(hole(via), points=(pt,))
        if not inside(board, obj) or idx.blocker(obj, gap):
            continue
        if any(o.net == g for o in idx.blockers(replace(obj, net=""), gap)):
            continue
        if _annulus(fills, layers, pt, obj.radius) and _covered(pm, g, layers, pt, obj.radius):
            points.add(pt)
    return sorted(points)


def _layouts(board, corners, via, sites, old, pitch):
    """Optimize the three annuli together before drawing the compensated bends."""
    a, b = corners
    reach = min(24, 2 * pitch)
    step = max(0.5, reach / 48)
    cap = math.floor(reach / step)
    sites = np.asarray(sites)
    gap = max(board.rules.clearance_of(via.net), board.source["editor_gaps"].get(("Via", "Via"), 0))
    gap = max(gap, board.source.get("plane_feedback", {}).get("guard_mil", 0))
    signals = [board.vias[k.via] for k in corners]
    clearance = [
        max(
            (v.d + via.d) / 2 + max(gap, board.rules.clearance_of(v.net)),
            (v.drill + via.drill) / 2 + board.source["hole_gap_mil"],
        )
        + 0.35
        for v in signals
    ]
    offsets = (
        np.array([(u, h) for u, h in product(range(-cap, cap + 1), repeat=2) if 0 < u * u + h * h <= cap * cap])
        * step
    )
    positions = (
        np.array([_xy(v) for v in signals])[None, :, :]
        + (offsets @ np.array([np.negative(a.x), a.y]))[:, None, :]
    )
    travel = np.linalg.norm(sites - np.array(_xy(via)), axis=1)
    layouts = []
    for start in range(0, len(offsets), 128):
        sample = positions[start : start + 128]
        distances = np.linalg.norm(sample[:, None, :, :] - sites[None, :, None, :], axis=3)
        legal = ((distances >= clearance) & (distances <= np.array(old) + 1e-7)).all(axis=2)
        worst = distances.max(axis=2)
        legal &= worst < max(old) - 0.1
        # Avoid moving an existing ground hole for sub-grid changes in the maximum.
        score = np.where(legal, worst + 0.2 * (travel > 1e-7) + 0.001 * travel, np.inf)
        for i in np.flatnonzero(legal.any(axis=1)):
            u, h = map(float, offsets[start + i])
            w, m = [
                math.floor(min(v) * 2 + 1e-6) / 2
                for v in zip(*(c.room(board, u, h) for c in corners), strict=True)
            ]
            if w < 0 or m < 0:
                continue
            for j in np.argsort(score[i], kind="stable")[:3]:
                if not legal[i, j]:
                    break
                rank = (float(score[i, j]), float(distances[i, j].sum()), math.hypot(u, h))
                layouts.append((rank, (u, h, w, m), tuple(sites[j].tolist()), distances[i, j].tolist()))
    return sorted(layouts)


def _screen(board, dp, corners, sites, idx, via, ds, limit, checks):
    gap = max(dp["gap_mil"], *(board.rules.clearance_of(n) for n in pair_nets(dp)))
    pitch = dp["width_mil"] + gap
    via_gap = max(
        gap,
        board.rules.clearance_of(via.net),
        idx.gaps.get(("Via", "Track"), 0) + 0.25,
        idx.gaps.get(("Track", "Via"), 0) + 0.25,
    )
    layouts = _layouts(board, corners, via, sites, ds, pitch)
    end_cache = {}

    def offered(u, h, w, available):
        # The two remote ends of the outgoing bevel depend on h and m only.
        # Test those once for all sites and all possible pulls along X.
        # The entry grows by h while the last straight loses h. Only
        # transverse travel, jog contraction and bevel growth affect length.
        min_m = (ROOT * u - 2 * (ROOT - 1) * w) / (2 - ROOT)
        for j in range(math.floor(2 * min(4 * pitch, available)), max(-1, math.floor(2 * min_m)), -1):
            m = j / 2
            if (h, m) not in end_cache:
                if checks["bevels"] >= limit:
                    return
                checks["bevels"] += 1
                shapes = []
                for c in corners:
                    a, b = c.exit[1][-3:-1]
                    p = _add(a, c.x, c.y, -m, h)
                    q = _add(b, c.x, c.y, 0, h + m)
                    old = board.segs[c.exit[0][-2]]
                    shapes.append(trace(replace(old, x1=p[0], y1=p[1], x2=q[0], y2=q[1])))
                end_cache[h, m] = all(inside(board, s) and not idx.blocker(s, gap) for s in shapes)
            if end_cache[h, m]:
                yield m

    for _, (u, h, w, available), pt, new in layouts:
        if checks["placements"] >= limit:
            break
        checks["placements"] += 1
        moved = {}
        for c in corners:
            v = board.vias[c.via]
            x, y = _add(_xy(v), c.x, c.y, -u, h)
            moved[c.via] = replace(v, x=x, y=y)
        if any(not inside(board, hole(v)) or idx.blocker(hole(v), gap) for v in moved.values()):
            continue
        ground = replace(via, x=pt[0], y=pt[1])
        for m in offered(u, h, w, available):
            if checks["draws"] >= limit:
                return
            checks["draws"] += 1
            try:
                edges = [c.draw(board, u, h, w, m) for c in corners]
            except ValueError:
                break
            wires = [[trace(s) for s in row.values()] for row in edges]
            if any(octagonal_track_gap(hole(ground), s) < via_gap - 1e-7 for row in wires for s in row):
                break
            if any(not inside(board, s) or idx.blocker(s, gap) for row in wires for s in row):
                break
            if any(
                a.layer == b.layer and octagonal_track_gap(a, b) < gap - 1e-7
                for a in wires[0]
                for b in wires[1]
            ):
                break
            if any(
                octagonal_track_gap(hole(v), s) < max(via_gap, idx.plane_guard - (0 if idx.full_width else s.radius)) - 1e-7
                for v in moved.values()
                for row in wires
                for s in row
                if s.net != v.net
            ):
                break
            edits = {i: s for row in edges for i, s in row.items() if board.segs[i] != s}
            yield moved, edits, ground, new, (u, h, w, m)
            break


def _candidates(board, dp, corners, k, need, ds, si, limit, checks):
    via = board.vias[k]
    pitch = dp["gap_mil"] + dp["width_mil"]
    changed = {i for c in corners for arm in (c.entry, c.exit) for i in arm[0]}
    fixed = replace(
        board,
        segs=[s for i, s in enumerate(board.segs) if i not in changed],
        vias=[v for j, v in enumerate(board.vias) if j not in (k, corners[0].via, corners[1].via)],
    )
    index = SpacingIndex(fixed, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    sites = _landings(board, fixed, index, si, via, need, ds, pitch)
    checks["sites"] += len(sites)
    if not sites:
        return
    for moved, edits, ground, new, params in _screen(board, dp, corners, sites, index, via, ds, limit, checks):
        moved[k] = ground
        trial = replace(
            board,
            segs=[edits.get(i, s) for i, s in enumerate(board.segs)],
            vias=[moved.get(i, v) for i, v in enumerate(board.vias)],
        )
        yield trial, edits, new, params


def _validate(board, trial, dp, ids, edits, si, z, series, ground, old):
    from .phase import _self_clear
    from .route_pairs import _check_copper, _check_si, _open

    names = set(pair_nets(dp))
    changed = {(board.vias[i].net, _xy(board.vias[i])): (trial.vias[i].net, _xy(trial.vias[i])) for i in ids}
    if len(changed) != 2:
        raise ValueError("Repeated transition")
    new = quality(trial, dp, z)
    why = set(reasons(old, new, 0)) - {"no_gain"}
    if why or new["path"]["skew_mm"] > old["path"]["skew_mm"] + 1e-7:
        raise ValueError("Pair regression")
    by_layer = {n: Counter() for n in names}
    for j, e in edits.items():
        by_layer[e.net][e.layer] += board.segs[j].length - e.length
    a, b = [by_layer[n] for n in pair_nets(dp)]
    if a.keys() != b.keys() or any(abs(a[k] - b[k]) > 1e-5 for k in a):
        raise ValueError("Unequal layer change")
    saving = sum(a.values()) * 0.0254
    if saving <= 1e-6:
        raise ValueError("No paired shortening")
    for l in ("p", "n"):
        prev, current = old["path"][l], new["path"][l]

        def steps(path, mapping):
            return [
                (t["kind"], t["layers"], t["mm"], mapping.get((dp[l], tuple(t["xy"])), (dp[l], tuple(t["xy"]))))
                for t in path["transitions"]
            ]

        if steps(prev, changed) != steps(current, {}) or abs(prev["mm"] - current["mm"] - saving) > 1e-6:
            raise ValueError("Different transition order or unequal shortening")
    subset = [i for i, s in enumerate(board.segs) if s.net in names]

    def part(b):
        return replace(b, segs=[b.segs[i] for i in subset], vias=[v for v in b.vias if v.net in names])

    if not _self_clear(part(board), part(trial), [j for j, i in enumerate(subset) if i in edits]):
        raise ValueError("New same-net contact")
    _check_copper(trial, names)
    if _open(trial)[0]:
        raise ValueError("Lost connectivity")
    final = run_si(trial)
    _check_si(si, final, names)
    if not _valid_returns(si, final, changed):
        raise ValueError("Return or reference regression")
    prior = {r["name"]: r["skew_mm"] for r in channels(board, series, z)}
    chain = channels(trial, series, z)
    if any(not r["accepted"] or r["skew_mm"] > prior[r["name"]] + 1e-7 for r in chain):
        raise ValueError("Increased series skew")
    drills = branch_route.safe_drills(trial, trial.vias)
    ground_review.review(trial, {ground})
    return new, saving, final, chain, drills


def optimize(board, report, z, series, locked, budget):
    """Search a bounded set of corners. The caller owns the entire empty-board rebuild."""
    if budget < 8 or report.get("return_corner") or not report.get("ground_targets"):
        return
    if not all(board.source.get(k) for k in ("dsn", "hole_gap_mil", "editor_gaps")):
        return
    fixed = protected(board) | set(locked)
    grounds = {n for n in report["ground_targets"] if is_gnd(n) and n not in fixed}
    if not grounds:
        return
    rows = [dict(r, moves=list(r["moves"])) for r in report["pairs"]]
    pairs = {
        d["name"]: d
        for d in board.diff_pairs
        if d["name"] in report["targets"] and not fixed.intersection(pair_nets(d))
    }
    results = {r["name"]: r for r in rows}
    si = run_si(board)
    if any(r["missing"] for r in si["return_paths"]):
        return
    indices = {(v.net, _xy(v)): i for i, v in enumerate(board.vias)}
    limit = min(5000, budget // 8)
    checks = Counter()
    rejected = Counter()
    for _, name, k, (i, j), need, ds in _needs(board, si, rows, grounds):
        if name not in pairs or rows[i]["name"] not in pairs or "path" not in results[name]["after"]:
            continue
        dp = pairs[name]
        if not all((r["net"], tuple(r["at"])) in indices for r in need):
            continue
        ids = [indices[r["net"], tuple(r["at"])] for r in need]
        for corners in _coupled(board, ids, dp):
            if checks["corners"] >= min(8, limit) or max(checks["placements"], checks["draws"]) >= limit:
                return
            checks["corners"] += 1
            old = quality(board, dp, z)
            for trial, edits, new, params in _candidates(board, dp, corners, k, need, ds, si, limit, checks):
                if checks["validations"] >= min(6, limit):
                    return
                checks["validations"] += 1
                try:
                    q, saving, last, chain, drills = _validate(
                        board, trial, dp, ids, edits, si, z, series, board.vias[k].net, old
                    )
                except ValueError as exc:
                    rejected[str(exc)] += 1
                    continue
                before, after = tracks(board), tracks(trial)

                def changes(key, items):
                    return [
                        dict(index=n, before=before[key][n], after=after[key][n])
                        for n in sorted(items)
                        if before[key][n] != after[key][n]
                    ]

                rows[i]["moves"][j] = dict(rows[i]["moves"][j], after=list(_xy(trial.vias[k])))
                results[name]["after"] = q
                event = dict(
                    pair=name,
                    via_indices=ids,
                    ground_index=k,
                    source_pair=rows[i]["name"],
                    move_index=j,
                    old_mil=ds,
                    new_mil=new,
                    axes=[corners[0].x, corners[0].y],
                    parameters_mil=dict(
                        zip(("pull", "advance", "contraction", "extension"), params, strict=True)
                    ),
                    lines=changes("lines", edits),
                    vias=changes("vias", [*ids, k]),
                    saved_per_leg_mm=saving,
                    before_sha256=hashlib.sha256(
                        json.dumps(before, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
                    ).hexdigest(),
                    checks=dict(checks),
                    rejected=dict(rejected),
                )
                return trial, dict(
                    report,
                    return_corner=event,
                    pairs=rows,
                    metrics=last["metrics"],
                    issues=last["issues"],
                    return_paths=last["return_paths"],
                    channels=chain,
                    drill_check=drills,
                )
