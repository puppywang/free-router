"""Resolve reference-gap conflicts by fitting adjoining pairs in a shared local model."""

from __future__ import annotations

from collections import Counter

import numpy as np

from . import layer_fit as lf
from . import linear_move
from . import prefix_fit as pf
from .branch_route import safe_drills
from .control_maze import eligible, protected
from .pair_path import channels, transition_profile
from .phase import _ends
from .refine import pair_nets
from .return_balance import _xy
from .return_slide import _valid_returns
from .si import run_si
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside


def _piece(board, dp, old, geometry, others, reach, z, depth, sites, compact):
    model = lf._model(
        board,
        dp,
        *geometry,
        reach,
        True,
        sites,
        local=True,
        joint=others,
        planar=not geometry[0],
        compact=compact,
    )
    if not model:
        return
    path = old["path"]
    legs = [pf._walk(board, path[key], model, depth) for key in ("p", "n")]
    if any(leg is None for leg in legs):
        return
    pf._coverage(board, dp, model, reach)
    matches = pf._overlaps(dp, model)
    profile = transition_profile(board, path, z)
    total = (path["p"]["mm"] - path["n"]["mm"]) / pf.MIL_MM
    # Constrain accumulated P-N differences from either end of every path.
    for step, a, b in zip(profile["steps"], *legs, strict=True):
        dist = (step["p_mm"] - step["n_mm"]) / pf.MIL_MM
        for delta in (dist, dist - total):
            model[2].extend(((a - b, abs(delta) - delta), (b - a, abs(delta) + delta)))
    return model, matches


def _cross(index, a, b, reach, reserve):
    """Project coupled objects onto separating axes with both sides free to move."""
    cost, _, limits, free, copper, vias = a
    zero = np.zeros((2, len(cost)))
    shapes = [trace(s) for s in copper.values()] + [hole(v) for v in vias.values()]
    for obj in shapes:
        for other in b:
            if obj.kind == other.kind == "Track" and obj.layer != other.layer:
                continue
            gap, axis = lf._axis(obj, other)
            bound = index.required(obj, other) + obj.radius + other.radius
            slack = gap - bound
            if slack > reach * 2.83 + 0.25:
                continue
            axis = np.asarray(axis)
            bad = slack < -1e-7
            if bad and {obj.kind, other.kind} != {"Via", "Track"}:
                return False
            # t=0 leaves the incumbent feasible, t=1 repairs every deficit.
            # Each endpoint can move, so keep all support inequalities.
            for p in obj.points:
                for q in other.points:
                    delta = free.get((obj.net, p), zero) - free.get((other.net, q), zero)
                    row = axis @ delta
                    rhs = axis @ np.subtract(q, p) - bound
                    if bad:
                        row[-1] = reserve - slack
                        rhs -= slack
                    else:
                        rhs -= 0.002
                    if np.any(row):
                        limits.append((row, max(0.0, rhs)))
    return True


def _combine(board, parts, reach, reserve, *, compact=False):
    size = 1 + sum(len(m[0]) for m, _ in parts)
    if size > 321 or sum(len(m[2]) for m, _ in parts) > 24000:
        return
    cost = np.zeros(size)
    cost[-1] = 1
    equal, limits, free, copper, vias = [], [(cost.copy(), 1.0)], {}, {}, {}
    joint = (cost, equal, limits, free, copper, vias)
    ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    matches = []
    start = 0
    for (unit, eq, lim, moves, lines, holes), spans in parts:

        def pad(x):
            result = np.zeros(x.shape[:-1] + (size,))
            result[..., start : start + len(unit)] = x
            return result

        # A bounded secondary length objective for smaller chains. The final
        # variable must still reach 1; no partial clearance solution can pass.
        if compact and len(unit) <= 128:
            cost[start : start + len(unit)] = 0.1 * unit
        equal.extend(pad(row) for row in eq)
        limits.extend((pad(row), rhs) for row, rhs in lim)
        free.update({k: pad(m) for k, m in moves.items()})
        matches.append([[(pad(row), rhs) for row, rhs in group] for group in spans])
        shapes = [trace(s) for s in lines.values()] + [hole(v) for v in holes.values()]
        if not _cross(ix, joint, shapes, reach, reserve):
            return
        copper.update(lines)
        vias.update(holes)
        start += len(unit)
    return joint, matches


def _solve(combined, counts, budget, *, minimum=1.0):
    """Require full repair unless maximising an optional gain on feasible copper."""
    model, matches = combined
    cost, eq, limits = model[:3]
    travel = np.full(len(cost), 0.00001)
    travel[-1] = 0
    for _ in range(12):
        cap = min(1024, budget - counts["pivots"])
        if cap < 32 or len(limits) > 26000:
            return
        counts["solves"] += 1
        # A proved stationary optimum uses only its actual pivot count.
        answer = linear_move.maximize(cost, eq, limits, cap, travel=travel, allow_stationary=True)
        counts["pivots"] += answer[1] + 1 if answer else cap
        if not answer or answer[0][-1] < minimum - 1e-7:
            counts["infeasible"] += 1
            return
        x = answer[0]
        ok = True
        for spans in matches:
            cuts = [max(opts, key=lambda p: p[0] @ x - p[1]) for opts in spans]
            row = sum((p[0] for p in cuts), np.zeros(len(x)))
            rhs = sum(p[1] for p in cuts)
            if row @ x > rhs + 1e-7:
                ok = False
                limits.append((row, rhs))
                counts["cuts"] += 1
        if ok:
            return x


def _via_piece(board, name, reach):
    """Translate a two-terminal signal via only along its collinear landing tracks."""
    vias = {i: v for i, v in enumerate(board.vias) if v.net == name}
    if len(vias) != 1 or len(board.nets().get(name, ())) != 2:
        return
    v = next(iter(vias.values()))
    lines = {i: s for i, s in enumerate(board.segs) if s.net == name}
    adjacent = [s for s in lines.values() if _xy(v) in _ends(s)]
    if (
        len(adjacent) != 2
        or adjacent[0].layer == adjacent[1].layer
        or any(s.arc >= 0 or s.scale != 1 or s.length <= s.w for s in adjacent)
    ):
        return

    def ray(s):
        a, b = _ends(s)
        return np.subtract(a if b == _xy(v) else b, _xy(v)) / s.length

    axis = ray(adjacent[0])
    if np.linalg.norm(axis + ray(adjacent[1])) > 1e-9:
        return
    # Positive travel shortens the first arm, negative travel the second.
    bounds = [
        (np.array([sign]), min(reach, s.length - s.w)) for sign, s in zip((1.0, -1.0), adjacent, strict=True)
    ]
    return (np.zeros(1), [], bounds, {(name, _xy(v)): axis[:, None]}, lines, vias), []


def _check_slides(board, trial, signals, names, z, si, moved):
    from .route_pairs import _check_copper, _check_si
    from .signal_maze import _paths

    idx = SpacingIndex(trial, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    for a, b in zip(board.segs + board.vias, trial.segs + trial.vias, strict=True):
        if a.net in names and a != b:
            body = trace(b) if hasattr(b, "w") else hole(b)
            if not inside(trial, body) or idx.blocker(body):
                raise ValueError("Blocked signal slide")
    _check_copper(trial, names)
    records = []
    for name in sorted(names):
        paths = _paths(board, trial, name, z, 0)
        if len(paths) != 1 or abs(paths[0]["mm"] - paths[0].pop("before_mm", float("inf"))) > 1e-7:
            raise ValueError("Moved signal changed path length")
        records.append(dict(net=name, before=signals[name]["paths"], after=paths))
    last = run_si(trial)
    _check_si(si, last, names)
    if not _valid_returns(si, last, moved):
        raise ValueError("Return regression after signal slide")
    return records, last


def _accept(board, trial, pairs, rows, geometry, si, z, series, reach, depth, signals, ordinary, sites):
    from .route_pairs import _open, _reference_conflict

    if _reference_conflict(trial, board.source["pair_reference_gap"]):
        raise ValueError("Reference conflict remains")
    moves = {(a.net, _xy(a)): (b.net, _xy(b)) for a, b in zip(board.vias, trial.vias, strict=True) if a != b}
    changed = {a.net for a, b in zip(board.segs, trial.segs, strict=True) if a != b}
    groups = []
    for dp, geo in zip(pairs, geometry, strict=True):
        if not changed.intersection(pair_nets(dp)):
            continue
        key = dp["name"]
        old = rows[key]["after"]
        new, last = lf._validate(
            board, trial, dp, old, si, z, series, geo[1], sites.get(key), local=True, joint_moves=moves
        )
        prior, after = (transition_profile(b, q["path"], z) for b, q in ((board, old), (trial, new)))
        if any(
            b[k] > a[k] + 1e-7
            for a, b in zip(prior["steps"], after["steps"], strict=True)
            for k in ("forward_mm", "reverse_mm")
        ):
            raise ValueError("Accumulated skew regression")
        saved = [old["path"][k]["mm"] - new["path"][k]["mm"] for k in ("p", "n")]
        if min(saved) < -1e-7 or abs(saved[0] - saved[1]) > 1e-7:
            raise ValueError("Unbalanced shortening")
        groups.append(
            dict(
                pair=key,
                before=old,
                after=new,
                old_profile=prior,
                new_profile=after,
                reach_mil=reach,
                scale=1.0,
                pinned=depth,
            )
        )
    edited_pairs = {g["pair"] for g in groups}
    if any(
        board.vias[i] != trial.vias[i] and key not in edited_pairs for key, ids in sites.items() for i in ids
    ):
        raise ValueError("Unrelated stitch movement")
    slides = []
    if changed & ordinary:
        slides, last = _check_slides(board, trial, signals, changed & ordinary, z, si, moves)
    if not (groups or slides) or _open(trial)[0]:
        raise ValueError("Empty or disconnected repair")
    return groups, slides, last


def _regions(edges):
    """Group conflict indices by shared electrical owner, independently of geometry or labels."""
    by_owner = {}
    for i, edge in enumerate(edges):
        for owner in edge:
            by_owner.setdefault(owner, set()).add(i)
    unseen = set(range(len(edges)))
    while unseen:
        stack = [min(unseen)]
        component = []
        while stack:
            i = stack.pop()
            if i not in unseen:
                continue
            unseen.remove(i)
            component.append(i)
            for owner in edges[i]:
                stack.extend(by_owner[owner] & unseen)
        yield sorted(component)


def _fixed(board, nets):
    # A locked, branched or non-signal obstacle may supply the fixed side
    # of a separating constraint. It has no displacement columns.
    copper = {i: s for i, s in enumerate(board.segs) if s.net in nets}
    vias = {i: v for i, v in enumerate(board.vias) if v.net in nets}
    return (np.zeros(0), [], [], {}, copper, vias), []


def _geometry(board, dp, q, si):
    path = q.get("path")
    if not path or not path["symmetric"] or q["uncoupled_mid_mm"] or q["unpaired_vias"]:
        return
    steps = [t for leg in ("p", "n") for t in path[leg]["transitions"]]
    if not steps:
        # A single routing layer still has signed length, direction, pitch
        # and overlap constraints, but no return or prefix equations.
        nets = pair_nets(dp)
        if (
            not any(v.net in nets for v in board.vias)
            and len({s.layer for s in board.segs if s.net in nets}) == 1
        ):
            return [], {}
    elif all(t["kind"] == "via" for t in steps):
        return lf._geometry(board, dp, q, si, local=True)


def _exchange_sites(board, report, geometry, blocked, si):
    """Reuse only isolated return vias created by this job's signal-via exchange."""
    from .fit_stitch import select, validate
    from .layout_relief import source_text
    from .route_returns import _fills

    exchange = report.get("return_exchange") or {}
    if not board.source.get("dsn") or "dsn_to_board_offset" not in board.source:
        return {}
    choices = {}
    for event in exchange.get("events", ()):
        net = event["ground"]
        if net in blocked or net not in report["ground_targets"] or net not in board.planes:
            continue
        match = [i for i, v in enumerate(board.vias) if v.net == net and _xy(v) == tuple(event["site"])]
        if len(match) != 1:
            continue
        i = match[0]
        fills = _fills(source_text(board), net, tuple(board.source["dsn_to_board_offset"]))
        if fills and all(fills.get(layer) for layer in board.planes[net]):
            try:
                validate(board, {i: fills}, si)
            except ValueError:
                continue
            choices[i] = (None, None, fills)
    used, sites = set(), {}
    for key, (_, geo) in geometry.items():
        owned = select(board, choices, si, geo[1], used)
        if owned:
            sites[key] = owned
            used.update(owned)
    return sites


def _repair_region(
    board, region, nodes, geometry, rows, ordinary, reach, depth, reserve, z, counts, limit, sites, compact
):
    nets = set().union(*(nodes[n] for n in region))
    if sum(s.net in nets for s in board.segs) > 180:
        return
    parts = []
    for owner in sorted(region):
        kind, key = owner
        if kind == "pair" and key in geometry:
            dp, geo = geometry[key]
            part = _piece(
                board,
                dp,
                rows[key]["after"],
                geo,
                nets - nodes[owner],
                reach,
                z,
                depth,
                sites.get(key),
                compact,
            )
        elif kind == "signal" and key in ordinary:
            part = _via_piece(board, key, reach)
        else:
            part = _fixed(board, nodes[owner])
        if not part:
            return
        parts.append(part)
    combined = _combine(board, parts, reach, reserve, compact=compact)
    if not combined:
        return
    x = _solve(combined, counts, limit)
    if x is not None:
        return lf._build(board, combined[0], x, 1.0)


def optimize(board, report, z, series, locked, budget):
    """Repair the conflict component before escalating to a whole-board reroute."""
    from .route_pairs import _reference_conflicts

    if (
        budget < 512
        or not report.get("ground_targets")
        or report.get("reference_fit")
        or not all(board.source.get(k) for k in ("hole_gap_mil", "editor_gaps", "pair_reference_gap"))
    ):
        return
    by_net = {n: d for d in board.diff_pairs for n in pair_nets(d)}
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    signals = {s["net"]: s for s in report.get("signals", ())}
    participants, nodes = {}, {}
    conflicts, edges = [], []
    for c in _reference_conflicts(board, board.source["pair_reference_gap"]):
        edge = []
        for k in ("track", "via"):
            d = by_net.get(c[k])
            if d and d["name"] in rows and d["name"] in report["targets"]:
                owner = ("pair", d["name"])
                participants[d["name"]] = d
                nodes[owner] = set(pair_nets(d))
            elif not d and k == "via":
                owner = ("signal", c[k])
                nodes[owner] = {c[k]}
            else:
                return
            edge.append(owner)
        edges.append(edge)
        conflicts.append(c)
        if len(conflicts) > 24:
            return
    if not conflicts:
        return
    regions = list(_regions(edges))
    components = [{owner for i in region for owner in edges[i]} for region in regions]
    blocked = protected(board) | set(locked)
    si = run_si(board)
    if any(r["missing"] for r in si["return_paths"]):
        return
    geometry = {}
    for key, dp in sorted(participants.items()):
        if not blocked.intersection(pair_nets(dp)):
            geo = _geometry(board, dp, rows[key]["after"], si)
            if geo:
                geometry[key] = dp, geo
    others = {key for kind, key in nodes if kind == "signal"}
    ordinary = {
        key
        for key in others & eligible(board, locked) & signals.keys() & set(report.get("signal_targets", ()))
        if "stitch_exchange" not in signals[key] and _via_piece(board, key, 4)
    }
    if any(
        not any(key in (geometry if kind == "pair" else ordinary) for kind, key in edge) for edge in edges
    ):
        return
    pairs = [dp for dp, _ in geometry.values()]
    shapes = [geo for _, geo in geometry.values()]
    limit = min(4096, budget)
    counts, rejected = Counter(), Counter()
    stages = ((4, 2, 0.2), (4, 2, 0.025), (8, 2, 0.002), (8, 0, 0.002))
    for step, (reach, depth, reserve) in enumerate((*stages, stages[-1])):
        if counts["pivots"] >= limit:
            break
        compact = step == len(stages)
        sites = _exchange_sites(board, report, geometry, blocked, si) if compact else {}
        # Later regions see the earlier regions' copper. A rejected stage
        # discards the entire set, including any successful partial repairs.
        trial = board
        for region in components:
            if counts["pivots"] >= limit:
                trial = None
                break
            trial = _repair_region(
                trial,
                region,
                nodes,
                geometry,
                rows,
                ordinary,
                reach,
                depth,
                reserve,
                z,
                counts,
                limit,
                sites,
                compact,
            )
            if trial is None:
                break
        if trial is None:
            continue
        try:
            groups, slides, last = _accept(
                board, trial, pairs, rows, shapes, si, z, series, reach, depth, signals, ordinary, sites
            )
        except ValueError as error:
            rejected[str(error)] += 1
            continue
        for group in groups:
            rows[group["pair"]]["after"] = group["after"]
        plan = pf.record(board, trial, groups, counts, rejected)
        plan.update(participants=sorted(participants), conflicts=conflicts, reserve_mil=reserve)
        plan["regions"] = regions
        if compact:
            plan["compact"] = True
            plan["exchange_stitches"] = [
                dict(index=i, pair=key)
                for key, ids in sites.items()
                for i in ids
                if board.vias[i] != trial.vias[i]
            ]
        if others - ordinary:
            plan["fixed_signals"] = sorted(others - ordinary)
        patch = {}
        if ordinary:
            plan.update(ordinary=sorted(ordinary), slides=slides, reach_mil=reach)
            for step in slides:
                name = step["net"]
                signals[name] = dict(signals[name], paths=step["after"])
            patch["signals"] = list(signals.values())
        return trial, dict(
            report,
            **patch,
            reference_fit=plan,
            pairs=list(rows.values()),
            channels=channels(trial, series, z),
            drill_check=safe_drills(trial, trial.vias),
            return_paths=last["return_paths"],
            metrics=last["metrics"],
            issues=last["issues"],
        )
