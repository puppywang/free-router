"""Balance the port and switch paths of a fork sharing two coupled layer transitions."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import islice

from . import coupled_maze as cm
from . import joint, tree_paths, via_relief
from . import side_trees as st
from .branch_route import safe_drills
from .link_job import require
from .model import Via
from .refine import pair_nets
from .transit import _coord as xy
from .transit import _spacing


def switch_sites(b, outer, inner):
    """Straddle the pair leaving the first switch pad, in the channel below the row."""
    last = outer.switches[1]
    a = st.pin(b, last, outer.pair["n"])
    z = st.pin(b, last, inner.pair["n"])
    w = inner.pair["width_mil"]
    require(a.x < z.x and a.h > a.w and abs(a.y - z.y) < 0.1, "Unsupported switch row")
    clearance = 12 + inner.pair["gap_mil"] + w / 2
    h = math.floor((a.y - a.h / 2 - clearance) / w) * w
    pitch = math.ceil(b.rules.pitch_of(outer.pair["n"]))
    left = math.floor((a.x - pitch - clearance) / w) * w
    right = math.ceil((a.x + clearance) / w) * w
    require(24 < right - left <= 60, "No paired switch window")
    return (left, h), (right, h)


def _forward(b, n, pt):
    """Fork from an interior point of the lower trunk without overlapping its external copper."""
    x, y = pt
    w = b.rules.width_of(n)
    v = Via(n, x, y, 24, 12)
    for i, s in enumerate(b.segs):
        if s.net != n or s.layer != "Top" or not y < s.y1 < y + 6 * w or abs(s.y1 - s.y2) > 1e-7:
            continue
        dx = s.y1 - y
        start = math.floor((x - dx - 2 * w) / w) * w
        if not s.x1 + 2 * w < start < x < s.x2 - 2 * w:
            continue
        fork = (start, s.y1)
        lines = cm._lines(n, "Top", w, [fork, (start + dx, y), pt])
        if not via_relief._valid(b, st._index(b), v, dict(enumerate(lines))):
            continue
        split = [replace(s, x2=start), replace(s, x1=start)]
        return replace(b, segs=b.segs[:i] + split + b.segs[i + 1 :] + lines, vias=b.vias + [v])
    raise ValueError("No forward split to the lower via")


def _fork(b, d, low, high, sites):
    """Peel off the coupled branch between two pairs of vias, away from the connector exit."""
    p, n = pair_nets(d.pair)
    for net, ref, site in zip((p, n), d.switches, sites):
        b = st._site(b, net, site, xy(st.pin(b, ref, net)))
    w = d.pair["width_mil"]
    pitch = math.ceil(b.rules.pitch_of(p))
    x, y = low
    h = high[1]
    sx, sy = sites[0]
    right = sites[1][0]
    first = h - pitch
    front = math.ceil(1.5 * pitch)
    land = 5 * w
    bypass = math.ceil(math.sqrt(2) * (12 + d.pair["gap_mil"] + w / 2) + 1)
    corner = sx - bypass - pitch - 1
    end = sy + land
    p_pts = [low, (x + first - y, first), (sx - sy + first, first), sites[0]]
    n_pts = [
        high,
        (sx - sy + h - front, h),
        (corner, sy + corner - sx + front),
        (corner, sy + corner - sx + bypass),
        (sx + land - bypass, end),
        (right - land, end),
        sites[1],
    ]
    require(
        x + first - y < sx - sy + first
        and x < sx - sy + h - front < corner
        and sx + land - bypass < right - land,
        "Switch escape folded back",
    )
    return replace(b, segs=b.segs + cm._lines(p, "Bottom", w, p_pts) + cm._lines(n, "Bottom", w, n_pts))


def _trim_switch(b, d, site, limit):
    delta = tree_paths.measure(b, d)["switch_delta_mm"]
    if abs(delta) <= limit:
        return b, {}
    n = d.pair["p"]
    require(delta < 0, "Switch tap order")
    for i, s in enumerate(b.segs):
        if s.net != n or s.layer != "Top" or (s.x1, s.y1) != site:
            continue
        pitch = math.ceil(b.rules.pitch_of(n))
        for count in (2, 1, 3):
            amplitude = -delta / 0.0254 / (2 * (math.sqrt(2) - 1) * count)
            start = (s.length - 2 * count * amplitude - (2 * count - 1) * pitch) / 2
            if start < pitch * 0.7 or not s.w <= amplitude <= 12 * s.w:
                continue
            for sign in (-1, 1):
                lines = joint._teeth(s, start, pitch, count, amplitude, sign)
                candidate = replace(b, segs=b.segs[:i] + lines + b.segs[i + 1 :])
                try:
                    _spacing(candidate, d.names)
                except ValueError:
                    continue
                return candidate, dict(before_mm=delta, amplitude_mil=amplitude, count=count, sign=sign)
    raise ValueError("No isolated switch leg for skew correction")


def compensate(b, d, site, limit):
    """Use a bounded number of chamfered folds on the private connector segment only."""
    delta = tree_paths.measure(b, d)["connector_delta_mm"]
    if abs(delta) <= limit:
        return b, {}
    p = d.pair["p"]
    require(delta < 0, "Connector tap order")
    for i, s in enumerate(b.segs):
        if s.net != p or s.layer != "Bottom" or (s.x1, s.y1) != site or s.x1 != s.x2 or s.y1 <= s.y2:
            continue
        pitch = math.ceil(b.rules.pitch_of(p))
        bend = 2 * s.w
        span = 5 * pitch
        stride = span + 3 * pitch
        for count in range(1, 7):
            amp = -delta / 0.0254 / (2 * count) + (4 - 2 * math.sqrt(2)) * bend
            margin = (s.length - stride * count + 3 * pitch) / 2
            if margin < 2 * pitch or span <= 4 * bend or not 2 * bend + s.w < amp <= 10 * pitch:
                continue
            x = s.x1
            pts = [(x, s.y1)]
            for j in range(count):
                start = s.y1 - margin - stride * j
                end = start - span
                pts.extend(
                    [
                        (x, start),
                        (x + bend, start - bend),
                        (x + amp - bend, start - bend),
                        (x + amp, start - 2 * bend),
                        (x + amp, end + 2 * bend),
                        (x + amp - bend, end + bend),
                        (x + bend, end + bend),
                        (x, end),
                    ]
                )
            pts.append((x, s.y2))
            lines = cm._lines(p, s.layer, s.w, pts)
            trial = replace(b, segs=b.segs[:i] + lines + b.segs[i + 1 :])
            try:
                _spacing(trial, d.names)
            except ValueError:
                continue
            return trial, dict(before_mm=delta, amplitude_mil=amp, count=count, bend_mil=bend)
    raise ValueError("No private connector segment with sufficient room for skew correction")


def balance_taps(b, d, skew, log):
    """Reattach the two planar switch arms without tuning the common driver-to-port paths."""
    p, n = pair_nets(d.pair)
    a, z = [xy(st.pin(b, ref, net)) for net, ref in zip((p, n), d.switches)]

    def outgoing(net, start):
        rows = [s for s in b.segs if s.net == net and (s.x1, s.y1) == start]
        require(len(rows) == 1, "Ambiguous switch arm on " + net)
        return rows[0]

    def end(s):
        return s.x2, s.y2

    h = outgoing(p, a)
    i = outgoing(p, end(h))
    legs = [s for s in b.segs if s.net == p and end(s) == end(i) and s.x1 == s.x2 and s.y1 < s.y2]
    require(len(legs) == 1, "No vertical parent for the switch arm")
    rail = legs[0]
    old = outgoing(n, z)
    root = outgoing(n, end(old))
    require(end(root) == xy(st.pin(b, d.clamp, n)), "Need an arm rooted at the clamp")
    bend = outgoing(n, end(root))
    x, y = end(bend)
    w = d.pair["width_mil"]
    pitch = math.ceil(b.rules.pitch_of(p))
    before = tree_paths.measure(b, d)
    keep = [s for s in b.segs if s not in (h, i, rail, old, root)]
    for gap in (pitch, pitch + w, 2 * pitch):
        across = math.ceil(y) + gap
        points = [z, (z[0], across + 3 * w), (z[0] + 3 * w, across), (x + y - across, across), (x, y)]
        if not (z[1] > across + 3 * w and z[0] + 3 * w < x + y - across):
            continue
        negative = cm._lines(n, "Top", w, points)

        def candidate(shift):
            j = cm._round((rail.x2, rail.y2 - shift))
            turn = j[0] - (a[1] - j[1])
            require(
                rail.y1 + pitch < j[1] < rail.y2 - pitch and j[1] < a[1] and turn > a[0] + pitch,
                "Tap beyond available rail",
            )
            positive = cm._lines(p, "Top", w, [a, (turn, a[1]), j])
            split = [replace(rail, y2=j[1]), replace(rail, y1=j[1])]
            return replace(b, segs=keep + split + positive + negative)

        try:
            # Moving the fork by d shortens the common rail by d while
            # replacing d of horizontal arm by sqrt(2)*d of diagonal.
            mid = (rail.y2 - rail.y1) / 2
            residual = tree_paths.measure(candidate(mid), d)["switch_delta_mm"]
            shift = mid + residual / (0.0254 * (2 - math.sqrt(2)))
            trial = candidate(shift)
            _spacing(trial, d.names)
            after = tree_paths.measure(trial, d)
            require(abs(after["switch_delta_mm"]) <= skew, "Planar switch skew")
        except ValueError:
            continue
        log[d.socket]["tap_balance"] = dict(
            before_mm=before["switch_delta_mm"],
            after_mm=after["switch_delta_mm"],
            rail_shift_mil=shift,
            negative_fork_mil=(x, y),
        )
        return trial
    raise ValueError("Cannot shift the two planar switch arms")


def connector(b, d, low, high, skew, reserved, *, avoid_plated=False):
    if reserved:
        from .port_corridor import entries

        for trial, entry in entries(b, d, low, high):
            try:
                trial, balance = compensate(trial, d, low, skew)
            except ValueError:
                continue
            return trial, dict(balance, entry=entry)
    q = st._underpass(b, d, low, high, avoid_plated=avoid_plated)
    _spacing(q, d.names)
    return compensate(q, d, low, skew)


def route(b, outer, d, prior, skew, budget, log, *, reserved=False):
    trunk = st.spine(b, d, prior, 18, skew, budget, log)
    sites = switch_sites(b, outer, d)
    p, n = pair_nets(d.pair)
    for ref in d.loads:
        trunk = st.tapped(trunk, n, ref)
    _spacing(trunk, d.names)
    failure = "No transition site"
    for count, (x, y, offset) in enumerate(islice(st._transition_sites(trunk, d), 16), 1):
        low, high = (x, y - offset), (x, y + offset)
        try:
            q = st._site(_forward(trunk, p, low), n, high)
            q = _fork(q, d, low, high, sites)
            q, connector_balance = connector(q, d, low, high, skew, reserved)
            q, switch = _trim_switch(q, d, sites[0], skew)
            _spacing(q, d.names)
            safe_drills(q, [v for v in q.vias if v.net in d.names])
            tree_paths.measure(q, d)
        except ValueError as exc:
            failure = str(exc)
            continue
        log[d.socket] = dict(
            sites_tested=count,
            paired_mil=(low, high),
            switch_mil=sites,
            switch_balance=switch,
            connector_balance=connector_balance,
        )
        return q
    raise ValueError("No balanced branch to " + d.socket + " / " + failure)
