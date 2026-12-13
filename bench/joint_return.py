"""Rebuild and independently verify a joint return repair after a layout refinement."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from hashlib import sha256
from pathlib import Path

from free_router import (
    explicit_graph,
    fit_stitch,
    ground_review,
    joint_return,
    pair_job,
    stitch_push,
)
from free_router.branch_route import safe_drills
from free_router.branch_route import validate as check_branch
from free_router.bundle_job import tracks
from free_router.control_maze import protected
from free_router.copper import CopperGraph, connectivity_report
from free_router.freeze import checked_reports
from free_router.layout_relief import source_text
from free_router.model import is_gnd
from free_router.pair_path import channels, transition_profile
from free_router.refine import pair_nets, quality
from free_router.return_corner import _direction
from free_router.route_pairs import _check_copper, _reference_conflict
from free_router.route_returns import _fills
from free_router.si import run_si
from free_router.spacing import SpacingIndex, trace
from free_router.via_contacts import audit
from free_router.via_relief import hole, inside

from .audit_layer_fit import _projection
from .audit_pair_trial import (
    check_distances,
    check_nets,
    digest,
    read,
    reference_maps,
    require,
    verify_files,
)
from .bypass_view import inspect as inspect_parent
from .refine_return_windows import load
from .trial_view import geometry, render


def _pitch(b, d):
    positive, negative = ([s for s in b.segs if s.net == n] for n in pair_nets(d))
    pitch = d["width_mil"] + d["gap_mil"]
    return (
        sum(
            span[1]
            for s in positive
            for t in negative
            if s.layer == t.layer and (span := _projection(s, t)) and abs(span[0] - pitch) <= 0.5
        )
        * 0.0254
    )


def _pair(before, after, dp, z, baseline, growth):
    u, v = quality(before, dp, z), quality(after, dp, z)
    prev, cur = u["path"], v["path"]
    require(
        prev["symmetric"]
        and cur["symmetric"]
        and not v["unpaired_vias"]
        and cur["skew_mm"] <= min(prev["skew_mm"], v["max_skew_mm"]) + 1e-7
        and all(v[k] <= u[k] for k in ("layer_mismatch_mm", "uncoupled_mid_mm")),
        "Pair quality regression",
    )
    deltas = []
    for k, original in zip(("p", "n"), baseline["original_mm"], strict=True):
        old, new = prev[k], cur[k]
        require(
            all(old[f] == new[f] for f in ("transitions", "terminals", "endpoints", "net"))
            and new["mm"] <= min(old["mm"] * 1.005, original * (1 + growth)) + 1e-7,
            "Changed transition or path growth",
        )
        deltas.append(new["mm"] - old["mm"])
    require(abs(deltas[0] - deltas[1]) <= 1e-7, "Unequal path changes")
    a, b = (transition_profile(board, path, z) for board, path in ((before, prev), (after, cur)))
    require(
        all(
            y[key] <= x[key] + 1e-7
            for x, y in zip(a["steps"], b["steps"], strict=True)
            for key in ("forward_mm", "reverse_mm")
        ),
        "Transition phase regression",
    )
    pitch = [_pitch(t, dp) for t in (before, after)]
    require(pitch[1] >= pitch[0] - 1e-7, "Lost parallel length")
    return v, {"delta_mm": deltas, "projected_mm": pitch, "prefix_mm": [a["peak_mm"], b["peak_mm"]]}


def verify(before, after, plan, log, review, z):
    groups = {d["name"]: d for d in after.diff_pairs}
    selected = {plan[k] for k in ("pair", "flank", "crossing")}
    require(len(selected) == 3 and selected <= review["pairs"].keys(), "Unexpected edit scope")
    names = {n for k in selected for n in pair_nets(groups[k])}
    blocked = set(log["options"]["locked"]) | protected(before)
    require(len(after.vias) == len(before.vias) + 1, "Via count")
    via = after.vias[-1]
    moved = {i for i, v in enumerate(before.vias) if v != after.vias[i]}
    require(
        moved <= stitch_push.owners(before, log, via.net, selected)
        and len(moved) == len(plan.get("moves", ())) <= 3
        and moved == {m["index"] for m in plan.get("moves", ())},
        "Unreported or unowned via change",
    )
    for m in plan.get("moves", ()):
        i = m["index"]
        a, b = before.vias[i], after.vias[i]
        require(
            a.net == b.net == via.net
            and a.d == b.d
            and a.drill == b.drill
            and m["before"] == [a.x, a.y]
            and m["after"] == [b.x, b.y]
            and math.dist(m["before"], m["after"]) <= a.d / 2 + 1e-7,
            "Unverified ground move",
        )
    require(
        is_gnd(via.net)
        and via.net in log["ground_targets"]
        and not (names | {via.net}) & blocked
        and [via.d, via.drill] == log["options"]["via_size"]
        and [via.x, via.y] == plan["site"],
        "Invalid new stitch",
    )
    require(
        [s for s in before.segs if s.net not in names] == [s for s in after.segs if s.net not in names],
        "Unreported copper changes",
    )
    sizes = {d[k]: d["width_mil"] for d in after.diff_pairs for k in ("p", "n")}
    changed = [s for s in after.segs if s.net in names]
    require(
        all(s.w == sizes[s.net] and s.arc < 0 and s.scale == 1 and s.length > 1e-6 for s in changed),
        "Changed trace profile",
    )
    index = SpacingIndex(after, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    bodies = [hole(via), *(hole(after.vias[k]) for k in moved), *(trace(s) for s in changed)]
    require(all(inside(after, o) and not index.blocker(o) for o in bodies), "New copper spacing")
    removed = set(plan["removed"])
    require(
        len(removed) == len(plan["removed"])
        and all(0 <= i < len(before.segs) and before.segs[i].net in names for i in removed),
        "Invalid tear-out list",
    )
    old_layers = {(s.net, s.layer) for i, s in enumerate(before.segs) if i in removed}
    fresh = Counter((s.net, s.layer, s.x1, s.y1, s.x2, s.y2) for s in changed)
    fresh.subtract(
        (s.net, s.layer, s.x1, s.y1, s.x2, s.y2)
        for i, s in enumerate(before.segs)
        if s.net in names and i not in removed
    )
    require(
        all(n >= 0 for n in fresh.values()) and {k[:2] for k, n in fresh.items() if n > 0} == old_layers,
        "Changed undeclared tracks or routing layers",
    )
    require(
        {key[0] for key, n in fresh.items() if n > 0} == names
        and all(_direction(key[2:4], key[4:]) for key, n in fresh.items() if n > 0),
        "Incomplete or off-grid pair edits",
    )
    _check_copper(after, names)
    require(not _reference_conflict(after, log["options"]["reference_gap"]), "Reference regression")
    require(not any(connectivity_report(after, CopperGraph(after)).values()), "Incomplete copper")
    explicit_graph.review(after, set(log["signal_targets"]) | set(sizes))
    check_nets(before, after, log, z)
    drills = safe_drills(after, after.vias)
    ground = ground_review.review(after, log["ground_targets"])
    previous, current = audit(before), audit(after)
    require(
        current["smd_drill_overlap"] == previous["smd_drill_overlap"] == review["smd_drill_overlap"]
        and [r for r in previous["contacts"] if r["pads"]] == [r for r in current["contacts"] if r["pads"]],
        "Changed via-in-pad exposure",
    )
    si = run_si(after)
    require(not si["issues"], "SI findings")
    fills = _fills(source_text(after), via.net, tuple(after.source["dsn_to_board_offset"]))
    fit_stitch.validate(before, {k: fills for k in moved}, si)
    fit_stitch.validate(after, {k: fills for k in moved | {len(before.vias)}}, si)
    _, initial, final = reference_maps(before, si)
    readings = check_distances(before, after, initial, final, {}, {})
    limits = {g["pair"]: g["strict_mil"] for g in log["return_guard"]["groups"]}
    require(
        limits == {g["pair"]: g["strict_mil"] for g in review["return_guard"]["groups"]},
        "Changed return limits",
    )
    peaks = {}
    for name, cap in limits.items():
        rows = [t for t in readings if t["net"] in pair_nets(groups[name])]
        require(rows and max(t["new_mil"] for t in rows) <= cap + 1e-7, "Return limit unmet on " + name)
        peaks[name] = [max(t["old_mil"] for t in rows), max(t["new_mil"] for t in rows), cap]
    key = plan["pair"]
    row = [t for t in readings if t["net"] == plan["net"] and t["at"] == tuple(plan["at"])]
    require(
        plan["net"] in pair_nets(groups[key])
        and len(row) == 1
        and row[0]["reference"] == via.net
        and row[0]["after"] == (via.x, via.y)
        and row[0]["old_mil"] > limits[key] == plan["strict_mil"]
        and abs(row[0]["old_mil"] - plan["before_mil"]) < 1e-7
        and abs(row[0]["new_mil"] - plan["distance_mil"]) < 1e-7,
        "Unverified return gain",
    )
    pairs, changes = {}, {}
    for name, baseline in review["pairs"].items():
        if name in selected:
            pairs[name], changes[name] = _pair(
                before, after, groups[name], z, baseline, log["options"]["growth"]
            )
        else:
            pairs[name] = quality(after, groups[name], z)
            require(pairs[name] == quality(before, groups[name], z), "Changed unrelated pair")
    require(set(review["pairs"]) | set(review["branches"]) == groups.keys(), "Unaudited pair")
    for name in review["branches"]:
        require(
            check_branch(before, groups[name], z) == check_branch(after, groups[name], z),
            "Changed connector branch",
        )
    series = log.get("inferred_channels", [])
    tx = channels(after, series, z)
    require(
        all(
            v["accepted"] and v["skew_mm"] <= u["skew_mm"] + 1e-7
            for u, v in zip(channels(before, series, z), tx, strict=True)
        ),
        "Channel regression",
    )
    copper = [sum(s.length for s in board.segs) * 0.0254 for board in (before, after)]
    require(copper[1] <= copper[0] + 1e-7, "Total wire growth")
    return {
        "pairs": pairs,
        "changes": changes,
        "channels": tx,
        "peaks_mil": peaks,
        "copper_mm": copper,
        "readings": readings,
        "ground": ground,
        "drills": drills,
        "returns": si["return_paths"],
        "via_count": len(after.vias),
        "smd_drill_overlap": current["smd_drill_overlap"],
    }


def _parent(folder, checked, refined, zfile):
    if refined != folder:
        return inspect_parent(folder, checked, refined, zfile)["after"]
    from .return_windows import diagnose

    log = read(folder / "report.json")
    verify_files(log["inputs"])
    require(str(zfile.resolve()) in log["inputs"], "Wrong layer stack")
    review = read(checked)
    diagnose(folder, review)
    return geometry(folder, review)


def inspect(folder, checked, refined, zfile, after):
    """Reopen both snapshots and recompute metrics before rendering any comparison."""
    base = _parent(folder, checked, refined, zfile)
    parent, report = read(refined / "report.json"), read(after / "report.json")
    log, review = read(folder / "report.json"), read(checked)
    outputs = report["outputs"]
    require(
        report["accepted"] and report["parent"] == base["sha"] == parent["outputs"]["tracks.json"],
        "Wrong joint parent",
    )
    require(
        outputs == {**parent["outputs"], "tracks.json": report["sha256"]}
        and report["sha256"] == digest(after / "tracks.json")
        and report["physical"]["manifest_sha256"] == digest(after / "physical" / "report.json"),
        "Changed archive or checker manifest",
    )
    verify_files(outputs, after)
    verify_files(outputs, after / "trial")
    modes = checked_reports(after / "physical", after / "trial")
    require(
        set(modes) == {"raw", "registered", "bodies"}
        and all(not r["violations"] and not r["unconnectedItems"] for r in modes.values()),
        "Physical findings",
    )
    gap = log["options"]["reference_gap"]
    a, b = (load(p, gap) for p in (refined, after))
    plan = report["plan"]
    values = verify(a, b, plan, log, review, read(zfile))
    require(
        all(report[k] == v for k, v in json.loads(json.dumps(values)).items()), "Stale joint measurements"
    )
    proof = {k: report[k] for k in ("pairs", "channels", "returns", "sha256")}
    proof.update(
        branches=review["branches"], freerouting={k: {"violations": {}, "unconnected": []} for k in modes}
    )
    current = geometry(after, proof)
    key = plan["pair"]
    return {
        "before": base,
        "after": current,
        "changed": [plan[k] for k in ("pair", "flank", "crossing")],
        "jointReturn": {
            "pair": key,
            "net": plan["net"],
            "site": plan["site"],
            "at": plan["at"],
            "before_sha256": base["sha"],
            "readings": report["readings"],
            "moves": plan.get("moves", []),
            "peaks": report["peaks_mil"][key],
            "changes": report["changes"],
            "saved": report["copper_mm"][0] - report["copper_mm"][1],
        },
    }


def run(folder, checked, refined, zfile, router, prep, out, *, optional=False):
    require(not out.exists(), "Use a new output folder")
    _parent(folder, checked, refined, zfile)
    log, review, parent = read(folder / "report.json"), read(checked), read(refined / "report.json")
    require(all(str(Path(p).resolve()) in log["inputs"] for p in (router, prep)), "Checker mismatch")
    z = read(zfile)
    gap = log["options"]["reference_gap"]
    a = load(refined, gap)
    stats = Counter()
    result = joint_return.optimize(
        a, log, {g["pair"]: g["strict_mil"] for g in review["return_guard"]["groups"]}, z, stats=stats
    )
    if optional and not result:
        return
    require(result, "No joint solution " + str(stats))
    trial, plan = result
    print(json.dumps(plan), flush=True)
    require(
        set(parent["outputs"])
        <= {"board.json", "tracks.json", "route.dsn", "drc_rules.json", "floorplan.json", "sch.json"},
        "Unsupported snapshot contents",
    )
    exports = {k: (refined / k).read_bytes() for k in parent["outputs"]}
    exports["tracks.json"] = pair_job._encode(tracks(trial))
    out.mkdir(parents=True)
    physical = pair_job._review(out, exports, router, prep, a, trial, require_clean=True)
    require(physical["passed"], "Physical findings " + str(physical["modes"]))
    b = load(out / "trial", gap)
    report = verify(a, b, plan, log, review, z)
    verify_files(parent["outputs"], refined)
    verify_files(log["inputs"])
    if refined != folder:
        require(parent["source_review"] == digest(checked), "Changed review")
    for k, data in exports.items():
        require(data == (out / "trial" / k).read_bytes(), "Changed trial")
    for k, data in exports.items():
        (out / k).write_bytes(data)
    report.update(
        accepted=True,
        plan=plan,
        parent=parent["outputs"]["tracks.json"],
        physical=physical,
        sha256=digest(out / "tracks.json"),
        outputs={k: sha256(data).hexdigest() for k, data in exports.items()},
    )
    (out / "report.json").write_bytes(pair_job._encode(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("routed", "review", "refined", "layer-z", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--router", type=Path)
    parser.add_argument("--prep", type=Path)
    parser.add_argument("--view-of", type=Path)
    args = parser.parse_args()
    if args.view_of:
        render(inspect(args.routed, args.review, args.refined, args.layer_z, args.view_of), args.out)
        return
    if not args.router or not args.prep:
        parser.error("--router and --prep are required to run physical checks")
    report = run(
        args.routed, args.review, args.refined, args.layer_z, str(args.router), str(args.prep), args.out
    )
    print(json.dumps({k: report[k] for k in ("accepted", "peaks_mil", "changes", "copper_mm")}))


if __name__ == "__main__":
    main()
