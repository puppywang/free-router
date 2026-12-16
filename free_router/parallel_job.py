"""Bounded differential refinement of a routed pcb-flow workdir, with frozen replay."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from . import (
    branch_route,
    explicit_graph,
    freeze,
    layout_relief,
    pair_job,
    parallel_fit,
    via_contacts,
)
from .bundle_job import tracks
from .copper import CopperGraph, connectivity_report
from .io_easyeda import find_inputs, load_workdir
from .link_job import require
from .pair_job import _encode, _read, _sha
from .pair_path import channels, endpoint_changes, transition_profile, validate_z
from .refine import pair_nets, quality
from .return_slide import _valid_returns
from .route_pairs import _reference_conflict
from .si import run_si
from .spacing import editor_gaps


def _load(root, gap):
    files = find_inputs(root)
    require(
        all(files[k] for k in ("board", "tracks", "floorplan", "drc_rules", "dsn")),
        "Need routed board, tracks, floorplan, editor rules and DSN",
    )
    b = load_workdir(root)
    require(
        b.diff_pairs and tracks(b) == _read(files["tracks"]), "Pair declarations or copper readback missing"
    )
    rules = _read(files["drc_rules"])
    gaps = editor_gaps(rules)
    require(
        all(gaps.get((a, k), 0) > 0 for a in ("Via", "Track") for k in ("Via", "Track", "SMD Pad", "TH Pad")),
        "Incomplete editor clearance matrix",
    )
    b.source.update(
        editor_gaps=gaps, pair_reference_gap=gap, octagonal_reference=True, **branch_route.via_profile(rules)
    )
    if any(len(b.nets().get(n, ())) > 2 for d in b.diff_pairs for n in pair_nets(d)):
        b.source["editor_skew_mm"] = branch_route.editor_skew_limit(rules)
    require(not any(connectivity_report(b, CopperGraph(b)).values()), "Open copper")
    require(not gap or not _reference_conflict(b, gap), "Outside requested reference clearance")
    if feedback := b.source.get("plane_feedback"):
        from .plane_feedback import review

        require(review(b, feedback)["passed"], "Measured plane clearance violated")
    return b


def _paths(before, after, z, series, *, balanced=(), coordinated=False):
    """Rebuild pad-centre paths, through-board transitions, and series links from actual copper."""
    validate_z(before, z)
    nets = before.nets()
    names = {n for d in before.diff_pairs for n in pair_nets(d)}
    require(
        len(names) == 2 * len(before.diff_pairs)
        and len({d["name"] for d in before.diff_pairs}) == len(before.diff_pairs),
        "Repeated pair name or differential net",
    )
    checks = {}
    branches = {}
    for d in before.diff_pairs:
        name = d["name"]
        if any(len(nets.get(n, ())) != 2 for n in pair_nets(d)):
            old, new = (branch_route.validate(b, d, z) for b in (before, after))
            require(abs(old["worst_mm"] - new["worst_mm"]) < 1e-7, "Changed mirrored branch skew")
            branches[name] = new["worst_mm"]
            continue
        old, new = (quality(b, d, z)["path"] for b in (before, after))
        require(
            old["symmetric"] and new["symmetric"] and new["skew_mm"] <= d["max_skew_mm"] + 1e-7,
            f"Layer symmetry or end skew on {name}",
        )
        a, b = (transition_profile(t, p, z) for t, p in ((before, old), (after, new)))
        if name in balanced:
            from .prefix_fit import improved

            if coordinated:
                from .joint_fit import _progress

                require(_progress(a, b), "Joint transition regression")
            else:
                require(improved(a, b), "Changed prefix without verified gain")
        else:
            require(
                all(
                    x["layers"] == y["layers"]
                    and abs(x["p_mm"] - y["p_mm"]) < 1e-7
                    and abs(x["n_mm"] - y["n_mm"]) < 1e-7
                    for x, y in zip(a["steps"], b["steps"], strict=True)
                ),
                "Changed transition lengths",
            )
        checks[name] = {"skew_mm": new["skew_mm"], "peak_mm": b["peak_mm"], "transitions": len(b["steps"])}
    tx = channels(after, series, z)
    require(all(r["accepted"] for r in tx), "Series skew")
    routes = endpoint_changes(before, after, names, z)
    require(all(r["same_transitions"] and abs(r["delta_mm"]) < 1e-7 for r in routes), "Terminal path changed")
    return {"pairs": checks, "mirrored_mm": branches, "channels": tx, "terminals": routes}


def _review(before, after, plan, z, series):
    require(before.vias == after.vias and before.diff_pairs == after.diff_pairs, "Changed holes or contract")
    require(len(before.segs) == len(after.segs), "Changed segment count")
    groups = {g["pair"]: g for g in plan["groups"]}
    raw = {d["name"]: d for d in before.diff_pairs}
    changes = set()
    gain = 0.0
    for name, g in groups.items():
        dp = raw[name]
        ids = [i for i, s in enumerate(before.segs) if s.net in pair_nets(dp)]
        old = parallel_fit.measure(before, dp)
        new, changed = parallel_fit._check(before, after, dp, ids, old)
        require(g["segments"] == changed and old == g["before"] and new == g["after"], "Unverified movement")
        changes.update(changed)
        gain += min(new[k]["parallel_mm"] - old[k]["parallel_mm"] for k in ("p", "n"))
    require(
        changes == {i for i, (s, t) in enumerate(zip(before.segs, after.segs, strict=True)) if s != t},
        "Foreign edits",
    )
    graph = explicit_graph.review(after, {n for d in before.diff_pairs for n in pair_nets(d)})
    a, b = run_si(before), run_si(after)
    require(
        not a["issues"] and not b["issues"] and parallel_fit._si_ok(a, b) and _valid_returns(a, b, {}),
        "SI or reference regression",
    )
    holes = via_contacts.audit(after)
    require(holes == via_contacts.audit(before), "Changed via contact")
    return dict(
        gain_mm=gain,
        changed_segments=len(changes),
        nets=len(after.nets()),
        vias=len(after.vias),
        drill_overlap=holes["smd_drill_overlap"],
        drills=branch_route.safe_drills(after, after.vias),
        explicit=graph,
        metrics=b["metrics"],
        **_paths(before, after, z, series),
    )


def _frozen(out, engines):
    stage = out / "trial"
    root = out / "physical"
    data = freeze.checked_reports(root, stage)
    manifest = _read(root / "report.json")
    require(
        all(manifest["inputs"].get(str(Path(p).resolve())) == _sha(p) for p in engines), "Changed DRC engine"
    )
    require(
        all(not r["violations"] and not r["unconnectedItems"] for r in data.values()), "Frozen DRC findings"
    )
    return {"clean": sorted(data), "manifest_sha256": _sha(root / "report.json")}


def run(args):
    out = Path(args.out).resolve()
    require(
        out.is_dir() if args.verify else not out.exists(),
        "Use an existing result for verification or a new output directory",
    )
    gap = args.reference_gap
    require(math.isfinite(gap) and 0 <= gap <= 100, "Invalid reference gap")
    files = find_inputs(args.work)
    inputs = {
        str(Path(p).resolve()): _sha(p)
        for p in (*files.values(), args.layer_z, args.channels, *args.check_clearance)
        if p
    }
    before = _load(args.work, gap)
    z = _read(args.layer_z)
    validate_z(before, z)
    series = _read(args.channels) if args.channels else layout_relief.infer_channels(before)
    locked = sorted(set(args.lock_net))
    require(set(locked) <= set(before.nets()), "Unknown locked net")
    if getattr(args, "fit_ground", False):
        from . import fit_ground

        result, plan = fit_ground.optimize(
            before, goal=args.margin_goal, target=args.target_mil, reach=args.reach,
            max_add=args.max_add, prune=args.prune, locked=locked,
        )
        review_job = fit_ground.review
        schema = "fit-ground/v1"
    elif getattr(args, "reinforce_returns", False):
        from . import reinforce_returns

        result, plan = reinforce_returns.optimize(before, target=args.target_mil, locked=locked)
        review_job = reinforce_returns.review
        schema = "reinforce-returns/v1"
    elif getattr(args, "pareto_fit", False):
        from . import pareto_fit

        result, plan = pareto_fit.optimize(
            before, z, series, reach=args.reach, budget=args.budget, locked=locked,
            plane_aware=getattr(args, "plane_aware", False),
            margin_goal=getattr(args, "margin_goal", None),
        )
        review_job = pareto_fit.review
        schema = "pareto-fit/v1"
    elif getattr(args, "joint_fit", False):
        from . import joint_fit

        result, plan = joint_fit.optimize(before, z, series, reach=args.reach, budget=args.budget, locked=locked)
        review_job = joint_fit.review
        schema = "joint-fit/v1"
    elif getattr(args, "exchange_transitions", False):
        from . import corner_exchange

        result, plan = corner_exchange.optimize(
            before, z, series, reach=args.reach, budget=args.budget, locked=locked
        )
        review_job = corner_exchange.review
        schema = "exchange-transitions/v1"
    elif getattr(args, "rebuild_transitions", False):
        from . import turn_check, turn_transfer

        result, plan = turn_transfer.optimize(
            before, z, series, reach=args.reach, budget=args.budget, locked=locked,
            refit=getattr(args, "refit", False),
            # Earlier proofs predate the optional retry for short parent traces.
            keep_short=not args.verify or "held_retries" in _read(out / "report.json")["plan"]["stats"],
        )
        review_job = turn_check.review
        schema = "rebuild-transitions/v1"
    elif getattr(args, "balance_transitions", False):
        from . import transition_balance, transition_check

        result, plan = transition_balance.optimize(
            before,
            z,
            series,
            reach=args.reach,
            budget=args.budget,
            locked=locked,
            move_stitches=not args.fixed_ground,
            shared_returns=getattr(args, "shared_returns", False),
            protect_launches=getattr(args, "protect_launches", False),
            sweep_vias=getattr(args, "sweep_vias", False),
            passes=getattr(args, "passes", 1),
        )
        review_job = transition_check.review
        schema = "fit-transitions/v1"
    else:
        result, plan = parallel_fit.optimize(
            before, reach=args.reach, budget=args.budget, locked=locked, passes=getattr(args, "passes", 1)
        )
        review_job = _review
        schema = "fit-parallel/v1"
    if not plan["groups"]:
        summary = {"accepted": False, "reason": "No verified gain", "stats": plan["stats"]}
        if "rejected" in plan:
            summary["rejected"] = plan["rejected"]
        print(json.dumps(summary))
        return 1
    exports = {Path(p).name: Path(p).read_bytes() for k, p in files.items() if p and k != "tracks"}
    exports["tracks.json"] = _encode(tracks(result))
    if not args.verify:
        out.mkdir(parents=True)
        review = pair_job._review(out, exports, *args.check_clearance, before, result, require_clean=True)
        require(review["passed"], review.get("error", "Frozen clearance findings"))
    physical = _frozen(out, args.check_clearance)
    stage = out / "trial"
    require(all((stage / k).read_bytes() == v for k, v in exports.items()), "Staged snapshot mismatch")
    audit = review_job(before, _load(stage, gap), plan, z, series)
    require(all(_sha(p) == h for p, h in inputs.items()), "Input changed during fit")
    outputs = {k: hashlib.sha256(v).hexdigest() for k, v in exports.items()}
    report = {
        "schema": schema,
        "accepted": True,
        "inputs": inputs,
        "outputs": outputs,
        "reference_gap": gap,
        "locked": locked,
        "plan": plan,
        "audit": audit,
        "physical": physical,
    }
    if args.verify:
        require(
            all((out / k).read_bytes() == v for k, v in exports.items())
            and _read(out / "report.json") == json.loads(_encode(report)),
            "Changed published result or proof",
        )
    else:
        for k, v in exports.items():
            with (out / k).open("xb") as f:
                f.write(v)
        with (out / "report.json").open("xb") as f:
            f.write(_encode(report))
    print(
        json.dumps(
            {
                "accepted": True,
                "out": str(out),
                "gain_mm": audit["gain_mm"],
                **(
                    {"return_gain_mil": audit["return_gain_mil"]}
                    if schema == "reinforce-returns/v1"
                    else {"objectives": audit["objectives"]}
                    if schema == "fit-ground/v1"
                    else {"pairs": len(plan["groups"])}
                ),
                "verified": args.verify,
            }
        )
    )
    return 0
