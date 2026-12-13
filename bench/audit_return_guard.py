"""Reconstruct the feasible alternative and independently measure its return edits."""

import math

from free_router.branch_route import safe_drills
from free_router.control_maze import protected
from free_router.model import is_gnd
from free_router.pair_path import channels
from free_router.route_pairs import _check_copper, _check_si
from free_router.route_returns import _covered
from free_router.si import PlaneMap, run_si
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole, inside

from .audit_layer_fit import _stitches
from .audit_pair_trial import (
    check_distances,
    read,
    reference_maps,
    require,
    restore_pair_edits,
)
from .audit_prefix_fit import _group


def _verify_peaks(group, names, readings, strict, baseline):
    measured = [r for r in readings if r["net"] in names]
    prior = []
    for row in baseline:
        if row["net"] not in names or row["need"] != "via" or len(row["plane_nets"]) != 1:
            continue
        net = row["plane_nets"][0]
        if not is_gnd(net):
            continue
        sites = [(v.x, v.y) for v in strict.vias if v.net == net]
        sites.extend((p.x, p.y) for p in strict.nets().get(net, ()) if p.through)
        require(sites, "Missing strict reference sites")
        prior.append(min(math.dist(row["at"], pt) for pt in sites))
    require(prior and measured, "Missing return comparison")
    a, b = (max(r[key] for r in measured) for key in ("old_mil", "new_mil"))
    require(
        a - max(prior) >= 0.25 - 1e-7
        and a - b >= 0.25 - 1e-7
        and abs(group["strict_mil"] - max(prior)) < 1e-7
        and abs(group["before_mil"] - a) < 1e-7
        and abs(group["after_mil"] - b) < 1e-7,
        "Incorrect individual return gain",
    )


def review(board, report, si, missing, z, series, strict, *, raw=None):
    plan = report.get("return_guard")
    if not plan:
        return board, report, si, raw, None
    opts = report["options"]
    groups = plan["groups"]
    counters = plan["checks"]
    require(
        strict is not None
        and not missing.segs
        and not missing.vias
        and report.get("reference_search", {}).get("mode") == "compared"
        and opts.get("adaptive_reference")
        and opts.get("reference_fit_enabled")
        and opts.get("octagonal_reference")
        and report.get("ground_targets")
        and opts["budget"] >= 512
        and 1 <= len(groups) <= 6
        and len(groups) <= counters["solves"] <= counters["pivots"] <= min(4096, opts["budget"]),
        "Unexpected return optimisation",
    )
    if raw is None:
        raw = read(board.source["tracks"])
    prev, edited = restore_pair_edits(board, plan, raw)
    rows = {p["name"]: dict(p) for p in report["pairs"]}
    pairs = {d["name"]: d for d in board.diff_pairs if d["name"] in report["targets"]}
    blocked = protected(missing) | set(opts["locked"])
    moves = {}
    for i in edited["vias"]:
        a, b = prev.vias[i], board.vias[i]
        moves[a.net, (a.x, a.y)] = b.net, (b.x, b.y)
    first, initial, final = reference_maps(prev, si)
    readings = check_distances(prev, board, initial, final, moves, {})
    baseline = run_si(strict)["return_paths"]
    claimed, changed, lengths = {}, set(), []
    for group in groups:
        name = group["pair"]
        require(
            name in pairs
            and name in rows
            and rows[name]["after"] == group["after"]
            and (group["reach_mil"], group["scale"], group["pinned"]) == (24, 1.0, 0),
            "Stale or invalid return group",
        )
        dp = pairs[name]
        names = {dp["p"], dp["n"]}
        require(
            not names.intersection(blocked | changed)
            and any(board.segs[i].net in names for i in edited["lines"]),
            "Locked, duplicate or unmodified pair",
        )
        _verify_peaks(group, names, readings, strict, baseline)
        _stitches(board, prev, group, rows, pairs, edited["vias"], blocked, report["ground_targets"], claimed)
        lengths.append(_group(prev, board, group, dp, moves, z, False, guard=True))
        rows[name]["after"] = group["before"]
        changed.update(names)
    require(
        all(board.segs[i].net in changed for i in edited["lines"])
        and all(board.vias[i].net in changed or i in claimed for i in edited["vias"]),
        "Nonparticipating copper in return optimisation",
    )
    for i, names in claimed.items():
        a = prev.vias[i]
        owners = [r for r in readings if r["reference"] == a.net and r["before"] == (a.x, a.y)]
        require(
            owners
            and all(r["net"] in names for r in owners)
            and not any(
                r["net"] not in names
                and a.net in r["plane_nets"]
                and (r["nearest_mil"] is None or math.dist(r["at"], (a.x, a.y)) <= r["nearest_mil"] + 0.051)
                for r in first["return_paths"]
            ),
            "Shared or unrelated return via",
        )
    for state, check in ((prev, first), (board, si)):
        idx = SpacingIndex(state, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
        pm = PlaneMap(state, check["config"])
        bodies = [trace(state.segs[i]) for i in edited["lines"]] + [
            hole(state.vias[i]) for i in edited["vias"]
        ]
        require(all(inside(state, b) and not idx.blocker(b) for b in bodies), "Return fit clearance")
        for i in claimed:
            v = state.vias[i]
            require(
                _covered(pm, v.net, state.planes[v.net], (v.x, v.y), v.d / 2),
                "Missing return plane coverage",
            )
        safe_drills(state, state.vias)
        _check_copper(state, changed)
    _check_si(first, si, changed)
    chains = {c["name"]: c["skew_mm"] for c in channels(prev, series, z)}
    require(
        all(c["accepted"] and c["skew_mm"] <= chains[c["name"]] + 1e-7 for c in channels(board, series, z)),
        "Channel regression after return fit",
    )
    return (
        prev,
        dict(report, pairs=list(rows.values())),
        first,
        raw,
        dict(plan, readings=readings, lengths=lengths),
    )
