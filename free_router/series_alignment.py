"""Jointly align series passives when one leg is staggered along the signal direction."""

from __future__ import annotations

import math
from dataclasses import replace

from . import layout_relief as lr
from .elbow_channel import ElbowChannel
from .refine import pair_nets


def _projection(board, refs, duo):
    """Measure the longitudinal mismatch at both ends, preserving the transverse pitch."""
    rows = []
    for ref in refs:
        pads = board.comps[ref].pads
        row = [next(p for p in pads if p.net in pair_nets(d)) for d in duo]
        rows.append([(p.x, p.y) for p in row])
    a, b = rows[0]
    length = math.dist(a, b)
    if length <= 0:
        return
    # Both pad rows must have the same pitch and polarity. A simple shift
    # cannot repair a mirror, a rotation or an unmatched pair of packages.
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    direction = (ux, uy)
    near, far = [(p[0] - q[0], p[1] - q[1]) for p, q in zip(*rows, strict=True)]
    if math.dist(near, far) > 0.2:
        return
    delta = sum(x * ux + y * uy for x, y in (near, far)) / 2
    transverse = abs(near[0] * uy - near[1] * ux)
    pitch = max(
        d.get("width_mil", board.rules.width_of(d["p"]))
        + max(d.get("gap_mil", 0), *(board.rules.clearance_of(n) for n in pair_nets(d)))
        for d in duo
    )
    if transverse < pitch or abs(delta) <= 0.2:
        return
    return direction, delta


def _plans(refs, projection, fixed, radius, *, sweep=False):
    """Intersect the two legal travel intervals with their common centreline."""
    axis, delta = projection
    mid = delta / 2
    reach = radius - abs(mid)
    if reach < -1e-7:
        return
    samples = [mid, 0, delta]
    if sweep and not set(refs) & fixed:
        samples.extend(mid + sign * reach * factor for factor in (1 / 3, 2 / 3, 1) for sign in (1, -1))
    seen = set()
    for target in sorted(samples, key=lambda x: abs(x - mid)):
        key = {}
        for ref, shift in zip(refs, (target - delta, target), strict=True):
            if abs(shift) <= 1e-7:
                continue
            if ref in fixed or abs(shift) > radius + 1e-7:
                break
            key[ref] = tuple(round(x * shift, 6) for x in axis)
        else:
            token = tuple(key.items())
            if key and token not in seen and all(math.hypot(*v) <= radius + 1e-7 for v in key.values()):
                seen.add(token)
                yield key


def _can_launch(board, dp, removed, via_size, budget, locked):
    """Use the real paired via and trace geometry, on just the released subproblem.

    A missing proposal lowers the priority of the placement. The full maze can
    still find a different topology, so this is not an acceptance check.
    """
    clean = replace(
        board,
        segs=[s for s in board.segs if s.net not in removed],
        vias=[v for v in board.vias if v.net not in removed],
    )
    try:
        maze = ElbowChannel(clean, dp, limit=min(1200, budget), via=via_size, locked=locked)
    except ValueError:
        return None
    return next(maze.proposals(), None) is not None


def alignments(
    board,
    series,
    attempts,
    locked,
    locked_refs,
    radius,
    log,
    *,
    via_size=None,
    budget=0,
    parent=None,
    retained=(),
):
    """Only react to a failed leg of the channel being moved, never to a fixture hint."""
    earlier = ()
    if parent:
        earlier = (*parent.get("prior", ()), {k: v for k, v in parent.items() if k != "prior"})
    reserved = {ref for step in earlier for ref in step["refs"]}
    needed = {step["failed"] for step in earlier}
    previous = {ref: v for step in earlier for ref, v in step["offsets_mil"].items()}
    failed = {}
    for trial in attempts:
        if trial["signal_failures"] or not trial["searches"]:
            continue
        # Require a feasible route through all earlier bottlenecks in this
        # exact search order before extending the placement to another bridge.
        if needed and not needed <= {s["name"] for s in trial["searches"][:-1] if s["proposals"]}:
            continue
        last = trial["searches"][-1]
        if last.get("proposals") == 0 and last["name"] not in needed:
            failed.setdefault(last["name"], trial)
    if not failed:
        return
    fixed = set(locked_refs) | set(board.source.get("spec", {}).get("fixed", {}))
    fixed.update(ref for ref, c in board.comps.items() if c.fixed)
    groups = lr._groups(board, series, locked, locked_refs, allow_anchor=True)
    candidates = []
    for channel, refs, duo in groups:
        if reserved.intersection(refs):
            continue
        names = tuple(d["name"] for d in duo)
        stop = next((name for name in failed if name in names), None)
        if not stop:
            continue
        projection = _projection(board, refs, duo)
        if projection is None:
            continue
        for i, offsets in enumerate(_plans(refs, projection, fixed, radius, sweep=bool(via_size and budget))):
            candidates.append((i, channel, refs, names, stop, offsets, projection))
    by_name = {d["name"]: d for d in board.diff_pairs}
    delayed = []
    for _, channel, refs, names, stop, offsets, (axis, delta) in sorted(candidates, key=lambda row: row[:3]):
        trial = failed[stop]
        released = sorted(set(trial["released"]) | set(names) | set(retained))
        copper = {n for key in released for n in pair_nets(by_name[key])}
        try:
            moved, changes = lr.relocate(board, {**previous, **offsets}, copper)
        except ValueError as exc:
            log[str(exc)] += 1
            continue
        attempt = (
            moved,
            changes,
            released,
            dict(
                strategy="align",
                channel=channel,
                refs=refs,
                failed=stop,
                longitudinal_mil=delta,
                axis=axis,
                offsets_mil=offsets,
                pad_conflicts=sum(
                    count
                    for key, count in trial["searches"][-1].get("obstacles", ())
                    if key in {p.key for r in refs for p in board.comps[r].pads}
                ),
            ),
        )
        if earlier:
            attempt[-1]["prior"] = earlier
        if via_size and budget and _can_launch(moved, by_name[stop], copper, via_size, budget, locked) is False:
            log["Deferred obstructed paired launch"] += 1
            delayed.append(attempt)
        else:
            yield attempt
    yield from delayed
