"""Relocate vias off small SMD lands using the actual copper and terminal graph.

Search wires and holes together. Every proposal is made on a copy and is
checked against the original network, including paths to third terminals.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import combinations, product

from .bundle_job import dogleg
from .copper import CopperGraph, connectivity_report, pad_copper_distance
from .io_easyeda import _dsn_layer
from .model import ALL_LAYERS, Seg, is_gnd
from .pair_path import _path
from .refine import _other_issues
from .si import classify_nets, run_si
from .spacing import Shape, SpacingIndex, separation, trace
from .via_contacts import audit
from .via_relief import hole, inside, tail


def _xy(obj):
    return obj.x, obj.y


def _surface(pad, board):
    layers = [l for l in board.layers if pad.on(l)]
    if pad.through or len(layers) != 1 or layers[0] not in (board.layers[0], board.layers[-1]):
        raise ValueError("Expected a single surface landing")
    return layers[0]


def _lands(board, net):
    return [
        Shape(net, g.layer, g.points, g.radius, p.key, "TH Pad" if p.through else "SMD Pad")
        for p in board.nets()[net]
        for g in p.geometry
    ]


def _width(board, net, value):
    spec = board.source.get("spec", {})
    minimum = max(spec.get("min_width", 0.0), spec.get("net_rules", {}).get(net, {}).get("width", 0))
    if not math.isfinite(value) or value < minimum or value <= 0:
        raise ValueError("Unusable launch width")
    return value


def _sites(start, toward, radius, fine=False):
    """Try the existing heading, the direct bearing and eight octilinear rays."""
    seen = set()
    dirs = [(1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)]
    dirs.extend((x - start[0], y - start[1]) for x, y in toward)
    rays = []
    for dx, dy in dirs:
        norm = math.hypot(dx, dy)
        if norm:
            unit = round(dx / norm, 7), round(dy / norm, 7)
            if unit not in rays:
                rays.append(unit)
    if fine:
        rays = [(math.cos(i * math.pi / 16), math.sin(i * math.pi / 16)) for i in range(32) if i % 4]
    for dist in range(12, radius + 1, 2):
        for ux, uy in rays:
            point = round(start[0] + dist * ux, 4), round(start[1] + dist * uy, 4)
            if point not in seen:
                seen.add(point)
                yield point


def _octile(a, b):
    x, y = sorted((abs(a[0] - b[0]), abs(a[1] - b[1])))
    return y + (math.sqrt(2) - 1) * x


def _lattice(origin, arms, radius, min_radius, limit=1152):
    """Probe tight gaps that fall between angular samples. Prioritise short reconnections."""
    extent = min(radius, 48)
    choices = []
    for dx in range(-extent, extent + 1):
        for dy in range(-extent, extent + 1):
            d = math.hypot(dx, dy)
            if not min_radius <= d <= extent:
                continue
            p = round(origin[0] + dx, 4), round(origin[1] + dy, 4)
            cost = sum(_octile(p, q) for _, q, _ in arms)
            choices.append((round(cost, 4), d, p))
    for _, _, p in sorted(choices)[:limit]:
        yield p


def _routes(net, layer, width, a, b, extra=False):
    """Shortest octilinear paths first. A small coordinate rounding error may stay on one line."""
    if a == b:
        return
    dx, dy = b[0] - a[0], b[1] - a[1]
    paths = [dogleg(a, b), list(reversed(dogleg(b, a)))]
    if min(abs(dx), abs(dy), abs(abs(dx) - abs(dy))) <= 0.15:
        paths = [[a, b]]
    if extra:
        # Distribute the shorter projection across both ends of a diagonal escape.
        for ratio in (0.5, 0.25, 0.75):
            run = min(abs(dx), abs(dy)) * ratio
            rest = min(abs(dx), abs(dy)) - run
            paths.append(
                [
                    a,
                    (a[0] + math.copysign(run, dx), a[1] + math.copysign(run, dy)),
                    (b[0] - math.copysign(rest, dx), b[1] - math.copysign(rest, dy)),
                    b,
                ]
            )
            axis = int(abs(dx) < abs(dy))
            dist = abs(abs(dx) - abs(dy))
            p, q = list(a), list(b)
            p[axis] += math.copysign(dist * ratio, (dx, dy)[axis])
            q[axis] -= math.copysign(dist * (1 - ratio), (dx, dy)[axis])
            paths.append([a, tuple(p), tuple(q), b])
    seen = set()
    for path in paths:
        pts = tuple((round(x, 4), round(y, 4)) for x, y in path)
        if pts in seen or any(math.dist(u, v) < width * 0.5 for u, v in zip(pts, pts[1:])):
            continue
        seen.add(pts)
        yield [Seg(net, layer, *u, *v, width) for u, v in zip(pts, pts[1:])]


class PathGrowth(ValueError):
    """Retain all over-budget branches for use by a joint placement search."""

    def __init__(self, paths):
        super().__init__("Path growth")
        self.excess = [p for p in paths if p["over_mm"] > 1e-7]
        self.worst = max(p["over_mm"] for p in self.excess)


def path_changes(before, after, net, z, growth):
    """Only remove transitions if neither the endpoint nor its barrel path grows."""
    pads = before.nets()[net]
    if Counter(p.key for p in pads) != Counter(p.key for p in after.nets().get(net, ())):
        raise ValueError("Terminal identity changed")
    result = []
    for pair in combinations(pads, 2):
        prev = _path(before, pair, z, branched=True)
        curr = _path(after, [after.pad(p.key) for p in pair], z, branched=True)
        if prev["terminals"] != curr["terminals"]:
            raise ValueError("Terminal identity changed")
        prev_sig, curr_sig = [[(t["kind"], t["layers"]) for t in p["transitions"]] for p in (prev, curr)]
        delta = curr["mm"] - prev["mm"]
        if prev_sig != curr_sig and not (
            len(curr_sig) < len(prev_sig) and delta <= 1e-8 and curr["barrel_mm"] <= prev["barrel_mm"] + 1e-8
        ):
            raise ValueError("Transition regression")
        limit = min(1.0, prev["mm"] * growth)
        result.append(
            dict(
                net=net,
                terminals=prev["terminals"],
                before_mm=prev["mm"],
                after_mm=curr["mm"],
                delta_mm=delta,
                allowed_growth_mm=limit,
                over_mm=max(0.0, delta - limit),
                before_spans=prev_sig,
                after_spans=curr_sig,
            )
        )
    if not result:
        raise ValueError("No terminal path")
    if any(p["over_mm"] > 1e-7 for p in result):
        raise PathGrowth(result)
    return result


def _si_ok(si, after):
    keys = (
        "issues",
        "si_return_missing",
        "si_stubs",
        "si_stub_mm",
        "si_via_stubs",
        "si_split_crit",
        "si_slot_crit",
        "si_noref_crit_mm",
        "si_diff_layer_mm",
        "si_diff_unpaired_vias",
        "si_diff_uncoupled_mid_mm",
    )
    old = _other_issues(si)

    # The optimiser leaves all critical transitions in place. Check the
    # nearest return at each one, including distances below the warning limit.
    def returns(data):
        return {(r["net"], tuple(r["at"]), tuple(r["layers"])): r["nearest_mil"] for r in data["return_paths"]}

    a, b = returns(si), returns(after)
    if a.keys() != b.keys() or any(d is not None and (b[k] is None or b[k] > d) for k, d in a.items()):
        return False
    return not (
        any(after["metrics"][k] > si["metrics"][k] for k in keys)
        or any(v > old.get(k, -1) for k, v in _other_issues(after).items())
    )


def _same_layer(a, b):
    return a.layer == b.layer or ALL_LAYERS in (a.layer, b.layer)


def _junction(a, b):
    shared = set(a.points).intersection(b.points)
    if not shared:
        return separation(a, b) > 1e-6
    if len(shared) != 1:
        return False
    (p,) = shared
    x, y = [next(u for u in obj.points if u != p) for obj in (a, b)]
    # Exclude acute re-entry angles and overlapping collinear track.
    return (x[0] - p[0]) * (y[0] - p[0]) + (x[1] - p[1]) * (y[1] - p[1]) <= 0.01 * math.dist(x, p) * math.dist(
        y, p
    )


class Space:
    def __init__(self, board, net, removed, lifted):
        self.net = net
        self.fixed = replace(
            board,
            segs=[s for i, s in enumerate(board.segs) if i not in removed],
            vias=[v for i, v in enumerate(board.vias) if i not in lifted],
        )
        self.lands = _lands(board, net)
        self.lines = [trace(s) for s in self.fixed.segs if s.net == net]
        self.holes = [hole(v) for v in self.fixed.vias if v.net == net]
        self.index = SpacingIndex(self.fixed)
        # Preserve the default hole clearance for new via/track encounters even
        # where the two ordinary signal nets have narrower track rules.
        self.index.gaps = dict(self.index.gaps)
        for kind in ("Track", "Via", "SMD Pad", "TH Pad"):
            gap = max(self.index.gaps.get(("Via", kind), 0.0), board.rules.clearance)
            self.index.gaps["Via", kind] = self.index.gaps[kind, "Via"] = gap
            self.index.max_gap = max(self.index.max_gap, gap)
        rule = board.source.get("spec", {}).get("net_rules", {}).get(net, {})
        self.allowed = {_dsn_layer(k) for k in rule.get("layers", board.layers)} - set(
            layer for values in board.planes.values() for layer in values
        )
        self.ring_gap = 2.0

    def free_via(self, v):
        obj = hole(v)
        if not inside(self.fixed, obj) or self.index.blocker(obj):
            return False
        if any(separation(obj, c) < self.ring_gap for c in self.lands):
            return False
        if any(separation(obj, c) < self.index.gaps["Via", "Via"] for c in self.holes):
            return False
        return all(separation(obj, c) > 1e-7 or _xy(v) in c.points for c in self.lines)

    def legal(self, lines, added=()):
        seen = list(self.lines)
        proposed = [(s, trace(s)) for s in lines]
        adjacent = seen + [shape for _, shape in proposed]
        for s, c in proposed:
            if s.layer not in self.allowed or not inside(self.fixed, c) or self.index.blocker(c):
                return False
            if any(o.layer == c.layer and not _junction(c, o) for o in seen):
                return False
            if any(
                _same_layer(c, p)
                and separation(c, p) <= 1e-7
                and not any(separation(replace(c, points=(q,), radius=0), p) <= 1e-7 for q in c.points)
                for p in self.lands
            ):
                return False
            for v in self.holes + list(added):
                if separation(c, v) <= 1e-7 and v.points[0] not in c.points:
                    # A via may overlap the adjacent bend of its own short escape.
                    if not any(
                        v.points[0] in t.points and set(t.points).intersection(c.points)
                        for t in adjacent
                        if t.layer == c.layer
                    ):
                        return False
            seen.append(c)
        return True

    def build(self, lines, vias):
        return replace(self.fixed, segs=self.fixed.segs + lines, vias=self.fixed.vias + vias)


def _endpoints(s):
    return (s.x1, s.y1), (s.x2, s.y2)


def _other(s, xy):
    a, b = _endpoints(s)
    return b if a == xy else a


def _anchors(board, via, pad, n, *, release_surface=False):
    """Cut n bends of each incident arm, stopping at every terminal, via or fork."""
    layer = _surface(pad, board)
    removed, arms = set(), []
    segs = [(j, s) for j, s in enumerate(board.segs) if s.net == pad.net]
    sites = {_xy(v) for v in board.vias if v.net == pad.net}
    pads = board.nets()[via.net]
    for i, s in tail(board, via):
        if s.layer == layer and math.dist(_xy(pad), _xy(via)) < 0.01:
            # Keep the existing pad-to-pad branch, start a fresh pad-to-via lead.
            continue
        j, q = i, _xy(via)
        for step in range(8 if release_surface and s.layer == layer else n + 1):
            if j in removed:
                raise ValueError("Closed escape")
            removed.add(j)
            q = _other(board.segs[j], q)
            if q in sites or any(pad_copper_distance(p, s.layer, *q) == 0 for p in pads):
                break
            nxt = [k for k, t in segs if t.layer == s.layer and k not in removed and q in _endpoints(t)]
            if len(nxt) != 1 or board.segs[nxt[0]].w != s.w or math.dist(_xy(via), q) > 100:
                break
            (j,) = nxt
        if s.layer == layer and pad_copper_distance(pad, layer, *q) == 0:
            continue
        arms.append((s.layer, q, _width(board, via.net, s.w)))
    if not (1 <= len(arms) <= 3) or not any(l != layer for l, _, _ in arms):
        raise ValueError("Need explicit fanout arms")
    arms.insert(0, (layer, _xy(pad), min(a[2] for a in arms)))
    return removed, arms


def _local(board, vi, pad, radius, depth, budget, *, fine=False, grid=False):
    v = board.vias[vi]
    removed, arms = _anchors(board, v, pad, depth)
    env = Space(board, v.net, removed, {vi})
    removed_length = sum(board.segs[i].length for i in removed)
    yield from _landing(env, v, pad, arms, radius, budget, removed_length, fine=fine, grid=grid)


def _landing(env, v, pad, arms, radius, budget, removed_length=0.0, *, fine=False, grid=False):
    if grid:
        minimum = min(pad.w, pad.h) * 0.35 + v.d / 2
        candidates = _lattice(_xy(pad), arms, radius, minimum)
    else:
        candidates = _sites(_xy(pad), [a[1] for a in arms[1:]], radius, fine)
    valid = 0
    for point in candidates:
        if budget[0] <= 0:
            break
        budget[0] -= 1
        moved = replace(v, x=point[0], y=point[1])
        if not env.free_via(moved):
            continue
        choices = []
        for layer, q, width in arms:
            opts = [
                route
                for route in _routes(v.net, layer, width, point, q, extra=fine)
                if env.legal(route, [hole(moved)])
            ][:2]
            if not opts:
                break
            choices.append(opts)
        if len(choices) != len(arms):
            continue
        for paths in product(*choices):
            lines = [s for path in paths for s in path]
            if not env.legal(lines, [hole(moved)]):
                continue
            gain = removed_length - sum(s.length for s in lines)
            valid += 1
            yield (-round(gain, 2), len(lines), math.dist(point, _xy(pad))), env, lines, [moved]
            break
        if grid and valid >= 14:
            break


def _rebuild(board, net, radius, budget):
    """Reroute a small control tree on one face or across a single through via."""
    pads = board.nets()[net]
    faces = [_surface(p, board) for p in pads]
    removed = {i for i, s in enumerate(board.segs) if s.net == net}
    lifted = {i for i, v in enumerate(board.vias) if v.net == net}
    widths = {board.segs[i].w for i in removed}
    if len(widths) != 1 or not lifted:
        return
    width = _width(board, net, widths.pop())
    env = Space(board, net, removed, lifted)
    if len(set(faces)) == 1:
        if len(pads) not in (2, 3):
            return
        for root in range(len(pads)):
            choices = []
            for j, pad in enumerate(pads):
                if j == root:
                    continue
                opts = [
                    path
                    for path in _routes(net, faces[j], width, _xy(pads[root]), _xy(pad), True)
                    if env.legal(path)
                ]
                choices.append(opts)
            for paths in product(*choices):
                if budget[0] <= 0:
                    return
                budget[0] -= 1
                lines = [s for path in paths for s in path]
                if env.legal(lines):
                    yield (0, sum(s.length for s in lines), len(lines)), env, lines, []
    elif len(pads) == 2:
        v = board.vias[min(lifted)]
        if any(board.vias[i].d != v.d or board.vias[i].drill != v.drill for i in lifted):
            return
        for start in pads:
            for point in _sites(_xy(start), [_xy(p) for p in pads], radius):
                if budget[0] <= 0:
                    return
                budget[0] -= 1
                moved = replace(v, x=point[0], y=point[1])
                if not env.free_via(moved):
                    continue
                lines = []
                for pad, layer in zip(pads, faces):
                    path = next(
                        (
                            p
                            for p in _routes(net, layer, width, point, _xy(pad), True)
                            if env.legal(p, [hole(moved)])
                        ),
                        None,
                    )
                    if not path:
                        break
                    lines.extend(path)
                else:
                    yield (1, sum(s.length for s in lines), len(lines)), env, lines, [moved]


def _protected(board, net):
    pre = board.source.get("spec", {}).get("prewires", {})
    if not isinstance(pre, dict):
        return set()
    return {
        i
        for i, v in enumerate(board.vias)
        if v.net == net
        and any(
            row.get("net") == net and row.get("at") and math.dist(row["at"], _xy(v)) < 0.15
            for row in pre.get("vias", ())
        )
    }


def _fixed_lines(board, net):
    pre = board.source.get("spec", {}).get("prewires", {})
    if not isinstance(pre, dict):
        return set()
    edges = [
        (_dsn_layer(r["layer"]), a, b)
        for r in pre.get("wires", ())
        if r.get("net") == net
        for a, b in zip(r["points"], r["points"][1:])
    ]
    return {
        i
        for i, s in enumerate(board.segs)
        if s.net == net
        and any(
            layer == s.layer and math.dist(a, x) < 0.15 and math.dist(b, y) < 0.15
            for layer, a, b in edges
            for x, y in (_endpoints(s), _endpoints(s)[::-1])
        )
    }


def _contact_keys(data):
    loose = set(data["single_layer_nonplane"])
    return (
        {
            (r["net"], tuple(r["xy"]), p["key"])
            for r in data["contacts"]
            for p in r["pads"]
            if p["drill_touches"] and not p["through"]
        },
        {(r["net"], tuple(r["xy"])) for r in data["contacts"] if r["index"] in loose},
    )


def _acceptable(before, after, original, net, z, growth):
    paths = path_changes(before, after, net, z, growth)
    status = connectivity_report(after, CopperGraph(after))
    if any(status.values()):
        raise ValueError("Incomplete copper")
    si = run_si(after)
    if not _si_ok(original, si):
        raise ValueError("SI regression")
    return paths, si


def _net(board, si, net, z, growth, radius, budget, locked_parts):
    """Validate each partial change against the net as it was before any edits."""
    start = board
    initial = _protected(board, net)
    fixed_lines = _fixed_lines(board, net)
    remaining = [budget]
    rejections = Counter()
    moves = []
    protected = {_xy(board.vias[i]) for i in initial}
    targets = []
    closest = {}
    for hit in audit(board)["contacts"]:
        if hit["net"] == net and hit["xy"] not in protected:
            hits = [p for p in hit["pads"] if not p["through"] and p["drill_touches"]]
            if len(hits) == 1:
                targets.append((hit["xy"], board.pad(hits[0]["key"])))

    def accept(proposals, kind, prev):
        nonlocal board, si
        seen = set()
        for _, env, lines, vias in sorted(proposals, key=lambda r: r[0]):
            identity = tuple(_xy(v) for v in vias), tuple(_endpoints(s) for s in lines)
            if identity in seen:
                continue
            if len(seen) >= 12:
                break
            seen.add(identity)
            trial = env.build(lines, vias)
            try:
                paths, metrics = _acceptable(start, trial, si, net, z, growth)
            except PathGrowth as exc:
                rejections[str(exc)] += 1
                key = tuple(sorted(prev))
                if key not in closest or exc.worst < closest[key]["worst_over_mm"]:
                    closest[key] = dict(
                        mode=kind,
                        before=prev,
                        candidate=[_xy(v) for v in vias],
                        worst_over_mm=exc.worst,
                        paths=exc.excess,
                    )
                continue
            except ValueError as exc:
                rejections[str(exc)] += 1
                continue
            moves.append(dict(mode=kind, before=prev, after=[_xy(v) for v in vias], segments=len(lines)))
            board, si = trial, metrics
            return paths
        return None

    paths = []
    if targets and not initial and not fixed_lines:
        paths = accept(
            _rebuild(board, net, radius, remaining), "tree", [_xy(v) for v in board.vias if v.net == net]
        )
    if not paths:
        for xy, pad in targets:
            if pad.comp in locked_parts:
                continue
            (vi,) = (i for i, v in enumerate(board.vias) if v.net == net and _xy(v) == xy)
            options, seen, levels = [], set(), []
            for depth in range(4):
                try:
                    cut, _ = _anchors(board, board.vias[vi], pad, depth)
                    if fixed_lines & cut or frozenset(cut) in seen:
                        continue
                    seen.add(frozenset(cut))
                    levels.append(depth)
                    options.extend(_local(board, vi, pad, radius, depth, remaining))
                except ValueError as exc:
                    rejections[str(exc)] += 1
            new = accept(options, "fanout", [xy])
            if not new and remaining[0]:
                options = []
                for depth in reversed(levels):
                    options.extend(_local(board, vi, pad, radius, depth, remaining, fine=True, grid=True))
                new = accept(options, "fanout-grid", [xy])
            if not new and remaining[0]:
                options = []
                for depth in reversed(levels):
                    options.extend(_local(board, vi, pad, radius, depth, remaining, fine=True))
                new = accept(options, "fanout-offset", [xy])
            if new:
                paths = new
    return (
        board,
        si,
        dict(
            net=net,
            targets=len(targets),
            accepted=bool(moves),
            moves=moves,
            paths=paths or [],
            rejected=dict(rejections),
            closest_rejected=[
                v for k, v in closest.items() if any(q.net == net and _xy(q) in k for q in board.vias)
            ],
            sites=budget - remaining[0],
        ),
    )


def escape(board, z, si, *, growth=0.05, locked=(), locked_parts=(), radius=64, budget=5000):
    """Rebuild short ordinary nets and relocate longer fanouts without touching sensitive nets."""
    start, baseline = board, si
    initial = audit(board)
    classes = classify_nets(board, si["config"])
    nets = sorted(
        {
            r["net"]
            for r in initial["contacts"]
            if any(p["drill_touches"] and not p["through"] for p in r["pads"])
        }
    )
    protected = (
        set(locked)
        | {d[k] for d in board.diff_pairs for k in ("p", "n")}
        | {p.net for p in board.pads if p.comp in locked_parts}
        | {n for n in board.nets() if is_gnd(n) or board.is_plane_net(n)}
    )
    log = []
    for net in nets:
        if (
            net in protected
            or classes.get(net, {}).get("class") != "normal"
            or len(board.nets()[net]) not in (2, 3)
        ):
            continue
        try:
            board, si, row = _net(board, si, net, z, growth, radius, budget, locked_parts)
        except ValueError as exc:
            row = dict(net=net, accepted=False, reason=str(exc))
        log.append(row)
    for net in nets:
        if (
            net in protected
            or classes.get(net, {}).get("class") != "normal"
            or len(board.nets()[net]) != 2
            or _protected(board, net)
            or _fixed_lines(board, net)
        ):
            continue
        try:
            result = _series(board, net, z, growth, radius, budget, si, classes, protected, locked_parts)
            if result:
                board, si, row = result
                log.append(row)
        except ValueError as exc:
            log.append(dict(net=net, accepted=False, reason=str(exc)))
    final = audit(board)
    if any(new - old for old, new in zip(_contact_keys(initial), _contact_keys(final))):
        raise ValueError("Via contact regression")
    if not _si_ok(baseline, si):
        raise ValueError("Return path regression")
    touched = sorted({m.get("net", row["net"]) for row in log if row["accepted"] for m in row["moves"]})
    paths = [p for net in touched for p in path_changes(start, board, net, z, growth)]
    return (
        board,
        si,
        dict(before=initial["smd_drill_overlap"], after=final["smd_drill_overlap"], actions=log, paths=paths),
    )


def _series(board, net, z, growth, radius, budget, si, classes, locked, locked_parts):
    """Release the other lead of a two-pin part and fit both launches together."""
    pads = board.nets()[net]
    if len({_surface(p, board) for p in pads}) != 2:
        return
    lifted = {i for i, v in enumerate(board.vias) if v.net == net}
    if not lifted or not any(
        r["index"] in lifted and any(p["drill_touches"] for p in r["pads"]) for r in audit(board)["contacts"]
    ):
        return
    vi = min(lifted)
    if any(board.vias[j].d != board.vias[vi].d or board.vias[j].drill != board.vias[vi].drill for j in lifted):
        return
    removed = {i for i, s in enumerate(board.segs) if s.net == net}
    widths = {board.segs[j].w for j in removed}
    if len(widths) != 1:
        return
    width = _width(board, net, widths.pop())
    arms = [(_surface(p, board), _xy(p), width) for p in pads]
    remaining = [budget]
    for p in pads:
        c = board.comps[p.comp]
        if c.ref in locked_parts or len(c.pads) != 2:
            continue
        (mate,) = (t for t in c.pads if t.key != p.key)
        other = mate.net
        if (
            other in locked
            or other == net
            or classes.get(other, {}).get("class") != "normal"
            or len(board.nets()[other]) != 2
            or _surface(mate, board) != c.side
        ):
            continue
        fixed = _protected(board, other)
        for i, v in enumerate(board.vias):
            if v.net != other or i in fixed or math.dist(_xy(v), _xy(mate)) > 120:
                continue
            if len(tail(board, v)) != 2:
                continue
            cut, ties = _anchors(board, v, mate, 1, release_surface=True)
            if (
                cut & _fixed_lines(board, other)
                or len(ties) != 2
                or ties[-1][0] == c.side
                or not any(
                    board.segs[j].layer == c.side and _xy(mate) in _endpoints(board.segs[j]) for j in cut
                )
            ):
                continue
            env = Space(board, net, cut | removed, lifted | {i})
            # Inner launches with one shared relay hole instead of two pad holes.
            for _, _, lines, vias in _landing(
                env, board.vias[vi], p, arms, radius, remaining, fine=True, grid=True
            ):
                partial = env.build(lines, vias)
                try:
                    first = path_changes(board, partial, net, z, growth)
                except ValueError:
                    continue
                space = Space(partial, other, (), ())
                trials = _landing(space, v, mate, ties, radius, remaining)
                for _, _, traces, holes in sorted(trials, key=lambda r: r[0])[:5]:
                    trial = space.build(traces, holes)
                    try:
                        second, after = _acceptable(board, trial, si, other, z, growth)
                    except ValueError:
                        continue
                    moves = [
                        dict(
                            mode="series",
                            net=net,
                            before=[_xy(board.vias[j]) for j in sorted(lifted)],
                            after=[_xy(vias[0])],
                            segments=len(lines),
                        ),
                        dict(
                            mode="neighbour",
                            net=other,
                            before=[_xy(v)],
                            after=[_xy(holes[0])],
                            segments=len(traces),
                        ),
                    ]
                    return (
                        trial,
                        after,
                        dict(
                            net=net,
                            neighbour=other,
                            part=c.ref,
                            accepted=True,
                            paths=first + second,
                            moves=moves,
                            sites=budget - remaining[0],
                        ),
                    )
    return None
