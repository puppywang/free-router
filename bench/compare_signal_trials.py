"""Compare independently audited signal retries and mirrored-pair costs on the same input."""

import argparse
import json
from collections import Counter
from pathlib import Path

from free_router.io_easyeda import load_workdir
from free_router.model import is_gnd
from free_router.pair_path import transition_profile
from free_router.spacing import octagonal_track_gap, trace
from free_router.via_relief import hole

from .audit_pair_trial import digest, read, require, verify_files
from .trial_view import payload


def _work(report):
    logs = [
        s
        for s in report["signal_searches"]
        if "round" in s and "reserved" in s and not {"distribution", "feed", "planar", "rail"}.intersection(s)
    ]
    return dict(
        searches=len(logs),
        initial_checks=sum(s["checks"] for s in logs if not s["round"]),
        retry_checks=sum(s["checks"] for s in logs if s["round"]),
        exchange_checks=sum(
            a["checks"]
            for s in logs
            for a in s.get("stitch_attempts", s.get("stitch_exchange", {}).get("attempts", []))
        ),
        retries=[
            dict(
                net=s["name"],
                candidates=s.get("path_cut", {}).get("candidates", s["rollback"]),
                released=s["rollback"],
                retained=s.get("retained", []),
            )
            for s in logs
            if "rollback" in s
        ],
    )


def _octagonal(board, reference):
    """Extra full-board screen using the router's conservative corner envelope."""
    groups = {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")}
    vias = [hole(v) for v in board.vias if not is_gnd(v.net)]
    lines = [trace(s) for s in board.segs if s.net in groups]
    worst = {}
    for wire in lines:
        for via in vias:
            if groups[wire.net] == groups.get(via.net):
                continue
            key = wire.net, via.net
            distance = octagonal_track_gap(wire, via)
            if key not in worst or distance < worst[key][0]:
                worst[key] = (distance, via.points[0], wire.layer)
    ranked = sorted((distance, n, m, pt, k) for (n, m), (distance, pt, k) in worst.items())
    return dict(
        minimum_mil=ranked[0] if ranked else None,
        below_reference=[r for r in ranked if r[0] < reference - 1e-6],
    )


def _copper(board):
    # Insertion order changes when the retry keeps more completed nets.
    # Preserve multiplicity, orientation, width, drill size and layer.
    return Counter((v.net, type(v).__name__, tuple(vars(v).items())) for v in board.segs + board.vias)


def _profiles(board, audit, layer_z, hashes):
    if layer_z is None:
        return {}
    require(digest(layer_z) in hashes.values(), "Layer heights do not match the routed board")
    z = read(layer_z)
    profiles = {}
    for name, row in audit["pairs"].items():
        path = row["path"]
        if not path["via_separations_mil"]:
            continue
        data = transition_profile(board, path, z)
        steps = [s for s, t in zip(data["steps"], path["p"]["transitions"], strict=True) if t["kind"] == "via"]
        profiles[name] = dict(steps=steps, peak_mm=max(max(s["forward_mm"], s["reverse_mm"]) for s in steps))
    return dict(
        via_profiles=profiles,
        max_via_skew_mm=max((p["peak_mm"] for p in profiles.values()), default=None),
        measured_via_pairs=sum(len(p["steps"]) for p in profiles.values()),
    )


def compare(trials, labels=None, layer_z=None):
    require(len(trials) >= 2, "Supply at least two audited trials")
    if labels is None:
        labels = [folder.name for folder, _ in trials]
    require(len(labels) == len(trials) and all(labels), "Provide one nonempty label per trial")
    entries = {}
    source = reference = None
    for label, (folder, review) in zip(labels, trials, strict=True):
        report = read(folder / "report.json")
        audit = read(review)
        view = payload(folder, audit)
        require(label not in entries, "Duplicate trial name")
        require(report["inputs"], "Missing input hashes")
        verify_files(report["inputs"])
        inputs = sorted((Path(k).name, v) for k, v in report["inputs"].items())
        board = load_workdir(folder)
        copper = _copper(board)
        if source is None:
            source, reference = inputs, copper
        require(source == inputs, "Different trial inputs")
        changed = {k[0] for k in (reference.keys() | copper.keys()) if reference[k] != copper[k]}
        pairs = {p["name"]: p for p in report["pairs"]}
        branches = {}
        for key, value in audit["branches"].items():
            row = pairs[key]
            branches[key] = dict(
                skew_mm=value["skew_mm"],
                worst_mm=value["worst_mm"],
                planar_mm=value["planar_total_skew_mm"],
                layer_mismatch_mm=value["layer_mismatch_mm"],
                unpaired_vias=value["unpaired_vias"],
                uncoupled_mid_mm=value["uncoupled_mid_mm"],
                wire_mm=sum(s.length for s in board.segs if s.net in row["nets"]) * 0.0254,
                excursions=row.get("tune", {}).get("tuning", {}).get("excursions", 0),
            )
        entries[label] = dict(
            copper_sha256=view["sha"],
            review_sha256=digest(review),
            changed_nets_vs_first=sorted(changed),
            options=report["options"],
            moved=[m["ref"] for m in view["moves"]],
            signal_stage=_work(report),
            lines=len(board.segs),
            vias=len(board.vias),
            checks=view["checks"],
            issues=len(audit["issues"]),
            branches=branches,
            max_point_skew_mm=audit["max_skew_mm"],
            point_layers=view["layer_lengths"],
            point_layer_total_mm=sum(p["mismatch_mm"] for p in view["layer_lengths"].values()),
            fitted_pairs=(audit.get("layer_fit") or {}).get("lengths", []),
            transferred_pairs=(audit.get("transition_fit") or {}).get("lengths", []),
            balanced_pairs=(audit.get("prefix_fit") or {}).get("lengths", []),
            **_profiles(board, audit, layer_z, report["inputs"]),
            total_wire_mm=sum(s.length for s in board.segs) * 0.0254,
            max_channel_skew_mm=max((c["skew_mm"] for c in audit["channels"]), default=None),
            nearest_return_max_mil=max(
                (c["nearest_mil"] for c in audit["returns"] if c["nearest_mil"] is not None), default=None
            ),
            missing_returns=sum(c["missing"] for c in audit["returns"]),
            closest_track_via_mil=audit.get("minimum_track_to_unrelated_non_ground_via_mil"),
            octagonal_reference=_octagonal(board, report["options"]["reference_gap"]),
            ground_repair_checks=sum(item["checks"] for item in report.get("ground_repairs", [])),
            refit_checks=report.get("pocket_refit", {}).get("checks", 0),
            comparison=audit.get("layout_comparison"),
        )
    return dict(baseline=labels[0], inputs=source, trials=entries)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trial", nargs=2, type=Path, metavar=("ROUTED", "REVIEW"), action="append", required=True)
    p.add_argument("--label", action="append", help="optional unique display label per trial, in order")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--layer-z", type=Path, help="measure accumulated skew at every point-to-point via pair")
    args = p.parse_args()
    data = compare(args.trial, args.label, args.layer_z)
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
