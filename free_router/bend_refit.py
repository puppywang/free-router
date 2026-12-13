"""Change via fanouts first, then solve both legs back to their exact original lengths."""

from __future__ import annotations

import math

import numpy as np

from . import (
    launch_fit,
    layer_fit,
    linear_move,
    paired_bends,
    parallel_fit,
    prefix_fit,
    transition_balance,
)
from .link_job import require
from .pair_path import transition_profile
from .phase import _ends
from .refine import pair_nets, quality
from .return_balance import _xy
from .turn_transfer import _length, _replace


def shortcuts(board, dp):
    """Enumerate both orders of the shortest octilinear path from a plated endpoint."""
    holes = {(v.net, _xy(v)) for v in board.vias}
    for run in paired_bends.chains(board, pair_nets(dp)):
        if (run.line.net, run.points[0]) not in holes:
            continue
        for size in range(3, min(8, len(run.ids)) + 1):
            arm = run.section(0, size)
            if None in arm.directions:
                break
            start, end = arm.points[0], arm.points[-1]
            dx, dy = end[0] - start[0], end[1] - start[1]
            depth = min(abs(dx), abs(dy))
            diagonal = math.copysign(depth, dx), math.copysign(depth, dy)
            if min(depth, abs(abs(dx) - abs(dy))) < 1e-6:
                routes = [("straight", [start, end])]
            else:
                a, c = diagonal
                routes = [
                    ("diagonal", [start, (start[0] + a, start[1] + c), end]),
                    ("axial", [start, (end[0] - a, end[1] - c), end]),
                ]
            for order, points in routes:
                if size < len(run.ids):
                    u, v = run.points[size + 1]
                    x, y = points[-2]
                    if (u - end[0]) * (end[0] - x) + (v - end[1]) * (end[1] - y) <= 0:
                        continue
                saving = _length(arm.points) - _length(points)
                if saving > 1e-5:
                    yield (
                        arm,
                        points,
                        {
                            "side": order,
                            "net": arm.line.net,
                            "layer": arm.line.layer,
                            "via": start,
                            "edges": size,
                            "saved_mil": saving,
                        },
                    )


def _lengths(board, dp, model, existing=None):
    """Restore both path budgets. Never create a sub-width stub or shorten a via approach."""
    cost, _, limits, free, copper, vias = model
    zero = np.zeros((2, len(cost)))
    leads = {}
    lands = {(v.net, _xy(v)): v for v in vias.values()}
    total = {net: 0.0 for net in pair_nets(dp)}
    rows = {net: zero[0].copy() for net in total}
    for s in board.segs:
        if s.net in total:
            total[s.net] += s.length
            for pt in _ends(s):
                if (s.net, pt) in lands:
                    leads[s.net, s.layer, pt] = s.length
    for s in copper.values():
        a, c = _ends(s)
        vec = (
            np.subtract(c, a)
            / s.length
            @ (free.get((s.net, c), zero) - free.get((s.net, a), zero))
        )
        total[s.net] -= s.length
        rows[s.net] += vec
        if s.length < s.w:
            if existing is not None and s in board.segs:
                existing[len(limits)] = s
            limits.append((-vec, s.length - s.w - 0.02))
        for p in (a, c):
            via = lands.get((s.net, p))
            if via:
                lead = leads.get((s.net, s.layer, p))
                require(lead is not None, "Different landing layer")
                limits.append((-vec, s.length - min(lead, (via.d + s.w) / 2 + 0.1)))
    return [(row, total[net]) for net, row in rows.items()]


def _skew(board, seed, dp, old, model, z, affine):
    # Via order is invariant. In particular two equal signed prefix errors
    # enclose a balanced layer, which must remain balanced after the edit.
    profile = transition_profile(board, old["path"], z)
    current = transition_profile(seed, quality(seed, dp, z)["path"], z)
    legs = [prefix_fit._walk(seed, old["path"][leg], model, 0) for leg in ("p", "n")]
    require(
        all(legs) and len(profile["steps"]) == len(current["steps"]),
        "Bad transition chain",
    )
    limits = model[2]
    total = (old["path"]["p"]["mm"] - old["path"]["n"]["mm"]) / 0.0254
    peak = profile["peak_mm"] / 0.0254
    previous = None
    goal = []
    for a, c, before, after in zip(
        *legs, profile["steps"], current["steps"], strict=True
    ):
        row = a - c
        prior = (before["p_mm"] - before["n_mm"]) / 0.0254
        proposed = (after["p_mm"] - after["n_mm"]) / 0.0254
        if previous is not None:
            old_diff = prior - previous[0]
            diff = proposed - previous[1]
            change = row - previous[2]
            if abs(old_diff) < 1e-5:
                affine.append((change, old_diff - diff))
            else:
                for sign in (-1, 1):
                    limits.append((sign * change, abs(old_diff) - sign * diff))
        previous = prior, proposed, row
        for offset in (0, total):
            cap = min(abs(prior - offset), peak - 0.005 / 0.0254)
            for sign in (-1, 1):
                limits.append((sign * row, cap - sign * (proposed - offset)))
            if abs(prior - offset) >= peak - 1e-6:
                goal.append(-math.copysign(1.0, prior - offset) * row)
    require(goal, "No skew objective")
    return np.mean(goal, axis=0)


def solve(cost, equal, affine, limits, stats):
    return linear_move.restore(cost, equal, affine, limits, stats)


def _hold_existing(model, existing):
    """Keep both endpoints of unmodified short segments at their original positions."""
    _, equal, limits, free, *_ = model
    for index, seg in existing.items():
        row, _ = limits[index]
        limits[index] = (row, 0.0)
        for point in _ends(seg):
            equal.extend(free.get((seg.net, point), ()))


def refit(board, seed, dp, old, z, reach, stats, info=None, *, keep_short=True):
    model = layer_fit._model(
        seed,
        dp,
        (),
        {},
        reach,
        pin_vias=True,
        local=True,
        compact=True,
        variable_pitch=True,
        repair=True,
    )
    require(model is not None, "Unsupported model")
    _, equal, limits, *_ = model
    launch_fit.constrain(seed, dp, model)
    prefix_fit._coverage(seed, dp, model, reach, masked_caps=True)
    existing = {}
    affine = _lengths(board, dp, model, existing)
    cost = _skew(board, seed, dp, old, model, z, affine)
    prior, initial = (parallel_fit.measure(t, dp) for t in (board, seed))
    gains = [
        (initial[k][f] - prior[k][f]) / 0.0254
        for k in ("p", "n")
        for f in ("near_mm", "within_two_pitches_mm")
    ]
    matches = prefix_fit._overlaps(dp, model, variable_pitch=True)
    delta = (initial["p"]["parallel_mm"] - prior["p"]["parallel_mm"]) / 0.0254
    limits.extend(
        (-r, gain)
        for r, gain in zip(transition_balance.gradients(dp, model), gains, strict=True)
    )
    for iteration in range(10):
        x = solve(cost, equal, affine, limits, stats)
        if x is None and not iteration and existing and keep_short:
            # A nearby obstacle can prevent lengthening an unrelated elbow.
            # Reuse this seed once, fixing only unchanged parent segments.
            _hold_existing(model, existing)
            stats["held_retries"] += 1
            x = solve(cost, equal, affine, limits, stats)
            if info is not None:
                from .turn_check import _key

                info["held_segments"] = [_key(s) for s in existing.values()]
        require(x is not None, "Unrecovered proposal")
        # Separate the active projections of the aggregate overlap. The
        # shortcut may have lost coverage before the first LP iteration.
        cuts = [max(opts, key=lambda p: p[0] @ x - p[1]) for opts in matches]
        row = sum((p[0] for p in cuts), np.zeros_like(cost))
        rhs = sum(p[1] for p in cuts) + delta
        if row @ x <= rhs + 1e-7:
            return layer_fit._build(seed, model, x, 1)
        limits.append((row, rhs))
        stats["cuts"] += 1
    raise ValueError("Overlap cut limit")


def proposals(board, dp, old, z, reach, stats, rejected, budget, *, keep_short=True):
    for arm, points, info in shortcuts(board, dp):
        if stats["seeds"] >= budget:
            break
        stats["seeds"] += 1
        try:
            seed = _replace(board, ((1, 0), (0, 1)), [(arm, points)])
            trial = refit(
                board,
                seed,
                dp,
                old,
                z,
                min(10, reach),
                stats,
                info,
                keep_short=keep_short,
            )
            launch_fit.check(board, trial, dp)
        except ValueError as exc:
            rejected[str(exc)] += 1
            continue
        yield trial, info
