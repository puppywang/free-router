"""Allocate paired path lengths around plated transitions using coverage derivatives."""

from __future__ import annotations

import math
from collections import Counter

import numpy as np

from . import (
    fit_stitch,
    launch_fit,
    layer_fit,
    parallel_fit,
    prefix_fit,
    shared_stitch,
    via_contacts,
)
from .control_maze import protected
from .copper import _pt_seg_dist
from .layout_relief import source_text
from .model import is_gnd
from .pair_path import transition_profile, validate_z
from .phase import _ends
from .refine import pair_nets, quality
from .return_balance import _xy
from .route_returns import _annulus, _fills
from .si import _coverage_intervals, run_si
from .spacing import SpacingIndex, trace


def _windows(s, others, radius):
    """Disjoint contact intervals with the partner responsible for each boundary."""
    events = []
    for t in others:
        if t.layer != s.layer:
            continue
        _, pieces = _coverage_intervals(s, [t], (), radius, 0)
        for lo, hi in pieces:
            if min(s.length, hi) > max(0.0, lo) + 1e-9:
                events.append((max(0.0, lo), min(hi, s.length), t))
    a = last = -1.0
    left = right = None
    for start, end, t in sorted(events, key=lambda e: e[:2]):
        if start > last + 1e-9:
            if last >= 0:
                yield a, left, last, right
            a, left = start, t
        if end > last:
            last, right = end, t
    if last >= 0:
        yield a, left, last, right


def _span(s, others, radius, free, zero):
    """Differentiate the union of same-layer capsules along a fixed heading.

    At a crossing the normal velocity of the two contacting points must
    coincide. Along either straight the parameter may slide freely. At a
    tangency there is no bounded derivative, so leave that edge to replay.
    """
    a, b = _ends(s)
    u, v = (free.get((s.net, p), zero) for p in (a, b))
    axis = np.subtract(b, a) / s.length

    def boundary(h, t):
        if h <= 1e-8:
            return zero[0]
        if h >= s.length - 1e-8:
            return axis @ (v - u)
        x = a + axis * h
        c, d = _ends(t)
        _, k = _pt_seg_dist(*x, *c, *d)
        normal = x - (c + np.subtract(d, c) * k)
        rate = normal @ axis
        if abs(rate) < 1e-6:
            return zero[0]
        left, right = (free.get((t.net, p), zero) for p in (c, d))
        return normal @ ((1 - k) * left + k * right - u) / rate

    change = zero[0].copy()
    for lo, left, hi, right in _windows(s, others, radius):
        change += boundary(hi, right) - boundary(lo, left)
    return change


def gradients(dp, model):
    """Return near and double-pitch coverage rows separately for each leg."""
    cost, _, _, free, copper, _ = model
    zero = np.zeros((2, len(cost)))
    pitch = dp["width_mil"] + dp["gap_mil"]
    p, n = ([s for s in copper.values() if s.net == net] for net in pair_nets(dp))
    return np.array(
        [
            sum((_span(s, b, r, free, zero) for s in a), zero[0].copy())
            for a, b in ((p, n), (n, p))
            for r in (pitch + 0.5, 2 * pitch)
        ]
    )


def _crests(board, dp, copper):
    """Bound the top of every 45-degree trapezoid independently of traversal direction."""
    _, chains = parallel_fit._sections(board, dp, copper)
    ramps = parallel_fit._ramps(copper, chains)
    pitch = dp["width_mil"] + dp["gap_mil"]
    for chain in chains:
        for left, i, right in zip(chain, chain[1:], chain[2:]):
            if i in ramps or left not in ramps or right not in ramps:
                continue
            s = copper[i]
            yield i, min(s.length, pitch if s.length >= pitch - 1e-6 else 1.5 * s.w)


def _prepare(
    board,
    dp,
    old,
    sites,
    geometry,
    reach,
    *,
    masked_caps,
    sources=None,
    variable_pitch=False,
    joint=(),
    disk_sides=16,
):
    m = layer_fit._model(
        board,
        dp,
        *geometry,
        reach,
        False,
        sites,
        local=True,
        compact=True,
        reduce_layers=old["layer_mismatch_mm"] >= 0.005,
        sources=sources,
        variable_pitch=variable_pitch,
        joint=joint,
        disk_sides=disk_sides,
    )
    if not m:
        return
    legs = [prefix_fit._walk(board, old["path"][k], m, 0) for k in ("p", "n")]
    if not all(legs):
        return
    rows = [a - b for a, b in zip(*legs, strict=True)]
    prefix_fit._coverage(board, dp, m, reach, masked_caps=masked_caps)
    matches = prefix_fit._overlaps(dp, m, variable_pitch=variable_pitch)
    cost, _, limits, free, copper, _ = m
    zero = np.zeros((2, len(cost)))
    for i, minimum in _crests(board, dp, copper):
        s = copper[i]
        a, b = _ends(s)
        derivative = (
            np.subtract(b, a) / s.length @ (free.get((s.net, b), zero) - free.get((s.net, a), zero))
        )
        limits.append((-derivative, s.length - minimum))
    return m, rows, matches


def _solve(problem, old, profile, gg, reserve, counts, limit):
    m, rows, matches = problem
    if reserve is None:
        return prefix_fit._solve(m, old["path"], profile, rows, matches, counts, limit)
    # Keep both near ranges non-decreasing at first order. Allocate
    # additional wide-range coverage margin as a fraction of skew removed.
    model = (m[0] + 2 * gg.sum(axis=0), *m[1:])
    support = [(row, reserve if i % 2 else 0.0) for i, row in enumerate(gg)]
    return prefix_fit._solve(model, old["path"], profile, rows, matches, counts, limit, reserve=support)


def available(board, locked):
    """Only isolated ground stitches with an annulus on every reference plane."""
    if not board.source.get("dsn") or "dsn_to_board_offset" not in board.source:
        return {}
    planes = {
        n: _fills(source_text(board), n, tuple(board.source["dsn_to_board_offset"]))
        for n in board.planes
        if is_gnd(n) and n not in locked
    }
    result = {}
    for row in via_contacts.audit(board)["contacts"]:
        g = row["net"]
        if g not in planes or row["pads"] or row["traces"]:
            continue
        i = row["index"]
        v = board.vias[i]
        if planes[g] and _annulus(planes[g], board.planes[g], _xy(v), v.d / 2):
            result[i] = (None, None, planes[g])
    return result


def _nondecreasing(old, new):
    return all(
        new[k][f] + 1e-7 >= old[k][f]
        for k in ("p", "n")
        for f in ("parallel_mm", "near_mm", "within_two_pitches_mm")
    )


def _validate(board, t, dp, prior, profile, si, z, series, geometry, sites, masked, base, *, coordinated=False):
    now = parallel_fit.measure(t, dp)
    if not _nondecreasing(base, now):
        raise ValueError("Coverage")
    new, last = layer_fit._validate(
        board, t, dp, prior, si, z, series, geometry[1], sites, local=True, masked_caps=masked
    )
    after = transition_profile(t, new["path"], z)
    if coordinated:
        from .joint_fit import _progress

        if not _progress(profile, after):
            raise ValueError("Transition regression")
    elif not prefix_fit.improved(profile, after):
        raise ValueError("Prefix")
    if any(abs(new["path"][k]["mm"] - prior["path"][k]["mm"]) > 1e-7 for k in ("p", "n")):
        raise ValueError("Length")
    if not parallel_fit._si_ok(si, last):
        raise ValueError("Coupling")
    names = set(pair_nets(dp))
    from .transition_check import _signatures

    allowed = names if masked else set()
    if _signatures(board, names, allowed) != _signatures(t, names, allowed):
        raise ValueError("Changed contact")
    changes = [i for i, s in enumerate(board.segs) if s != t.segs[i]]
    ix = SpacingIndex(t, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    if any(t.segs[i].net not in names or ix.blocker(trace(t.segs[i]), dp["gap_mil"]) for i in changes):
        raise ValueError("Trace clearance")
    moved = [j for j, v in enumerate(board.vias) if t.vias[j] != v]
    return last, {
        "pair": dp["name"],
        "before": profile,
        "after": after,
        "old_coverage": base,
        "coverage": now,
        "segments": changes,
        "signal_vias": [j for j in moved if j not in sites],
        "stitches": [j for j in moved if j in sites],
        "masked_caps": masked,
    }


def _feedback(dp, model, candidate, x, base, *, restore=False):
    """Pull a coverage tangent at rejected copper back into the input basis.

    For a measured deficit h < 0 at x and row g, seek h+g.(u-x) >= 0.
    By default preserve the feasible origin. When the origin is already
    outside an alternate support, keep the full signed deficit for the
    restoration solver. Always validate rebuilt copper independently.
    """
    cost, _, _, free, copper, _ = model
    trial = {i: candidate.segs[i] for i in copper}
    current = {}
    for i, s in copper.items():
        for a, b in zip(_ends(s), _ends(trial[i]), strict=True):
            if (s.net, a) in free:
                current[s.net, b] = free[s.net, a]
    measured = parallel_fit.measure(candidate, dp)
    gains = [
        (measured[k][f] - base[k][f]) / 0.0254
        for k in ("p", "n")
        for f in ("near_mm", "within_two_pitches_mm")
    ]
    if min(gains) >= -1e-6:
        return []
    jac = gradients(dp, (cost, None, None, current, trial, None))
    if restore:
        # An angular sweep can start outside the chosen support plane.
        # Keep signed deficits, including coverage gained at the origin.
        return [
            (-row, gain - float(row @ x) - 0.003)
            for row, gain in zip(jac, gains, strict=True)
            if gain < -1e-6
        ]
    return [
        (-row, max(0.0, gain - float(row @ x) - 0.01))
        for row, gain in zip(jac, gains, strict=True)
        if gain < -1e-6 and float(row @ x) < -1e-6
    ]


def _directions(board, dp, problem, prior, profile, base, counts, limit, passes):
    m, rows, matches = problem
    gg = gradients(dp, m)
    seed = None
    for reserve in (None, 0.0, 0.5, 1.0):
        if counts["pivots"] + 32 > limit:
            return
        x = _solve(problem, prior, profile, gg, reserve, counts, limit)
        if x is None:
            if reserve is None:
                return
            continue
        if reserve == 0.0:
            seed = x
        yield x, reserve, 0
    if passes <= 1 or seed is None:
        return
    # Protect the original constraints for alternate strategies.
    augmented = (m[0], m[1], list(m[2]), *m[3:])
    for step in range(1, passes):
        if counts["pivots"] + 32 > limit:
            break
        candidate = layer_fit._build(board, m, seed, 1.0)
        cuts = _feedback(dp, m, candidate, seed, base)
        if not cuts:
            break
        augmented[2].extend(cuts)
        counts["coverage_cuts"] += len(cuts)
        x = _solve((augmented, rows, matches), prior, profile, gg, 0.0, counts, limit)
        if x is None or np.max(np.abs(x - seed)) < 1e-7:
            break
        yield x, 0.0, step
        seed = x


def _search(
    board,
    dp,
    prior,
    profile,
    si,
    z,
    series,
    geometry,
    optional,
    reach,
    counts,
    rejected,
    limit,
    passes,
    *,
    shared=None,
    locked=(),
    protect_launches=False,
    sweep_vias=False,
):
    base = parallel_fit.measure(board, dp)
    best = None
    rank = None
    modes = [({}, False), ({}, True)] + ([(optional, True)] if optional else [])
    if shared:
        modes = [(group, True) for group in shared_stitch.alternatives(optional, shared)] + modes
    for sites, masked in modes:
        if counts["pivots"] + 32 > limit:
            break
        try:
            coordinated = bool(shared and set(shared) <= sites.keys())
            problem = _prepare(
                board, dp, prior, sites, geometry, reach, masked_caps=masked, variable_pitch=coordinated
            )
            if problem and protect_launches:
                launch_fit.constrain(board, dp, problem[0])
            if problem and coordinated:
                shared_stitch.constrain(board, problem[0], shared)
        except ValueError as exc:
            rejected[str(exc)] += 1
            continue
        if not problem:
            continue
        m, rows, _ = problem
        observed = set()
        for x, reserve, feedback in _directions(
            board, dp, problem, prior, profile, base, counts, limit, passes
        ):
            signature = x.round(6).tobytes()
            if signature in observed:
                continue
            observed.add(signature)
            # Every candidate must be checked against the actual union, even
            # if an active constraint predicted a much longer mutual span.
            for scale in (1.0, 0.875, 0.75, 0.5, 0.25):
                predicted = max(
                    abs(a["p_mm"] - a["n_mm"] + float(row @ x) * scale * 0.0254)
                    for a, row in zip(profile["steps"], rows, strict=True)
                )
                if rank and predicted > rank[0] + 1e-6:
                    break
                t = layer_fit._build(board, m, x, scale)
                counts["checked"] += 1
                try:
                    last, group = _validate(
                        board, t, dp, prior, profile, si, z, series, geometry, sites, masked, base
                    )
                    if protect_launches:
                        launch_fit.check(board, t, dp)
                    if coordinated:
                        shared_stitch.evidence(board, t, si, last, locked)
                except ValueError as e:
                    rejected[str(e)] += 1
                    continue
                gain = min(group["coverage"][k]["parallel_mm"] - base[k]["parallel_mm"] for k in ("p", "n"))
                key = (round(group["after"]["peak_mm"], 6), -round(gain, 6), len(group["stitches"]), masked)
                if not rank or key < rank:
                    rank = key
                    group.update(scale=scale, reserve=reserve)
                    if feedback:
                        group["feedback_round"] = feedback
                    best = t, last, group
                break
        if rank and rank[0] < 0.005:
            break
    if sweep_vias and counts["pivots"] + 32 <= limit:
        from . import via_sweep

        try:
            choice = via_sweep.search(
                board, dp, prior, profile, si, z, series, geometry, optional, shared,
                locked, reach, counts, rejected, min(limit, counts["pivots"] + 4800),
            )
            if choice and (rank is None or choice[0] < rank):
                best = choice[1]
        except ValueError as exc:
            rejected[str(exc)] += 1
    return best


def _travel(b, t, group):
    points = [(_xy(b.vias[i]), _xy(t.vias[i])) for i in group["signal_vias"] + group["stitches"]]
    for i in group["segments"]:
        points.extend(zip(_ends(b.segs[i]), _ends(t.segs[i]), strict=True))
    return max(max(abs(x - u), abs(y - v)) for (x, y), (u, v) in points)


def _combine(b, t, old, new):
    def record(group):
        return {k: group[k] for k in ("scale", "reserve", "after", "sweep") if k in group}

    history = old.get("history", [record(old)])
    result = dict(
        new,
        before=old["before"],
        old_coverage=old["old_coverage"],
        masked_caps=old["masked_caps"] or new["masked_caps"],
        history=[*history, record(new)],
    )
    for key, first, last in (
        ("segments", b.segs, t.segs),
        ("signal_vias", b.vias, t.vias),
        ("stitches", b.vias, t.vias),
    ):
        result[key] = [i for i in sorted(set(old[key] + new[key])) if first[i] != last[i]]
    return result


def optimize(
    board,
    z,
    series=(),
    *,
    locked=(),
    reach=24,
    budget=24000,
    move_stitches=True,
    passes=1,
    shared_returns=False,
    protect_launches=False,
    sweep_vias=False,
):
    """Optimize local two-ended skew while keeping the original end-to-end paths."""
    validate_z(board, z)
    if not math.isfinite(reach) or not 0 < reach <= 64 or type(budget) is not int or budget < 0:
        raise ValueError("Invalid transition bounds")
    if sweep_vias:
        protect_launches = True
    if shared_returns and not move_stitches:
        raise ValueError("Shared return motion conflicts with fixed ground")
    if type(passes) is not int or not 1 <= passes <= 8:
        raise ValueError("Use one to eight passes")
    locked = protected(board) | set(locked)
    si = run_si(board)
    if si["issues"] or any(r["missing"] for r in si["return_paths"]):
        raise ValueError("Expected routed board without SI findings")
    counts, rejected = Counter(), Counter()
    used = set()
    ranked = []
    nets = board.nets()
    if len({d["name"] for d in board.diff_pairs}) != len(board.diff_pairs) or len(
        {n for d in board.diff_pairs for n in pair_nets(d)}
    ) != 2 * len(board.diff_pairs):
        raise ValueError("Repeated pair or differential net")
    for dp in board.diff_pairs:
        names = pair_nets(dp)
        if locked.intersection(names) or any(len(nets.get(n, ())) != 2 for n in names):
            continue
        old = quality(board, dp, z)
        if not layer_fit._geometry(board, dp, old, si, local=True):
            continue
        profile = transition_profile(board, old["path"], z)
        if profile["peak_mm"] >= 0.005:
            ranked.append((dp, old, profile))
    choices = available(board, locked) if move_stitches and ranked else {}
    t = board
    records = {}
    for turn in range(passes):
        next_round = []
        for dp, old, profile in sorted(ranked, key=lambda v: (-v[2]["peak_mm"], v[0]["name"])):
            if counts["pivots"] + 32 > budget:
                break
            geometry = layer_fit._geometry(t, dp, old, si, local=True)
            if not geometry:
                continue
            optional = fit_stitch.select(t, choices, si, geometry[1], used)
            shared = (
                shared_stitch.shared(t, si, choices, geometry[1], used, locked) if shared_returns else None
            )
            prior = records.get(dp["name"])
            # Re-linearise only successful pairs. All rounds share the same
            # budget and movement box. A moved stitch cannot be reused.
            radius = reach / (2**turn)
            if prior:
                radius = min(radius, reach - _travel(board, t, prior))
            if radius < 1e-4:
                continue
            attempt = _search(
                t,
                dp,
                old,
                profile,
                si,
                z,
                series,
                geometry,
                optional,
                radius,
                counts,
                rejected,
                budget,
                passes - turn,
                shared=shared,
                protect_launches=protect_launches,
                sweep_vias=sweep_vias,
                locked=locked,
            )
            if not attempt:
                continue
            updated, last, group = attempt
            if prior:
                group = _combine(board, updated, prior, group)
            if _travel(board, updated, group) > reach + 1e-6:
                rejected["motion"] += 1
                continue
            used.update(group["stitches"])
            t, si = updated, last
            records[dp["name"]] = group
            if turn + 1 < passes and group["after"]["peak_mm"] >= 0.005:
                next_round.append((dp, quality(t, dp, z), group["after"]))
        ranked = next_round
        if not ranked:
            break
    plan = {
        "groups": list(records.values()),
        "stats": dict(counts),
        "rejected": dict(rejected),
        "reach_mil": reach,
        "budget": budget,
        "move_stitches": move_stitches,
        "locked": sorted(locked),
    }
    if sweep_vias:
        plan["sweep_vias"] = True
    if protect_launches:
        plan["protect_launches"] = True
    if shared_returns:
        plan["shared_returns"] = True
        plan["owners"] = shared_stitch.evidence(board, t, run_si(board), si, locked)
    if passes > 1:
        plan["passes"] = passes
    return t, plan
