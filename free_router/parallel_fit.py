"""Joint continuous optimization of paired bends between fixed electrical contacts.

The variables are displacements of bend centres. The old board is feasible at
zero. A second set of variables describes the *increase* in each mutual span,
bounded by its four endpoint projections. No sample points or net ordering
assumptions enter the objective.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import replace

import numpy as np

from . import layer_fit, linear_move, prefix_fit
from .control_maze import protected
from .phase import _ends, _self_clear
from .refine import pair_nets
from .return_slide import _valid_returns
from .si import _uncoupled, run_si
from .spacing import Shape, SpacingIndex, explicit_copper, separation, trace
from .via_relief import inside

MIL_MM = 0.0254


def _parallel(s, pitch, others):
    """Union of same-layer nominal-pitch overlap on s. Count each interval once."""
    dx, dy = (s.x2 - s.x1) / s.length, (s.y2 - s.y1) / s.length
    pieces = []
    for t in others:
        if s.layer != t.layer:
            continue
        ex, ey = t.x2 - t.x1, t.y2 - t.y1
        x, y = t.x1 - s.x1, t.y1 - s.y1
        if abs(dx * ey - dy * ex) > 2e-5 or abs(abs(dx * y - dy * x) - pitch) > 0.5:
            continue
        start = x * dx + y * dy
        a, b = sorted((start, start + ex * dx + ey * dy))
        if a < s.length and b > 0:
            pieces.append((max(a, 0.0), min(b, s.length)))
    end = total = 0.0
    for a, b in sorted(pieces):
        total += max(0.0, b - max(a, end))
        end = max(end, b)
    return total


def measure(board, dp):
    """Separate strictly parallel overlap from near-field geometric coverage."""
    pitch = dp["width_mil"] + dp["gap_mil"]
    p, n = ([s for s in board.segs if s.net == net] for net in pair_nets(dp))
    if not p or not n or any(s.length <= 1e-7 or s.arc >= 0 or s.scale != 1 for s in p + n):
        raise ValueError("Expected nonempty straight pair")
    result = {}
    for leg, a, b in (("p", p, n), ("n", n, p)):
        result[leg] = {
            "parallel_mm": sum(_parallel(s, pitch, b) for s in a) * MIL_MM,
            "near_mm": sum(s.length - _uncoupled(s, b, [], pitch + 0.5, 0)[0] for s in a) * MIL_MM,
            "within_two_pitches_mm": sum(s.length - _uncoupled(s, b, [], pitch * 2, 0)[0] for s in a)
            * MIL_MM,
            "mm": sum(s.length for s in a) * MIL_MM,
        }
    return result


def _sections(board, dp, copper):
    """Partition each layer into open chains at pads, branches and plated centres."""
    names = set(pair_nets(dp))
    fixed = {(v.net, (v.x, v.y)) for v in board.vias if v.net in names}
    pads = [o for o in explicit_copper(board) if o.kind.endswith("Pad") and o.net in names]
    edges = defaultdict(list)
    for i, s in copper.items():
        a, b = _ends(s)
        for p, q in ((a, b), (b, a)):
            key = (s.net, p)
            edges[key].append((i, (s.net, q)))
            disk = Shape(s.net, s.layer, (p,), s.w / 2, s.net)
            if any(
                pad.net == s.net and pad.layer in ("*", s.layer) and separation(disk, pad) < 0.05
                for pad in pads
            ):
                fixed.add(key)
    fixed.update(k for k, v in edges.items() if len(v) != 2 or len({copper[i].layer for i, _ in v}) != 1)
    seen = set()
    chains = []
    for start in sorted(fixed):
        for i, pt in edges.get(start, ()):
            if i in seen:
                continue
            section = []
            while i not in seen:
                seen.add(i)
                section.append(i)
                if pt in fixed:
                    break
                i, pt = next(e for e in edges[pt] if e[0] != i)
            else:
                raise ValueError("Cyclic track section")
            chains.append(section)
    if seen != copper.keys():
        raise ValueError("Loop without terminals")
    return fixed, chains


def _ramps(copper, chains):
    """Find 45° shoulders of trapezoids, in either travel direction, including diagonal runs."""
    result = set()
    for chain in chains:
        if len(chain) < 5:
            continue

        def axis(i):
            s = copper[i]
            return complex(s.x2 - s.x1, s.y2 - s.y1) / s.length

        # First, middle and last straight have a common axis. The two
        # intervening ramps are orthogonal to one another and meet it at 45°.
        dirs = [axis(i) for i in chain]
        for j in range(2, len(chain) - 2):
            a, b, _, d, e = (u / dirs[j] for u in dirs[j - 2 : j + 3])
            if (
                abs(a.imag) < 2e-6
                and abs(e.imag) < 2e-6
                and abs(abs(b.imag) - math.sqrt(0.5)) < 2e-6
                and abs(abs(d.imag) - math.sqrt(0.5)) < 2e-6
                and abs((b / d).real) < 2e-6
            ):
                result.update((chain[j - 1], chain[j + 1]))
    return result


def _form(board, dp, reach):
    model = layer_fit._model(board, dp, (), {}, reach, local=True, planar=True, compact=True, pin_vias=True)
    if not model:
        return
    cost, equal, limits, free, copper, _ = model
    stops, chains = _sections(board, dp, copper)
    zero = np.zeros((2, len(cost)))
    for pt in sorted(stops & free.keys()):
        equal.extend(free[pt])
    pitch = dp["width_mil"] + dp["gap_mil"]
    ramps = _ramps(copper, chains)
    for section in chains:
        delta = np.zeros(len(cost))
        for i in section:
            s = copper[i]
            a, b = _ends(s)
            derivative = (np.subtract(b, a) / s.length) @ (
                free.get((s.net, b), zero) - free.get((s.net, a), zero)
            )
            # Never collapse short runs to earn projection at a tuning bend.
            if i not in ramps:
                limits.append((-derivative, max(0.0, s.length - pitch)))
            delta += derivative
        equal.append(delta)
    matches = prefix_fit._overlaps(dp, model)
    return model, matches


def _solve(model, matches, pivots):
    cost, equal, limits, *_ = model
    m, n = len(matches), len(cost)
    if not m or m > 160 or len(limits) > 18000:
        return
    eq = [np.pad(row, (0, m)) for row in equal]
    lim = [(np.pad(row, (0, m)), value) for row, value in limits]
    for i, group in enumerate(matches):
        for row, slack in group:
            a = np.pad(row, (0, m))
            a[n + i] = 1
            lim.append((a, slack))
    objective = np.r_[np.zeros(n), np.ones(m)]
    travel = np.r_[np.full(n, 0.0001), np.zeros(m)]
    result = linear_move.maximize(objective, eq, lim, pivots, travel=travel)
    if result:
        x, steps = result
        return x[:n], steps


def _check_paths(board, t, dp):
    names = set(pair_nets(dp))
    old = {i: s for i, s in enumerate(board.segs) if s.net in names}
    stops, chains = _sections(board, dp, old)
    ramps = _ramps(old, chains)
    seen, reverse = {}, {}
    pitch = dp["width_mil"] + dp["gap_mil"]
    for i, s in old.items():
        r = t.segs[i]
        if (s.net, s.layer, s.w, s.arc, s.scale) != (r.net, r.layer, r.w, r.arc, r.scale) or r.length < min(
            s.length, s.w + 0.02 if i in ramps else pitch
        ) - 2e-6:
            raise ValueError("Track shape")
        a, b = np.subtract(_ends(s)[1], _ends(s)[0])
        u, v = np.subtract(_ends(r)[1], _ends(r)[0])
        if abs(a * v - b * u) > 1e-6 * s.length or a * u + b * v <= 0:
            raise ValueError("Changed heading")
        for p, q in zip(_ends(s), _ends(r), strict=True):
            if (
                seen.setdefault((s.net, p), q) != q
                or reverse.setdefault((s.net, q), p) != p
                or ((s.net, p) in stops and p != q)
            ):
                raise ValueError("Changed contact or junction")
    if any(abs(sum(old[i].length - t.segs[i].length for i in chain)) > 2e-6 for chain in chains):
        raise ValueError("Changed span length")


def _landings(board, indices):
    """Preserve every same-net pad and via contact, including mid-segment ones."""
    fixed = defaultdict(list)
    for i, o in enumerate(explicit_copper(board)):
        if o.kind.endswith("Pad") or o.kind == "Via":
            fixed[o.net].append((i, o))
    for i in indices:
        line = trace(board.segs[i])
        for j, shape in fixed[line.net]:
            if shape.layer in (line.layer, "*") and separation(line, shape) <= 1e-7:
                yield i, j


def _check(board, t, d, ids, before):
    from .route_pairs import _check_copper

    if t.vias != board.vias:
        raise ValueError("Changed via")
    _check_paths(board, t, d)
    after = measure(t, d)
    gain = min(after[k]["parallel_mm"] - before[k]["parallel_mm"] for k in ("p", "n"))
    if gain < 0.01 or any(
        after[k][f] + 1e-7 < before[k][f] for k in ("p", "n") for f in ("near_mm", "within_two_pitches_mm")
    ):
        raise ValueError("Coverage")
    ix = SpacingIndex(t, octagonal_vias=True, octagonal_tracks=True, via_track_margin=0.25)
    changes = [i for i in ids if board.segs[i] != t.segs[i]]
    for i in changes:
        o = trace(t.segs[i])
        if not inside(t, o) or ix.blocker(o, d["gap_mil"]):
            raise ValueError("Spacing")
    names = set(pair_nets(d))

    def subset(state):
        return replace(
            state, segs=[state.segs[i] for i in ids], vias=[v for v in state.vias if v.net in names]
        )

    old, new = subset(board), subset(t)
    edited = [j for j, i in enumerate(ids) if i in changes]
    # A short jog can open up between its neighbours' round end caps.
    # Protect actual landings separately from such incidental cap overlap.
    if not _self_clear(old, new, edited) or set(_landings(old, edited)) != set(_landings(new, edited)):
        raise ValueError("Contact")
    _check_copper(t, names, branched=any(len(t.nets()[n]) > 2 for n in names))
    return after, changes


def _si_ok(initial, current):
    rows = {(q["p"], q["n"]): q for q in current["diff_pairs"]}
    for old in initial["diff_pairs"]:
        new = rows.get((old["p"], old["n"]))
        if (
            not new
            or new["uncoupled_mid_mm"] > old["uncoupled_mid_mm"]
            or new["layer_mismatch_mm"] > old["layer_mismatch_mm"]
            or new["unpaired_vias"] != old["unpaired_vias"]
        ):
            return False
    return True


def _cumulative_bounds(model, original, reach):
    """Intersect this move with the box around the input, even after partial steps."""
    _, _, limits, free, copper, _ = model
    seen = set()
    for i, s in copper.items():
        for a, b in zip(_ends(original.segs[i]), _ends(s), strict=True):
            key = (s.net, b)
            if key not in free or key in seen:
                continue
            seen.add(key)
            for row, offset in zip(free[key], np.subtract(b, a), strict=True):
                limits.extend(((row, reach - offset), (-row, reach + offset)))


def _step(board, t, d, reach, stats, budget, initial, prior):
    try:
        problem = _form(t, d, reach)
    except ValueError:
        stats["unsupported"] += 1
        return
    if not problem:
        return
    model, matches = problem
    if not matches:
        stats["no_overlap"] += 1
        return
    if prior:
        _cumulative_bounds(model, board, reach)
    cap = min(budget, 1000)
    result = _solve(model, matches, cap)
    stats["budget_used"] += result[1] + 1 if result else cap
    if result is None:
        stats["stationary"] += 1
        return
    before = measure(t, d)
    ids = list(model[4])
    for scale in (1.0, 0.75, 0.5, 0.25, 0.125):
        q = layer_fit._build(t, model, result[0], scale)
        try:
            after, changes = _check(t, q, d, ids, before)
            if prior:
                after, changes = _check(board, q, d, ids, prior["before"])
                if any(
                    max(abs(x - u), abs(y - v)) > reach + 1e-6
                    for i in changes
                    for (x, y), (u, v) in zip(_ends(board.segs[i]), _ends(q.segs[i]), strict=True)
                ):
                    raise ValueError("Cumulative displacement")
        except ValueError as e:
            stats[str(e)] += 1
            continue
        last = run_si(q)
        if last["issues"] or not _valid_returns(initial, last, {}) or not _si_ok(initial, last):
            stats["si"] += 1
            continue
        group = {
            "pair": d["name"],
            "before": prior["before"] if prior else before,
            "after": after,
            "scale": scale,
            "segments": changes,
            "steps": result[1],
        }
        if prior:
            history = prior.get("history", [{k: prior[k] for k in ("scale", "steps")}])
            group["history"] = [*history, {"scale": scale, "steps": result[1]}]
        return q, group


def optimize(board, *, locked=(), reach=24, budget=16000, passes=1):
    """Continue improving successful pairs within a single motion and iteration budget."""
    if not math.isfinite(reach) or not 0 < reach <= 64 or type(budget) is not int or budget < 0:
        raise ValueError("Invalid parallel fit bounds")
    if type(passes) is not int or not 1 <= passes <= 8:
        raise ValueError("Use one to eight passes")
    fixed = protected(board) | set(locked)
    pairs = sorted(board.diff_pairs, key=lambda d: d["name"])
    if len({d["name"] for d in pairs}) != len(pairs) or len(
        {n for d in pairs for n in pair_nets(d)}
    ) != 2 * len(pairs):
        raise ValueError("Repeated pair or differential net")
    initial = run_si(board)
    if initial["issues"]:
        raise ValueError("Requires a clean SI baseline")
    t = board
    stats = Counter()
    plans = {}
    for _ in range(passes):
        improved = []
        for d in pairs:
            left = budget - stats["budget_used"]
            if left < 32:
                break
            if fixed.intersection(pair_nets(d)):
                stats["locked"] += 1
                continue
            attempt = _step(board, t, d, reach, stats, left, initial, plans.get(d["name"]))
            if attempt:
                t, plans[d["name"]] = attempt
                improved.append(d)
        if not improved:
            break
        pairs = improved
    report = {"groups": list(plans.values()), "stats": dict(stats), "budget": budget, "reach_mil": reach}
    if passes > 1:
        report["passes"] = passes
    return t, report
