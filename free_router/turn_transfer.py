"""Reroute the two sides of a paired via corner, with one shared length budget.

Frame +Y points into the transition, +X out of it.  We try shortcutting
an entry jog, match the opposite shoulder, flatten a downstream stagger
and pack the residual length into one 45 degree trapezoid.  No board,
component, pair name, terminal order or absolute location is assumed.
"""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import pairwise, product

import numpy as np

from . import layer_fit, linear_move, paired_bends, parallel_fit, transition_balance
from .phase import _ends
from .refine import pair_nets, quality

E, D, N = (1, 0), (1, 1), (0, 1)
DIAG = math.sqrt(2.0)


def _ends_at(runs, net, at, inbound):
    for r in runs:
        if r.line.net == net and r.points[-1 if inbound else 0] == at:
            yield r


def frames(board, dp, path):
    """Chains can be stored in either orientation and arbitrary file order."""
    nets = pair_nets(dp)
    paths = [p["transitions"] for p in (path["p"], path["n"])]
    runs = [r for r in paired_bends.chains(board, nets) if r.line.w == dp["width_mil"]]
    for a, b in zip(*paths, strict=True):
        if a["kind"] != "via" or b["kind"] != "via" or a["layers"] != b["layers"]:
            continue
        pts = tuple(tuple(v["xy"]) for v in (a, b))
        for order in [(0, 1), (1, 0)]:
            legs = [(nets[i], pts[i]) for i in order]
            for u, v, w, r in product(*(_ends_at(runs, n, p, way) for way in (True, False) for n, p in legs)):
                if (
                    u.line.layer != v.line.layer
                    or w.line.layer != r.line.layer
                    or u.line.layer == w.line.layer
                ):
                    continue
                x, y = w.directions[0], u.directions[-1]
                if (
                    not x
                    or not y
                    or sum(map(abs, x)) != 1
                    or sum(map(abs, y)) != 1
                    or x[0] * y[0] + x[1] * y[1]
                ):
                    continue
                arms = [g.rotate(x, y) for g in (u, v, w, r)]
                if all(g.directions[-3:] == (E, D, N) for g in arms[:2]) and all(
                    g.directions[:3] == (E, D, N) for g in arms[2:]
                ):
                    yield (x, y), arms


def _entries(a, b, advance):
    """Merge a short vertical dogleg into an existing diagonal.

    Preserve the mutual pitch on its old support line by expanding the
    opposite shoulder, then slide both ends of that shoulder together.
    """
    if a.directions[-6:] != (D, N, D, E, D, N) or b.directions[-6:] != (D, E, D, E, D, N):
        return
    first, second = (r.section(len(r.ids) - 6, 6) for r in (a, b))
    p, near, far, elbow, *tail = first.points
    jog = far[1] - near[1]
    q, start, end, corner, *rest = second.points
    if not 0 < jog <= 2 * first.line.w:
        return
    straight = (elbow[0] + jog, elbow[1])
    launch = (start[0] + advance, start[1] + advance)
    join = (end[0] + advance + jog, end[1] + advance)
    return [(first, [p, straight, *tail]), (second, [q, launch, join, (corner[0] + jog, corner[1]), *rest])]


def _lanes(r):
    """Enumerate straight exits replacing any number of monotone jogs."""
    # The via lead stays in place. End on an existing straight, keeping
    # the final point on the original side of the next turn.
    for j in range(2, len(r.ids)):
        p, q = r.points[j : j + 2]
        if q[1] <= p[1] or abs(q[0] - p[0]) > q[1] - p[1] + 3e-5:
            break
        if r.directions[j] != N:
            continue
        s = r.section(1, j)
        a = s.points[0]
        corner = (q[0], a[1] + q[0] - a[0])
        if q[0] > a[0] + s.line.w and q[1] > corner[1] + s.line.w:
            yield s, [a, corner, q]


def _length(points):
    return sum(math.dist(a, b) for a, b in pairwise(points))


def _stretch(pts, amount):
    p, q, end = pts[-3:]
    return [*pts[:-3], (p[0] + amount, p[1]), (q[0], q[1] - amount), end]


def _pack(points, side, depth, flat, fraction):
    start, (x, y), end = points
    h = flat / 2
    mid = y + (end[1] - y) * fraction
    u = mid - h - depth
    v = mid + h + depth
    if min(u - y, end[1] - v) < flat:
        raise ValueError("Insufficient straight")
    return [start, (x, y), (x, u), (x + side * depth, mid - h), (x + side * depth, mid + h), (x, v), end]


def _replace(board, frame, paths):
    edits = paired_bends.build(paths, frame)
    segs = []
    for i, line in enumerate(board.segs):
        segs.extend(edits.get(i, [line]))
    return replace(board, segs=segs)


def seeds(board, dp, prior, z, counts):
    """Balance the two physical terminal paths analytically, including pad overlap."""
    pitch = dp["width_mil"] + dp["gap_mil"]
    width = dp["width_mil"]
    for frame, (a, b, c, d) in frames(board, dp, prior["path"]):
        key = "p" if a.line.net == dp["p"] else "n"
        legs = (key, "n" if key == "p" else "p")
        exits = []
        for first, second in product(_lanes(c), _lanes(d)):
            (x, y), (u, v) = (arm[1][-1] for arm in (first, second))
            if abs(abs(x - u) - pitch) > 0.5 or abs(y - v) > 2 * pitch:
                continue
            if sum(len(arm[0].ids) for arm in (first, second)) <= 6:
                continue
            exits.append((first, second))
        if not exits:
            continue
        for factor in (0.5, 0.375, 0.625, 0.75, 1.0, 0.25):
            launch = _entries(a, b, width * factor)
            if not launch:
                break
            try:
                initial = _replace(board, frame, launch)
                q = quality(initial, dp, z)
            except ValueError:
                continue
            diff = [(q["path"][k]["mm"] - prior["path"][k]["mm"]) / 0.0254 for k in legs]
            relative = abs(diff[0] - diff[1]) * 0.0254
            if relative < 0.005:
                continue
            for ends in exits:
                counts["topologies"] += 1
                balances = [
                    length + _length(pts) - _length(run.points)
                    for length, (run, pts) in zip(diff, ends, strict=True)
                ]
                # Share a change in both entrance lengths. The remaining
                # asymmetric deficit belongs to just one downstream lane.
                advance = -max(balances) / (2 - DIAG)
                depth = abs(balances[0] - balances[1]) / (2 * (DIAG - 1))
                if depth * DIAG < width + 0.02 or depth > pitch:
                    continue
                slot = int(balances[1] < balances[0])
                side = math.copysign(1, ends[slot][1][-1][0] - ends[1 - slot][1][-1][0])
                heads = [(run, _stretch(pts, advance)) for run, pts in launch]
                run, pts = ends[slot]
                for fraction in (0.5, 0.33, 0.67):
                    try:
                        tail = list(ends)
                        tail[slot] = (run, _pack(pts, side, depth, pitch, fraction))
                        candidate = _replace(board, frame, [*heads, *tail])
                    except ValueError:
                        continue
                    yield (
                        candidate,
                        {
                            "frame": frame,
                            "launch_mil": width * factor,
                            "advance_mil": advance,
                            "depth_mil": depth,
                            "position": fraction,
                        },
                    )


def recover(board, dp, steps=600):
    """Recover nominal coverage after the topology edit, at fixed section lengths."""
    model = layer_fit._model(
        board, dp, (), {}, 8, local=True, planar=True, compact=True, pin_vias=True, variable_pitch=True
    )
    if model is None:
        return
    cost, eq, lim, free, copper, _ = model
    stops, chains = parallel_fit._sections(board, dp, copper)
    zero = np.zeros((2, len(cost)))
    for k in sorted(stops & free.keys()):
        eq.extend(free[k])
    pitch = dp["width_mil"] + dp["gap_mil"]
    ramps = parallel_fit._ramps(copper, chains)
    for chain in chains:
        acc = np.zeros(len(cost))
        for i in chain:
            s = copper[i]
            x, y = _ends(s)
            row = np.subtract(y, x) / s.length @ (free.get((s.net, y), zero) - free.get((s.net, x), zero))
            if i not in ramps:
                lim.append((-row, max(0.0, s.length - pitch)))
            acc += row
        eq.append(acc)
    gg = transition_balance.gradients(dp, model)
    for j in (0, 2):
        result = linear_move.maximize(
            gg[j] + 0.1 * gg[2 - j], eq, lim, steps, travel=np.full(len(cost), 0.0005)
        )
        if result:
            yield layer_fit._build(board, model, result[0], 1), j, result[1] + 1


def optimize(board, z, series=(), *, locked=(), reach=24, budget=96, refit=False, keep_short=True):
    """Try paired topology changes on every eligible two-terminal transition."""
    from collections import Counter

    from . import tuning_transfer, turn_check
    from .control_maze import protected
    from .pair_path import channels, transition_profile, validate_z
    from .return_slide import _valid_returns
    from .si import run_si

    validate_z(board, z)
    if not math.isfinite(reach) or not 0 < reach <= 64 or type(budget) is not int or budget < 0:
        raise ValueError("Invalid reconstruction budget")
    if len({d["name"] for d in board.diff_pairs}) != len(board.diff_pairs) or len(
        {n for d in board.diff_pairs for n in pair_nets(d)}
    ) != 2 * len(board.diff_pairs):
        raise ValueError("Repeated pair or differential net")
    fixed = protected(board) | set(locked)
    stats, reject = Counter(), Counter()
    si = run_si(board)
    if si["issues"] or any(r["missing"] for r in si["return_paths"]):
        raise ValueError("Expected SI-clean routed input")
    t = board
    nets = board.nets()
    ranked = []
    for dp in board.diff_pairs:
        names = pair_nets(dp)
        if fixed.intersection(names) or any(len(nets.get(n, ())) != 2 for n in names):
            continue
        old = quality(board, dp, z)
        if not old["path"]["symmetric"] or not old["path"]["via_separations_mil"]:
            continue
        profile = transition_profile(board, old["path"], z)
        if profile["peak_mm"] >= 0.005:
            ranked.append((profile["peak_mm"], dp, old))
    groups = []
    for _, dp, old in sorted(ranked, key=lambda item: (-item[0], item[1]["name"])):
        if stats["candidates"] >= budget:
            break
        best = None

        def alternatives(t=t, dp=dp, old=old):
            from itertools import islice

            if refit:
                from . import bend_refit

                yield from bend_refit.proposals(
                    t, dp, old, z, reach, stats, reject, budget, keep_short=keep_short
                )
                return

            for trial, info in islice(
                tuning_transfer.proposals(t, dp, old, stats), min(18, budget - stats["candidates"])
            ):
                yield trial, info
            # This generator is consumed synchronously. Inspect the winner
            # after the first search, rather than binding its initial value.
            if best is None and stats["candidates"] < budget:  # noqa: B023
                yield from islice(
                    tuning_transfer.proposals(t, dp, old, stats, fixed_launch=True),
                    min(24, budget - stats["candidates"]),
                )
            for seed, info in seeds(t, dp, old, z, stats):
                if stats["candidates"] >= budget:
                    return
                stats["seeds"] += 1
                yield seed, info
                if stats["candidates"] >= budget:
                    return
                try:
                    for u, axis, steps in recover(seed, dp):
                        yield u, {**info, "objective_leg": "p" if axis == 0 else "n", "steps": steps}
                        if stats["candidates"] >= budget:
                            return
                except ValueError:
                    reject["Recovery model"] += 1

        for trial, info in alternatives():
            stats["candidates"] += 1
            try:
                old_cov, new_cov = (parallel_fit.measure(obj, dp) for obj in (t, trial))
                if not transition_balance._nondecreasing(old_cov, new_cov):
                    raise ValueError("Coverage")
                turn_check.shapes(t, trial, dp, reach)
                group = turn_check.measurements(t, trial, dp, z)
                gain = min(new_cov[k]["parallel_mm"] - old_cov[k]["parallel_mm"] for k in ("p", "n"))
                rank = (round(group["after"]["peak_mm"], 6), -round(gain, 6), len(trial.segs))
                if best and rank >= best[0]:
                    continue
                current = run_si(trial)
                if (
                    current["issues"]
                    or not parallel_fit._si_ok(si, current)
                    or not _valid_returns(si, current, {})
                ):
                    raise ValueError("SI regression")
                if not all(c["accepted"] for c in channels(trial, series, z)):
                    raise ValueError("Series budget")
            except ValueError as e:
                reject[str(e)] += 1
                continue
            best = rank, trial, current, dict(group, pair=dp["name"], proposal=info)
        if best:
            _, t, si, g = best
            groups.append(g)
    # Re-index against the final board. A preceding edit can change the
    # offsets of segments in every other net.
    defs = {d["name"]: d for d in board.diff_pairs}
    for g in groups:
        g.update(turn_check.edits(board, t, set(pair_nets(defs[g["pair"]]))))
    return t, {
        "groups": groups,
        "stats": dict(stats),
        "rejected": dict(reject),
        "reach_mil": reach,
        "budget": budget,
        "locked": sorted(fixed),
        **({"refit": True, "protect_launches": True} if refit else {}),
    }
