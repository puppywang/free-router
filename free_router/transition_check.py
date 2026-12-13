"""Rebuild path, via and coverage evidence for a fixed-length transition fit."""

from __future__ import annotations

from . import (
    explicit_graph,
    fit_stitch,
    ground_review,
    launch_fit,
    parallel_fit,
    transition_balance,
    via_contacts,
)
from .branch_route import safe_drills
from .control_maze import protected
from .link_job import require
from .pair_path import transition_profile
from .phase import _ends, _masked
from .refine import _chain, pair_nets, quality
from .return_balance import _xy
from .return_slide import _valid_returns
from .route_pairs import _check_copper
from .si import run_si
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside


def _signatures(b, names, masked):
    """Compare contact identities. Ignore only cap area buried inside a direct lead."""
    result = set()
    for r in via_contacts.audit(b)["contacts"]:
        i = r["index"]
        for pad in r["pads"]:
            result.add((i, pad["key"], pad["layer"], pad["drill_touches"]))
        for c in r["traces"]:
            j = c["segment"]
            if r["net"] in masked and _masked(hole(b.vias[i]), trace(b.segs[j]), b.segs):
                continue
            result.add((i, j))
    ids = [i for i, s in enumerate(b.segs) if s.net in names]
    pad_count = sum(len(p.geometry) for p in b.pads)
    result.update(("pad", i, j) for i, j in parallel_fit._landings(b, ids) if j < pad_count)
    return result


def _vertices(before, after, names):
    seen, reverse = {}, {}
    for s, t in zip(before.segs, after.segs, strict=True):
        if s.net not in names:
            require(s == t, "Changed other net")
            continue
        require(
            (s.layer, s.net, s.w, s.arc, s.scale) == (t.layer, t.net, t.w, t.arc, t.scale)
            and t.length >= min(s.w, s.length) - 2e-6,
            "Changed trace",
        )
        dx, dy = s.x2 - s.x1, s.y2 - s.y1
        ux, uy = t.x2 - t.x1, t.y2 - t.y1
        require(abs(dx * uy - dy * ux) <= 1e-6 * s.length and dx * ux + dy * uy > 0, "Changed heading")
        for p, q in zip(_ends(s), _ends(t), strict=True):
            require(
                seen.setdefault((s.net, p), q) == q and reverse.setdefault((s.net, q), p) == p,
                "Splice or merge",
            )
    for v, w in zip(before.vias, after.vias, strict=True):
        if v.net in names:
            require(seen.get((v.net, _xy(v))) == _xy(w), "Lost via centre")
    for n in names:
        for b in (before, after):
            _chain(b, n, [s for s in b.segs if s.net == n], [v for v in b.vias if v.net == n])
    return max(
        (max(abs(a - b) for a, b in zip(p, q, strict=True)) for (_, p), q in seen.items()), default=0.0
    )


def review(before, after, plan, z, series, *, coordinated=False):
    from .parallel_job import _paths

    groups = {g["pair"]: g for g in plan["groups"]}
    defs = {d["name"]: d for d in before.diff_pairs}
    require(
        0 < len(groups) == len(plan["groups"])
        and groups.keys() <= defs.keys()
        and before.diff_pairs == after.diff_pairs,
        "Wrong pair scope",
    )
    if plan.get("sweep_vias"):
        require(plan.get("protect_launches"), "Sweep requires launch protection")
    names = {n for k in groups for n in pair_nets(defs[k])}
    masked = {n for k, g in groups.items() if g["masked_caps"] for n in pair_nets(defs[k])}
    locked = protected(before) | set(plan["locked"])
    require(not locked.intersection(names), "Protected pair")
    motion = _vertices(before, after, names)
    require(_signatures(before, names, masked) == _signatures(after, names, masked), "Changed contact")
    _check_copper(after, names)
    changes = {i for i, s in enumerate(before.segs) if s != after.segs[i]}
    index = SpacingIndex(after, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    actual = {i for i, v in enumerate(before.vias) if v != after.vias[i]}
    stitches = [i for g in groups.values() for i in g["stitches"]]
    signal = [i for g in groups.values() for i in g["signal_vias"]]
    require(
        len(actual) == len(signal) + len(stitches) and actual == set(stitches + signal),
        "Unreported via movement",
    )
    choices = transition_balance.available(before, locked) if plan["move_stitches"] else {}
    require(set(stitches) <= choices.keys(), "Ground via is not an isolated stitch")
    moves = {}
    for i in actual:
        v, w = before.vias[i], after.vias[i]
        require(
            (v.net, v.d, v.drill) == (w.net, w.d, w.drill)
            and inside(after, hole(w))
            and not index.blocker(hole(w)),
            "Changed via geometry or clearance",
        )
        if i in signal:
            moves[v.net, _xy(v)] = (w.net, _xy(w))
        motion = max(motion, abs(v.x - w.x), abs(v.y - w.y))
    require(motion <= plan["reach_mil"] + 1e-6, "Outside motion box")
    old, new = run_si(before), run_si(after)
    require(
        not old["issues"]
        and not new["issues"]
        and parallel_fit._si_ok(old, new)
        and _valid_returns(old, new, moves),
        "SI or return regression",
    )
    fit_stitch.validate(after, {i: choices[i][2] for i in stitches}, old)
    require(bool(plan.get("shared_returns")) == ("owners" in plan), "Missing shared-return contract")
    if stitches or plan.get("shared_returns"):
        from .shared_stitch import evidence

        owners = evidence(before, after, old, new, locked)
        if plan.get("shared_returns"):
            require(plan["move_stitches"] and plan["owners"] == owners, "Stale reference owners")
        else:
            scope_by_site = {i: pair_nets(defs[n]) for n, g in groups.items() for i in g["stitches"]}
            require(
                all(row["net"] in scope_by_site[row["via"]] for row in owners),
                "Undeclared shared return",
            )
    gain = parallel = 0.0
    for name, g in groups.items():
        d = defs[name]
        scope = pair_nets(d)
        for turn in [g, *g.get("history", [])]:
            if "sweep" in turn:
                from .via_sweep import check_sweep

                require(plan.get("sweep_vias"), "Undeclared via sweep")
                check_sweep(turn["sweep"], len(turn["after"]["steps"]), choices)
        if plan.get("protect_launches"):
            launch_fit.check(before, after, d)
        ids = [i for i in sorted(changes) if before.segs[i].net in scope]
        require(
            ids
            and ids == g["segments"]
            and sorted(i for i in signal if before.vias[i].net in scope) == g["signal_vias"],
            "Changed edit list",
        )
        for j in ids:
            o = trace(after.segs[j])
            require(inside(after, o) and not index.blocker(o, d["gap_mil"]), "Trace clearance")
        copper = {i: s for i, s in enumerate(before.segs) if s.net in scope}
        for i, bound in transition_balance._crests(before, d, copper):
            require(after.segs[i].length >= bound - 2e-6, "Short crest")
        a, b = (parallel_fit.measure(t, d) for t in (before, after))
        require(
            a == g["old_coverage"] and b == g["coverage"] and transition_balance._nondecreasing(a, b),
            "Coverage regression",
        )
        parallel += min(b[k]["parallel_mm"] - a[k]["parallel_mm"] for k in ("p", "n"))
        first, last = (transition_profile(t, quality(t, d, z)["path"], z) for t in (before, after))
        require(first == g["before"] and last == g["after"], "Changed prefix measurements")
        gain += first["peak_mm"] - last["peak_mm"]
    checks = _paths(before, after, z, series, balanced=groups.keys(), coordinated=coordinated)
    graph = explicit_graph.review(after, {n for d in before.diff_pairs for n in pair_nets(d)})
    return dict(
        gain_mm=gain,
        parallel_gain_mm=parallel,
        changed_segments=len(changes),
        nets=len(after.nets()),
        vias=len(after.vias),
        moved_signal=len(signal),
        moved_ground=len(stitches),
        max_axis_move_mil=motion,
        drills=safe_drills(after, after.vias),
        drill_overlap=via_contacts.audit(after)["smd_drill_overlap"],
        explicit=graph,
        grounds=ground_review.review(after, ground_review.declared(after)),
        metrics=new["metrics"],
        **checks,
    )
