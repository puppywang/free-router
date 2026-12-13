"""Search alternate separating directions for tightly packed differential vias."""

from __future__ import annotations

import math

import numpy as np

from . import (
    fit_stitch,
    launch_fit,
    layer_fit,
    linear_move,
    parallel_fit,
    shared_stitch,
    transition_balance,
)
from .link_job import require
from .phase import _ends
from .return_balance import _xy
from .spacing import SpacingIndex

ANGLES = (-6, 6, -12, 12)


def check_sweep(record, count, choices):
    """Validate the reported search domain. Exact replay also binds the winning direction."""
    step, degrees, pinned = (record.get(k) for k in ("step", "degrees", "pinned"))
    require(
        type(step) is int
        and 0 <= step < count
        and type(degrees) is int
        and degrees in ANGLES
        and isinstance(pinned, list)
        and all(type(i) is int and i in choices for i in pinned)
        and pinned == sorted(set(pinned)),
        "Invalid sweep evidence",
    )


def _bars(model):
    """An existing exposed elbow touching the annulus must retain its contact."""
    _, _, limits, free, copper, vias = model
    tips = {(v.net, _xy(v)): v for v in vias.values()}
    for s in copper.values():
        for a, b in (_ends(s), _ends(s)[::-1]):
            key = s.net, a
            via = tips.get(key)
            if via is None or key not in free:
                continue
            threshold = via.d / 2 + s.w / 2 * (math.sqrt(2) - 1) + 0.1
            if s.length < threshold:
                movement = free.get((s.net, b), 0.0) - free[key]
                gradient = np.subtract(b, a) / s.length @ movement
                limits.append((gradient, max(0.0, threshold - s.length - 0.02)))


def _planes(board, model, sources, signals):
    """Each alternative is a sufficient supporting line for the same clearance disk."""
    _, _, _, free, _, _ = model
    ix = SpacingIndex(
        board, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25
    )
    rows = {}
    for i, record in sources.items():
        if record[0] != "clearance":
            continue
        a, c = record[1:]
        if a.kind == c.kind == "Via":
            rows[frozenset(((a.net, a.points[0]), (c.net, c.points[0])))] = (
                i,
                a.radius + c.radius + ix.required(a, c),
            )
    for step, (p, n) in enumerate(signals):
        item = rows.get(frozenset((p, n)))
        if not item or p not in free or n not in free:
            continue
        index, radius = item
        diff = np.subtract(n[1], p[1])
        if np.linalg.norm(diff) > radius + 0.5:
            continue
        # The end of the current clearance normal moves on a circle.
        # Probe in both directions. A rotated support may exclude zero.
        axis = math.atan2(diff[1], diff[0])
        for angle in ANGLES:
            direction = axis + math.radians(angle)
            u = np.array([math.cos(direction), math.sin(direction)])
            limit = (u @ (free[p] - free[n]), float(u @ diff) - radius - 0.002)
            yield step, angle, index, limit


def _solve(goal, equations, limits, counts, budget):
    """Phase variable equals one only if all new half-planes hold."""
    cap = min(640, budget - counts["pivots"])
    if cap < 32:
        return
    return linear_move.restore(
        goal, equations, (), limits, counts, cap=cap, charge_failure=True
    )


def _targets(dp, prior, profile, model, rows):
    limits = model[2]
    total = (prior["path"]["p"]["mm"] - prior["path"]["n"]["mm"]) / 0.0254
    peak = profile["peak_mm"] / 0.0254
    goals = []
    for step, row in zip(profile["steps"], rows, strict=True):
        prefix = (step["p_mm"] - step["n_mm"]) / 0.0254
        for skew in (prefix, prefix - total):
            cap = min(abs(skew), peak - 0.00501 / 0.0254)
            for sign in (-1, 1):
                limits.append((sign * row, cap - sign * skew))
            if abs(skew) >= peak - 1e-5:
                goals.append(-math.copysign(1.0, skew) * row)
    limits.extend((-g, 0.0) for g in transition_balance.gradients(dp, model))
    if not goals:
        raise ValueError("Missing transition objective")
    return np.mean(goals, axis=0)


def _recover(board, dp, model, matches, base, goal, equations, limits, counts, budget):
    for _ in range(10):
        x = _solve(goal, equations, limits, counts, budget)
        if x is None:
            return
        active = [max(opts, key=lambda p: p[0] @ x - p[1]) for opts in matches]
        row = sum((p[0] for p in active), np.zeros_like(goal))
        rhs = sum(p[1] for p in active)
        if row @ x > rhs + 1e-7:
            limits.append((row, rhs))
            counts["cuts"] += 1
            continue
        trial = layer_fit._build(board, model, x, 1.0)
        cuts = transition_balance._feedback(dp, model, trial, x, base, restore=True)
        if not cuts:
            return trial
        limits.extend(cuts)
        counts["coverage_cuts"] += len(cuts)


def search(
    board,
    dp,
    prior,
    profile,
    si,
    z,
    series,
    geometry,
    optional,
    shared,
    locked,
    reach,
    counts,
    rejected,
    budget,
):
    sites = {**optional, **{i: v[0] for i, v in (shared or {}).items()}}
    sources = {}
    problem = transition_balance._prepare(
        board,
        dp,
        prior,
        sites,
        geometry,
        min(reach, 6.0),
        masked_caps=True,
        sources=sources,
        variable_pitch=True,
        disk_sides=40,
    )
    if not problem:
        return
    model, rows, matches = problem
    launch_fit.constrain(board, dp, model)
    shared_stitch.constrain(board, model, shared or {})
    _bars(model)
    goal = _targets(dp, prior, profile, model, rows)
    base = parallel_fit.measure(board, dp)
    best = None
    for step, angle, index, plane in _planes(board, model, sources, geometry[0]):
        if counts["pivots"] + 32 > budget:
            break
        counts["angles"] += 1
        pinned = set()
        for _ in range(3):
            equations = list(model[1])
            for i in sorted(pinned):
                v = board.vias[i]
                equations.extend(model[3][v.net, _xy(v)])
            limits = list(model[2])
            limits[index] = plane
            trial = _recover(
                board, dp, model, matches, base, goal, equations, limits, counts, budget
            )
            if trial is None:
                break
            counts["checked"] += 1
            moved = {i: v for i, v in sites.items() if board.vias[i] != trial.vias[i]}
            bad = {i for i, _ in fit_stitch.failures(trial, moved, si)}
            if bad:
                counts["plane_rejects"] += 1
                pinned.update(bad)
                continue
            try:
                last, group = transition_balance._validate(
                    board,
                    trial,
                    dp,
                    prior,
                    profile,
                    si,
                    z,
                    series,
                    geometry,
                    sites,
                    True,
                    base,
                )
                launch_fit.check(board, trial, dp)
                shared_stitch.evidence(board, trial, si, last, locked)
            except ValueError as exc:
                rejected[str(exc)] += 1
                break
            gain = min(
                group["coverage"][k]["parallel_mm"] - base[k]["parallel_mm"]
                for k in ("p", "n")
            )
            rank = (
                round(group["after"]["peak_mm"], 6),
                -round(gain, 6),
                len(group["stitches"]),
                True,
            )
            if best is None or rank < best[0]:
                group.update(
                    scale=1.0,
                    reserve=None,
                    sweep={"step": step, "degrees": angle, "pinned": sorted(pinned)},
                )
                best = rank, (trial, last, group)
            break
    return best
