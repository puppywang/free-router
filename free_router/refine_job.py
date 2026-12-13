"""Drive verified Freerouting trials, merging one accepted pair at a time."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import subprocess

from .bundle_job import tracks
from .branch_pair import compact_branches, editor_skew_limit
from .copper import CopperGraph, connectivity_report
from .corner_channel import solve_corner
from .critical import _stage_result_passes
from .detour import compact
from .escape_readback import readback_work
from .fanout_escape import escape, path_changes
from .gap_repair import load_diagnostics, repair
from .ground_escape import escape_grounds
from .io_easyeda import find_inputs, load_board
from .joint import solve
from .joint_escape import joint_escape
from .loop_prune import prune
from .native_patch import from_report, verify
from .pair_path import channels, validate_z
from .pair_slide import improve
from .passive_escape import escape_passives
from .plane_evidence import antipad_clearance, changed_references, plane_contacts
from .phase import rebalance
from .refine import assess, pair_nets, quality, rank
from .refine_search import generate
from .route_evidence import attach_route_evidence
from .shunt import shorten
from .si import run_si
from .spacing import editor_gaps
from .via_contacts import complete_feeds


def _sha(file):
    return hashlib.sha256(Path(file).read_bytes()).hexdigest()


def _json(file):
    return json.loads(Path(file).read_text(encoding="utf-8-sig"))


def targets(board, si, selected):
    rules = {}
    for dp in board.diff_pairs:
        name = dp.get("name")
        if not name or name in rules:
            raise ValueError("Each pair needs a unique name in floorplan.json")
        rules[name] = dp
    if selected:
        if not set(selected) <= rules.keys():
            raise ValueError(f"Undeclared pairs: {sorted(set(selected) - rules.keys())}")
        return [rules[name] for name in dict.fromkeys(selected)]
    warnings = {frozenset(r["nets"]): r["uncoupled_mid_mm"] for r in si["issues"]
                if r["kind"] == "si_diffpair"}
    return sorted([dp for dp in rules.values() if frozenset(pair_nets(dp)) in warnings],
                  key=lambda dp: (-warnings[frozenset(pair_nets(dp))], dp["name"]))


def replay(directory):
    ses = directory / "route.ses"
    r = _json(directory / "router.json")
    if not (r.get("clearance_evidence") or {}).get("artifactBinding"):
        raise ValueError("Missing original router artifact binding")
    r = attach_route_evidence(r, directory / "trial.dsn", ses)
    if not _stage_result_passes(r) or r.get("timed_out") is not False:
        return None, r
    return ses, r


def proposals(out, index, reused, modes, original, current):
    """Try cheaper cached results first. A failed sequential search gets a fresh baseline."""
    for directory in reused:
        yield directory, None, "reuse", None
    for mode in modes:
        yield out / f"trial-{index:02d}-{mode}", mode, "current", current
    if original is not current:
        for mode in modes:
            yield out / f"trial-{index:02d}-{mode}-initial", mode, "initial", original


def run(args):
    f = find_inputs(args.work)
    if args.drc_rules:
        f["drc_rules"] = args.drc_rules
    if args.readback_source and not args.native_source:
        raise ValueError("--readback-source requires --native-source")
    if args.readback_work and not args.readback_source:
        raise ValueError("--readback-work requires --readback-source")
    if args.readback_freeze and not args.readback_work:
        raise ValueError("--readback-freeze requires --readback-work")
    if args.base_tracks:
        if Path(args.base_tracks).suffix.lower() != ".json":
            raise ValueError("Base copper must be an editor tracks JSON file")
        f["tracks"] = args.base_tracks
    if not all(f[k] for k in ("board", "tracks", "floorplan", "dsn")):
        raise ValueError("Need routed tracks, board, floorplan and DSN")
    if bool(args.router) != bool(args.dsn_prep) or not (
            args.reuse or args.router or args.joint or args.shunts or args.compact or args.control_relief
            or args.phase or args.prune_loops or args.repair_clearance or args.complete_feeds or args.branches
            or args.escape_pads or args.escape_passives or args.escape_grounds or args.joint_escape):
        raise ValueError("Provide a refinement option or --router with --dsn-prep")
    if not 8 <= args.move_limit <= 240:
        raise ValueError("Passive movement limit must be 8..240 mil")
    if not 1 <= args.joint_budget <= 1000000:
        raise ValueError("Joint budget must be 1..1000000")
    if not 15 <= args.timeout <= 600 or not math.isfinite(args.growth) or not 0 <= args.growth <= 1:
        raise ValueError("Timeout must be 15..600 s and growth 0..1")
    if not 0 <= args.slide <= 60:
        raise ValueError("Slide range must be 0..60 mil")

    def read(path):
        return load_board(f["board"], str(path), f["floorplan"], f["dsn"], f["sch"])

    original = board = read(f["tracks"])
    if f.get("drc_rules"):
        board.source["editor_gaps"] = editor_gaps(_json(f["drc_rules"]))
        if args.branches:
            board.source["editor_skew_mm"] = editor_skew_limit(_json(f["drc_rules"]))
    if (args.control_relief or args.repair_clearance or args.complete_feeds or args.branches
            or args.escape_pads or args.escape_passives or args.escape_grounds or args.joint_escape) and not all(
            board.source.get("editor_gaps", {}).get(("Via", kind), 0) > 0
            for kind in ("Via", "Track", "SMD Pad", "TH Pad")):
        raise ValueError("This operation requires an editor spacing matrix. Supply --drc-rules")
    z = _json(args.layer_z)
    validate_z(board, z)
    series = _json(args.channels) if args.channels else []
    original_channels = channels(board, series, z)
    if any(not c["accepted"] for c in original_channels):
        raise ValueError("Baseline must pass specified series channel budgets")
    if board.arcs or any(connectivity_report(board, CopperGraph(board)).values()):
        raise ValueError("Need a fully connected straight-track baseline")
    si = run_si(board)
    jobs = targets(board, si, args.pair)
    reused = {}
    for folder in args.reuse or []:
        directory = Path(folder).resolve()
        dp, = _json(directory / "floorplan.json")["diff_pairs"]
        reused.setdefault(pair_nets(dp), []).append(directory)
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    files = [f[k] for k in ("board", "tracks", "floorplan", "dsn", "sch", "drc_rules")]
    files.extend([args.layer_z, args.router, args.dsn_prep, args.channels, args.native_source, args.readback_source])
    inputs = {str(Path(p).resolve()): _sha(p) for p in files if p}
    if args.repair_clearance:
        bindings, diagnostics = load_diagnostics(args.repair_clearance, f)
        inputs.update(bindings)
    modes = list(dict.fromkeys(args.mode or ["mid", "fine"])) if args.router else []
    report = dict(schema="pair-refine/v1", inputs=inputs, max_growth=args.growth,
                  modes=modes, slide_mil=args.slide, control_relief=args.control_relief,
                  joint_budget=args.joint_budget if (args.joint or args.control_relief or args.escape_pads
                                                     or args.escape_passives or args.escape_grounds or args.joint_escape) else None,
                  locked=args.lock_net, locked_parts=args.lock_part, before=si["metrics"], channels_before=original_channels,
                  selected=[], pairs=[], shunts=[], moves=[], pruned=[], gap_repairs=[], feeds=[],
                  scope="Offline candidate only. Check edited copper, pours and channel budgets in the target design.")
    if args.repair_clearance:
        board, si, report["gap_repairs"] = repair(board, z, series, si, diagnostics, args.growth,
                                                  locked=args.lock_net, selected=args.pair)
    if args.prune_loops:
        board, si, report["pruned"] = prune(board, z, si, args.lock_net)
    if args.complete_feeds:
        board, si, report["feeds"] = complete_feeds(board, si, args.lock_net)
    for i, dp in enumerate(jobs):
        row = dict(name=dp["name"], nets=pair_nets(dp), trials=[])
        report["pairs"].append(row)
        if set(args.lock_net).intersection(pair_nets(dp)):
            row["skipped"] = "Locked target"
            continue
        if args.branches and all(len(board.nets().get(net, ())) == 3 for net in pair_nets(dp)):
            try:
                updated, info = compact_branches(board, dp, z, series, locked=args.lock_net,
                                                 budget=args.joint_budget)
                row.update(before=info["before"], branches=info)
                if updated is None:
                    row["skipped"] = "No eligible trunk contraction"
                else:
                    board, si = updated, run_si(updated)
                    row.update(selected="branches", after=info["after"])
                    report["selected"].append(dp["name"])
            except ValueError as exc:
                row["skipped"] = str(exc)
            continue
        try:
            before = row["before"] = quality(board, dp, z)
        except ValueError as exc:
            row["skipped"] = str(exc)
            continue
        if args.phase:
            try:
                updated, info = rebalance(board, dp, z, series, before=before, si=si,
                                          locked=args.lock_net, growth=args.growth)
                row["phase"] = info
                if updated is not None:
                    board, si = updated, run_si(updated)
                    row.update(selected="phase", after=info["after"])
                    report["selected"].append(dp["name"])
                    continue
            except ValueError as exc:
                row["phase"] = {"accepted": False, "reason": str(exc)}
        if args.joint:
            try:
                updated, info = solve(board, dp, z, series, locked=args.lock_net,
                                      budget=args.joint_budget, growth=args.growth)
                row["joint"] = info
                if updated is not None:
                    board, si = updated, run_si(updated)
                    row.update(selected="joint", after=info["after"])
                    report["selected"].append(dp["name"])
                    continue
            except ValueError as exc:
                row["joint"] = {"accepted": False, "reason": str(exc)}
        if args.control_relief:
            try:
                updated, info = solve_corner(board, dp, z, series, locked=args.lock_net,
                                             budget=args.joint_budget, growth=args.growth)
                row["controls"] = info
                if updated is not None:
                    board, si = updated, run_si(updated)
                    row.update(selected="controls", after=info["after"])
                    report["selected"].append(dp["name"])
                    continue
            except ValueError as exc:
                row["controls"] = {"accepted": False, "reason": str(exc)}
        best = winner = None
        trials = proposals(out, i+1, reused.get(pair_nets(dp), []), modes, original, board)
        for directory, mode, context, source in trials:
            if best is not None and best["context"] != context:
                break
            item = dict(directory=str(directory), mode=mode or "reuse", context=context)
            row["trials"].append(item)
            try:
                if mode:
                    ses, router = generate(source, dp, directory, mode, args.router, args.dsn_prep, args.timeout)
                else:
                    ses, router = replay(directory)
                item["router"] = {k: router.get(k) for k in (
                    "incomplete", "violations", "timed_out", "exit", "clearance_evidence")}
                if ses is None:
                    item["rejected"] = ["router_gate"]
                    continue
                seed = read(ses)
                if _sha(ses) != router["clearance_evidence"]["outputSesSha256"]:
                    raise ValueError("Session changed during read")
                cand, evidence = assess(board, seed, dp, z, before, si, args.growth, series)
                item.update(evidence)
                if cand is not None and (best is None or rank(item["after"]) < rank(best["after"])):
                    best, winner = item, cand
            except (ValueError, OSError, subprocess.SubprocessError) as error:
                item["rejected"] = [str(error)]
        if winner is not None:
            row["selected"] = best["directory"]
            row["after"] = best["after"]
            if args.slide and best["after"]["uncoupled_mid_mm"] > 0:
                winner, detail, row["slide"] = improve(
                    board, winner, dp, z, before, si, args.growth, series, best["after"], args.slide)
                if detail:
                    row["after"] = detail["after"]
            report["selected"].append(dp["name"])
            board, si = winner, run_si(winner)
    if args.compact:
        for dp, row in zip(jobs, report["pairs"]):
            if row.get("skipped") or row.get("branches") or row.get("after", row["before"])["uncoupled_mid_mm"] <= 0:
                continue
            # Re-evaluate eligibility after earlier phases. An explicit request can also
            # compact a pair below the warning threshold.
            if not args.pair and dp not in targets(board, si, []):
                continue
            try:
                updated, entry = compact(board, dp, z, series, movable=args.shunts,
                                         locked=set(args.lock_net + args.lock_part),
                                         max_move=args.move_limit, growth=args.growth)
            except ValueError as exc:
                row["compact"] = dict(accepted=False, reason=str(exc))
                continue
            row["compact"] = entry
            if updated is not None:
                board, si = updated, run_si(updated)
                row["after"] = entry["after"]
                if not row.get("selected"):
                    row["selected"] = "compact"
                    report["selected"].append(dp["name"])
                if entry["bypass"]:
                    report["shunts"].append(entry["bypass"])
                    report["moves"].append(entry["bypass"]["move"])
    if args.shunts:
        for stub in list(si["stubs"]):
            if stub["kind"] != "branch" or not stub["to"]:
                continue
            try:
                updated, entry = shorten(board, stub, max_move=args.move_limit,
                                         locked=set(args.lock_net + args.lock_part + [m["ref"] for m in report["moves"]]))
            except ValueError as exc:
                report["shunts"].append(dict(terminal=stub["to"], accepted=False, reason=str(exc)))
                continue
            report["shunts"].append(entry)
            if updated is not None:
                board, si = updated, run_si(updated)
                report["moves"].append(entry["move"])
    before_escape = board
    if args.escape_pads:
        board, si, report["fanouts"] = escape(board, z, si, growth=args.growth,
                                              locked=args.lock_net, locked_parts=args.lock_part,
                                              radius=min(64, args.move_limit), budget=args.joint_budget)
    if args.escape_passives:
        board, si, report["passives"] = escape_passives(
            board, z, si, growth=args.growth, radius=args.move_limit, budget=args.joint_budget,
            locked=args.lock_net, locked_parts=args.lock_part + [m["ref"] for m in report["moves"]],
            original=original)
        report["moves"].extend(a["move"] for a in report["passives"]["actions"] if a["accepted"])
    if args.joint_escape:
        reference = {}
        if args.native_source:
            native = Path(args.native_source).read_text(encoding="utf-8-sig")
            for net, layers in board.planes.items():
                for diameter in sorted({v.d for v in original.vias if v.net != net}):
                    reference[f"{net}/{diameter:g}"] = antipad_clearance(native, net, layers, diameter)
        gaps = [g for group in reference.values() for g in group.values()]
        # Leave 0.25 mil for quantization at the new cutout edges. Without
        # live fills this is only a clearance estimate on explicit copper.
        gap = max(board.rules.clearance, max(gaps, default=si["plane_clear_mil"])) + .25
        board, si, report["joint_escape"] = joint_escape(
            board, z, si, gap=gap, growth=args.growth, radius=args.move_limit, span=args.slide,
            budget=args.joint_budget, locked=args.lock_net,
            locked_parts=args.lock_part + [m["ref"] for m in report["moves"]], original=original)
        report["joint_escape"]["measured_antipads"] = reference
        report["moves"].extend(a["move"] for a in report["joint_escape"]["actions"] if a["accepted"])
    if args.escape_grounds:
        board, si, report["grounds"] = escape_grounds(
            board, si, radius=args.move_limit, budget=args.joint_budget, locked=args.lock_net,
            locked_parts=args.lock_part + [m["ref"] for m in report["moves"]])
    if args.escape_pads or args.escape_passives or args.joint_escape:
        # Measure each control path once more across both passes. A placement
        # following a launch change must share its original growth allowance.
        controls = {p["net"] for p in report.get("fanouts", {}).get("paths", ())}
        controls.update(a["net"] for a in report.get("passives", {}).get("actions", ()) if a["accepted"])
        controls.update(n for a in report.get("joint_escape", {}).get("actions", ()) if a["accepted"]
                        for n in a["nets"])
        report["escape_paths"] = [p for n in sorted(controls)
                                  for p in path_changes(before_escape, board, n, z, args.growth)]
    report.update(after=si["metrics"], channels_after=channels(board, series, z),
                  connectivity=connectivity_report(board, CopperGraph(board)))
    if not all(row["accepted"] for row in report["channels_after"]):
        raise ValueError("Final series channel budgets violated")
    patch = None
    repaired = [item["conflict"] for item in report["gap_repairs"] if item["accepted"]]
    escaped = [r["net"] for r in report.get("fanouts",{}).get("actions",()) if r["accepted"]]
    grounds = [r["terminal"] for r in report.get("grounds",{}).get("actions",()) if r["accepted"]]
    changed = bool(report["selected"] or report["moves"] or report["pruned"] or repaired
                   or report["feeds"] or escaped or grounds)
    if args.native_source and changed:
        source = Path(args.native_source).read_text(encoding="utf-8-sig")
        patch = from_report(source, _json(f["board"]), _json(f["tracks"]), tracks(board), report)
        planes = {}
        if any(a["accepted"] for a in report.get("joint_escape", {}).get("actions", ())):
            planes.update((n, []) for n in board.planes)
        for action in report.get("grounds", {}).get("actions", ()):
            if action["accepted"]:
                planes.setdefault(action["net"], []).append(action["after"])
        if planes:
            report["planes_before"] = {n: plane_contacts(source, n, board.planes[n]) for n in planes}
        if args.readback_source:
            readback = Path(args.readback_source).read_text(encoding="utf-8-sig")
            report["readback"] = verify(source, patch, readback)
            if args.readback_work:
                report["observed"] = readback_work(args.readback_work, args.readback_freeze, readback,
                                                    before_escape, board, report, z, series, inputs)
            if args.joint_escape:
                report["trace_references"] = changed_references(
                    readback, before_escape, board, si, report["joint_escape"]["actions"])
            if planes:
                report["planes_after"] = {n: plane_contacts(readback, n, board.planes[n], sites)
                                          for n, sites in planes.items()}
    if any(report["connectivity"].values()) or any(_sha(p) != sha for p, sha in inputs.items()):
        raise ValueError("Board connectivity or inputs changed during refinement")
    if changed:
        if patch:
            (out / "patch.json").write_text(json.dumps(patch, allow_nan=False, indent=2), encoding="utf-8")
        if report["moves"]:
            (out / "moves.json").write_text(json.dumps(report["moves"], indent=2), encoding="utf-8")
        payload = json.dumps(tracks(board), allow_nan=False).encode("utf-8")
        (out / "tracks.json").write_bytes(payload)
        report["tracks_sha256"] = hashlib.sha256(payload).hexdigest()
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"out": str(out), "selected": report["selected"], "moves": report["moves"],
                      "pruned": [item["net"] for item in report["pruned"]], "repaired": repaired,
                      "feeds": [row["net"] for row in report["feeds"]],
                      "escaped": escaped, "grounds": grounds,
                      "si_issues": [report[k]["issues"] for k in ("before", "after")]}))
    return 0 if changed else 1
