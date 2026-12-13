"""Run one verified automatic layout refinement on a separate copy of an audited trial."""

from __future__ import annotations

import argparse
import json
import math
from hashlib import sha256
from pathlib import Path

from free_router import (
    explicit_graph,
    ground_review,
    layout_relief,
    pair_job,
    return_bypass,
)
from free_router.branch_route import editor_profile, safe_drills
from free_router.bundle_job import tracks
from free_router.copper import CopperGraph, connectivity_report
from free_router.io_easyeda import find_inputs, load_workdir
from free_router.model import is_gnd
from free_router.pair_path import channels
from free_router.phase import _ends
from free_router.refine import quality
from free_router.route_pairs import _reference_conflict
from free_router.route_returns import _annulus, _covered, _fills
from free_router.shunt import _envelopes
from free_router.si import PlaneMap, run_si
from free_router.spacing import SpacingIndex, editor_gaps, trace
from free_router.via_contacts import audit
from free_router.via_relief import hole, inside

from .audit_pair_trial import (
    check_distances,
    check_nets,
    digest,
    placement,
    read,
    reference_maps,
    require,
    verify_files,
)
from .return_windows import diagnose


def load(folder, gap):
    b = load_workdir(folder)
    rules = read(folder / "drc_rules.json")
    b.source.update(
        editor_gaps=editor_gaps(rules),
        pair_reference_gap=gap,
        octagonal_reference=True,
        **editor_profile(rules),
    )
    require(tracks(b) == read(folder / "tracks.json"), "Copper round-trip failure")
    return b


def verify_edit(old, new, plan, log, review, z):
    """Check actual endpoints and lengths, independently of the site and placement searches."""
    move = plan["placement"]
    placement(old, new, [move])
    ref = move["ref"]
    a, b = old.comps[ref], new.comps[ref]
    delta = (b.x - a.x, b.y - a.y)
    require(0 < math.hypot(*delta) <= 24 and ref not in log["options"]["locked_refs"], "Invalid bypass move")
    require(len(a.pads) == 2 and not any(p.net in log["options"]["locked"] for p in a.pads), "Locked bypass")
    g, p = sorted(a.pads, key=lambda pin: not is_gnd(pin.net))
    owner = log["rail_targets"][p.net]["bypasses"][p.key]
    require(is_gnd(g.net) and g.net in log["ground_targets"], "Unknown ground")
    i, j = plan["ground_via"], plan["stitch"]
    require(
        len(old.vias) == len(new.vias)
        and i != j
        and {k for k, (v, w) in enumerate(zip(old.vias, new.vias)) if v != w} == {i, j},
        "Unreported via change",
    )
    for k in (i, j):
        v, w = old.vias[k], new.vias[k]
        require(v.net == w.net == g.net and v.d == w.d and v.drill == w.drill, "Drill changed")
    require(
        math.dist((old.vias[i].x, old.vias[i].y), (new.vias[i].x, new.vias[i].y)) <= 24,
        "Excessive ground lead shift",
    )
    removed = {*plan["feeds"], plan["ground_line"]}
    stable = [s for k, s in enumerate(old.segs) if k not in removed]
    require(len(removed) == 3 and new.segs[: len(stable)] == stable, "Unreported wire changes")
    # Re-read the moved mechanical envelope from the emitted DSN.
    from dataclasses import replace

    bodies = SpacingIndex(replace(new, comps={}, segs=[], vias=[]))
    envelopes = _envelopes(new)
    for name, shapes in envelopes.items():
        if name != ref:
            for shape in shapes:
                bodies.add(shape)
    require(all(inside(new, o) and not bodies.blocker(o, 8) for o in envelopes[ref]), "Package contact")
    runs = new.segs[len(stable) :]
    require(
        len(plan["segments"]) == 2
        and all(n in (1, 2) for n in plan["segments"])
        and len(runs) == sum(plan["segments"]) + 1,
        "Invalid feed chain",
    )
    idx = SpacingIndex(new, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    bodies = [trace(s) for s in runs] + [hole(new.vias[k]) for k in (i, j)]
    require(all(inside(new, o) and not idx.blocker(o) for o in bodies), "Placement or trace clearance")
    lead = old.segs[plan["ground_line"]]
    last = runs[-1]
    for state, arm in ((old, lead), (new, last)):
        via = state.vias[i]
        pin = state.pad(g.key)
        require(
            arm.net == g.net
            and arm.layer == a.side
            and arm.w == lead.w
            and (via.x, via.y) in _ends(arm)
            and min(math.dist((pin.x, pin.y), t) for t in _ends(arm)) <= 0.1,
            "Detached ground lead",
        )
    detail = []
    offset = 0
    for k, n in zip(plan["feeds"], plan["segments"], strict=True):
        prev = old.segs[k]
        start, far = sorted(_ends(prev), key=lambda pt: math.dist(pt, (p.x, p.y)))
        dst = tuple(x + d for x, d in zip(start, delta))
        edges = runs[offset : offset + n]
        offset += n
        require(
            prev.net == p.net
            and math.dist(start, (p.x, p.y)) <= 0.1
            and all(s.net == p.net and s.w == prev.w and s.layer == prev.layer == b.side for s in edges),
            "Changed power width",
        )
        ends = list(_ends(edges[0]))
        if n == 2:
            shared = set(ends).intersection(_ends(edges[1]))
            require(len(shared) == 1, "Broken bend")
            ends = list((set(ends) | set(_ends(edges[1]))) - shared)
        length = sum(s.length for s in edges)
        require(
            far in ends
            and min(math.dist(dst, e) for e in ends) <= 1e-7
            and length <= prev.length + 1e-7
            and length + last.length <= prev.length + lead.length + 1e-7,
            "Broken or longer power path",
        )
        detail.append([prev.length, length])
    checks = check_nets(old, new, log, z)
    before = check_nets(old, old, log, z)
    path = checks[p.net]["bypasses"][p.key]
    prev = before[p.net]["bypasses"][p.key]
    require(
        path["transitions"] == prev["transitions"]
        and path["mm"] + last.length * 0.0254 <= prev["mm"] + lead.length * 0.0254 + 1e-7,
        "Changed bypass transition or longer path",
    )
    require(not _reference_conflict(new, log["options"]["reference_gap"]), "Reference gap")
    require(not any(connectivity_report(new, CopperGraph(new)).values()), "Incomplete copper")
    previous, current = audit(old), audit(new)
    require(
        current["smd_drill_overlap"] == previous["smd_drill_overlap"] == review["smd_drill_overlap"]
        and [r for r in current["contacts"] if r["pads"]] == [r for r in previous["contacts"] if r["pads"]]
        and not any(r["pads"] for r in current["contacts"] if r["index"] in (i, j)),
        "Changed via-in-pad contacts",
    )
    names = set(log["signal_targets"]) | {d[k] for d in new.diff_pairs for k in ("p", "n")}
    explicit_graph.review(new, names)
    drills = safe_drills(new, new.vias)
    grounds = ground_review.review(new, log["ground_targets"])
    si = run_si(new)
    require(not si["issues"], "SI regression")
    pm = PlaneMap(new, si["config"])
    fills = _fills(layout_relief.source_text(new), g.net, tuple(new.source["dsn_to_board_offset"]))
    for k in (i, j):
        v = new.vias[k]
        point = (v.x, v.y)
        require(
            fills
            and _annulus(fills, new.planes[g.net], point, v.d / 2)
            and _covered(pm, g.net, new.planes[g.net], point, v.d / 2),
            "Insufficient ground plane coverage",
        )
    _, initial, final = reference_maps(old, si)
    readings = check_distances(old, new, initial, final, {}, {})
    dp = next(d for d in new.diff_pairs if d["name"] == plan["pair"])
    selected = [
        r for r in readings if r["net"] in (dp["p"], dp["n"]) and r["after"] == (new.vias[j].x, new.vias[j].y)
    ]
    target = next(g["strict_mil"] for g in review["return_guard"]["groups"] if g["pair"] == dp["name"])
    require(
        plan["target_mil"] == target
        and len(selected) == 2
        and {r["net"] for r in selected} == {dp["p"], dp["n"]}
        and all(
            r["new_mil"] <= target + 1e-7 and r["before"] == (old.vias[j].x, old.vias[j].y) for r in selected
        ),
        "Missing shared stitch",
    )
    for d in new.diff_pairs:
        if d["name"] in review["pairs"]:
            current = quality(new, d, z)
            require(
                current == quality(old, d, z) and current["path"]["symmetric"], "Changed differential path"
            )
    tx = channels(new, log.get("inferred_channels", []), z)
    require(
        tx == channels(old, log.get("inferred_channels", []), z) and all(c["accepted"] for c in tx),
        "Changed channel",
    )
    return {
        "readings": readings,
        "ground": grounds,
        "drills": drills,
        "returns": si["return_paths"],
        "feed_lengths_mil": detail,
        "owner": owner,
        "power_pin": p.key,
        "ground_lead_mil": [lead.length, last.length],
        "owner_path_mm": [prev["mm"], path["mm"]],
        "via_count": len(new.vias),
        "copper_mm": [sum(s.length for s in state.segs) * 0.0254 for state in (old, new)],
        "peak_mil": max(r["new_mil"] for r in selected),
        "strict_mil": target,
    }


def run(folder, checked, z_file, router, prep, out, *, optional=False):
    if out.exists():
        raise ValueError("Use a fresh output folder")
    log, review = read(folder / "report.json"), read(checked)
    verify_files(log["inputs"])
    windows = diagnose(folder, review)
    z = read(z_file)
    require(
        all(str(Path(p).resolve()) in log["inputs"] for p in (z_file, router, prep)),
        "Unrelated layer stack or checker",
    )
    gap = log["options"]["reference_gap"]
    board = load(folder, gap)
    result = return_bypass.optimize(board, log, windows["windows"], z)
    if not result:
        if optional:
            return
        raise ValueError("No supported layout improvement")
    trial, plan = result
    files = find_inputs(str(folder))
    raw, dsn = layout_relief.snapshot(trial, read(files["board"]))
    exports = {Path(v).name: Path(v).read_bytes() for v in files.values() if v}
    exports.update(
        {
            "board.json": pair_job._encode(raw),
            "route.dsn": dsn.encode("utf8"),
            "tracks.json": pair_job._encode(tracks(trial)),
        }
    )
    out.mkdir(parents=True)
    physical = pair_job._review(out, exports, router, prep, board, trial, require_clean=True)
    require(physical["passed"], "Physical clearance failed")
    actual = load(out / "trial", gap)
    report = verify_edit(board, actual, plan, log, review, z)
    verify_files(log["outputs"], folder)
    require(windows["sha256"] == digest(folder / "tracks.json"), "Changed baseline")
    for key, data in exports.items():
        require((out / "trial" / key).read_bytes() == data, "Changed staged candidate")
        (out / key).write_bytes(data)
    report.update(
        accepted=True,
        plan=plan,
        parent=windows["sha256"],
        source_review=digest(checked),
        physical=physical,
        sha256=digest(out / "tracks.json"),
        outputs={k: sha256(v).hexdigest() for k, v in exports.items()},
    )
    (out / "report.json").write_bytes(pair_job._encode(report))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("routed", "review", "layer-z", "router", "prep", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    res = run(args.routed, args.review, args.layer_z, str(args.router), str(args.prep), args.out)
    print(json.dumps({k: res[k] for k in ("accepted", "plan", "peak_mil", "copper_mm")}))


if __name__ == "__main__":
    main()
