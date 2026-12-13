"""Continue a checked cold benchmark with shared-return optimization, leaving its selection intact."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from free_router.pair_job import _encode

from .audit_pair_trial import digest, read, require
from .audit_transition_balance import verify
from .route_with_returns import _advance, _guard_cycles, guard_stages
from .verify_transition_pipeline import (
    _guards,
    _joint_selection,
    _selection,
    checkpoint,
)


def _prefix(args):
    """Accept only the original verified pre-guard state and its recorded limits."""
    root = args.out
    require(
        args.guard_cycles and not (root / "selection.json").exists(),
        "Expected interrupted guard run",
    )
    chosen = read(root / "prefix-selection.json")
    audit = read(root / "review.json")
    guard = audit.get("return_guard") or {}
    limits = {g["pair"]: g["strict_mil"] for g in guard.get("groups", [])}
    require(
        chosen["baseline"] == audit["sha256"] == checkpoint(root / "routed")["files"]["tracks.json"]
        and chosen["guard_limits_mil"] == limits
        and all(chosen["measured_mil"][n] <= cap + 1e-7 for n, cap in limits.items()),
        "Stale baseline or guard limits",
    )
    return chosen


def run(args):
    root = args.out
    resume = getattr(args, "from_prefix", False)
    require(not resume or args.guard_cycles, "Prefix recovery needs guard cycles")
    refit = getattr(args, "refit_transitions", False)
    if refit:
        names = ["refitted"]
        chosen = _selection(
            root, (root / "guarded-selection.json").exists(), guarded=True
        )
        if (root / "coupled-selection.json").exists():
            tried = _guards(read(root / "coupled-selection.json"), joint=True)
            require(tried, "Missing joint history")
            chosen = _joint_selection(
                root, chosen, retry=len(tried) > 1 and (root / f"{tried[-1]}-selection.json").exists()
            )
        guards = [*_guards(chosen), *_guards(chosen, joint=True)]
    elif args.retry_joint:
        chosen = _joint_selection(root, _selection(root, True, guarded=True))
        tried = _guards(chosen, joint=True)
        require(not chosen[tried[-1]]["accepted"], "No stopped joint stage")
        guards = [*_guards(chosen), *tried[:-1]]
        names = guard_stages(chosen["joint_cycles"], joint=True)[len(tried) - 1 :]
    elif args.joint_cycles:
        names = guard_stages(args.joint_cycles, joint=True)
        chosen = _selection(root, True, guarded=True)
        guards = _guards(chosen)
    else:
        names = guard_stages(args.guard_cycles) if args.guard_cycles else ["shared"]
        chosen = _prefix(args) if resume else read(root / "selection.json")
        guards = []
    dest = root / f"{names[0]}-selection.json"
    name = chosen["selected"]
    require(
        not chosen["unresolved"]
        and name in (guards or ["balanced", "exchanged", "reconstructed"]),
        "Expected a verified transition stage",
    )
    require(
        "shared_returns" not in chosen
        and (refit or args.retry_joint or "joint_cycles" not in chosen)
        and "refitted" not in chosen
        and (guards or "guard_cycles" not in chosen)
        and not dest.exists()
        and all(
            not (root / n).exists() and not (root / f"{n}-audit.json").exists()
            for n in names
        ),
        "Shared pass already attempted",
    )
    parent = root / name
    key = {
        "balanced": "transition_balance",
        "exchanged": "exchange",
        "reconstructed": "reconstruction",
        **{n: n for n in guards},
    }[name]
    step = chosen[key]
    require(
        step["accepted"]
        and step["parent"]
        in ("parallel", "balanced", "exchanged", "reconstructed", *guards),
        "Wrong parent",
    )
    require(
        checkpoint(parent)["files"]["tracks.json"] == chosen["sha256"],
        "Stale selection",
    )
    check = verify(
        root / step["parent"], parent, root / "routed", args.layer_z, args.channels
    )
    require(
        check["before"] == step["parent_sha256"]
        and check["return_peak_mil"] == chosen["measured_mil"]
        and check["peak_mm"] == step["peak_mm"]
        and json.loads(json.dumps(check)) == read(root / f"{name}-audit.json"),
        "Stale transition audit",
    )
    report = read(parent / "report.json")
    if resume:
        require(
            all(
                report["inputs"].get(str(path.resolve())) == digest(path)
                for path in (args.layer_z, args.channels, *args.check_clearance)
            ),
            "Changed stack, channel contract or DRC engine",
        )
        # Publish the verified parent separately for normal joint/refit replay.
        with (root / "selection.json").open("xb") as f:
            f.write(_encode(chosen))
    args.reference_gap = report["reference_gap"]
    args.lock_net = report["locked"]
    if refit or args.retry_joint:
        for stage in names:
            _advance(args, chosen, stage, stage)
            if not chosen[stage]["accepted"]:
                break
    elif args.joint_cycles:
        _guard_cycles(args, chosen, joint=True)
    elif args.guard_cycles:
        _guard_cycles(args, chosen)
    else:
        _advance(args, chosen, "shared", "shared_returns")
    with dest.open("xb") as f:
        f.write(_encode(chosen))
    return chosen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cold", dest="out", type=Path, required=True)
    for k in ("layer-z", "channels"):
        parser.add_argument("--" + k, type=Path, required=True)
    parser.add_argument("--check-clearance", type=Path, nargs=2, required=True)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--guard-cycles", type=int, choices=range(1, 9), default=0)
    modes.add_argument("--joint-cycles", type=int, choices=range(1, 9), default=0)
    modes.add_argument(
        "--retry-joint", action="store_true", help="retry an unexported joint stage"
    )
    modes.add_argument(
        "--refit-transitions",
        action="store_true",
        help="refit fanouts on a checked selection",
    )
    parser.add_argument("--from-prefix", action="store_true", help="resume before the first guard export")
    parser.add_argument("--sweep-vias", action="store_true", help="try alternate via separation directions")
    args = parser.parse_args()
    if (args.from_prefix or args.sweep_vias) and not args.guard_cycles:
        parser.error("--from-prefix and --sweep-vias require --guard-cycles")
    if args.refit_transitions:
        stage = "refitted"
    elif args.retry_joint:
        stage = _guards(read(args.out / "coupled-selection.json"), joint=True)[-1]
    else:
        stage = (
            "coupled"
            if args.joint_cycles
            else "guarded"
            if args.guard_cycles
            else "shared_returns"
        )
    result = run(args)
    print(json.dumps(result))
    return int(not result[stage]["accepted"])


if __name__ == "__main__":
    raise SystemExit(main())
