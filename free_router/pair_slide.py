"""Move a bend between parallel runs without changing length, layer, or endpoints."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import math

from .refine import assess, pair_nets, rank
from .si import _uncoupled
from .model import ALL_LAYERS
from .spacing import Shape, SpacingIndex, separation, trace


def offsets(segs, vias, pitch, limit, *, step=3):
    """Yield three replacement segments in path order, regardless of input orientation."""
    ends = defaultdict(list)
    for i, s in enumerate(segs):
        a, b = (s.x1, s.y1), (s.x2, s.y2)
        ends[s.net, s.layer, a].append((i, b))
        ends[s.net, s.layer, b].append((i, a))
    locked = {(v.net, (v.x, v.y)) for v in vias}
    for mid, s in enumerate(segs):
        a, b = (s.x1, s.y1), (s.x2, s.y2)
        left, right = ends[s.net, s.layer, a], ends[s.net, s.layer, b]
        if (len(left) != 2 or len(right) != 2 or (s.net, a) in locked or (s.net, b) in locked):
            continue
        i, start = next(t for t in left if t[0] != mid)
        j, end = next(t for t in right if t[0] != mid)
        dx, dy = a[0] - start[0], a[1] - start[1]
        ex, ey = end[0] - b[0], end[1] - b[1]
        scale = max(abs(dx), abs(dy))
        if (scale == 0 or i == j or dx*ex + dy*ey <= 0 or abs(dx*ey - dy*ex) > 1e-6
                or abs(dx*(b[1]-a[1]) - dy*(b[0]-a[0])) < 1e-6):
            continue
        for distance in range(step, limit+1, step):
            for sign in (-1, 1):
                sx, sy = sign * distance * dx / scale, sign * distance * dy / scale
                amount = math.copysign(math.hypot(sx, sy), sign)
                if min(segs[i].length + amount, segs[j].length - amount) < pitch:
                    continue
                c, d = (a[0] + sx, a[1] + sy), (b[0] + sx, b[1] + sy)
                changes = {k: replace(segs[k], x1=p[0], y1=p[1], x2=q[0], y2=q[1])
                           for k, p, q in ((i, start, c), (mid, c, d), (j, d, end))}
                yield changes, dict(net=s.net, layer=s.layer, vertices=[a, b], delta_mil=[sx, sy])


def _length(segs, legs, pads, gap, breakout):
    return sum(_uncoupled(s, legs[s.net], pads, gap, breakout)[0] for s in segs) * .0254 / 2


def improve(base, candidate, dp, z, before, si, growth, series, initial, limit):
    """Require a gain including fanout areas as well as outside them. Keep the original on failure."""
    p, n = pair_nets(dp)
    segs = [s for s in candidate.segs if s.net in (p, n)]
    pitch = base.rules.pitch_of(p)
    gap = 2 * pitch + 4
    pads = [(pad.x, pad.y) for pad in base.pads if pad.net in (p, n)]
    breakout = si["config"]["si_breakout_mil"]
    fixed = SpacingIndex(candidate, (p, n))
    via_shapes = [Shape(v.net, ALL_LAYERS, ((v.x, v.y),), v.d/2, v.net, "Via")
                  for v in candidate.vias if v.net in (p, n)]
    pad_shapes = [Shape(pad.net, g.layer, g.points, g.radius, pad.key)
                  for pad in base.pads if pad.net in (p, n) for g in pad.geometry]
    for via in via_shapes:
        fixed.add(via)

    def opposite(rows):
        return {p: [s for s in rows if s.net == n], n: [s for s in rows if s.net == p]}

    full = _length(segs, opposite(segs), [], gap, 0.)
    mid = initial["uncoupled_mid_mm"]
    proposals = []
    tested = 0
    for changes, move in offsets(segs, candidate.vias, pitch, limit):
        if tested >= 1024 or mid <= 0:
            break
        tested += 1
        shapes = [trace(s) for s in changes.values()]
        if any(fixed.blocker(shape) for shape in shapes):
            continue
        # Avoid new necks, shorts to the partner and accidental self-contacts.
        other = [trace(s) for i, s in enumerate(segs) if i not in changes and s.layer == move["layer"]]
        local = other + via_shapes + [t for t in pad_shapes if t.layer in (move["layer"], ALL_LAYERS)]
        additions = [shapes[1]]
        for i, changed in changes.items():
            old = segs[i]
            if changed.length > old.length + 1e-8:
                start, end = (changed.x1, changed.y1), (changed.x2, changed.y2)
                # The fixed end may appear last in the original, unordered segment.
                endpoints = {(old.x1, old.y1), (old.x2, old.y2)}
                common = endpoints.intersection((start, end))
                a, = endpoints - common
                b, = {start, end} - common
                additions.append(Shape(changed.net, changed.layer, (a, b), changed.w/2, changed.net))
        if any(separation(u, t) < base.rules.clearance_of(u.net) - 1e-7 for u in additions for t in local):
            continue
        rows = [changes.get(i, s) for i, s in enumerate(segs)]
        partners = opposite(rows)
        total = _length(rows, partners, [], gap, 0.)
        if total >= full - 1e-5:
            continue
        partial = _length(rows, partners, pads, gap, breakout)
        if partial >= mid - 1e-5:
            continue
        proposals.append((round(total, 6), math.hypot(*move["delta_mil"]), partial, move, rows))

    log = dict(tested=tested, candidates=len(proposals), full_before_mm=full)
    for total, _, _, move, rows in sorted(proposals, key=lambda r: r[:3])[:8]:
        seed = replace(candidate, segs=rows)
        board, evidence = assess(base, seed, dp, z, before, si, growth, series)
        if board is None or rank(evidence["after"]) >= rank(initial):
            continue
        path = evidence["after"]["path"]
        if any(abs(path[k]["mm"] - initial["path"][k]["mm"]) > 1e-7 for k in ("p", "n")):
            continue
        log.update(move=move, full_after_mm=total)
        return board, evidence, log
    return candidate, None, log
