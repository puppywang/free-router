"""Bounded differential via re-routing with simultaneous return reassignment."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter

from . import fit_stitch, ground_review
from . import transition_arms as arms
from . import transition_ground as refs
from .branch_route import safe_drills
from .bundle_job import tracks
from .control_maze import protected
from .layer_fit import _geometry
from .pair_path import channels, transition_profile
from .refine import _chain, pair_nets, quality, reasons
from .return_balance import _xy
from .return_slide import _valid_returns
from .si import run_si


def _mapping(board, trial, holes):
    return {(board.vias[i].net, _xy(board.vias[i])): (trial.vias[i].net, _xy(trial.vias[i])) for i in holes}


def _screen(board, trial, dp, old, z, holes, previous):
    from .route_pairs import _check_copper

    names = set(pair_nets(dp))
    _check_copper(trial, names)
    for net in names:
        _chain(trial, net, [s for s in trial.segs if s.net == net], [v for v in trial.vias if v.net == net])
    new = quality(trial, dp, z)
    if reasons(old, new, 0) or new["layer_mismatch_mm"] >= old["layer_mismatch_mm"] or new["uncoupled_mid_mm"]:
        raise ValueError("Differential geometry regression")
    moved = _mapping(board, trial, holes)
    for key in ("p", "n"):
        a, b = old["path"][key], new["path"][key]

        def signature(leg, mapping):
            return [
                (
                    t["kind"],
                    t["layers"],
                    t["mm"],
                    mapping.get((leg["net"], tuple(t["xy"])), (leg["net"], tuple(t["xy"]))),
                )
                for t in leg["transitions"]
            ]

        if signature(a, moved) != signature(b, {}) or abs(a["mm"] - b["mm"]) > 1e-7:
            raise ValueError("Path length or transition order changed")
    profile = transition_profile(trial, new["path"], z)
    if profile["peak_mm"] > previous["peak_mm"] + 1e-7:
        raise ValueError("Accumulated skew regression")
    travel = sum(math.dist(_xy(board.vias[i]), _xy(trial.vias[i])) for i in holes)
    rank = (
        new["layer_mismatch_mm"],
        round(profile["peak_mm"], 6),
        max(new["path"]["via_separations_mil"]),
        travel,
    )
    return rank, new, profile


def _validate(board, trial, dp, si, holes, free, choices, series, z):
    from .route_pairs import _check_si, _open

    safe_drills(trial, trial.vias)
    fit_stitch.validate(trial, {i: choices[i][2] for i in free}, si)
    previous = {c["name"]: c["skew_mm"] for c in channels(board, series, z)}
    if any(not c["accepted"] or c["skew_mm"] > previous[c["name"]] + 1e-7 for c in channels(trial, series, z)):
        raise ValueError("Series regression")
    last = run_si(trial)
    _check_si(si, last, set(pair_nets(dp)))
    moves = _mapping(board, trial, holes)
    if not _valid_returns(si, last, moves):
        raise ValueError("Changed return or reference")
    # Nearest distances in SI are rounded to tenths of a mil.
    for g in {trial.vias[i].net for i in free} | {
        r["plane_nets"][0] for r in si["return_paths"] if (r["net"], tuple(r["at"])) in moves
    }:
        before = refs.demands(board, si, g)
        after = refs.demands(trial, last, g)
        if any(after.get(moves.get(k, k), math.inf) > value + 1e-7 for k, value in before.items()):
            raise ValueError("Exact return distance increased")
    if _open(trial)[0]:
        raise ValueError("Disconnected transfer")
    if free:
        ground_review.review(trial, {trial.vias[i].net for i in free})
    return last


def _pick(board, dp, old, si, choices, series, z, counts, rejected, limit):
    previous = transition_profile(board, old["path"], z)
    ranked = []
    for trial, lines, holes, mode in arms.proposals(board, dp, old):
        if counts["geometry"] >= min(192, limit // 16):
            break
        counts["geometry"] += 1
        try:
            rank, new, profile = _screen(board, trial, dp, old, z, holes, previous)
        except ValueError as exc:
            rejected[str(exc)] += 1
            continue
        ranked.append((rank, trial, lines, holes, mode, new, profile))
    for _, trial, lines, holes, mode, new, profile in sorted(ranked, key=lambda v: v[0]):
        edits = lines + list(range(len(board.segs), len(trial.segs)))
        counts["allocations"] += 1
        for candidate, free in refs.assign(board, trial, edits, holes, si, choices, counts, limit):
            if counts["validated"] >= 8:
                return
            counts["validated"] += 1
            try:
                last = _validate(board, candidate, dp, si, holes, free, choices, series, z)
            except ValueError as exc:
                rejected[str(exc)] += 1
                continue
            group = dict(
                pair=dp["name"],
                mode=mode,
                before=old,
                after=new,
                old_profile=previous,
                new_profile=profile,
                signal_indices=holes,
                stitches=[],
            )
            return candidate, last, group, free


def optimize(board, report, z, series, locked, budget):
    """The caller owns a fresh empty-board rebuild. Never edit an incumbent from disk in place."""
    if (
        budget < 512
        or report.get("transition_fit")
        or not report.get("ground_targets")
        or not all(board.source.get(k) for k in ("hole_gap_mil", "editor_gaps"))
    ):
        return
    fixed = protected(board) | set(locked)
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    candidates = [
        d
        for d in board.diff_pairs
        if d["name"] in report["targets"]
        and d["name"] in rows
        and not fixed.intersection(pair_nets(d))
        and "path" in rows[d["name"]]["after"]
        and rows[d["name"]]["after"]["layer_mismatch_mm"] >= 0.05
    ]
    if not candidates:
        return
    current = board
    si = run_si(board)
    if any(p["missing"] for p in si["return_paths"]):
        return
    choices = refs.available(board, report, fixed)
    groups = []
    counts, rejected = Counter(), Counter()
    for dp in sorted(candidates, key=lambda d: -rows[d["name"]]["after"]["layer_mismatch_mm"]):
        if len(groups) >= 4:
            break
        row = rows[dp["name"]]
        old = row["after"]
        if not _geometry(current, dp, old, si):
            continue
        result = _pick(current, dp, old, si, choices, series, z, counts, rejected, min(32768, budget))
        if not result:
            continue
        current, si, group, free = result
        for i in free:
            owner, j, _ = choices.pop(i)
            site = list(_xy(current.vias[i]))
            if owner is not None:
                moves = list(rows[owner]["moves"])
                moves[j] = dict(moves[j], after=site)
                rows[owner]["moves"] = moves
            group["stitches"].append(dict(index=i, owner=owner, move_index=j))
        groups.append(group)
        row["after"] = group["after"]
    if not groups:
        return
    raw, final = tracks(board), tracks(current)

    def changes(k):
        return [dict(index=i, before=v, after=final[k][i]) for i, v in enumerate(raw[k]) if v != final[k][i]]

    digest = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    ).hexdigest()
    proof = dict(
        before_sha256=digest,
        groups=groups,
        checks=dict(counts),
        rejected=dict(rejected),
        lines=changes("lines"),
        vias=changes("vias"),
        added=final["lines"][len(raw["lines"]) :],
    )
    return current, dict(
        report,
        transition_fit=proof,
        pairs=list(rows.values()),
        channels=channels(current, series, z),
        drill_check=safe_drills(current, current.vias),
        return_paths=si["return_paths"],
        metrics=si["metrics"],
        issues=si["issues"],
    )
