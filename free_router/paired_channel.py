"""Coupled octilinear search across a band of transverse tracks.

Both legs share a topology and turn order. Crossing the obstacle on the opposite
outer layer requires two paired via sites. This handles oblique launches facing
a through connector whose pin order requires approaching from the far side.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from itertools import product
import math

from .model import Seg, Via, is_gnd
from .refine import pair_nets
from .spacing import SpacingIndex, separation, trace
from .via_relief import hole, inside, slide_options, tail


@dataclass(frozen=True)
class Frame:
    origin: tuple
    side: tuple
    forward: tuple
    layer: str
    crossing: str
    nets: tuple
    start: tuple
    end: tuple

    def world(self, x, y):
        return tuple(round(o + x*a + y*b, 6) for o, a, b in zip(self.origin, self.side, self.forward))

    def local(self, x, y):
        dx, dy = x - self.origin[0], y - self.origin[1]
        return tuple(round(dx*a + dy*b, 6) for a, b in (self.side, self.forward))


def frame(board, dp):
    """Find a connector row and choose axes by geometry, including mirror images."""
    pairs = []
    for net in pair_nets(dp):
        pads = board.nets().get(net, [])
        if len(pads) != 2 or sum(p.through for p in pads) != 1:
            raise ValueError("Need one surface pad and one plated connector pin per leg")
        pairs.append(sorted(pads, key=lambda p: p.through))
    if any(pairs[0][i].comp != pairs[1][i].comp for i in (0, 1)):
        raise ValueError("Need shared endpoint components")
    layers = [l for l in ("Top", "Bottom") if all(a.on(l) for a, _ in pairs)]
    if len(layers) != 1:
        raise ValueError("Incompatible launch layers")
    a, b = pairs[0][1], pairs[1][1]
    width = math.hypot(a.x-b.x, a.y-b.y)
    if not width or min(abs(a.x-b.x), abs(a.y-b.y)) > .15:
        raise ValueError("Need an axis-aligned connector row")
    side = (round((a.x-b.x)/width), round((a.y-b.y)/width))
    forward = -side[1], side[0]
    origin = ((a.x+b.x)/2, (a.y+b.y)/2)
    def direction(axis):
        return sum((p.x-origin[0])*axis[0] + (p.y-origin[1])*axis[1] for p, _ in pairs)
    if direction(forward) > 0:
        forward = tuple(-x for x in forward)
    if direction(side) < 0:
        side = tuple(-x for x in side)
        pairs.reverse()
    layer = layers[0]
    ref = Frame(origin, side, forward, layer, "Bottom" if layer == "Top" else "Top",
                tuple(p.net for p, _ in pairs), (), ())
    src, dst = [tuple(ref.local(p[i].x, p[i].y) for p in pairs) for i in (0, 1)]
    if src[0][1] >= src[1][1] or src[0][0] >= src[1][0]:
        raise ValueError("Launch orientation needs a different pair topology")
    return replace(ref, start=src, end=dst)


@dataclass
class Route:
    segs: list
    vias: list

    def __add__(self, other):
        return Route(self.segs + other.segs, self.vias + other.vias)


class Channel:
    find_frame = staticmethod(frame)

    def __init__(self, board, dp, limit=40000, via=None, locked=()):
        self.frame = self.find_frame(board, dp)
        self.dp, self.board = dp, board
        self.width = dp.get("width_mil", board.rules.width_of(dp["p"]))
        self.clear = max(dp.get("gap_mil", 0), *(board.rules.clearance_of(n) for n in self.frame.nets))
        self.pitch = self.width + self.clear + .1
        self.turn = self.pitch * (math.sqrt(2)-1)
        sizes = {(v.d, v.drill) for v in board.vias if v.net in self.frame.nets}
        if not sizes:
            sizes = {(v.d, v.drill) for v in board.vias}
        if not via and len(sizes) != 1:
            raise ValueError("Need a unique through-via size")
        self.d, self.drill = via or next(iter(sizes))
        self.limit, self.states = limit, 0
        self.stats, self.obstacles = Counter(), Counter()
        self.rest = replace(board, segs=[s for s in board.segs if s.net not in self.frame.nets],
                            vias=[v for v in board.vias if v.net not in self.frame.nets])
        self.index = SpacingIndex(self.rest)
        self.soft = {}
        partners = {d[k] for d in board.diff_pairs for k in ("p", "n")}
        for i, v in enumerate(self.rest.vias):
            if v.net in locked:
                continue
            arms = tail(self.rest, v)
            if (is_gnd(v.net) and not arms) or (v.net in partners and slide_options(self.rest, i, 40)):
                self.soft[hole(v).net, ((v.x, v.y),)] = i
                for j, s in arms:
                    self.soft[s.net, trace(self.rest.segs[j]).points] = i

    def check(self, route, allow_moves=False):
        if self.states >= self.limit:
            return None
        self.states += 1
        moves = set()
        for c in [trace(s) for s in route.segs] + [hole(v) for v in route.vias]:
            if not inside(self.rest, c):
                self.stats["edge"] += 1
                return None
            for item in self.index.blockers(c):
                self.obstacles[item.owner] += 1
                vi = self.soft.get((item.net, item.points))
                if vi is None or not allow_moves:
                    return None
                moves.add(vi)
        return moves

    def route(self, layer, rows, vias=()):
        f = self.frame
        segments = []
        for net, points in zip(f.nets, rows):
            coords = [f.world(*pt) for pt in points]
            segments += [Seg(net, layer, *a, *b, self.width)
                         for a, b in zip(coords, coords[1:]) if a != b]
        return Route(segments, [Via(net, *f.world(*pt), self.d, self.drill)
                               for net, pt in zip(f.nets, vias)])

    def bands(self):
        """The far edge of each transverse bus is an opportunity to return."""
        f, pitch = self.frame, self.pitch
        levels, nearby = [], []
        for s in self.rest.segs:
            if s.layer != f.layer:
                continue
            x, y = f.local(s.x1, s.y1)
            u, v = f.local(s.x2, s.y2)
            if (min(x, u) <= 3*pitch and max(x, u) >= -3*pitch and abs(x-u) > 6*pitch and abs(y-v) <= .15
                    and max(p[1] for p in f.start)+8*pitch < y < -6*pitch):
                # A miter may start just before the connector axis. In the
                # absence of a full crossing use the nearby transverse run
                # as a seed only. Both legs still need exact collision checks.
                (levels if min(x,u) <= 0 <= max(x,u) else nearby).append(max(y, v))
        out = []
        for y in sorted(levels or nearby, reverse=True):
            if not out or out[-1]-y > 4*pitch:
                out.append(y)
        return out

    def launches(self):
        f, pitch = self.frame, self.pitch
        # Sweep a ray from both pins. The west ends are refined after the trunk is known.
        h0 = max(y for _, y in f.start)
        choices = []
        for step in range(math.ceil(pitch), math.ceil(8*pitch)):
            h = h0 + step
            rows = []
            for i, (x, y) in enumerate(f.start):
                level = h + i*pitch
                rows.append([(x, y), (x - (level-y), level), (0., level)])
            route = self.route(f.layer, rows)
            blockers = self.check(route, True)
            if blockers is not None:
                choices.append((len(blockers), -h, rows))
        # Choose the outermost legal escape within each low-cost group.
        for _, _, rows in sorted(choices):
            yield rows

    def exits(self, band):
        """Find return vias with sufficient separation in both axes for the opposing leg."""
        f, d, pitch = self.frame, self.d, self.pitch
        nominal = (d+self.width)/2 + self.clear + .25
        dx = max(nominal, self.index.fanout_distance(d, self.width))
        # Spread the two transitions about the centre of the original
        # corridor. Anchoring one via pushes the whole bus into a neighbour.
        centreline = max(nominal, d/2 + self.index.plane_guard + .001)
        shift = (dx - centreline)/2 if self.index.full_width else 0.0
        rise = max(dx, math.sqrt(max(0., (d+self.clear+.45)**2-dx**2)) + .4)
        # An antipad constraint can leave a lateral slot narrower than the
        # usual one-third-diameter stride. Resolve it before attempting wraps.
        divisions = max(12, math.ceil(d)) if self.index.reference_gap else 3
        offsets = [0] + [k*sign*d/divisions for k in range(1, 8*divisions) for sign in (-1, 1)]
        heights = [band + d*t/10 for t in (28, 24, 32, 20, 36, 16, 40, 12, 44, 52)]
        if self.index.reference_gap:
            # When an adjacent bus is itself being rerouted, its old transverse
            # track no longer bounds the corridor. Project the nearest via walls
            # back by one via clearance and the stagger between the two legs.
            edges = set()
            for v in self.rest.vias:
                x, y = f.local(v.x, v.y)
                h = y - (v.d + d)/2 - self.clear - rise - .5
                if abs(x) <= 3*pitch and band < h < -4*pitch:
                    edges.add(h)
            heights.extend(sorted(edges, reverse=True)[:8])
        for x, y in product(offsets, heights):
            if self.states >= self.limit:
                return
            locs = [(x+shift-dx, y-shift+rise), (x+shift, y-shift)]
            if locs[0][1] > -4*pitch:
                continue
            entry = self.route(f.layer, [[], []], locs)
            if self.check(entry) is not None:
                self.stats["exit_sites"] += 1
                yield locs

    def wraps(self, locs):
        """Wrap the outer connector side with concentric 45-degree turns."""
        f, pitch = self.frame, self.pitch
        (x, y), (u, v) = locs
        for over in range(3, 12):
            cap = pitch*over
            for side in range(7, 23):
                edge = f.end[0][0] + side*pitch
                if self.states >= self.limit:
                    return
                for radius in (5*pitch, 3*pitch, 7*pitch):
                    rows = []
                    for i, (tx, ty) in enumerate(f.end):
                        a, b = locs[i]
                        h, w, top = y - i*pitch, edge+i*pitch, cap+i*pitch
                        cut = radius + i*(2-math.sqrt(2))*pitch
                        if min(w-cut-(tx+top-ty), w-cut-a-abs(h-b), top-h-2*cut) < pitch:
                            break
                        rows.append([(a, b), (a+abs(h-b), h), (w-cut, h), (w, h+cut),
                                     (w, top-cut), (w-cut, top), (tx+top-ty, top), (tx, ty)])
                    if len(rows) != 2:
                        continue
                    route = self.route(f.layer, rows, locs)
                    if self.check(route) is not None:
                        self.stats["wraps"] += 1
                        yield route

    def trunks(self, start, locs):
        """Connect the via pairs through two parallel vertical runs and a diagonal offset."""
        f, d, pitch = self.frame, self.d, self.pitch
        h = start[0][-1][1]
        middle = h + (locs[1][1]-h)*.55
        for width, approach in product((.55, .33, .77, 1., 1.3), (1.2, 1., 1.4, 1.6, 2.)):
            if self.states >= self.limit:
                return
            rail = locs[0][0] + d*width
            y = locs[1][1] - d*approach
            tails = []
            for i, (ex, ey) in enumerate(locs):
                x, b = rail+i*pitch, y+i*self.turn
                if x < ex or b+x-ex >= ey:
                    break
                tails.append([(x, middle+4*pitch), (x, b), (ex, b+x-ex), (ex, ey)])
            if len(tails) != 2:
                continue
            ending = self.route(f.crossing, tails, locs)
            if self.check(ending) is None:
                continue
            if any(separation(trace(s), hole(v)) + 1e-7 < self.index.required(trace(s), hole(v), self.clear)
                   for s in ending.segs for v in ending.vias if s.net != v.net):
                continue
            self.stats["exit_tails"] += 1
            for shift in range(1, 24):
                if self.states >= self.limit:
                    return
                k = rail - shift*pitch/2
                # Test the long run once before combining both fanouts.
                trunk = [[(k+i*pitch, h+6*pitch), (k+i*pitch, middle)] for i in range(2)]
                if self.check(self.route(f.crossing, trunk)) is None:
                    continue
                self.stats["trunks"] += 1
                for launch_offset, spread in product((.5, 0., 1., -.5), (d+self.clear, d*1.25, d*1.6)):
                    rows, down, sites = [], [], []
                    for i in range(2):
                        sx = k + launch_offset*pitch + i*spread
                        sy = h + (.65*pitch if not i else max(
                            (d+self.width)/2 + self.clear + 1., self.index.fanout_distance(d, self.width)
                        ))
                        level = h+i*pitch
                        if sx+sy-level >= start[i][1][0]:
                            break
                        rows.append(start[i][:2] + [(sx+sy-level, level), (sx, sy)])
                        sites.append((sx, sy))
                        turn, col = h+3.2*pitch+i*self.turn, k+i*pitch
                        reach, r = middle-i*self.turn, rail+i*pitch
                        if reach + r-col > tails[i][1][1] - pitch:
                            break
                        down.append([(sx, sy), (sx, turn), (col, turn+abs(sx-col)), (col, reach),
                                     (r, reach+r-col)] + tails[i][1:])
                    if len(rows) != 2 or len(down) != 2:
                        continue
                    route = self.route(f.layer, rows, sites) + self.route(f.crossing, down)
                    moves = self.check(route, True)
                    if moves is not None and self.index.plane_guard and any(
                        separation(trace(s), hole(v)) + 1e-7 < self.index.required(trace(s), hole(v), self.clear)
                        for s in route.segs for v in route.vias if s.net != v.net
                    ):
                        continue
                    if moves is not None and len(moves) <= 3:
                        self.stats["launches"] += 1
                        yield route, moves

    def proposals(self):
        for start in self.launches():
            for band in self.bands():
                for locs in self.exits(band):
                    if self.states >= self.limit:
                        return
                    # A blocked tail is cheaper to reject than a full connector wrap.
                    options = self.trunks(start, locs)
                    first = next(options, None)
                    if first is None:
                        continue
                    for wrap in self.wraps(locs):
                        route, moves = first
                        yield route + wrap, moves
                        for route, moves in options:
                            yield route + wrap, moves
                        break
