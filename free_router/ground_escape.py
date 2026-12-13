"""Short ground launches for discrete control parts on multi-plane boards."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import replace

from .copper import (
    CopperGraph,
    connectivity_report,
    pad_copper_distance,
    pad_trace_contacts,
)
from .fanout_escape import (
    Space,
    _contact_keys,
    _endpoints,
    _fixed_lines,
    _protected,
    _si_ok,
    _sites,
    _surface,
    _width,
    _xy,
)
from .model import ALL_LAYERS, Seg, is_gnd
from .si import classify_nets, run_si
from .spacing import separation, trace
from .via_contacts import audit
from .via_relief import hole


def _eligible(board, row, classes, locked, locked_parts):
    if (
        row["net"] in locked
        or not is_gnd(row["net"])
        or len(row["pads"]) != 1
        or len(set(board.planes.get(row["net"], ()))) < 2
    ):
        return
    (hit,) = row["pads"]
    if not hit["drill_touches"] or hit["through"]:
        return
    p = board.pad(hit["key"])
    c = board.comps[p.comp]
    if (
        c.fixed
        or c.ref in locked_parts
        or len(c.pads) not in (2, 3)
        or not re.fullmatch(r"(?:R|LED|Q)[A-Z0-9_]+", c.ref, re.I)
        or max(p.w, p.h) > 50
        or any(
            q.through or q.net in locked or (q.key != p.key and classes.get(q.net, {}).get("class") != "normal")
            for q in c.pads
        )
    ):
        return
    return p


def _isolated(board, row, pad):
    """Remove at most one line. Both ends must already lie in this one land."""
    net = pad.net
    side = _surface(pad, board)
    if row["index"] in _protected(board, net):
        raise ValueError("Protected return")
    cut = {r["segment"] for r in row["traces"]}
    hits = {
        i for i, s in enumerate(board.segs) if s.net == net and s.layer == side and pad_trace_contacts(pad, s)
    }
    if cut != hits or len(cut) > 1 or cut & _fixed_lines(board, net):
        raise ValueError("Shared or protected ground")
    rule = board.source.get("spec", {}).get("net_rules", {}).get(net, {})
    width = rule.get("width", board.rules.per_net.get(net, {}).get("width"))
    if not width or not math.isfinite(width):
        raise ValueError("Unknown ground width")
    if cut:
        (i,) = cut
        seg = board.segs[i]
        if (
            seg.layer != side
            or any(pad_copper_distance(pad, side, *q) > 1e-6 for q in _endpoints(seg))
            or any(p.key != pad.key and pad_trace_contacts(p, seg) for p in board.nets()[net])
            or any(
                j != i and s.net == net and s.layer == side and separation(trace(seg), trace(s)) < 1e-6
                for j, s in enumerate(board.segs)
            )
            or any(
                j != row["index"] and v.net == net and separation(trace(seg), hole(v)) < 1e-6
                for j, v in enumerate(board.vias)
            )
        ):
            raise ValueError("Nonlocal ground branch")
        width = max(width, seg.w)
    return cut, side, _width(board, net, width)


def _near(shape, origin, radius):
    a, b, c, d = shape.bounds(radius)
    return a <= origin[0] <= c and b <= origin[1] <= d


def _returns(si, via):
    for r in si["return_paths"]:
        if r["need"] != "via" or via.net not in r["plane_nets"] or r["nearest_mil"] is None:
            continue
        dist = math.dist(_xy(via), r["at"])
        if dist <= r["nearest_mil"] + 0.15:
            yield r["at"], dist


def _relocate(board, si, row, pad, radius, budget):
    vi = row["index"]
    via = board.vias[vi]
    cut, side, width = _isolated(board, row, pad)
    env = Space(board, via.net, cut, {vi})
    origin = _xy(pad)
    # All candidates are single, straight rays. Filter same-net copper to
    # the search disc while keeping the full different-net index.
    reach = min(radius, 36)
    halo = reach + max(via.d, width) / 2 + max(env.index.max_gap, env.ring_gap) + 1
    env.lands = [s for s in env.lands if _near(s, origin, halo)]
    env.holes = [s for s in env.holes if _near(s, origin, halo)]
    env.lines = [s for s in env.lines if _near(s, origin, halo)]
    constraints = list(_returns(si, via))
    rejected = Counter()
    choices = []
    attempted = 0
    for point in _sites(origin, [], reach):
        if attempted >= budget:
            break
        attempted += 1
        if math.dist(point, _xy(via)) > radius or any(
            math.dist(at, point) > old + 1e-6 for at, old in constraints
        ):
            rejected["movement or return"] += 1
            continue
        h = replace(via, x=point[0], y=point[1])
        s = Seg(via.net, side, *origin, *point, width)
        if not env.free_via(h) or not env.legal([s], [hole(h)]):
            rejected["clearance"] += 1
            continue
        if (
            any(
                p.owner != pad.key and p.layer in (side, ALL_LAYERS) and separation(p, trace(s)) <= 1e-6
                for p in env.lands
            )
            or any(separation(trace(s), v) < 1e-6 for v in env.holes)
            or any(separation(hole(h), l) < 1e-6 for l in env.lines)
        ):
            rejected["shared ground"] += 1
            continue
        gain = sum(old - math.dist(at, point) for at, old in constraints)
        choices.append(((round(s.length, 3), -gain, math.dist(_xy(h), _xy(via))), h, s))
    entry = dict(
        net=via.net,
        terminal=pad.key,
        accepted=False,
        attempted=attempted,
        candidates=len(choices),
        rejected=rejected,
    )
    for _, h, s in sorted(choices, key=lambda r: r[0])[:8]:
        vias = list(board.vias)
        vias[vi] = h
        trial = replace(env.fixed, segs=env.fixed.segs + [s], vias=vias)
        if any(connectivity_report(trial, CopperGraph(trial)).values()):
            rejected["disconnected"] += 1
            continue
        actual = audit(trial)["contacts"][vi]
        if actual["pads"] or len(actual["traces"]) != 1 or actual["layers"] != [side]:
            rejected["unintended contact"] += 1
            continue
        after = run_si(trial)
        if not _si_ok(si, after):
            rejected["SI regression"] += 1
            continue
        entry.update(
            accepted=True,
            before=_xy(via),
            after=_xy(h),
            length_mil=s.length,
            width_mil=width,
            protected_returns=len(constraints),
        )
        return trial, after, entry
    return board, si, entry


def escape_grounds(board, si, *, locked=(), locked_parts=(), radius=40, budget=512):
    """No cap, power IC, thermal array, shared return or single-plane inference."""
    initial, baseline = audit(board), si
    classes = classify_nets(board, si["config"])
    log = []
    targets = [
        (r["index"], p)
        for r in initial["contacts"]
        if (p := _eligible(board, r, classes, locked, locked_parts))
    ]
    for vi, pad in targets:
        row = audit(board)["contacts"][vi]
        try:
            board, si, entry = _relocate(board, si, row, pad, radius, budget)
        except ValueError as exc:
            entry = dict(net=pad.net, terminal=pad.key, accepted=False, reason=str(exc))
        log.append(entry)
    final = audit(board)
    if (
        not _si_ok(baseline, si)
        or any(new - old for old, new in zip(_contact_keys(initial), _contact_keys(final)))
        or final["smd_drill_overlap"] != initial["smd_drill_overlap"] - sum(r["accepted"] for r in log)
    ):
        raise ValueError("Unexpected ground contact or return change")
    return board, si, dict(before=initial["smd_drill_overlap"], after=final["smd_drill_overlap"], actions=log)
