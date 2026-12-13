"""Balance differential lengths per layer by sliding a via and its entry bend together."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
import math

from .model import ALL_LAYERS
from .refine import assess, pair_nets, quality
from .spacing import Shape, SpacingIndex, separation, trace
from .via_relief import hole, inside, slide_options, tail


def _ends(s):
    return (s.x1, s.y1), (s.x2, s.y2)


def _links(seed):
    links = defaultdict(list)
    for i, s in enumerate(seed.segs):
        a, b = _ends(s)
        links[s.net, s.layer, a].append((i, b))
        links[s.net, s.layer, b].append((i, a))
    return links


def _next(links, s, i, point):
    entries = links[s.net, s.layer, point]
    if len(entries) == 2:
        return next(e for e in entries if e[0] != i)
    return None


def elbow_options(seed, vi, limit):
    """Translate a diagonal landing between opposing straights. Leave both far ends fixed."""
    via = seed.vias[vi]
    arms = tail(seed, via)
    if len(arms) != 2 or arms[0][1].layer == arms[1][1].layer:
        return
    (i, arm), (j, bend) = sorted(arms, key=lambda r: min(abs(r[1].x2-via.x), abs(r[1].y2-via.y)))
    dx, dy = arm.x2-via.x, arm.y2-via.y
    if dx*dy or not arm.length or abs(abs(bend.x2-via.x)-abs(bend.y2-via.y)) > .15:
        return
    corner = (bend.x2, bend.y2)
    other = _next(_links(seed), bend, j, corner)
    if not other or any(v.net == via.net and (v.x, v.y) == corner for v in seed.vias):
        return
    k, end = other
    ex, ey = end[0]-corner[0], end[1]-corner[1]
    if dx*ex + dy*ey >= 0 or abs(dx*ey - dy*ex) > 1e-6:
        return
    for step in range(-limit, limit+1):
        if not step or arm.length-step < arm.w/2 or seed.segs[k].length+step < seed.segs[k].w/2:
            continue
        sx, sy = step*dx/arm.length, step*dy/arm.length
        x, y = round(via.x+sx, 6), round(via.y+sy, 6)
        u, v = round(corner[0]+sx, 6), round(corner[1]+sy, 6)
        edits = {i: replace(arm, x1=x, y1=y), j: replace(bend, x1=x, y1=y, x2=u, y2=v),
                 k: replace(seed.segs[k], x1=u, y1=v, x2=end[0], y2=end[1])}
        yield abs(step), replace(via, x=x, y=y), edits


def _offset(seed, links, j, distance, *, max_travel=.6):
    """Translate a support line, intersecting its neighbours without changing directions."""
    s = seed.segs[j]
    a, b = _ends(s)
    dx, dy = b[0]-a[0], b[1]-a[1]
    changes, points = {}, []
    for p in (a, b):
        hit = _next(links, s, j, p)
        if not hit or any(v.net == s.net and (v.x, v.y) == p for v in seed.vias):
            return None
        i, end = hit
        ex, ey = end[0]-p[0], end[1]-p[1]
        cross = dx*ey-dy*ex
        if abs(cross) < 1e-6 or i in changes:
            return None
        t = distance*s.length/cross
        if t >= 1 or abs(t)*seed.segs[i].length > max_travel:
            return None
        x, y = round(p[0]+t*ex, 6), round(p[1]+t*ey, 6)
        changes[i] = replace(seed.segs[i], x1=x, y1=y, x2=end[0], y2=end[1])
        points.append((x, y))
    (x, y), (u, v) = points
    if (u-x)*dx+(v-y)*dy <= 0:
        return None
    changes[j] = replace(s, x1=x, y1=y, x2=u, y2=v)
    if min(e.length for e in changes.values()) < 1:
        return None
    return changes


def _edit(seed, changes, vi=None, via=None):
    return replace(seed, segs=[changes.get(i, s) for i, s in enumerate(seed.segs)],
                   vias=[via if i == vi else v for i, v in enumerate(seed.vias)])


def _outer_bend(via, wire, lines):
    """Return the via-to-elbow distance for a single straight 45-degree exit."""
    if via.kind != "Via" or wire.kind != "Track":
        return
    p, = via.points
    for s in lines:
        if s.net != wire.net or s.layer != wire.layer or abs(s.w / 2 - wire.radius) > 1e-8:
            continue
        if p not in _ends(s):
            continue
        q = next((a for a in _ends(s) if a != p), None)
        if q is None or q not in wire.points:
            continue
        r = next((a for a in wire.points if a != q), None)
        if r is None:
            continue
        dot = (q[0]-p[0])*(r[0]-q[0]) + (q[1]-p[1])*(r[1]-q[1])
        if abs(dot/(s.length*math.dist(q,r)) - math.sqrt(0.5)) < 1e-6:
            return s.length


def _masked(via, wire, lines):
    # At y = half width, the inside edge of the outgoing 45-degree
    # strip starts at x = lead - half_width * tan(22.5 degrees).
    # Any part of its round cap within the annulus must therefore
    # already belong to the straight lead. No new copper bridge.
    lead = _outer_bend(via, wire, lines)
    return lead is not None and lead >= via.radius + wire.radius * (math.sqrt(2)-1) + 0.1


def _self_clear(seed, candidate, ids, vi=None, *, masked_caps=False):
    """No new non-adjacent copper contacts, no via-in-pad and no merged holes."""
    new = [trace(s) for s in candidate.segs] + [hole(v) for v in candidate.vias]
    old = [trace(s) for s in seed.segs] + [hole(v) for v in seed.vias]
    if vi is not None:
        ids = [*ids, len(seed.segs)+vi]
    for i in ids:
        a = new[i]
        for j, b in enumerate(new):
            if i == j or a.net != b.net or (a.layer != b.layer and ALL_LAYERS not in (a.layer, b.layer)):
                continue
            if set(a.points).intersection(b.points) and not a.kind == b.kind == "Via":
                continue
            if separation(a, b) < 1e-7 and (a.kind == b.kind == "Via" or separation(old[i], old[j]) > 1e-7):
                if masked_caps and (_masked(a, b, candidate.segs) or _masked(b, a, candidate.segs)):
                    continue
                return False
        for pad in seed.nets().get(a.net, ()):
            for g in pad.geometry:
                if a.layer != g.layer and ALL_LAYERS not in (a.layer, g.layer):
                    continue
                obj = Shape(a.net, g.layer, g.points, g.radius, pad.key)
                if separation(a, obj) < 1e-7 and (a.kind == "Via" or separation(old[i], obj) > 1e-7):
                    return False
    return True


def _violations(seed, gap):
    index = SpacingIndex(replace(seed, comps={}, segs=[], vias=[]))
    for i, s in enumerate(seed.segs):
        shape = replace(trace(s), owner=str(i))
        for obj in index.blockers(shape, gap):
            yield i, int(obj.owner), max(gap, seed.rules.clearance_of(obj.net), seed.rules.clearance_of(s.net),
                                          index.gaps.get((shape.kind, obj.kind), 0.)) - separation(shape, obj)
        index.add(shape)


def clean_corners(seed, fixed, gap, limit=12):
    """Resolve small rounding errors between differential traces, never relax the gap."""
    edits = []
    for _ in range(limit):
        bad = list(_violations(seed, gap))
        if not bad or max(v for _, _, v in bad) > .2:
            break
        links, best = _links(seed), None
        ids = {i for a, b, _ in bad for i in (a, b)}
        for i in sorted(ids):
            for d in (.08, -.08, .16, -.16, .25, -.25):
                change = _offset(seed, links, i, d)
                if not change or any(fixed.blocker(trace(s)) or not inside(seed, trace(s)) for s in change.values()):
                    continue
                trial = _edit(seed, change)
                errors = list(_violations(trial, gap))
                if len(errors) >= len(bad) or sum(e[2] for e in errors) >= sum(e[2] for e in bad):
                    continue
                score = len(errors), abs(d), abs(sum(s.length-seed.segs[k].length for k, s in change.items()))
                if (best is None or score < best[0]) and _self_clear(seed, trial, change):
                    best = score, trial, dict(net=seed.segs[i].net, vertices=_ends(seed.segs[i]), offset_mil=d)
        if best is None:
            break
        _, seed, move = best
        edits.append(move)
    return seed, edits


def _imbalance(seed, positive):
    lengths = Counter()
    for s in seed.segs:
        lengths[s.layer] += s.length if s.net == positive else -s.length
    return sum(map(abs, lengths.values()))/2


def _choices(seed, fixed, vi, limit):
    original = seed.vias[vi]
    if not fixed.blocker(hole(original)):
        yield 0, original, {}
    for options in (elbow_options, slide_options):
        for dist, via, change in options(seed, vi, limit):
            if not dist or abs(sum(s.length-seed.segs[i].length for i, s in change.items())) > 1e-5:
                continue
            if any(not inside(seed, c) or fixed.blocker(c) for c in [hole(via), *map(trace, change.values())]):
                continue
            if _self_clear(seed, _edit(seed, change, vi, via), change, vi):
                yield dist, via, change


def _transition(seed, fixed, ids, dp, limit):
    """Search both legs together. A displacement in just one leg can invalidate the pair."""
    pi, ni = ids
    gap = dp.get("gap_mil", 0.)
    pitch = seed.rules.pitch_of(dp["p"])
    choices = [list(_choices(seed, fixed, i, limit)) for i in ids]
    old = [seed.vias[i] for i in ids]
    bound = max(2*pitch+4, math.hypot(old[0].x-old[1].x, old[0].y-old[1].y))
    for pa, p, ps in choices[0]:
        for na, n, ns in choices[1]:
            span = math.hypot(p.x-n.x, p.y-n.y)
            if span > bound:
                continue
            trial = _edit(_edit(seed, ps, pi, p), ns, ni, n)
            idx = SpacingIndex(replace(trial, comps={}, segs=[], vias=[]))
            for c in [*map(hole, trial.vias), *map(trace, trial.segs)]:
                if idx.blocker(c, gap):
                    break
                idx.add(c)
            else:
                steps = [dict(net=v.net, start=(src.x, src.y), end=(v.x, v.y))
                         for src, v in zip(old, (p, n)) if src != v]
                yield trial, steps, pa+na, span


def rebalance(board, dp, z, series, *, before, si, growth=.05, locked=(), limit=15):
    """Correct skew by layer on an already coupled pair with an ordered via sequence."""
    nets = pair_nets(dp)
    path = before["path"]
    if (set(nets).intersection(locked) or not path["symmetric"] or not path["via_separations_mil"]
            or before["unpaired_vias"] or before["uncoupled_mid_mm"] or before["layer_mismatch_mm"] <= 0):
        raise ValueError("Requires an unlocked coupled pair with matched transitions and layer imbalance")
    seed = replace(board, segs=[replace(s, w=dp.get("width_mil", board.rules.width_of(s.net)))
                                for s in board.segs if s.net in nets], vias=[v for v in board.vias if v.net in nets])
    fixed = SpacingIndex(board, nets)
    seed, edits = clean_corners(seed, fixed, dp.get("gap_mil", 0.))
    sites = {(v.net, (v.x, v.y)): i for i, v in enumerate(seed.vias)}
    states = [(seed, [], 0., 0.)]
    log = dict(corners=edits, accepted=False, states=0, trials=[])
    for p, n in zip(path["p"]["transitions"], path["n"]["transitions"]):
        if p["kind"] != "via":
            continue
        ids = sites[nets[0], tuple(p["xy"])], sites[nets[1], tuple(n["xy"])]
        options = []
        for current, moves, cost, span in states:
            for trial, steps, dist, sep in _transition(current, fixed, ids, dp, limit):
                log["states"] += 1
                options.append((trial, moves+steps, cost+dist, max(span, sep)))
        states = sorted(options, key=lambda r: (round(_imbalance(r[0], nets[0]), 5), r[3], r[2]))[:8]
        if not states:
            log["reason"] = "No feasible coupled transition"
            return None, log
    for trial, moves, _, _ in states:
        if not moves:
            continue
        try:
            q = quality(trial, dp, z)
        except ValueError:
            continue
        if q["layer_mismatch_mm"] >= before["layer_mismatch_mm"] or q["uncoupled_mid_mm"]:
            continue
        candidate, result = assess(board, trial, dp, z, before, si, growth, series)
        log["trials"].append(dict(moves=moves, rejected=result["rejected"]))
        if candidate is not None:
            log.update(accepted=True, after=result["after"], moves=moves)
            return candidate, log
    log["reason"] = "No improvement within skew, clearance and return constraints"
    return None, log
