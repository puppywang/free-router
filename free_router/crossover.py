"""Route into the near side of a plated row by exchanging rails across a layer change."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import islice

from .coupled_maze import (
    DIRS,
    N,
    PairMaze,
    State,
    T,
    _add,
    _dot,
    _lines,
    _round,
    allowed_layers,
    far_side_entry,
    terminals,
)
from .model import Via
from .paired_channel import Route
from .refine import pair_nets, quality
from .si import SI_DEFAULTS, _uncoupled


def supported(board, dp):
    if not {"Top", "Bottom"} <= set(allowed_layers(board, dp)):
        return False
    start, _ = terminals(board, dp)
    return sum(all(p.on(l) for p in start) for l in ("Top", "Bottom")) == 1


def detours(board, z, locked):
    """Prioritize excess planar length over the unobstructed 45-degree path."""
    choices = []
    for dp in board.diff_pairs:
        if set(pair_nets(dp)) & locked:
            continue
        if not all(math.isfinite(dp.get(k, 0)) and dp[k] > 0 for k in ("width_mil", "gap_mil")):
            continue
        try:
            if not far_side_entry(board, dp) or not supported(board, dp):
                continue
            before = quality(board, dp, z)
        except ValueError:
            # Branched and unmeasurable pairs stay fixed.
            continue
        if not all(before["path"][k]["vias"] for k in ("p", "n")):
            continue
        excess = []
        for k, (p, q) in zip(("p", "n"), zip(*terminals(board, dp))):
            dx, dy = sorted((abs(p.x - q.x), abs(p.y - q.y)))
            direct = (dy + (math.sqrt(2) - 1) * dx) * 0.0254
            excess.append(before["path"][k]["planar_mm"] - direct)
        if min(excess) > 0:
            choices.append((min(excess), dp, before))
    return sorted(choices, key=lambda item: (-item[0], item[1]["name"]))


class CrossoverMaze(PairMaze):
    """A single longitudinal via pair reverses the transverse trace order.

    Net identities never change. The near via on one rail and the far via on
    the other bracket two diagonal escapes on different layers. An optional
    normal via pair returns the bundle to its original layer.
    """

    def __init__(self, board, dp, *, budget, via_size, via_limit, step=None, soft=(), movable=()):
        super().__init__(
            board,
            dp,
            budget=budget,
            via_limit=via_limit,
            via_size=via_size,
            compact_vias=True,
            step=step,
            soft=soft,
            movable=movable,
        )
        if step is None:
            self.step = math.ceil(self.step)
        outer = ("Top", "Bottom")
        source = [l for l in outer if all(p.on(l) and not p.through for p in self.start)]
        if (
            len(source) != 1
            or not all(p.through for p in self.end)
            or self.via_limit not in (1, 2)
            or not set(outer) <= set(self.layers)
        ):
            raise ValueError("Crossover needs a surface launch, plated row and two permitted outer layers")
        self.layers = [source[0], next(l for l in outer if l != source[0])]

    def _access(self, pads, finish):
        if not pads[0].through:
            part = self.board.comps[pads[0].comp]
            outward = _add(self.origin, (part.x, part.y), -1)
            for state, route, hits in super()._access(pads, finish):
                if _dot(outward, T[state.direction]) * (-1 if finish else 1) > 0:
                    yield state, route, hits
            return

        # The row in front of the target pins can force both legs through
        # separate slots. Keep the full pitch until clear of the row, then
        # converge on the same lattice as the fine-pitch IC.
        a, b = [(p.x, p.y) for p in pads]
        diff = _add(a, b, -1)
        mid = _add(a, diff, -0.5)
        axis = max(range(8), key=lambda k: _dot(N[k], diff))
        toward = _add(self.origin, mid, -1)
        outward = max((axis, (axis + 4) % 8), key=lambda k: _dot(T[k], toward))
        d = (outward + 4) % 8 if finish else outward
        side = 1 if _dot(N[d], diff) > 0 else -1
        for layer in self.layers[2 - self.via_limit :]:
            for x, y in self._ports(mid, T[outward], math.hypot(*diff), d):
                state = State(x, y, d, side, layer)
                for extra in (0, 0.5, 1.0, 2.0, 4.0, 6.0, 8.0):
                    if self.states >= self.limit:
                        return
                    lines = []
                    for i, pad in enumerate((a, b)):
                        tip = self._tip(state, i)
                        delta = _add(tip, pad, -1)
                        available = _dot(delta, T[outward]) - abs(_dot(delta, N[d]))
                        if available < 0.5 * self.step:
                            break
                        lead = max(0.0, available - (0.5 + extra) * self.step)
                        path = [pad, _add(pad, T[outward], lead), _add(tip, T[outward], lead - available), tip]
                        lines.extend(_lines(self.nets[i], layer, self.width, path[::-1] if finish else path))
                    else:
                        route = Route(lines, [])
                        hits = self._check(route, internal=True)
                        if hits is not None:
                            yield state, route, hits
                            break

    def _can_transition(self, state, targets):
        # An exchange can reverse the lateral order. A conventional return
        # can preserve it when a second transition is permitted.
        return any(side == -state.side or self.via_limit == 2 for side, _ in targets)

    def _edges(self, state, can_cross):
        yield from super()._edges(state, False)
        if not can_cross:
            return
        layer = self.layers[1] if state.layer == self.layers[0] else self.layers[0]
        # Cache the two possible via offsets separately from ordinary turns.
        for sign in (1, -1, 0) if self.via_limit > 1 else (1, -1):
            if self.states >= self.limit:
                return
            key = state, sign, layer
            if key not in self._cache:
                nxt, route = self._exchange(state, layer, sign) if sign else self._cross(state, layer)
                hits = self._check(route, internal=True)
                if hits is not None:
                    self.stats["exchanges" if sign else "transfers"] += 1
                self._cache[key] = None if hits is None else (nxt, route, hits)
            yield self._cache[key]

    def _exchange(self, state, layer, sign):
        diameter, drill = self.via
        d = state.direction
        half = self.pitch / 2
        gap = max(self.gap, self.index.gaps.get(("Via", "Track"), 0), self.index.via_track_floor)
        clearance = max(gap + (diameter + self.width) / 2 + 0.2, self.index.fanout_distance(diameter, self.width))
        offset = max(half, clearance - half)
        # The other diagonal is at span/sqrt(2) from the via centre.
        span = max(
            math.sqrt(2) * clearance, diameter + max(self.gap, self.index.gaps.get(("Via", "Via"), 0)) + 0.5
        )
        unit = self.step * math.hypot(*DIRS[d])
        steps = math.ceil((span + 2 * (offset - half + self.step * 0.55)) / unit)
        nxt = replace(state.advance(d, steps, layer), side=-state.side)
        length = steps * unit
        origin = self._center(state)

        def world(along, lateral):
            return _add(_add(origin, T[d], along), N[d], lateral)

        lines = []
        vias = []
        for i, net in enumerate(self.nets):
            lane = self._lane(state, i)
            site = sign * offset
            along = (length + (-span if sign * lane > 0 else span)) / 2
            pt = world(along, site)
            vias.append(Via(net, *_round(pt), diameter, drill))
            lines.extend(
                _lines(
                    net,
                    state.layer,
                    self.width,
                    [self._tip(state, i), world(along - abs(site - lane), lane), pt],
                )
            )
            lines.extend(
                _lines(net, layer, self.width, [pt, world(along + abs(site + lane), -lane), self._tip(nxt, i)])
            )
        return nxt, Route(lines, vias)

    def ranked(self, limit=16):
        """Consider both fanouts before committing to a trunk and tuning its skew."""
        pads = [(p.x, p.y) for p in self.start + self.end]
        breakout = {**SI_DEFAULTS, **(self.board.source.get("spec", {}).get("analysis") or {})}[
            "si_breakout_mil"
        ]
        gap = 2 * self.board.rules.pitch_of(self.nets[0]) + 4

        def key(candidate):
            route, hits = candidate
            legs = [[s for s in route.segs if s.net == n] for n in self.nets]
            lengths = [sum(s.length for s in leg) for leg in legs]
            free = sum(
                _uncoupled(s, legs[1 - i], pads, gap, breakout)[0] for i, leg in enumerate(legs) for s in leg
            )
            return free, len(hits), len(route.vias), max(lengths), abs(lengths[0] - lengths[1])

        return sorted(islice(self.search(weight=1.4), limit), key=key)
