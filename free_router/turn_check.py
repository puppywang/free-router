"""Validate a rebuilt section from its exported geometry, without old edge IDs."""

from __future__ import annotations

import math
from collections import Counter, defaultdict

from . import (
    explicit_graph,
    ground_review,
    parallel_fit,
    prefix_fit,
    transition_balance,
    via_contacts,
)
from .branch_route import safe_drills
from .control_maze import protected
from .link_job import require
from .pair_path import transition_profile
from .phase import _ends
from .refine import _chain, pair_nets, quality, reasons
from .return_slide import _valid_returns
from .route_pairs import _check_copper
from .si import _uncoupled, run_si
from .spacing import SpacingIndex, trace
from .via_relief import inside


def envelope(a, b, names, reach):
    """Bound each original and replacement centreline, including segment interiors."""
    for left, right in [(a, b), (b, a)]:
        by_layer = defaultdict(list)
        for s in left.segs:
            if s.net in names:
                by_layer[s.net, s.layer].append(s)
        for s in right.segs:
            if s.net in names:
                gap, _ = _uncoupled(s, by_layer[s.net, s.layer], [], reach, 0)
                require(gap <= 1e-6, "Exceeded route envelope")


def _terminals(board, names):
    result = {}
    for n in names:
        lines = [s for s in board.segs if s.net == n]
        vias = [v for v in board.vias if v.net == n]
        _chain(board, n, lines, vias)
        ends = defaultdict(list)
        for s in lines:
            a, b = _ends(s)
            ends[s.layer, a].append(b)
            ends[s.layer, b].append(a)
        lands = {(v.x, v.y): v for v in vias}
        for (layer, a), neighbors in ends.items():
            if len(neighbors) == 2:
                x, y = neighbors
                angle = (x[0] - a[0]) * (y[0] - a[0]) + (x[1] - a[1]) * (y[1] - a[1])
                require(angle < -1e-6, "Non-obtuse turn")
            elif a in lands:
                # A short lead already touching its own annulus may get
                # longer. A new elbow must not run back into the via.
                result[n, layer, a] = math.dist(a, neighbors[0])
            else:
                result[n, layer, a] = None
    return result


def _key(s):
    return (s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w, s.arc, s.scale)


def shapes(a, b, dp, reach, *, moves=None):
    names = set(pair_nets(dp))
    old = _terminals(a, names)
    new = _terminals(b, names)
    if moves:
        # Map only the old via vertices. Pad ends must stay exactly fixed.
        remapped = {
            (n, layer, moves.get((n, xy), xy) if length is not None else xy): length
            for (n, layer, xy), length in old.items()
        }
        require(len(remapped) == len(old), "Merged landings")
        old = remapped
    require(old.keys() == new.keys(), "Changed end or via incidence")
    lands = {(v.net, (v.x, v.y)): v for v in b.vias if v.net in names}
    for (n, layer, at), prior in old.items():
        if prior is not None:
            lim = (lands[n, at].d + dp["width_mil"]) / 2 + 0.1
            require(new[n, layer, at] >= min(lim, prior) - 1e-6, "Short via approach")
    index = SpacingIndex(b, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    original = {_key(s) for s in a.segs if s.net in names}
    for s in b.segs:
        if s.net not in names:
            continue
        require(s.w == dp["width_mil"] and s.scale == 1 and s.arc < 0, "Width or arc")
        if _key(s) not in original:
            dx, dy = abs(s.x2 - s.x1), abs(s.y2 - s.y1)
            require(min(dx, dy, abs(dx - dy)) < 3e-5 and s.length >= s.w - 1e-6, "Degenerate bend")
            obj = trace(s)
            require(inside(b, obj) and not index.blocker(obj, dp["gap_mil"]), "Track clearance")
    envelope(a, b, names, reach)
    _check_copper(b, names)


def measurements(a, b, d, z, *, moves=None):
    old, new = (quality(t, d, z) for t in (a, b))
    require(not set(reasons(old, new, 1e-8)) - {"no_gain"}, "Pair regression")
    for k in ("p", "n"):
        x, y = (v["path"][k] for v in (old, new))
        expected = x["transitions"]
        if moves:
            expected = [
                {**s, "xy": moves.get((d[k], tuple(s["xy"])), s["xy"])} if s["kind"] == "via" else s
                for s in expected
            ]
        require(expected == y["transitions"] and abs(x["mm"] - y["mm"]) < 1e-7, "Changed terminal path")
    profiles = [transition_profile(t, v["path"], z) for t, v in ((a, old), (b, new))]
    require(prefix_fit.improved(*profiles), "Local skew regression")
    base, now = (parallel_fit.measure(t, d) for t in (a, b))
    require(transition_balance._nondecreasing(base, now), "Lost mutual coverage")
    from .tuning_transfer import launches

    old_ends, new_ends = (launches(board, d) for board in (a, b))
    require(old_ends.keys() == new_ends.keys(), "Missing launch")
    start = 0 if moves else 1
    for site, distances in old_ends.items():
        require(
            all(
                v <= w + 1e-6
                for v, w in zip(new_ends[site][start:], distances[start:], strict=True)
            ),
            "Longer uncoupled breakout",
        )
    return {"before": profiles[0], "after": profiles[1], "old_coverage": base, "coverage": now}


def edits(a, b, names):
    def diff(left, right):
        remaining = Counter(_key(s) for s in right.segs if s.net in names)
        changed = []
        for i, s in enumerate(left.segs):
            if s.net not in names:
                continue
            if remaining[_key(s)]:
                remaining[_key(s)] -= 1
            else:
                changed.append(i)
        return changed

    return {"removed": diff(a, b), "segments": diff(b, a)}


def review(before, after, plan, z, series):
    require(before.vias == after.vias, "Changed holes or pairs")
    return _review(before, after, plan, z, series, {}, ())


def _review(before, after, plan, z, series, moves, stitches):
    from .parallel_job import _paths

    groups = {g["pair"]: g for g in plan["groups"]}
    defs = {d["name"]: d for d in before.diff_pairs}
    require(0 < len(groups) == len(plan["groups"]) and groups.keys() <= defs.keys(), "Invalid scope")
    require(before.diff_pairs == after.diff_pairs, "Changed pairs")
    names = {n for k in groups for n in pair_nets(defs[k])}
    require(not names.intersection(protected(before) | set(plan["locked"])), "Changed locked copper")
    require(0 < plan["reach_mil"] <= 64, "Invalid envelope")
    require(
        [s for s in before.segs if s.net not in names] == [s for s in after.segs if s.net not in names],
        "Foreign edits",
    )
    gain = parallel = 0.0
    for k, g in groups.items():
        dp = defs[k]
        if plan.get("refit"):
            from .launch_fit import check

            require(plan.get("protect_launches") and not moves, "Unprotected refit")
            check(before, after, dp)
            held = g.get("proposal", {}).get("held_segments", [])
            if held:
                scope = set(pair_nets(dp))
                unchanged = {
                    _key(s) for s in before.segs
                    if s.net in scope and s.length < s.w and s in after.segs
                }
                require(
                    len(held) == len({tuple(s) for s in held}) and all(tuple(s) in unchanged for s in held),
                    "Stale held segment",
                )
        shapes(before, after, dp, plan["reach_mil"], moves=moves)
        evidence = measurements(before, after, dp, z, moves=moves)
        indexes = edits(before, after, set(pair_nets(dp)))
        require(all(g[key] == v for key, v in {**evidence, **indexes}.items()), "Stale reconstruction")
        gain += g["before"]["peak_mm"] - g["after"]["peak_mm"]
        parallel += min(
            g["coverage"][leg]["parallel_mm"] - g["old_coverage"][leg]["parallel_mm"] for leg in ("p", "n")
        )
    old, new = run_si(before), run_si(after)
    require(
        not old["issues"]
        and not new["issues"]
        and parallel_fit._si_ok(old, new)
        and _valid_returns(old, new, {key: (key[0], xy) for key, xy in moves.items()}),
        "SI or return regression",
    )
    paths = _paths(before, after, z, series, balanced=groups.keys())
    graph = explicit_graph.review(after, {n for d in before.diff_pairs for n in pair_nets(d)})
    return dict(
        gain_mm=gain,
        parallel_gain_mm=parallel,
        changed_segments=sum(len(g["segments"]) for g in groups.values()),
        removed_segments=sum(len(g["removed"]) for g in groups.values()),
        nets=len(after.nets()),
        vias=len(after.vias),
        moved_signal=len(moves),
        moved_ground=len(stitches),
        drills=safe_drills(after, after.vias),
        drill_overlap=via_contacts.audit(after)["smd_drill_overlap"],
        explicit=graph,
        grounds=ground_review.review(after, ground_review.declared(after)),
        metrics=new["metrics"],
        **paths,
    )
