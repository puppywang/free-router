"""Recover per-pair return distance lost in a better complete routing alternative."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace

import numpy as np

from . import fit_stitch, layer_fit, prefix_fit, reference_fit
from .branch_route import safe_drills
from .control_maze import protected
from .model import is_gnd
from .pair_path import channels
from .refine import pair_nets
from .return_balance import _xy
from .si import run_si


def _peaks(board, si):
    """Measure actual centre distances, including plated pins, without SI display rounding."""
    owner = {n: d["name"] for d in board.diff_pairs for n in pair_nets(d)}
    sites = {}
    for obj in [*board.vias, *(p for p in board.pads if p.through)]:
        if is_gnd(obj.net):
            sites.setdefault(obj.net, []).append(_xy(obj))
    peaks = {}
    for row in si["return_paths"]:
        name = owner.get(row["net"])
        if name is None or row["need"] != "via" or len(row["plane_nets"]) != 1:
            continue
        ground = row["plane_nets"][0]
        if ground in sites:
            dist = min(math.dist(row["at"], p) for p in sites[ground])
            peaks[name] = max(peaks.get(name, 0.0), dist)
    return peaks


def _bound(model, grounds, peak, target):
    # One common shrinking radius for all transitions. Individual disks in
    # layer_fit still prohibit sacrificing a shorter return to improve the worst.
    cost, _, limits, free, _, _ = model
    zero = np.zeros((2, len(cost)))
    ground_moves = {pt: delta for (net, pt), delta in free.items() if is_gnd(net)}
    for key, point in grounds.items():
        relative = free.get(key, zero) - ground_moves.get(point, zero)
        for line, rhs in layer_fit._disk(relative, np.subtract(key[1], point), peak, sides=32):
            line[-1] = (peak - target) * math.cos(math.pi / 32)
            limits.append((line, rhs))


def _candidate(board, dp, rows, si, z, series, geo, optional, peak, target, counts, rejected, limit):
    name = dp["name"]
    for sites in [optional, {}] if optional else [{}]:
        if counts["pivots"] + 32 > limit:
            break
        reach = 24
        part = reference_fit._piece(board, dp, rows[name]["after"], geo, set(), reach, z, 0, sites, True)
        if not part:
            continue
        combined = reference_fit._combine(board, [part], reach, 0)
        if not combined:
            continue
        _bound(combined[0], geo[1], peak, target)
        x = reference_fit._solve(combined, counts, limit, minimum=0.25 / (peak - target))
        if x is None:
            continue
        trial = layer_fit._build(board, combined[0], x, 1.0)
        try:
            fit_stitch.validate(board, {i: sites[i] for i in sites if board.vias[i] != trial.vias[i]}, si)
            groups, _, last = reference_fit._accept(
                board, trial, [dp], rows, [geo], si, z, series, reach, 0, {}, set(), {name: sites}
            )
            after = _peaks(trial, last)[name]
            if after > peak - 0.25 + 1e-7:
                raise ValueError("Insufficient return improvement")
        except ValueError as exc:
            rejected[str(exc)] += 1
            continue
        group = groups[0]
        group.update(strict_mil=target, before_mil=peak, after_mil=after, stitches=[])
        return trial, last, group, [i for i in sites if board.vias[i] != trial.vias[i]]


def optimize(board, report, strict, previous, z, series, locked, budget):
    """Only adjust deteriorated pairs on an already feasible, same-placement alternative."""
    if (
        budget < 512
        or report.get("return_guard")
        or not report.get("ground_targets")
        or board.comps != strict.comps
        or not all(board.source.get(k) for k in ("pair_reference_gap", "hole_gap_mil", "editor_gaps"))
    ):
        return
    fixed = protected(board) | set(locked)
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    targets = _peaks(strict, previous)
    peaks = _peaks(board, report)
    ranked = [
        (peaks[name] - targets[name], name, dp)
        for dp in board.diff_pairs
        if (name := dp["name"]) in rows
        and name in report["targets"]
        and name in targets
        and name in peaks
        and peaks[name] - targets[name] >= 0.25
        and "path" in rows[name]["after"]
        and not fixed.intersection(pair_nets(dp))
    ]
    if not ranked:
        return
    limit = min(4096, budget)
    counts, rejected = Counter(), Counter()
    current = replace(board, source=dict(board.source, octagonal_reference=True))
    si = run_si(current)
    choices = fit_stitch.available(current, report, fixed)
    used, groups = set(), []
    for _, name, dp in sorted(ranked, key=lambda item: (-item[0], item[1])):
        if counts["pivots"] + 32 > limit or len(groups) >= 6:
            break
        peak = _peaks(current, si)[name]
        if peak - targets[name] < 0.25 or abs(peak - peaks[name]) > 1e-7:
            continue
        path = rows[name]["after"]["path"]
        if any(
            t["kind"] != "via" and (i != len(path[k]["transitions"]) - 1 or t["kind"] != "pin")
            for k in ("p", "n")
            for i, t in enumerate(path[k]["transitions"])
        ):
            continue
        geo = layer_fit._geometry(current, dp, rows[name]["after"], si, local=True)
        if not geo:
            continue
        sites = fit_stitch.select(current, choices, si, geo[1], used)
        result = _candidate(
            current, dp, rows, si, z, series, geo, sites, peak, targets[name], counts, rejected, limit
        )
        if not result:
            continue
        current, si, group, moved = result
        for i in moved:
            owner, j, _ = choices[i]
            moves = list(rows[owner]["moves"])
            moves[j] = dict(moves[j], after=list(_xy(current.vias[i])))
            rows[owner]["moves"] = moves
            group["stitches"].append({"index": i, "owner": owner, "move_index": j})
            used.add(i)
        rows[name]["after"] = group["after"]
        groups.append(group)
    if not groups:
        return
    final = _peaks(current, si)
    for group in groups:
        group["after_mil"] = final[group["pair"]]
    return current, dict(
        report,
        return_guard=prefix_fit.record(board, current, groups, counts, rejected),
        pairs=list(rows.values()),
        channels=channels(current, series, z),
        drill_check=safe_drills(current, current.vias),
        return_paths=si["return_paths"],
        metrics=si["metrics"],
        issues=si["issues"],
    )
