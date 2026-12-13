"""Jointly reroute neighboring differential pairs on one signal layer.

Seed traces supply the escapes and a shared sequence of 45 degree turns.
Search the offsets of the straight sections, intersecting neighboring lines
to get bends. The seed boards need not be complete or mutually compatible.
Only candidate geometry, never a router's previous validation, is reused.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import islice, product
import math

from .copper import CopperGraph, pad_trace_contacts
from .model import Seg
from .spacing import Shape, SpacingIndex, segment_distance, trace


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def normal(direction):
    return direction[1], -direction[0]


def crosspoint(a, u, b, v):
    """Intersection of dot(a, point) = u and dot(b, point) = v."""
    det = a[0] * b[1] - a[1] * b[0]
    return (u * b[1] - v * a[1]) / det, (v * a[0] - u * b[0]) / det


def direction(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if not length or min(abs(dx), abs(dy), abs(abs(dx) - abs(dy))) > min(0.002, length * 0.001):
        raise ValueError("Expected nonzero octilinear seed segments")
    theta = round(math.atan2(dy, dx) * 4 / math.pi) * math.pi / 4
    return round(math.cos(theta), 12), round(math.sin(theta), 12)


@dataclass(frozen=True)
class Lane:
    net: str
    layer: str
    width: float
    points: tuple
    dirs: tuple

    def segments(self):
        return [Seg(self.net, self.layer, *p, *q, self.width)
                for p, q in zip(self.points, self.points[1:])]


def chain(board, seed, net, source):
    pads = [p for p in board.pads if p.net == net]
    if len(pads) != 2 or sum(p.comp == source for p in pads) != 1:
        raise ValueError(f"{net} needs two pads and exactly one on {source}")
    start, end = sorted(pads, key=lambda p: p.comp != source)
    tracks = [s for s in seed.segs if s.net == net]
    if (not tracks or any(s.arc >= 0 for s in tracks) or any(v.net == net for v in seed.vias)
            or len({(s.layer, s.w) for s in tracks}) != 1):
        raise ValueError(f"{net} needs one constant-width single-layer seed")
    layer, width = tracks[0].layer, tracks[0].w
    rules = board.source.get("spec", {}).get("net_rules", {})
    allowed = rules.get(net, {}).get("layers", rules.get("default", {}).get("layers"))
    if layer not in board.layers or (allowed is not None and layer not in allowed and layer + "Layer" not in allowed):
        raise ValueError(f"Layer {layer} outside {net} routing scope")
    adj = defaultdict(list)
    for s in tracks:
        a, b = (s.x1, s.y1), (s.x2, s.y2)
        adj[a].append(b)
        adj[b].append(a)
    tips = [p for p in adj if len(adj[p]) == 1]
    if len(tips) != 2 or any(len(edges) > 2 for edges in adj.values()):
        raise ValueError(f"Branched or broken seed on {net}")
    points = [min(tips, key=lambda p: math.dist(p, (start.x, start.y)))]
    while True:
        rest = [p for p in adj[points[-1]] if len(points) == 1 or p != points[-2]]
        if not rest:
            break
        points.append(rest[0])
    if len(points) != len(tracks) + 1:
        raise ValueError(f"Disconnected seed on {net}")
    for p, pad in ((points[0], start), (points[-1], end)):
        if not pad_trace_contacts(pad, Seg(net, layer, *p, *p, width)):
            raise ValueError(f"Seed misses {pad.key}")
    compact = [points[0]]
    dirs = []
    for a, b in zip(points, points[1:]):
        d = direction(a, b)
        if dirs and dirs[-1] == d:
            compact.pop()
        else:
            dirs.append(d)
        compact.append(b)
    return Lane(net, layer, width, tuple(compact), tuple(dirs))


def windows(lanes):
    """Align common bends, preferring long runs between closely spaced leads."""
    matches = []
    for size in range(3, min(10, *(len(l.dirs) for l in lanes)) + 1):
        lookup = defaultdict(lambda: defaultdict(list))
        for i, lane in enumerate(lanes):
            for start in range(len(lane.dirs) - size + 1):
                lookup[lane.dirs[start:start + size]][i].append(start)
        for dirs, offsets in lookup.items():
            if len(offsets) != len(lanes) or any(dot(a, b) < 0.7 for a, b in zip(dirs, dirs[1:])):
                continue
            combos = product(*(positions[:4] for positions in offsets.values()))
            for starts in islice(combos, 256):
                initial, final = [[dot(normal(dirs[k]), lane.points[j + k])
                                   for lane, j in zip(lanes, starts)] for k in (0, size - 1)]
                order = sorted(range(len(lanes)), key=initial.__getitem__)
                if order != sorted(order, key=final.__getitem__):
                    continue
                if any(order[i] // 2 != order[i + 1] // 2 for i in range(0, len(order), 2)):
                    continue
                span = sum(math.dist(lane.points[j], lane.points[j + size])
                           for lane, j in zip(lanes, starts)) / len(lanes)
                # Avoid consuming the splayed ends or a tuning accordion.
                spread = sum(max(x) - min(x) for x in (initial, final))
                matches.append((span - spread, dirs, [(lanes[i], starts[i]) for i in order]))
    return sorted(matches, key=lambda m: -m[0])


@dataclass(frozen=True)
class Search:
    step: float = 1.0
    shift: float = 60.0
    extra: float = 10.0
    margin: float = 0.15
    budget: int = 30000
    edge: float = 12.0


class Corridor:
    def __init__(self, board, ordered, dirs, index, config, stats):
        self.lanes = [lane for lane, _ in ordered]
        self.starts = [start for _, start in ordered]
        self.dirs = dirs
        self.normals = list(map(normal, dirs))
        self.index = index
        self.stats = stats
        self.config = config
        self.outline = board.outline
        self.gap = max(board.rules.clearance_of(l.net) for l in self.lanes)
        self.pitch = self.gap + max(l.width for l in self.lanes) + config.margin
        self.options = [self.sections(i) for i in range(len(dirs))]

    def sections(self, i):
        n = self.normals[i]
        reference = [dot(n, lane.points[j + i]) for lane, j in zip(self.lanes, self.starts)]
        if i in (0, len(self.dirs) - 1):
            return [tuple(reference)]
        options = []
        # The two traces of each pair move in lockstep. Between pairs, try
        # additional isolation first and allow a tighter neck at a bottleneck.
        extras = [0.0] if len(reference) == 2 else sorted({self.config.extra, self.config.extra / 2, 0.0})
        for extra in extras:
            delta = [lane * self.pitch + (lane // 2) * extra for lane in range(len(reference))]
            centers = [s - d for s, d in zip(reference, delta)]
            lo, hi = max(centers) - self.config.shift, min(centers) + self.config.shift
            step = self.config.step
            for k in range(math.ceil(lo / step), math.floor(hi / step) + 1):
                pos = k * step
                score = sum(abs(pos - v) for v in centers) / len(centers) - 3 * extra
                options.append((score, tuple(pos + d for d in delta)))
        return [option for _, option in sorted(options)]

    def bend(self, i, left, right):
        return [crosspoint(self.normals[i], x, self.normals[i + 1], y)
                for x, y in zip(left, right)]

    def clear(self, lane, a, b):
        x, y, u, v = self.outline
        m = lane.width / 2 + self.config.edge
        if any(not (x + m <= px <= u - m and y + m <= py <= v - m) for px, py in (a, b)):
            self.stats["blocked"]["outline"] += 1
            return False
        hit = self.index.blocker(Shape(lane.net, lane.layer, (a, b), lane.width / 2, lane.net), self.gap)
        if hit:
            self.stats["blocked"][hit.owner] += 1
        return hit is None

    def prune(self):
        # For a fixed offset, the two intersections vary linearly with
        # neighboring offsets. Any segment MUST contain their common span.
        for _ in range(len(self.options)):
            changed = False
            for i in range(1, len(self.options) - 1):
                if not all(self.options):
                    return False
                d = self.dirs[i]
                left = self.options[i - 1]
                right = self.options[i + 1]
                lows = list(map(min, zip(*left))), list(map(max, zip(*left)))
                highs = list(map(min, zip(*right))), list(map(max, zip(*right)))
                keep = []
                for current in self.options[i]:
                    before = [self.bend(i - 1, choice, current) for choice in lows]
                    after = [self.bend(i, current, choice) for choice in highs]
                    for k, lane in enumerate(self.lanes):
                        a = max((row[k] for row in before), key=lambda p: dot(d, p))
                        b = min((row[k] for row in after), key=lambda p: dot(d, p))
                        if dot(d, a) <= dot(d, b) and not self.clear(lane, a, b):
                            break
                    else:
                        keep.append(current)
                changed |= len(keep) != len(self.options[i])
                self.options[i] = keep
            if not changed:
                break
        return all(self.options)

    def paths(self):
        if not self.prune():
            return
        first = [lane.points[j] for lane, j in zip(self.lanes, self.starts)]
        last = [lane.points[j + len(self.dirs)] for lane, j in zip(self.lanes, self.starts)]

        def visit(i, section, bends):
            for nxt in self.options[i + 1] if i + 1 < len(self.dirs) else [None]:
                if self.stats["states"] >= self.config.budget:
                    return
                self.stats["states"] += 1
                points = self.bend(i, section, nxt) if nxt else last
                for lane, a, b in zip(self.lanes, bends[-1], points):
                    if dot(self.dirs[i], b) - dot(self.dirs[i], a) < 0.25 or not self.clear(lane, a, b):
                        break
                else:
                    if nxt:
                        yield from visit(i + 1, nxt, bends + [points])
                    else:
                        yield [replace(lane, points=lane.points[:start] + tuple(path)
                                       + lane.points[start + len(self.dirs) + 1:])
                               for lane, start, path in zip(self.lanes, self.starts, zip(*bends, last))]
        yield from visit(0, self.options[0][0], [first])


def validate(board, paths, rules, config):
    """Check the *whole* new route including unchanged launches and tuning."""
    nets = {p.net for p in paths}
    fixed = SpacingIndex(board, nets)
    new = []
    lengths = {}
    x, y, u, v = board.outline
    for lane in paths:
        segs = lane.segments()
        m = config.edge + lane.width / 2
        if not all(x + m <= px <= u - m and y + m <= py <= v - m for px, py in lane.points):
            return None
        for i, s in enumerate(segs):
            shape = trace(s)
            if fixed.blocker(shape):
                return None
            # Do not count detours that short across their own copper.
            for j in range(i - 1):
                if segment_distance(*shape.points, *trace(segs[j]).points) < lane.width - 1e-6:
                    # Several tiny consecutive bends can form one rounded corner.
                    ds = lane.dirs
                    if any(dot(ds[k], ds[k + 1]) < 0.7 for k in range(j, i)) or dot(ds[j], ds[i]) < -1e-6:
                        return None
            fixed.add(shape)
        lengths[lane.net] = sum(s.length for s in segs)
        new.extend(segs)
    result = replace(board, segs=[s for s in board.segs if s.net not in nets] + new,
                     vias=[v for v in board.vias if v.net not in nets], routed=True)
    graph = CopperGraph(result)
    endpoints = result.nets()
    checks = []
    for rule in rules:
        p, n = rule["p"], rule["n"]
        distances = []
        for net in (p, n):
            measured = graph.pad_path(*endpoints[net])
            if not measured or measured[1] or len(graph.islands(net)) != 1:
                return None
            distances.append(measured[0])
        raw = abs(lengths[p] - lengths[n]) * 0.0254
        skew = abs(distances[0] - distances[1]) * 0.0254
        if max(raw, skew) > rule["max_skew_mm"] + 1e-8:
            return None
        checks.append(dict(p=p, n=n, skew_mm=skew, trace_skew_mm=raw,
                           budget_mm=rule["max_skew_mm"], vias=[0, 0]))
    return result, checks


def reroute(board, seeds, source, config=Search()):
    """seeds maps (positive, negative) to a board with a planar route for that pair."""
    if (not 1 <= len(seeds) <= 4 or config.budget <= 0 or config.step <= 0 or config.shift <= 0
            or min(config.extra, config.margin, config.edge) < 0 or config.shift / config.step > 500
            or not all(math.isfinite(x) for x in vars(config).values())):
        raise ValueError("Invalid corridor search bounds")
    declared = {(p["p"], p["n"]): p for p in board.diff_pairs}
    rules, lanes = [], []
    nets = {n for pair in seeds for n in pair}
    if len(nets) != len(seeds) * 2 or any(a.net in nets for a in board.arcs):
        raise ValueError("Expected distinct pairs without arcs")
    for pair, seed in seeds.items():
        rule = declared.get(pair)
        if not rule or not math.isfinite(rule.get("max_skew_mm", -1)) or rule.get("max_skew_mm", -1) < 0:
            raise ValueError(f"Declared differential pair and skew budget required for {pair}")
        landings = []
        for n in pair:
            lane = chain(board, seed, n, source)
            landings.append(tuple(p.through for p in sorted(board.nets()[n], key=lambda p: p.comp != source)))
            if abs(lane.width - rule.get("width_mil", board.rules.width_of(n))) > 1e-5:
                raise ValueError(f"Unapproved seed width on {n}")
            if rule.get("gap_mil", 0) > board.rules.clearance_of(n) + 1e-6:
                raise ValueError(f"Set net clearance to at least the declared pair gap for {n}")
            lanes.append(lane)
        if landings[0] != landings[1]:
            raise ValueError(f"Different plated-pin transitions for {pair}")
        rules.append(rule)
    if len({lane.layer for lane in lanes}) != 1:
        raise ValueError("All seed lanes must be on one layer")
    index = SpacingIndex(board, nets)
    stats = dict(states=0, windows=0, candidates=0, blocked=Counter())
    for _, dirs, ordered in windows(lanes):
        if stats["states"] >= config.budget or stats["windows"] >= 12:
            break
        c = Corridor(board, ordered, dirs, index, config, stats)
        # Fixed entrance and exit lines must already support the required pitch.
        if any(b - a < c.pitch - config.margin - 1e-5
               for end in (c.options[0][0], c.options[-1][0]) for a, b in zip(end, end[1:])):
            continue
        stats["windows"] += 1
        for paths in c.paths():
            stats["candidates"] += 1
            accepted = validate(board, paths, rules, config)
            if accepted:
                result, checks = accepted
                return result, dict(status="candidate", pairs=checks, layer=lanes[0].layer,
                                    turns=len(dirs) - 1, order=[l.net for l in paths], **stats)
            if stats["candidates"] >= 32:
                return None, dict(status="candidate_limit", **stats)
    status = "budget" if stats["states"] >= config.budget else "no_match"
    return None, dict(status=status, **stats)
