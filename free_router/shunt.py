"""Move an identified shunt passive and reroute both short tails against actual copper."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import math
from pathlib import Path
import re

from .bundle_job import dogleg
from .copper import CopperGraph, connectivity_report, _pt_seg_dist, pad_trace_contacts
from .dsn import read_dsn
from .model import Seg, is_gnd
from .placement import transformed
from .refine import _other_issues
from .si import run_si
from .spacing import Shape, SpacingIndex, separation, trace
from .via_relief import hole, inside, tail


def _trim(board, pad, anchor):
    """Walk to a fixed contact. Retain the far half of a trace merged over a pad."""
    points = (pad.x, pad.y)
    removed, keep = [], []
    while True:
        choices = []
        for i, s in enumerate(board.segs):
            if i in removed or s.net != pad.net or not pad.on(s.layer):
                continue
            for a, b in (((s.x1, s.y1), (s.x2, s.y2)), ((s.x2, s.y2), (s.x1, s.y1))):
                if math.dist(a, points) < .12:
                    choices.append((i, a, b))
        if len(choices) != 1:
            raise ValueError("Ambiguous terminal or branch")
        i, a, b = choices[0]
        s = board.segs[i]
        removed.append(i)
        dist, t = _pt_seg_dist(*anchor, *a, *b)
        if dist < s.w/2 and t > 0:
            join = a[0]+t*(b[0]-a[0]), a[1]+t*(b[1]-a[1])
            if math.dist(join, b) > .001:
                keep.append(replace(s, x1=join[0], y1=join[1], x2=b[0], y2=b[1]))
            return removed, keep, join
        if any(p.net == s.net and p.key != pad.key and pad_trace_contacts(p, s) for p in board.pads):
            raise ValueError("Tail crosses another pad")
        if any(v.net == s.net and separation(trace(s), hole(v)) < 1e-6 for v in board.vias):
            raise ValueError("Tail crosses a via")
        points = b


def _envelopes(board):
    dx, dy = board.source["dsn_to_board_offset"]
    dsn = read_dsn(Path(board.source["dsn"]).read_text(encoding="utf-8"))
    result = {}
    for c in board.comps.values():
        data = dsn["package_outlines"].get(c.ref, [])
        result[c.ref] = [Shape(c.ref, c.side, tuple((x+dx, y+dy) for x, y in g.points),
                               g.radius, c.ref) for g in data]
        if not result[c.ref]:
            x, y, u, v = c.bbox
            result[c.ref] = [Shape(c.ref, c.side, ((x, y), (u, y), (u, v), (x, v)), 0, c.ref)]
    return result


def _moved(shape, c, dx, dy, angle):
    co, si = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    pts = tuple((c.x+dx+co*(x-c.x)-si*(y-c.y), c.y+dy+si*(x-c.x)+co*(y-c.y)) for x, y in shape.points)
    return replace(shape, points=pts)


def _pads(part):
    return [Shape(p.net, g.layer, g.points, g.radius, p.key, "SMD Pad") for p in part.pads for g in p.geometry]


def _routes(net, layer, start, end, width):
    for a, b in ((start, end), (end, start)):
        path = dogleg(a, b)
        if len(path) == 3 and min(math.dist(x, y) for x, y in zip(path, path[1:])) < width/2:
            continue
        yield [Seg(net, layer, *x, *y, width) for x, y in zip(path, path[1:]) if x != y]


def _ground_sites(pad, old, max_move):
    # Keep a legal existing via where possible. Otherwise move toward the ground pad.
    steps = [(0., 0.)]
    for r in range(20, 61, 4):
        for i in range(8):
            theta = i*math.pi/4
            steps.append((round(r*math.cos(theta), 3), round(r*math.sin(theta), 3)))
    for dx, dy in steps:
        v = old if not (dx or dy) else replace(old, x=pad.x+dx, y=pad.y+dy)
        if math.hypot(old.x-v.x, old.y-v.y) <= max_move and math.hypot(v.x-pad.x, v.y-pad.y) <= 60:
            yield v


def _safe_leg(index, lines, taboo):
    return bool(lines) and not any(index.blocker(trace(s)) or any(
        separation(trace(s), t) < max(index.rules.clearance_of(s.net), index.rules.clearance_of(t.net),
                                      index.gaps.get(("Track", t.kind), 0))
        for t in taboo if t.net != s.net) for s in lines)


def _passive(board, stub, locked):
    pad = board.pad(stub["to"])
    c = board.comps[pad.comp]
    if (c.fixed or c.ref in locked or not re.fullmatch("[CR][A-Za-z0-9_]+", c.ref, re.I)
            or len(c.pads) != 2 or any(p.through or p.net in locked for p in c.pads)):
        raise ValueError("Fixed or unsupported passive")
    ground = next((p for p in c.pads if is_gnd(p.net)), None)
    if (not ground or pad.net == ground.net or pad.net != stub["net"]
            or len(board.planes.get(ground.net, [])) < 2
            or any(pad.net in (d["p"], d["n"]) for d in board.diff_pairs)):
        raise ValueError("Not a shunt with a known plane return")
    feeds = [(i, s) for i, s in enumerate(board.segs)
             if s.net == ground.net and s.layer == c.side and pad_trace_contacts(ground, s)]
    if len(feeds) != 1:
        raise ValueError("Need an isolated ground tail")
    gi, g = feeds[0]
    sites = [(i, v) for i, v in enumerate(board.vias) if v.net == g.net and
             (v.x, v.y) in ((g.x1, g.y1), (g.x2, g.y2))]
    if len(sites) != 1 or len(tail(board, sites[0][1])) != 1:
        raise ValueError("Shared or missing ground via")
    vi, via = sites[0]
    if any(s.net == via.net and i != gi and separation(trace(s), hole(via)) < 1e-7
           for i, s in enumerate(board.segs)):
        raise ValueError("Ground via has other copper contacts")
    return c, pad, ground, gi, g, vi, via


def shorten(board, stub, *, max_move=120, locked=(), step=8, trials=6000):
    """Find a small legal translation first. Try rotation if translation alone fails."""
    c, pad, ground, gi, g, vi, via = _passive(board, stub, locked)
    original = run_si(board)
    other_issues = _other_issues(original)
    removed, keep, join = _trim(board, pad, stub["at"])
    if any(board.segs[i].layer != c.side for i in removed):
        raise ValueError("Need a same-side branch")
    width = board.segs[removed[0]].w
    fixed = replace(board, comps={k: v for k, v in board.comps.items() if k != c.ref},
                    segs=[s for j, s in enumerate(board.segs) if j not in removed and j != gi]+keep,
                    vias=[v for j, v in enumerate(board.vias) if j != vi])
    index = SpacingIndex(fixed)
    bodies = _envelopes(board)
    body_index = SpacingIndex(replace(board, comps={}, segs=[], vias=[]))
    for ref, shapes in bodies.items():
        if ref != c.ref:
            for shape in shapes:
                body_index.add(shape)
    info = dict(ref=c.ref, terminal=pad.key, accepted=False, before_mm=stub["len_mm"],
                attempted=0, rejected=Counter())
    candidates = []
    grid = range(-(max_move//step)*step, max_move+1, step)
    for dx in grid:
        for dy in grid:
            movement = math.hypot(dx, dy)
            if not 0 < movement <= max_move:
                continue
            for angle in (0, 90, -90, 180, 45, -45, 135, -135):
                point = _moved(Shape("", "", ((pad.x, pad.y),), 0., ""), c, dx, dy, angle).points[0]
                length = math.dist(point, join)*.0254
                if length <= stub["limit_mm"]:
                    candidates.append((abs(angle), movement, length, dx, dy, angle))

    for _, _, _, dx, dy, angle in sorted(candidates)[:trials]:
        info["attempted"] += 1
        package = [_moved(shape, c, dx, dy, angle) for shape in bodies[c.ref]]
        if any(not inside(board, shape) or body_index.blocker(shape) for shape in package):
            info["rejected"]["body"] += 1
            continue
        part = transformed(c, c.x+dx, c.y+dy, (c.rot+angle) % 360)
        shapes = _pads(part)
        if any(index.blocker(shape) or not inside(board, shape) for shape in shapes):
            info["rejected"]["pad"] += 1
            continue
        dst = next(p for p in part.pads if p.key == pad.key)
        ref = next(p for p in part.pads if p.key == ground.key)
        for wire in _routes(dst.net, part.side, (dst.x, dst.y), join, width):
            length = sum(s.length for s in wire)*.0254
            if length > stub["limit_mm"] or not _safe_leg(index, wire, shapes):
                continue
            for site in _ground_sites(ref, via, max_move):
                h = hole(site)
                if index.blocker(h) or not inside(board, h):
                    continue
                if any(separation(h, t) < (1 if t.net == h.net else max(
                        board.rules.clearance_of(h.net), board.rules.clearance_of(t.net),
                        index.gaps.get(("Via", t.kind), 0))) for t in shapes):
                    continue
                if any(separation(h, hole(t)) < 1 for t in fixed.vias):
                    continue
                if any(separation(h, trace(s)) < max(board.rules.clearance_of(s.net),
                                                     board.rules.clearance_of(h.net),
                                                     index.gaps.get(("Via", "Track"), 0)) for s in wire):
                    continue
                for ret in _routes(ref.net, part.side, (ref.x, ref.y), (site.x, site.y), g.w):
                    if not _safe_leg(index, ret, shapes+[trace(s) for s in wire]):
                        continue
                    result = replace(fixed, comps={**fixed.comps, c.ref: part},
                                     segs=fixed.segs+wire+ret, vias=fixed.vias+[site])
                    audit = connectivity_report(result, CopperGraph(result))
                    if any(audit.values()):
                        info["rejected"]["connectivity"] += 1
                        continue
                    si = run_si(result)
                    if (si["metrics"]["issues"] >= original["metrics"]["issues"]
                            or any(v > other_issues.get(k, -1) for k, v in _other_issues(si).items())
                            or any(r["to"] == pad.key for r in si["stubs"])
                            or any(si["metrics"][k] > original["metrics"][k] for k in (
                                "si_return_missing", "si_split_crit", "si_noref_crit_mm", "si_slot_crit",
                                "si_stubs", "si_via_stubs"))):
                        info["rejected"]["si"] += 1
                        break
                    info.update(accepted=True, after_wire_mm=length, join=join,
                                before=dict(x=c.x, y=c.y, rot=c.rot),
                                move=dict(ref=c.ref, x=part.x, y=part.y, rot=part.rot),
                                via=dict(net=via.net, before=[via.x, via.y], after=[site.x, site.y]))
                    return result, info
        info["rejected"]["fanout"] += 1
    return None, info

def decoupler(board, ref, locked):
    """Only translate bypass capacitors with an isolated, existing centred ground via."""
    c = board.comps.get(ref)
    if (not c or c.fixed or ref in locked or not re.fullmatch(r"C[A-Za-z0-9_]+", ref, re.I)
            or len(c.pads) != 2 or any(p.through or p.net in locked for p in c.pads)):
        return None
    ground, supply = sorted(c.pads, key=lambda p: not is_gnd(p.net))
    if (not is_gnd(ground.net) or len(set(board.planes.get(ground.net, []))) < 2
            or not re.match(r"^(?:VCC|VDD|VBUS|AVDD|DVDD)(?:$|[_0-9])", supply.net, re.I)
            or any(supply.net in (d["p"], d["n"]) for d in board.diff_pairs)):
        return None
    sites = [v for v in board.vias if v.net == ground.net and math.hypot(v.x-ground.x, v.y-ground.y) < .01]
    if len(sites) != 1:
        return None
    via, = sites
    if any(s.net == via.net and (pad_trace_contacts(ground, s) or separation(hole(via), trace(s)) < 1e-6)
           for s in board.segs):
        return None
    if any(p.net == via.net and p.key != ground.key and
           any(separation(hole(via), Shape(p.net, g.layer, g.points, g.radius, p.key)) < 1e-6
               for g in p.geometry) for p in board.pads):
        return None
    feeds = [s for s in board.segs if s.net == supply.net and s.layer == c.side and pad_trace_contacts(supply, s)]
    if len(feeds) != 1:
        return None
    s, = feeds
    a, b = sorted(((s.x1, s.y1), (s.x2, s.y2)), key=lambda p: math.dist(p, (supply.x, supply.y)))
    anchors = [v for v in board.vias if v.net == s.net and (v.x, v.y) == b]
    if len(anchors) != 1 or math.dist(a, (supply.x, supply.y)) > .1 or s.length > 80:
        return None
    return c, via, s, anchors[0]


def translate(board, binding, envelopes, max_move, returns):
    """Search a bounded grid with the new signal path already present."""
    c, via, feed, anchor = binding
    base = replace(board, comps={k: v for k, v in board.comps.items() if k != c.ref},
                   segs=[s for s in board.segs if s != feed], vias=[v for v in board.vias if v != via])
    index = SpacingIndex(base)
    bodies = SpacingIndex(replace(base, comps={}, segs=[], vias=[]))
    for ref, shapes in envelopes.items():
        if ref != c.ref:
            for shape in shapes:
                bodies.add(shape)
    centre = replace(hole(anchor), radius=0.)
    def margin(shapes):
        return min(separation(centre, t) for t in shapes if t.net == feed.net)
    old = margin(_pads(c))
    power = next(p for p in c.pads if p.net == feed.net)
    # Never lengthen the feed, place another via in a pad or expose more of the supply drill.
    limit = min(60, max_move)
    grid = range(-(limit//2)*2, limit+1, 2)
    offsets = sorted((dx*dx+dy*dy, dx, dy) for dx in grid for dy in grid
                     if 0 < dx*dx+dy*dy <= limit*limit
                     and math.hypot(power.x+dx-anchor.x, power.y+dy-anchor.y) <= feed.length)
    for count, (_, dx, dy) in enumerate(offsets, 1):
        v = replace(via, x=via.x+dx, y=via.y+dy)
        if any(math.hypot(x-v.x, y-v.y) > dist+.01 for (x, y), dist in returns):
            continue
        if not inside(board, hole(v)) or index.blocker(hole(v)):
            continue
        package = [_moved(t, c, dx, dy, 0) for t in envelopes[c.ref]]
        if any(not inside(board, t) or bodies.blocker(t) for t in package):
            continue
        part = transformed(c, c.x+dx, c.y+dy)
        pads = _pads(part)
        if margin(pads) < old-1e-6 or any(not inside(board, t) or index.blocker(t) for t in pads):
            continue
        if any(separation(hole(v), hole(o)) < 1 or
               (o != anchor and any(separation(hole(o), t) < 1 for t in pads)) for o in base.vias):
            continue
        if any(s.net == v.net and separation(trace(s), hole(v)) < 1 for s in base.segs):
            continue
        wire = replace(feed, x1=anchor.x, y1=anchor.y, x2=power.x+dx, y2=power.y+dy)
        if not wire.length or not _safe_leg(index, [wire], pads+[hole(v)]):
            continue
        result = replace(base, comps={**base.comps, c.ref: part}, segs=base.segs+[wire], vias=base.vias+[v])
        evidence = dict(accepted=True, ref=c.ref, kind="bypass", attempted=count,
                        move=dict(ref=c.ref, x=part.x, y=part.y, rot=part.rot),
                        before=dict(x=c.x, y=c.y, rot=c.rot),
                        feed_mil=[feed.length, wire.length], drill_to_pad_mil=[old, margin(pads)],
                        via=dict(net=via.net, before=[via.x, via.y], after=[v.x, v.y]))
        return result, evidence
    return None, None
