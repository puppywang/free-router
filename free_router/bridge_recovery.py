"""Use failed routing searches to seed joint, bounded R/C bridge translations."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace

from . import layout_relief as lr
from . import series_alignment as sa
from .coupled_maze import PairMaze
from .refine import pair_nets


def _fixed(board, locked_refs):
    fixed = set(locked_refs) | set(board.source.get("spec", {}).get("fixed", {}))
    return fixed | {r for r, c in board.comps.items() if c.fixed}


def lookahead(current, anchors, series, failure, pending, locked, locked_refs, radius, size, via_limit, budget):
    """Check unresolved staggered pairs against this exact failed routing prefix.

    A grid hitting its cap is inconclusive. A zero-path exhausted grid is
    evidence for trying a joint move, never grounds for accepting copper.
    """
    fixed = _fixed(current, locked_refs)
    candidates = {}
    for _, refs, duo in lr._groups(current, series, locked, locked_refs, allow_anchor=True):
        projection = sa._projection(current, refs, duo)
        if projection and next(sa._plans(refs, projection, fixed, radius), None):
            for d in duo:
                candidates[d["name"]] = refs
    primary = candidates.get(failure["name"])
    if not primary:
        return
    probes = []
    geometry = replace(current, comps=anchors)
    remaining = min(48000, budget)
    for d in pending:
        refs = candidates.get(d["name"])
        if not refs or refs == primary:
            continue
        if len(probes) >= 16 or remaining <= 0:
            break
        limit = min(remaining, 6000)
        maze = PairMaze(geometry, d, budget=limit, via_limit=via_limit, via_size=size)
        found = next(maze.search(), None) is not None
        probes.append(
            dict(
                name=d["name"],
                refs=refs,
                checks=maze.states,
                limit=limit,
                status="path" if found else "limit" if maze.states >= limit else "empty",
            )
        )
        remaining -= maze.states
    if probes:
        failure["bridge_probes"] = probes


def batches(board, series, attempts, locked, locked_refs, radius, log, *, via_size, budget):
    """Try one atomic plan per failed prefix. Keep sequential alternatives available."""
    fixed = _fixed(board, locked_refs)
    groups = {
        refs: (channel, duo)
        for channel, refs, duo in lr._groups(board, series, locked, locked_refs, allow_anchor=True)
    }
    by_name = {d["name"]: d for d in board.diff_pairs}
    seen = set()
    for i, trial in enumerate(attempts):
        if trial["signal_failures"] or not trial["searches"]:
            continue
        already_routed = {s["name"] for s in trial["searches"] if s["proposals"]}
        probes = [
            p
            for p in trial["searches"][-1].get("bridge_probes", ())
            if p["status"] == "empty" and p["name"] not in already_routed
        ]
        if not probes:
            continue
        primary = next(
            sa.alignments(
                board, series, [trial], locked, locked_refs, radius, log, via_size=via_size, budget=budget
            ),
            None,
        )
        if not primary:
            continue
        moved, changes, release, first = primary
        steps = [first]
        offsets = dict(first["offsets_mil"])
        used = set(first["refs"])
        for probe in probes:
            refs = tuple(probe["refs"])
            if used.intersection(refs) or refs not in groups:
                continue
            channel, duo = groups[refs]
            names = {d["name"] for d in duo}
            if probe["name"] not in names or names & set(release):
                continue
            projection = sa._projection(board, refs, duo)
            if not projection:
                continue
            combined = sorted(set(release) | names)
            copper = {n for name in combined for n in pair_nets(by_name[name])}
            for plan in sa._plans(refs, projection, fixed, radius, sweep=True):
                try:
                    variant, edits = lr.relocate(board, {**offsets, **plan}, copper)
                except ValueError as exc:
                    log[str(exc)] += 1
                    continue
                if (
                    via_size
                    and sa._can_launch(variant, by_name[probe["name"]], copper, via_size, budget, locked)
                    is False
                ):
                    log["Deferred obstructed paired launch"] += 1
                    continue
                moved, changes, release = variant, edits, combined
                offsets.update(plan)
                used.update(refs)
                steps.append(
                    dict(
                        strategy="align",
                        channel=channel,
                        refs=refs,
                        failed=probe["name"],
                        axis=projection[0],
                        longitudinal_mil=projection[1],
                        offsets_mil=plan,
                    )
                )
                break
        key = tuple(sorted(offsets.items())), tuple(release)
        if len(steps) > 1 and key not in seen:
            seen.add(key)
            yield moved, changes, release, dict(strategy="batch", source_trial=i, groups=steps)


def _centres(board, refs, duo):
    """Find a parallel row on a shared endpoint, without assuming a connector type."""
    nets = board.nets()
    for pair in duo:
        inner, outer, axes = [], [], []
        for ref in refs:
            p, q = sorted(board.comps[ref].pads, key=lambda pad: pad.net not in pair_nets(pair))
            end = next(other for other in nets[p.net] if other.comp != ref)
            inner.append(p)
            outer.append(end)
            axes.append(complex(p.x - q.x, p.y - q.y))
        if outer[0].comp != outer[1].comp or not abs(axes[0]) or abs(axes[0] - axes[1]) > 0.2:
            continue
        axis = axes[0] / abs(axes[0])

        def row(pads):
            return [complex(p.x, p.y) / axis for p in pads]

        a, b = row(inner), row(outer)
        # Both rows must face each other and have the same pin ordering.
        if any(abs((x - y).real) > 0.2 for x, y in (a, b)) or min(p.real for p in b) <= max(p.real for p in a):
            continue
        if (a[1] - a[0]).imag * (b[1] - b[0]).imag <= 0:
            continue
        delta = (sum(b) - sum(a)).imag / 2
        if abs(delta) > 0.2:
            yield pair["name"], outer[0].comp, axis * 1j * delta


def _travel(delta, refs, previous, radius):
    """Intersect a common transverse ray with each original displacement disk."""
    direction = delta / abs(delta)
    reach = abs(delta)
    for ref in refs:
        prior = complex(*previous.get(ref, (0, 0))) / direction
        reach = min(reach, math.sqrt(max(0, radius**2 - prior.imag**2)) - prior.real)
    return direction * max(0, reach)


def signal_relief(
    board, series, attempts, locked, locked_refs, radius, log, *, parent=None, retained=(), source_offset=0
):
    """Only move a bridge whose routed copper the unresolved signal actually hit."""
    current = board if parent is None else parent
    previous = {} if parent is None else parent.source["layout_delta"]
    groups = list(lr._groups(current, series, locked, locked_refs))
    by_name = {d["name"]: d for d in board.diff_pairs}
    proposals = []
    for i, trial in enumerate(attempts):
        if trial.get("recovered_signal"):
            last = trial["recovered_signal"]
        elif trial.get("channel_pressure"):
            last = trial["channel_pressure"]["search"]
        elif trial["signal_failures"]:
            last = trial["signal_failures"][-1]
            if not trial["rejected"].get("Failed to connect ordinary signal " + last["name"]):
                continue
        else:
            continue
        name = last["name"]
        blocked = Counter(last.get("routing_obstacles", {}))
        routed = {s["name"] for s in trial["searches"] if s["proposals"]}
        for channel, refs, duo in groups:
            if "channel_pressure" in trial and channel != trial["channel_pressure"]["channel"]["name"]:
                continue
            hits = {d["name"]: sum(blocked[n] for n in pair_nets(d)) for d in duo if d["name"] in routed}
            if not any(hits.values()):
                continue
            target = max(hits, key=hits.get)
            release = sorted(set(trial["released"]) | set(retained) | {d["name"] for d in duo})
            for row, end, delta in _centres(current, refs, duo):
                travel = _travel(delta, refs, previous, radius)
                if abs(travel) <= 1e-6:
                    continue
                meta = dict(
                    strategy="centre",
                    channel=channel,
                    refs=refs,
                    failed=target,
                    signal=name,
                    hits=hits[target],
                    source_trial=i + source_offset,
                    row=row,
                    endpoint=end,
                    offset_mil=abs(delta),
                )
                proposals.append((meta, release, travel))
    seen = set()
    for scale in (1, 2 / 3, 1 / 3):
        for meta, release, delta in sorted(proposals, key=lambda item: -item[0]["hits"]):
            step = delta * scale
            shift = (step.real, step.imag)
            key = (meta["refs"], tuple(release), shift)
            if key in seen:
                continue
            seen.add(key)
            names = {n for d in release for n in pair_nets(by_name[d])}
            offsets = dict(previous)
            for ref in meta["refs"]:
                v = complex(*previous.get(ref, (0, 0))) + step
                offsets[ref] = (v.real, v.imag)
            if any(not 0 < math.hypot(*v) <= radius + 1e-7 for v in offsets.values()):
                continue
            try:
                moved, changes = lr.relocate(board, offsets, names)
            except ValueError as exc:
                log[str(exc)] += 1
                continue
            yield moved, changes, release, dict(meta, delta_mil=shift)


def _routing_score(board, report):
    """Compare the final copper of two fully optimized layouts."""
    return dict(
        series_mm=max((r["skew_mm"] for r in report["channels"]), default=0),
        point_mm=max(
            (r["after"]["path"]["skew_mm"] for r in report["pairs"] if "path" in r["after"]), default=0
        ),
        branch_mm=max((r["after"].get("worst_mm", 0) for r in report["pairs"]), default=0),
        vias=len(board.vias),
        issues=len(report["issues"]),
    )


def _better(old, new):
    return (
        new["series_mm"] < old["series_mm"] - 1e-6
        and new["point_mm"] <= old["point_mm"] + 1e-6
        and new.get("branch_mm", 0) <= old.get("branch_mm", 0) + 1e-6
        and new["issues"] <= old["issues"]
        and new["vias"] <= old["vias"]
    )


def _pressure(board, report):
    """Use observed congestion on an accepted series channel with limited skew headroom."""
    channel = max(report.get("channels", ()), key=lambda c: c["skew_mm"], default=None)
    if not channel or not channel.get("accepted") or channel["skew_mm"] < 0.75 * channel["max_skew_mm"]:
        return
    legs = set(channel["positive_nets"])
    nets = {n for d in board.diff_pairs if legs.intersection(pair_nets(d)) for n in pair_nets(d)}
    names = {s["net"] for s in report["signals"]}
    searches = {
        s["name"]: s
        for s in report["signal_searches"]
        if "round" in s and "reserved" in s and s["name"] in names and "reason" not in s
    }

    def hits(s):
        return sum(s.get("routing_obstacles", {}).get(n, 0) for n in nets)

    best = max(searches.values(), key=hits, default=None)
    if best and hits(best):
        return dict(search=best, channel=channel)


def polish(
    board,
    parent,
    result,
    report,
    attempts,
    series,
    locked,
    locked_refs,
    radius,
    log,
    solve,
    finish,
    *,
    remaining=1,
):
    """After an infeasible move, try a shorter step on the same ray within the remaining budget."""
    if remaining <= 0:
        return
    events = [r["stitch_exchange"] for r in report["signals"] if "stitch_exchange" in r]

    def sources():
        for event in events:
            failed = next(s for s in reversed(report["signal_searches"]) if s.get("stitch_exchange") == event)
            yield dict(attempts[-1], recovered_signal=failed)
        pressure = _pressure(board, report)
        if pressure:
            yield dict(attempts[-1], channel_pressure=pressure)

    for prior in sources():
        variants = signal_relief(
            board,
            series,
            [prior],
            locked,
            locked_refs,
            radius,
            log,
            parent=parent,
            retained=prior.get("released", ()),
            source_offset=len(attempts) - 1,
        )
        centre = next(variants, None)
        if centre is not None:
            break
    else:
        return
    discarded = []
    while True:
        variant, changes, release, meta = centre
        moved, trial, steps = solve(variant, release)
        if moved is not None or len(discarded) + 1 >= remaining:
            break
        # Recreate every placement from the same parent. Failed moves never
        # contribute copper, displacement, or signal reservations to the next.
        shorter = next(
            (
                v
                for v in variants
                if all(v[-1].get(k) == meta.get(k) for k in ("channel", "refs", "row", "endpoint"))
                and math.hypot(*v[-1]["delta_mil"]) < math.hypot(*meta["delta_mil"]) - 1e-6
            ),
            None,
        )
        if shorter is None:
            break
        discarded.append(dict(placement=meta, ordering_trials=steps, rejected=steps[-1]["rejected"]))
        centre = shorter
    signal = meta.get("signal") or prior["recovered_signal"]["name"]
    score = _routing_score(result, report)
    choice = dict(signal=signal, original=score, placement=meta, chosen="original", stage="final")
    if discarded:
        choice["discarded"] = discarded
    if moved is not None:
        trial["placements"] = [dict(c, accepted=True) for c in changes]
        history = [*attempts[:-1], prior, dict(steps[-1], placement=meta, ordering_trials=steps)]
        moved, trial = finish(moved, trial, history, None)
        choice["alternative"] = _routing_score(moved, trial)
        if _better(score, choice["alternative"]):
            choice["chosen"] = "centred"
            trial["layout_comparison"] = choice
            return moved, trial, history
    else:
        choice["rejected"] = steps[-1]["rejected"]
    report["layout_comparison"] = choice
