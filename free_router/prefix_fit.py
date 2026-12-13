"""Minimise worst accumulated pair skew at vias while preserving layer balance."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict

import numpy as np

from . import layer_fit, linear_move
from .branch_route import safe_drills
from .bundle_job import tracks
from .control_maze import protected
from .copper import _pt_seg_dist
from .pair_path import channels, transition_profile
from .phase import _ends
from .refine import pair_nets
from .return_balance import _xy
from .si import run_si

MIL_MM = 0.0254


def _walk(board, leg, model, depth):
    """Differentiate the path in terminal order, ignoring original segment order."""
    cost, equal, _, free, copper, _ = model
    adj = defaultdict(list)
    net = leg["net"]
    for s in copper.values():
        if s.net == net:
            a, b = _ends(s)
            adj[a].append(b)
            adj[b].append(a)
    leaves = [k for k, t in adj.items() if len(t) == 1]
    if len(leaves) != 2 or any(len(t) > 2 for t in adj.values()):
        return
    p = min(leaves, key=lambda pt: math.dist(pt, _xy(board.pad(leg["terminals"][0]))))
    ordered = []
    prior = None
    zero = np.zeros((2, len(cost)))
    length = np.zeros(len(cost))
    rows = []
    targets = [tuple(t["xy"]) for t in leg["transitions"]]
    # A terminal plated hole may be reported at its rounded pad centre.
    # The fixed lead endpoint, not that rounded coordinate, ends the walk.
    if targets and leg["transitions"][-1]["kind"] == "pin":
        pad = board.pad(leg["terminals"][-1])
        endpoint = next(pt for pt in leaves if pt != p)
        if not pad.through or targets[-1] != _xy(pad) or math.dist(endpoint, _xy(pad)) > 0.08:
            return
        targets[-1] = endpoint
    for i in range(len(adj) - 1):
        options = [t for t in adj[p] if t != prior]
        if len(options) != 1:
            return
        v = options[0]
        direction = np.subtract(v, p)
        diff = free.get((net, v), zero) - free.get((net, p), zero)
        length = length + (direction / np.linalg.norm(direction)) @ diff
        if min(i, len(adj) - i - 2) < depth:
            equal.extend(diff)
        prior, p = p, v
        if p in targets:
            rows.append(length)
            ordered.append(p)
    if ordered == targets:
        return rows


def _capsule(pt, delta, a, b, u, v, separation, radius, sides=8):
    """An inscribed polygon swept over a straight partner segment, free to stretch."""
    angle = math.atan2(separation[1], separation[0])
    step = math.tau / sides
    normal = math.atan2(b[1] - a[1], b[0] - a[0]) + math.pi / 2
    # Segment direction is fixed. The endpoint supporting each half-space
    # therefore remains the same even as the two endpoints slide.
    directions = [angle + (k + 0.5) * step for k in range(sides)] + [normal, normal + math.pi]
    for theta in directions:
        axis = np.array([math.cos(theta), math.sin(theta)])
        p, h = (a, u) if axis @ np.subtract(a, b) >= 0 else (b, v)
        offset = radius * math.cos(math.remainder(theta - angle, step))
        yield axis @ (delta - h), max(0.0, offset - axis @ np.subtract(pt, p))


def _coverage(board, dp, model, reach, *, masked_caps=False):
    """Keep covered corners within reach of their partner. Separate own vias."""
    cost, _, limits, free, copper, _ = model
    zero = np.zeros((2, len(cost)))
    rule = board.rules
    radius = 2 * (rule.width_of(dp["p"]) + rule.clearance_of(dp["p"])) + 4
    for (net, pt), delta in free.items():
        for layer in sorted({s.layer for s in copper.values() if s.net == net and pt in _ends(s)}):
            hits = []
            for i, s in copper.items():
                if s.net != net and s.layer == layer:
                    a, b = _ends(s)
                    d, t = _pt_seg_dist(*pt, *a, *b)
                    if d <= radius + 1e-7:
                        hits.append((d, i, t))
            if not hits:
                continue
            d, i, t = min(hits)
            s = copper[i]
            a, b = _ends(s)
            u, v = (free.get((s.net, p), zero) for p in (a, b))
            separation = np.subtract(pt, a) - t * np.subtract(b, a)
            limits.extend(_capsule(pt, delta, a, b, u, v, separation, max(radius - 0.05, d)))
    _via_clearance(model, reach, masked_caps=masked_caps)


def _via_clearance(model, reach, *, masked_caps=False):
    from .phase import _masked, _outer_bend
    from .spacing import trace
    from .via_relief import hole

    cost, _, limits, free, copper, vias = model
    zero = np.zeros((2, len(cost)))
    for via in vias.values():
        pt = _xy(via)
        shift = free.get((via.net, pt), zero)
        for s in copper.values():
            a, b = _ends(s)
            if via.net != s.net or pt in (a, b):
                continue
            dist, t = _pt_seg_dist(*pt, *a, *b)
            bound = (s.w + via.d) / 2
            if dist > bound + 2.83 * reach + 0.12:
                continue
            if dist <= bound + 1e-7:
                # An earlier step may have moved a cap under the straight
                # lead. Such a cap must stay covered in every later step.
                if not _masked(hole(via), trace(s), copper.values()):
                    continue
                bound = via.d / 2 + s.w / 2 * (math.sqrt(2) - 1)
            elif masked_caps and _outer_bend(hole(via), trace(s), copper.values()) is not None:
                bound = via.d / 2 + s.w / 2 * (math.sqrt(2) - 1)
            axis = (np.subtract(pt, a) - t * np.subtract(b, a)) / dist
            for p in (a, b):
                row = axis @ (free.get((s.net, p), zero) - shift)
                limits.append((row, max(0.0, axis @ np.subtract(pt, p) - bound - 0.12)))


def _overlaps(dp, model, *, variable_pitch=False):
    """Each overlap is the minimum of four affine end-to-start distances."""
    cost, equal, limits, free, copper, _ = model
    zero = np.zeros((2, len(cost)))
    pitch = dp["width_mil"] + dp["gap_mil"]
    matches = []
    for s in copper.values():
        if s.net != dp["p"]:
            continue
        a, b = _ends(s)
        axis = np.subtract(b, a) / s.length
        normal = axis[::-1] * np.array([1, -1])

        def project(net, p):
            return axis @ np.subtract(p, a), axis @ free.get((net, p), zero)

        left, right = project(s.net, a), project(s.net, b)
        for t in copper.values():
            if t.net != dp["n"] or t.layer != s.layer:
                continue
            u, v = _ends(t)
            if abs(np.subtract(v, u) @ normal) > 2e-5 or abs(abs(np.subtract(u, a) @ normal) - pitch) > 0.5:
                continue
            lo, hi = sorted((project(t.net, u), project(t.net, v)), key=lambda k: k[0])
            old = min(hi[0], right[0]) - max(lo[0], left[0])
            if old < 0.01:
                continue
            if not variable_pitch:
                equal.append(normal @ (free.get((s.net, a), zero) - free.get((t.net, u), zero)))
            options = []
            for end in (right, hi):
                for start in (left, lo):
                    row = start[1] - end[1]
                    length = end[0] - start[0]
                    options.append((row, max(0.0, length - old)))
                    limits.append((row, length - min(old, 0.05)))
            matches.append(options)
    return matches


def _solve(model, path, profile, rows, matches, counts, limit, *, reserve=()):
    cost, eq, lim, *_ = model
    if len(lim) > 20000:
        return
    # Final coordinate is the reduction in peak skew. The old path, with
    # zero reduction, is feasible. Enforce both directions at every via.
    equal = [np.r_[row, 0.0] for row in eq]
    constraints = [(np.r_[row, 0.0], rhs) for row, rhs in lim]
    constraints.extend((np.r_[-gradient, factor], 0.0) for gradient, factor in reserve)
    total = (path["p"]["mm"] - path["n"]["mm"]) / MIL_MM
    for step, row in zip(profile["steps"], rows, strict=True):
        prefix = (step["p_mm"] - step["n_mm"]) / MIL_MM
        for offset in (prefix, prefix - total):
            for sign in (1, -1):
                constraints.append(
                    (np.r_[row * sign, 1.0], max(0.0, profile["peak_mm"] / MIL_MM - sign * offset))
                )
                constraints.append((np.r_[row * sign, 0.0], max(0.0, abs(offset) - sign * offset)))
    for _ in range(12):
        cap = min(640, limit - counts["pivots"])
        if cap < 32:
            return
        counts["solves"] += 1
        answer = linear_move.maximize(np.r_[cost * 0.04, 1.0], equal, constraints, cap)
        counts["pivots"] += answer[1] + 1 if answer else cap
        if not answer:
            return
        x = answer[0][:-1]
        if answer[0][-1] * MIL_MM < 0.005:
            return
        # Enforce aggregate projected overlap by separating the active
        # affine pieces, avoiding an exponential list of combinations.
        cuts = [max(opts, key=lambda p: p[0] @ x - p[1]) for opts in matches]
        row = sum((p[0] for p in cuts), np.zeros(len(x)))
        rhs = sum(p[1] for p in cuts)
        if row @ x <= rhs + 1e-7:
            return x
        constraints.append((np.r_[row, 0.0], rhs))
        counts["cuts"] += 1


def _candidate(board, dp, old, si, z, series, profile, geometry, counts, limit, rejected):
    for reach, depth in ((24, 0), (24, 2), (8, 0), (8, 2)):
        if counts["pivots"] >= limit:
            break
        model = layer_fit._model(board, dp, *geometry, reach, True, local=True)
        if not model:
            continue
        legs = [_walk(board, old["path"][key], model, depth) for key in ("p", "n")]
        if not all(legs):
            return
        rows = [a - b for a, b in zip(*legs, strict=True)]
        _coverage(board, dp, model, reach)
        matches = _overlaps(dp, model)
        x = _solve(model, old["path"], profile, rows, matches, counts, limit)
        if x is None:
            continue
        for scale in (1.0, 0.75, 0.5):
            trial = layer_fit._build(board, model, x, scale)
            counts["candidates"] += 1
            try:
                new, last = layer_fit._validate(board, trial, dp, old, si, z, series, geometry[1], local=True)
                after = transition_profile(trial, new["path"], z)
                if not improved(profile, after):
                    raise ValueError("Local skew regression")
                savings = [old["path"][k]["mm"] - new["path"][k]["mm"] for k in ("p", "n")]
                if min(savings) < -1e-7 or abs(savings[0] - savings[1]) > 1e-7:
                    raise ValueError("Unequal shortening")
            except ValueError as exc:
                rejected[str(exc)] += 1
                continue
            group = dict(
                pair=dp["name"],
                before=old,
                after=new,
                old_profile=profile,
                new_profile=after,
                reach_mil=reach,
                scale=scale,
                pinned=depth,
            )
            return trial, last, group


def improved(before, after):
    return after["peak_mm"] <= before["peak_mm"] - 0.005 and all(
        b[k] <= a[k] + 1e-7
        for a, b in zip(before["steps"], after["steps"], strict=True)
        for k in ("forward_mm", "reverse_mm")
    )


def optimize(board, report, z, series, locked, budget):
    """Rebalance accumulated skew without changing topology or plane ownership."""
    from .route_pairs import _open

    if (
        budget < 512
        or report.get("prefix_fit")
        or not report.get("ground_targets")
        or not all(board.source.get(k) for k in ("hole_gap_mil", "editor_gaps"))
    ):
        return
    fixed = protected(board) | set(locked)
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    ranked = []
    for dp in board.diff_pairs:
        name = dp["name"]
        if name not in rows or name not in report["targets"] or fixed.intersection(pair_nets(dp)):
            continue
        path = rows[name]["after"].get("path")
        if not path or not path["symmetric"] or len(path["via_separations_mil"]) < 2:
            continue
        if any(t["kind"] != "via" for t in path["p"]["transitions"]):
            continue
        profile = transition_profile(board, path, z)
        if profile["peak_mm"] >= 0.05:
            ranked.append((dp, profile))
    if not ranked:
        return
    current = board
    si = run_si(board)
    if any(r["missing"] for r in si["return_paths"]):
        return
    counts, rejected = Counter(), Counter()
    groups = []
    limit = min(8192, budget)
    for dp, profile in sorted(ranked, key=lambda t: -t[1]["peak_mm"]):
        if len(groups) >= 6 or counts["pivots"] >= limit:
            break
        row = rows[dp["name"]]
        old = row["after"]
        geometry = layer_fit._geometry(current, dp, old, si, local=True)
        if not geometry:
            continue
        result = _candidate(current, dp, old, si, z, series, profile, geometry, counts, limit, rejected)
        if result:
            current, si, group = result
            row["after"] = group["after"]
            groups.append(group)
    if not groups:
        return
    if _open(current)[0]:
        raise ValueError("Open after accumulated skew optimisation")
    plan = record(board, current, groups, counts, rejected)
    return current, dict(
        report,
        prefix_fit=plan,
        pairs=list(rows.values()),
        channels=channels(current, series, z),
        drill_check=safe_drills(current, current.vias),
        return_paths=si["return_paths"],
        metrics=si["metrics"],
        issues=si["issues"],
    )


def record(board, current, groups, counts, rejected):
    """Identify topology-preserving edits relative to an exact copper snapshot."""
    raw, final = tracks(board), tracks(current)

    def changes(k):
        return [
            dict(index=i, before=a, after=b)
            for i, (a, b) in enumerate(zip(raw[k], final[k], strict=True))
            if a != b
        ]

    digest = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    ).hexdigest()
    return dict(
        groups=groups,
        checks=dict(counts),
        rejected=dict(rejected),
        before_sha256=digest,
        lines=changes("lines"),
        vias=changes("vias"),
    )
