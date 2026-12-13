"""Compare the selected geometry to the exact retained strict route."""

import json
from dataclasses import replace
from hashlib import sha256

from free_router.branch_pair import branch_quality
from free_router.bundle_job import tracks
from free_router.copper import CopperGraph, connectivity_report
from free_router.io_easyeda import EASYEDA_LAYER
from free_router.model import Seg, Via, is_gnd
from free_router.pair_path import channels, transition_profile
from free_router.refine import quality
from free_router.si import run_si
from free_router.spacing import octagonal_track_gap, trace
from free_router.via_relief import hole

from .audit_pair_trial import require


def _measure(board, targets, z, series):
    pairs = []
    pads = board.nets()
    for dp in board.diff_pairs:
        if dp["name"] in targets:
            branch = len(pads[dp["p"]]) == 3
            pairs.append((branch_quality if branch else quality)(board, dp, z))
    paths = [p["path"] for p in pairs if "path" in p]
    si = run_si(board)
    tx = channels(board, series, z)
    require(
        len(pairs) == len(targets)
        and paths
        and not si["issues"]
        and not any(item["missing"] for item in si["return_paths"])
        and all(p["symmetric"] for p in paths)
        and all(c["accepted"] for c in tx),
        "Bad pair comparison inputs",
    )
    return dict(
        vias=len(board.vias),
        copper_mm=0.0254 * sum(s.length for s in board.segs),
        transitions=sum(len(p[k]["transitions"]) for k in ("p", "n") for p in paths),
        differential_mm=sum(p[k]["mm"] for k in ("p", "n") for p in paths),
        return_mil=max((r["nearest_mil"] or 0 for r in si["return_paths"]), default=0),
        point_mm=max(p["skew_mm"] for p in paths),
        branch_mm=max((p["worst_mm"] for p in pairs if "paths" in p), default=0),
        series_mm=max((c["skew_mm"] for c in tx), default=0),
        accumulated_mm=max(transition_profile(board, p, z)["peak_mm"] for p in paths),
        layer_mm=max(p["layer_mismatch_mm"] for p in pairs),
        uncoupled_mm=sum(p["uncoupled_mid_mm"] for p in pairs),
        unpaired=sum(p["unpaired_vias"] for p in pairs),
    )


def review(board, report, z, series):
    data = report.get("strict_copper")
    decision = report.get("reference_search") or {}
    if decision.get("mode") != "compared":
        require(data is None, "Unexpected strict copper")
        return
    comparison = decision["comparison"]
    digest = sha256(
        json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    ).hexdigest()
    require(data and digest == comparison["strict_sha256"], "Wrong strict candidate digest")
    other = replace(
        board,
        segs=[Seg(row[0], EASYEDA_LAYER[row[1]], *row[2:]) for row in data["lines"]],
        vias=[Via(*row) for row in data["vias"]],
    )
    require(
        tracks(other) == data and not any(connectivity_report(other, CopperGraph(other)).values()),
        "Disconnected strict route",
    )
    gap = report["options"]["reference_gap"]
    nets = {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")}
    holes = [hole(v) for v in other.vias if not is_gnd(v.net)]
    for s in other.segs:
        if s.net in nets:
            line = trace(s)
            require(
                all(
                    nets[s.net] == nets.get(v.net) or octagonal_track_gap(line, v) >= gap - 1e-7
                    for v in holes
                ),
                "Strict candidate missed reference goal",
            )
    old, new = [_measure(state, report["targets"], z, series) for state in (other, board)]
    for key, actual in (("strict", old), ("selected", new)):
        record = comparison[key]
        require(
            record.keys() == actual.keys() and all(abs(v - record[k]) <= 1e-6 for k, v in actual.items()),
            "Wrong comparison metrics",
        )
    require(
        all(new[k] <= old[k] + 1e-6 for k in old)
        and (new["vias"] < old["vias"] or new["copper_mm"] <= old["copper_mm"] - 0.1),
        "Route comparison did not improve",
    )
    return other
