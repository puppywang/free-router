"""Reposition a pull resistor when a signal via has no clear relocation.

Keep the signal via, every plane and the centreline of the supply trunk fixed.
Only a terminal launch and a short perpendicular supply tap may be added.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import replace

from .copper import _pt_seg_dist, pad_trace_contacts
from .fanout_escape import (
    Space,
    _acceptable,
    _contact_keys,
    _endpoints,
    _fixed_lines,
    _other,
    _protected,
    _routes,
    _si_ok,
    _surface,
    _width,
    _xy,
    path_changes,
)
from .model import Seg, is_gnd
from .placement import transformed
from .semantic import power_nets
from .shunt import _envelopes, _moved, _pads
from .si import classify_nets
from .spacing import SpacingIndex, separation, trace
from .via_contacts import audit
from .via_relief import hole, inside


def _tail(board, p, via, layer):
    """Only detach a non-branching terminal arm ending at the selected via."""
    lines = {i: s for i, s in enumerate(board.segs) if s.net == p.net and s.layer == layer}
    here, cut = _xy(p), set()
    while here != _xy(via):
        options = [i for i, s in lines.items() if i not in cut and here in _endpoints(s)]
        if len(options) != 1 or len(cut) == 4:
            raise ValueError("Need a simple via launch")
        (i,) = options
        s = lines[i]
        if any(q.key != p.key and pad_trace_contacts(q, s) for q in board.nets()[p.net]):
            raise ValueError("Shared terminal")
        cut.add(i)
        here = _other(s, here)
    if not cut or cut & _fixed_lines(board, p.net):
        raise ValueError("Missing or protected launch")
    widths = {lines[i].w for i in cut}
    if len(widths) != 1 or any(i not in cut and pad_trace_contacts(p, s) for i, s in lines.items()):
        raise ValueError("Shared or mixed-width launch")
    return cut, _width(board, p.net, widths.pop())


def _trunk(board, power, side):
    hits = [
        (i, s)
        for i, s in enumerate(board.segs)
        if s.net == power.net and s.layer == side and pad_trace_contacts(power, s)
    ]
    if len(hits) != 2 or any(_xy(power) not in _endpoints(s) for _, s in hits):
        raise ValueError("Supply pad must sit on a continuous trunk")
    (_, a), (_, b) = hits
    if a.w != b.w or abs(math.dist(_other(a, _xy(power)), _other(b, _xy(power))) - a.length - b.length) > 1e-6:
        raise ValueError("Supply trunk turns or changes width")
    if {i for i, _ in hits} & _fixed_lines(board, power.net):
        raise ValueError("Protected supply trunk")
    _width(board, power.net, a.w)
    return hits


def _tap(hits, pad):
    """Split exactly on grid. Preserve every point of the old supply conductor."""
    for i, s in hits:
        a, b = _endpoints(s)
        dist, t = _pt_seg_dist(pad.x, pad.y, *a, *b)
        if not 0 < t < 1 or not s.w <= dist <= min(40, 4 * s.w):
            continue
        q = tuple(round(x + (y - x) * t, 4) for x, y in zip(a, b))
        if min(math.dist(a, q), math.dist(b, q)) < s.w or _pt_seg_dist(*q, *a, *b)[0] > 1e-7:
            continue
        end = tuple(round(x, 4) for x in _xy(pad))
        dx, dy = [abs(x - y) for x, y in zip(q, end)]
        if min(dx, dy, abs(dx - dy)) > 0.001:
            continue
        return i, [
            replace(s, x2=q[0], y2=q[1]),
            replace(s, x1=q[0], y1=q[1]),
            Seg(pad.net, s.layer, *q, *end, s.w),
        ]
    raise ValueError("No perpendicular supply tap")


def _clear_tap(board, feed, replaced, additions):
    tap = trace(additions[-1])
    if any(
        i != replaced and s.net == feed.net and s.layer == tap.layer and separation(tap, trace(s)) < 1e-6
        for i, s in enumerate(board.segs)
    ):
        return False
    if any(v.net == feed.net and separation(tap, hole(v)) < 1e-6 for v in board.vias):
        return False
    return not any(p.key != feed.key and pad_trace_contacts(p, additions[-1]) for p in board.nets()[feed.net])


def _search(board, pad, vi, bodies, si, z, growth, radius, budget):
    part, via = board.comps[pad.comp], board.vias[vi]
    (mate,) = (p for p in part.pads if p.key != pad.key)
    cut, width = _tail(board, pad, via, part.side)
    hits = _trunk(board, mate, part.side)
    fixed = replace(
        board,
        comps={k: c for k, c in board.comps.items() if k != part.ref},
        segs=[s for i, s in enumerate(board.segs) if i not in cut],
    )
    shapes = SpacingIndex(replace(board, comps={}, vias=[], segs=[]))
    for ref, outlines in bodies.items():
        if ref != part.ref:
            for outline in outlines:
                shapes.add(outline)
    idx = SpacingIndex(fixed)
    holes = [hole(v) for v in board.vias if v.net in (pad.net, mate.net)]
    ring = hole(via)
    base = audit(board)
    old_path = path_changes(board, board, pad.net, z, growth)
    slack = min(min(1.0, r["before_mm"] * growth) for r in old_path) / 0.0254
    cap = sum(board.segs[i].length for i in cut) + slack
    grid = range(-(radius // 2) * 2, radius + 1, 2)
    offsets = sorted((x * x + y * y, x, y) for x in grid for y in grid if math.hypot(x, y) <= radius)
    rejected, tried = Counter(), 0
    options = []
    for d, dx, dy in offsets:
        for angle in (0, 90, -90, 180):
            if not (d or angle) or tried >= budget:
                continue
            tried += 1
            candidate = transformed(
                part, round(part.x + dx, 4), round(part.y + dy, 4), (part.rot + angle) % 360
            )
            dst = next(p for p in candidate.pads if p.key == pad.key)
            feed = next(p for p in candidate.pads if p.key == mate.key)
            if math.dist(_xy(dst), _xy(via)) > cap:
                continue
            pads = _pads(candidate)
            if any(separation(ring, p) < 2.1 for p in pads if p.net == pad.net):
                continue
            try:
                j, addition = _tap(hits, feed)
            except ValueError:
                continue
            package = [_moved(s, part, dx, dy, angle) for s in bodies[part.ref]]
            if any(not inside(board, s) or shapes.blocker(s) for s in package):
                continue
            if any(
                idx.blocker(p)
                or not inside(board, p)
                or any(p.net == h.net and separation(h, p) < 2.1 for h in holes)
                for p in pads
            ):
                continue
            last = trace(addition[-1])
            if (
                not inside(board, last)
                or idx.blocker(last)
                or not _clear_tap(board, feed, j, addition)
                or any(
                    s.net == feed.net and s.layer == part.side and pad_trace_contacts(feed, s)
                    for s in board.segs
                )
            ):
                continue
            replacement = replace(board, comps={**board.comps, part.ref: candidate})
            env = Space(replacement, pad.net, cut | {j}, ())
            env.fixed = replace(env.fixed, segs=env.fixed.segs + addition)
            for s in addition:
                env.index.add(trace(s))
            if any(env.index.blocker(p) for p in pads):
                continue
            for wire in _routes(pad.net, part.side, width, _xy(via), _xy(dst), True):
                distance = sum(s.length for s in wire)
                if distance > cap or not env.legal(wire):
                    continue
                rank = (round(distance, 3), len(wire), addition[-1].length, d, abs(angle))
                options.append((rank, env.build(wire, []), candidate, package, addition))
                break
    entry = dict(
        ref=part.ref,
        net=pad.net,
        supply=mate.net,
        terminal=pad.key,
        accepted=False,
        attempted=tried,
        candidates=len(options),
        rejected=rejected,
    )
    for _, trial, candidate, package, addition in sorted(options, key=lambda r: r[0])[:12]:
        try:
            paths, updated = _acceptable(board, trial, si, pad.net, z, growth)
            result = audit(trial)
            if result["smd_drill_overlap"] >= base["smd_drill_overlap"] or any(
                a - b for a, b in zip(_contact_keys(result), _contact_keys(base))
            ):
                raise ValueError("Via contact regression")
        except ValueError as exc:
            rejected[str(exc)] += 1
            continue
        tap = addition[-1]
        entry.update(
            accepted=True,
            paths=paths,
            via=_xy(via),
            tap_mil=tap.length,
            width_mil=tap.w,
            before=dict(x=part.x, y=part.y, rot=part.rot),
            move=dict(ref=part.ref, x=candidate.x, y=candidate.y, rot=candidate.rot),
        )
        bodies[part.ref] = package
        return trial, updated, entry
    return board, si, entry


def escape_passives(
    board, z, si, *, growth=0.05, locked=(), locked_parts=(), radius=40, budget=5000, original=None
):
    start, baseline = board, si
    bodies = _envelopes(original or board)
    if original is not None:
        for ref, c in original.comps.items():
            current = board.comps[ref]
            bodies[ref] = [
                _moved(s, c, current.x - c.x, current.y - c.y, current.rot - c.rot) for s in bodies[ref]
            ]
    initial = audit(board)
    classes, supplies = classify_nets(board, si["config"]), power_nets(board)
    touched = set(locked) | {d[k] for d in board.diff_pairs for k in ("p", "n")}
    actions = []
    for r in initial["contacts"]:
        net = r["net"]
        if (
            net in touched
            or net in supplies
            or is_gnd(net)
            or board.is_plane_net(net)
            or classes.get(net, {}).get("class") != "normal"
            or len(board.nets()[net]) != 2
            or r["index"] in _protected(board, net)
            or len(r["pads"]) != 1
        ):
            continue
        (land,) = r["pads"]
        if land["through"] or not land["drill_touches"]:
            continue
        pad = board.pad(land["key"])
        part = board.comps[pad.comp]
        if (
            part.ref in locked_parts
            or part.fixed
            or len(part.pads) != 2
            or not re.fullmatch(r"R[A-Z0-9_]+", part.ref, re.I)
            or any(p.through or not p.geometry or p.net in touched for p in part.pads)
        ):
            continue
        (mate,) = (p for p in part.pads if p.key != pad.key)
        if mate.net not in supplies or is_gnd(mate.net) or board.is_plane_net(mate.net):
            continue
        try:
            if any(_surface(p, board) != part.side for p in part.pads):
                continue
            board, si, entry = _search(board, pad, r["index"], bodies, si, z, growth, min(40, radius), budget)
        except ValueError as exc:
            entry = dict(ref=part.ref, net=net, accepted=False, reason=str(exc))
        if entry["accepted"]:
            touched.add(net)
        actions.append(entry)
    if board.vias != start.vias or not _si_ok(baseline, si):
        raise ValueError("A fixed via or return path changed")
    return (
        board,
        si,
        dict(before=initial["smd_drill_overlap"], after=audit(board)["smd_drill_overlap"], actions=actions),
    )
