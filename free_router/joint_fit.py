"""Fit both differential pairs using a common return via in a single program."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from itertools import combinations

import numpy as np

from . import (
    fit_stitch,
    launch_fit,
    layer_fit,
    parallel_fit,
    reference_fit,
    shared_stitch,
    transition_balance,
    transition_check,
)
from .control_maze import protected
from .link_job import require
from .pair_path import transition_profile, validate_z
from .refine import pair_nets, quality
from .return_balance import _xy
from .si import run_si


def neighbors(board, si, locked):
    """Link distinct pairs by actual common nearest ground, including distance ties."""
    defs = {d["name"]: d for d in board.diff_pairs}
    owners = {n: name for name, d in defs.items() for n in pair_nets(d)}
    require(len(defs) == len(board.diff_pairs) and len(owners) == 2 * len(defs), "Ambiguous pair")
    nets = board.nets()
    eligible = {
        name
        for name, d in defs.items()
        if not locked.intersection(pair_nets(d)) and all(len(nets[n]) == 2 for n in pair_nets(d))
    }
    users = defaultdict(set)
    for (net, _), _, _, ids in shared_stitch._owners(board, si):
        if owners.get(net) in eligible:
            for i in ids:
                users[i].add(owners[net])
    result = defaultdict(list)
    for i in sorted(users):
        for pair in combinations(sorted(users[i]), 2):
            result[pair].append(i)
    return dict(result)


def _part(board, row, other, reach, sites, external, sides):
    d, old, _, geom = row
    problem = transition_balance._prepare(
        board,
        d,
        old,
        sites,
        geom,
        reach,
        masked_caps=True,
        variable_pitch=True,
        joint=pair_nets(other),
        disk_sides=sides,
    )
    require(problem is not None, "No transition model")
    model, rows, spans = problem
    launch_fit.constrain(board, d, model)
    shared_stitch.constrain(board, model, external)
    # All stitches take part in both local clearance systems. Omit the
    # duplicate holes from the cross-pair pass, then equate their motion.
    signals = {i: v for i, v in model[5].items() if i not in sites}
    return (*model[:5], signals), spans, rows, transition_balance.gradients(d, model)


def _model(board, pairs, sites, external, reach, sides):
    parts = [
        _part(board, row, pairs[1 - i][0], reach, sites, external, sides) for i, row in enumerate(pairs)
    ]
    merged = reference_fit._combine(board, [(m, spans) for m, spans, *_ in parts], reach, 0.0)
    require(merged is not None, "Joint model exceeds local limits")
    model, spans = merged
    gain, equal, limits, free, _, vias = model
    vias.update({i: board.vias[i] for i in sites})
    # The spare scalar in the combined LP bounds the first pair's gain.
    # A zero scalar still protects BOTH directions at every transition.
    limits.append((-gain, 0.0))
    coupling, returns = np.zeros_like(gain), np.zeros_like(gain)
    start = 0
    for i, ((d, old, profile, geometry), (part, _, rows, gradients)) in enumerate(
        zip(pairs, parts, strict=True)
    ):

        def embed(x, start=start):
            v = np.zeros((*x.shape[:-1], len(gain)))
            v[..., start : start + x.shape[-1]] = x
            return v

        if i == 0:
            for j in sites:
                key = (board.vias[j].net, _xy(board.vias[j]))
                equal.extend(embed(part[3][key]) - free[key])
        path = old["path"]
        total = (path["p"]["mm"] - path["n"]["mm"]) / 0.0254
        for step, row in zip(profile["steps"], rows, strict=True):
            prefix = (step["p_mm"] - step["n_mm"]) / 0.0254
            for offset in (prefix, prefix - total):
                for sign in (-1, 1):
                    delta = embed(row * sign)
                    if i == 0:
                        delta[-1] = 1.0
                    limits.append((delta, max(0.0, abs(offset) - sign * offset)))
        for grad in gradients:
            projected = embed(grad)
            limits.append((-projected, 0.0))
            coupling += projected
        for key, ground in geometry[1].items():
            via = next(v for v in board.vias if _xy(v) == ground)
            change = free.get(key, 0.0) - free.get((via.net, ground), 0.0)
            if isinstance(change, np.ndarray):
                returns += np.subtract(ground, key[1]) @ change / math.dist(ground, key[1])
        start += len(part[0])
    return model, spans, returns, coupling


def _plane_failures(before, candidate, si, sites):
    moved = {i: fills for i, fills in sites.items() if before.vias[i] != candidate.vias[i]}
    return {i for i, _ in fit_stitch.failures(candidate, moved, si)}


def _progress(a, b):
    return len(a["steps"]) == len(b["steps"]) and all(
        y[k] <= x[k] + 1e-7
        for x, y in zip(a["steps"], b["steps"], strict=True)
        for k in ("forward_mm", "reverse_mm")
    )


def _gains(a, b, pairs, si, latest):
    """Distances are remeasured on copper. A closer alternative owner also counts."""
    moved = {(v.net, _xy(v)): (w.net, _xy(w)) for v, w in zip(a.vias, b.vias, strict=True) if v != w}
    now = {key: dist for key, _, dist, _ in shared_stitch._owners(b, latest)}
    names = {n: d["name"] for d in pairs for n in pair_nets(d)}
    result = {name: 0.0 for name in names.values()}
    for key, _, old, _ in shared_stitch._owners(a, si):
        if key[0] in names:
            result[names[key[0]]] += old - now[moved.get(key, key)]
    return result


def _candidate(board, trial, pairs, sites, si, z, series, locked):
    moves = {
        (v.net, _xy(v)): (w.net, _xy(w)) for v, w in zip(board.vias, trial.vias, strict=True) if v != w
    }
    groups = []
    unclaimed = {i for i in sites if trial.vias[i] != board.vias[i]}
    for d, old, profile, geom in pairs:
        scope = pair_nets(d)
        ids = [i for i, s in enumerate(board.segs) if s.net in scope and s != trial.segs[i]]
        require(ids, "Stationary partner")
        before, after = (parallel_fit.measure(t, d) for t in (board, trial))
        require(transition_balance._nondecreasing(before, after), "Coverage")
        launch_fit.check(board, trial, d)
        new, last = layer_fit._validate(
            board,
            trial,
            d,
            old,
            si,
            z,
            series,
            geom[1],
            sites,
            local=True,
            joint_moves=moves,
            masked_caps=True,
        )
        updated = transition_profile(trial, new["path"], z)
        require(_progress(profile, updated), "Transition regression")
        require(all(abs(new["path"][k]["mm"] - old["path"][k]["mm"]) < 1e-7 for k in ("p", "n")), "Length")
        claimed = sorted(i for i in unclaimed if _xy(board.vias[i]) in geom[1].values())
        unclaimed.difference_update(claimed)
        groups.append(
            {
                "pair": d["name"],
                "before": profile,
                "after": updated,
                "segments": ids,
                "old_coverage": before,
                "coverage": after,
                "signal_vias": [
                    i for i, v in enumerate(board.vias) if v.net in scope and trial.vias[i] != v
                ],
                "stitches": claimed,
                "masked_caps": True,
            }
        )
    require(not unclaimed and parallel_fit._si_ok(si, last), "Unrelated stitch or SI change")
    evidence = shared_stitch.evidence(board, trial, si, last, locked)
    gains = _gains(board, trial, [d for d, *_ in pairs], si, last)
    parallel = sum(
        min(g["coverage"][k]["parallel_mm"] - g["old_coverage"][k]["parallel_mm"] for k in ("p", "n"))
        for g in groups
    )
    peak = max(g["after"]["peak_mm"] for g in groups)
    require(sum(gains.values()) > 0.05 and parallel > 0.005, "No measured joint gain")
    rank = (round(sum(gains.values()) * 0.0254 + round(parallel, 6), 6), -round(peak, 6))
    return rank, groups, evidence, gains


def _directions(board, built, common, sites, counts, budget):
    model, spans, returns, coupling = built
    gain, equal, limits, free, *_ = model
    fixed = set()
    variants = [set(), sites.keys() - set(common)]
    for attempt in range(3):
        if attempt == 1 and not fixed:
            continue
        pins = variants[0] if attempt == 0 else fixed if attempt == 1 else variants[1]
        eq = list(equal)
        for j in sorted(pins):
            eq.extend(free[board.vias[j].net, _xy(board.vias[j])])
        for skew, proximity in ((25.0, 0.2), (1.0, 1.0), (0.01, 100.0)):
            if counts["pivots"] + 32 > budget:
                return
            objective = skew * gain + returns + proximity * coupling
            lp = (objective, eq, list(limits), *model[3:])
            x = reference_fit._solve((lp, spans), counts, budget, minimum=0.0)
            if x is not None:
                failed = yield x, sorted(pins)
                if attempt == 0:
                    fixed.update(failed)


def optimize(board, z, series=(), *, locked=(), reach=4.0, budget=16000):
    """Retry on smaller neighborhoods only when the coarser directions failed."""
    attempts = []
    remaining = budget
    for radius in (reach, reach / 4, reach / 16):
        trial, plan = _attempt(board, z, series, locked, radius, remaining)
        used = plan["stats"].get("pivots", 0)
        attempts.append({"reach_mil": radius, "stats": plan["stats"], "rejected": plan["rejected"]})
        remaining -= used
        if plan["groups"] or not used or remaining < 32:
            break
    if len(attempts) > 1:
        plan["attempts"] = attempts
        plan["budget"] = budget
    return trial, plan


def _attempt(board, z, series, locked, reach, budget):
    validate_z(board, z)
    require(
        math.isfinite(reach) and 0 < reach <= 24 and type(budget) is int and budget >= 0,
        "Invalid joint bounds",
    )
    locked = protected(board) | set(locked)
    si = run_si(board)
    require(not si["issues"] and not any(r["missing"] for r in si["return_paths"]), "SI input failure")
    links = neighbors(board, si, locked)
    choices = transition_balance.available(board, locked)
    definitions = {d["name"]: d for d in board.diff_pairs}
    counts, rejected = Counter(), Counter()
    best = None
    for names, common in sorted(links.items()):
        if counts["pivots"] + 32 > budget:
            break
        pairs = []
        for name in names:
            d = definitions[name]
            old = quality(board, d, z)
            geom = layer_fit._geometry(board, d, old, si, local=True)
            if geom:
                pairs.append((d, old, transition_profile(board, old["path"], z), geom))
        if len(pairs) != 2:
            continue
        pairs.sort(key=lambda row: -row[2]["peak_mm"])
        grounds = {k: pt for *_, geom in pairs for k, pt in geom[1].items()}
        alone = fit_stitch.select(board, choices, si, grounds, set())
        external = shared_stitch.shared(board, si, choices, grounds, set(), locked)
        sites = {**alone, **{i: v[0] for i, v in external.items()}}
        if not set(common).intersection(sites):
            continue
        counts["models"] += 1
        try:
            built = _model(board, pairs, sites, external, reach, 32)
        except ValueError as exc:
            rejected[str(exc)] += 1
            continue
        seen = set()
        directions = _directions(board, built, common, sites, counts, budget)
        failed = None
        while True:
            try:
                x, pins = directions.send(failed)
            except StopIteration:
                break
            failed = set()
            for scale in (1.0, 0.6, 0.25):
                key = (x[:-1] * scale).round(6).tobytes()
                if key in seen:
                    continue
                seen.add(key)
                trial = layer_fit._build(board, built[0], x, scale)
                counts["checked"] += 1
                bad = _plane_failures(board, trial, si, sites)
                if bad:
                    failed.update(bad)
                    counts["plane_rejects"] += 1
                    continue
                try:
                    score, groups, evidence, gains = _candidate(
                        board, trial, pairs, sites, si, z, series, locked
                    )
                    require(any(board.vias[i] != trial.vias[i] for i in common), "Stationary shared stitch")
                except ValueError as exc:
                    rejected[str(exc)] += 1
                    continue
                if best is None or score > best[0]:
                    best = (
                        score,
                        trial,
                        {
                            "groups": groups,
                            "owners": evidence,
                            "return_gain_mil": gains,
                            "common": common,
                            "pinned": pins,
                            "scale": scale,
                        },
                    )
                break
    plan = {
        "groups": [],
        "locked": sorted(locked),
        "reach_mil": reach,
        "budget": budget,
        "move_stitches": True,
        "shared_returns": True,
        "protect_launches": True,
        "stats": dict(counts),
        "rejected": dict(rejected),
    }
    if best:
        plan.update(best[2])
        return best[1], plan
    return board, plan


def review(before, after, plan, z, series):
    require(
        plan.get("protect_launches") and plan.get("shared_returns") and 0 < plan["reach_mil"] <= 24,
        "Missing joint protections",
    )
    si = run_si(before)
    names = tuple(sorted(g["pair"] for g in plan["groups"]))
    links = neighbors(before, si, protected(before) | set(plan["locked"]))
    require(names in links and links[names] == plan["common"], "Wrong shared site")
    require(len(before.vias) == len(after.vias), "Changed hole count")
    require(any(before.vias[i] != after.vias[i] for i in plan["common"]), "Stationary shared stitch")
    by_name = {d["name"]: d for d in before.diff_pairs}
    owner_ids = defaultdict(set)
    for (net, _), _, _, ids in shared_stitch._owners(before, si):
        owner_ids[net].update(ids)
    for group in plan["groups"]:
        scope = pair_nets(by_name[group["pair"]])
        eligible = set.union(*(owner_ids[n] for n in scope))
        require(set(group["stitches"]) <= eligible, "Unrelated return via")
    require(
        all(
            type(i) is int and 0 <= i < len(before.vias) and before.vias[i] == after.vias[i]
            for i in plan["pinned"]
        ),
        "Pinned via moved",
    )
    result = transition_check.review(before, after, plan, z, series, coordinated=True)
    gains = _gains(before, after, [d for d in before.diff_pairs if d["name"] in names], si, run_si(after))
    require(
        gains == plan["return_gain_mil"]
        and sum(gains.values()) > 0.05
        and result["parallel_gain_mm"] > 0.005,
        "Unverified return or coupling gain",
    )
    result["return_gain_mil"] = gains
    return result
