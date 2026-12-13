"""Run a cold benchmark and automatically try verified layout and paired return repairs."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from free_router.cli import main as route
from free_router.pair_job import _encode

from . import (
    audit_pair_trial,
    bypass_view,
    joint_return,
    refine_return_windows,
    trial_view,
)
from .audit_pair_trial import digest, read, require


def _fit(args, selected, result):
    """Attempt one optional final pass. Select only after verifying exported copper."""
    from . import audit_parallel, parallel_view

    dest = args.out / "parallel"
    router, prep = map(str, args.check_clearance)
    argv = [
        "fit-parallel",
        "--passes",
        str(args.fit_passes),
        "--work",
        str(selected),
        "--out",
        str(dest),
        "--layer-z",
        str(args.layer_z),
        "--channels",
        str(args.channels),
        "--reference-gap",
        str(args.reference_gap),
        "--check-clearance",
        router,
        prep,
    ]
    for n in args.lock_net:
        argv += ["--lock-net", n]
    if route(argv):
        return {"accepted": False, "reason": "No verified gain"}
    require(
        result["sha256"] == digest(selected / "tracks.json"), "Changed input copper"
    )
    proof = read(dest / "report.json")
    require(
        proof["accepted"]
        and digest(dest / "tracks.json") == proof["outputs"]["tracks.json"],
        "Unbound output",
    )
    before, after = (
        refine_return_windows.load(p, args.reference_gap) for p in (selected, dest)
    )
    audit = audit_parallel.verify(before, after, proof["plan"], args.lock_net)
    log = read(args.out / "routed/report.json")
    audit.update(audit_parallel.check_hub(before, after, log, read(args.layer_z)))
    require(
        abs(proof["audit"]["gain_mm"] - audit["gain_mm"]) < 1e-7, "Projection mismatch"
    )
    report = dict(proof, audit=audit, parent={"tracks.json": result["sha256"]})
    data = parallel_view.geometry("差分优化", before, after, report)
    parallel_view.render([data], args.out / "parallel.html")
    (args.out / "parallel-audit.json").write_bytes(_encode(audit))
    return {
        "accepted": True,
        "parent": selected.name,
        "parent_sha256": result["sha256"],
        "gain_mm": audit["gain_mm"],
        "pairs": len(proof["plan"]["groups"]),
    }


def _balance(args, selected, result, *, stage):
    """Continuously validate the local-skew pass against the chosen layout."""
    from . import audit_transition_balance

    dest = args.out / stage
    guarded = stage.startswith("guarded")
    joint = stage.startswith("coupled")
    command = {
        "balanced": "fit-transitions",
        "reconstructed": "rebuild-transitions",
        "exchanged": "exchange-transitions",
        "shared": "fit-transitions",
        "coupled": "joint-fit",
        "refitted": "rebuild-transitions",
    }["shared" if guarded else "coupled" if joint else stage]
    router, prep = map(str, args.check_clearance)
    argv = [
        command,
        *(["--shared-returns"] if stage == "shared" or guarded else []),
        *(["--protect-launches"] if guarded else []),
        *(["--refit"] if stage == "refitted" else []),
        *(["--sweep-vias"] if stage == "guarded" and getattr(args, "sweep_vias", False) else []),
        *(
            ["--passes", str(getattr(args, "transition_passes", 1))]
            if stage == "balanced"
            else []
        ),
        "--work",
        str(selected),
        "--out",
        str(dest),
        "--layer-z",
        str(args.layer_z),
        "--channels",
        str(args.channels),
        "--reference-gap",
        str(args.reference_gap),
        "--check-clearance",
        router,
        prep,
    ]
    for n in args.lock_net:
        argv += ["--lock-net", n]
    if route(argv):
        return {"accepted": False, "reason": "No verified gain"}
    require(
        digest(selected / "tracks.json") == result["sha256"], "Changed previous copper"
    )
    audit = audit_transition_balance.verify(
        selected, dest, args.out / "routed", args.layer_z, args.channels
    )
    peaks = audit["return_peak_mil"]
    require(
        all(peaks[k] <= cap + 1e-7 for k, cap in result["guard_limits_mil"].items()),
        "Lost return guard",
    )
    (args.out / f"{dest.name}-audit.json").write_bytes(_encode(audit))
    return {
        "accepted": True,
        "parent": selected.name,
        "parent_sha256": result["sha256"],
        "peak_mm": audit["peak_mm"],
        "updated_mil": peaks,
    }


def _advance(args, result, folder, key):
    root = args.out
    parent = root / result["selected"]
    try:
        change = _balance(args, parent, result, stage=folder)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        require(digest(parent / "tracks.json") == result["sha256"], "Unsafe fallback")
        change = {"accepted": False, "reason": str(exc)}
    result[key] = change
    if change["accepted"]:
        result.update(
            selected=folder,
            sha256=digest(root / folder / "tracks.json"),
            measured_mil=change["updated_mil"],
        )


def guard_stages(count, *, joint=False):
    require(type(count) is int and 1 <= count <= 8, "Invalid guard cycle count")
    base = "coupled" if joint else "guarded"
    return [base if i == 1 else f"{base}-{i}" for i in range(1, count + 1)]


def _guard_cycles(args, result, *, joint=False):
    """Recompute ownership after each export, allowing the next pair to use the same hole."""
    count = args.joint_cycles if joint else args.guard_cycles
    result["joint_cycles" if joint else "guard_cycles"] = count
    for name in guard_stages(count, joint=joint):
        _advance(args, result, name, name)
        if not result[name]["accepted"]:
            break


def run(args):
    root = args.out
    root.mkdir(parents=True)
    routed, review = root / "routed", root / "review.json"
    router, prep = map(str, args.check_clearance)
    argv = [
        "route-pairs",
        "--work",
        str(args.work),
        "--layer-z",
        str(args.layer_z),
        "--reference-gap",
        str(args.reference_gap),
        "--adaptive-reference",
        "--check-clearance",
        router,
        prep,
        "--via-size",
        *map(str, args.via_size),
        "--budget",
        str(args.budget),
        "--supply-array",
        str(args.supply_array),
        "--placement-limit",
        "0",
        "--relief-limit",
        str(args.relief_limit),
        "--backtracks",
        str(args.backtracks),
        "--out",
        str(routed),
    ]
    if getattr(args, "plane_source", None):
        argv += ["--plane-source", str(args.plane_source)]
    if getattr(args, "plane_full_width", False):
        argv += ["--plane-full-width"]
    for n in args.lock_net:
        argv += ["--lock-net", n]
    require(route(argv) == 0, "Cold route failed")
    audit = audit_pair_trial.verify(
        args.source,
        args.work,
        routed,
        routed / "physical",
        read(args.layer_z),
        read(args.channels),
        (2, 1),
    )
    review.write_bytes(_encode(audit))
    selected = routed
    view = trial_view.geometry(routed, audit)
    guard = audit.get("return_guard") or {}
    limits = {g["pair"]: g["strict_mil"] for g in guard.get("groups", [])}
    peaks = {g["pair"]: g["after_mil"] for g in guard.get("groups", [])}
    if limits:
        layout = root / "layout"
        report = refine_return_windows.run(
            routed, review, args.layer_z, router, prep, layout, optional=True
        )
        if report:
            selected = layout
            view = bypass_view.inspect(routed, review, layout, args.layer_z)
            peaks[report["plan"]["pair"]] = report["peak_mil"]
        if any(peaks[n] > limit + 1e-7 for n, limit in limits.items()):
            out = root / "joint"
            repair = joint_return.run(
                routed, review, selected, args.layer_z, router, prep, out, optional=True
            )
            if repair:
                view = joint_return.inspect(routed, review, selected, args.layer_z, out)
                selected = out
                peaks = {k: v[1] for k, v in repair["peaks_mil"].items()}
    trial_view.render(
        view if "after" in view else {"after": view}, root / "comparison.html"
    )
    result = {
        "selected": selected.name,
        "sha256": digest(selected / "tracks.json"),
        "baseline": audit["sha256"],
        "guard_limits_mil": limits,
        "measured_mil": peaks,
        "unresolved": [n for n, cap in limits.items() if peaks[n] > cap + 1e-7],
    }
    if getattr(args, "fit_parallel", False) and not result["unresolved"]:
        try:
            change = _fit(args, selected, result)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            require(
                digest(selected / "tracks.json") == result["sha256"], "Unsafe fallback"
            )
            change = {"accepted": False, "reason": str(exc)}
        result["parallel_fit"] = change
        if change["accepted"]:
            result.update(
                selected="parallel", sha256=digest(root / "parallel/tracks.json")
            )
    for flag, folder, key in (
        ("fit_transitions", "balanced", "transition_balance"),
        # Try the joint via edit before committing to fixed-hole fanouts.
        ("exchange_transitions", "exchanged", "exchange"),
        ("rebuild_transitions", "reconstructed", "reconstruction"),
        ("fit_shared", "shared", "shared_returns"),
    ):
        if not getattr(args, flag, False) or result["unresolved"]:
            continue
        _advance(args, result, folder, key)
    if getattr(args, "guard_cycles", 0) and not result["unresolved"]:
        if result["selected"] in ("balanced", "exchanged", "reconstructed"):
            with (root / "prefix-selection.json").open("xb") as f:
                f.write(_encode(result))
        _guard_cycles(args, result)
    if getattr(args, "joint_cycles", 0) and not result["unresolved"]:
        _guard_cycles(args, result, joint=True)
    if getattr(args, "refit_transitions", False) and not result["unresolved"]:
        _advance(args, result, "refitted", "refitted")
    (root / "selection.json").write_bytes(_encode(result))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("work", "source", "layer-z", "channels", "out"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--check-clearance", type=Path, nargs=2, required=True)
    parser.add_argument("--plane-source", type=Path, help="previous repoured editor source for calibration")
    parser.add_argument("--plane-full-width", action="store_true", help="protect both edges of differential tracks")
    parser.add_argument("--via-size", nargs=2, type=float, required=True)
    parser.add_argument("--reference-gap", type=float, required=True)
    parser.add_argument("--budget", type=int, default=120000)
    parser.add_argument("--supply-array", type=int, choices=(1, 4), default=1)
    parser.add_argument("--relief-limit", type=int, default=5)
    parser.add_argument("--backtracks", type=int, default=0)
    parser.add_argument("--lock-net", action="append", default=[])
    parser.add_argument(
        "--fit-parallel",
        action="store_true",
        help="optimize paired overlap after resolving return limits",
    )
    parser.add_argument(
        "--fit-passes",
        type=int,
        choices=range(1, 9),
        default=1,
        help="passes sharing the same original movement bounds",
    )
    parser.add_argument(
        "--fit-transitions",
        action="store_true",
        help="redistribute length at matched transitions after return and coupling checks",
    )
    parser.add_argument(
        "--transition-passes",
        type=int,
        choices=range(1, 9),
        default=1,
        help="maximum rounds of transition fitting sharing the same displacement and pivot limits",
    )
    parser.add_argument(
        "--rebuild-transitions",
        action="store_true",
        help="try paired topology replacement after fixed-direction optimization",
    )
    parser.add_argument(
        "--exchange-transitions",
        action="store_true",
        help="search alternate crossover order, paired vias and a shared ground stitch",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--guard-cycles",
        type=int,
        choices=range(1, 9),
        default=0,
        help="revisit shared returns with terminal launch protection until no gain",
    )
    mode.add_argument(
        "--fit-shared",
        action="store_true",
        help="refine shared return vias while protecting all owners",
    )
    parser.add_argument(
        "--joint-cycles",
        type=int,
        choices=range(1, 9),
        default=0,
        help="automatically fit neighboring differential pairs sharing a return via",
    )
    parser.add_argument(
        "--refit-transitions",
        action="store_true",
        help="replace fanouts and restore both exact terminal lengths",
    )
    parser.add_argument(
        "--sweep-vias", action="store_true", help="sweep tight via pairs in the first guarded pass"
    )
    args = parser.parse_args()
    if args.sweep_vias and not args.guard_cycles:
        parser.error("--sweep-vias needs --guard-cycles")
    result = run(args)
    print(json.dumps(result))
    return int(bool(result["unresolved"]))


if __name__ == "__main__":
    raise SystemExit(main())
