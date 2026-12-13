"""Repair partially covered ground lands against real solid-plane contours."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from . import plane_evidence as pe
from .branch_route import safe_drills
from .copper import CopperGraph, connectivity_report
from .ground_review import declared
from .ground_review import review as ground_review
from .link_job import require
from .model import is_gnd
from .native_patch import _match, source_tracks
from .refine import pair_nets
from .return_balance import _xy
from .si import run_si
from .spacing import SpacingIndex, separation, trace
from .via_contacts import audit as via_audit
from .via_relief import hole, inside, tail


def _paths(board, net, si):
    names = {n: d["name"] for d in board.diff_pairs for n in pair_nets(d)}
    paths = []
    for r in si["return_paths"]:
        if r["need"] != "via" or net not in r["plane_nets"]:
            continue
        require(r["plane_nets"] == [net], "Ambiguous reference")
        pt = tuple(r["at"])
        distance, idx = min(
            (math.dist(pt, _xy(v)), i) for i, v in enumerate(board.vias) if v.net == net
        )
        paths.append(
            (names.get(r["net"], r["net"]), r["net"], pt, idx, distance, r["limit_mil"])
        )
    return paths


def _extend(arm, via):
    """Octilinear extensions from the via to the original fixed endpoint."""
    x, y = _xy(via)
    u, v = arm.x2, arm.y2
    dx, dy = u - x, v - y
    distance = min(abs(dx), abs(dy))
    if distance < 1e-7 or abs(abs(dx) - abs(dy)) < 1e-7:
        if math.hypot(dx, dy) >= arm.w:
            yield [replace(arm, x1=x, y1=y)]
        return
    ax, ay = math.copysign(distance, dx), math.copysign(distance, dy)
    for a, b in ((x + ax, y + ay), (u - ax, v - ay)):
        mid = round(a, 4), round(b, 4)
        legs = [
            replace(arm, x1=x, y1=y, x2=mid[0], y2=mid[1]),
            replace(arm, x1=mid[0], y1=mid[1]),
        ]
        if (
            min(s.length for s in legs) >= min(arm.w / 2, arm.length)
            and sum(s.length for s in legs) <= arm.length + 12
        ):
            yield legs


def _sites(via, reach, others):
    point = np.array(_xy(via))
    grid = np.linspace(-reach, reach, min(361, math.ceil(2 * reach / 0.25) + 1))
    cloud = point + np.stack(np.meshgrid(grid, grid), axis=2).reshape(-1, 2)
    t = np.arange(1536) * (math.pi / 768)
    unit = np.stack((np.cos(t), np.sin(t)), axis=1)
    rings = [o + (radius + 0.0005) * unit for o, radius in others]
    locations = np.concatenate([cloud, *rings]).round(4)
    locations = locations[np.linalg.norm(locations - point, axis=1) <= reach]
    for o, radius in others:
        locations = locations[np.linalg.norm(locations - o, axis=1) >= radius]
    return locations


def _options(board, index, paths, contours, gap, caps, reach, small):
    old = board.vias[index]
    arms = tail(board, old)
    if len(arms) > 1:
        return
    fixed = replace(
        board,
        vias=board.vias[:index] + board.vias[index + 1 :],
        segs=[s for j, s in enumerate(board.segs) if j not in dict(arms)],
    )
    ix = SpacingIndex(
        fixed, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25
    )

    def attached(v):
        return [
            o
            for o in ix.blockers(
                replace(hole(v), net=""), board.rules.clearance_of(v.net)
            )
            if o.net == v.net
        ]

    if any(separation(hole(old), o) < 1e-6 for o in attached(old)):
        return
    active = [r for r in paths if r[3] == index]
    other_dist = [
        min(
            (math.dist(r[2], _xy(w)) for w in fixed.vias if w.net == old.net),
            default=math.inf,
        )
        for r in active
    ]
    sizes = [(old.d, old.drill)]
    if small and not arms:
        sizes += [
            pair
            for pair in board.source.get("branch_vias", ())
            if pair[0] < old.d and pair[1] <= old.drill
        ]
    for d, h in sizes:
        others = []
        for v in fixed.vias:
            pitch = (d + v.d) / 2 + (
                gap if v.net != old.net else board.rules.clearance_of(old.net)
            )
            pitch = max(pitch, (h + v.drill) / 2 + board.source["hole_gap_mil"])
            if math.dist(_xy(v), _xy(old)) <= pitch + reach:
                others.append((np.array(_xy(v)), pitch))
        points = _sites(old, reach, others)
        if not len(points):
            continue
        travel = np.linalg.norm(points - _xy(old), axis=1)
        rank = travel.copy()
        valid = np.ones(len(points), dtype=bool)
        if active:
            distances = np.stack(
                [
                    np.minimum(other_dist[j], np.linalg.norm(points - r[2], axis=1))
                    for j, r in enumerate(active)
                ],
                axis=1,
            )
            valid = (
                distances <= np.array([min(r[5], caps[r[0]]) for r in active])
            ).all(axis=1)
            rank = 0.15 * travel + distances.sum(axis=1)
        for k in np.argsort(np.where(valid, rank, np.inf), kind="stable")[:16000]:
            if not valid[k]:
                break
            x, y = map(float, points[k])
            via = replace(old, x=x, y=y, d=d, drill=h)
            if not inside(board, hole(via)) or ix.blocker(hole(via)) or attached(via):
                continue
            if not all(
                pe._coverage(c, x, y, d / 2 + 0.1) == "copper" for c in contours
            ):
                continue
            if arms:
                changed = next(
                    (
                        pieces
                        for pieces in _extend(arms[0][1], via)
                        if all(
                            inside(board, trace(s)) and not ix.blocker(trace(s))
                            for s in pieces
                        )
                    ),
                    None,
                )
                if not changed:
                    continue
            else:
                changed = []
            try:
                safe_drills(fixed, [via])
            except ValueError:
                continue
            yield via, arms[0][0] if arms else None, changed
            break


def _evidence(board, net, source):
    layers = board.planes[net]
    from .bundle_job import tracks

    native = source_tracks(source)
    _match(list(map(tuple, tracks(board)["lines"])), [r for _, r, _ in native["LINE"]])
    _match(
        [(v.net, v.x, v.y, v.d, v.drill) for v in board.vias],
        [r for _, r, _ in native["VIA"]],
    )
    targets = {
        i: (v.net, v.x, v.y, v.d, v.drill)
        for i, v in enumerate(board.vias)
        if v.net == net
    }
    margins = pe.annulus_margins(source, net, layers, targets)
    measured = [
        pe.antipad_clearance(source, net, layers, d)
        for d in sorted({v.d for v in board.vias if v.net != net})
    ]
    gap = max(max(s.values()) for s in measured)
    contours = [
        [pe._contour(row, []) for row in paths]
        for _, paths in pe._filled(source, net, layers)
    ]
    partial = {
        i for layer in margins.values() for i, v in layer.items() if v["margin_mil"] < 0
    }
    return partial, contours, gap


def optimize(
    board, source, net="GND", *, limits=None, reach=24.0, allow_minimum=False, locked=()
):
    """Keep all foreign copper fixed, so each saved foreign antipad remains valid."""
    require(
        net in board.planes and is_gnd(net) and net not in locked,
        "Expected unlocked solid ground",
    )
    require(math.isfinite(reach) and 0 < reach <= 80, "Invalid search reach")
    partial, contours, gap = _evidence(board, net, source)
    si = run_si(board, {"si_plane_clear_mil": gap})
    initial = _paths(board, net, si)
    caps = {}
    for name, _, _, _, dist, _ in initial:
        caps[name] = max(dist, caps.get(name, 0))
    for name, value in (limits or {}).items():
        require(
            name in caps and math.isfinite(value) and value >= caps[name] - 1e-6,
            "Invalid return limit",
        )
        caps[name] = value
    trial = replace(board, segs=board.segs.copy(), vias=board.vias.copy())
    changes = []
    for index in sorted(partial):
        paths = _paths(trial, net, si)
        old = trial.vias[index]
        options = _options(
            trial, index, paths, contours, gap + 0.12, caps, reach, allow_minimum
        )
        move = next(options, None)
        if not move:
            continue
        via, j, lines = move
        trial.vias[index] = via
        if j is not None:
            trial.segs[j] = lines[0]
            trial.segs.extend(lines[1:])
        changes.append(
            {
                "via": index,
                "from": list(_xy(old)),
                "to": list(_xy(via)),
                "size": [via.d, via.drill],
                "travel_mil": math.dist(_xy(old), _xy(via)),
                "arm": j,
            }
        )
    final = _paths(trial, net, si)
    readings = []
    for start, end in zip(initial, final, strict=True):
        require(
            start[:3] == end[:3] and end[4] <= min(caps[start[0]], start[5]) + 1e-6,
            "Return limit",
        )
        readings.append(
            {
                "pair": start[0],
                "net": start[1],
                "at": start[2],
                "before_mil": start[4],
                "after_mil": end[4],
            }
        )
    remaining = sorted(partial - {m["via"] for m in changes})
    if not remaining:
        _check(board, trial, net, si, gap)
    return board if remaining else trial, {
        "accepted": not remaining,
        "measured_clearance_mil": gap,
        "moves": changes,
        "limits_mil": caps,
        "readings": readings,
        "unresolved": remaining,
        "before": sorted(partial),
    }


def crossings(board, net, gap, *, full_width=False):
    """Analytic centreline or edge clearance to other via antipads on reference planes."""
    from .copper import _pt_seg_dist

    owners = {n: d["name"] for d in board.diff_pairs for n in pair_nets(d)}
    events = []
    for j, s in enumerate(board.segs):
        if s.net not in owners:
            continue
        for i, v in enumerate(board.vias):
            if v.net in (net, s.net):
                continue
            radius = v.d / 2 + gap + (s.w / 2 if full_width else 0)
            if not (
                min(s.x1, s.x2) - radius <= v.x <= max(s.x1, s.x2) + radius
                and min(s.y1, s.y2) - radius <= v.y <= max(s.y1, s.y2) + radius
            ):
                continue
            dist, t = _pt_seg_dist(v.x, v.y, s.x1, s.y1, s.x2, s.y2)
            if dist < radius - 1e-7:
                events.append(
                    {
                        "pair": owners[s.net],
                        "net": s.net,
                        "via": i,
                        "via_net": v.net,
                        "segment": j,
                        "depth_mil": radius - dist,
                        "at": [s.x1 + t * (s.x2 - s.x1), s.y1 + t * (s.y2 - s.y1)],
                    }
                )
    return events


def resize_pairs(board, net, gap, locked=()):
    """Only shrink mutual nearest P/N vias, keeping centres and trace geometry fixed."""
    from .control_maze import protected

    blocked = protected(board) | set(locked)
    before = crossings(board, net, gap)
    pairs = {d["name"]: pair_nets(d) for d in board.diff_pairs}
    trial = replace(board, vias=board.vias.copy())
    changes = []
    used = set()
    sizes = board.source.get("branch_vias", ())

    def nearest(index, other):
        v = board.vias[index]
        choices = sorted(
            (math.dist(_xy(v), _xy(w)), j)
            for j, w in enumerate(board.vias)
            if w.net == other
        )
        if (
            not choices
            or choices[0][0] > 60
            or (len(choices) > 1 and choices[1][0] - choices[0][0] < 1e-5)
        ):
            return None
        return choices[0][1]

    for event in before:
        i = event["via"]
        if (
            i in used
            or set(pairs[event["pair"]]) != {event["net"], event["via_net"]}
            or blocked.intersection(pairs[event["pair"]])
        ):
            continue
        j = nearest(i, event["net"])
        if j is None or j in used or nearest(j, event["via_net"]) != i:
            continue
        a, b = board.vias[i], board.vias[j]
        if (a.d, a.drill) != (b.d, b.drill):
            continue
        for d, h in sizes:
            if d >= a.d or h > a.drill:
                continue
            proposed = replace(trial, vias=trial.vias.copy())
            for k in (i, j):
                proposed.vias[k] = replace(board.vias[k], d=d, drill=h)
            if any(r["via"] in (i, j) for r in crossings(proposed, net, gap)):
                continue
            trial = proposed
            used.update((i, j))
            changes.append({"pair": event["pair"], "vias": [i, j], "size": [d, h]})
            break
    safe_drills(trial, trial.vias)
    require(
        not any(connectivity_report(trial, CopperGraph(trial)).values()),
        "Pair connectivity",
    )
    require(not via_audit(trial)["single_layer_nonplane"], "Pair contact")
    return trial, {
        "before": before,
        "after": crossings(trial, net, gap),
        "changes": changes,
    }


def _check(board, trial, net, si, gap):
    require(
        [s for s in board.segs if s.net != net]
        == [s for s in trial.segs if s.net != net]
        and [v for v in board.vias if v.net != net]
        == [v for v in trial.vias if v.net != net],
        "Changed signal copper",
    )
    safe_drills(trial, trial.vias)
    require(
        not any(connectivity_report(trial, CopperGraph(trial)).values()), "Connectivity"
    )
    ground_review(trial, declared(trial))
    before, after = via_audit(board), via_audit(trial)
    require(
        after["smd_drill_overlap"] <= before["smd_drill_overlap"]
        and not after["single_layer_nonplane"],
        "Via contact",
    )
    post = run_si(trial, {"si_plane_clear_mil": gap})
    require(
        post["issues"] == si["issues"] and not post["metrics"]["si_return_missing"],
        "Changed reference quality",
    )
