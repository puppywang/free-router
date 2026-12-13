"""Search a coupled link through two series parts, a protection row and a reversible connector."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, replace
from itertools import islice

from . import flat_layout, link_paths
from .coupled_maze import PairMaze, _lines
from .explicit_graph import review
from .joint import balance
from .pair_path import _path, validate_z
from .placement import transformed
from .refine import pair_nets, quality
from .route_pairs import _check_copper, _check_quality
from .semantic import detect_diff_pairs
from .si import SI_DEFAULTS, check_diffpairs, run_si
from .spacing import SpacingIndex, trace
from .via_relief import inside


def _axis(x, y):
    if abs(x) > abs(y):
        return (1 if x > 0 else -1, 0)
    return (0, 1 if y > 0 else -1)


def _reverse(axis):
    return -axis[0], -axis[1]


@dataclass(frozen=True)
class Link:
    controller: str
    connector: str
    clamp: str
    series: tuple
    inner: dict
    outer: dict
    along: tuple
    across: tuple
    origin: tuple

    def xy(self, u, v):
        return tuple(round(a + u * f + v * s, 6) for a, f, s in zip(self.origin, self.along, self.across))

    def uv(self, x, y):
        a = x - self.origin[0]
        b = y - self.origin[1]
        return tuple(round(a * f + b * s, 6) for f, s in (self.along, self.across))

    def local(self, pad):
        return self.uv(pad.x, pad.y)

    def bounds(self, part):
        a, b, c, d = part.bbox
        x, y = self.uv(a, b)
        u, v = self.uv(c, d)
        return min(x, u), min(y, v), max(x, u), max(y, v)

    @property
    def refs(self):
        return {self.connector, self.controller, self.clamp, *self.series}

    @property
    def names(self):
        return set(pair_nets(self.inner) + pair_nets(self.outer))


def _pin(board, ref, net):
    pins = [p for p in board.comps[ref].pads if p.net == net]
    if len(pins) != 1:
        raise ValueError("Expected one pad for " + ref + " on " + net)
    return pins[0]


def discover(board, skew=0.127):
    """Require the independently detected inner and outer polarities to agree."""
    if not math.isfinite(skew) or skew <= 0:
        raise ValueError("Invalid channel skew limit")
    nets = board.nets()
    found = detect_diff_pairs(board)
    lookup = {pair_nets(d): d for d in found}

    def rules(raw):
        w, g = [{getattr(board.rules, f)(n) for n in pair_nets(raw)} for f in ("width_of", "clearance_of")]
        if len(w) != 1 or len(g) != 1:
            raise ValueError("Unequal differential routing rules")
        d = dict(name=raw["p"] + "/" + raw["n"], width_mil=w.pop(), gap_mil=g.pop(), speed="hs")
        d.update(raw)
        d["max_skew_mm"] = min(skew, d.get("max_skew_mm", skew))
        return d

    choices = []
    for d in found:
        pads = [nets[n] for n in pair_nets(d)]
        if not all(len(row) == 4 for row in pads):
            continue
        common = {p.comp for p in pads[0]} & {p.comp for p in pads[1]}
        if len(common) != 2:
            continue
        ext = [
            ref
            for ref in common
            if board.comps[ref].is_connector and all(sum(p.comp == ref for p in row) == 2 for row in pads)
        ]
        if len(ext) != 1:
            continue
        port = ext[0]
        clamp = next(iter(common - {port}))
        if not board.comps[clamp].is_ic:
            continue
        resistors = [p for row in pads for p in row if p.comp not in common]
        if len(resistors) != 2 or not all(
            board.comps[p.comp].is_two_pin and p.comp.upper().startswith("R") for p in resistors
        ):
            continue
        series = tuple(p.comp for p in resistors)
        a, b = (board.comps[k] for k in series)
        if a.fp != b.fp or a.value != b.value:
            continue
        inner = tuple(next(t.net for t in board.comps[p.comp].pads if t.key != p.key) for p in resistors)
        if inner not in lookup or any(len(nets[n]) != 2 for n in inner):
            continue
        host = {p.comp for n in inner for p in nets[n]} - set(series)
        if len(host) != 1:
            continue
        ctrl = next(iter(host))
        if not board.comps[ctrl].is_ic:
            continue
        if any(p.through or not p.on("Top") for n in (*inner, *pair_nets(d)) for p in nets[n]):
            continue
        center = board.comps[port]
        row = [p for r in pads for p in r if p.comp == port]
        x, y = (sum(getattr(p, k) for p in row) / 4 for k in ("x", "y"))
        along = _axis(x - center.x, y - center.y)
        across = (-along[1], along[0])
        link = Link(ctrl, port, clamp, series, rules(lookup[inner]), rules(d), along, across, (x, y))
        ordered = sorted(row, key=lambda p: link.local(p)[1])
        if [p.net for p in ordered] == list(pair_nets(d)) * 2 and max(abs(link.local(p)[0]) for p in row) < 0.1:
            choices.append(link)
    if len(choices) != 1:
        raise ValueError("Expected one unambiguous mirrored series link")
    return choices[0]


def _rotated(part, pad, axis):
    """Rotate the selected pad row towards the controller."""
    for angle in (0, 90, 180, 270):
        c = transformed(part, 0, 0, angle)
        p = next(t for t in c.pads if t.key == pad.key)
        if _axis(p.x, p.y) == axis:
            return c
    raise ValueError("Cannot orient series component")


def _spans(board, link):
    pins = [_pin(board, link.controller, n) for n in pair_nets(link.inner)]
    left, top = link.bounds(board.comps[link.controller])[::3]
    up = sum(link.local(p)[1] for p in pins) / 2
    if link.local(pins[0])[0] >= link.local(pins[1])[0] or up <= link.local(board.comps[link.controller])[1]:
        raise ValueError("Unsupported controller pin order")
    margin = board.source["spec"].get("clearance", 0)
    oriented = []
    for ref, net in zip(link.series, pair_nets(link.inner)):
        oriented.append(_rotated(board.comps[ref], _pin(board, ref, net), link.along))
    pitch = link.inner["width_mil"] + link.inner["gap_mil"]
    ends = [link.bounds(c) for c in oriented]
    half = max(r - l for l, _, r, _ in ends) / 2
    spread = math.ceil((max(t - b for _, b, _, t in ends) + margin) / 5) * 5
    origin = left - margin - half - 1
    # Include edge contacts of expanded forbidden rectangles. This finds
    # a legal slot even when the gap is narrower than the sampling pitch.
    bounds = []
    for key, c in board.comps.items():
        if key not in link.series and key != link.clamp and c.side == "Top":
            x, y, u, v = link.bounds(c)
            if u <= left:
                bounds.append(u + margin + half + 0.5)
    cols = sorted(
        {
            origin,
            *(u for u in bounds if origin - 8 * pitch <= u <= origin + 1),
            *(origin - i * pitch for i in range(1, 10)),
        },
        key=lambda u: abs(u - origin),
    )
    for col in cols:
        for i in (0, 1, -1, 2, -2, 3, -3, 4, -4, 6, -6, 8, -8):
            mid = top - pitch * 0.5 + i * pitch
            yield {c.ref: (*link.xy(col, mid + sign * spread / 2), c.rot) for c, sign in zip(oriented, (-1, 1))}


def _clamps(board, link):
    """Keep the protection IC next to the port, with its signal row facing inwards."""
    original = board.comps[link.clamp]
    for angle in (0, 90, 180, 270):
        c = transformed(original, *link.origin, angle)
        a, b = [link.local(next(p for p in c.pads if p.net == n)) for n in pair_nets(link.outer)]
        if abs(a[0] - b[0]) > 0.1 or a[0] <= 0 or a[1] >= b[1]:
            continue
        left, _, right, _ = link.bounds(c)
        u = 1.32 * (right - left)
        step = link.outer["gap_mil"]
        for offset in (0, 1, -1, 2, -2, 3, -3):
            for j in (0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5):
                yield {original.ref: (*link.xy(u + offset * step, j * step), angle)}


def within_limit(board, plans, max_move_mm):
    if max_move_mm is None:
        return True
    if not math.isfinite(max_move_mm) or max_move_mm < 0:
        raise ValueError("Expected a finite, nonnegative displacement limit")
    return all(
        math.dist((board.comps[ref].x, board.comps[ref].y), point[:2]) * 0.0254 <= max_move_mm + 1e-9
        for ref, point in plans.items()
    )


def placements(board, link, locked=(), max_move_mm=None):
    clamp_options = [p for p in _clamps(board, link) if within_limit(board, p, max_move_mm)]
    if not clamp_options:
        return
    for leg in _spans(board, link):
        if not within_limit(board, leg, max_move_mm):
            continue
        for clamp in clamp_options:
            plans = {**leg, **clamp}
            try:
                placed = flat_layout.validate(board, plans, locked)
            except ValueError:
                continue
            yield placed, plans


def breakout(board, link, shorten=0):
    """Match both contact orientations with one rear tie and one forward tee.

    Both ties have the same excess length over the path from an outside pad.
    The shared fan-outs then move together to the offset protection row.
    """
    pair = link.outer
    p, n = pair_nets(pair)
    row = sorted(
        [t for t in board.comps[link.connector].pads if t.net in (p, n)], key=lambda t: link.local(t)[1]
    )
    uv = [link.local(t) for t in row]
    pitch = (uv[-1][1] - uv[0][1]) / 3
    if any(abs(x) > 0.02 or abs(y - pitch * (k - 1.5)) > 0.02 for k, (x, y) in enumerate(uv)):
        raise ValueError("Connector is not an equally spaced interleaved row")
    wp = pair["width_mil"]
    gap = pair["gap_mil"]
    half = max((t.w if link.along[0] else t.h) for t in row) / 2
    elbow = round(0.38 * pitch, 4)
    tee = math.ceil(half + wp / 2 + gap + 3)
    depth = tee + 1 - shorten
    if depth < half + gap + wp / 2:
        raise ValueError("Too little space behind the connector")

    def line(net, *points):
        return _lines(net, "Top", wp, [link.xy(*pt) for pt in points])

    y = uv[0][1]
    a = uv[2][1]
    b = uv[1][1]
    t = uv[3][1]
    copper = line(
        p,
        uv[2],
        (tee + depth - elbow, a),
        (tee + depth, a - elbow),
        (tee + depth, y + elbow),
        (tee + depth - elbow, y),
        (tee, y),
    )
    copper += line(
        n, uv[1], (-depth + elbow, b), (-depth, b + elbow), (-depth, t - elbow), (-depth + elbow, t), uv[3]
    )
    targets = [link.local(_pin(board, link.clamp, k)) for k in (p, n)]
    mid = (targets[0][1] + targets[1][1]) / 2
    for sign, name, base, (end, v) in zip((-1, 1), (p, n), (y, t), targets):
        outside = sign * (3 * pitch)
        turn = round(0.71 * pitch, 4)
        straight = tee + turn + math.ceil(wp + gap + 1)
        last = end - 1.32 * pitch
        merge = last - abs(outside + mid - v)
        if merge <= straight + abs(mid) or v * sign <= 0:
            raise ValueError("No runway for protection pads")
        copper += line(
            name,
            (0, base),
            (tee, base),
            (tee, outside - sign * turn),
            (tee + turn, outside),
            (straight, outside),
            (straight + abs(mid), outside + mid),
            (merge, outside + mid),
            (last, v),
            (end, v),
        )
    return copper


def _segment(board, link, outer):
    """Expose only the endpoints of the current span. Retain all obstacles."""
    pair = link.outer if outer else link.inner
    refs = {*link.series, link.clamp if outer else link.controller}
    names = set(pair_nets(pair))
    pins = {}
    comps = {}
    for k, c in board.comps.items():
        points = []
        for pad in c.pads:
            if pad.net in names:
                if k not in refs:
                    pad = replace(pad, net="")
                elif k in link.series:
                    pins[pad.key] = _reverse(link.along) if outer else link.along
                else:
                    pins[pad.key] = link.along if outer else link.across
            points.append(pad)
        comps[k] = replace(c, pads=points)
    return replace(board, comps=comps, diff_pairs=[pair]), pair, pins


def _routes(board, link, outer, budget, stats, z):
    span, pair, pins = _segment(board, link, outer)
    names = set(pair_nets(pair))
    maze = PairMaze(span, pair, via_limit=0, budget=budget, escape_directions=pins)
    try:
        for raw, _ in islice(maze.search(), 6):
            fixed = replace(span, segs=span.segs + raw.segs)
            for proposal, tune in islice(balance(fixed, pair, z), 4):
                try:
                    q = quality(proposal, pair, z)
                    _check_quality(q, SI_DEFAULTS["si_diff_layer_mm"])
                    _check_copper(proposal, names)
                except ValueError as exc:
                    stats["rejected"][str(exc)] += 1
                    continue
                yield (
                    replace(board, segs=proposal.segs),
                    dict(name=pair["name"], tune=tune, skew_mm=q["path"]["skew_mm"], states=maze.states),
                )
                break
    finally:
        stats["states"] += maze.states


def measure(board, link, z):
    """Read back the two possible end-to-end paths independently of route order."""
    validate_z(board, z)
    inner = quality(board, link.inner, z)
    _check_quality(inner, SI_DEFAULTS["si_diff_layer_mm"])
    row = sorted(
        [p for p in board.comps[link.connector].pads if p.net in pair_nets(link.outer)],
        key=lambda p: link.local(p)[1],
    )
    results = []
    for orientation, ends in (("outer", [row[0], row[3]]), ("inner", [row[2], row[1]])):
        paths = []
        for k, ref, pad in zip(("p", "n"), link.series, ends):
            pin = _pin(board, ref, pad.net)
            clamp = _pin(board, link.clamp, pad.net)
            route = _path(board, [pin, pad], z, branched=True)
            entry = _path(board, [pin, clamp], z, branched=True)
            exit_ = _path(board, [clamp, pad], z, branched=True)
            if abs(entry["mm"] + exit_["mm"] - route["mm"]) > 0.04:
                raise ValueError("Protection pad is not inline")
            paths.append(
                dict(route, series_mm=inner["path"][k]["mm"], total_mm=route["mm"] + inner["path"][k]["mm"])
            )
        skew = abs(paths[0]["total_mm"] - paths[1]["total_mm"])
        if max(skew, abs(paths[0]["mm"] - paths[1]["mm"])) > link.outer["max_skew_mm"] + 1e-7:
            raise ValueError("Reversible channel skew")
        results.append(dict(orientation=orientation, p=paths[0], n=paths[1], skew_mm=skew))
    return dict(series=inner, paths=results)


def verify(board, link, z):
    if any(v.net in link.names for v in board.vias):
        raise ValueError("Unexpected layer change")
    ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    for s in board.segs:
        if s.net not in link.names:
            continue
        d = link.inner if s.net in pair_nets(link.inner) else link.outer
        if s.layer != "Top" or abs(s.w - d["width_mil"]) > 1e-6 or not inside(board, trace(s)):
            raise ValueError("Signal width, layer or outline")
        if ix.blocker(trace(s), d["gap_mil"]):
            raise ValueError("Signal clearance")
    _check_copper(board, link.names, branched=True)
    review(board, link.names)
    result = measure(board, link, z)
    result["centrelines"] = link_paths.measure(board, link)
    si = run_si(board)
    issues = [i["kind"] for i in si["issues"] if link.names.intersection(i["nets"])]
    if issues:
        raise ValueError("Link SI: " + ",".join(issues))
    result["coupling"] = check_diffpairs(
        board, {n: {"class": "diff", "weight": 1} for n in link.names}, si["config"]
    )
    if len(result["coupling"]) != 2 or any(r["uncoupled_mid_mm"] > 2 for r in result["coupling"]):
        raise ValueError("Signal coupling")
    return result


def candidates(board, z, *, budget=250000, limit=12, locked=(), skew=0.127, max_move_mm=None):
    """Enumerate legal complete placements, without consuming seed traces."""
    if board.segs or board.vias or board.arcs or not 1 <= limit <= 128 or not 1000 <= budget <= 2000000:
        raise ValueError("Expected a blank board and bounded search")
    initial = discover(board, skew)
    board = flat_layout.aligned(board, initial.refs)
    link = discover(board, skew)
    others = [d for d in board.diff_pairs if link.names.isdisjoint(pair_nets(d))]
    board = replace(board, diff_pairs=[link.inner, link.outer, *others], routed=True)
    if not all(board.comps[k].value for k in link.series):
        raise ValueError("Unknown series resistor value")
    if set(locked) - set(board.comps):
        raise ValueError("Unknown locked reference")
    fixed = set(locked) | set(board.source["spec"].get("fixed", {}))
    if any(board.comps[k].fixed or k in fixed for k in (*link.series, link.clamp)):
        raise ValueError("Required series or protection part locked")
    stats = dict(states=0, rejected=Counter())
    for i, (placed, plans) in enumerate(islice(placements(board, link, locked, max_move_mm), limit)):
        if stats["states"] >= budget:
            break
        try:
            front = breakout(placed, link)
            for half, first in islice(
                _routes(placed, link, False, min(16000, budget - stats["states"]), stats, z), 1
            ):
                remaining = budget - stats["states"] - first["states"]
                if remaining <= 0:
                    break
                for whole, second in islice(_routes(half, link, True, min(28000, remaining), stats, z), 4):
                    q = replace(whole, segs=whole.segs + front)
                    try:
                        result = verify(q, link, z)
                    except ValueError as exc:
                        stats["rejected"][str(exc)] += 1
                        continue
                    yield (
                        q,
                        link,
                        dict(
                            plans=plans,
                            placement=i,
                            spans=[first, second],
                            result=result,
                            rejected=dict(stats["rejected"]),
                            states=stats["states"] + first["states"] + second["states"],
                        ),
                    )
                    break
        except ValueError as exc:
            stats["rejected"][str(exc)] += 1
    if not stats.get("states") and not stats["rejected"]:
        raise ValueError("No legal placement")


def fit_ties(placed, whole, link, z, *, previous=0):
    """Shorten matching ties against the final via field, keeping both arms connected."""
    remaining = list(whole.segs)
    for line in breakout(placed, link, previous):
        remaining.remove(line)
    reason = "No legal tie spacing"
    for steps in range(16, -1, -1):
        shrink = steps * 0.5
        try:
            updated = breakout(placed, link, shrink)
            candidate = replace(whole, segs=remaining + updated)
            result = verify(candidate, link, z)
        except ValueError as exc:
            reason = str(exc)
            continue
        return candidate, dict(shortened_mil=shrink, readback=result)
    raise ValueError(reason)
