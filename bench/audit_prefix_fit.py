"""Check signed layer differences and cumulative via lengths from delivered copper."""

import json
from collections import Counter

from free_router.branch_route import safe_drills
from free_router.control_maze import protected
from free_router.pair_path import channels, transition_profile
from free_router.refine import _chain, quality, reasons
from free_router.route_pairs import _check_copper, _check_si
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole, inside

from .audit_layer_fit import _vertices, parallel_spans
from .audit_pair_trial import (
    check_distances,
    read,
    reference_maps,
    require,
    restore_pair_edits,
)


def _layers(board, dp):
    sums = Counter()
    for s in board.segs:
        if s.net == dp["p"]:
            sums[s.layer] += s.length
        elif s.net == dp["n"]:
            sums[s.layer] -= s.length
    return sums


def _group(prev, board, group, dp, moves, z, reference, *, guard=False):
    name = dp["name"]
    nets = {dp["p"], dp["n"]}
    require(
        group["reach_mil"] in ((4, 8) if reference else (24, 8))
        and group["scale"] in (1.0, 0.75, 0.5)
        and group["pinned"] in (0, 2),
        "Unrecognised accumulated-skew move",
    )
    _vertices(prev, board, nets, group["reach_mil"] * group["scale"])
    a, b = _layers(prev, dp), _layers(board, dp)
    require(
        (len(a) == 2 or (reference and len(a) == 1))
        and a.keys() == b.keys()
        and all(abs(a[k] - b[k]) < 1e-5 for k in a),
        "Signed layer difference changed",
    )
    before, after = quality(prev, dp, z), quality(board, dp, z)
    require(
        json.loads(json.dumps([before, after])) == [group["before"], group["after"]],
        "Different via balance proof",
    )
    require(
        before["path"]["symmetric"]
        and (
            len(before["path"]["via_separations_mil"]) >= (1 if reference or guard else 2)
            if len(a) == 2
            else not any(v.net in nets for v in prev.vias)
        )
        and not before["uncoupled_mid_mm"]
        and not before["unpaired_vias"]
        and not (set(reasons(before, after, 1e-8)) - {"no_gain"})
        and after["path"]["skew_mm"] <= before["path"]["skew_mm"] + 1e-7,
        "Differential regression",
    )
    old = transition_profile(prev, before["path"], z)
    new = transition_profile(board, after["path"], z)
    require(
        old == group["old_profile"]
        and new == group["new_profile"]
        and (reference or guard or (old["peak_mm"] >= 0.05 and new["peak_mm"] <= old["peak_mm"] - 0.005)),
        "Insufficient cumulative improvement",
    )
    for p, q in zip(old["steps"], new["steps"], strict=True):
        require(
            p["layers"] == q["layers"]
            and q["forward_mm"] <= p["forward_mm"] + 1e-7
            and q["reverse_mm"] <= p["reverse_mm"] + 1e-7,
            "Individual cumulative difference increased",
        )
    savings = []
    for side in ("p", "n"):
        net = dp[side]
        _chain(board, net, [s for s in board.segs if s.net == net], [v for v in board.vias if v.net == net])

        def steps(leg, shift):
            return [
                (t["kind"], t["layers"], t["mm"], shift.get((net, tuple(t["xy"])), (net, tuple(t["xy"]))))
                for t in leg["transitions"]
            ]

        left, right = before["path"][side], after["path"][side]
        require(
            all(
                t["kind"] == "via"
                or (
                    guard and i == len(left["transitions"]) - 1 and t["kind"] == "pin"
                    and (pin := prev.pad(left["terminals"][-1])).through
                    and tuple(t["xy"]) == (pin.x, pin.y)
                )
                for i, t in enumerate(left["transitions"])
            )
            and steps(left, moves) == steps(right, {}),
            "Moved or substituted transition",
        )
        savings.append(left["mm"] - right["mm"])
    require(min(savings) >= -1e-7 and abs(savings[0] - savings[1]) <= 1e-7, "Unbalanced shortening")
    spans = parallel_spans(prev, board, dp)
    require(
        not spans["lost"]
        and spans["max_pitch_change_mil"] < 1e-6
        and spans["after_projected_mm"] + 1e-7 >= spans["before_projected_mm"],
        "Reduced parallel coverage",
    )
    return dict(pair=name, saved_mm=savings, parallel=spans)


def _check_repair(prev, board, plan, pairs, opts, decision):
    """Recompute every original violation from the restored copper, including both sides of bends."""
    from free_router.model import is_gnd
    from free_router.spacing import octagonal_track_gap

    gap = opts["reference_gap"]
    nets = {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")}
    holes = [(i, hole(v)) for i, v in enumerate(prev.vias) if not is_gnd(v.net)]
    hits = []
    involved, signals = set(), set()
    sites = []
    for i, s in enumerate(prev.segs):
        if s.net not in nets:
            continue
        wire = trace(s)
        for j, via in holes:
            if nets.get(via.net) == nets[s.net]:
                continue
            before = octagonal_track_gap(wire, via)
            if before >= gap - 1e-7:
                continue
            involved.add(nets[s.net])
            if via.net in nets:
                involved.add(nets[via.net])
            else:
                signals.add(via.net)
            hits.append(dict(track=s.net, via=via.net, xy=list(via.points[0]), layer=s.layer, gap_mil=before))
            new_wire = trace(board.segs[i])
            new_via = hole(board.vias[j])
            after = octagonal_track_gap(new_wire, new_via)
            require(after >= gap + plan["reserve_mil"] - 1e-6, "Unresolved local envelope deficit")
            sites.append(dict(line=i, via=j, before_mil=before, after_mil=after))
    # Independently recover connected sets of hit indices by merging
    # intersecting owners. Keep pair labels and ordinary net names disjoint.
    clusters = []
    for i, hit in enumerate(hits):
        via = hit["via"]
        owners = {("pair", nets[hit["track"]]), ("pair", nets[via]) if via in nets else ("signal", via)}
        indices = {i}
        for other, ids in list(clusters):
            if owners & other:
                clusters.remove((other, ids))
                owners.update(other)
                indices.update(ids)
        clusters.append((owners, indices))
    expected = sorted(sorted(ids) for _, ids in clusters)
    if "regions" in plan or len(involved) + len(signals) > 3 or plan.get("fixed_signals"):
        require(plan.get("regions") == expected, "Wrong connected conflict regions")
        for owners, _ in clusters:
            count = sum(
                (("pair", nets[s.net]) if s.net in nets else ("signal", s.net)) in owners for s in prev.segs
            )
            require(count <= 180, "Excessive regional copper")
    counts = plan.get("checks", {})
    require(
        len(expected) <= counts.get("solves", 0) <= counts.get("pivots", 0) <= min(opts["budget"], 4096),
        "Invalid regional search budget",
    )
    fixed = plan.get("fixed_signals", [])
    require(
        fixed == sorted(set(fixed)) and not set(fixed).intersection(plan.get("ordinary", [])),
        "Ambiguous fixed obstacle",
    )
    require(
        1 <= len(hits) <= 24
        and hits == plan["conflicts"]
        and decision
        and decision.get("conflict") == hits[0]
        and (decision.get("attempts"), decision.get("mode"))
        in ((1, "local"), (3, "recovered"), (3, "compared"))
        and 2 <= len(involved) + len(signals) <= 2 * len(hits)
        and sorted(signals) == sorted(plan.get("ordinary", []) + fixed)
        and involved <= pairs.keys()
        and sorted(involved) == plan["participants"]
        and all(g["pair"] in involved for g in plan["groups"]),
        "Wrong local conflict or participants",
    )
    for group in plan["groups"]:
        require(
            group["scale"] == 1.0
            and (group["reach_mil"], group["pinned"], plan["reserve_mil"])
            in ((4, 2, 0.2), (4, 2, 0.025), (8, 2, 0.002), (8, 0, 0.002)),
            "Invalid repair step",
        )
    return sites


def _check_slides(prev, board, plan, report, z, edited):
    """Confirm the via stayed on one straight line and changed neither electrical path nor endpoints."""
    import math

    from free_router.control_maze import eligible
    from free_router.pair_path import _path

    ordinary = plan["ordinary"]
    signals = {v["net"]: dict(v) for v in report["signals"]}
    require(
        set(ordinary)
        <= eligible(prev, report["options"]["locked"]) & signals.keys() & set(report["signal_targets"]),
        "Ineligible signal slide",
    )
    reach = plan["reach_mil"]
    require(
        (reach, plan["reserve_mil"]) in ((4, 0.2), (4, 0.025), (8, 0.002))
        and all(g["reach_mil"] == reach for g in plan["groups"]),
        "Invalid signal displacement",
    )
    moved = set()
    for entry in plan["slides"]:
        name = entry["net"]
        require(
            name in ordinary and name not in moved and "stitch_exchange" not in signals[name],
            "Unexpected signal movement",
        )
        moved.add(name)
        vias = [i for i, v in enumerate(prev.vias) if v.net == name]
        lines = [i for i in edited["lines"] if prev.segs[i].net == name]
        require(len(vias) == 1 and vias[0] in edited["vias"] and len(lines) == 2, "Invalid landing count")
        i = vias[0]
        u, v = prev.vias[i], board.vias[i]
        require(math.dist((u.x, u.y), (v.x, v.y)) <= reach + 1e-7, "Excessive signal movement")
        _vertices(prev, board, {name}, reach)
        for state, key in ((prev, "before"), (board, "after")):
            via = state.vias[i]
            outside = []
            for j in lines:
                s = state.segs[j]
                ends = {(s.x1, s.y1), (s.x2, s.y2)}
                require((via.x, via.y) in ends and s.length >= s.w - 1e-7, "Changed landing")
                ends.remove((via.x, via.y))
                outside.append(ends.pop())
            length = sum(state.segs[j].length for j in lines)
            require(
                state.segs[lines[0]].layer != state.segs[lines[1]].layer
                and abs(math.dist(*outside) - length) < 1e-7,
                "Noncollinear signal movement",
            )
            pins = state.nets()[name]
            require(len(pins) == 2, "Branched signal")
            path = _path(state, pins, z, branched=True)
            require(entry[key] == json.loads(json.dumps([path])), "Wrong slide path")
        require(
            signals[name]["paths"] == entry["after"]
            and abs(entry["before"][0]["mm"] - entry["after"][0]["mm"]) <= 1e-7,
            "Slide changed length",
        )
        signals[name]["paths"] = entry["before"]
    return moved, list(signals.values())


def _exchange_stitches(prev, board, plan, report, edited, blocked, initial, si, readings):
    """Verify independent, job-owned plane vias and both endpoints of their motion."""
    import math
    from dataclasses import replace

    from free_router.layout_relief import source_text
    from free_router.model import is_gnd
    from free_router.route_returns import _annulus, _covered, _fills
    from free_router.si import PlaneMap

    ids = {i for i in edited["vias"] if is_gnd(prev.vias[i].net)}
    if not plan.get("compact"):
        require(not ids and "exchange_stitches" not in plan, "Unrecorded return move")
        return ids
    entries = plan.get("exchange_stitches")
    groups = {g["pair"]: g for g in plan["groups"]}
    require(
        isinstance(entries, list)
        and len(entries) == len(ids) <= 4
        and {entry["index"] for entry in entries} == ids
        and plan["reserve_mil"] == 0.002
        and all(g["reach_mil"] == 8 and not g["pinned"] for g in groups.values()),
        "Invalid final regional pass",
    )
    if not ids:
        return ids
    events = (report.get("return_exchange") or {}).get("events", [])
    require(report["options"].get("return_exchange_enabled"), "Disabled return exchange")
    for entry in entries:
        i, owner = entry["index"], entry["pair"]
        v, w = prev.vias[i], board.vias[i]
        require(
            owner in groups
            and v.net not in blocked
            and v.net in report["ground_targets"]
            and sum(e["ground"] == v.net and e["site"] == [v.x, v.y] for e in events) == 1
            and max(abs(v.x - w.x), abs(v.y - w.y)) <= 8 + 1e-7,
            "Unknown, locked or excessive exchange stitch move",
        )
        path = groups[owner]["before"]["path"]
        names = {path[k]["net"] for k in ("p", "n")}
        source = (v.x, v.y)
        owned = [r for r in readings if r["reference"] == v.net and r["before"] == source]
        require(
            owned
            and all(r["net"] in names for r in owned)
            and not any(
                r["net"] not in names
                and v.net in r["plane_nets"]
                and (r["nearest_mil"] is None or math.dist(source, r["at"]) <= r["nearest_mil"] + 0.051)
                for r in initial["return_paths"]
            ),
            "Exchange stitch shared by another return",
        )
        for state, config in ((prev, initial), (board, si)):
            h = state.vias[i]
            idx = SpacingIndex(state)
            probe = replace(hole(h), net="")
            same = [o for o in idx.blockers(probe, state.rules.clearance_of(h.net)) if o.net == h.net]
            require(
                len(same) == 1
                and same[0].kind == "Via"
                and same[0].points == ((h.x, h.y),)
                and inside(state, hole(h))
                and not idx.blocker(hole(h)),
                "Attached or blocked exchange stitch",
            )
            fills = _fills(source_text(state), h.net, tuple(state.source["dsn_to_board_offset"]))
            layers = state.planes[h.net]
            require(
                fills
                and _annulus(fills, layers, (h.x, h.y), h.d / 2)
                and _covered(PlaneMap(state, config["config"]), h.net, layers, (h.x, h.y), h.d / 2),
                "Exchange annulus outside its original plane",
            )
    return ids


def review(board, report, si, missing, z, series, *, raw=None, reference=False):
    plan = report.get("reference_fit" if reference else "prefix_fit")
    if not plan:
        return board, report, si, raw, None
    opts = report["options"]
    require(
        not missing.segs
        and not missing.vias
        and opts.get("reference_fit_enabled" if reference else "prefix_fit_enabled")
        and 1
        <= len(plan["groups"]) + (len(plan.get("slides", ())) if reference else 0)
        <= (48 if reference else 6),
        "Unexpected accumulated-skew pass",
    )
    if raw is None:
        raw = read(board.source["tracks"])
    prev, edited = restore_pair_edits(board, plan, raw)
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    pairs = {d["name"]: d for d in board.diff_pairs if d["name"] in report["targets"]}
    extra = {}
    if reference:
        require(
            opts.get("adaptive_reference")
            and opts.get("octagonal_reference")
            and opts["budget"] >= 512
            and report.get("ground_targets"),
            "Unexpected reference fit",
        )
        extra["sites"] = _check_repair(prev, board, plan, pairs, opts, report.get("reference_search"))
    blocked = protected(missing) | set(opts["locked"])
    changed = set()
    restore = {}
    if reference and plan.get("ordinary"):
        changed, restore["signals"] = _check_slides(prev, board, plan, report, z, edited)
    moves = {}
    for i in edited["vias"]:
        a, b = prev.vias[i], board.vias[i]
        moves[a.net, (a.x, a.y)] = b.net, (b.x, b.y)
    lengths = []
    for group in plan["groups"]:
        name = group["pair"]
        require(
            name in pairs and name in rows and rows[name]["after"] == group["after"],
            "Unrouted pair or stale profile",
        )
        dp = pairs[name]
        nets = {dp["p"], dp["n"]}
        require(not nets.intersection(blocked | changed), "Protected or duplicate pair")
        changed.update(nets)
        require(any(board.segs[i].net in nets for i in edited["lines"]), "Missing pair edit")
        lengths.append(_group(prev, board, group, dp, moves, z, reference))
        rows[name]["after"] = group["before"]
    idx = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    first, initial, final = reference_maps(prev, si)
    readings = check_distances(prev, board, initial, final, moves, {})
    stitches = (
        _exchange_stitches(prev, board, plan, report, edited, blocked, first, si, readings)
        if reference
        else set()
    )
    bodies = [trace(board.segs[i]) for i in edited["lines"]] + [
        hole(board.vias[i]) for i in edited["vias"] - stitches
    ]
    require(all(not idx.blocker(hole(board.vias[i])) for i in stitches), "Stitch clearance failure")
    require(
        all(obj.net in changed and inside(board, obj) and not idx.blocker(obj) for obj in bodies),
        "Unrelated edit or clearance failure",
    )
    safe_drills(board, board.vias)
    _check_copper(board, changed)
    _check_si(first, si, changed)
    chains = {c["name"]: c["skew_mm"] for c in channels(prev, series, z)}
    require(
        all(c["accepted"] and c["skew_mm"] <= chains[c["name"]] + 1e-7 for c in channels(board, series, z)),
        "Increased channel skew",
    )
    return (
        prev,
        dict(report, pairs=list(rows.values()), **restore),
        first,
        raw,
        dict(plan, lengths=lengths, readings=readings, **extra),
    )
