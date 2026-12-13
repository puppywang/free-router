"""Paired escape through opposed switches, with one layer change per connector leg."""

from __future__ import annotations

import math
from dataclasses import replace

from . import coupled_maze as cm
from . import joint, transit, tree_balance, tree_feeds, tree_paths
from . import side_trees as st
from .link_job import require
from .model import Comp, Pad, PadShape, Seg
from .transit import _coord as xy


def _project(b, d, polarity):
    """Tap the nearest horizontal rail without leaving a duplicate edge underneath the stub."""
    n = d.pair[polarity]
    for ref in d.loads:
        p = st.pin(b, ref, n)
        spans = [
            (i, s)
            for i, s in enumerate(b.segs)
            if s.net == n
            and s.layer == "Top"
            and abs(s.y1 - s.y2) < 1e-7
            and min(s.x1, s.x2) < p.x < max(s.x1, s.x2)
        ]
        require(spans, "No rail beneath " + p.key)
        i, s = min(spans, key=lambda r: abs(r[1].y1 - p.y))
        split = [replace(s, x2=p.x), replace(s, x1=p.x)]
        stub = cm._lines(n, s.layer, s.w, [xy(p), (p.x, s.y1)])
        b = replace(b, segs=b.segs[:i] + split + b.segs[i + 1 :] + stub)
    st._spacing(b, d.names)
    return b


def _bank_spine(b, d, prior, skew, budget, log):
    # Force the coupled search between the bank and the component immediately below.
    a, z = sorted((st.pin(b, k, d.pair["n"]) for k in d.loads), key=lambda p: p.x)
    require(abs(a.y - z.y) < 0.1 and a.x < z.x, "No horizontal tap bank")
    x = (a.x + z.x) / 2
    edges = [
        c.bbox[3]
        for c in b.comps.values()
        if c.side == "Top" and c.bbox[0] <= x <= c.bbox[2] and c.bbox[3] < a.y
    ]
    require(edges, "No lower bank boundary")
    gap = d.pair["gap_mil"]
    w = d.pair["width_mil"]
    lo, hi = round(max(edges) + gap / 2), round(a.y - gap)
    require(hi - lo > 2 * w + 3 * gap, "Tap window too narrow")
    key = "~bank_window"
    require(key not in b.nets() and all(s.net != key for s in b.segs + b.vias), "Occupied search identifier")
    fences = [Seg(key, "Top", x, u, x, v, w) for u, v in ((b.outline[1], lo), (hi, b.outline[3]))]
    guarded = replace(b, segs=b.segs + fences)
    step = math.floor(w + b.rules.pitch_of(d.pair["p"]))
    q = st.spine(guarded, d, prior, step, skew, budget, log, False)
    log[d.clamp]["window"] = (x, lo, hi)
    return _project(replace(q, segs=[s for s in q.segs if s.net != key]), d, "n")


def _inner(b, d, prior, skew, budget, log, reserved):
    b = _bank_spine(b, d, prior, skew, budget, log)
    ends = st._pins(b, d.clamp, d.pair)
    w = d.pair["width_mil"]
    for pad, k in zip(ends, d.switches, strict=True):
        b = st._connect(b, pad.net, st.pin(b, k, pad.net), "Top", 8, min(budget, 6200), xy(pad))
    x = round((ends[0].x + ends[0].w / 2 + 12 + d.pair["gap_mil"]) / w) * w
    y = b.comps[d.clamp].y
    dy = math.ceil(24 / w) * w
    sites = [(x, y - dy), (x, y + dy)]
    for pad, site in zip(ends, sites, strict=True):
        b = st._site(b, pad.net, site, xy(pad))
    b, tuning = tree_balance.connector(b, d, *sites, skew, reserved, avoid_plated=True)
    log[d.socket] = dict(sites=sites, connector_balance=tuning)
    return b


def _trunk(b, d, prior, budget, log, step):
    """Exit a pair of temporary goals beside the clamp and continue to the real pads."""
    w = d.pair["width_mil"]
    a, z = st._pins(b, d.clamp, d.pair)
    clamp = b.comps[d.clamp]
    pitch = math.ceil(b.rules.pitch_of(a.net))
    x = math.floor(clamp.bbox[2] / w) * w
    y = clamp.y - round((clamp.y - clamp.bbox[1] + 3 * pitch + w) / w) * w
    pts = [(x, y), (x + pitch + round(d.pair["gap_mil"]), y)]
    key = "~paired_entry"
    require(key not in b.comps, "Occupied search identifier")
    # Keep the copper keepouts at all real terminals, including the protection pads.
    zone = transit._span(st._guards(b, prior), d, [d.host])
    pads = [
        Pad(key, str(i), p.net, *pt, w, w, geometry=(PadShape("circle", "Top", (pt,), w / 2),))
        for i, (p, pt) in enumerate(zip((a, z), pts, strict=True))
    ]
    port = Comp(key, "", *pts[0], 0, (x - w, y - w, pts[-1][0] + w, y + w), pads)
    zone = replace(zone, comps={**zone.comps, key: port})
    maze = cm.PairMaze(
        zone, d.pair, budget=budget, step=step, via_limit=0, escape_directions={p.key: (0, -1) for p in pads}
    )
    path = next(maze.search(reverse=True, weight=2), None)
    require(path is not None, "No coupled approach to " + d.clamp)
    lines = list(path[0].segs)
    for pad, pt in zip((a, z), pts, strict=True):
        elbow = (pt[0], round(pad.y - pt[0] + pad.x, 5))
        require(pt[0] > pad.x and elbow[1] > pt[1], "No diagonal landing at " + pad.key)
        lines += cm._lines(pad.net, "Top", w, [pt, elbow, xy(pad)])
    q = replace(b, segs=b.segs + lines)
    st._spacing(q, d.names)
    log[d.clamp] = dict(states=maze.states, step=step, reverse=True, entry=pts)
    return q


def _upper(b, d, budget, log):
    """Reach the upper staggered row using the slot below the first intervening pin."""
    w = d.pair["width_mil"]
    pads = st._pins(b, d.clamp, d.pair)
    a, z = st._pins(b, d.socket, d.pair)
    pitch = math.ceil(b.rules.pitch_of(a.net))
    below = sorted(
        (p.y for p in b.comps[d.socket].pads if p.through and abs(p.x - a.x) < 0.1 and p.y < a.y), reverse=True
    )
    require(a.x < z.x and len(below) >= 2, "No staggered upper port slot")
    mid = round(sum(below[:2]) / 2, 5)
    join = math.ceil((mid + pitch) / w) * w
    radius = math.ceil(a.w / 2)
    bend = math.ceil(radius / w) * w
    c = b.comps[d.clamp]
    x = c.x + w
    dy = math.ceil((pads[1].y - pads[0].y) / 2 - 2 * w)
    lo, hi = c.y - dy, c.y + dy
    sites = [(x, lo), (x, hi)]
    require(
        dy > 0
        and hi + radius + pitch < mid - bend
        and x + bend < z.x - z.y + mid
        and x - pitch + a.y - join < a.x
        and join < a.y
        and mid < z.y,
        "Insufficient connector escape",
    )
    for pad, k, site in zip(pads, d.switches, sites, strict=True):
        b = st._site(b, pad.net, site, xy(pad))
        b = st._connect(b, pad.net, st.pin(b, k, pad.net), "Top", 8, min(budget, 12000), site)
    side = x - pitch
    first = [
        sites[0],
        (x - 2 * pitch, lo + 2 * pitch),
        (x - 2 * pitch, hi + radius),
        (side, hi + radius + pitch),
        (side, join),
        (side + a.y - join, a.y),
        xy(a),
    ]
    second = [sites[1], (x, mid - bend), (x + bend, mid), (z.x - z.y + mid, mid), xy(z)]
    log[d.socket] = dict(sites=sites, slot=mid)
    q = replace(b, segs=b.segs + cm._lines(a.net, "Bottom", w, first) + cm._lines(z.net, "Bottom", w, second))
    return _project(q, d, "p")


def balance(b, d, skew):
    """Correct common length first. Restrict subsequent corrections to the affected arm."""
    log = {}
    for target in ("clamp", "switch", "connector"):
        key = target + "_delta_mm"
        delta = tree_paths.measure(b, d)[key]
        if abs(delta) <= skew:
            continue
        p, n = st.pair_nets(d.pair)
        short, long = (p, n) if delta < 0 else (n, p)
        region = tree_paths.tuning_region(b, d, short, target)
        for trial, meta in joint.tune_length(b, short, long, abs(delta), region=region):
            try:
                st._spacing(trial, d.names)
                require(abs(tree_paths.measure(trial, d)[key]) <= skew, "Residual skew")
            except ValueError:
                continue
            b = trial
            log[target] = meta
            break
        else:
            raise ValueError("No eligible tuning region for " + target)
    return b, log


def route(board, trees, prior, ref, skew, budget, log, *, reserved=False):
    outer, inner = trees
    b = _inner(board, inner, prior, skew, budget, log, reserved)
    b, feeds = tree_feeds.shared(b, inner.names, ref)
    errors = []
    pitch = b.rules.pitch_of(outer.pair["p"])
    for step in (
        round(pitch + outer.pair["width_mil"] / 2),
        round(pitch + outer.pair["width_mil"]),
        round(pitch),
    ):
        try:
            q = _trunk(b, outer, prior, budget, log, step)
            q = _upper(q, outer, budget, log)
            r, changes = balance(q, outer, skew)
            paths = tree_paths.inspect(r, trees, skew)
            checks = tree_feeds.measure(r, inner.names | outer.names)
            require(all(c["cap"] == ref for c in checks), "Different reference contact")
        except ValueError as exc:
            errors.append(dict(step=step, reason=str(exc)))
            continue
        log[outer.socket].update(tuning=changes, failed=errors)
        return r, feeds, paths
    log["rejected_steps"] = errors
    raise ValueError("No complete opposed tree through " + outer.clamp)
