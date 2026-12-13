"""Verify an automatic paired bend fit against the actual before/after copper."""

from __future__ import annotations

from collections import defaultdict

from free_router import (
    explicit_graph,
    ground_review,
    link_job,
    mirrored_link,
    parallel_fit,
)
from free_router.branch_route import safe_drills, validate
from free_router.control_maze import protected
from free_router.copper import CopperGraph, connectivity_report
from free_router.model import is_gnd
from free_router.pair_path import channels, transition_profile
from free_router.phase import _ends
from free_router.refine import pair_nets, quality
from free_router.route_pairs import _check_copper
from free_router.si import run_si
from free_router.spacing import (
    Shape,
    SpacingIndex,
    explicit_copper,
    octagonal_track_gap,
    separation,
    trace,
)
from free_router.via_contacts import audit
from free_router.via_relief import hole, inside

from .audit_layer_fit import _projection
from .audit_pair_trial import check_distances, check_nets, reference_maps, require


def parallel(board, d):
    """Independent projection. Reject multiple counting, in either direction."""
    pitch = d["width_mil"] + d["gap_mil"]
    p, n = ([s for s in board.segs if s.net == net] for net in pair_nets(d))
    totals = []
    for a, b in ((p, n), (n, p)):
        totals.append(
            sum(
                span[1]
                for s in a
                for t in b
                if s.layer == t.layer and (span := _projection(s, t)) and abs(span[0] - pitch) <= 0.5
            )
            * 0.0254
        )
    measurement = parallel_fit.measure(board, d)
    require(
        max(abs(measurement[k]["parallel_mm"] - m) for k, m in zip(("p", "n"), totals, strict=True)) < 1e-7,
        "Overlapping projection intervals",
    )
    return measurement


def _anchors(board, names):
    """Distances from all real contacts and junctions to the next fixed vertices."""
    adjacency = defaultdict(list)
    landings = {(v.net, (v.x, v.y)) for v in board.vias if v.net in names}
    pads = [o for o in explicit_copper(board) if o.net in names and o.kind.endswith("Pad")]
    touches = set()
    for i, s in enumerate(board.segs):
        if s.net not in names:
            continue
        a, b = _ends(s)
        for x, y in ((a, b), (b, a)):
            adjacency[s.net, s.layer, x].append((i, y, s.length))
        for pad in pads:
            if pad.net != s.net or pad.layer not in ("*", s.layer) or separation(pad, trace(s)) > 1e-7:
                continue
            touches.add((i, pad.owner))
            for x in (a, b):
                if separation(pad, Shape(s.net, s.layer, (x,), s.w / 2, s.net)) < 0.05:
                    landings.add((s.net, x))
    anchors = {k for k, v in adjacency.items() if len(v) != 2 or (k[0], k[2]) in landings}
    covered = set()
    spans = {}
    for start in sorted(anchors):
        net, layer, _ = start
        for i, pt, length in adjacency[start]:
            if i in covered:
                continue
            walked = []
            while True:
                require(i not in covered, "Loop or branch shortcut")
                covered.add(i)
                walked.append(i)
                key = net, layer, pt
                if key in anchors:
                    break
                i, pt, step = next(e for e in adjacency[key] if e[0] != i)
                length += step
            spans[start, key, tuple(walked)] = length
    require(len(covered) == sum(s.net in names for s in board.segs), "Missing anchored path")
    return spans, touches


def verify(before, after, plan, locked=()):
    require(
        before.vias == after.vias
        and len(before.segs) == len(after.segs)
        and before.diff_pairs == after.diff_pairs,
        "Changed vias, segment count or pair contract",
    )
    decisions = {g["pair"]: g for g in plan["groups"]}
    require(len(decisions) == len(plan["groups"]) > 0, "Missing or duplicate changes")
    selected = [d for d in before.diff_pairs if d["name"] in decisions]
    gaps = {n: d["gap_mil"] for d in selected for n in pair_nets(d)}
    names = set(gaps)
    require(
        len(selected) == len(decisions)
        and len(names) == 2 * len(decisions)
        and not names.intersection(protected(before) | set(locked)),
        "Invalid edit scope",
    )
    changed = {i for i, (s, t) in enumerate(zip(before.segs, after.segs, strict=True)) if s != t}
    require(changed == {i for g in decisions.values() for i in g["segments"]}, "Unreported edits")
    ix = SpacingIndex(after, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    motion = 0.0
    for i in changed:
        s, t = before.segs[i], after.segs[i]
        require(
            s.net in names
            and s.net == t.net
            and s.layer == t.layer
            and s.w == t.w
            and s.arc == t.arc < 0
            and s.scale == t.scale == 1
            and t.length >= min(s.length, s.w) - 1e-6,
            "Trace or layer changed",
        )
        a, b = s.x2 - s.x1, s.y2 - s.y1
        u, v = t.x2 - t.x1, t.y2 - t.y1
        require(a * u + b * v > 0 and abs(a * v - b * u) <= 1e-6 * s.length, "Slope change")
        motion = max(
            motion,
            *(max(abs(p[0] - q[0]), abs(p[1] - q[1])) for p, q in zip(_ends(s), _ends(t), strict=True)),
        )
        require(inside(after, trace(t)) and not ix.blocker(trace(t), gaps[t.net]), "Clearance violation")
    require(motion <= plan["reach_mil"] + 1e-6, "Movement limit")
    first, contacts = _anchors(before, names)
    last, final = _anchors(after, names)
    require(first.keys() == last.keys() and contacts == final, "Changed electrical anchors or pad contacts")
    delta = max(abs(first[k] - last[k]) for k in first) * 0.0254
    require(delta < 1e-7, "Changed anchored length")
    _check_copper(after, names, branched=True)
    require(not any(connectivity_report(after, CopperGraph(after)).values()), "Connectivity")
    changes = {}
    for d in selected:
        record = decisions[d["name"]]
        old, new = (parallel(q, d) for q in (before, after))
        require(
            old == record["before"]
            and new == record["after"]
            and sorted(record["segments"])
            == sorted(i for i in changed if before.segs[i].net in pair_nets(d)),
            "Different pair or measured projection",
        )
        for k in ("p", "n"):
            require(
                abs(new[k]["mm"] - old[k]["mm"]) < 1e-7
                and new[k]["parallel_mm"] - old[k]["parallel_mm"] >= 0.01
                and all(new[k][f] >= old[k][f] - 1e-7 for f in ("near_mm", "within_two_pitches_mm")),
                "Length or geometric coverage regression",
            )
        changes[d["name"]] = [min(q[leg]["parallel_mm"] for leg in ("p", "n")) for q in (old, new)]
    si = run_si(after)
    prev, a, b = reference_maps(before, si)
    require(not prev["issues"] and not si["issues"] and parallel_fit._si_ok(prev, si), "SI regression")
    readings = check_distances(before, after, a, b, {}, {})
    return {
        "spans": len(last),
        "max_span_change_mm": delta,
        "max_axis_move_mil": motion,
        "changed_segments": len(changed),
        "parallel_mm": changes,
        "gain_mm": sum(b - a for a, b in changes.values()),
        "contacts": len(contacts),
        "vias": len(after.vias),
        "nets": len(after.nets()),
        "readings": readings,
        "pairs": [[r["p"], r["n"], r["uncoupled_mid_mm"]] for r in si["diff_pairs"]],
    }


def check_hub(before, after, log, z):
    checks = check_nets(before, after, log, z)
    require(checks == check_nets(before, before, log, z), "Changed supplies or controls")
    dp_nets = {n: d["name"] for d in before.diff_pairs for n in pair_nets(d)}
    explicit_graph.review(after, set(log["signal_targets"]) | set(dp_nets))
    contacts = audit(after)
    require(contacts == audit(before), "Via contacts changed")
    pairs = {}
    branches = {}
    for d in before.diff_pairs:
        if any(len(before.nets()[n]) != 2 for n in pair_nets(d)):
            a, b = (validate(t, d, z) for t in (before, after))
            require(abs(a["worst_mm"] - b["worst_mm"]) < 1e-7, "Branch regression")
            branches[d["name"]] = b["worst_mm"]
            continue
        old, new = (quality(t, d, z)["path"] for t in (before, after))
        require(
            old["symmetric"]
            and new["symmetric"]
            and all(
                old[k]["transitions"] == new[k]["transitions"] and abs(old[k]["mm"] - new[k]["mm"]) < 1e-7
                for k in ("p", "n")
            )
            and new["skew_mm"] <= d["max_skew_mm"] + 1e-7,
            "Changed physical path",
        )
        first, last = (transition_profile(t, p, z)["steps"] for t, p in ((before, old), (after, new)))
        require(
            all(
                abs(x[key] - y[key]) < 1e-7
                for x, y in zip(first, last, strict=True)
                for key in ("forward_mm", "reverse_mm")
            ),
            "Changed accumulated skew",
        )
        pairs[d["name"]] = new["skew_mm"]
    tx = channels(after, log["inferred_channels"], z)
    require(all(q["accepted"] for q in tx), "TX skew")
    holes = [hole(v) for v in after.vias if not is_gnd(v.net)]
    gap = min(
        octagonal_track_gap(trace(s), v)
        for s in after.segs
        if s.net in dp_nets
        for v in holes
        if dp_nets[s.net] != dp_nets.get(v.net)
    )
    require(gap + 1e-7 >= log["options"]["reference_gap"], "Reference clearance")
    return {
        "skew_mm": pairs,
        "branches_mm": branches,
        "channels": tx,
        "reference_mil": gap,
        "drill_overlap": contacts["smd_drill_overlap"],
        "drills": safe_drills(after, after.vias),
        "grounds": ground_review.review(after, log["ground_targets"]),
    }


def check_link(before, after, hole_gap):
    link = mirrored_link.discover(before)
    a, b = (link_job.electrical(t, link, hole_gap) for t in (before, after))
    old, new = (r["link"]["centrelines"] for r in (a, b))
    require(
        len(new) == 2
        and all(
            abs(x[k][f] - y[k][f]) < 1e-7 and x[k]["terminal"] == y[k]["terminal"]
            for x, y in zip(old, new, strict=True)
            for k in ("p", "n")
            for f in ("host_mm", "outer_mm", "total_mm")
        ),
        "Changed orientation lengths",
    )
    require(a["returns"] == b["returns"] and a["drills"] == b["drills"], "Changed cross-reference or drills")
    return {"centrelines": new, "drills": b["drills"], "returns": b["returns"]}
