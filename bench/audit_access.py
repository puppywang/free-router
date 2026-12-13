"""Recompute off-grid via clearance and the conflicts behind a plane exit repair."""

from __future__ import annotations

import math
from dataclasses import replace

from free_router.control_maze import eligible
from free_router.model import Seg, Via, is_gnd
from free_router.signal_maze import _paths, rules
from free_router.spacing import SpacingIndex, octagonal_track_gap, trace
from free_router.via_relief import hole


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pocket(board, entry, options, *, construction=None):
    event = entry["track_pocket"]
    name = entry["name"]
    keys = {p.key for p in board.nets()[name]}
    _require(
        options.get("track_pockets")
        and not entry["reserved"]
        and 0 < entry["checks"] <= options["budget"]
        and len(event["constraints"]) == 3
        and len(keys) >= 3
        and event["pin"] != event["destination"]
        and {event["pin"], event["destination"]} <= keys,
        "Invalid track pocket",
    )
    pt = tuple(event["site"])
    via = Via(name, *pt, *event["size"])
    _require(
        not options.get("via_size") or tuple(options["via_size"]) == tuple(event["size"]),
        "Unexpected pocket diameter",
    )
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    # The three supporting edges are historical. Retained copper below
    # must still pass the final requested clearance, not the construction grid.
    support = index if construction is None else SpacingIndex(construction)
    obj = hole(via)
    gap = rules(board, name)[1]
    has_via = retained = board.vias.count(via) == 1
    axes = []
    margins = []
    for edge in event["constraints"]:
        a, b = map(tuple, edge["points"])
        wire = Seg(edge["net"], edge["layer"], *a, *b, edge["width"])
        _require(wire.net != name and wire.length > 0 and wire.w > 0, "Invalid supporting trace")
        retained = retained and (
            wire in board.segs or replace(wire, x1=b[0], y1=b[1], x2=a[0], y2=a[1]) in board.segs
        )
        # Project the finite segment on eight signed axes. Require the active
        # separating axis to be normal to the segment, including at its ends.
        projections = []
        for k in range(8):
            angle = k * math.pi / 4
            distances = [(pt[0] - x) * math.cos(angle) + (pt[1] - y) * math.sin(angle) for x, y in (a, b)]
            projections.append((min(distances), abs(distances[0] - distances[1]), k))
        best = max(p[0] for p in projections)
        normal = [k for value, span, k in projections if best - value < 1e-6 and span < 1e-6]
        _require(len(normal) == 1, "Inactive pocket support")
        axes.extend(normal)
        required = support.required(obj, trace(wire), gap)
        margin = best - (via.d + wire.w) / 2 - required
        _require(
            abs(edge["required"] - required) < 1e-7 and margin >= -1e-7 and abs(margin - edge["slack"]) < 1e-6,
            "Incorrect track clearance",
        )
        margins.append(margin)
    axes.sort()
    _require(
        max(margins) - min(margins) < 2e-5
        and sorted((j - i) % 8 for i, j in zip(axes, axes[1:] + axes[:1])) == [2, 3, 3],
        "Unbounded or off-centre pocket",
    )
    final = []
    if has_via:
        _require(not index.blocker(obj, gap), "Obstructed final pocket")
        for s in board.segs:
            if s.net == name:
                continue
            wire = trace(s)
            required = index.required(obj, wire, gap)
            actual = octagonal_track_gap(obj, wire)
            if actual <= required + via.d / 2:
                final.append(
                    dict(net=s.net, layer=s.layer, gap=actual, required=required, slack=actual - required)
                )
        final.sort(key=lambda h: h["slack"])
    return dict(
        event,
        signal=name,
        retained=retained,
        via_retained=has_via,
        final_tracks=final,
        minimum_margin_mil=min(margins),
        checks=entry["checks"],
    )


def plane_repair(board, report, proof, initial, ordinary, z):
    opts = report["options"]
    g = proof["ground"]
    victims = set(proof["order"])
    old = [Seg(**s) for s in proof["removed"]]
    lines = [Seg(**s) for s in proof["lines"]]
    vias = [Via(**v) for v in proof["vias"]]
    _require(
        opts["path_retry"]
        and opts["selective_retry"]
        and opts["signal_retries"] > 0
        and 0 < proof["preview_checks"] < proof["checks"]
        and 0 <= proof["prior_checks"] <= opts["budget"] - proof["checks"]
        and is_gnd(g)
        and g in report["ground_targets"]
        and 1 <= len(victims) == len(proof["order"]) <= 2
        and victims == {s.net for s in old}
        and victims <= set(ordinary) & eligible(board, opts["locked"])
        and not any(s.net in victims for s in initial.segs + initial.vias + board.vias),
        "Invalid ground exchange",
    )
    _require(
        lines
        and proof["pins"]
        and all(s.net == g and s in board.segs for s in lines)
        and all(v.net == g and v in board.vias for v in vias),
        "Missing plane exit",
    )
    state = next(s for s in report["ground_searches"] if s["name"] == g)
    _require(state["checks"] == proof["prior_checks"] + proof["checks"], "Invalid plane exit budget")
    starts = {tuple(trace(s).points[0]) for s in lines}
    ends = {tuple(trace(s).points[1]) for s in lines}
    launches = state["launches"]
    _require(
        all(
            key in launches
            and board.pad(key).net == g
            and any(math.dist((board.pad(key).x, board.pad(key).y), pt) <= 0.101 for pt in starts)
            and tuple(launches[key]["at"]) in ends
            for key in proof["pins"]
        ),
        "Different plane exit terminals",
    )
    test = replace(board, comps={}, segs=old, vias=[])
    index = SpacingIndex(test, octagonal_tracks=True, octagonal_vias=True)
    blocked = {
        hit.net
        for shape in [*map(trace, lines), *map(hole, vias)]
        for hit in index.blockers(shape, rules(board, g)[1])
    }
    _require(blocked == victims, "Unverified ground blockers")
    prior = replace(
        board,
        segs=old + [s for s in board.segs if s.net not in victims and s not in lines],
        vias=[v for v in board.vias if v not in vias],
    )
    nets = board.nets()
    lengths = {}
    for name in sorted(victims):
        _require(
            len(nets[name]) == 2
            and all(
                s.w == rules(board, name)[0] and s.layer in rules(board, name)[2] for s in old if s.net == name
            ),
            "Not a movable planar signal",
        )
        (path,) = _paths(prior, board, name, z, opts["growth"])
        _require("before_mm" in path and path["vias"] == 0, "Unverified previous plane obstruction")
        lengths[name] = [path["before_mm"], path["mm"]]
    return dict(proof, paths_mm=lengths)


def refit(board, report, pockets, initial, z):
    """Restore the provisional signal and measure both trees before return tuning."""
    from free_router.route_pairs import _check_copper

    proof = report["pocket_refit"]
    name = proof["signal"]
    opts = report["options"]
    site = next((p for p in pockets if p["signal"] == name), None)
    old = [Seg(**s) for s in proof["old_lines"]]
    old_vias = [Via(**v) for v in proof["old_vias"]]
    lines = [s for s in board.segs if s.net == name]
    vias = [v for v in board.vias if v.net == name]
    before = replace(
        board,
        segs=[s for s in board.segs if s.net != name] + old,
        vias=[v for v in board.vias if v.net != name] + old_vias,
    )
    index = SpacingIndex(board, octagonal_vias=True, octagonal_tracks=True)
    changed = {p for e in report["pair_exchanges"] if e["accepted"] for p in [e["primary"], *e["blockers"]]}
    _require(
        site
        and name in eligible(board, opts["locked"])
        and not initial.segs
        and not initial.vias
        and 0 < proof["checks"] <= min(28000, opts["budget"])
        and any(index.pair.get(h["net"]) in changed for h in site["constraints"])
        and len(proof["order"]) == 2
        and set(proof["order"]) == {site["pin"], site["destination"]}
        and all(s.net == name for s in old + old_vias)
        and Via(name, *site["site"], *site["size"]) in old_vias
        and not site["via_retained"]
        and len(vias) < len(old_vias),
        "Different provisional signal",
    )
    _check_copper(replace(board, segs=old, vias=old_vias), {name}, branched=True)
    widths = rules(board, name)
    _require(
        all(s.w == widths[0] and s.layer in widths[2] and s.arc < 0 for s in old)
        and all((v.d, v.drill) == tuple(site["size"]) for v in old_vias + vias),
        "Refit gauge mismatch",
    )
    saved = (sum(s.length for s in old) - sum(s.length for s in lines)) * 0.0254
    paths = _paths(before, board, name, z, 0)
    _require(saved > 0 and paths and all("before_mm" in p for p in paths), "Provisional path regression")
    recovered = (report.get("reference_search") or {}).get("mode") in ("recovered", "compared")
    threshold = index.reference_gap if recovered else opts["reference_gap"]
    minimum = min(
        (
            octagonal_track_gap(hole(v), trace(s)) - threshold
            for v in vias
            for s in board.segs
            if s.net in index.pair
        ),
        default=None,
    )
    _require(
        proof["extra_mil"] == min(1.0, threshold / 10)
        and (
            (not vias and proof["new_margin_mil"] is None)
            or (
                minimum is not None
                and minimum >= proof["extra_mil"] - 1e-7
                and minimum > site["minimum_margin_mil"]
                and abs(proof["new_margin_mil"] - minimum) < 1e-6
            )
        ),
        "Refit clearance does not match",
    )
    return dict(proof, paths=paths, saved_mm=saved, via_count=[len(old_vias), len(vias)])
