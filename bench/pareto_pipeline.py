"""Continue a verified benchmark using two Pareto searches and compare with the original."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path

from free_router.cli import main as route
from free_router.pair_job import _encode

from . import audit_launch, audit_transition_balance, transition_comparison
from .audit_pair_trial import digest, read, require
from .refine_return_windows import load
from .transition_view import _join
from .verify_transition_pipeline import checkpoint


def _check_parent(root, selection):
    name = selection["selected"]
    require(
        name not in ("", ".", "..")
        and Path(name).name == name
        and not selection["unresolved"],
        "Invalid parent",
    )
    parent = root / name
    require(
        checkpoint(parent)["files"]["tracks.json"] == selection["sha256"],
        "Stale parent selection",
    )
    require(
        checkpoint(root / "routed")["files"]["tracks.json"] == selection["baseline"],
        "Stale routed baseline",
    )
    guard = read(root / "review.json").get("return_guard") or {}
    limits = {row["pair"]: row["strict_mil"] for row in guard.get("groups", [])}
    require(limits == selection["guard_limits_mil"], "Changed return limits")
    return parent


def _advance(args, parent, routed, source, reviews, stage, limits):
    root = args.out
    target = root / stage
    report = read(parent / "report.json")
    gap = report["reference_gap"]
    locked = report["locked"]
    extra = ["--plane-aware", "--reach", "5"] if stage == "guard" else []
    cmd = [
        "pareto-fit",
        *extra,
        "--work",
        str(parent),
        "--out",
        str(target),
        "--layer-z",
        str(args.layer_z),
        "--channels",
        str(args.channels),
        "--reference-gap",
        str(gap),
        "--check-clearance",
        *map(str, args.check_clearance),
    ]
    for net in locked:
        cmd += ["--lock-net", net]
    # No-gain passes do not publish a directory. Re-evaluate them in memory.
    if args.verify and not target.is_dir():
        from free_router import pareto_fit

        board = load(parent, gap)
        _, plan = pareto_fit.optimize(
            board,
            read(args.layer_z),
            read(args.channels),
            locked=locked,
            reach=5 if extra else 18,
            plane_aware=bool(extra),
        )
        require(not plan["groups"], "Missing verified stage")
        return {"accepted": False, "reason": "No verified gain"}
    if args.verify:
        cmd.append("--verify")
    if route(cmd):
        return {"accepted": False, "reason": "No verified gain"}
    audit = audit_transition_balance.verify(
        parent, target, routed, args.layer_z, args.channels
    )
    require(
        all(audit["return_peak_mil"][k] <= cap + 1e-7 for k, cap in limits.items()),
        "Lost return guard",
    )
    launch = audit_launch.review(parent, target, read(target / "report.json"))
    merged = _join([*reviews, audit])
    comparison = transition_comparison.compare(
        [load(p, gap) for p in (source, target)], merged
    )
    require(comparison["status"] == "better", "Cumulative regression")
    _record(root / f"{stage}-audit.json", audit, args.verify)
    reviews.append(audit)
    return {
        "accepted": True,
        "parent_sha256": audit["before"],
        "sha256": audit["sha256"],
        "first_contact": launch,
        "comparison": comparison,
        "return_peak_mil": audit["return_peak_mil"],
    }


def _record(path, value, verify):
    if verify:
        require(
            read(path) == json.loads(_encode(value)), f"Stale evidence in {path.name}"
        )
    else:
        with path.open("xb") as f:
            f.write(_encode(value))


def run(args):
    seed = read(args.selection)
    cold = args.selection.parent
    parent = source = _check_parent(cold, seed)
    inputs = read(source / "report.json")["inputs"]
    require(
        all(
            inputs.get(str(p.resolve())) == digest(p)
            for p in (args.layer_z, args.channels, *args.check_clearance)
        ),
        "Changed stack, channel contract or DRC engine",
    )
    original = digest(source / "tracks.json")
    require(original == seed["sha256"], "Changed parent")
    if not args.verify:
        args.out.mkdir(parents=True)
    result = {
        "source_sha256": original,
        "selected": str(parent.resolve()),
        "sha256": original,
        "stages": {},
    }
    reviews = []
    for stage in ("main", "guard"):
        try:
            step = _advance(
                args,
                parent,
                cold / "routed",
                source,
                reviews,
                stage,
                seed["guard_limits_mil"],
            )
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            if args.verify:
                raise
            step = {"accepted": False, "reason": str(exc)}
        require(digest(parent / "tracks.json") == result["sha256"], "Unsafe fallback")
        result["stages"][stage] = step
        if step["accepted"]:
            require(step["parent_sha256"] == result["sha256"], "Broken stage chain")
            parent = args.out / stage
            result.update(selected=str(parent.resolve()), sha256=step["sha256"])
        elif step["reason"] != "No verified gain":
            break
    require(
        digest(source / "tracks.json") == original and read(args.selection) == seed,
        "Changed source",
    )
    _record(args.out / "selection.json", result, args.verify)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("selection", "layer-z", "channels", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--check-clearance", type=Path, nargs=2, required=True)
    parser.add_argument("--verify", action="store_true")
    a = parser.parse_args()
    result = run(a)
    print(result["selected"], result["sha256"])
    return int(
        any(
            not s["accepted"] and s.get("reason") != "No verified gain"
            for s in result["stages"].values()
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
