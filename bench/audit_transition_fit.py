"""Read back a topology-changing transition pass without calling its proposal code."""

import json
import math
from dataclasses import replace

from free_router.branch_route import safe_drills
from free_router.bundle_job import tracks
from free_router.control_maze import protected
from free_router.layout_relief import source_text
from free_router.model import is_gnd
from free_router.pair_path import channels, transition_profile
from free_router.refine import _chain, quality, reasons
from free_router.return_corner import _direction
from free_router.route_pairs import _check_copper, _check_si
from free_router.route_returns import _annulus, _covered, _fills
from free_router.si import PlaneMap
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole, inside, tail

from .audit_layer_fit import parallel_spans
from .audit_pair_trial import (
    check_distances,
    read,
    reference_maps,
    require,
    restore_pair_edits,
)


def _ground(prev, board, report, rows, pairs, blocked, stitch, pm):
    i = stitch["index"]
    a, b = prev.vias[i], board.vias[i]
    g = b.net
    require(is_gnd(g) and g in report["ground_targets"] and g not in blocked, "Unexpected reference change")
    owner, j = stitch["owner"], stitch["move_index"]
    if owner is None:
        events = report.get("return_exchange", {}).get("events", [])
        require(0 <= j < len(events), "Invalid reference exchange")
        e = events[j]
        require(
            e["ground"] == g and tuple(e["site"]) == (a.x, a.y) and e["signal"] not in blocked,
            "Unowned exchange stitch",
        )
    else:
        require(
            owner in pairs and owner in rows and not {pairs[owner]["p"], pairs[owner]["n"]} & blocked,
            "Locked stitch owner",
        )
        moves = list(rows[owner]["moves"])
        require(0 <= j < len(moves), "Missing move")
        m = moves[j]
        require(m["reason"] == "stitch" and m["net"] == g and m["after"] == [b.x, b.y], "Unowned paired stitch")
        moves[j] = dict(m, after=[a.x, a.y])
        rows[owner]["moves"] = moves
    for state, v in ((prev, a), (board, b)):
        ix = SpacingIndex(state)
        same = [o for o in ix.blockers(replace(hole(v), net=""), state.rules.clearance_of(g)) if o.net == g]
        require(
            len(same) == 1 and same[0].kind == "Via" and not ix.blocker(hole(v)), "Attached transition return"
        )
        fills = _fills(source_text(state), g, tuple(state.source["dsn_to_board_offset"]))
        require(
            fills and _annulus(fills, state.planes[g], (v.x, v.y), v.d / 2), "Return annulus in plane opening"
        )
    require(_covered(pm, g, board.planes[g], (b.x, b.y), b.d / 2), "Return without plane coverage")


def _check_group(prev, board, group, dp, rows, holes, lines, z):
    name = dp["name"]
    nets = {dp["p"], dp["n"]}
    before, after = quality(prev, dp, z), quality(board, dp, z)
    require(
        json.loads(json.dumps([before, after])) == [group["before"], group["after"]]
        and rows[name]["after"] == group["after"],
        "Stale differential result",
    )
    rows[name]["after"] = group["before"]
    require(
        before["path"]["symmetric"]
        and not before["unpaired_vias"]
        and not before["uncoupled_mid_mm"]
        and not reasons(before, after, 0)
        and after["layer_mismatch_mm"] < before["layer_mismatch_mm"]
        and before["layer_mismatch_mm"] >= 0.05
        and not after["uncoupled_mid_mm"],
        "No verified layer transfer",
    )
    a, b = [transition_profile(state, q["path"], z) for state, q in [(prev, before), (board, after)]]
    require(
        a == group["old_profile"] and b == group["new_profile"] and b["peak_mm"] <= a["peak_mm"] + 1e-7,
        "Local skew regression",
    )
    ids = group["signal_indices"]
    count = {"split": 1, "bevel": 1, "partial": 1, "two-splits": 2, "split-bevel": 2}.get(group["mode"])
    require(
        count == len(ids) == len(set(ids)) and set(ids) == {i for i in holes if board.vias[i].net in nets},
        "Wrong transition count",
    )
    active = {board.vias[i].net for i in ids}
    added = {i for i in range(len(prev.segs), len(board.segs)) if board.segs[i].net in nets}
    require(
        len(added) == len(ids)
        and len(active) == 1
        and all(board.segs[i].net in active for i in lines if board.segs[i].net in nets),
        "Unexpected copper on partner leg",
    )
    shifted = {}
    for i in ids:
        v, w = prev.vias[i], board.vias[i]
        shifted[v.net, (v.x, v.y)] = (w.x, w.y)
        first = tail(prev, v)
        last = tail(board, w)
        linked = [j for j, s in last if j in added]
        require(
            len(first) == len(last) == 2
            and len(linked) == 1
            and {s.layer for j, s in first} == {s.layer for j, s in last}
            and all(s.length >= s.w - 1e-6 for j, s in last)
            and all(s.w == board.segs[linked[0]].w for j, s in first),
            "Invalid via extension",
        )
    savings = []
    for side in ("p", "n"):
        net = dp[side]
        _chain(board, net, [s for s in board.segs if s.net == net], [v for v in board.vias if v.net == net])
        left, right = before["path"][side], after["path"][side]

        def steps(leg, mapping):
            return [
                (t["kind"], t["layers"], t["mm"], mapping.get((net, tuple(t["xy"])), tuple(t["xy"])))
                for t in leg["transitions"]
            ]

        saved = left["mm"] - right["mm"]
        require(steps(left, shifted) == steps(right, {}) and abs(saved) <= 1e-7, "Physical path changed")
        savings.append(saved)
    return dict(pair=name, saved_mm=savings, parallel=parallel_spans(prev, board, dp))


def review(board, report, si, missing, z, series, *, raw=None):
    plan = report.get("transition_fit")
    if not plan:
        return board, report, si, raw, None
    opts = report["options"]
    require(
        not missing.segs
        and not missing.vias
        and opts.get("transition_fit_enabled")
        and 1 <= len(plan["groups"]) <= 4,
        "Unexpected topology change",
    )
    if raw is None:
        raw = read(board.source["tracks"])
    count = len(plan["added"])
    require(
        raw == tracks(board) and 1 <= count <= 8 and raw["lines"][-count:] == plan["added"],
        "Changed added copper",
    )
    raw["lines"] = raw["lines"][:-count]
    prev, edited = restore_pair_edits(replace(board, segs=board.segs[:-count]), plan, raw)
    pairs = {d["name"]: d for d in board.diff_pairs if d["name"] in report["targets"]}
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    blocked = protected(missing) | set(opts["locked"])
    names = set()
    claimed = set()
    summary = []
    pm = PlaneMap(board, si["config"])
    lines = edited["lines"] | set(range(len(prev.segs), len(board.segs)))
    for group in plan["groups"]:
        name = group["pair"]
        require(name in rows and name in pairs, "Unknown changed pair")
        dp = pairs[name]
        nets = {dp["p"], dp["n"]}
        require(not nets.intersection(blocked | names), "Protected or duplicate pair")
        names.update(nets)
        summary.append(_check_group(prev, board, group, dp, rows, edited["vias"], lines, z))
        require(len(group["stitches"]) <= 2, "Too many ground moves")
        for entry in group["stitches"]:
            i = entry["index"]
            require(i in edited["vias"] and i not in claimed, "Unrecorded or duplicate ground move")
            _ground(prev, board, report, rows, pairs, blocked, entry, pm)
            claimed.add(i)
    ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    for j in lines:
        s = board.segs[j]
        require(
            s.net in names
            and s.arc < 0
            and s.scale == 1
            and _direction((s.x1, s.y1), (s.x2, s.y2))
            and s.length >= s.w - 1e-6
            and inside(board, trace(s))
            and not ix.blocker(trace(s)),
            "Illegal transition track",
        )
        if j < len(prev.segs):
            p = prev.segs[j]
            require(
                _direction((p.x1, p.y1), (p.x2, p.y2)) == _direction((s.x1, s.y1), (s.x2, s.y2)),
                "Reversed track",
            )
    moves = {}
    for i in edited["vias"]:
        v, w = prev.vias[i], board.vias[i]
        require(inside(board, hole(w)) and not ix.blocker(hole(w)), "Transition hole clearance")
        if i not in claimed:
            require(v.net in names, "Nonparticipant via")
            moves[v.net, (v.x, v.y)] = (w.net, (w.x, w.y))
    safe_drills(board, board.vias)
    _check_copper(board, names)
    first, initial, final = reference_maps(prev, si)
    _check_si(first, si, names)
    readings = check_distances(prev, board, initial, final, moves, {})
    for i in claimed:
        w = board.vias[i]
        require(
            any(
                r["reference"] == w.net and math.dist((w.x, w.y), r["at"]) <= r["new_mil"] + 1e-7
                for r in readings
            ),
            "Unnecessary new site",
        )
    chains = {r["name"]: r["skew_mm"] for r in channels(prev, series, z)}
    require(
        all(r["accepted"] and r["skew_mm"] <= chains[r["name"]] + 1e-7 for r in channels(board, series, z)),
        "Series regression",
    )
    return (
        prev,
        dict(report, pairs=list(rows.values())),
        first,
        raw,
        dict(plan, lengths=summary, readings=readings),
    )
