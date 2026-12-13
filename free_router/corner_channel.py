"""Couple oblique surface launches by repacking two neighbouring control fanouts.

The local frame uses the receiving pad row for the X axis, with positive Y
towards the IC. Coordinates are obtained from the board, pitch and via size.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from itertools import product
import math

from .bundle_job import dogleg
from .model import Seg
from .pair_path import endpoint_changes
from .paired_channel import Channel, Route
from .refine import assess, pair_nets, quality, rank, splice
from .si import classify_nets, run_si
from .spacing import SpacingIndex, trace
from .surface_channel import surface_frame
from .via_relief import hole, tail


@dataclass
class Escape:
    pad: object
    via: object
    remove: set
    arms: list

    def reconnect(self, point):
        v = replace(self.via, x=point[0], y=point[1])
        lines = []
        for layer, start, width, from_pad in self.arms:
            path = dogleg(start, point) if from_pad or layer != self.arms[0][0] else dogleg(point, start)
            if any(math.dist(a, b) < width/4 for a, b in zip(path, path[1:])):
                return None
            lines.extend(Seg(v.net, layer, *a, *b, width) for a, b in zip(path, path[1:]))
        return Route(lines, [v])


def _escape(board, pad, layer):
    """Release only a short prefix and one arm on each remaining side of its via."""
    here = (pad.x, pad.y)
    removed = set()
    for _ in range(4):
        options = []
        for i, s in enumerate(board.segs):
            if s.net != pad.net or i in removed or s.layer != layer:
                continue
            a, b = (s.x1, s.y1), (s.x2, s.y2)
            if here in (a, b):
                options.append((i, b if here == a else a))
        if len(options) != 1:
            raise ValueError("Ambiguous neighbouring launch")
        i, here = options[0]
        removed.add(i)
        sites = [v for v in board.vias if v.net == pad.net and (v.x, v.y) == here]
        if len(sites) == 1:
            break
    else:
        raise ValueError("Neighbouring control has no short via escape")
    via, = sites
    if math.dist(here, (pad.x, pad.y)) > 80:
        raise ValueError("Control transition outside fanout")
    width = board.segs[i].w
    if any(board.segs[j].w != width for j in removed):
        raise ValueError("Stepped control escape")
    arms = [(layer, (pad.x, pad.y), width, True)]
    for j, s in tail(board, via):
        if j in removed:
            continue
        arms.append((s.layer, (s.x2, s.y2), s.w, False))
        removed.add(j)
    if len(arms) not in (2, 3) or len({r[0] for r in arms}) != 2:
        raise ValueError("Unsupported control junction")
    return Escape(pad, via, removed, arms)


def _frame(board, dp):
    basis = surface_frame(board, dp)
    return replace(basis, forward=tuple(-x for x in basis.forward),
                   start=tuple((x, -y) for x, y in basis.start),
                   end=tuple((x, -y) for x, y in basis.end))


class CornerChannel(Channel):
    find_frame = staticmethod(_frame)

    def bind(self, classes, locked):
        f = self.frame
        (x, y), (u, v) = f.start
        dx, dy = u-x, v-y
        if min(dx, dy) <= 0 or abs(dx-dy) > .25:
            raise ValueError("Need adjacent oblique launches")
        source = next(p.comp for p in self.board.nets()[f.nets[0]] if f.local(p.x, p.y) == (x, y))
        controls = []
        for step in (1, 2):
            site = f.world(x-dx*step, y-dy*step)
            hits = [p for p in self.board.comps[source].pads if math.dist(site, (p.x, p.y)) < .35]
            if len(hits) != 1:
                raise ValueError("No two neighbouring control launches")
            pad, = hits
            if (pad.net in locked or pad.through or not pad.on(f.layer)
                    or classes.get(pad.net, {}).get("class") != "normal"
                    or len(self.board.nets()[pad.net]) not in (2, 3)):
                raise ValueError("Protected control launch")
            controls.append(_escape(self.rest, pad, f.layer))
        if controls[0].pad.net == controls[1].pad.net:
            raise ValueError("Shared neighbouring net")
        self.controls = controls
        self.fixed = replace(self.rest,
                             vias=[v for v in self.rest.vias if all(v != c.via for c in controls)],
                             segs=[s for i, s in enumerate(self.rest.segs) if all(i not in c.remove for c in controls)])
        self.index = SpacingIndex(self.fixed)
        self.soft = {}

    def legal(self, route):
        if self.check(route) is None:
            return False
        # A short-lived index checks internal P/N clearance and controls before extending the path.
        local = SpacingIndex(replace(self.fixed, segs=[], vias=[], comps={}))
        for shape in [hole(v) for v in route.vias]+[trace(s) for s in route.segs]:
            if local.blocker(shape):
                return False
            local.add(shape)
        return True

    def heads(self):
        f, pitch, d = self.frame, self.pitch, self.d
        x, y = f.start[0]
        diameter = max(c.via.d for c in self.controls)
        gap = max(self.index.gaps.get(("Via", "Track"), 0.), self.index.gaps.get(("Via", "Via"), 0.),
                  *(self.board.rules.clearance_of(c.pad.net) for c in self.controls))
        space = diameter+gap
        for shift, spread, step in product((0, 2, 1, 3, -2, 4, -4, 5, 6), (0., 1., 2., 3., 4., 5., 6., -1.),
                                           (0., .25, -.5, -1., -2.)):
            if self.states >= self.limit:
                return
            first = x+spread, y-round(4*pitch)+shift
            second = first[0]-.75*space+step, first[1]-math.ceil(.75*space)
            controls = Route([], [])
            for ctrl, pos in zip(self.controls, (first, second)):
                end = f.world(*pos)
                if math.dist(end, (ctrl.via.x, ctrl.via.y)) > 40:
                    break
                change = ctrl.reconnect(end)
                if change is None:
                    break
                controls += change
            if len(controls.vias) != 2 or not self.legal(controls):
                continue
            self.stats["control_sites"] += 1
            for offset, extra, depth in product((0., -1., 1., -2., 2.), (1., 2., 0., 3.), (0., -2., -4., -6., 2.)):
                if self.states >= self.limit:
                    return
                a = x+round(d/8)+offset, first[1]-round(3*pitch)+1+depth
                b = a[0]+d, a[1]-d-extra
                for width in (round(3.2*pitch), round(3*pitch), round(2.5*pitch)):
                    rows = []
                    escape = max(d, first[0]-x+diameter/2+self.width/2+gap+.4)
                    for start, end, run in zip(f.start, (a, b), (escape, width)):
                        sx, sy = start
                        tx, ty = end
                        col = sx+run
                        if col <= tx or sy-run-ty-col+tx < pitch:
                            break
                        rows.append([start, (col, sy-run), (col, ty+col-tx), end])
                    if len(rows) != 2:
                        continue
                    head = self.route(f.layer, rows, (a, b))
                    if self.legal(controls+head):
                        self.stats["launches"] += 1
                        yield controls, head, (a, b)

    def finishes(self):
        f, d, pitch = self.frame, self.d, self.pitch
        old = [f.local(v.x, v.y) for v in self.board.vias if v.net in f.nets]
        if not old:
            return
        x, y = min(old, key=lambda p: math.hypot(*p))
        # Sweep both diagonals from the nearest existing exit. Use the actual pad spacing.
        clearance = math.sqrt(2)*((d+self.width)/2+self.clear+.25)
        for shift, bias in product(range(0, math.ceil(3*pitch)), (0., 1., -1., 2., -2.)):
            if self.states >= self.limit:
                return
            left = (x-shift, y+shift+bias)
            right = left[0]+d+2, left[1]-d+2
            (tx, ty), (ux, uy) = f.end
            corner = ty+3.75*pitch
            turn = left[0]-left[1]+clearance+right[1]
            if (left[1] < corner+pitch or turn > right[0]-self.width
                    or turn-right[1]+uy < ux+self.width):
                continue
            rows = [[left, (left[0]-left[1]+corner, corner), (tx+d+corner-ty, corner),
                     (tx+d, ty), (tx, ty)],
                    [right, (turn, right[1]), (turn-right[1]+uy, uy), (ux, uy)]]
            finish = self.route(f.layer, rows, (left, right))
            if self.legal(finish):
                self.stats["exit_sites"] += 1
                yield finish, (left, right)

    def paths(self):
        pitch = self.pitch
        exits = list(self.finishes())
        if not exits:
            return
        for controls, head, starts in self.heads():
            a = starts[0]
            for side, rise, depth, reach in product((1.5, 1., 2., .5, 2.5), (3.5, 3., 4., 2.5),
                                                     (8.75, 9., 9.5, 10., 8.), (3., 2., 4., 5.)):
                if self.states >= self.limit:
                    return
                rows = []
                for i, (x, y) in enumerate(starts):
                    col = a[0]-round(pitch*side)+i*pitch
                    h = a[1]-round(rise*pitch)+(x-a[0])-i*math.sqrt(2)*pitch
                    k = a[1]-round(depth*pitch)-i*self.turn
                    t = a[1]-round(depth*pitch)-round(reach*pitch)-i*pitch
                    if min(y-h, x-col, h-x+col-k, k-t) < self.width:
                        break
                    rows.append([(x, y), (x, h), (col, h-x+col), (col, k), (col-k+t, t)])
                if len(rows) != 2:
                    continue
                first = self.route(self.frame.crossing, rows)
                if not self.legal(first+controls):
                    continue
                self.stats["trunks"] += 1
                for finish, ends in exits:
                    if self.states >= self.limit:
                        return
                    legs = []
                    for row, end in zip(rows, ends):
                        x, y = row[-1]
                        col = end[0]+y-end[1]
                        if col > x-pitch or y < end[1]+pitch:
                            break
                        legs.append(row+[(col, y), end])
                    if len(legs) != 2:
                        continue
                    route = head+self.route(self.frame.crossing, legs)+finish
                    if self.legal(route+controls):
                        yield controls, route

def solve_corner(board, dp, z, series=(), *, locked=(), growth=.05, budget=40000, proposals=16):
    """Evaluate a four-net transaction against all original control-terminal paths."""
    from .joint import balance
    if set(pair_nets(dp)).intersection(locked):
        raise ValueError("Locked target")
    old = quality(board, dp, z)
    si = run_si(board)
    channel = CornerChannel(board, dp, budget, locked=locked)
    channel.bind(classify_nets(board, si["config"]), locked)
    info = dict(strategy="CornerChannel", accepted=False, before=old, attempts=0, rejected={})
    winner = None
    for controls, route in channel.paths():
        info["attempts"] += 1
        layout = replace(channel.fixed, segs=channel.fixed.segs+controls.segs, vias=channel.fixed.vias+controls.vias)
        seed = replace(layout, segs=layout.segs+route.segs, vias=layout.vias+route.vias)
        try:
            seed, _ = splice(layout, seed, dp)
            neighbours = endpoint_changes(board, seed, {v.net for v in controls.vias}, z)
            if any(not row["same_transitions"] or row["delta_mm"] > min(1., growth*row["before_mm"])+1e-8
                   for row in neighbours):
                raise ValueError("Control path length or transition regression")
            for tuned, tune in balance(seed, dp, z):
                q = quality(tuned, dp, z)
                if winner is not None and rank(q) >= rank(info["after"]):
                    continue
                accepted, detail = assess(layout, tuned, dp, z, old, si, growth, series)
                if accepted is None:
                    for key in detail["rejected"]:
                        info["rejected"][key] = info["rejected"].get(key, 0)+1
                    continue
                winner = accepted
                moves = [dict(net=v.net, reason="control", before=[c.via.x, c.via.y], after=[v.x, v.y])
                         for c, v in zip(channel.controls, controls.vias)]
                info.update(accepted=True, moves=moves, neighbour_paths=neighbours, tune=tune,
                            after=detail["after"], channels=detail.get("channels", []))
                if q["uncoupled_mid_mm"] == 0 and q["layer_mismatch_mm"] <= 1.:
                    break
        except ValueError as exc:
            info["rejected"][str(exc)] = info["rejected"].get(str(exc), 0)+1
        if info["attempts"] >= proposals or (winner is not None and info["after"]["uncoupled_mid_mm"] == 0):
            break
    info.update(states=channel.states, statistics=channel.stats, obstacles=channel.obstacles.most_common(15))
    return winner, info
