"""Atomic rip-up, coupled pair placement, via relocation, and physical revalidation."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import combinations, islice

from .model import is_gnd
from .pair_path import endpoint_changes
from .paired_channel import Channel
from .refine import assess, pair_nets, quality, rank, splice
from .si import run_si
from .spacing import SpacingIndex, separation, trace
from .surface_channel import SurfaceChannel
from .via_relief import hole, inside, relocate


def _teeth(segment, start, pitch, count, amplitude, sign):
    """A 45-degree excursion adds exactly 2*(sqrt(2)-1)*amplitude."""
    ux = (segment.x2 - segment.x1) / segment.length
    uy = (segment.y2 - segment.y1) / segment.length
    points = [(segment.x1, segment.y1)]

    def point(h, offset):
        return (
            round(segment.x1 + h * ux - offset * uy * sign, 6),
            round(segment.y1 + h * uy + offset * ux * sign, 6),
        )

    for i in range(count):
        h = start + i * 2 * (amplitude + pitch)
        points.extend(
            [
                point(h, 0),
                point(h + amplitude, amplitude),
                point(h + amplitude + pitch, amplitude),
                point(h + 2 * amplitude + pitch, 0),
            ]
        )
    points.append((segment.x2, segment.y2))
    return [replace(segment, x1=x, y1=y, x2=u, y2=v) for (x, y), (u, v) in zip(points, points[1:])]


def balance(board, dp, z):
    """Tune on the layer with the largest signed deficit. Re-measure the full path later."""
    q = quality(board, dp, z)
    path = q["path"]
    if path["skew_mm"] <= q["max_skew_mm"] * 0.25:
        yield board, {}
        return
    short, long = sorted(pair_nets(dp), key=lambda net: path["p" if net == dp["p"] else "n"]["mm"])
    yield from tune_length(board, short, long, path["skew_mm"], q["max_skew_mm"])


def tune_length(board, short, long, amount_mm, tolerance_mm=0, *, region=None):
    """Add a specified planar length to one leg, retaining fixed copper."""
    if not math.isfinite(amount_mm) or amount_mm <= 0:
        raise ValueError("Positive tuning length required")
    missing = amount_mm / 0.0254
    pitch = max(board.rules.pitch_of(n) for n in (short, long))
    total = missing / (2 * (math.sqrt(2) - 1))
    # A branch has an explicit eligibility mask and may have a longer tuning window.
    count = math.ceil(total / ((1.12 if region is None else 1.2) * pitch))
    amp = total / count
    if count > (6 if region is None else 8) or amp < board.rules.width_of(short) / 2:
        if amount_mm <= tolerance_mm:
            yield board, {}
        return
    layer_deficit = Counter()
    for s in board.segs:
        if s.net in (short, long):
            layer_deficit[s.layer] += s.length if s.net == long else -s.length
    index = SpacingIndex(board)
    candidates = sorted(
        ((i, s) for i, s in enumerate(board.segs) if s.net == short and (region is None or i in region)),
        key=lambda t: (-layer_deficit[t[1].layer], -t[1].length),
    )

    def windows(i, s, teeth):
        span = teeth * 2 * (amp + pitch) - pitch
        if s.length < span + 2 * pitch:
            return
        other = [trace(t) for j, t in enumerate(board.segs) if t.net == short and j != i and t.layer == s.layer]
        other.extend(hole(v) for v in board.vias if v.net == short)
        for fraction in (0.5, 0.25, 0.75, 0.05, 0.95):
            start = pitch + (s.length - span - 2 * pitch) * fraction
            for side in (1, -1):
                lines = _teeth(s, start, pitch, teeth, amp, side)
                moved = [trace(t) for t in lines[1:-1]]
                if any(not inside(board, shape) or index.blocker(shape) for shape in moved):
                    continue
                if any(
                    separation(shape, o) < board.rules.clearance_of(short) - 1e-6
                    for shape in moved
                    for o in other
                ):
                    continue
                yield lines

    meta = dict(net=short, excursions=count, amplitude_mil=amp, before_skew_mm=amount_mm)
    for i, s in candidates:
        for lines in windows(i, s, count):
            tuned = replace(board, segs=board.segs[:i] + lines + board.segs[i + 1 :])
            yield tuned, dict(meta, layer=s.layer)
    # Distribute the same excursion budget across up to three straights.
    # Rank by the residual deficit on each physical layer before splicing.
    regions = [(i, s) for i, s in candidates if s.length >= 2 * amp + 3 * pitch][:12]
    choices = {}
    for i, s in regions:
        for teeth in range(1, count):
            lines = next(windows(i, s, teeth), None)
            if lines:
                choices[i, teeth] = lines
    options = []
    for size in range(2, min(3, count) + 1):
        for cuts in combinations(range(1, count), size - 1):
            parts = [b - a for a, b in zip((0, *cuts), (*cuts, count))]
            for group in combinations(regions, size):
                key = tuple((i, k) for (i, _), k in zip(group, parts))
                if not all(k in choices for k in key):
                    continue
                residual = layer_deficit.copy()
                for (_, s), k in zip(group, parts):
                    residual[s.layer] -= missing * k / count
                options.append((sum(map(abs, residual.values())), size, key))
    for _, _, key in sorted(options):
        if any(
            a.layer == b.layer and separation(trace(a), trace(b)) < board.rules.clearance_of(short) - 1e-6
            for u, v in combinations(key, 2)
            for a in choices[u][1:-1]
            for b in choices[v][1:-1]
        ):
            continue
        segs = board.segs.copy()
        for i, k in sorted(key, reverse=True):
            segs[i : i + 1] = choices[i, k]
        layers = [board.segs[i].layer for i, _ in key]
        yield replace(board, segs=segs), dict(meta, layer=layers[0], layers=layers, split=[k for _, k in key])
    if amount_mm <= tolerance_mm:
        yield board, {}


def _neighbours(previous, candidate, moved, z):
    others = {m["net"] for m in moved if not is_gnd(m["net"])}
    changes = endpoint_changes(previous, candidate, others, z)
    if any(abs(row["delta_mm"]) > 0.001 or not row["same_transitions"] for row in changes):
        raise ValueError("neighbour_path")
    return changes


def _pressures(si, nets, vias):
    needed = [
        r["at"]
        for r in si["return_paths"]
        if r["net"] not in nets
        and r["need"] == "via"
        and any(is_gnd(n) for n in r["plane_nets"])
        and not r["missing"]
    ]
    needed += [(v.x, v.y) for v in vias]
    return needed, si["config"]["si_return_via_mil"]


def solve(board, dp, z, series=(), *, budget=40000, proposals=64, limit=40, locked=(), growth=0.05):
    """Search both legs together. Any failed check leaves all original objects untouched."""
    nets = pair_nets(dp)
    if set(nets).intersection(locked):
        raise ValueError("Locked target")
    si = run_si(board)
    old = quality(board, dp, z)
    kind = Channel if any(p.through for p in board.pads if p.net in nets) else SurfaceChannel
    channel = kind(board, dp, budget, locked=locked)
    report = dict(strategy=kind.__name__, before=old, attempts=0, accepted=False, rejected=Counter())
    winner = None
    for route, blockers in islice(channel.proposals(), proposals):
        report["attempts"] += 1
        rest = channel.rest
        active = replace(rest, segs=rest.segs + route.segs, vias=rest.vias + route.vias)
        try:
            changed, history = relocate(active, blockers, locked, *_pressures(si, nets, route.vias), limit)
            if changed is None:
                raise ValueError("no_safe_relocation")
            # The seed can only provide the target pair. All other copper comes from this transaction.
            layout = replace(changed, segs=changed.segs[: len(rest.segs)], vias=changed.vias[: len(rest.vias)])
            routed, _ = splice(layout, changed, dp)
            neighbours = _neighbours(board, routed, history, z)
            tuned_any = False
            for seed, tune in islice(balance(routed, dp, z), 10):
                tuned_any = True
                q = quality(seed, dp, z)
                if winner is not None and rank(q) >= rank(report["after"]):
                    continue
                accepted, detail = assess(layout, seed, dp, z, old, si, growth, series)
                if accepted is None:
                    report["rejected"].update(detail["rejected"])
                    continue
                after = run_si(accepted)
                if any(
                    after["metrics"][k] > si["metrics"][k]
                    for k in ("issues", "si_diff_layer_mm", "si_diff_unpaired_vias", "si_diff_uncoupled_mid_mm")
                ):
                    report["rejected"]["board_si"] += 1
                    continue
                winner = accepted
                report.update(
                    accepted=True,
                    after=detail["after"],
                    moves=history,
                    neighbour_paths=neighbours,
                    tune=tune,
                    channels=detail.get("channels", []),
                )
                break
            if not tuned_any:
                report["rejected"]["no_tuning_space"] += 1
        except ValueError as ex:
            report["rejected"][str(ex)] += 1
        if (
            winner is not None
            and report["after"]["uncoupled_mid_mm"] == 0
            and report["after"]["layer_mismatch_mm"] <= 1
        ):
            break
    report.update(states=channel.states, statistics=channel.stats, obstacles=channel.obstacles.most_common(15))
    return winner, report
