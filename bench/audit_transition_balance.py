"""Independently walk a routed multilayer board before and after local skew fitting."""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from pathlib import Path

from free_router import (
    corner_exchange,
    freeze,
    ground_review,
    joint_fit,
    pareto_fit,
    transition_check,
    turn_check,
)
from free_router.branch_route import validate
from free_router.copper import pad_trace_contacts
from free_router.model import is_gnd
from free_router.pair_path import channels
from free_router.refine import pair_nets
from free_router.return_balance import _xy
from free_router.si import run_si
from free_router.spacing import octagonal_track_gap, trace
from free_router.via_relief import hole

from .audit_pair_trial import (
    check_distances,
    check_nets,
    digest,
    read,
    reference_maps,
    require,
    verify_files,
)
from .audit_parallel import parallel
from .refine_return_windows import load


def traverse(board, net, terminal, z):
    """Walk the polyline by endpoint identity, integrate barrels at the actual layer switches."""
    pads = board.nets()[net]
    start, end = sorted(pads, key=lambda p: p.comp != terminal)
    lines = [s for s in board.segs if s.net == net]
    adj = defaultdict(list)
    for i, s in enumerate(lines):
        a, c = (s.x1, s.y1), (s.x2, s.y2)
        adj[a].append((i, c))
        adj[c].append((i, a))
    leaves = [pt for pt in adj if len(adj[pt]) == 1]
    require(len(leaves) == 2 and all(len(a) <= 2 for a in adj.values()), "Not a simple path")
    pt = min(leaves, key=lambda p: math.dist(p, (start.x, start.y)))
    contacts = [[], []]
    events = []
    holes = {(v.x, v.y): i for i, v in enumerate(board.vias) if v.net == net}
    length = 0.0
    layer = "Top" if start.through else lines[adj[pt][0][0]].layer
    seen = set()
    while len(seen) < len(lines):
        arms = [a for a in adj[pt] if a[0] not in seen]
        require(len(arms) == 1, "Branch or discontinuity")
        i, dest = arms[0]
        seen.add(i)
        s = lines[i]
        if layer != s.layer:
            require(pt in holes, "Missing transition centre")
            events.append([holes.pop(pt), layer, s.layer, length])
            length += abs(z[layer] - z[s.layer])
            layer = s.layer
        for pad, group in zip((start, end), contacts, strict=True):
            for k in pad_trace_contacts(pad, s):
                xy = (s.x1 + k * (s.x2 - s.x1), s.y1 + k * (s.y2 - s.y1))
                group.append((length + math.dist(pt, xy) * 0.0254, math.dist(xy, (pad.x, pad.y)) * 0.0254))
        length += s.length * 0.0254
        pt = dest
    require(not holes and all(contacts), "Detached contact")
    offset = min(dist - x for x, dist in contacts[0])
    total = min(dist + x for x, dist in contacts[1]) + offset
    if end.through and layer != "Top":
        events.append([end.key, layer, "Top", total - offset])
        total += abs(z[layer] - z["Top"])
    for event in events:
        event[-1] += offset
    return total, events


def pair(board, d, z):
    nets = board.nets()
    common = set.intersection(*({p.comp for p in nets[n]} for n in pair_nets(d)))
    require(common, "No shared component")
    (p, tx), (n, rx) = (traverse(board, leg, min(common), z) for leg in pair_nets(d))
    steps = []
    for a, b in zip(tx, rx, strict=True):
        require(a[1:3] == b[1:3], "Layer asymmetry")
        delta = a[-1] - b[-1]
        steps.append(
            {
                "layers": a[1:3],
                "p": a[0],
                "n": b[0],
                "prefix_p": a[-1],
                "prefix_n": b[-1],
                "forward_mm": abs(delta),
                "reverse_mm": abs((p - n) - delta),
            }
        )
    peak = max((max(s["forward_mm"], s["reverse_mm"]) for s in steps), default=0.0)
    return {"p_mm": p, "n_mm": n, "skew_mm": abs(p - n), "peak_mm": peak, "steps": steps}


def compare(before, after, z, changes, *, coordinated=False):
    pairs = {}
    branches = {}
    for d in before.diff_pairs:
        name = d["name"]
        if any(len(before.nets()[n]) != 2 for n in pair_nets(d)):
            a, b = (validate(t, d, z) for t in (before, after))
            require(abs(a["worst_mm"] - b["worst_mm"]) < 1e-7, "Branch skew changed")
            branches[name] = b["worst_mm"]
            continue
        a, b = (pair(t, d, z) for t in (before, after))
        require(
            all(abs(a[k] - b[k]) < 1e-7 for k in ("p_mm", "n_mm"))
            and b["skew_mm"] <= d["max_skew_mm"] + 1e-7,
            "Changed path lengths",
        )
        for x, y in zip(a["steps"], b["steps"], strict=True):
            require(
                all(x[k] == y[k] for k in ("p", "n", "layers"))
                and all(y[k] <= x[k] + 1e-7 for k in ("forward_mm", "reverse_mm")),
                "Transition regression",
            )
        if coordinated:
            scope = set(pair_nets(d))
            modified = any(x != y and x.net in scope for x, y in zip(before.segs, after.segs, strict=True))
            require(modified == (name in changes), "Unreported coordinated pair")
        else:
            require(
                (a["peak_mm"] - b["peak_mm"] >= 0.005) == (name in changes), "Missing or unreported improvement"
            )
        if name in changes:
            g = changes[name]
            for t, q, field, coverage in (
                (before, a, "before", "old_coverage"),
                (after, b, "after", "coverage"),
            ):
                ref = g[field]
                require(
                    abs(ref["peak_mm"] - q["peak_mm"]) < 1e-7
                    and all(
                        abs(x[k + "_mm"] - y["prefix_" + k]) < 1e-7
                        for x, y in zip(ref["steps"], q["steps"], strict=True)
                        for k in ("p", "n")
                    ),
                    "Path walker disagrees with shortest path",
                )
                require(parallel(t, d) == g[coverage], "Incorrect overlap")
        pairs[name] = [a, b]
    return pairs, branches


def verify(source, dest, routed, zfile, seriesfile):
    proof = read(dest / "report.json")
    log = read(routed / "report.json")
    checkers = {
        "fit-transitions/v1": transition_check,
        "rebuild-transitions/v1": turn_check,
        "exchange-transitions/v1": corner_exchange,
        "joint-fit/v1": joint_fit,
        "pareto-fit/v1": pareto_fit,
    }
    require(
        proof["accepted"] and proof["schema"] in checkers and log["accepted"],
        "Unaccepted result",
    )
    verify_files(proof["inputs"])
    verify_files(proof["outputs"], dest)
    verify_files(proof["outputs"], dest / "trial")
    for f in [zfile, seriesfile, *[source / key for key in proof["outputs"]]]:
        require(proof["inputs"].get(str(f.resolve())) == digest(f), "Wrong source, stack or channel file")
    require(
        all(digest(source / k) == v for k, v in proof["outputs"].items() if k != "tracks.json"),
        "Changed layout or rules",
    )
    physical = dest / "physical"
    checks = freeze.checked_reports(physical, dest / "trial")
    require(
        proof["physical"]["manifest_sha256"] == digest(physical / "report.json")
        and set(checks) == {"raw", "registered", "bodies"}
        and all(not r["unconnectedItems"] and not r["violations"] for r in checks.values()),
        "Frozen DRC failure",
    )
    gap = log["options"]["reference_gap"]
    require(
        gap == proof["reference_gap"]
        and set(log["options"]["locked"]) <= set(proof["locked"]) <= set(proof["plan"]["locked"]),
        "Missing routing constraints",
    )
    before, after = (load(folder, gap) for folder in (source, dest))
    z = read(zfile)
    series = read(seriesfile)
    checker = checkers[proof["schema"]]
    rebuilt = checker.review(before, after, proof["plan"], z, series)
    require(json.loads(json.dumps(rebuilt)) == proof["audit"], "Stale export audit")
    require(
        check_nets(before, after, log, z) == check_nets(before, before, log, z),
        "Power, feed or control regression",
    )
    moves = {
        (a.net, _xy(a)): (b.net, _xy(b))
        for a, b in zip(before.vias, after.vias, strict=True)
        if a != b and not is_gnd(a.net)
    }
    _, a, b = reference_maps(before, run_si(after))
    readings = check_distances(before, after, a, b, moves, {})
    names = {n: d["name"] for d in after.diff_pairs for n in pair_nets(d)}
    peaks = {}
    for r in readings:
        if name := names.get(r["net"]):
            peaks[name] = max(peaks.get(name, 0.0), r["new_mil"])
    groups = {g["pair"]: g for g in proof["plan"]["groups"]}
    pairs, branches = compare(before, after, z, groups, coordinated=checker in (joint_fit, pareto_fit))
    if checker in (joint_fit, pareto_fit):
        for name, gain in proof["audit"]["return_gain_mil"].items():
            actual = sum(r["old_mil"] - r["new_mil"] for r in readings if names.get(r["net"]) == name)
            require(abs(actual - gain) < 1e-7, "Joint return gain mismatch")
    holes = [hole(v) for v in after.vias if not is_gnd(v.net)]
    minimum = min(
        octagonal_track_gap(trace(s), h)
        for s in after.segs
        if s.net in names
        for h in holes
        if names[s.net] != names.get(h.net)
    )
    require(minimum >= gap - 1e-7, "Reference envelope")
    tx = channels(after, series, z)
    require(all(c["accepted"] for c in tx), "Series channel budget")
    result = {
        "sha256": proof["outputs"]["tracks.json"],
        "before": digest(source / "tracks.json"),
        "pairs": pairs,
        "branches": branches,
        "channels": tx,
        "return_peak_mil": peaks,
        "reference_mil": minimum,
        "readings": readings,
        "peak_mm": [max(p[i]["peak_mm"] for p in pairs.values()) for i in (0, 1)],
        "grounds": ground_review.review(after, log["ground_targets"]),
    }
    if checker is pareto_fit:
        from . import transition_comparison

        comparison = transition_comparison.compare((before, after), result)
        require(comparison["status"] == "better", "No measured Pareto improvement")
        result["comparison"] = comparison
    return result


def main():
    args = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "dest", "routed", "layer-z", "channels", "out"):
        args.add_argument("--" + key, type=Path, required=True)
    a = args.parse_args()
    result = verify(a.source, a.dest, a.routed, a.layer_z, a.channels)
    with a.out.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, allow_nan=False)
    print(result["sha256"], result["peak_mm"])


if __name__ == "__main__":
    main()
