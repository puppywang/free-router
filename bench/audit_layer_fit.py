"""Undo a final two-layer fit and verify both copper states without running the optimizer."""

import json
from collections import Counter
from dataclasses import replace

from free_router.control_maze import protected
from free_router.layout_relief import source_text
from free_router.model import is_gnd
from free_router.pair_path import channels
from free_router.refine import quality, reasons
from free_router.route_pairs import _check_copper, _check_si
from free_router.route_returns import _annulus, _covered, _fills
from free_router.si import PlaneMap
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole, inside

from .audit_pair_trial import (
    check_distances,
    read,
    reference_maps,
    require,
    restore_pair_edits,
)


def _stitches(board, prev, group, rows, pairs, edited, blocked, ground, claimed):
    """Check both annuli and reconstruct each stitch's historical move entry."""
    for entry in group.get("stitches", ()):
        i, owner, j = entry["index"], entry["owner"], entry["move_index"]
        require(
            i in edited and i not in claimed and owner in pairs and owner in rows,
            "Invalid stitch index or owner",
        )
        a, b = prev.vias[i], board.vias[i]
        require(
            is_gnd(b.net)
            and b.net in ground
            and not {pairs[owner]["p"], pairs[owner]["n"], b.net}.intersection(blocked)
            and max(abs(a.x - b.x), abs(a.y - b.y)) <= group["reach_mil"] * group["scale"] + 1e-7,
            "Protected or displaced ground stitch",
        )
        moves = list(rows[owner].get("moves", ()))
        require(0 <= j < len(moves), "Unknown ground move")
        m = moves[j]
        require(
            m["reason"] == "stitch" and m["net"] == b.net and m["after"] == [b.x, b.y],
            "Wrong final ground move",
        )
        for state in (board, prev):
            v = state.vias[i]
            idx = SpacingIndex(state)
            probe = replace(hole(v), net="")
            same = [o for o in idx.blockers(probe, state.rules.clearance_of(v.net)) if o.net == v.net]
            require(
                len(same) == 1
                and same[0].kind == "Via"
                and same[0].points == ((v.x, v.y),)
                and not idx.blocker(hole(v)),
                "Attached ground stitch",
            )
            fills = _fills(source_text(state), v.net, tuple(state.source["dsn_to_board_offset"]))
            require(
                fills and _annulus(fills, state.planes[v.net], (v.x, v.y), v.d / 2),
                "Ground annulus over a plane void",
            )
        moves[j] = dict(m, after=[a.x, a.y])
        rows[owner]["moves"] = moves
        claimed[i] = {pairs[group["pair"]][k] for k in ("p", "n")}


def _projection(a, b):
    dx, dy = (a.x2 - a.x1) / a.length, (a.y2 - a.y1) / a.length
    x, y = b.x1 - a.x1, b.y1 - a.y1
    u, v = b.x2 - a.x1, b.y2 - a.y1
    if abs((x - u) * dy - (y - v) * dx) > 2e-5:
        return
    lo, hi = sorted((x * dx + y * dy, u * dx + v * dy))
    return abs(x * dy - y * dx), max(0.0, min(hi, a.length) - max(0.0, lo))


def parallel_spans(old, new, dp):
    """Compare matched parallel centre lines by index, independent of the SI sampler."""
    pitch = dp["width_mil"] + dp["gap_mil"]
    positive = [(i, s) for i, s in enumerate(old.segs) if s.net == dp["p"]]
    negative = [(i, s) for i, s in enumerate(old.segs) if s.net == dp["n"]]
    rows = []
    for i, p in positive:
        for j, n in negative:
            if p.layer != n.layer:
                continue
            before = _projection(p, n)
            if not before or abs(before[0] - pitch) > 0.5 or before[1] < 0.01:
                continue
            after = _projection(new.segs[i], new.segs[j])
            require(after is not None, "Lost parallel direction")
            rows.append((abs(before[0] - after[0]), before[1], after[1]))
    return dict(
        count=len(rows),
        max_pitch_change_mil=max((r[0] for r in rows), default=0.0),
        before_projected_mm=sum(r[1] for r in rows) * 0.0254,
        after_projected_mm=sum(r[2] for r in rows) * 0.0254,
        lost=sum(r[2] < 0.01 for r in rows),
    )


def _vertices(old, new, names, bound):
    mapping = {}
    visits = Counter()
    for a, b in zip(old.segs, new.segs, strict=True):
        if a.net not in names:
            continue
        dx, dy = a.x2 - a.x1, a.y2 - a.y1
        u, v = b.x2 - b.x1, b.y2 - b.y1
        require(
            abs(dx * v - dy * u) <= 2e-6 * a.length
            and dx * u + dy * v > 0
            and b.length >= min(a.length, a.w) - 2e-6,
            "Different bend direction or collapsed track",
        )
        for x, y in [((a.x1, a.y1), (b.x1, b.y1)), ((a.x2, a.y2), (b.x2, b.y2))]:
            key = a.net, x
            visits[key] += 1
            require(
                mapping.setdefault(key, y) == y and max(abs(p - q) for p, q in zip(x, y)) <= bound + 1e-7,
                "Broken joint or excessive travel",
            )
    for key, pt in mapping.items():
        require(visits[key] == 2 or key[1] == pt, "Moved terminal")
    for a, b in zip(old.vias, new.vias, strict=True):
        if a.net in names:
            require(mapping.get((a.net, (a.x, a.y))) == (b.x, b.y), "Lost via landing")


def review(board, report, si, missing, z, series, *, raw=None):
    plan = report.get("layer_fit")
    if not plan:
        return board, report, si, raw, None
    opts = report["options"]
    require(
        not missing.segs
        and not missing.vias
        and opts.get("layer_fit_enabled")
        and 1 <= len(plan["groups"]) <= 6,
        "Unexpected layer fit",
    )
    if raw is None:
        raw = read(board.source["tracks"])
    prev, edited = restore_pair_edits(board, plan, raw)
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    pairs = {d["name"]: d for d in board.diff_pairs if d["name"] in report["targets"]}
    blocked = set(opts["locked"]) | protected(missing)
    claimed = {}
    changed = set()
    moves = {}
    for i in edited["vias"]:
        a, b = prev.vias[i], board.vias[i]
        moves[a.net, (a.x, a.y)] = b.net, (b.x, b.y)
    summary = []
    for group in plan["groups"]:
        name = group["pair"]
        require(name in pairs and name in rows, "Unrouted or unknown pair")
        dp = pairs[name]
        _stitches(board, prev, group, rows, pairs, edited["vias"], blocked, report["ground_targets"], claimed)
        nets = {dp["p"], dp["n"]}
        require(
            not nets.intersection(changed | blocked) and any(k[0] in nets for k in moves),
            "Protected or unmoved pair",
        )
        changed.update(nets)
        a, b = quality(prev, dp, z), quality(board, dp, z)
        require(
            json.loads(json.dumps([a, b])) == [group["before"], group["after"]]
            and rows[name]["after"] == group["after"],
            "Stale layer fit evidence",
        )
        rows[name]["after"] = group["before"]
        require(
            group["reach_mil"] in (16, 8, 3) and group["scale"] in (1.0, 0.875, 0.5),
            "Invalid layer search radius",
        )
        _vertices(prev, board, nets, group["reach_mil"] * group["scale"])
        require(
            not reasons(a, b, 0)
            and b["layer_mismatch_mm"] < a["layer_mismatch_mm"]
            and not b["uncoupled_mid_mm"]
            and b["path"]["skew_mm"] <= a["path"]["skew_mm"] + 1e-7,
            "No admissible layer improvement",
        )
        savings = []
        for side in ("p", "n"):
            left, right = a["path"][side], b["path"][side]
            savings.append(left["mm"] - right["mm"])

            def steps(leg, sites):
                return [
                    (
                        t["kind"],
                        t["layers"],
                        t["mm"],
                        sites.get((dp[side], tuple(t["xy"])), (dp[side], tuple(t["xy"])))[1],
                    )
                    for t in leg["transitions"]
                ]

            require(steps(left, moves) == steps(right, {}), "Different via order or barrel length")
        require(abs(savings[0] - savings[1]) <= 1e-7, "Asymmetric path change")
        summary.append(dict(pair=name, saved_mm=savings, parallel=parallel_spans(prev, board, dp)))
    require(
        all(board.segs[j].net in changed for j in edited["lines"])
        and all(i in claimed or board.vias[i].net in changed for i in edited["vias"]),
        "Nonparticipant in layer fit",
    )
    ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    bodies = [trace(board.segs[j]) for j in edited["lines"]] + [hole(board.vias[i]) for i in edited["vias"]]
    require(all(inside(board, o) and not ix.blocker(o) for o in bodies), "Layer fit spacing")
    _check_copper(board, changed)
    first, initial, final = reference_maps(prev, si)
    _check_si(first, si, changed)
    readings = check_distances(prev, board, initial, final, moves, {})
    if claimed:
        pm = PlaneMap(board, si["config"])
        for i, nets in claimed.items():
            a, b = prev.vias[i], board.vias[i]
            affected = [r for r in readings if r["reference"] == a.net and r["before"] == (a.x, a.y)]
            require(affected and all(r["net"] in nets for r in affected), "Unrelated ground stitch")
            require(
                _covered(pm, b.net, board.planes[b.net], (b.x, b.y), b.d / 2), "Insufficient plane coverage"
            )
    chains = {r["name"]: r["skew_mm"] for r in channels(prev, series, z)}
    require(
        all(r["skew_mm"] <= chains[r["name"]] + 1e-7 for r in channels(board, series, z)), "Series regression"
    )
    return (
        prev,
        dict(report, pairs=list(rows.values())),
        first,
        raw,
        dict(plan, readings=readings, lengths=summary),
    )
