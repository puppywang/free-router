"""Relocate an isolated three-pin control device and both buried tree launches.

Use the same topology, layer and drill. Evaluate all endpoint costs relative to
the original pad distances so earlier stages cannot multiply their allowances.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import product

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
from .model import is_gnd
from .paired_clearance import margin, nearby
from .placement import transformed
from .shunt import _moved, _pads
from .si import run_si
from .spacing import SpacingIndex, separation, trace
from .tuned_slide import tuned_options
from .via_contacts import audit
from .via_relief import hole, inside


def _walk(board, pad, side):
    """Collect independent arms from one surface pad to pads or drill centres."""
    wires = {i: s for i, s in enumerate(board.segs) if s.net == pad.net and s.layer == side}
    sites = {_xy(v): v for v in board.vias if v.net == pad.net}
    sites.update({_xy(p): p for p in board.nets()[pad.net] if p.key != pad.key and p.on(side)})
    initial = [i for i, s in wires.items() if _xy(pad) in _endpoints(s)]
    cut = set()
    arms = []
    for i in initial:
        point = _xy(pad)
        width = _width(board, pad.net, wires[i].w)
        for _ in range(8):
            if i in cut or width != wires[i].w:
                raise ValueError("Loop or mixed widths")
            cut.add(i)
            a, b = _endpoints(wires[i])
            point = b if point == a else a
            if point in sites:
                arms.append((sites[point], width))
                break
            choices = [j for j, s in wires.items() if j not in cut and point in _endpoints(s)]
            if len(choices) != 1:
                raise ValueError("Shared surface arm")
            (i,) = choices
        else:
            raise ValueError("Long surface arm")
    if not arms or cut & _fixed_lines(board, pad.net):
        raise ValueError("Missing or protected surface arm")
    return cut, arms


def _lift(board, part, hub, gate, ground):
    side = part.side
    gate_cut, gate_arms = _walk(board, gate, side)
    gcut, ground_arms = _walk(board, ground, side)
    if len(ground_arms) != 1 or len(gate_arms) != 2 or sum(hasattr(t, "key") for t, _ in gate_arms) != 1:
        raise ValueError("Need isolated return and a two-arm gate")
    gv = ground_arms[0][0]
    if not hasattr(gv, "drill") or board.vias.index(gv) in _protected(board, ground.net):
        raise ValueError("Missing or protected return via")
    contacts = audit(board)["contacts"][board.vias.index(gv)]
    if contacts["pads"] or any(t["segment"] not in gcut for t in contacts["traces"]):
        raise ValueError("Shared ground via")
    if any(
        s.net == ground.net
        and i not in gcut
        and s.layer == side
        and (
            pad_trace_contacts(ground, s)
            or any(separation(trace(s), trace(board.segs[j])) < 1e-6 for j in gcut)
        )
        for i, s in enumerate(board.segs)
    ):
        raise ValueError("Shared ground branch")
    net = hub.net
    pads = board.nets()[net]
    sites = [v for v in board.vias if v.net == net]
    lines = [s for s in board.segs if s.net == net]
    widths = {s.w for s in lines}
    buried = {s.layer for s in lines if s.layer != side}
    if (
        len(sites) != 3
        or len(pads) != 3
        or len({(v.d, v.drill) for v in sites}) != 1
        or len(widths) != 1
        or len(buried) != 1
        or any(_surface(p, board) != side for p in pads)
        or any(_protected(board, n) or _fixed_lines(board, n) for n in (gate.net, net))
    ):
        raise ValueError("Need an unprotected single-layer buried tree")
    (layer,) = buried
    (center,) = [v for v in sites if _xy(v) == _xy(hub)]
    leaves = []
    for p in pads:
        if p.key == hub.key:
            continue
        _, arms = _walk(board, p, side)
        if len(arms) != 1 or arms[0][0] not in sites:
            raise ValueError("Ambiguous terminal via")
        leaves.append((p, arms[0][0]))
    if len({_xy(center), *(_xy(v) for _, v in leaves)}) != 3:
        raise ValueError("Shared landing")
    base = replace(
        board,
        comps={r: c for r, c in board.comps.items() if r != part.ref},
        segs=[s for i, s in enumerate(board.segs) if s.net != net and i not in gate_cut | gcut],
        vias=[v for v in board.vias if v.net != net],
    )
    return base, leaves, center, layer, _width(board, net, widths.pop()), gate_arms, ground_arms


def _crossings(board, hub, leaves, side, frozen):
    idx = SpacingIndex(board)
    for i, (far, via) in enumerate(leaves):
        other = leaves[1 - i]
        axis = int(abs(far.y - hub.y) > abs(far.x - hub.x))
        across = 1 if _xy(far)[axis] > _xy(hub)[axis] else -1
        along = 1 if _xy(far)[1 - axis] > _xy(hub)[1 - axis] else -1
        probe = replace(hole(via), layer=side, points=(_xy(hub), _xy(far)), kind="Track", radius=0.0)
        blocked = {s.net for s in idx.blockers(probe) if s.kind == "Track"}
        for dp in board.diff_pairs:
            names = {dp["p"], dp["n"]}
            if names <= blocked and not names & frozen:
                yield dp, axis, across, along, far, other


def _site(via, pad, axis, sign, extra=0.0):
    """Aim just outside the projected pad and leave room for editor rounding."""
    pos = list(_xy(pad))
    pos[axis] += sign * math.ceil((pad.w, pad.h)[axis] / 2 + via.d / 2 + 2.1)
    pos[1 - axis] += extra
    return replace(via, x=round(pos[0], 4), y=round(pos[1], 4))


def _positions(
    board,
    part,
    hub,
    gate,
    far,
    remote,
    axis,
    across,
    along,
    via,
    tip,
    buried,
    z,
    growth,
    sidepad,
    radius,
    bodies,
    budget,
):
    # Shape and clearance checks are done before generating the inner tree.
    support = SpacingIndex(replace(board, comps={}, segs=[], vias=[]))
    for ref, items in bodies.items():
        if ref != part.ref:
            for item in items:
                support.add(item)
    index = SpacingIndex(board)
    shared = [
        hole(v)
        for v in board.vias
        if v.net in {p.net for p in part.pads}
        and math.dist(_xy(v), _xy(part)) < radius + max(math.dist(_xy(part), _xy(p)) for p in part.pads) + 100
    ]
    barrel = 2 * abs(z[part.side] - z[buried]) / 0.0254
    gate0 = _octile(_xy(gate), _xy(sidepad))
    if gate0 <= 0:
        return
    distal, last = remote
    base = [_octile(_xy(hub), _xy(t)) + barrel for t in (far, distal)]
    reach = min(radius, 24)
    for dy in range(0, 2 * reach + 1):
        for dx in range(-2 * reach, 2 * reach + 1):
            delta = [0.0, 0.0]
            delta[axis], delta[1 - axis] = across * dx / 2, along * dy / 2
            move = math.hypot(*delta)
            if not 0 < move <= reach:
                continue
            x, y = delta
            gate_ratio = _octile((gate.x + x, gate.y + y), _xy(sidepad)) / gate0 - 1
            if gate_ratio > growth:
                continue
            if not budget.take():
                return
            c = transformed(part, round(part.x + x, 4), round(part.y + y, 4))
            pads = _pads(c)
            if any(
                not inside(board, p)
                or index.blocker(p)
                or any(s.net == p.net and separation(s, p) < 2.1 for s in shared)
                for p in pads
            ):
                continue
            if any(
                not inside(board, p) or support.blocker(p)
                for p in (_moved(s, part, x, y, 0) for s in bodies[part.ref])
            ):
                continue
            moved = next(p for p in c.pads if p.key == hub.key)
            for shift in range(0, 33):
                middle = _site(via, moved, 1 - axis, along, across * shift / 2)
                stub = _octile(_xy(moved), _xy(middle))
                changes = [
                    (stub + _octile(_xy(middle), _xy(v)) + _octile(_xy(p), _xy(v)) + barrel) / base[j] - 1
                    for j, (v, p) in enumerate(((tip, far), (last, distal)))
                ]
                worst = max(*changes, gate_ratio)
                if worst <= growth + 1e-9:
                    yield (round(worst, 7), move, shift), c, middle


def _attach(board, pad, arms):
    env = Space(board, pad.net, (), ())
    opts = []
    for obj, width in arms:
        opts.append(
            [r for r in _routes(pad.net, _surface(pad, board), width, _xy(obj), _xy(pad), True) if env.legal(r)]
        )
    for choice in product(*opts):
        wires = [s for route in choice for s in route]
        if env.legal(wires):
            if is_gnd(pad.net) and sum(s.length for s in wires) > 60:
                continue
            return env.build(wires, [])
    raise ValueError("No legal terminal launch")


def _join(board, pad, far, remote, center, tip, layer, width):
    distal, last = remote
    env = Space(board, pad.net, (), ())
    vias = [tip, center, last]
    holes = list(map(hole, vias))
    if not all(env.free_via(v) for v in vias) or any(
        separation(h, u) < env.index.gaps["Via", "Via"] for i, h in enumerate(holes) for u in holes[i + 1 :]
    ):
        raise ValueError("No via clearance")
    options = []
    for v, p in zip(vias, (far, pad, distal)):
        options.append(
            [
                r
                for r in _routes(pad.net, _surface(pad, board), width, _xy(v), _xy(p), True)
                if env.legal(r, holes)
            ][:2]
        )
    for via in (tip, last):
        options.append(
            [r for r in _routes(pad.net, layer, width, _xy(via), _xy(center), True) if env.legal(r, holes)]
        )
    for paths in product(*options):
        wires = [s for path in paths for s in path]
        if env.legal(wires, holes):
            return env.build(wires, vias)
    raise ValueError("No joined tree")


def solve_junction(
    board, part, hub, gate, ground, z, growth, critical, gap, frozen, span, radius, budget, bodies, si
):
    side = part.side
    bare, leaves, via, layer, width, arms, garm = _lift(board, part, hub, gate, ground)
    (sidepad,) = (obj for obj, w in arms if hasattr(obj, "key"))
    before = audit(board)
    log = dict(ref=part.ref, nets=[hub.net, gate.net], accepted=False, kind="junction", rejected=Counter())
    for dp, axis, across, along, far, remote in _crossings(bare, hub, leaves, side, frozen):
        start, end = across * _xy(hub)[axis], across * _xy(far)[axis]
        tip = _site(via, far, axis, -across)
        for q, paired in tuned_options(bare, dp, side, axis, across, along, start, end, z, gap, span, frozen):
            if not budget.take():
                return board, si, log
            near = nearby(q, critical, _xy(hub), math.dist(_xy(hub), _xy(far)) + radius + 100)
            if margin(tip, near) < gap + 0.1 or not Space(q, hub.net, (), ()).free_via(tip):
                continue
            candidates = _positions(
                q,
                part,
                hub,
                gate,
                far,
                remote,
                axis,
                across,
                along,
                via,
                tip,
                layer,
                z,
                growth,
                sidepad,
                radius,
                bodies,
                budget,
            )
            for cost, c, middle in sorted(candidates, key=lambda item: item[0])[:12]:
                if not budget.take():
                    return board, si, log
                if margin(middle, near) < gap:
                    continue
                work = replace(q, comps={**q.comps, c.ref: c})
                try:
                    work = _attach(work, work.pad(gate.key), arms)
                    work = _attach(work, work.pad(ground.key), garm)
                    trial = _join(work, work.pad(hub.key), far, remote, middle, tip, layer, width)
                    paths = [p for name in log["nets"] for p in path_changes(board, trial, name, z, growth)]
                    if any(connectivity_report(trial, CopperGraph(trial)).values()):
                        raise ValueError("Connectivity")
                    after = run_si(trial)
                    if not _si_ok(si, after):
                        raise ValueError("SI regression")
                    result = audit(trial)
                    if (
                        any(new - old for old, new in zip(_contact_keys(before), _contact_keys(result)))
                        or result["smd_drill_overlap"] >= before["smd_drill_overlap"]
                    ):
                        raise ValueError("No verified contact improvement")
                except ValueError as exc:
                    log["rejected"][str(exc)] += 1
                    continue
                log.update(
                    accepted=True,
                    paths=paths,
                    paired=paired,
                    sites=[_xy(tip), _xy(middle)],
                    normalized_growth=cost[0],
                    before=dict(x=part.x, y=part.y, rot=part.rot),
                    move=dict(ref=c.ref, x=c.x, y=c.y, rot=c.rot),
                )
                return trial, after, log
    return board, si, log
