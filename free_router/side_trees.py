"""Topology-led routing of two switched differential buses with asymmetric resistor taps."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from itertools import islice

from . import coupled_maze as cm
from . import joint, semantic, tap_bank, transit
from . import signal_maze as sm
from .link_job import require
from .model import Via
from .refine import pair_nets
from .spacing import SpacingIndex
from .transit import _coord as xy
from .transit import _pins, _spacing
from .tree_paths import measure


@dataclass(frozen=True)
class Tree(transit.Bus):
    switches: tuple[str, str]
    loads: tuple[str, ...]

    @property
    def host(self):
        return self.taps[0]

    @property
    def clamp(self):
        return self.taps[1]

    @property
    def socket(self):
        return self.connectors[0]


def pin(board, ref, n):
    (pad,) = [p for p in board.comps[ref].pads if p.net == n]
    return pad


def discover(board):
    """Bind one controller, protection device and connector per bus, plus two shared switches."""
    nets = board.nets()
    found = []
    for src in semantic.detect_diff_pairs(board):
        if semantic.pair_speed(board, src) != "slow":
            continue
        names = pair_nets(src)
        if not all(n in nets for n in names):
            continue
        pins = [nets[n] for n in names]
        parts = [{p.comp for p in row} for row in pins]
        if any(len(row) != len(keys) for row, keys in zip(pins, parts)):
            continue
        both = set.intersection(*parts)
        if len(both) != 3:
            continue
        plugs = [r for r in both if board.comps[r].is_connector]
        clamps = [r for r in both if r.startswith("D") and len(board.comps[r].pads) == 3]
        hosts = [r for r in both if board.comps[r].is_ic]
        if not len(plugs) == len(clamps) == len(hosts) == 1:
            continue
        if any(p.through != (p.comp in plugs) or not p.on("Top") for row in pins for p in row):
            continue
        extra = [row - both for row in parts]
        switches = [[k for k in row if board.comps[k].is_ic] for row in extra]
        if any(len(v) != 1 for v in switches):
            continue
        switches = tuple(v[0] for v in switches)
        loads = tuple(sorted(set.union(*extra) - set(switches)))
        if len(loads) not in (1, 2) or any(
            not k.startswith("R") or not board.comps[k].is_two_pin for k in loads
        ):
            continue
        if not all(transit.supported(board, names, l) for l in ("Top", "Bottom")):
            continue
        widths = {board.rules.width_of(n) for n in names}
        gaps = {board.rules.clearance_of(n) for n in names}
        if len(widths) != 1 or len(gaps) != 1:
            continue
        dp = dict(src, width_mil=widths.pop(), gap_mil=gaps.pop())
        if any(src.get(k, dp[k]) != dp[k] for k in ("width_mil", "gap_mil")):
            continue
        found.append(Tree(dp, tuple(plugs), (hosts[0], clamps[0]), "Top", switches, loads))
    combos = []
    for first in found:
        if len(first.loads) != 1:
            continue
        pos, _ = pair_nets(first.pair)
        r = board.comps[first.loads[0]]
        if pos not in {p.net for p in r.pads}:
            continue
        (side,) = [p.net for p in r.pads if p.net != pos]
        if not side or len(nets.get(side, ())) != 2 or first.switches[1] not in {p.comp for p in nets[side]}:
            continue
        for second in found:
            if not (
                first.switches == second.switches
                and len(second.loads) == 2
                and first.names.isdisjoint(second.names)
            ):
                continue
            if set(first.chain) & set(second.chain):
                continue
            banks = tap_bank.groups(board, {second.pair["n"]}, ())
            if any(refs == second.loads and p.comp == first.switches[0] for _, refs, p in banks):
                combos.append((first, second))
    require(len(combos) == 1, "Expected one unambiguous pair of switched differential trees")
    return combos[0]


def _guards(board, prior):
    """Reserve observed fanout at crowded packages, only for the paired search."""
    pins = [
        p
        for c in prior.comps.values()
        if len(c.pads) > 32 and xy(c) == xy(board.comps[c.ref]) and c.rot == board.comps[c.ref].rot
        for p in c.pads
        if p.net in prior.planes and not p.through
    ]
    vias = [v for v in prior.vias if any(p.net == v.net and math.dist(xy(v), xy(p)) < 95 for p in pins)]
    segs = [
        s
        for s in prior.segs
        if s.layer == "Top"
        and any(
            p.net == s.net and min(math.dist(u, xy(p)) for u in ((s.x1, s.y1), (s.x2, s.y2))) < 60 for p in pins
        )
    ]
    return replace(board, vias=board.vias + vias, segs=board.segs + segs)


def tuned(board, tree, delta, limit):
    if abs(delta) <= limit:
        yield board, {}
        return
    short, long = pair_nets(tree.pair)
    if delta > 0:
        short, long = long, short
    yield from islice(joint.tune_length(board, short, long, abs(delta)), 8)


def spine(board, d, prior, step, limit, budget, log, reverse=True):
    """Couple the two legs through every maze turn, ahead of any asymmetric branch."""
    require(not any(s.net in d.names for s in board.segs + board.vias), "Need two open legs")
    protected = _guards(board, prior) if prior else board
    span = transit._span(protected, d, d.taps)
    m = cm.PairMaze(span, d.pair, budget=budget, step=step, via_limit=0)
    path = next(m.search(reverse=reverse, weight=2.0 if prior else 1.5), None)
    require(path is not None, "No planar trunk through " + d.clamp)
    route = path[0]
    raw = replace(board, segs=board.segs + route.segs)
    delta = sum((s.length if s.net == d.pair["p"] else -s.length) for s in route.segs) * 0.0254
    for candidate, meta in tuned(raw, d, delta, limit):
        try:
            _spacing(candidate, d.names)
        except ValueError:
            continue
        log[d.clamp] = dict(
            states=m.states,
            step=m.step,
            reverse=reverse,
            initial_skew_mm=abs(delta),
            tuning=meta,
            reserved_vias=len(protected.vias) - len(board.vias),
        )
        return candidate
    raise ValueError("Cannot balance the measured paths to " + d.clamp)


def _index(board):
    return SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)


def _connect(b, n, start, layer, step, budget, goal=None):
    """An unspecified goal taps the existing tree, splitting a segment where necessary."""
    t = sm.SignalTree(b, n, _index(b), None, 0, sm._record(n), budget + 100)
    t.layers = [layer]
    t.z = {layer: 0}
    if goal is None:
        t.lines = [s for s in b.segs if s.net == n and s.layer == layer]
        goals = {
            layer: sorted(
                {
                    pt
                    for s in t.lines
                    for pt in ((s.x1, s.y1), (s.x2, s.y2), cm._round(((s.x1 + s.x2) / 2, (s.y1 + s.y2) / 2)))
                }
            )
        }
    else:
        goals = {layer: [goal]}
    require(t.connect(start, goals, step, budget), "No " + layer + " branch for " + start.key)
    old = b.segs if goal is not None else [s for s in b.segs if s.net != n or s.layer != layer]
    return replace(b, segs=old + t.lines)


def tapped(b, n, ref, step=10, budget=15000):
    return _connect(b, n, pin(b, ref, n), "Top", step, budget)


def _site(b, n, pt, goal=None):
    t = sm.SignalTree(b, n, _index(b), (24, 12), 0, sm._record(n), 2000)
    require(t.via(pt, []), "No clearance for " + n + " via")
    start = replace(b.nets()[n][0], x=pt[0], y=pt[1], layers=frozenset({"Top"}), geometry=None)
    q = _connect(b, n, start, "Top", 8, 1800, goal)
    return replace(q, vias=q.vias + [Via(n, *pt, 24, 12)])


def first_tree(b, d, skew, budget, log, step=12, reverse=True):
    base = spine(b, d, None, step, skew, budget, log, reverse)
    pos, neg = pair_nets(d.pair)
    for order in (("n", "P", "N", "p"), ("p", "n", "P", "N"), ("P", "N", "n", "p"), ("n", "N", "P", "p")):
        q = base
        try:
            for action in order:
                n = pos if action.lower() == "p" else neg
                if action.isupper():
                    q = _connect(q, n, pin(q, d.clamp, n), "Top", 8, 4300, xy(pin(q, d.socket, n)))
                else:
                    q = tapped(q, n, d.switches[int(n == neg)], 8, 4300)
            q = tapped(q, pos, d.loads[0], 8, 4300)
            _spacing(q, d.names)
            delta = measure(q, d)["connector_delta_mm"]
            for r, detail in tuned(q, d, delta, skew):
                result = measure(r, d)
                if max(abs(result[k]) for k in ("connector_delta_mm", "clamp_delta_mm")) > skew + 1e-7:
                    continue
                _spacing(r, d.names)
                log[d.socket] = dict(order=order, tuning=detail)
                return r
        except ValueError:
            continue
    raise ValueError("No complete balanced outer tree on " + pos)


def _transition_sites(b, d):
    """Look for an opposed via pair astride an accessible length of the common trunk."""
    pos, neg = pair_nets(d.pair)
    flat = [
        [s for s in b.segs if s.net == n and s.layer == "Top" and abs(s.y1 - s.y2) < 1e-6] for n in (pos, neg)
    ]
    gap = b.rules.pitch_of(pos)
    caps = [
        p
        for c in b.comps.values()
        if c.is_two_pin and c.ref.startswith("C") and {p.net for p in c.pads} == set(b.planes)
        for p in c.pads
    ]
    options = set()
    for a in flat[0]:
        for z in flat[1]:
            if not gap <= z.y1 - a.y1 <= gap + 1:
                continue
            lo = max(min(s.x1, s.x2) for s in (a, z))
            hi = min(max(s.x1, s.x2) for s in (a, z))
            grid = d.pair["width_mil"]
            y = round((a.y1 + z.y1) / 2)
            # Allow a barrel and its escape on either side of the coupled rails.
            for x in range(math.floor((hi - 3 * gap) / grid), math.ceil((lo + 3 * gap) / grid) - 1, -1):
                at = round(x * grid, 5)
                for offset in (29, 26, 23):
                    if any(
                        min((math.dist((at, sy), xy(p)) for p in caps), default=math.inf) > 148
                        for sy in (y - offset, y + offset)
                    ):
                        continue
                    options.add((at, y, offset))
    pad = xy(pin(b, d.clamp, pos))
    yield from sorted(options, key=lambda t: (math.dist(t[:2], pad), -t[2]))


def _crossing(b, d):
    """Find adjacent free exits below the existing through-pair in staggered connector columns."""
    pos, neg = pair_nets(d.pair)
    left, right = _pins(b, d.socket, d.pair)
    require(right.x > left.x and left.y > right.y, "Expected a descending staggered row")
    candidates = []
    for row in transit.discover(b):
        if row.layer != "Bottom" or d.socket not in row.connectors:
            continue
        a, z = _pins(b, d.socket, row.pair)
        if a.y >= left.y or abs(a.x - left.x) > 0.1 or abs(z.x - right.x) > 0.1:
            continue
        candidates.append((a.y, a, z))
    require(candidates, "No bottom transit crossing below the port")
    _, a, z = max(candidates, key=lambda r: r[0])

    def gap(p):
        below = [q.y for q in b.comps[p.comp].pads if q.through and abs(q.x - p.x) < 0.1 and q.y < p.y]
        require(below, "No next plated row")
        return (p.y + max(below)) / 2

    return left, right, round(gap(a)), round(gap(z), 1), round(2 * gap(right) - right.y)


def _underpass(b, d, low, high, *, avoid_plated=False):
    """Follow adjacent bottom rails until the two outer leads diverge around the plated row."""
    left, right, inner, outer, fall = _crossing(b, d)
    pos, neg = pair_nets(d.pair)
    w = d.pair["width_mil"]
    pitch = math.ceil(b.rules.pitch_of(pos))
    x, cy = low
    side = x - pitch
    last = round(left.x - b.source["spec"]["clearance"])
    split = inner + last - side
    turn = split + math.ceil(pitch * (math.sqrt(2) - 1))
    offset = 2 * pitch
    outside = right.x + math.ceil(right.w / 2 + b.rules.clearance_of(neg) + w / 2 + pitch / 2)
    corner = math.ceil(right.w / 2 + 1)
    join = round((left.x + right.x) / 2 - pitch * 0.5 - w * 2)
    neg_path = [
        high,
        (x - offset, high[1] - offset),
        (x - offset, cy - offset - 8),
        (side, cy - offset - 8 - pitch),
        (side, split),
        (last, inner),
        (join, inner),
        (join + inner - outer, outer),
        (outside - corner, outer),
        (outside, outer + corner),
        (outside, right.y - (outside - right.x)),
        xy(right),
    ]
    approach = round(left.x - math.ceil(left.w / 2 + b.rules.clearance_of(pos) + w * 2.5))
    bevel = pitch + w
    elbow = x + turn - fall
    if avoid_plated:
        # Drop both tracks below a through-hole column before turning towards the socket.
        edge = min(
            (
                p.x - p.w / 2
                for c in b.comps.values()
                for p in c.pads
                if p.through and x < p.x < left.x - 0.1 and fall <= p.y <= cy
            ),
            default=None,
        )
        if edge is not None:
            elbow = math.floor((edge - 4 * pitch) / w) * w
            turn = fall + elbow - x
            start = turn - math.ceil(pitch * (math.sqrt(2) - 1))
            rail = fall - pitch
            stop = last + inner - rail
            require(elbow > x and side + start - rail < stop < last, "No room below plated column")
            neg_path[4:5] = [(side, start), (side + start - rail, rail), (stop, rail)]
    require(
        high[0] == x
        and high[1] > cy
        and cy - offset - 8 - pitch > turn > fall
        and elbow < approach - bevel
        and fall + bevel < left.y - (left.x - approach)
        and last < join
        and join + inner - outer < outside - corner
        and outer + corner < right.y - (outside - right.x),
        "Insufficient height for coupled port escape",
    )
    pos_path = [
        low,
        (x, turn),
        (elbow, fall),
        (approach - bevel, fall),
        (approach, fall + bevel),
        (approach, left.y - (left.x - approach)),
        xy(left),
    ]
    return replace(
        b, segs=b.segs + cm._lines(neg, "Bottom", w, neg_path) + cm._lines(pos, "Bottom", w, pos_path)
    )
