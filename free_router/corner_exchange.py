"""Exchange the order of a matched crossover without changing either net.

The incoming pair ends in vertical leads, outgoing in horizontal ones, in
a local orthogonal frame. The new pair crosses in the opposite order. One
shared ground stitch follows the pair to a verified reference-plane site.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import product

from . import (
    fit_stitch,
    layer_fit,
    parallel_fit,
    transition_balance,
    turn_check,
    turn_transfer,
)
from .branch_route import safe_drills
from .control_maze import protected
from .link_job import require
from .pair_path import channels, transition_profile, validate_z
from .refine import pair_nets, quality
from .return_balance import _xy
from .return_slide import _valid_returns
from .si import run_si
from .spacing import SpacingIndex
from .turn_transfer import D, E, N, _length
from .via_relief import hole, inside

ROOT = math.sqrt(2)
SLACK = 0.002


def world(frame, point):
    a, b = frame
    x, y = point
    return (round(x * a[0] + y * b[0], 8), round(x * a[1] + y * b[1], 8))


def _exits(run):
    # The end of any later forward straight can anchor the rebuilt exit.
    for part, _ in turn_transfer._lanes(run):
        yield run.section(0, len(part.ids) + 1)


def windows(board, dp, prior):
    pitch = dp["width_mil"] + dp["gap_mil"]
    for frame, arms in turn_transfer.frames(board, dp, prior["path"]):
        a, b, c, d = arms
        if any(r.directions[-4:] != (D, E, D, N) for r in (a, b)):
            continue
        u, v = a.points[-1], b.points[-1]
        if u[0] <= v[0] or u[1] <= v[1]:
            continue
        for first, second in product(_exits(c), _exits(d)):
            (x, y), (s, t) = first.points[-1], second.points[-1]
            if abs(s - x - pitch) <= 0.5 and abs(t - y) <= 2 * pitch:
                yield (
                    frame,
                    (
                        a.section(len(a.ids) - 4, 4),
                        b.section(len(b.ids) - 4, 4),
                        first,
                        second,
                    ),
                )


def allowance(entry, exit):
    """Total horizontal run in a D E D N D E entry followed by N D N.

    Summing the projections cancels both coordinates of the moved via.
    The path length is dy + (sqrt(2)-1)*dx + (2-sqrt(2))*horizontal.
    """
    x, y = entry.points[0]
    u, v = exit.points[-1]
    return (
        _length(entry.points) + _length(exit.points) - (v - y) - (ROOT - 1) * (u - x)
    ) / (2 - ROOT)


def shape(start, stop, via, amount, lead_in, lead_out, height, axis):
    """Solve both 45-degree shoulders in absolute local coordinates."""
    x, y = start
    u, v = via
    a, b = stop
    launch = x + height - y
    approach = u - lead_in
    incoming = [
        start,
        (launch, height),
        (launch + amount - lead_in, height),
        (axis, height + axis - launch - amount + lead_in),
        (axis, v - approach + axis),
        (approach, v),
        via,
    ]
    outgoing = [via, (u, v + lead_out), (a, v + lead_out + a - u), (a, b)]
    return incoming, outgoing


def _split(points, surplus, span):
    """Share a wide corner between two equal offsets along the opposite diagonal.

    A single long east elbow may leave both pitch bands. Use a short
    parallel diagonal midway between the elbows to rejoin the partner.
    The sum of the east projections is unchanged, so length is invariant.
    """
    start, launch, (end, y), (axis, _), *tail = points
    depth = surplus / 2
    x = end - depth
    first = x + span, y + span
    second = x + 2 * span, y + 2 * span + depth
    return [
        start,
        launch,
        (x, y),
        first,
        (first[0], first[1] + depth),
        second,
        (end + 2 * span, second[1]),
        (axis, second[1] + span),
        *tail,
    ]


def _replace(board, frame, runs, paths, ids, positions):
    # paired_bends.build checks both splice points and the turn angles.
    # Exactly one end of each run follows a declared moving via.
    edits = []
    for j, (run, pts) in enumerate(zip(runs, paths, strict=True)):
        moved = (
            (positions[j - 2], *run.points[1:])
            if j >= 2
            else (*run.points[:-1], positions[j])
        )
        edits.append((replace(run, points=moved), pts))
    trial = turn_transfer._replace(board, frame, edits)
    trial.vias = board.vias.copy()
    for i, point in zip(ids, positions, strict=True):
        x, y = world(frame, point)
        trial.vias[i] = replace(board.vias[i], x=x, y=y)
    return trial


def _step(index, signals, arms, gap):
    # Match the approach-to-opposite-hole separation in both directions.
    from .spacing import trace

    return max(
        h.d / 2 + line.w / 2 + index.required(hole(h), trace(line), gap) + SLACK
        for h, arm in zip(signals, reversed(arms[:2]), strict=True)
        for line in (arm.line,)
    )


def _ground_offsets(index, signals, ground, step):
    low = max(
        (s.d + ground.d) / 2 + index.required(hole(s), hole(ground)) for s in signals
    )
    high = min(math.dist(_xy(s), _xy(ground)) for s in signals)
    if high < low + 0.01 or high <= step / ROOT:
        return
    for radius in (low + (high - low) * 0.25, high - 0.005):
        if radius > step / ROOT:
            shift = math.sqrt(radius * radius / 2 - step * step / 4)
            for sign in (1, -1):
                yield step / 2 + sign * shift, step / 2 - sign * shift


def _shadow(board, signals, ground, points, config):
    """Preflight the two new antipads on the SI grid before routing the turns.

    This is only a necessary condition. The full plane map is rebuilt on
    the chosen geometry including unrelated copper and polygon voids.
    """
    cell = config["si_cell_mil"]
    clearance = config.get("si_plane_clear_mil")
    if clearance is None:
        clearance = board.rules.clearance
    x, y = points[-1]
    u, v = board.outline[:2]
    radius = ground.d / 2 + cell
    count = math.ceil(radius / cell)
    for i, j in product(range(-count, count + 1), repeat=2):
        if (i * i + j * j) * cell * cell > radius * radius:
            continue
        cx = u + (math.floor((x + i * cell - u) / cell) + 0.5) * cell
        cy = v + (math.floor((y + j * cell - v) / cell) + 0.5) * cell
        if any(
            math.dist((cx, cy), xy) <= h.d / 2 + clearance
            for xy, h in zip(points[:2], signals, strict=True)
        ):
            return True
    return False


def _plans(board, dp, prior, sites, grounds, reach, counts, config):
    pitch = dp["width_mil"] + dp["gap_mil"]
    width = dp["width_mil"]
    support = pitch + SLACK
    index = SpacingIndex(
        board, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25
    )
    by_site = {(h.net, _xy(h)): i for i, h in enumerate(board.vias)}
    for frame, runs in windows(board, dp, prior):
        a, b, c, d = runs
        keys = [(r.line.net, world(frame, r.points[-1])) for r in (a, b)]
        if any(k not in by_site or k not in grounds for k in keys):
            continue
        if grounds[keys[0]] != grounds[keys[1]]:
            continue
        stitch = next(
            (j for j in sites if _xy(board.vias[j]) == grounds[keys[0]]), None
        )
        if stitch is None:
            continue
        ids = [by_site[k] for k in keys] + [stitch]
        signals = [board.vias[j] for j in ids[:2]]
        step = _step(index, signals, runs, dp["gap_mil"])
        lead = max((v.d + width) / 2 for v in signals) + 0.125
        ha, hb = allowance(a, c), allowance(b, d)
        if min(ha, hb - support * ROOT) < lead + width:
            continue
        surplus = ha - hb + support * ROOT
        split = surplus > (2 * pitch - support) * ROOT
        launches = (1.25, 1, 1.5, 0.75) if split else (2, 1.75, 2.25, 1.5)
        offsets = list(_ground_offsets(index, signals, board.vias[stitch], step))
        counts["windows"] += 1
        # Explore alternative landing sites on a grid relative to the old
        # early via. Use the pair pitch as the unit, not the board origin.
        x0, y0 = b.points[-1]
        unit = pitch / 4
        sites_xy = [(i * unit, j * unit) for i in range(-8, 13) for j in range(-8, 13)]
        sites_xy.sort(key=lambda p: ((p[0] - step) ** 2 + p[1] ** 2, p))
        for dx, dy in sites_xy:
            u, v = x0 + dx, y0 + dy
            pair = [world((E, N), xy) for xy in ((u, v), (u + step, v + step))]
            if any(
                math.dist(_xy(h), world(frame, xy)) > reach
                for h, xy in zip(signals, pair, strict=True)
            ):
                continue
            for gx, gy in offsets:
                ground = u + gx, v + gy
                if math.dist(_xy(board.vias[stitch]), world(frame, ground)) > reach:
                    continue
                # The first departure is always vertical up to this height.
                # Exclude stitches on that copper before enumerating bends.
                near = min(max(gy, 0), lead + support * ROOT)
                if (
                    math.hypot(gx, gy - near)
                    < (board.vias[stitch].d + width) / 2 + dp["gap_mil"]
                ):
                    counts["blocked_sites"] += 1
                    continue
                positions = [*pair, ground]
                counts["site_trials"] += 1
                if _shadow(
                    board,
                    signals,
                    board.vias[stitch],
                    [world(frame, p) for p in positions],
                    config,
                ):
                    counts["antipad_rejects"] += 1
                    continue
                for extra, projection, launch in product(
                    (0.0, 0.125 * pitch), (width + 0.05, 0.75 * pitch), launches
                ):
                    last = lead + extra
                    height = a.points[0][1] + launch * pitch
                    axis = (
                        a.points[0][0] + launch * pitch + ha - last + projection / ROOT
                    )
                    if split:
                        axis += 2 * projection / ROOT
                    first = shape(
                        a.points[0],
                        c.points[-1],
                        pair[0],
                        ha,
                        last,
                        lead + support * ROOT,
                        height,
                        axis,
                    )
                    second = shape(
                        b.points[0],
                        d.points[-1],
                        pair[1],
                        hb,
                        last + support * ROOT,
                        lead,
                        height + support,
                        axis - support,
                    )
                    paths = [first[0], second[0], first[1], second[1]]
                    directions = (D, E, D, N, D, E)
                    if split:
                        paths[0] = _split(paths[0], surplus, projection / ROOT)
                    ideal = (
                        (D, E, D, N) + directions if split else directions,
                        directions,
                        (N, D, N),
                        (N, D, N),
                    )
                    if any(
                        (q[0] - p[0]) * vec[0] + (q[1] - p[1]) * vec[1]
                        < (width + 0.01) * math.hypot(*vec)
                        for j, pts in enumerate(paths)
                        for p, q, vec in zip(pts[:-1], pts[1:], ideal[j], strict=True)
                    ):
                        continue
                    try:
                        t = _replace(board, frame, runs, paths, ids, positions)
                    except ValueError:
                        continue
                    yield (
                        t,
                        ids,
                        {
                            "frame": frame,
                            "lead_mil": last,
                            "offset_mil": (dx, dy),
                            "step_mil": step,
                            "launch_mil": launch * pitch,
                            "projection_mil": projection,
                            "horizontal_mil": [ha, hb],
                            **({"split_mil": surplus / 2} if split else {}),
                        },
                    )


def _vias(before, after, ids, reach):
    index = SpacingIndex(
        after, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25
    )
    for i in ids:
        old, new = before.vias[i], after.vias[i]
        require(
            old != new
            and (old.d, old.drill, old.net) == (new.d, new.drill, new.net)
            and math.dist(_xy(old), _xy(new)) <= reach + 1e-7,
            "Via movement",
        )
        require(
            inside(after, hole(new)) and not index.blocker(hole(new)), "Via clearance"
        )
    moves = {
        (before.vias[i].net, _xy(before.vias[i])): _xy(after.vias[i]) for i in ids[:2]
    }
    new_ground = _xy(after.vias[ids[2]])
    old_ground = _xy(before.vias[ids[2]])
    require(
        all(
            math.dist(xy, new_ground) <= math.dist(k[1], old_ground) + 1e-7
            for k, xy in moves.items()
        ),
        "Longer local return",
    )
    return moves


def _permitted(board, d, prior, si, choices):
    geometry = layer_fit._geometry(board, d, prior, si, local=True)
    if not geometry:
        return {}, {}
    _, grounds = geometry
    return fit_stitch.select(board, choices, si, grounds, set()), grounds


def review(before, after, plan, z, series):
    """Derive the complete moving scope and old stitch eligibility from the board."""
    require(len(before.vias) == len(after.vias), "Changed via count")
    require(plan["move_stitches"] is True, "Stitch motion disabled")
    index = SpacingIndex(
        before, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25
    )
    fixed = protected(before) | set(plan["locked"])
    choices = transition_balance.available(before, fixed)
    pairs = {d["name"]: d for d in before.diff_pairs}
    changed = {
        i
        for i, (a, b) in enumerate(zip(before.vias, after.vias, strict=True))
        if a != b
    }
    si = run_si(before)
    moves, stitches = {}, {}
    for g in plan["groups"]:
        require(g["pair"] in pairs, "Unknown exchange pair")
        d = pairs[g["pair"]]
        ids = g["signal_vias"] + g["stitches"]
        require(
            len(g["signal_vias"]) == 2
            and len(g["stitches"]) == 1
            and all(type(n) is int for n in ids)
            and len(set(ids)) == 3
            and changed.issuperset(ids),
            "Untracked exchange",
        )
        changed.difference_update(ids)
        old = quality(before, d, z)
        sites, grounds = _permitted(before, d, old, si, choices)
        i, j, k = ids
        require(k in sites, "Unqualified ground stitch")
        keys = [(before.vias[n].net, _xy(before.vias[n])) for n in (i, j)]
        require(
            {key[0] for key in keys} == set(pair_nets(d))
            and all(grounds.get(key) == _xy(before.vias[k]) for key in keys),
            "Wrong site owner",
        )
        proposal = g["proposal"]
        basis = tuple(map(tuple, proposal["frame"]))
        matched = next(
            (
                arms
                for frame, arms in windows(before, d, old)
                if frame == basis
                and all(
                    arm.line.net == key[0] and world(frame, arm.points[-1]) == key[1]
                    for arm, key in zip(arms[:2], keys, strict=True)
                )
            ),
            None,
        )
        require(matched is not None, "Not a matched crossover")
        step = _step(index, [before.vias[i], before.vias[j]], matched, d["gap_mil"])
        offset = world(basis, proposal["offset_mil"])
        delta = world(basis, (step, step))
        first = _xy(after.vias[i])
        require(
            abs(step - proposal["step_mil"]) <= 1e-7
            and math.dist(first, tuple(map(sum, zip(keys[1][1], offset, strict=True))))
            <= 1e-7
            and math.dist(
                _xy(after.vias[j]), tuple(map(sum, zip(first, delta, strict=True)))
            )
            <= 1e-7,
            "Crossover landing mismatch",
        )
        moves.update(_vias(before, after, ids, plan["reach_mil"]))
        stitches[k] = sites[k]
    require(not changed, "Unreported moved via")
    fit_stitch.validate(after, stitches, si)
    audit = turn_check._review(before, after, plan, z, series, moves, stitches)
    audit["max_motion_mil"] = max(
        math.dist(_xy(v), _xy(w)) for v, w in zip(before.vias, after.vias, strict=True)
    )
    return audit


def optimize(board, z, series=(), *, locked=(), reach=64, budget=96):
    validate_z(board, z)
    if (
        not math.isfinite(reach)
        or not 0 < reach <= 64
        or type(budget) is not int
        or budget < 0
    ):
        raise ValueError("Invalid exchange budget")
    fixed = protected(board) | set(locked)
    si = run_si(board)
    require(
        not si["issues"] and not any(p["missing"] for p in si["return_paths"]),
        "Expected SI-clean input",
    )
    defs = {d["name"]: d for d in board.diff_pairs}
    require(
        len(defs) == len(board.diff_pairs)
        and len({n for d in defs.values() for n in pair_nets(d)}) == len(defs) * 2,
        "Repeated pair or net",
    )
    choices = transition_balance.available(board, fixed)
    ranked, groups = [], []
    counts, rejected = Counter(), Counter()
    nets = board.nets()
    for d in defs.values():
        if fixed.intersection(pair_nets(d)) or any(
            len(nets.get(n, ())) != 2 for n in pair_nets(d)
        ):
            continue
        prior = quality(board, d, z)
        if not prior["path"]["symmetric"] or not prior["path"]["via_separations_mil"]:
            continue
        profile = transition_profile(board, prior["path"], z)
        if profile["peak_mm"] >= 0.005:
            ranked.append((profile["peak_mm"], d["name"], prior))
    active = board
    for _, name, prior in sorted(ranked, key=lambda r: (-r[0], r[1])):
        if counts["candidates"] >= budget:
            break
        d = defs[name]
        sites, grounds = _permitted(active, d, prior, si, choices)
        if not sites:
            continue
        best = None
        plans = _plans(active, d, prior, sites, grounds, reach, counts, si["config"])
        while counts["candidates"] < budget:
            candidate = next(plans, None)
            if candidate is None:
                break
            t, ids, proposal = candidate
            counts["candidates"] += 1
            try:
                moves = _vias(active, t, ids, reach)
                turn_check.shapes(active, t, d, reach, moves=moves)
                evidence = turn_check.measurements(active, t, d, z, moves=moves)
                gain = min(
                    evidence["coverage"][k]["parallel_mm"]
                    - evidence["old_coverage"][k]["parallel_mm"]
                    for k in ("p", "n")
                )
                worst = max(
                    math.dist(_xy(t.vias[i]), _xy(t.vias[ids[2]])) for i in ids[:2]
                )
                travel = sum(
                    math.dist(_xy(t.vias[i]), _xy(active.vias[i])) for i in ids
                )
                rank = (
                    round(evidence["after"]["peak_mm"], 6),
                    -round(gain, 6),
                    round(worst, 6),
                    round(travel, 6),
                )
                if best and rank >= best[0]:
                    continue
                safe_drills(t, [t.vias[j] for j in ids])
                fit_stitch.validate(t, {ids[2]: sites[ids[2]]}, si)
                latest = run_si(t)
                require(
                    not latest["issues"]
                    and parallel_fit._si_ok(si, latest)
                    and _valid_returns(
                        si, latest, {k: (k[0], xy) for k, xy in moves.items()}
                    ),
                    "SI or return regression",
                )
                require(
                    all(r["accepted"] for r in channels(t, series, z)),
                    "Series channel regression",
                )
            except ValueError as exc:
                rejected[str(exc)] += 1
                continue
            best = (
                rank,
                t,
                latest,
                {
                    **evidence,
                    "pair": name,
                    "proposal": proposal,
                    "signal_vias": ids[:2],
                    "stitches": ids[2:],
                },
            )
        if best:
            _, active, si, group = best
            groups.append(group)
            choices.pop(group["stitches"][0])
    for g in groups:
        g.update(turn_check.edits(board, active, set(pair_nets(defs[g["pair"]]))))
    return active, {
        "groups": groups,
        "locked": sorted(fixed),
        "reach_mil": reach,
        "move_stitches": True,
        "budget": budget,
        "stats": dict(counts),
        "rejected": dict(rejected),
    }
