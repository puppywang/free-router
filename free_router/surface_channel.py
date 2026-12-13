"""Join two surface escapes to a closely paired run on the other outer layer."""
from __future__ import annotations

from collections import defaultdict
from itertools import product
import math

from .copper import pad_copper_distance
from .paired_channel import Channel, Frame
from .refine import pair_nets


def surface_frame(board, dp):
    legs = [board.nets()[net] for net in pair_nets(dp)]
    if any(len(leg) != 2 or any(p.through for p in leg) for leg in legs):
        raise ValueError("Need two surface terminals on each leg")
    common = set.intersection(*({p.comp for p in leg} for leg in legs))
    if len(common) != 1:
        raise ValueError("Expected a common launch component and two separate terminations")
    ref, = common
    legs = [sorted(leg, key=lambda p: p.comp != ref) for leg in legs]
    shared = [layer for layer in ("Top", "Bottom") if all(p.on(layer) for leg in legs for p in leg)]
    if len(shared) != 1:
        raise ValueError("Need four same-side terminals")
    layer = shared[0]
    a, b = (leg[1] for leg in legs)
    if min(abs(a.x-b.x), abs(a.y-b.y)) > .2:
        raise ValueError("Termination pads are not aligned")
    origin = (a.x+b.x)/2, (a.y+b.y)/2
    def axis(x, y):
        return (x, y) if sum((p.x-origin[0])*x+(p.y-origin[1])*y for p, _ in legs) >= 0 else (-x, -y)
    side = axis(1, 0) if abs(a.x-b.x) > abs(a.y-b.y) else axis(0, 1)
    forward = tuple(-d for d in axis(-side[1], side[0]))
    legs.sort(key=lambda leg: leg[1].x*side[0]+leg[1].y*side[1])
    basis = Frame(origin, side, forward, layer, "Bottom" if layer == "Top" else "Top", (), (), ())
    return Frame(origin, side, forward, layer, basis.crossing, tuple(p.net for p, _ in legs),
                 tuple(basis.local(p.x, p.y) for p, _ in legs), tuple(basis.local(q.x, q.y) for _, q in legs))


def launch_prefix(board, basis, net, pitch):
    """Walk from the source pad to a long transverse run; release its distal end."""
    edges = defaultdict(list)
    for s in board.segs:
        if s.net == net and s.layer == basis.layer:
            a, b = basis.local(s.x1, s.y1), basis.local(s.x2, s.y2)
            edges[a].append(b)
            edges[b].append(a)
    start = basis.start[basis.nets.index(net)]
    src = min(board.nets()[net], key=lambda p: math.dist(basis.local(p.x, p.y), start))
    tips = [v for v, nb in edges.items() if len(nb) == 1 and
            pad_copper_distance(src, basis.layer, *basis.world(*v)) == 0]
    if len(tips) != 1:
        raise ValueError("No unique source escape")
    path = [tips[0]]
    while True:
        rest = [p for p in edges[path[-1]] if p not in path]
        if len(rest) != 1:
            raise ValueError("Missing transverse launch run")
        b, = rest
        a = path[-1]
        if a[0]-b[0] >= 4*pitch and abs(a[1]-b[1]) < .01:
            return path, b
        path.append(b)


class SurfaceChannel(Channel):
    find_frame = staticmethod(surface_frame)

    def proposals(self):
        f, pitch = self.frame, self.pitch
        (left, stop), (right, _) = [launch_prefix(self.board, f, net, pitch) for net in f.nets]
        level = right[-1][1]
        if not pitch*.98 <= left[-1][1]-level <= 2*pitch:
            raise ValueError("Launch order incompatible with paired fanout")
        gap = self.clear + (self.d+self.width)/2
        pitch_via = max(gap+.5, (self.d+self.clear+.5)/math.sqrt(2), self.index.fanout_distance(self.d, self.width))
        if left[-1][0] < pitch_via or right[-1][0] < pitch_via:
            raise ValueError("Launch run too short")
        pad_y = max(max(p.w, p.h) for net in f.nets for p in self.board.nets()[net])
        # Both vias stay outside component pads; the fanouts converge on two
        # central rails, then diverge to the in-line devices without a crossover.
        for shift, via_step, aligned in product((0., -.5, .5, -1., 1., -1.5, 1.5),
                                                 (pitch_via, pitch_via+3, pitch_via+6),
                                                 (0., -pitch/2, pitch/2)):
            if self.states >= self.limit:
                return
            centre = aligned
            x1, x2 = centre-via_step/2, centre+via_step/2
            y1 = level + pitch_via
            launch = max(stop[0], x2+2*pitch)
            if launch > left[-1][0] or y1 <= left[-1][1]:
                continue
            starts = [(x1, y1), (x2, level)]
            rows = [left + [(launch, left[-1][1]), (launch-(y1-left[-1][1]), y1), starts[0]],
                    right + [starts[1]]]
            heads = self.route(f.layer, rows, starts)
            hits = self.check(heads, True)
            if hits is None:
                continue
            self.stats["heads"] += 1
            rail = shift*pitch
            for clearance, spacing in product((3., 7., 12., 20., 29.), (self.d+self.clear+2, 3*pitch, 4*pitch)):
                if self.states >= self.limit:
                    return
                height = -(pad_y/2 + self.d/2 + clearance)
                cols = (rail-pitch/2, rail+pitch/2)
                finish = [(rail-spacing/2, height), (rail+spacing/2, height)]
                rows, paths = [], []
                for i, ((x, y), (u, v), (tx, ty)) in enumerate(zip(starts, finish, f.end)):
                    c = cols[i]
                    if v+abs(u-tx) > ty or abs(x-c) > 4*pitch:
                        break
                    rows.append([(u, v), (tx, v+abs(u-tx)), (tx, ty)])
                    incoming = y1 + 1.6*pitch + i*self.turn
                    outgoing = v - 4*pitch - i*self.turn
                    if incoming+abs(x-c)+pitch >= outgoing or outgoing+abs(c-u)+pitch >= v:
                        break
                    paths.append([(x, y), (x, incoming), (c, incoming+abs(x-c)), (c, outgoing),
                                  (u, outgoing+abs(c-u)), (u, v)])
                if len(paths) < 2:
                    continue
                trunk = self.route(f.crossing, paths)
                ends = self.route(f.layer, rows, finish)
                blockers = self.check(trunk+ends)
                if blockers is not None:
                    self.stats["trunks"] += 1
                    yield heads+trunk+ends, hits
