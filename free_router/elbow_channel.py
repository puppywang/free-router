"""Turn a differential pair through two staggered vias into a paired surface channel."""

from __future__ import annotations

import math
from itertools import product

from .paired_channel import Channel
from .surface_channel import surface_frame


def _offsets(radius):
    yield 0
    for k in range(1, radius + 1):
        yield -k
        yield k


def elbow_frame(board, dp):
    f = surface_frame(board, dp)
    (x, y), (u, v) = f.start
    p = dp["width_mil"] + max(dp["gap_mil"], *(board.rules.clearance_of(n) for n in f.nets)) + 0.1
    if min(x - u, y - v) <= 0 or abs(x - u - y + v) > 0.25 or u < 5 * p or y > -12 * p:
        raise ValueError("Not a diagonal launch facing a transverse termination")
    return f


class ElbowChannel(Channel):
    """A via at each corner lets the outgoing pair reverse its lateral order."""

    find_frame = staticmethod(elbow_frame)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Where a straight trace passes the other via its centre line needs
        # full clearance to that annulus. Both distances are in editor mil.
        gap = max(self.clear, self.index.gaps.get(("Via", "Track"), 0))
        self.span = max(self.d + max(self.clear, self.index.gaps.get(("Via", "Via"), 0)) + 0.5, self.pitch)
        self.stagger = max(
            self.span / math.sqrt(2), (self.d + self.width) / 2 + gap + 0.5, self.index.fanout_distance(self.d, self.width)
        )

    def heads(self):
        f, p, a = self.frame, self.pitch, self.stagger
        (x, y), (u, v) = f.start
        # Keep a paired via fanout's worth of room at the pin row. Starting
        # at the first feasible elbow can seal off the adjacent pair.
        for k in sorted(range(12, 42), key=lambda k: abs(p * k / 8 - (p + a))):
            level = v + p * k / 8
            h = level + p
            left = x - (h - y)
            right = u - (level - v)
            if left < 5 * p or right < 5 * p:
                break
            # First test the two sloping pin escapes and the parallel section.
            neck = min(left, right) - 2 * p
            local = self.route(
                f.layer, [[(x, y), (left, h), (neck, h)], [(u, v), (right, level), (neck, level)]]
            )
            if self.states >= self.limit:
                return
            if self.check(local) is None:
                continue
            self.stats["escapes"] += 1
            for shift in _offsets(9):
                centre = shift * p / 2
                turn = centre + 4 * p
                if turn >= neck or self.states >= self.limit:
                    continue
                first = (centre - a / 2, level + a)
                second = (centre + a / 2, level)
                rows = [
                    [(x, y), (left, h), (turn, h), (turn - (a - p), level + a), first],
                    [(u, v), (right, level), second],
                ]
                route = self.route(f.layer, rows, [first, second])
                if self.check(route) is None:
                    continue
                self.stats["heads"] += 1
                yield route, (first, second)

    def tails(self):
        f, p = self.frame, self.pitch
        reach = (
            max(
                max(pad.w, pad.h)
                for n in f.nets
                for pad in self.board.nets()[n]
                if abs(f.local(pad.x, pad.y)[1]) < p
            )
            / 2
        )
        for shift in _offsets(9):
            rail = shift * p / 2
            for dist, width in product((0.25, 0.5, 0.75, 1, 1.5, 2, 3, 4), (self.span + 1.5, self.span, 3 * p)):
                if self.states >= self.limit:
                    return
                level = -reach - self.d / 2 - p * dist
                sites = [(rail - width / 2, level), (rail + width / 2, level)]
                rows = []
                for (x, y), (u, v) in zip(sites, f.end):
                    if y + abs(u - x) > v:
                        break
                    rows.append([(x, y), (u, y + abs(u - x)), (u, v)])
                if len(rows) != 2:
                    continue
                route = self.route(f.layer, rows, sites)
                if self.check(route) is None:
                    continue
                self.stats["tails"] += 1
                yield route, sites, rail

    def proposals(self):
        f, p = self.frame, self.pitch
        tails = list(self.tails())
        if not tails:
            return
        for head, start in self.heads():
            for tail, end, rail in tails:
                for shift in _offsets(4):
                    if self.states >= self.limit:
                        return
                    center = rail + p * shift / 2
                    incoming = start[0][1] + 2 * p
                    outgoing = end[0][1] - 4 * p
                    rows = []
                    for i, ((x, y), (u, v)) in enumerate(zip(start, end)):
                        col = center + (i - 0.5) * p
                        h = incoming + i * self.turn
                        level = outgoing - i * self.turn
                        if h + abs(col - x) + p >= level or level + abs(u - col) + p >= v:
                            break
                        rows.append(
                            [
                                (x, y),
                                (x, h),
                                (col, h + abs(col - x)),
                                (col, level),
                                (u, level + abs(u - col)),
                                (u, v),
                            ]
                        )
                    if len(rows) != 2:
                        continue
                    trunk = self.route(f.crossing, rows)
                    if self.check(trunk) is not None:
                        self.stats["trunks"] += 1
                        yield head + trunk + tail, set()
