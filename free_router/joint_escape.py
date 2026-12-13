"""Joint search over a two-terminal feed, a three-terminal tree and a passive.

Retain a terminal-to-terminal surface path, but let its branch point move along
any straight. Rebuild the remaining path through two vias on one signal layer.
Keep an unrelated coupled pair clear of the resulting plane cutouts.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, replace
from heapq import nsmallest

from .copper import CopperGraph, connectivity_report, pad_trace_contacts
from .fanout_escape import (
    Space,
    _contact_keys,
    _endpoints,
    _fixed_lines,
    _octile,
    _protected,
    _routes,
    _si_ok,
    _surface,
    _width,
    _xy,
    path_changes,
)
from .junction_escape import solve_junction
from .model import is_gnd
from .pad_contact import inradius
from .paired_clearance import clear_pair, margin, nearby
from .placement import transformed
from .shunt import _envelopes, _moved, _pads
from .si import classify_nets, run_si
from .spacing import SpacingIndex, separation
from .via_contacts import audit
from .via_relief import hole, inside


@dataclass
class Budget:
    left: int

    def take(self):
        if self.left <= 0:
            return False
        self.left -= 1
        return True


def _grid(radius, step):
    size = (radius // step) * step
    axis = range(-size, size + 1, step)
    return sorted((x * x + y * y, x, y) for x in axis for y in axis if x * x + y * y <= radius * radius)


def _uniform(board, net):
    wires = [s for s in board.segs if s.net == net]
    widths = {s.w for s in wires}
    if len(widths) != 1 or any(s.arc >= 0 for s in wires):
        raise ValueError("Need one straight-track width per net")
    return wires, _width(board, net, widths.pop())


def _surface_path(board, side, pads, lines):
    """Identify the unique explicit same-face path and its endpoints."""
    a, b = pads
    p = _xy(a)
    used = []
    while p != _xy(b):
        options = [s for s in lines if s.layer == side and s not in used and p in _endpoints(s)]
        if len(options) != 1:
            raise ValueError("Ambiguous or missing surface branch")
        (s,) = options
        used.append(s)
        u, v = _endpoints(s)
        p = v if p == u else u
    if not used:
        raise ValueError("Coincident terminals")
    return used


def _prepare(board, part, feed, branch, z, growth):
    side = part.side
    first, fw = _uniform(board, feed.net)
    second, bw = _uniform(board, branch.net)
    (peer,) = (p for p in board.nets()[feed.net] if p.key != feed.key)
    terminals = [p for p in board.nets()[branch.net] if p.key != branch.key]
    far = _surface(peer, board)
    if side == far or any(_surface(p, board) != side for p in [feed, branch, *terminals]):
        raise ValueError("Need one cross-face net and one same-face tree")
    tree = _surface_path(board, side, terminals, second)
    if any(pad_trace_contacts(branch, s) for s in tree):
        raise ValueError("Passive is part of the fixed surface path")
    heads = [v for v in board.vias if v.net == feed.net]
    relays = [v for v in board.vias if v.net == branch.net]
    if len(heads) != 2 or len(relays) < 2 or len({(v.d, v.drill) for v in heads + relays}) != 1:
        raise ValueError("Unsupported number or size of through vias")
    fixed = [s for s in first if s.layer == far]
    anchors = [v for v in heads if any(_xy(v) in _endpoints(s) for s in fixed)]
    if len(anchors) != 1:
        raise ValueError("Need a unique fixed feed via")
    (anchor,) = anchors
    (moving,) = (v for v in heads if v != anchor)
    layers = {s.layer for s in first if s.layer not in (side, far)}
    if len(layers) != 1:
        raise ValueError("Need one buried feed run")
    layer = layers.pop()
    if not any(_xy(moving) in _endpoints(s) for s in first if s.layer == layer):
        raise ValueError("Missing feed via contact")
    old = path_changes(board, board, feed.net, z, growth)[0]
    cap = sum(s.length for s in first if s not in fixed) + old["allowed_growth_mm"] / 0.0254
    nets = (feed.net, branch.net)
    base = replace(
        board,
        comps={k: v for k, v in board.comps.items() if k != part.ref},
        segs=[s for s in board.segs if s.net not in nets] + fixed + tree,
        vias=[v for v in board.vias if v.net not in nets] + [anchor],
    )
    return base, tree, fw, bw, layer, anchor, moving, relays, cap


def _feed_sites(space, anchor, moving, cap, radius, budget):
    """Search the anchor-aligned axes and integer mil sites, independent of placement."""
    seen = set()
    for _, dx, dy in _grid(radius, 1):
        x, y = round(moving.x) + dx, round(moving.y) + dy
        for point in ((anchor.x, y), (x, anchor.y), (x, y)):
            if point in seen or math.dist(point, _xy(moving)) > radius:
                continue
            seen.add(point)
            cost = _octile(_xy(anchor), point)
            if cost > cap - moving.d / 2 - 2:
                continue
            if not budget.take():
                return
            via = replace(moving, x=point[0], y=point[1])
            if space.free_via(via):
                yield cost, via


def _placements(board, base, part, feed, sites, cap, envelopes, radius, budget):
    bodies = SpacingIndex(replace(base, comps={}, segs=[], vias=[]))
    for ref, items in envelopes.items():
        if ref != part.ref:
            for shape in items:
                bodies.add(shape)
    fixed = SpacingIndex(base)
    vias = [hole(v) for v in base.vias if v.net in {p.net for p in part.pads}]
    # Bound evaluation by the remaining length of the surface arm.
    for d, dx, dy in _grid(radius, 4):
        for angle in (0, 90, -90, 180, 45, -45, 135, -135):
            if not budget.take():
                return
            c = transformed(part, round(part.x + dx, 4), round(part.y + dy, 4), (part.rot + angle) % 360)
            p = next(p for p in c.pads if p.key == feed.key)
            close = [
                (length, v) for dist, v in sites if (length := dist + _octile(_xy(p), _xy(v))) <= cap + 1e-6
            ]
            if not close:
                continue
            if any(
                not inside(board, s) or bodies.blocker(s)
                for s in (_moved(t, part, dx, dy, angle) for t in envelopes[part.ref])
            ):
                continue
            pads = _pads(c)
            if any(
                not inside(board, s)
                or fixed.blocker(s)
                or any(h.net == s.net and separation(s, h) < 2.1 for h in vias)
                for s in pads
            ):
                continue
            for length, v in sorted(close, key=lambda item: item[0]):
                if not budget.take():
                    return
                if any(
                    separation(hole(v), s)
                    < (
                        2.1
                        if s.net == feed.net
                        else max(
                            board.rules.clearance,
                            board.rules.clearance_of(s.net),
                            fixed.gaps.get(("Via", "SMD Pad"), 0),
                        )
                    )
                    for s in pads
                ):
                    continue
                yield (round(length, 4), d, abs(angle)), c, v
                # Preserve diversity across different placements on sparse boards.
                if len(close) > 64:
                    break


def _feed(base, c, feed, via, anchor, width, layer):
    board = replace(base, comps={**base.comps, c.ref: c})
    env = Space(board, feed.net, (), ())
    if not env.free_via(via):
        return
    wires = []
    for face, dst in [(c.side, _xy(board.pad(feed.key))), (layer, _xy(anchor))]:
        path = next(
            (r for r in _routes(feed.net, face, width, _xy(via), dst, True) if env.legal(r, [hole(via)])), None
        )
        if not path:
            return
        wires.extend(path)
    return env.build(wires, [via])


def _tees(board, tree, prototype, width, critical, gap, budget):
    """Tee off an axial run without cutting across the remaining copper."""
    env = Space(board, prototype.net, (), ())
    for s in tree:
        (x, y), (u, v) = _endpoints(s)
        if x != u and y != v:
            continue
        i = board.segs.index(s)
        cut = Space(board, prototype.net, {i}, ())
        dx, dy = (u - x) / s.length, (v - y) / s.length
        for offset in range(math.ceil(width) + 1, math.floor(s.length - width), 4):
            q = round(x + dx * offset, 4), round(y + dy * offset, 4)
            split = [replace(s, x2=q[0], y2=q[1]), replace(s, x1=q[0], y1=q[1])]
            for length in range(math.ceil(prototype.d / 2 + width), 61, 4):
                for sign in (-1, 1):
                    if not budget.take():
                        return
                    via = replace(
                        prototype, x=round(q[0] + dy * length * sign, 4), y=round(q[1] - dx * length * sign, 4)
                    )
                    if not env.free_via(via) or margin(via, critical) < gap:
                        continue
                    tap = replace(s, x1=via.x, y1=via.y, x2=q[0], y2=q[1])
                    if cut.legal(split + [tap], [hole(via)]):
                        yield via, tap, split, cut


def _end_sites(board, pad, prototype, width, radius, critical, gap, budget):
    env = Space(board, pad.net, (), ())
    side = _surface(pad, board)
    for d, dx, dy in _grid(radius, 2):
        if not budget.take():
            return
        via = replace(prototype, x=round(pad.x + dx, 4), y=round(pad.y + dy, 4))
        if not env.free_via(via) or margin(via, critical) < gap:
            continue
        for path in _routes(pad.net, side, width, _xy(via), _xy(pad), True):
            if env.legal(path, [hole(via)]):
                yield via, path
                break


def _tree(board, tree, branch, prototype, width, gap, critical, z, budget):
    # Conservative window encloses every tap and launch, including their antipads.
    extent = max(math.dist(_xy(branch), p) for s in tree for p in _endpoints(s))
    nearby_lines = nearby(board, critical, _xy(branch), extent + 120 + gap + prototype.d)
    starts = nsmallest(
        96,
        _tees(board, tree, prototype, width, nearby_lines, gap, budget),
        key=lambda t: t[1].length + _octile(_xy(t[0]), _xy(branch)),
    )
    if not starts:
        return
    ends = nsmallest(
        96,
        _end_sites(board, branch, prototype, width, 56, nearby_lines, gap, budget),
        key=lambda t: sum(s.length for s in t[1]),
    )
    layers = [k for k in board.layers[1:-1] if k in starts[0][-1].allowed]
    choices = []
    side = _surface(branch, board)
    for i, (u, tap, _, env) in enumerate(starts):
        for j, (v, lead) in enumerate(ends):
            if math.dist(_xy(u), _xy(v)) < (u.d + v.d) / 2 + env.index.gaps["Via", "Via"]:
                continue
            cost = tap.length + sum(s.length for s in lead) + _octile(_xy(u), _xy(v))
            for layer in layers:
                mm = cost * 0.0254 + 2 * abs(z[side] - z[layer])
                choices.append((round(mm, 5), i, j, layer))
    for _, i, j, layer in sorted(choices)[:2048]:
        u, tap, split, env = starts[i]
        v, lead = ends[j]
        for path in _routes(branch.net, layer, width, _xy(u), _xy(v), True):
            if not budget.take():
                return
            lines = split + [tap] + lead + path
            if env.legal(lines, [hole(u), hole(v)]):
                yield (
                    env.build(lines, [u, v]),
                    dict(
                        tap=_endpoints(tap),
                        layer=layer,
                        sites=[_xy(u), _xy(v)],
                        lead_mil=sum(s.length for s in lead),
                    ),
                )
                break


def _solve(board, part, feed, branch, z, growth, critical, gap, locked, span, radius, budget, bodies, si):
    base, tree, fw, bw, layer, anchor, moving, relays, cap = _prepare(board, part, feed, branch, z, growth)
    space = Space(base, feed.net, (), ())
    core = max(inradius(g, feed.x, feed.y) for g in feed.geometry)
    sites = list(_feed_sites(space, anchor, moving, cap - core, radius, budget))
    if not sites:
        raise ValueError("No free feed sites")
    split = Budget(budget.left // 2)
    assigned = split.left
    poses = nsmallest(
        64, _placements(board, base, part, feed, sites, cap, bodies, radius, split), key=lambda p: p[0]
    )
    budget.left -= assigned - split.left
    log = dict(
        ref=part.ref,
        nets=[feed.net, branch.net],
        accepted=False,
        sites=len(sites),
        poses=len(poses),
        rejected=Counter(),
    )
    before = audit(board)
    for _, c, via in poses[:32]:
        if not budget.take():
            break
        trial = _feed(base, c, feed, via, anchor, fw, layer)
        if trial is None:
            continue
        try:
            paths = path_changes(board, trial, feed.net, z, growth)
            trial, pair = clear_pair(trial, via, z, critical, gap, locked, span)
        except ValueError as exc:
            log["rejected"][str(exc)] += 1
            continue
        for result, route in _tree(trial, tree, trial.pad(branch.key), relays[0], bw, gap, critical, z, budget):
            try:
                second = path_changes(board, result, branch.net, z, growth)
                if any(connectivity_report(result, CopperGraph(result)).values()):
                    raise ValueError("Incomplete tree")
                after = run_si(result)
                if not _si_ok(si, after):
                    raise ValueError("SI regression")
                final = audit(result)
                if (
                    any(new - old for old, new in zip(_contact_keys(before), _contact_keys(final)))
                    or final["smd_drill_overlap"] >= before["smd_drill_overlap"]
                ):
                    raise ValueError("No verified contact improvement")
            except ValueError as exc:
                log["rejected"][str(exc)] += 1
                continue
            log.update(
                accepted=True,
                paths=paths + second,
                feed_site=_xy(via),
                tree=route,
                paired=pair,
                before=dict(x=part.x, y=part.y, rot=part.rot),
                move=dict(ref=c.ref, x=c.x, y=c.y, rot=c.rot),
            )
            return result, after, log
    return board, si, log


def joint_escape(
    board,
    z,
    si,
    *,
    gap,
    growth=0.05,
    locked=(),
    locked_parts=(),
    radius=48,
    span=12,
    budget=40000,
    original=None,
):
    """Discover and solve two connected normal nets, independent of layout coordinates."""
    if not math.isfinite(gap) or gap < board.rules.clearance:
        raise ValueError("Invalid reference clearance")
    initial = audit(board)
    hits = {
        r["net"] for r in initial["contacts"] if any(p["drill_touches"] and not p["through"] for p in r["pads"])
    }
    classes = classify_nets(board, si["config"])
    critical = set(si["metrics"]["critical_nets"])
    frozen = set(locked) | {p.net for p in board.pads if p.comp in locked_parts}
    log = []
    nets = board.nets()
    reference = original or board
    bodies = _envelopes(reference)
    for ref, old in reference.comps.items():
        c = board.comps[ref]
        bodies[ref] = [_moved(s, old, c.x - old.x, c.y - old.y, c.rot - old.rot) for s in bodies[ref]]
    for part in list(board.comps.values()):
        if (
            not part.fixed
            and part.ref not in locked_parts
            and len(part.pads) == 3
            and re.fullmatch(r"Q[A-Z0-9_]+", part.ref, re.I)
            and not any(p.net in frozen or p.through or not p.geometry for p in part.pads)
        ):
            ground = [p for p in part.pads if is_gnd(p.net) and len(board.planes.get(p.net, ())) >= 2]
            controls = [
                p
                for p in part.pads
                if classes.get(p.net, {}).get("class") == "normal" and len(nets[p.net]) == 3
            ]
            candidates = [
                p
                for p in controls
                if p.net in hits and any(v.net == p.net and _xy(v) == _xy(p) for v in board.vias)
            ]
            if len(ground) != 1 or len(controls) != 2 or len(candidates) != 1:
                continue
            hub = candidates[0]
            gate = next(p for p in controls if p.key != hub.key)
            states = Budget(budget)
            try:
                board, si, row = solve_junction(
                    board,
                    part,
                    hub,
                    gate,
                    ground[0],
                    z,
                    growth,
                    critical,
                    gap,
                    frozen,
                    min(12, span),
                    radius,
                    states,
                    bodies,
                    si,
                )
            except ValueError as exc:
                row = dict(ref=part.ref, nets=[hub.net, gate.net], accepted=False, reason=str(exc))
            row["attempted"] = budget - states.left
            log.append(row)
            if row["accepted"]:
                frozen.update(row["nets"] + row["paired"]["nets"])
                c = board.comps[part.ref]
                bodies[c.ref] = [
                    _moved(s, part, c.x - part.x, c.y - part.y, c.rot - part.rot) for s in bodies[c.ref]
                ]
            continue
        if (
            part.fixed
            or len(part.pads) != 2
            or part.ref in locked_parts
            or not re.fullmatch(r"R[A-Z0-9_]+", part.ref, re.I)
        ):
            continue
        if any(
            p.net not in hits or p.net in frozen or p.through or classes.get(p.net, {}).get("class") != "normal"
            for p in part.pads
        ):
            continue
        feed, branch = sorted(part.pads, key=lambda p: len(nets[p.net]))
        if len(nets[feed.net]) != 2 or len(nets[branch.net]) != 3:
            continue
        if any(_protected(board, p.net) or _fixed_lines(board, p.net) for p in part.pads):
            continue
        states = Budget(budget)
        try:
            board, si, row = _solve(
                board,
                part,
                feed,
                branch,
                z,
                growth,
                critical,
                gap,
                frozen,
                min(12, span),
                min(radius, 48),
                states,
                bodies,
                si,
            )
        except ValueError as exc:
            row = dict(ref=part.ref, nets=[feed.net, branch.net], accepted=False, reason=str(exc))
        row["attempted"] = budget - states.left
        log.append(row)
        if row["accepted"]:
            frozen.update(row["nets"])
            frozen.update((row["paired"] or {}).get("nets", ()))
            c = board.comps[part.ref]
            bodies[c.ref] = [
                _moved(s, part, c.x - part.x, c.y - part.y, c.rot - part.rot) for s in bodies[c.ref]
            ]
    return (
        board,
        si,
        dict(
            before=initial["smd_drill_overlap"],
            after=audit(board)["smd_drill_overlap"],
            reference_gap_mil=gap,
            actions=log,
        ),
    )
