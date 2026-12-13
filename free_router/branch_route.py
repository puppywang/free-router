"""Construct a paired trunk and two connector ties for mirrored three-pad nets."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import islice

from .branch_pair import branch_quality, editor_skew_limit, planar_delta
from .bundle_job import dogleg
from .control_maze import repack
from .coupled_maze import PairMaze, T, _add, _dot, _lines, _round, allowed_layers
from .joint import tune_length
from .model import Via
from .paired_channel import Route
from .phase import _imbalance, _transition
from .refine import pair_nets
from .si import SI_DEFAULTS
from .spacing import SpacingIndex, explicit_copper, separation, trace
from .via_relief import hole, inside


def editor_profile(rules):
    return dict(via_profile(rules), editor_skew_mm=editor_skew_limit(rules))


def via_profile(rules):
    """Derive the default and minimum hole and land from the editor's own rule."""
    result = {}
    others = rules.get("config", {}).get("Spacing", {}).get("Other Spacing", {})
    for row in others.values():
        if isinstance(row, dict) and row.get("isSetDefault"):
            unit = {"mm": 1 / 0.0254, "mil": 1}.get(row.get("unit"))
            gap = row.get("form", {}).get("hole2Hole")
            if not unit or type(gap) not in (int, float) or not math.isfinite(gap) or gap <= 0:
                raise ValueError("Unknown hole-to-hole rule")
            result["hole_gap_mil"] = max(result.get("hole_gap_mil", 0), gap * unit)
    sizes = rules.get("config", {}).get("Physics", {}).get("Via Size", {})
    rows = [r for r in sizes.values() if isinstance(r, dict) and r.get("isSetDefault")]
    if len(rows) != 1:
        return result
    row = rows[0]
    factor = {"mil": 1.0, "mm": 1 / 0.0254}.get(row.get("unit"))
    form = row.get("form", {})
    if not factor:
        return result

    def size(tag):
        pair = [form.get("via" + k + "diameter" + tag, 0) for k in ("Outer", "Inner")]
        if not all(type(v) in (int, float) for v in pair):
            raise ValueError("Unknown via size rule")
        return tuple(v * factor for v in pair)

    default, mini, maximum = map(size, ("Default", "Min", "Max"))
    if (
        all(math.isfinite(m) and 0 < a <= b <= m for a, b, m in zip(mini, default, maximum))
        and default[0] > default[1]
        and mini[0] > mini[1]
        and result.get("hole_gap_mil", 0) > 0
    ):
        result["branch_vias"] = list(dict.fromkeys((default, mini)))
        result["via_bounds_mil"] = (mini, maximum)
    return result


def _xy(p):
    return p.x, p.y


def rows(board, dp):
    """Return pads by function, never using refdes, pin numbers or net names."""
    groups = board.nets()
    parts = []
    for net in pair_nets(dp):
        pins = groups.get(net, [])
        count = Counter(p.comp for p in pins)
        if sorted(count.values()) != [1, 2]:
            raise ValueError("Expected one source and two connector contacts per leg")
        (src,) = [p for p in pins if count[p.comp] == 1]
        a, b = sorted((p for p in pins if count[p.comp] == 2), key=lambda p: p.through)
        if not b.through or a.through or src.through or not (src.on("Top") and a.on("Top")):
            raise ValueError("Need a top launch, top contact and plated contact")
        parts.append((src, a, b))
    start, surface, plated = zip(*parts)
    if any(p.comp != q.comp for p, q in (start, surface)) or not {"Top", "Bottom"} <= set(
        allowed_layers(board, dp)
    ):
        raise ValueError("Incompatible mirrored components or layers")
    if not all(p.geometry_exact_on("Top") for p in surface + plated):
        raise ValueError("Missing exact connector copper")
    _axes(surface, plated)
    return start, surface, plated


def _axes(surface, plated):
    along = _add(_xy(surface[1]), _xy(surface[0]), -1)
    across = _add(_xy(plated[1]), _xy(plated[0]), -1)
    i = max(range(8), key=lambda i: _dot(along, T[i]))
    x, y = T[i], T[(i + 2) % 8]
    if abs(_dot(y, along)) > 0.15 or abs(_dot(y, across)) > 0.15 or _dot(x, across) >= 0:
        raise ValueError("Expected reversed parallel rows on a 45 degree grid")
    normal = _dot(_add(_xy(plated[0]), _xy(surface[0]), -1), y)
    if abs(normal) < 0.15:
        raise ValueError("Coincident rows")
    return x, y if normal > 0 else (-y[0], -y[1])


class Trunk(PairMaze):
    """Launch from the source and approach the plated row from the far side."""

    launch_only = False

    def _can_transition(self, state, targets):
        # Cross before taking a detour on the source side. A late crossing
        # can meet the total length target yet leave opposite layer errors.
        if self.launch_only and math.dist(self._center(state), self.origin) > 10 * self.pitch:
            return False
        return super()._can_transition(state, targets)

    def _access(self, pads, finish):
        for state, route, h in super()._access(pads, finish):
            if pads[0].through:
                if state.layer != "Bottom":
                    continue
                center = _add(_xy(pads[0]), _add(_xy(pads[1]), _xy(pads[0]), -1), 0.5)
                out = _add(center, self.origin, -1)
            else:
                out = _add(self.origin, _xy(self.board.comps[pads[0].comp]), -1)
            if _dot(out, T[state.direction]) * (-1 if finish else 1) > 0:
                yield state, route, h


def _extents(p, normal):
    copper = [g for g in p.geometry if g.layer in ("Top", "*")]
    return [(_dot(_add(v, _xy(p), -1), normal), g.radius) for g in copper for v in g.points]


def _fanout(
    surface, plated, x, y, width, gap, size, *, backside=False, balance=False, compact=False, fanout_distance=0.0
):
    """Wrap one rail around its mate on the outer side of the surface row.

    The vias finish in the order of the plated row. Both bottom legs can
    then reach their pins directly. Work in the row's local coordinates.
    """
    diameter, drill = size
    entry, exit_layer = "Top", "Bottom"
    clearance = max(r - q for p in surface for q, r in _extents(p, y))
    if backside:
        # Start from the plated contacts and wrap on the back. Put the
        # holes beyond the *other* row so both surface leads stay direct.
        clearance += _dot(_add(_xy(plated[0]), _xy(surface[0]), -1), y)
        surface, plated = plated, surface
        entry, exit_layer = exit_layer, entry
        x = (-x[0], -x[1])
    a, b = surface
    mid = _add(_xy(a), _add(_xy(b), _xy(a), -1), 0.5)

    def uv(p):
        diff = _add(_xy(p), mid, -1)
        return _dot(diff, x), _dot(diff, y)

    def world(p):
        return _round(_add(_add(mid, x, p[0]), y, p[1]))

    x0, y0 = uv(a)
    x1, y1 = uv(b)
    xp, _ = uv(plated[0])
    height = clearance
    for margin in (0.15, 0.25, 0.4):
        guard = max((diameter + width) / 2 + gap + margin, fanout_distance)
        k = (math.sqrt(2) - 1) * guard
        span = diameter + gap + margin
        # The short arm approaches at 45 degrees. Increase the via pitch
        # until its diagonal also clears the opposite antipad.
        if fanout_distance:
            span = max(span, math.sqrt(2) * fanout_distance - width * 0.55 + 0.01)
        if not k < span < guard + k:
            continue
        for shift in (
            0.0,
            -0.1,
            -0.2,
            0.1,
            -0.4,
            0.25,
            1.0,
            -1.0,
            2.0,
            -2.0,
            -4.0,
            4.0,
            -8.0,
            8.0,
            -12.0,
            12.0,
        ):
            top = -height - gap - diameter / 2 - width * 0.7 + shift
            for offset in (-0.2, 0.0, -0.1, -0.3, 0.3, -0.5, 0.5, -1.0, 1.0, -2.0, 2.0, -4.0, 4.0):
                right = xp + offset
                left = right - span
                if not x0 < left < x1:
                    continue
                ywrap = top + guard + k + x0 - left
                lead = width * 0.55
                direct = top + lead + x1 - left
                if ywrap >= y0 or direct >= y1:
                    continue
                waypoints = [
                    [
                        (x0, y0),
                        (x0, ywrap),
                        (left - guard, top + k),
                        (left - guard, top - k),
                        (left - k, top - guard),
                        (left + k, top - guard),
                        (right, top - guard + span - k),
                        (right, top),
                    ],
                    [(x1, y1), (x1, direct), (left, top + lead), (left, top)],
                ]
                if balance:
                    # Spend spare row depth on the shorter tie. Keep straight
                    # launches at both ends and turn by 45 degrees at a time.
                    # A through pin can start its first bend inside the annulus. Use
                    # that room on the short tie before adding length to the trunk.
                    stem = width * (0.75 if compact else 2)
                    straight = width if compact else stem
                    cap = (2.25 if compact else 1.6) * (gap + width)
                    shift_x = min((y1 - direct - stem - straight) / 2, cap)
                    if shift_x < width:
                        continue
                    waypoints[1] = [
                        (x1, y1),
                        (x1, y1 - stem),
                        (x1 + shift_x, y1 - stem - shift_x),
                        (x1 + shift_x, direct + shift_x),
                        (left, top + lead),
                        (left, top),
                    ]
                lines = []
                vias = []
                for pad, through, path in zip(surface, plated, waypoints):
                    pts = list(map(world, path))
                    vias.append(Via(pad.net, *pts[-1], diameter, drill))
                    lines.extend(_lines(pad.net, entry, width, pts))
                    lines.extend(_lines(pad.net, exit_layer, width, dogleg(pts[-1], _xy(through))))
                yield Route(lines, vias)


def safe_drills(board, added):
    """Check new holes against all drills and the entire through-pad copper envelope."""
    gap = board.source.get("hole_gap_mil", 0.0)
    if not math.isfinite(gap) or gap <= 0:
        raise ValueError("Missing hole-to-hole rule")
    pads = [c for c in explicit_copper(board) if c.kind == "TH Pad"]
    minimum_pad = minimum_hole = math.inf
    bounds = board.source.get("via_bounds_mil")
    for v in added:
        if (
            not 0 < v.drill < v.d
            or not math.isfinite(v.d)
            or (
                bounds
                and not all(
                    lo - 1e-7 <= value <= hi + 1e-7
                    for lo, value, hi in zip(bounds[0], (v.d, v.drill), bounds[1])
                )
            )
        ):
            raise ValueError("Via outside editor dimensions")
        drill = replace(hole(v), radius=v.drill / 2)
        minimum_pad = min(minimum_pad, min((separation(drill, p) for p in pads), default=math.inf))
        if minimum_pad < gap - 1e-7:
            raise ValueError("Hole too close to plated pad")
        for other in board.vias:
            if other is v:
                continue
            minimum_hole = min(minimum_hole, math.dist(_xy(v), _xy(other)) - (other.drill + v.drill) / 2)
            if minimum_hole < gap - 1e-7:
                raise ValueError("Hole-to-hole clearance")
    return dict(
        required_mil=gap,
        checked=len(added),
        drill_to_plated_land_mil=minimum_pad if math.isfinite(minimum_pad) else None,
        drill_to_drill_mil=minimum_hole if math.isfinite(minimum_hole) else None,
    )


def _ties(board, dp, surface, plated, sizes, soft, log, limit):
    x, y = _axes(surface, plated)
    idx = SpacingIndex(board)
    pads = [c for c in explicit_copper(board) if c.net in pair_nets(dp) and c.kind.endswith("Pad")]
    gap = max(dp["gap_mil"], *(board.rules.clearance_of(n) for n in pair_nets(dp)))
    width = dp["width_mil"]
    choices = []
    for size in sizes:
        for sense, backside, balance, compact in (
            (1, False, False, False),
            (-1, False, False, False),
            (1, True, False, False),
            (-1, True, False, False),
            (1, True, True, False),
            (-1, True, True, False),
            (1, True, True, True),
            (-1, True, True, True),
        ):
            if compact and not board.source.get("compact_ties", True):
                continue
            count = len(choices)
            # Leave room for smaller allowed diameters if the opposite
            # face is obstructed for an entire orientation.
            stop = min(limit, log["checks"]["connector"] + 240) if backside else limit
            for route in _fanout(
                surface[::sense],
                plated[::sense],
                (x[0] * sense, x[1] * sense),
                y,
                width,
                gap,
                size,
                backside=backside,
                balance=balance,
                compact=compact,
                # The wrap follows the void for several bends. Prefer full
                # coverage here even with a centreline-only global rule.
                fanout_distance=(size[0] + width) / 2 + idx.plane_guard + 0.001 if idx.plane_guard else 0.0,
            ):
                if log["checks"]["connector"] >= stop:
                    break
                log["checks"]["connector"] += 1
                shapes = []
                hits = set()
                for shape in [hole(v) for v in route.vias] + [trace(s) for s in route.segs]:
                    if not inside(board, shape):
                        break
                    if shape.kind == "Via" and any(
                        separation(shape, p) < 0.1 for p in pads if p.net == shape.net
                    ):
                        break
                    for o in idx.blockers(shape, gap):
                        if o.kind in ("Track", "Via"):
                            log.setdefault("routing_obstacles", Counter())[o.net] += 1
                        if o.kind != "Track" or o.net not in soft:
                            break
                        hits.add(o.net)
                    else:
                        if any(
                            (shape.layer == o.layer or "*" in (shape.layer, o.layer))
                            and o.net != shape.net
                            and separation(shape, o) < idx.required(shape, o, gap) - 1e-7
                            for o in shapes
                        ):
                            break
                        shapes.append(shape)
                        continue
                    break
                else:
                    lengths = [sum(s.length for s in route.segs if s.net == n) for n in pair_nets(dp)]
                    choices.append((lengths[0] - lengths[1], max(lengths), frozenset(hits), route))
                    if len(choices) - count >= 36:
                        break
        if choices:
            break
    log["tie_options"] = len(choices)
    return choices


def validate(board, dp, z):
    q = branch_quality(board, dp, z)
    if q["planar_limit_mm"] is None or q["planar_total_skew_mm"] > q["planar_limit_mm"] + 1e-8:
        raise ValueError("editor planar skew")
    if q["worst_mm"] > q["max_skew_mm"] + 1e-8 or q["unpaired_vias"] or q["uncoupled_mid_mm"]:
        raise ValueError("connector skew or coupling")
    spans = {}
    for key in ("surface", "plated", "tie"):
        legs = [q["paths"][k][key]["transitions"] for k in ("p", "n")]
        expected = ["via", "via"] if key == "surface" else ["via", "pin"]
        if any([t["kind"] for t in leg] != expected for leg in legs):
            raise ValueError("Unexpected mirrored terminal transition")
        if any([step["layers"] for step in leg] != [["Top", "Bottom"], ["Bottom", "Top"]] for leg in legs):
            raise ValueError("Different terminal layer sequence")
        spans[key] = [math.dist(a["xy"], b["xy"]) for a, b in zip(*legs) if a["kind"] == "via"]
        if max(spans[key]) > max(60.0, 4 * board.rules.pitch_of(dp["p"])):
            raise ValueError("Unpaired connector transition")
    return dict(q, via_separations_mil=spans)


def _phase(board, fixed, dp):
    """Slide just the launch pair, keeping the connector tie lengths invariant."""
    names = set(pair_nets(dp))
    seed = replace(
        board, segs=[s for s in board.segs if s.net in names], vias=[v for v in board.vias if v.net in names]
    )
    cfg = board.source.get("spec", {}).get("analysis") or {}
    limit = cfg.get("si_diff_layer_mm", SI_DEFAULTS["si_diff_layer_mm"])
    if len(seed.vias) != 4 or _imbalance(seed, dp["p"]) * 0.0254 <= 0.95 * limit:
        return board, []
    variants = _transition(seed, SpacingIndex(fixed), (0, 1), dp, 8)
    best = min(variants, key=lambda a: (_imbalance(a[0], dp["p"]), a[2]), default=None)
    if not best:
        return board, []
    u, moves, _, _ = best
    return replace(fixed, segs=fixed.segs + u.segs, vias=fixed.vias + u.vias), moves


def _rank_ties(ties, trunk, tolerance, rank):
    """Estimate both signed endpoint errors before committing to a common correction."""
    limit = tolerance / 0.0254

    def score(t):
        # Symmetric transitions cancel. A shared trunk edit changes both
        # endpoints, whereas only the surface row includes the connector tie.
        total = trunk + t[0]
        change = 0.0 if abs(total) <= limit * 0.9 else math.copysign(limit * 0.87, total) - total
        # Avoid trading a small reduction in endpoint skew for a long meander.
        worst = max(abs(trunk + change), abs(total + change))
        return worst + abs(change), rank(t)

    # Keep the phase-prioritized choices as fallbacks if compact ties fail spacing.
    best = sorted(ties, key=score)[:2]
    yield from best
    yield from (t for t in sorted(ties, key=rank)[:4] if t not in best)


def proposals(board, dp, z, anchors, size, tie_sizes, budget, log, soft, growth):
    geometry = replace(board, comps=anchors)
    _, surface, plated = rows(geometry, dp)
    ties = _ties(geometry, dp, surface, plated, tie_sizes, soft, log, min(budget // 5, 4000))
    if not ties:
        log["rejected"]["no matched connector ties"] += 1
        return
    removed = {p.key for p in surface}
    # Keep the connector's front contacts as obstacles on the trunk search.
    comps = {
        r: replace(c, pads=[replace(p, net="") if p.key in removed else p for p in c.pads])
        for r, c in anchors.items()
    }
    trunk = replace(geometry, comps=comps)
    steps = list(
        dict.fromkeys(
            (
                max(math.ceil(1.8 * dp["width_mil"]), 0.55 * (dp["width_mil"] + dp["gap_mil"])),
                max(size[0] / 2, 0.55 * (dp["width_mil"] + dp["gap_mil"])),
                math.ceil(0.66 * (dp["width_mil"] + dp["gap_mil"])),
            )
        )
    )
    for step, launch_only in [(steps[0], True)] + [(s, False) for s in steps]:
        available = budget - sum(log["checks"].values())
        if available <= 0:
            break
        maze = Trunk(
            trunk,
            dp,
            budget=min(available, max(20000, budget // 3)),
            step=step,
            via_limit=1,
            via_size=size,
            compact_vias=True,
        )
        maze.launch_only = launch_only
        paths = list(islice(maze.search(weight=1.9), 6))
        log["checks"]["trunk"] += maze.states
        log.setdefault("routing_obstacles", Counter()).update(maze.routing_obstacles)
        for path, _ in paths:
            signed = sum(s.length * (1 if s.net == dp["p"] else -1) for s in path.segs)

            # Total imbalance alone can conceal opposite errors on the two layers.
            def signed_top(lines):
                return sum(s.length * (1 if s.net == dp["p"] else -1) for s in lines if s.layer == "Top")

            launch = signed_top(path.segs)

            def rank(t):
                delta, longest, hits, tie = t
                top = launch + signed_top(tie.segs)
                total = signed + delta
                return abs(top) + abs(total - top) + abs(total) + abs(delta), longest, len(hits)

            if board.source.get("compact_ties", True):
                candidates = _rank_ties(ties, signed, board.source["editor_skew_mm"], rank)
            else:
                candidates = sorted(ties, key=rank)[:4]
            for _, _, hits, tie in candidates:
                route = Route(path.segs + tie.segs, path.vias + tie.vias)
                try:
                    fixed, paths2 = repack(board, route, hits, z, growth, budget=min(800, budget))
                except ValueError as exc:
                    log["rejected"][str(exc)] += 1
                    continue
                trial = replace(fixed, segs=fixed.segs + route.segs, vias=fixed.vias + route.vias)
                offset = planar_delta(trial, dp)
                tolerance = board.source["editor_skew_mm"]
                extra = dict(
                    via_size_mil=(tie.vias[0].d, tie.vias[0].drill),
                    wrap_layer=tie.segs[0].layer,
                    tie_delta_mm=sum(s.length * (1 if s.net == dp["p"] else -1) for s in tie.segs) * 0.0254,
                    initial_planar_mm=offset,
                    step_mil=step,
                    launch_only=launch_only,
                )
                if abs(offset) <= tolerance * 0.9:
                    yield trial, extra, hits, paths2
                if abs(offset) > tolerance * 0.9:
                    nets = pair_nets(dp)
                    short, long = nets[::-1] if offset > 0 else nets
                    amount = abs(offset) - tolerance * 0.87
                    for tuned, meta in islice(tune_length(trial, short, long, amount), 3):
                        tuned, moves = _phase(tuned, fixed, dp)
                        yield tuned, dict(extra, tuning=meta, phase_moves=moves), hits, paths2
                if tolerance * 0.9 < abs(offset) <= tolerance:
                    yield trial, extra, hits, paths2
