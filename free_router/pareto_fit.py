"""Refine a routed board with per-leg floors and measured Pareto selection."""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

from . import (
    fit_stitch,
    joint_fit,
    launch_fit,
    layer_fit,
    linear_move,
    parallel_fit,
    shared_stitch,
    transition_balance,
    transition_check,
    via_sweep,
)
from .control_maze import protected
from .copper import pad_trace_contacts
from .link_job import require
from .pair_path import transition_profile, validate_z
from .phase import _ends
from .refine import pair_nets, quality
from .return_balance import _xy
from .si import run_si


def margin_failures(before, after, goal):
    """Ground vias left below ``min(old margin, goal)``; ``None`` without calibration."""
    cfg = before.source.get("plane_feedback")
    if goal is None or not cfg:
        return set()
    from .fit_ground import margins

    old, new = margins(before, cfg), margins(after, cfg)
    if old.keys() != new.keys():
        return set(new)
    return {i for i, m in new.items() if m < min(old[i], goal) - 1e-7}


def _anchors(board, d, model):
    """A pad can short several successive edges. Hold their common vertices."""
    _, equal, limits, free, copper, _ = model
    for name in pair_nets(d):
        lines = [s for s in copper.values() if s.net == name]
        for pad in board.nets()[name]:
            points = Counter(
                p for s in lines if list(pad_trace_contacts(pad, s)) for p in _ends(s)
            )
            for p, count in points.items():
                if count > 1:
                    equal.extend(free.get((name, p), ()))
        minimum = min(s.length for s in lines)
        for s in lines:
            a, b = _ends(s)
            diff = free.get((name, a), 0.0) - free.get((name, b), 0.0)
            if isinstance(diff, np.ndarray):
                limits.append((np.subtract(b, a) @ diff / s.length, s.length - minimum))


def _model(board, d, old, profile, geom, sites, shared, reach):
    problem = transition_balance._prepare(
        board,
        d,
        old,
        sites,
        geom,
        reach,
        masked_caps=True,
        variable_pitch=True,
        disk_sides=40,
    )
    require(problem is not None, "No transition model")
    model, rows, matches = problem
    launch_fit.constrain(board, d, model)
    shared_stitch.constrain(board, model, shared)
    via_sweep._bars(model)
    _, _, limits, free, _, _ = model
    skew = np.zeros_like(model[0])
    returns = skew.copy()
    total = (old["path"]["p"]["mm"] - old["path"]["n"]["mm"]) / 0.0254
    for step, row in zip(profile["steps"], rows, strict=True):
        prefix = (step["p_mm"] - step["n_mm"]) / 0.0254
        for offset in (prefix, prefix - total):
            for sign in (-1, 1):
                limits.append((row * sign, abs(offset) - sign * offset))
            if abs(offset) > 0.001:
                skew -= math.copysign(0.5, offset) * row
    gradients = transition_balance.gradients(d, model)
    limits.extend((-g, 0.0) for g in gradients)
    for key, pt in geom[1].items():
        via = next(v for v in board.vias if _xy(v) == pt)
        shift = free.get(key, 0.0) - free.get((via.net, pt), 0.0)
        if isinstance(shift, np.ndarray):
            returns += np.subtract(pt, key[1]) @ shift / math.dist(pt, key[1])
    _anchors(board, d, model)
    return model, matches, skew, returns, gradients.sum(axis=0)


def _guard_cells(board, model, sites, si):
    """Keep stitch samples in the same cells and signal antipads outside their centres.

    A sampled clearance failure can be fixed by moving the nearby signal
    via at the same time. Use supporting lines for nearby disk constraints.
    Exact polygon and raster tests are repeated on the proposed board.
    """
    if not sites:
        return
    from .si import PlaneMap

    pm = PlaneMap(board, si["config"])
    cell = pm.cell
    start = np.array([pm.x0, pm.y0])
    _, _, limits, free, _, vias = model
    reserve = min(0.002, cell / 100)
    for i in sorted(sites):
        v = board.vias[i]
        pt = np.array(_xy(v))
        centre = start + cell * (np.floor((pt - start) / cell) + 0.5)
        for row, offset in zip(free[v.net, _xy(v)], centre - pt, strict=True):
            limits.append((row, offset + cell / 2 - reserve))
            limits.append((-row, cell / 2 - offset - reserve))
        extent = v.d / 2 + cell
        count = math.ceil(extent / cell)
        require(count <= 64, "Plane guard exceeds local limit")
        for j, w in vias.items():
            if j in sites or (w.net, _xy(w)) not in free:
                continue
            radius = w.d / 2 + pm.clear + reserve
            if math.dist(centre, _xy(w)) > extent + radius + cell:
                continue
            for x in range(-count, count + 1):
                for y in range(-count, count + 1):
                    if math.hypot(x, y) * cell > extent + 1e-9:
                        continue
                    delta = centre + cell * np.array([x, y]) - _xy(w)
                    dist = math.hypot(*delta)
                    if dist >= radius + 0.6 * cell:
                        continue
                    require(dist > 1e-8, "Ambiguous antipad direction")
                    limits.append((delta @ free[w.net, _xy(w)] / dist, dist - radius))
                    require(len(limits) <= 24000, "Plane guard exceeds local limit")


def _solve(board, d, built, base, weights, pins, stats, limit):
    model, matches, *objectives = built
    cost = sum(v * w for v, w in zip(objectives, weights, strict=True))
    equal = list(model[1])
    limits = list(model[2])
    for i in sorted(pins):
        via = board.vias[i]
        equal.extend(model[3][via.net, _xy(via)])
    for _ in range(10):
        cap = min(1024, limit - stats["pivots"])
        if cap < 32:
            return
        x = linear_move.restore(
            cost, equal, (), limits, stats, cap=cap, charge_failure=True
        )
        if x is None or cost @ x < 1e-6:
            return
        active = [max(opts, key=lambda p: p[0] @ x - p[1]) for opts in matches]
        row = sum((p[0] for p in active), np.zeros_like(cost))
        rhs = sum(p[1] for p in active)
        if row @ x > rhs + 1e-7:
            limits.append((row, rhs))
            stats["cuts"] += 1
            continue
        trial = layer_fit._build(board, model, x, 1.0)
        cuts = transition_balance._feedback(d, model, trial, x, base, restore=True)
        if cuts:
            limits.extend(cuts)
            stats["coverage_cuts"] += len(cuts)
            continue
        return trial


def _floors(a, b, d):
    for n in pair_nets(d):
        old, new = (min(s.length for s in t.segs if s.net == n) for t in (a, b))
        require(new >= old - 1e-6, "Shorter minimum segment")
    launch_fit.check(a, b, d)


def _metrics(group, return_gain):
    # Units are explicit. No sum of distances and skew is used to rank boards.
    coverage = {
        field: min(
            group["coverage"][k][field] - group["old_coverage"][k][field]
            for k in ("p", "n")
        )
        for field in ("parallel_mm", "near_mm", "within_two_pitches_mm")
    }
    return {
        "peak_mm": group["before"]["peak_mm"] - group["after"]["peak_mm"],
        **coverage,
        "return_mil": return_gain,
    }


def _useful(metrics):
    return any(v >= (0.05 if k == "return_mil" else 0.005) for k, v in metrics.items())


def _dominates(a, b):
    return all(a[k] >= b[k] - 1e-7 for k in b) and any(a[k] > b[k] + 1e-7 for k in b)


def _rank(metrics):
    # Preserve the highest attainable skew improvement, then favour coverage.
    return tuple(
        round(metrics[k], 6)
        for k in (
            "peak_mm",
            "parallel_mm",
            "return_mil",
            "near_mm",
            "within_two_pitches_mm",
        )
    )


def _radii(reach):
    return tuple(dict.fromkeys((reach, min(5.0, reach), min(1.0, reach))))


def _directions(plane_aware):
    return ((1, 2, 1) if plane_aware else (10, 1, 1), (10, 10, 1), (1, 100, 0.1))


def _search(
    board,
    d,
    old,
    profile,
    geom,
    sites,
    shared,
    si,
    z,
    series,
    locked,
    reach,
    stats,
    rejected,
    limit,
    plane_aware,
    margin_goal=None,
):
    base = parallel_fit.measure(board, d)
    front = []
    seen = set()
    all_sites = transition_balance.available(board, set())
    baseline = _plane_flags(board, all_sites, si)
    for radius in _radii(reach):
        if stats["pivots"] + 32 > limit:
            break
        try:
            built = _model(board, d, old, profile, geom, sites, shared, radius)
            if plane_aware:
                _guard_cells(board, built[0], sites, si)
        except ValueError as exc:
            rejected[str(exc)] += 1
            continue
        for weights in _directions(plane_aware):
            pins = set()
            for _ in range(3):
                trial = _solve(board, d, built, base, weights, pins, stats, limit)
                if trial is None:
                    break
                bad = joint_fit._plane_failures(board, trial, si, sites)
                if bad:
                    stats["plane_retries"] += 1
                    pins.update(bad)
                    continue
                thin = margin_failures(board, trial, margin_goal)
                if thin:
                    movable = thin.intersection(sites) - pins
                    if movable:
                        stats["margin_retries"] += 1
                        pins.update(movable)
                        continue
                    rejected["Ground margin regression"] += 1
                    break
                key = tuple(_ends(trial.segs[i]) for i in built[0][4]) + tuple(
                    _xy(trial.vias[i]) for i in sites
                )
                if key in seen:
                    break
                seen.add(key)
                stats["checked"] += 1
                try:
                    _floors(board, trial, d)
                    latest, group = transition_balance._validate(
                        board,
                        trial,
                        d,
                        old,
                        profile,
                        si,
                        z,
                        series,
                        geom,
                        sites,
                        True,
                        base,
                        coordinated=True,
                    )
                    shared_stitch.evidence(board, trial, si, latest, locked)
                    require(
                        _plane_flags(trial, all_sites, latest).items()
                        <= baseline.items(),
                        "Lost conservative ground coverage",
                    )
                    gain = joint_fit._gains(board, trial, [d], si, latest)[d["name"]]
                    metrics = _metrics(group, gain)
                    require(_useful(metrics), "Below gain threshold")
                except ValueError as exc:
                    rejected[str(exc)] += 1
                    break
                stats["feasible"] += 1
                if not any(
                    _dominates(row[0], metrics) or _rank(row[0]) == _rank(metrics)
                    for row in front
                ):
                    front = [row for row in front if not _dominates(metrics, row[0])]
                    group.update(
                        weights=weights, pinned=sorted(pins), radius_mil=radius
                    )
                    front.append((metrics, trial, latest, group))
                break
    if front:
        front.sort(key=lambda r: _rank(r[0]), reverse=True)
        metrics, trial, latest, group = front[0]
        group["front"] = [r[0] for r in front]
        return trial, latest, group


def optimize(
    board,
    z,
    series=(),
    *,
    locked=(),
    reach=18.0,
    budget=60000,
    plane_aware=False,
    margin_goal=None,
):
    validate_z(board, z)
    require(
        math.isfinite(reach)
        and 0 < reach <= 24
        and type(budget) is int
        and budget >= 0
        and type(plane_aware) is bool
        and (margin_goal is None or (math.isfinite(margin_goal) and 0 <= margin_goal <= 20)),
        "Invalid Pareto bounds",
    )
    locked = protected(board) | set(locked)
    si = initial = run_si(board)
    require(
        not si["issues"] and not any(r["missing"] for r in si["return_paths"]),
        "Expected SI-clean input",
    )
    joint_fit.neighbors(board, si, locked)  # also checks for duplicate names and legs
    choices = transition_balance.available(board, locked)
    nets = board.nets()
    ranked = []
    for d in board.diff_pairs:
        if locked.intersection(pair_nets(d)) or any(
            len(nets.get(n, ())) != 2 for n in pair_nets(d)
        ):
            continue
        old = quality(board, d, z)
        if not layer_fit._geometry(board, d, old, si, local=True):
            continue
        profile = transition_profile(board, old["path"], z)
        ranked.append((d, old, profile))
    t = board
    stats, rejected = Counter(), Counter()
    groups = []
    used = set()
    for i, (d, old, profile) in enumerate(
        sorted(ranked, key=lambda v: (-v[2]["peak_mm"], v[0]["name"]))
    ):
        if stats["pivots"] + 32 > budget:
            break
        geom = layer_fit._geometry(t, d, old, si, local=True)
        if not geom:
            continue
        sites = fit_stitch.select(t, choices, si, geom[1], used)
        shared = shared_stitch.shared(t, si, choices, geom[1], used, locked)
        sites.update({j: v[0] for j, v in shared.items()})
        # Give every remaining eligible pair a share of the total pivot cap.
        limit = stats["pivots"] + (budget - stats["pivots"]) // (len(ranked) - i)
        result = _search(
            t,
            d,
            old,
            profile,
            geom,
            sites,
            shared,
            si,
            z,
            series,
            locked,
            reach,
            stats,
            rejected,
            limit,
            plane_aware,
            margin_goal,
        )
        if result:
            t, si, group = result
            used.update(group["stitches"])
            groups.append(group)
    plan = {
        "groups": groups,
        "locked": sorted(locked),
        "reach_mil": reach,
        "budget": budget,
        "move_stitches": True,
        "shared_returns": True,
        "protect_launches": True,
        "stats": dict(stats),
        "rejected": dict(rejected),
        "owners": shared_stitch.evidence(board, t, initial, si, locked),
    }
    if plane_aware:
        plan["plane_aware"] = True
    if margin_goal is not None:
        plan["margin_goal"] = margin_goal
    return t, plan


def _plane_flags(board, choices, si):
    return {
        i: why
        for i, why in fit_stitch.failures(
            board, {i: v[2] for i, v in choices.items()}, si
        )
    }


def review(before, after, plan, z, series):
    """Replay selected changes in order, then remeasure final whole-board gains."""
    from dataclasses import replace

    plane_aware = plan.get("plane_aware", False)
    require(
        plan.get("protect_launches") is True
        and plan.get("shared_returns") is True
        and plan.get("move_stitches") is True
        and type(plane_aware) is bool,
        "Missing Pareto guards",
    )
    require(
        0 < plan["reach_mil"] <= 24
        and type(plan["budget"]) is int
        and all(
            type(plan["stats"].get(k)) is int for k in ("pivots", "feasible", "checked")
        )
        and 0 <= plan["stats"]["pivots"] <= plan["budget"]
        and 0 < plan["stats"]["feasible"] <= plan["stats"]["checked"],
        "Invalid Pareto bounds",
    )
    result = transition_check.review(before, after, plan, z, series, coordinated=True)
    if "margin_goal" in plan:
        require(not margin_failures(before, after, plan["margin_goal"]), "Ground margin regression")
    defs = {d["name"]: d for d in before.diff_pairs}
    initial = si = run_si(before)
    choices = transition_balance.available(before, set())
    flags = _plane_flags(before, choices, si)
    if plane_aware:
        from .si import PlaneMap

        raster = PlaneMap(before, si["config"])

        def cell(v):
            return (
                math.floor((v.x - raster.x0) / raster.cell),
                math.floor((v.y - raster.y0) / raster.cell),
            )

    prior = before
    retained = 0
    for group in plan["groups"]:
        d = defs[group["pair"]]
        _floors(before, after, d)
        moved = group["signal_vias"] + group["stitches"]
        pins = group["pinned"]
        require(
            all(type(i) is int and i in choices for i in pins)
            and pins == sorted(set(pins))
            and not set(moved).intersection(pins),
            "Invalid or moved pinned via",
        )
        require(
            tuple(group["weights"]) in _directions(plane_aware),
            "Invalid search direction",
        )
        if plane_aware:
            require(
                all(
                    cell(prior.vias[j]) == cell(after.vias[j])
                    for j in group["stitches"]
                ),
                "Ground stitch left protected cell",
            )
        trial = replace(prior, segs=prior.segs.copy(), vias=prior.vias.copy())
        for j in group["segments"]:
            trial.segs[j] = after.segs[j]
        for j in moved:
            trial.vias[j] = after.vias[j]
        require(
            transition_balance._travel(prior, trial, group)
            <= group["radius_mil"] + 1e-6
            and group["radius_mil"] in _radii(plan["reach_mil"]),
            "Outside candidate radius",
        )
        now = run_si(trial)
        gain = joint_fit._gains(prior, trial, [d], si, now)[d["name"]]
        actual = _metrics(group, gain)
        front = group["front"]
        require(
            front
            and actual == front[0]
            and _useful(actual)
            and all(
                set(row) == set(actual)
                and all(math.isfinite(v) and v >= -1e-6 for v in row.values())
                and _useful(row)
                for row in front
            ),
            "Stale Pareto measurements",
        )
        require(
            front == sorted(front, key=_rank, reverse=True)
            and len({_rank(row) for row in front}) == len(front)
            and not any(_dominates(a, b) for a in front for b in front),
            "Dominated selection",
        )
        retained += len(front)
        prior, si = trial, now
    require(retained <= plan["stats"]["feasible"], "Insufficient feasible candidates")
    require(prior.vias == after.vias and prior.segs == after.segs, "Unreplayed edits")
    final = _plane_flags(after, choices, si)
    require(final.items() <= flags.items(), "Lost conservative ground coverage")
    result["plane_guard"] = {"before": sorted(flags), "after": sorted(final)}
    result["return_gain_mil"] = joint_fit._gains(
        before, after, [defs[g["pair"]] for g in plan["groups"]], initial, si
    )
    return result
