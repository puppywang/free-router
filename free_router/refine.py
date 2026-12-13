"""Refine completed point-to-point pairs without changing other nets or placement."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import math

from .copper import CopperGraph, connectivity_report, pad_copper_distance
from .io_easyeda import _dsn_layer
from .model import ALL_LAYERS
from .pair_path import channels, measure
from .si import SI_DEFAULTS, check_diffpairs, run_si
from .spacing import Shape, SpacingIndex, trace


def pair_nets(dp):
    return dp["p"], dp["n"]


def quality(board, dp, z):
    path = measure(board, dp, z)
    nets = pair_nets(dp)
    classes = {n: {"class": "diff", "weight": 1} for n in nets}
    cfg = {**SI_DEFAULTS, **(board.source.get("spec", {}).get("analysis") or {})}
    rows = check_diffpairs(board, classes, cfg)
    if len(rows) != 1:
        raise ValueError("No unique SI pair")
    row = rows[0]
    budget = dp.get("max_skew_mm")
    if type(budget) not in (float, int) or not math.isfinite(budget) or budget < 0:
        raise ValueError("Explicit max_skew_mm required")
    limit = max(60., 4 * board.rules.pitch_of(dp["p"]))
    return dict(path=path, max_skew_mm=budget, via_limit_mil=limit,
                unpaired_vias=len(row["unpaired_vias"]),
                uncoupled_mid_mm=row["uncoupled_mid_mm"], layer_mismatch_mm=row["layer_mismatch_mm"])


def reasons(old, new, max_growth):
    """Geometric hard limits take precedence over coupling gains."""
    path, prev = new["path"], old["path"]
    why = []
    if not path["symmetric"]:
        why.append("transition_sequence")
    if path["skew_mm"] > new["max_skew_mm"] + 1e-9:
        why.append("physical_skew")
    if new["unpaired_vias"] or any(d > new["via_limit_mil"] for d in path["via_separations_mil"]):
        why.append("via_position")
    if any(len(path[k]["transitions"]) > len(prev[k]["transitions"]) for k in ("p", "n")):
        why.append("extra_transitions")
    if any(path[k]["mm"] > prev[k]["mm"] * (1 + max_growth) + 1e-9 for k in ("p", "n")):
        why.append("path_growth")
    fields = ("uncoupled_mid_mm", "unpaired_vias", "layer_mismatch_mm")
    if any(new[f] > old[f] for f in fields):
        why.append("coupling_regression")
    if (all(new[f] == old[f] for f in fields) and prev["symmetric"]
            and prev["skew_mm"] <= new["max_skew_mm"]
            and all(d <= old["via_limit_mil"] for d in prev["via_separations_mil"])):
        why.append("no_gain")
    return why


def rank(q):
    path = q["path"]
    return (q["uncoupled_mid_mm"], q["layer_mismatch_mm"], path["p"]["vias"],
            path["p"]["mm"] + path["n"]["mm"], path["skew_mm"])


def _chain(board, net, segs, vias):
    """Require one open, unbranched chain with explicit via-centre vertices."""
    adj = {}
    ends = Counter()
    def link(a, b):
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
        ends.update((a, b))

    for s in segs:
        link((s.layer, s.x1, s.y1), (s.layer, s.x2, s.y2))
    for v in vias:
        hits = [key for key in adj if key[1:] == (v.x, v.y)]
        if len(hits) != 2:
            raise ValueError(f"Via needs two layer landings on {net}")
        link(*hits)
    leaves = [k for k, count in ends.items() if count == 1]
    if len(leaves) != 2 or max(ends.values()) > 2:
        raise ValueError(f"Missing, branched or cyclic trace on {net}")
    todo, seen = [leaves[0]], set()
    while todo:
        node = todo.pop()
        seen.add(node)
        todo.extend(adj[node] - seen)
    if len(seen) != len(adj):
        raise ValueError(f"Detached copper on {net}")
    pads = board.nets()[net]
    hits = [[p.key for p in pads if pad_copper_distance(p, *end) == 0.] for end in leaves]
    if not all(len(h) == 1 for h in hits) or hits[0] == hits[1]:
        raise ValueError(f"Trace must terminate inside each pad on {net}")


def splice(board, seed, dp, *, via_sizes=()):
    """Copy only the requested pair; enforce the target board's width, drill and layers."""
    spec = board.source.get("spec", {})
    nets = pair_nets(dp)
    drills = {(v.d, v.drill) for v in board.vias} | set(via_sizes)
    segs, vias = [], []
    changed = 0
    for net in nets:
        width = dp.get("width_mil", board.rules.width_of(net))
        rule = spec.get("net_rules", {}).get(net, {})
        allowed = {_dsn_layer(x) for x in rule.get("layers", board.layers)}
        if not math.isfinite(width) or width <= 0 or width < spec.get("min_width", 0):
            raise ValueError(f"Invalid width on {net}")
        for s in seed.segs:
            if s.net != net:
                continue
            if (s.arc >= 0 or s.layer not in allowed or s.layer not in board.layers
                    or not all(math.isfinite(x) for x in (s.x1, s.y1, s.x2, s.y2, s.w))
                    or s.length <= 0 or s.w <= 0):
                raise ValueError(f"Invalid segment or layer on {net}")
            changed += abs(width - s.w) > 1e-6
            segs.append(replace(s, w=width))
        for v in seed.vias:
            if v.net != net:
                continue
            matches = [(d, drill) for d, drill in drills if abs(d - v.d) < 1e-5 and 0 < drill < d]
            if len(matches) != 1 or not all(math.isfinite(x) for x in (v.x, v.y)):
                raise ValueError(f"Unknown or ambiguous through-via dimensions on {net}")
            d, drill = matches[0]
            vias.append(replace(v, d=d, drill=drill))
        _chain(board, net, [s for s in segs if s.net == net], [v for v in vias if v.net == net])
    index = SpacingIndex(board, nets)
    pair_index = SpacingIndex(replace(board, comps={}, segs=[], vias=[]))
    pair_gap = float(dp.get("gap_mil", 0))
    if not math.isfinite(pair_gap) or pair_gap < 0:
        raise ValueError("Invalid pair gap")
    x, y, u, v = board.outline
    margin = float(spec.get("edge_margin", 0))
    shapes = [trace(s) for s in segs]
    shapes.extend(Shape(h.net, ALL_LAYERS, ((h.x, h.y),), h.d / 2, h.net, "Via") for h in vias)
    for shape in shapes:
        x0, y0, x1, y1 = shape.bounds(margin)
        if not (x <= x0 <= x1 <= u and y <= y0 <= y1 <= v):
            raise ValueError(f"Board edge on {shape.net}")
        blocker = index.blocker(shape) or pair_index.blocker(shape, pair_gap)
        if blocker:
            raise ValueError(f"Clearance on {shape.net} to {blocker.owner}")
        pair_index.add(shape)
    return replace(board, segs=[s for s in board.segs if s.net not in nets] + segs,
                   vias=[v for v in board.vias if v.net not in nets] + vias), changed


def _other_issues(si):
    return {(r["kind"], tuple(sorted(r["nets"]))): r["severity"] for r in si["issues"]
            if r["kind"] != "si_diffpair"}


def assess(board, seed, dp, z, before, si, max_growth, series=(), *, repair_gap=False):
    """Return a revalidated board or the rejection evidence, never partial edits."""
    info = {"rejected": []}
    try:
        candidate, count = splice(board, seed, dp)
        q = quality(candidate, dp, z)
        info.update(after=q, adjusted_widths=count, rejected=reasons(before, q, max_growth))
        if repair_gap and info["rejected"] == ["no_gain"]:
            # splice has just checked every new pair clearance. Require an actual
            # old gap violation to count unchanged SI metrics as an improvement.
            index = SpacingIndex(replace(board, comps={}, segs=[], vias=[]))
            for s in board.segs:
                if s.net in pair_nets(dp):
                    if index.blocker(trace(s), dp["gap_mil"]):
                        info.update(rejected=[], gap_restored=True)
                        break
                    index.add(trace(s))
        if info["rejected"]:
            return None, info
        if series:
            info["channels"] = channels(candidate, series, z)
            if not all(c["accepted"] for c in info["channels"]):
                raise ValueError("channel_skew")
        if any(connectivity_report(candidate, CopperGraph(candidate)).values()):
            raise ValueError("Incomplete board or dangling copper")
        after = run_si(candidate)
        for key in ("si_return_missing", "si_stubs", "si_stub_mm", "si_via_stubs",
                    "si_split_crit", "si_slot_crit", "si_noref_crit_mm"):
            if after["metrics"].get(key, 0) > si["metrics"].get(key, 0):
                info["rejected"].append(key)
        original = _other_issues(si)
        for key, severity in _other_issues(after).items():
            if severity > original.get(key, -1):
                info["rejected"].append(key[0])
        if any(r["missing"] and r["net"] in pair_nets(dp) for r in after["return_paths"]):
            info["rejected"].append("missing_return")
        if q["path"]["p"]["vias"] and not after["metrics"]["planes"]:
            info["rejected"].append("no_reference_planes")
        if info["rejected"]:
            return None, info
        return candidate, info
    except ValueError as error:
        info["rejected"].append(str(error))
        return None, info
