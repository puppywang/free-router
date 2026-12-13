"""Free a return window by rerouting the approach and two obstructing pairs together."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import permutations, product

from . import fit_stitch, stitch_push
from . import paired_bends as bends
from .branch_route import safe_drills
from .control_maze import protected
from .layer_fit import _axis
from .layout_relief import source_text
from .model import Via, is_gnd
from .pair_path import channels, transition_profile
from .refine import pair_nets, quality, reasons
from .return_slide import _valid_returns
from .return_window import ReturnWindow
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap, run_si
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside

MAX_GROWTH = 0.005
GRID = 0.125


def projected(board, dp):
    """Total parallel centre-line overlap within half a mil of requested pitch."""
    a, b = ([s for s in board.segs if s.net == n] for n in pair_nets(dp))
    pitch = dp["gap_mil"] + dp["width_mil"]
    length = 0.0
    for p in a:
        dx, dy = (p.x2 - p.x1) / p.length, (p.y2 - p.y1) / p.length
        for q in b:
            if q.layer != p.layer or abs(dx * (q.y2 - q.y1) - dy * (q.x2 - q.x1)) > 2e-5:
                continue
            x, y = q.x1 - p.x1, q.y1 - p.y1
            if abs(abs(x * dy - y * dx) - pitch) > 0.5:
                continue
            lo, hi = sorted((x * dx + y * dy, (q.x2 - p.x1) * dx + (q.y2 - p.y1) * dy))
            length += max(0, min(p.length, hi) - max(0, lo))
    return length


def patch(board, edits):
    return replace(board, segs=[s for i, t in enumerate(board.segs) for s in edits.get(i, [t])])


def _index(board):
    return SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)


def _nearest(board, net, point):
    sites = [(p.x, p.y) for p in board.nets()[net] if p.through] + [
        (v.x, v.y) for v in board.vias if v.net == net
    ]
    return min((math.dist(point, p) for p in sites), default=math.inf)


def _targets(board, si, limits, available):
    todo = []
    for dp in available.values():
        cap = limits.get(dp["name"])
        if cap is None:
            continue
        if not math.isfinite(cap) or cap <= 0:
            raise ValueError("Invalid return limit")
        for r in si["return_paths"]:
            if r["net"] not in pair_nets(dp) or r["need"] != "via" or len(r["plane_nets"]) != 1:
                continue
            ground = r["plane_nets"][0]
            if not is_gnd(ground) or ground not in board.planes:
                continue
            point = tuple(r["at"])
            distance = _nearest(board, ground, point)
            if distance > cap + 1e-7:
                todo.append((distance - cap, dp["name"], r["net"], point, ground))
    return sorted(todo, reverse=True)


def _sites(frame, center, cap, via, clear, wall, pm, layers, fills, index, stats):
    """Intersect a disk with the space between a landing and a growth-limited flank."""
    x, y = frame
    a, b = center
    candidates = []
    left, right = math.ceil((a + clear) / GRID), math.floor(min(a + cap, wall) / GRID)
    bottom, top = math.ceil((b - cap) / GRID), math.floor(b / GRID)
    if (right - left + 1) * (top - bottom + 1) > 131072:
        stats["disk_limit"] += 1
        return
    for i in range(left, right + 1):
        for j in range(bottom, top + 1):
            u, v = i * GRID, j * GRID
            radius = math.hypot(u - a, v - b)
            if radius <= cap:
                candidates.append((radius, u, v))
            if len(candidates) > 65536:
                stats["disk_limit"] += 1
                return
    for distance, u, v in sorted(candidates):
        stats["samples"] += 1
        p = (x[0] * u + y[0] * v, x[1] * u + y[1] * v)
        if not _covered(pm, via.net, layers, p, via.d / 2) or not _annulus(fills, layers, p, via.d / 2):
            continue
        new = replace(via, x=p[0], y=p[1])
        if inside(pm.b, hole(new)) and not index.blocker(hole(new)):
            stats["covered"] += 1
            yield new, u, v, distance


def _shapes(board, frame, arms, flank, cross, center, cap, via, pm, fills, metrics, group, stats):
    """Filter whole bundles. No intermediate partial route is ever installed."""
    dp, side, _ = group
    fixed = patch(board, {i: [] for r in (*arms, *flank, *cross[:2]) for i in r.ids})
    index = _index(fixed)

    def clearance(r):
        return via.d / 2 + r.line.w / 2 + index.required(hole(via), trace(r.line))

    lead, outer, offset = map(clearance, (arms[0], flank[0], cross[0]))
    base = flank[0].points[0][0]
    length = min(metrics[side["name"]]["path"][k]["mm"] for k in ("p", "n"))
    wall = base + length * MAX_GROWTH / (0.0254 * 2 * bends.BEND) - outer
    pitch = flank[1].points[0][0] - base
    pitch2 = cross[0].points[1][1] - cross[1].points[cross[2] + 1][1]
    try:
        fold_gain = projected(patch(board, bends.build(bends.fold(arms, 0), frame)), dp) - projected(
            board, dp
        )
    except ValueError:
        return
    # Advancing the two corners consumes at most one unit of axial overlap per mil.
    advance = math.floor(fold_gain / (GRID / 2)) * GRID / 2
    folds = []
    for shift in (advance, advance - pitch / 8, advance - pitch / 4, 0):
        if shift < 0:
            continue
        try:
            ed = bends.build(bends.fold(arms, shift), frame)
        except ValueError:
            continue
        if projected(patch(board, ed), dp) + 1e-6 >= projected(board, dp):
            folds.append((shift, ed))
    if not folds:
        return
    for new, u, v, distance in _sites(
        frame, center, cap, via, lead, wall, pm, board.planes[via.net], fills, index, stats
    ):
        depth = u + outer + GRID / 2 - base
        rise = cross[0].points[1][1] - v + offset + GRID
        if depth <= 0 or rise <= 0:
            continue
        lead_edit = None
        for shift, ed in folds:
            if all(_axis(trace(s), hole(new))[0] >= lead for lines in ed.values() for s in lines):
                lead_edit = ed
                break
        if lead_edit is None:
            continue
        # Reject a blocked sidestep before permuting the tuning lobes on the other layer.
        far = flank[1].points
        landing = far[-1][1] - (far[-1][0] - far[0][0])
        for offset_y, reserve in product((2.5, 1.5, 3.5, 2), (1.125, 1.5)):
            entry = v - offset_y * pitch
            tail = landing - reserve * pitch
            exit = tail - pitch
            try:
                side_edit = bends.build(bends.sidestep(flank, depth, entry, exit, tail), frame)
            except ValueError:
                continue
            if any(index.blocker(trace(s)) for seq in side_edit.values() for s in seq):
                stats["flank_blocked"] += 1
                continue
            for trim, allocation, reach in product(
                (0.25 * cross[0].line.w, 0.125 * cross[0].line.w, 0),
                bends.allocations(cross[3], pitch2),
                (5, 4, 3, 6),
            ):
                if trim >= rise or depth > trim + (arms[0].points[2][0] - arms[0].points[0][0]) + 1e-6:
                    continue
                if stats["bundles"] >= 256:
                    return
                stats["bundles"] += 1
                try:
                    crossing = bends.build(
                        bends.retreat(cross, rise, u + reach * pitch2, trim, allocation), frame
                    )
                except ValueError:
                    continue
                edits = {**lead_edit, **side_edit, **crossing}
                trial = replace(patch(board, edits), vias=[*board.vias, new])
                if sum(s.length for s in trial.segs) > sum(s.length for s in board.segs) + 1e-6:
                    continue
                if any(projected(trial, d) + 1e-6 < projected(board, d) for d in group):
                    stats["pitch"] += 1
                    continue
                ix = _index(trial)
                bodies = [hole(new)] + [trace(s) for seq in edits.values() for s in seq]
                if any(not inside(trial, o) or ix.blocker(o) for o in bodies):
                    stats["spacing"] += 1
                    continue
                yield (
                    trial,
                    {
                        "advance": shift,
                        "sidestep": depth,
                        "retreat": rise,
                        "trim": trim,
                        "lobes": [len(cross[3]), len(allocation[0]) + len(allocation[1])],
                        "distance_mil": distance,
                        "site": [new.x, new.y],
                        "removed": sorted(edits),
                    },
                )


def _validate(board, trial, metrics, group, series, z, fills, si):
    from .route_pairs import _check_copper, _reference_conflict

    for dp in group:
        old = metrics[dp["name"]]
        new = quality(trial, dp, z)
        if (
            set(reasons(old, new, MAX_GROWTH)) - {"no_gain"}
            or new["path"]["skew_mm"] > old["path"]["skew_mm"] + 1e-7
        ):
            raise ValueError("Pair regression")
        first, last = (transition_profile(b, q["path"], z)["steps"] for b, q in ((board, old), (trial, new)))
        if any(
            v[k] > u[k] + 1e-7 for u, v in zip(first, last, strict=True) for k in ("forward_mm", "reverse_mm")
        ):
            raise ValueError("Transition skew")
    _check_copper(trial, {n for dp in group for n in pair_nets(dp)})
    if _reference_conflict(trial, board.source["pair_reference_gap"]):
        raise ValueError("Reference clearance")
    safe_drills(trial, [trial.vias[-1]])
    final = run_si(trial)
    fit_stitch.validate(trial, {len(board.vias): fills}, final)
    if final["issues"] or not _valid_returns(si, final, {}):
        raise ValueError("Return or SI regression")
    if any(
        not c["accepted"] or c["skew_mm"] > prior["skew_mm"] + 1e-7
        for prior, c in zip(channels(board, series, z), channels(trial, series, z), strict=True)
    ):
        raise ValueError("Channel skew")


def optimize(board, log, limits, z, *, stats=None):
    """Attempt one atomic improvement. Limits map pair names to maximum mil."""
    if stats is None:
        stats = Counter()
    blocked = protected(board) | set(log["options"]["locked"])
    nets = board.nets()
    eligible = {
        d["name"]: d
        for d in board.diff_pairs
        if all(n not in blocked and len(nets.get(n, ())) == 2 for n in pair_nets(d))
    }
    si = run_si(board)
    pm = PlaneMap(board, si["config"])
    size = log["options"]["via_size"]
    for excess, name, net, at, ground in _targets(board, si, limits, eligible):
        if ground in blocked or ground not in log["ground_targets"]:
            continue
        dp = eligible[name]
        cap = limits[name]
        fills = _fills(source_text(board), ground, tuple(board.source["dsn_to_board_offset"]))
        proof = ReturnWindow(board, ground, size[0], fills).blockers(name, at, cap)
        required = set(proof.get("necessary", ()))
        cuts = set(proof["all"].get("cuts", ()))
        blockers = {
            s for s in required | cuts if s.startswith("pair/") and s[5:] in eligible and s[5:] != name
        }
        # On a narrow window an owner may block only the part of the disk with full raster coverage.
        others = sorted(s[5:] for s in (required if len(required) == 2 else blockers) if s in blockers)
        if not required or len(others) != 2 or not required <= blockers:
            stats["unsupported_window"] += 1
            continue
        metrics = {k: quality(board, eligible[k], z) for k in [name, *others]}
        path = metrics[name]["path"]
        if not path["symmetric"]:
            continue
        a, b = ("p", "n") if net == dp["p"] else ("n", "p")
        for step, other in zip(path[a]["transitions"], path[b]["transitions"], strict=True):
            if step["kind"] != "via" or tuple(step["xy"]) != at:
                continue
            runs = list(bends.chains(board, {n for k in metrics for n in pair_nets(eligible[k])}))
            for frame, local, arms in bends.approaches(runs, dp, at, tuple(other["xy"])):
                center = arms[0].points[-1]
                for side, cross in permutations(others):
                    group = (dp, eligible[side], eligible[cross])
                    args = (center, arms[0].line.layer, cap)
                    for flank, across in product(
                        bends.flanks(local, group[1], *args), bends.crossings(local, group[2], *args)
                    ):
                        stats["patterns"] += 1
                        via = Via(ground, *at, *size)
                        for trial, plan in _shapes(
                            board,
                            frame,
                            arms,
                            flank,
                            across,
                            center,
                            cap,
                            via,
                            pm,
                            fills,
                            metrics,
                            group,
                            stats,
                        ):
                            trial, moves = stitch_push.optimize(
                                trial, log, si, dp, ground, fills, set(metrics)
                            )
                            if any(k == name for _, k, *_ in _targets(trial, si, {name: cap}, {name: dp})):
                                stats["other_transition"] += 1
                                break
                            try:
                                _validate(
                                    board,
                                    trial,
                                    metrics,
                                    group,
                                    log.get("inferred_channels", []),
                                    z,
                                    fills,
                                    si,
                                )
                            except ValueError as e:
                                stats[str(e)] += 1
                                continue
                            plan.update(
                                moves=moves,
                                pair=name,
                                net=net,
                                at=at,
                                strict_mil=cap,
                                before_mil=excess + cap,
                                flank=side,
                                crossing=cross,
                                stats=dict(stats),
                            )
                            return trial, plan
