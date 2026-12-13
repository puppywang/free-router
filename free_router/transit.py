"""Coupled routing between through connectors, including inline taps on the component side."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from itertools import islice

from . import joint, semantic, si
from .coupled_maze import PairMaze, _lines
from .io_easyeda import _dsn_layer
from .link_paths import _tree
from .refine import pair_nets
from .route_pairs import _check_copper
from .spacing import SpacingIndex, trace
from .via_relief import inside


@dataclass(frozen=True)
class Bus:
    pair: dict
    connectors: tuple[str, ...]
    taps: tuple[str, ...]
    layer: str

    @property
    def names(self):
        return set(pair_nets(self.pair))

    @property
    def chain(self):
        return self.taps + self.connectors if not self.taps else (*self.taps, *reversed(self.connectors))


def _pins(board, ref, pair):
    def pin(n):
        (p,) = [p for p in board.comps[ref].pads if p.net == n]
        return p

    return tuple(pin(n) for n in pair_nets(pair))


def _coord(p):
    return round(p.x, 6), round(p.y, 6)


def supported(board, names, layer):
    spec = board.source["spec"]["net_rules"]
    for n in names:
        allowed = spec.get(n, {}).get("layers", spec.get("default", {}).get("layers"))
        if allowed is not None and layer not in {_dsn_layer(k) for k in allowed}:
            return False
    return layer in (board.layers[0], board.layers[-1])


def discover(board):
    """Only admit balanced, unambiguous bus topologies. Leave arbitrary branches untouched."""
    result = []
    nets = board.nets()
    for src in semantic.detect_diff_pairs(board):
        if semantic.pair_speed(board, src) != "slow":
            continue
        names = pair_nets(src)
        left, right = ([p.comp for p in nets[n]] for n in names)
        if len(left) not in (2, 4) or sorted(left) != sorted(right) or len(set(left)) != len(left):
            continue
        plugs = sorted(
            k for k in left if board.comps[k].is_connector and all(p.through for p in _pins(board, k, src))
        )
        if len(plugs) != 2:
            continue
        extra = set(left) - set(plugs)
        taps = ()
        if extra:
            driver = [k for k in extra if board.comps[k].is_ic]
            if len(driver) != 1:
                continue
            (clamp,) = extra - set(driver)
            if not clamp.startswith("D") or any(
                p.through or not p.on("Top") for k in extra for p in _pins(board, k, src)
            ):
                continue
            taps = driver[0], clamp
            plugs.sort(key=lambda k: (-math.dist(_coord(board.comps[k]), _coord(board.comps[clamp])), k))
        layer = "Top" if taps else "Bottom"
        w, g = ({getattr(board.rules, fn)(n) for n in names} for fn in ("width_of", "clearance_of"))
        if len(w) != 1 or len(g) != 1 or not supported(board, names, layer):
            continue
        pair = dict(src, width_mil=w.pop(), gap_mil=g.pop(), name=src.get("name", names[0]))
        if any(src.get(k, pair[k]) != pair[k] for k in ("width_mil", "gap_mil")):
            continue
        result.append(Bus(pair, tuple(plugs), taps, layer))
    return sorted(result, key=lambda d: (bool(d.taps), d.pair["p"]))


def corridor(board, bus):
    """Converge both legs at 45 degrees between identically staggered rows."""
    pair = bus.pair
    rows = [_pins(board, k, pair) for k in bus.connectors]
    points = [[_coord(p) for p in row] for row in rows]
    offsets = [(b[0] - a[0], b[1] - a[1]) for a, b in zip(*points)]
    if math.dist(*offsets) > 1e-5 or min(map(abs, offsets[0])) > 1e-6:
        raise ValueError("Connector rows must share an axial translation")
    j = int(abs(offsets[0][0]) > abs(offsets[0][1]))
    w = pair["width_mil"]
    pitch = w + pair["gap_mil"] + 0.2
    x = sum(p[j] for p in points[0]) / 2
    if abs(points[0][0][j] - points[0][1][j]) < pitch:
        raise ValueError("Cannot converge connector lanes")
    lines = []
    for n, (a, c) in zip(pair_nets(pair), zip(*points)):
        t = x + math.copysign(pitch / 2, a[j] - x)
        d = math.copysign(abs(t - a[j]), c[1 - j] - a[1 - j])
        if abs(c[1 - j] - a[1 - j]) <= 2 * abs(d) + pitch:
            raise ValueError("Connector pitch too large for span")
        u, v = list(a), list(c)
        u[j] = v[j] = t
        u[1 - j] += d
        v[1 - j] -= d
        lines += _lines(n, bus.layer, w, [a, tuple(u), tuple(v), c])
    return lines


def _span(board, bus, refs):
    comps = dict(board.comps)
    for k, c in comps.items():
        if k not in refs:
            comps[k] = replace(c, pads=[replace(p, net="") if p.net in bus.names else p for p in c.pads])
    return replace(board, comps=comps)


def _spacing(board, names):
    ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    for s in board.segs:
        if s.net not in names:
            continue
        if abs(s.w - board.rules.width_of(s.net)) > 1e-6 or not inside(board, trace(s)) or ix.blocker(trace(s)):
            raise ValueError("Width, boundary or spacing on " + s.net)
    _check_copper(board, names, branched=True)


def inspect(board, buses, limit=0.127):
    if not math.isfinite(limit) or limit <= 0:
        raise ValueError("Invalid maximum bus skew")
    classes = {n: dict(weight=0.5, **{"class": "slow_pair"}) for bus in buses for n in bus.names}
    _spacing(board, classes)
    coupling = {r["p"]: r for r in si.check_diffpairs(board, classes, si.SI_DEFAULTS)}
    result = {}
    for bus in buses:
        dp = bus.pair
        rows = [_pins(board, k, dp) for k in bus.chain]
        visits = []
        for n, pins in zip(pair_nets(dp), zip(*rows)):
            path = _tree(board, n, bus.layer)
            lengths = [path(pins[0].key, p.key) for p in pins[1:]]
            total = sum(s.length for s in board.segs if s.net == n) * 0.0254
            if abs(total - lengths[-1]) > 1e-6 or lengths != sorted(lengths):
                raise ValueError("Unexpected branch or tap order on " + n)
            visits.append(dict(net=n, terminals=[p.key for p in pins], to_taps_mm=lengths, mm=total, vias=0))
        skews = [abs(a - b) for a, b in zip(*(v["to_taps_mm"] for v in visits))]
        bound = min(limit, dp.get("max_skew_mm", limit))
        data = coupling[dp["p"]]
        if not math.isfinite(bound) or max(skews) > bound + 1e-7 or data["uncoupled_mid_mm"] > 2.0:
            raise ValueError("Bus tap skew or uncoupled length on " + dp["p"])
        result[dp["p"]] = dict(
            layer=bus.layer,
            chain=bus.chain,
            p=visits[0],
            n=visits[1],
            skews_mm=skews,
            max_skew_mm=bound,
            uncoupled_mid_mm=data["uncoupled_mid_mm"],
        )
    return result


def _search(placed, bus, refs, steps, log, limit, outward=None):
    span = _span(placed, bus, refs)
    for step in steps:
        budget = min(42000, limit - sum(r["states"] for r in log))
        if budget < 1:
            break
        maze = PairMaze(span, bus.pair, step=step, budget=budget, via_limit=0, escape_directions=outward)
        route = next(maze.search(), None)
        log.append(dict(span=refs, states=maze.states, step=maze.step, found=bool(route)))
        if route:
            candidate = replace(placed, segs=placed.segs + route[0].segs)
            try:
                _spacing(candidate, bus.names)
            except ValueError:
                continue
            return candidate
    raise ValueError("No coupled path for " + " / ".join(refs))


def synthesize(board, buses, limit=0.127, budget=140000):
    if not buses or not 1000 <= budget <= 2000000:
        raise ValueError("Need an eligible bus and a bounded search")
    names = {n for bus in buses for n in bus.names}
    if len(names) != len(buses) * 2 or any(s.net in names for s in board.segs + board.vias):
        raise ValueError("Expected distinct open bus nets")
    placed = board
    log = []
    tunes = {}
    for bus in buses:
        placed = replace(placed, segs=placed.segs + corridor(placed, bus))
        _spacing(placed, bus.names)
        if not bus.taps:
            continue
        placed = _search(placed, bus, bus.taps, (None, 10.0), log, budget)
        tap = bus.taps[-1]
        dest = bus.connectors[-1]
        a, b = _pins(placed, tap, bus.pair)
        j = int(abs(a.x - b.x) > abs(a.y - b.y))
        delta = _coord(placed.comps[dest])[j] - _coord(a)[j]
        d = [0, 0]
        d[j] = 1 if delta >= 0 else -1
        placed = _search(placed, bus, (tap, dest), (10.0, None), log, budget, {a.key: tuple(d)})

        def length(n):
            return sum(s.length for s in placed.segs if s.net == n) * 0.0254

        short, long = sorted(bus.names, key=lambda n: (length(n), n))
        skew = length(long) - length(short)
        if skew > 0.0001:
            for tuned, meta in islice(joint.tune_length(placed, short, long, skew), 16):
                try:
                    inspect(tuned, [bus], limit)
                except ValueError:
                    continue
                placed = tuned
                tunes[short] = meta
                break
    return placed, dict(search=log, tuning=tunes, paths=inspect(placed, buses, limit))
