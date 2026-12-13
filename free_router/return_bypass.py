"""Recover a shared return stitch by translating one assigned two-feed bypass."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import product

from . import fit_stitch, layout_relief, shunt
from .branch_route import safe_drills
from .control_maze import protected
from .copper import CopperGraph, connectivity_report, pad_trace_contacts
from .pair_path import _path
from .phase import _ends
from .return_balance import _xy
from .return_slide import _valid_returns
from .return_window import ReturnWindow
from .route_returns import _annulus, _covered
from .si import PlaneMap, run_si
from .spacing import SpacingIndex, separation, trace
from .via_relief import hole, inside, tail


def _binding(board, log, ref, net, locked):
    c = board.comps.get(ref)
    if (
        c is None
        or c.fixed
        or ref in log["options"]["locked_refs"]
        or len(c.pads) != 2
        or any(p.through or p.net in locked for p in c.pads)
    ):
        return
    g, p = sorted(c.pads, key=lambda pin: pin.net != net)
    owner = log.get("rail_targets", {}).get(p.net, {}).get("bypasses", {}).get(p.key)
    registered = board.source.get("spec", {}).get("analysis", {}).get("decap_owner", {})
    if g.net != net or not owner or registered.get(ref) != owner:
        return

    def contacts(pin):
        return [
            i
            for i, s in enumerate(board.segs)
            if s.net == pin.net and s.layer == c.side and pad_trace_contacts(pin, s)
        ]

    arms, ends = contacts(p), contacts(g)
    if len(arms) != 2 or len(ends) != 1:
        return
    idx = ends[0]
    leg = board.segs[idx]
    near, far = sorted(_ends(leg), key=lambda pt: math.dist(pt, _xy(g)))
    matches = [i for i, v in enumerate(board.vias) if v.net == net and _xy(v) == far]
    if math.dist(near, _xy(g)) > 0.1 or len(matches) != 1 or len(tail(board, board.vias[matches[0]])) != 1:
        return
    if any(board.segs[i].arc >= 0 or board.segs[i].scale != 1 for i in [*arms, idx]):
        return
    if any(min(math.dist(e, _xy(p)) for e in _ends(board.segs[i])) > 0.1 for i in arms):
        return
    return p, g, owner, arms, idx, matches[0]


def _sites(board, via, points, target, fills, pm):
    """Search both sides of the common chord, closest symmetric return first."""
    a, b = points
    span = math.dist(a, b)
    if not 0 < span < 2 * target:
        return
    mid = tuple((x + y) / 2 for x, y in zip(a, b))
    normal = ((a[1] - b[1]) / span, (b[0] - a[0]) / span)
    index = ReturnWindow(board, via.net, via.d, fills)
    layers = board.planes[via.net]
    for step in range(1, min(800, math.floor(math.sqrt(target**2 - span**2 / 4) * 8)) + 1):
        for sign in (-1, 1):
            point = tuple(round(x + sign * step * d / 8, 8) for x, d in zip(mid, normal))
            if not index._hit(point, via.d / 2, None) and _covered(pm, via.net, layers, point, via.d / 2):
                yield point


def _feeds(board, pad, indices, delta):
    choices = []
    for i in indices:
        s = board.segs[i]
        close, far = sorted(_ends(s), key=lambda pt: math.dist(pt, _xy(pad)))
        dst = tuple(round(v + d, 8) for v, d in zip(close, delta))
        ways = []
        for lines in shunt._routes(pad.net, s.layer, far, dst, s.w):
            if (
                lines
                and all(j.length >= s.w / 2 for j in lines)
                and sum(j.length for j in lines) <= s.length + 1e-7
            ):
                ways.append(lines)
        if not ways:
            return
        choices.append(ways)
    yield from product(*choices)


def _ground(board, part, g, delta, leg, via, saving, fills, pm, radius):
    # Keep each supply path plus the ground lead no longer than before.
    start = min(_ends(leg), key=lambda pt: math.dist(pt, _xy(g)))
    dst = tuple(round(x + d, 8) for x, d in zip(start, delta))
    original = next(o for o in shunt._pads(board.comps[g.comp]) if o.owner == g.key)
    moved = next(o for o in shunt._pads(part) if o.owner == g.key)
    margin = max(1.0, separation(original, hole(via)))
    # Preserve the existing lead length first, then try the nearest integer lengths.
    lo = max(1, math.ceil(leg.length - 2 * radius))
    hi = math.floor(leg.length + min(2 * radius, saving) + 1e-7)
    for length in [leg.length, *sorted(range(lo, hi + 1), key=lambda k: abs(k - leg.length))]:
        for i in range(8):
            end = tuple(
                round(x + length * d, 8)
                for x, d in zip(dst, (math.cos(i * math.pi / 4), math.sin(i * math.pi / 4)))
            )
            h = replace(via, x=end[0], y=end[1])
            if math.dist(_xy(via), end) > radius or separation(moved, hole(h)) < margin - 1e-7:
                continue
            if _annulus(fills, board.planes[g.net], end, h.d / 2) and _covered(
                pm, g.net, board.planes[g.net], end, h.d / 2
            ):
                yield h, replace(leg, x1=dst[0], y1=dst[1], x2=h.x, y2=h.y)


def _paths(board, pad, owner, z):
    return _path(board, [board.pad(owner), board.pad(pad.key)], z, branched=True)


def _candidates(board, binding, sites, stitch, fills, pm, radius, counts):
    p, g, _, arms, idx, vi = binding
    removed = {*arms, idx}
    base = replace(
        board,
        segs=[s for j, s in enumerate(board.segs) if j not in removed],
        vias=[v for j, v in enumerate(board.vias) if j not in (vi, stitch)],
    )
    space = layout_relief.indices(base, [p.comp], [])
    leg = board.segs[idx]
    offsets = range(-int(radius // 4) * 4, int(radius // 4) * 4 + 1, 4)
    for delta in sorted(product(offsets, repeat=2), key=lambda d: (math.hypot(*d), d)):
        if not 0 < math.hypot(*delta) <= radius:
            continue
        counts["placements"] += 1
        try:
            moved, changes = layout_relief.translated(base, [p.comp], delta, space)
        except ValueError:
            continue
        part = moved.comps[p.comp]
        pads = shunt._pads(part)
        fixed = SpacingIndex(moved, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
        for feeds in _feeds(board, p, arms, delta):
            power = feeds[0] + feeds[1]
            if any(not inside(board, trace(s)) or fixed.blocker(trace(s)) for s in power):
                continue
            saving = min(board.segs[j].length - sum(s.length for s in route) for j, route in zip(arms, feeds))
            for h, link in _ground(board, part, g, delta, leg, board.vias[vi], saving, fills, pm, radius):
                if any(not inside(board, o) or fixed.blocker(o) for o in [hole(h), trace(link)]):
                    continue
                if any(separation(hole(h), trace(s)) < 1e-6 for s in base.segs if s.net == g.net):
                    continue
                for site in sites:
                    v = replace(board.vias[stitch], x=site[0], y=site[1])
                    if any(
                        separation(hole(v), o) < fixed.required(hole(v), o)
                        for o in [*pads, hole(h), trace(link), *map(trace, power)]
                    ):
                        continue
                    trial = replace(moved, segs=moved.segs + power + [link], vias=board.vias.copy())
                    trial.vias[stitch], trial.vias[vi] = v, h
                    yield trial, changes[0], [len(s) for s in feeds]


def optimize(board, log, windows, z, *, radius=24, budget=64):
    """One bounded placement attempt on a complete, independently checked job."""
    if (
        not 0 < radius <= 60
        or not 0 < budget <= 256
        or not log.get("accepted")
        or not log.get("ground_targets")
    ):
        return
    locked = set(log["options"]["locked"]) | protected(board)
    si = run_si(board)
    pm = PlaneMap(board, si["config"])
    choices = fit_stitch.available(board, log, locked)
    counts = Counter()
    for key in sorted({w["pair"] for w in windows}):
        rows = [w for w in windows if w["pair"] == key]
        if len(rows) != 2 or len({r["signal"] for r in rows}) != 2 or len({r["ground"] for r in rows}) != 1:
            continue
        nets = {r["signal"] for r in rows}
        if nets & locked or not any(d["name"] == key and {d["p"], d["n"]} == nets for d in board.diff_pairs):
            continue
        common = set.intersection(*(set(r.get("necessary", [])) for r in rows))
        points = [tuple(r["center"]) for r in rows]
        if any(
            sum(v.net == r["signal"] and _xy(v) == point for v in board.vias) != 1
            for r, point in zip(rows, points)
        ):
            continue
        target = min(r["target_mil"] for r in rows)
        ground = rows[0]["ground"]
        pads = [v for v in board.vias if v.net == ground] + [p for p in board.nets()[ground] if p.through]
        grounds = {
            (r["signal"], pt): _xy(min(pads, key=lambda p: math.dist(_xy(p), pt)))
            for r, pt in zip(rows, points)
        }
        if len(set(grounds.values())) != 1:
            continue
        ids = fit_stitch.select(board, choices, si, grounds, set())
        if len(ids) != 1:
            continue
        stitch, fills = next(iter(ids.items()))
        for ref in sorted(s[10:] for s in common if s.startswith("component/")):
            binding = _binding(board, log, ref, ground, locked)
            if not binding:
                continue
            p, _, owner, arms, idx, vi = binding
            stripped = replace(
                board,
                comps={k: v for k, v in board.comps.items() if k != ref},
                segs=[s for i, s in enumerate(board.segs) if i not in [*arms, idx]],
                vias=[v for i, v in enumerate(board.vias) if i not in (vi, stitch)],
            )
            sites = list(_sites(stripped, board.vias[stitch], points, target, fills, pm))
            counts["sites"] += len(sites)
            if not sites:
                continue
            prior = _paths(board, p, owner, z)
            for t, move, legs in _candidates(board, binding, sites, stitch, fills, pm, radius, counts):
                if counts["trials"] >= budget:
                    return
                counts["trials"] += 1
                try:
                    validate(board, t, binding, stitch, fills, si, z, prior)
                except ValueError as error:
                    counts[str(error)] += 1
                    continue
                return t, {
                    "pair": key,
                    "placement": move,
                    "feeds": arms,
                    "segments": legs,
                    "ground_line": idx,
                    "ground_via": vi,
                    "stitch": stitch,
                    "checks": dict(counts),
                    "target_mil": target,
                }


def validate(board, t, binding, stitch, fills, si, z, prior):
    p, _, owner, _, idx, vi = binding
    ix = SpacingIndex(t, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    items = [trace(s) for s in t.segs[len(board.segs) - 3 :]] + [hole(t.vias[i]) for i in (vi, stitch)]
    if any(ix.blocker(o) or not inside(t, o) for o in items):
        raise ValueError("Blocked bypass")
    safe_drills(t, [t.vias[vi], t.vias[stitch]])
    fit_stitch.validate(t, {stitch: fills}, si)
    if any(connectivity_report(t, CopperGraph(t)).values()):
        raise ValueError("Open bypass")
    after = _paths(t, p, owner, z)
    if (
        len(after["transitions"]) != 1
        or after["mm"] + t.segs[-1].length * 0.0254 > prior["mm"] + board.segs[idx].length * 0.0254 + 1e-7
    ):
        raise ValueError("Longer bypass")
    final = run_si(t)
    if final["issues"] or not _valid_returns(si, final, {}):
        raise ValueError("Return regression")
