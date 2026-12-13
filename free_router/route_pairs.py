"""Complete open networks or shorten routed pairs as one checked transaction."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import chain, islice, product

from . import (
    branch_route,
    bridge_recovery,
    feed_routes,
    ground_repair,
    ground_routes,
    input_routes,
    layout_relief,
    planar_routes,
    rail_routes,
    series_alignment,
    signal_maze,
    stitch_exchange,
)
from .bundle_job import dogleg
from .control_maze import eligible, protected, repack
from .copper import CopperGraph, _pt_seg_dist, connectivity_report
from .coupled_maze import (
    PairMaze,
    _lines,
    allowed_layers,
    diagonal_entry,
    far_side_entry,
    terminals,
)
from .crossover import CrossoverMaze, detours
from .crossover import supported as crossover_supported
from .dsn import read_dsn
from .elbow_channel import ElbowChannel, elbow_frame
from .fanout_escape import _fixed_lines, _protected, path_changes
from .joint import _neighbours, _pressures, balance
from .model import is_gnd
from .pad_contact import contacts
from .pair_path import channels, validate_z
from .paired_channel import Channel, Route, frame
from .phase import rebalance
from .refine import pair_nets, quality, reasons, splice
from .route_returns import stitch
from .si import SI_DEFAULTS, run_si
from .spacing import SpacingIndex, separation, trace
from .via_contacts import audit
from .via_relief import hole, relocate


def _unroute(board, names):
    return replace(
        board,
        routed=True,
        segs=[s for s in board.segs if s.net not in names],
        vias=[v for v in board.vias if v.net not in names],
    )


def _access_pads(board, jobs, signals=()):
    """Use exact DSN pin origins only for generating routes, not for SI measurement."""
    if not board.source.get("dsn"):
        return board.comps, 0
    parsed = read_dsn(layout_relief.source_text(board))
    terminals = {n: d["width_mil"] for d in jobs for n in pair_nets(d)}
    terminals.update({n: signal_maze.rules(board, n)[0] for n in signals})
    info = list(contacts(parsed, board, {k: k for k in board.layers}))
    counts = Counter(pin["key"] for pin in info)
    # A shell often uses the same pin number for several physical posts.
    # The DSN contact list may collapse them. Never copy one post's
    # geometry over all the others when snapping routes to the DSN grid.
    physical = Counter(p.key for p in board.pads)
    dx, dy = board.source["dsn_to_board_offset"]
    grid = parsed.get("grid_mil")

    def position(v, delta):
        # A rotated pin may be very close to a half grid unit. Round once
        # before the four-decimal wire writer can push it to the wrong node.
        if grid and 0 < grid <= 0.01:
            v = math.floor(v / grid + 0.5) * grid
        return round(v + delta, 5)

    positions = {}
    for pin in info:
        key, net = pin["key"], pin["net"]
        if net not in terminals or counts[key] != 1 or physical[key] != 1 or not pin["radius"]:
            continue
        pad = board.pad(key)
        at = position(pin["xy"][0], dx), position(pin["xy"][1], dy)
        dist = math.dist(at, (pad.x, pad.y))
        # A wide switched supply can exceed the narrow pad dimension. Build
        # its full-width copper at the actual DSN centre and check it there.
        # This is a fresh route, never a shift of an existing landing.
        inlet = (
            board.source.get("spec", {}).get("net_rules", {}).get(net, {}).get("connector_escape_widths", {})
        )
        margin = 0 if net in signals and (not pad.through or key in inlet) else terminals[net] / 2
        if dist <= 0.1 and min(pin["radius"].values()) > dist + margin + 0.01:
            positions[key] = replace(pad, x=at[0], y=at[1])
    return {k: replace(c, pads=[positions.get(p.key, p) for p in c.pads]) for k, c in board.comps.items()}, len(
        positions
    )


def _open(board):
    result = connectivity_report(board, CopperGraph(board))
    names = {v["net"] for issues in result.values() for v in issues}
    return names, result


def _ready(series, remaining):
    return [row for row in series if not set(row["positive_nets"]) & remaining]


def _short(board, d):
    # Only free the pitch inside the declared terminal breakout regions.
    start, end = terminals(board, d)
    radius = {**SI_DEFAULTS, **(board.source.get("spec", {}).get("analysis") or {})}["si_breakout_mil"]
    paths = []
    for p, q in zip(start, end):
        a, b = (p.x, p.y), (q.x, q.y)
        if math.dist(a, b) > 2 * radius:
            return
        paths.append([dogleg(a, b), dogleg(b, a)[::-1]])
    for layer in allowed_layers(board, d):
        if not all(p.on(layer) for p in start + end):
            continue
        for a, b in product(*paths):
            yield Route(_lines(d["p"], layer, d["width_mil"], a) + _lines(d["n"], layer, d["width_mil"], b), [])


def _blocked_edit(before, after, names):
    for n in names:
        if any(before.vias[i] != after.vias[i] for i in _protected(before, n)):
            return True
        if any(before.segs[i] != after.segs[i] for i in _fixed_lines(before, n)):
            return True
    return False


def _exchanges(maze, log, stage="crossover"):
    routes = maze.ranked()
    log["checks"][stage] = maze.states
    log[stage + "_stats"] = maze.stats
    log.setdefault("crossover_obstacles", Counter()).update(maze.routing_obstacles)
    return routes


def _choices(board, d, si, z, soft, locked, budget, via_limit, size, growth, log, anchors, fixed_returns=()):
    geometry = replace(board, comps=anchors)
    for path in _short(geometry, d):
        yield "terminal", board, path, [], []
    # Parametric paired crossings use the surrounding bus and connector row.
    # No prior target tracks, SES or launch positions are available here.
    used = 0
    if via_limit >= 2 and size and {"Top", "Bottom"} <= set(allowed_layers(board, d)):
        through = any(p.through for p in board.pads if p.net in pair_nets(d))
        topology = Channel if through else ElbowChannel
        label = "crossing" if through else "elbow"
        try:
            c = topology(geometry, d, max(1, budget // 4), via=size, locked=locked)
        except ValueError:
            c = None
        if c is not None:
            if fixed_returns:
                protected_ids = {i for i, v in enumerate(c.rest.vias) if (v.net, v.x, v.y) in fixed_returns}
                c.soft = {k: i for k, i in c.soft.items() if i not in protected_ids}
            for r, h in islice(c.proposals(), 16):
                log["checks"][label] = c.states
                if not h:
                    yield label, board, r, [], []
                    continue
                active = replace(board, segs=board.segs + r.segs, vias=board.vias + r.vias)
                changed, moves = relocate(active, h, locked, *_pressures(si, pair_nets(d), r.vias))
                if changed is None or _blocked_edit(active, changed, {m["net"] for m in moves}):
                    log["rejected"]["fixed or immovable obstacle"] += 1
                    continue
                try:
                    nearby = _neighbours(board, changed, moves, z)
                except ValueError as e:
                    log["rejected"][str(e)] += 1
                    continue
                yield label, _unroute(changed, set(pair_nets(d))), r, moves, nearby
            used = c.states
            log["checks"][label] = used
            log["channel_obstacles"] = c.obstacles.most_common(16)
            log["channel_stats"] = c.stats
    diagonal = diagonal_entry(geometry, d)
    wrapped = far_side_entry(geometry, d)
    if wrapped and size and via_limit and budget - used >= 10000 and crossover_supported(geometry, d):
        # Approach the near face through the plated pins. Prefer a single
        # transition when the ordinary tracks are pending. If the opposite
        # layer is already busy, also search for a paired return to the face.
        via_count = min(via_limit, 2 if soft or log.get("deferred") else 1)
        maze = CrossoverMaze(
            geometry,
            d,
            budget=min(5000, (budget - used) // (16 if via_count > 1 else 24)),
            via_size=size,
            via_limit=via_count,
        )
        for route, _ in _exchanges(maze, log):
            yield "crossover", board, route, [], []
        used += maze.states
    if budget - used >= 6000 and (wrapped or diagonal):
        # Search outwards from the back of the connector first. Register the
        # coarse grid at the fine-pitch IC. Try a single-layer path before
        # spending the remaining budget on via sites and soft obstacles.
        step = max(0.66 * (d["width_mil"] + d["gap_mil"]), math.floor(2 * d["width_mil"]))
        available = budget - used
        modes = [(0, 0.75, False, step, 1.35)]
        if diagonal:
            modes = [(via_limit, 0.6, False, step, 1.65)]
        elif via_limit and size and available >= 16000:
            coarse = max(step, math.ceil(d["width_mil"] + d["gap_mil"]))
            if log.get("deferred"):
                modes = [(via_limit, 0.25, True, coarse, 1.8), (via_limit, 0.57, False, step, 1.65)]
            elif available >= 140000:
                # A pitch-sized grid can clear via walls missed by the finer
                # grid. Reserve an independent budget and keep both launches.
                modes = [
                    (0, 0.28, False, step, 1.35),
                    (via_limit, 0.46, True, coarse, 1.8),
                    (via_limit, 0.16, True, step, 1.65),
                ]
            else:
                modes = [(0, 0.53, False, step, 1.35), (via_limit, 0.37, True, coarse, 1.8)]
        obstacles, blockers = Counter(), Counter()
        for count, fraction, compensate, grid, weight in modes:
            maze = PairMaze(
                geometry,
                d,
                budget=int(fraction * available),
                via_limit=count,
                via_size=size,
                step=grid,
                compact_vias=grid != step,
            )
            stage = "diagonal" if diagonal else ("reverse_vias" if count else "reverse")
            if grid != step:
                stage += "_coarse"
            previous = log["checks"].get(stage, 0)
            for route, _ in islice(
                maze.search(reverse=True, weight=weight, compensate=compensate, diagonal=diagonal),
                12,
            ):
                log["checks"][stage] = previous + maze.states
                yield stage, board, route, [], []
            used += maze.states
            log["checks"][stage] = previous + maze.states
            obstacles.update(maze.obstacles)
            blockers.update(maze.routing_obstacles)
        log["reverse_obstacles"] = obstacles.most_common(12)
        log["reverse_routing_obstacles"] = blockers
    # Include stitches near either endpoint and those obstructing the
    # direct corridor. A via is moved only after both rails have been placed.
    pins = [(p.x, p.y) for p in board.pads if p.net in pair_nets(d)]
    radius = 12 * (d["width_mil"] + d["gap_mil"])
    midpoints = [((p.x + q.x) / 2, (p.y + q.y) / 2) for p, q in terminals(board, d)]

    def near(row):
        if any(math.dist(row["xy"], p) < radius for p in pins):
            return True
        via = board.vias[row["index"]]
        clearance = max(
            board.rules.clearance_of(via.net),
            board.source.get("editor_gaps", {}).get(("Via", "Track"), 0),
            *(board.rules.clearance_of(n) for n in pair_nets(d)),
        )
        strip = d["width_mil"] + d["gap_mil"] / 2 + via.d / 2 + clearance
        return _pt_seg_dist(*row["xy"], *midpoints[0], *midpoints[1])[0] <= strip

    frozen = {i for n in board.planes if is_gnd(n) for i in _protected(board, n)}
    movable = [
        a["index"]
        for a in audit(board)["contacts"]
        if is_gnd(a["net"])
        and a["net"] not in locked
        and (a["net"], *a["xy"]) not in fixed_returns
        and a["index"] not in frozen
        and not a["pads"]
        and not a["traces"]
        and len(set(board.planes.get(a["net"], ()))) >= 2
        and near(a)
    ]

    def alternatives():
        available = budget - used
        # If both fixed searches failed, reopen the exchange with the
        # same movable copper as the general maze. Preserve the hit set
        # until the displaced chains have been jointly rebuilt.
        observed = log.get("crossover_obstacles", {})
        movable_nets = {board.vias[i].net for i in movable}
        if available >= 1500 and (soft | movable_nets).intersection(observed):
            retry = CrossoverMaze(
                geometry,
                d,
                budget=min(6000, available // 3),
                via_size=size,
                via_limit=min(2, via_limit),
                soft=soft,
                movable=movable,
            )
            for route, hits in _exchanges(retry, log, "crossover_retry"):
                if hits:
                    yield "crossover_retry", route, hits
            available -= retry.states
        maze = PairMaze(
            geometry, d, budget=available, soft=soft, movable=movable, via_limit=via_limit, via_size=size
        )
        steps = [maze.step]
        if not maze.via_limit and available >= 6000:
            # Try distinct grid phases within the same total geometry budget.
            # A nominally finer lattice need not contain a coarser solution.
            steps += [
                s for s in (math.ceil(maze.pitch / 2), math.ceil(maze.step)) if abs(s - maze.step) > 0.001
            ]
        elif maze.via_limit and available >= 60000:
            # A grid derived from via geometry samples different paired landing
            # sites from the trace-pitch grid without changing either clearance.
            alternate = max(maze.pitch / 2, maze.via[0] / 2)
            if abs(alternate - maze.step) > 0.001:
                steps.append(alternate)
            if not any(p.through for p in maze.end) and math.ceil(maze.step) not in steps:
                steps.append(math.ceil(maze.step))
        blockers, obstacles, stats = Counter(), Counter(), Counter()
        spent = 0
        for i, step in enumerate(steps):
            limit = (available - spent) // (len(steps) - i)
            if not i and len(steps) > 1:
                limit = max(limit, min(24000 if not maze.via_limit else 48000, int(available * 0.6)))
            if i == 0:
                maze.limit = limit
            else:
                maze = PairMaze(
                    geometry,
                    d,
                    budget=limit,
                    soft=soft,
                    movable=movable,
                    via_limit=via_limit,
                    via_size=size,
                    step=step,
                )
            record = dict(step_mil=step, limit=limit)
            log.setdefault("grids", []).append(record)
            for route, hits in islice(maze.search(), 48):
                record["checks"] = maze.states
                log["checks"]["maze"] = spent + maze.states
                yield "maze", route, hits
            record["checks"] = maze.states
            spent += maze.states
            blockers.update(maze.routing_obstacles)
            obstacles.update(maze.obstacles)
            stats.update(maze.stats)
        log["checks"]["maze"] = spent
        log["search"] = stats
        log["obstacles"] = obstacles.most_common(10)
        log["routing_obstacles"] = blockers

    displaced = Counter()
    for stage, route, obstacles in alternatives():
        holes = {i for i in obstacles if isinstance(i, int)}
        names = obstacles - holes
        base, shifts = board, []
        if holes:
            active = replace(board, segs=board.segs + route.segs, vias=board.vias + route.vias)
            needs = (
                _pressures(si, pair_nets(d), route.vias)
                if si.get("enabled")
                else ([(v.x, v.y) for v in route.vias], SI_DEFAULTS["si_return_via_mil"])
            )
            changed, shifts = relocate(active, holes, locked, *needs)
            if changed is None:
                log["rejected"]["no safe ground shift"] += 1
                continue
            base = _unroute(changed, set(pair_nets(d)))
        if names:
            if displaced[stage] >= 6:
                continue
            displaced[stage] += 1
        try:
            fixed, paths = repack(base, route, names, z, growth, budget=min(800, budget))
        except ValueError as exc:
            log["rejected"][str(exc)] += 1
            continue
        yield stage, fixed, route, shifts + [dict(net=n, reason="reroute") for n in sorted(names)], paths


def _check_quality(q, limit):
    path = q["path"]
    if (
        not path["symmetric"]
        or q["unpaired_vias"]
        or any(x > q["via_limit_mil"] for x in path["via_separations_mil"])
    ):
        raise ValueError("asymmetric transitions")
    if path["skew_mm"] > q["max_skew_mm"] + 1e-9:
        raise ValueError("skew")
    if q["layer_mismatch_mm"] > limit or q["uncoupled_mid_mm"] > 2:
        raise ValueError("coupling")


def _check_si(previous, current, nets):
    old = {(i["kind"], tuple(sorted(i["nets"]))): i["severity"] for i in previous.get("issues", ())}
    for issue in current["issues"]:
        k = issue["kind"], tuple(sorted(issue["nets"]))
        if set(issue["nets"]) & nets or issue["severity"] > old.get(k, -1) + 1e-8:
            raise ValueError(issue["kind"])
    if any(item["missing"] and item["net"] in nets for item in current["return_paths"]):
        raise ValueError("missing return")
    keys = (
        "si_return_missing",
        "si_stub_mm",
        "si_via_stubs",
        "si_split_crit",
        "si_slot_crit",
        "si_noref_crit_mm",
    )
    if any(current["metrics"][k] > (previous.get("metrics") or {}).get(k, 0) for k in keys):
        raise ValueError("reference, stubs or return regression")


def _local_corner(a, b, lines):
    # The copper at two consecutive bends naturally overlaps when the
    # intervening 45 degree bevel is shorter than the trace width.
    for bridge in lines:
        if bridge in (a, b) or bridge.layer not in (a.layer, b.layer):
            continue
        for x, y in (bridge.points, bridge.points[::-1]):
            if x not in a.points or y not in b.points:
                continue
            for outer, p, q in ((a, x, y), (b, y, x)):
                if len(outer.points) == 1:
                    continue
                end = next(pt for pt in outer.points if pt != p)
                if (p[0] - end[0]) * (q[0] - p[0]) + (p[1] - end[1]) * (q[1] - p[1]) < -1e-6:
                    break
            else:
                return True
    return False


def _check_copper(board, names, *, branched=False):
    # splice checks other-net clearance and the graph chain. Reject nonlocal
    # electrical shortcuts where a folded leg hits its own body or via.
    for n in names:
        lines = [trace(s) for s in board.segs if s.net == n]
        vias = [hole(v) for v in board.vias if v.net == n]
        for i, a in enumerate(lines + vias):
            for b in (lines + vias)[:i]:
                if a.layer != b.layer and "*" not in (a.layer, b.layer):
                    continue
                if (
                    not set(a.points) & set(b.points)
                    and separation(a, b) < 1e-7
                    and not _local_corner(a, b, lines)
                ):
                    raise ValueError("same-net shortcut")
    if any(
        row["pads"] or len(row["layers"]) < 2 or (not branched and len(row["layers"]) != 2)
        for row in audit(board)["contacts"]
        if row["net"] in names
    ):
        raise ValueError("via pad contact or unexpected landing")


def _solutions(
    board,
    d,
    z,
    series,
    remaining,
    soft,
    locked,
    budget,
    via_limit,
    sizes,
    growth,
    log,
    fixed_returns,
    anchors,
    prior,
    *,
    shortcut_baseline=None,
    surface_step=None,
):
    shorten = shortcut_baseline is not None
    previous = run_si(board) if not shorten else shortcut_baseline
    size = next(iter(sizes)) if len(sizes) == 1 else None
    names = set(pair_nets(d))
    existing = previous.get("config", SI_DEFAULTS)
    if log.get("mirrored"):
        if (
            not size
            or via_limit < 2
            or not board.source.get("editor_skew_mm")
            or not board.source.get("hole_gap_mil")
            or not board.source.get("branch_vias")
        ):
            log["rejected"]["Need via dimensions, two transitions, hole and skew rules"] += 1
            return
        for routed, tune, hits, paths in branch_route.proposals(
            board, d, z, anchors, size, log["tie_sizes"], budget, log, soft, growth
        ):
            log["proposals"] += 1
            try:
                after = branch_route.validate(routed, d, z)
                if after["layer_mismatch_mm"] > existing["si_diff_layer_mm"]:
                    raise ValueError("connector layer mismatch")
                idx = SpacingIndex(routed)
                shapes = [trace(s) for s in routed.segs if s.net in names] + [
                    hole(v) for v in routed.vias if v.net in names
                ]
                if any(idx.blocker(s, d["gap_mil"]) for s in shapes):
                    raise ValueError("connector spacing")
                _check_copper(routed, names)
                if _open(routed)[0] - remaining:
                    raise ValueError("connector connectivity")
                routed, result, stitches = stitch(routed, run_si(routed), names, locked, size)
                branch_route.safe_drills(routed, routed.vias[len(board.vias) :])
                _check_si(previous, result, names)
                if not result["metrics"]["planes"]:
                    raise ValueError("no reference plane")
                yield (
                    routed,
                    dict(
                        name=d["name"],
                        nets=list(pair_nets(d)),
                        strategy="mirrored",
                        after=after,
                        tune=tune,
                        moves=[dict(net=n, reason="reroute") for n in sorted(hits)] + stitches,
                        neighbour_paths=paths,
                        checks=dict(log["checks"]),
                    ),
                )
            except ValueError as exc:
                log["rejected"][str(exc)] += 1
        return
    if prior:
        via_limit = min(via_limit, prior["path"]["p"]["vias"], prior["path"]["n"]["vias"])
    if surface_step is not None:
        # A planar exchange has a fixed pair of terminals and no movable
        # copper. Keep its grid independent from the via-search heuristics.
        maze = PairMaze(replace(board, comps=anchors), d, budget=budget, via_limit=0, step=surface_step)

        def surface():
            for route, _ in islice(maze.search(), 8):
                log["checks"]["surface"] = maze.states
                yield "surface", board, route, [], []
            log["checks"]["surface"] = maze.states

        proposals = surface()
    elif shorten:
        maze = CrossoverMaze(
            replace(board, comps=anchors), d, budget=budget, via_size=size, via_limit=min(2, via_limit)
        )
        proposals = (("crossover", board, path, [], []) for path, _ in _exchanges(maze, log))
    else:
        proposals = _choices(
            board, d, previous, z, soft, locked, budget, via_limit, size, growth, log, anchors, fixed_returns
        )
    for method, fixed, path, moves, others in proposals:
        log["proposals"] += 1
        try:
            seed = replace(fixed, segs=path.segs, vias=path.vias)
            seed, resized = splice(fixed, seed, d, via_sizes=sizes)
            if resized:
                raise ValueError("unexpected resizing")
            for tuned, tune in islice(balance(seed, d, z), 1 if shorten else 8):
                try:
                    routed, _ = splice(fixed, tuned, d, via_sizes=sizes)
                    q = quality(routed, d, z)
                    if shorten:
                        if q["layer_mismatch_mm"] > prior["layer_mismatch_mm"] and not q["uncoupled_mid_mm"]:
                            adjusted, details = rebalance(
                                routed, d, z, series, before=q, si=run_si(routed), growth=0
                            )
                            if adjusted is not None:
                                routed = adjusted
                                q = quality(routed, d, z)
                                tune = dict(tune, phase_moves=details["moves"])
                        if any(q["path"][k]["mm"] >= prior["path"][k]["mm"] - 1e-6 for k in ("p", "n")):
                            raise ValueError("no length gain on both legs")
                    _check_quality(q, existing["si_diff_layer_mm"])
                    if prior is not None:
                        rejected = set(reasons(prior, q, growth)) - {"no_gain"}
                        if rejected:
                            raise ValueError("blocking pair regression: " + ",".join(sorted(rejected)))
                    chain = channels(routed, _ready(series, remaining), z)
                    if any(not row["accepted"] for row in chain):
                        raise ValueError("channel skew")
                    _check_copper(routed, names)
                    opened, _ = _open(routed)
                    if opened - remaining:
                        raise ValueError("connectivity")
                    result, stitches = run_si(routed), []
                    if not shorten:
                        routed, result, stitches = stitch(routed, result, names, locked, size)
                    _check_si(previous, result, names)
                    if path.vias and not result["metrics"]["planes"]:
                        raise ValueError("no reference plane")
                    yield (
                        routed,
                        dict(
                            name=d["name"],
                            nets=list(pair_nets(d)),
                            strategy=method,
                            after=q,
                            tune=tune,
                            moves=moves + stitches,
                            neighbour_paths=others,
                            checks=dict(log["checks"]),
                        ),
                    )
                    break
                except ValueError as e:
                    log["rejected"][str(e)] += 1
            else:
                log["rejected"]["no passing tuning"] += 1
        except ValueError as e:
            log["rejected"][str(e)] += 1


def _shorten(board, z, series, locked, sizes, via_limit, budget, report):
    """Revisit detours on complete input, keeping every other net fixed."""
    if len(sizes) != 1 or not via_limit:
        report["reason"] = "Shortening requires one permitted through-via size"
        return None, report
    excluded = set(locked) | protected(board)
    candidates = detours(board, z, excluded)
    anchors, report["dsn_anchors"] = _access_pads(board, [d for _, d, _ in candidates])
    report.update(
        targets=[], signal_targets=[], displaced_pairs={}, control_paths=[], ripped_up=dict(lines=0, vias=0)
    )
    current = board
    si = run_si(current)
    for excess, d, prior in candidates:
        names = set(pair_nets(d))
        log = dict(name=d["name"], checks=Counter(), proposals=0, rejected=Counter(), excess_mm=excess)
        report["searches"].append(log)
        rest = _unroute(current, names)
        solutions = _solutions(
            rest,
            d,
            z,
            series,
            set(),
            set(),
            excluded,
            budget,
            via_limit,
            sizes,
            0,
            log,
            (),
            anchors,
            prior,
            shortcut_baseline=si,
        )
        for candidate, details in solutions:
            report["displaced_pairs"][d["name"]] = prior
            report["targets"].append(d["name"])
            report["pairs"].append(details)
            report["ripped_up"]["lines"] += len(current.segs) - len(rest.segs)
            report["ripped_up"]["vias"] += len(current.vias) - len(rest.vias)
            current = candidate
            si = run_si(current)
            break
    if not report["pairs"]:
        report["reason"] = "No shorter admissible paired path within budget"
        return None, report
    report.update(
        accepted=True,
        after=_open(current)[1],
        channels=channels(current, series, z),
        metrics=si["metrics"],
        issues=si["issues"],
        return_paths=si["return_paths"],
    )
    return current, report


def _defer_returns(board, details, grounds):
    """Release only the provisional return vias created by this proposal."""
    sites = {
        (m["net"], *m["after"]) for m in details["moves"] if m["reason"] == "stitch" and m["net"] in grounds
    }
    if not sites:
        return board, details
    keep = [v for v in board.vias if (v.net, v.x, v.y) not in sites]
    if len(keep) + len(sites) != len(board.vias):
        raise ValueError("Ambiguous provisional return sites")
    moves = [m for m in details["moves"] if m["reason"] != "stitch" or m["net"] not in grounds]
    return replace(board, vias=keep), dict(details, moves=moves, provisional_returns=len(sites))


def _pack_returns(board, details, locked, size):
    """Fit shared returns against all committed trunks, one pair per local set cover."""
    routed = {row["name"]: row for row in details}
    si = run_si(board)
    for d in board.diff_pairs:
        if d["name"] not in routed:
            continue
        row = routed[d["name"]]
        board, si, moves = stitch(board, si, set(pair_nets(d)), locked, size)
        routed[d["name"]] = dict(row, moves=row["moves"] + moves)
    targets = {net for r in details for net in r["nets"]}
    if any(p["missing"] and p["net"] in targets for p in si["return_paths"]):
        raise ValueError("Missing shared return")
    return board, [routed[r["name"]] for r in details]


def _via_sizes(board, via_size):
    if via_size:
        diameter, drill = via_size
        if not 0 < drill < diameter or not math.isfinite(diameter):
            raise ValueError("Invalid via dimensions")
        return {tuple(via_size)}
    sizes = {(v.d, v.drill) for v in board.vias}
    variants = board.source.get("branch_vias", ())
    if len(sizes) != 1 and variants and sizes <= set(variants):
        return {variants[0]}
    return sizes


def _attempt(
    board,
    z,
    series,
    release,
    *,
    budget,
    locked,
    growth,
    via_limit,
    via_size,
    backtracks,
    allow_controls,
    signal_retries,
    stitch_exchange_enabled=True,
    stitch_limit=3,
    selective_retry=True,
    path_retry=True,
    original=None,
    prefix=(),
    deferred=(),
    prefixes=None,
    probe_bridges=None,
    shorten=False,
):
    validate_z(board, z)
    if (
        not 1 <= budget <= 1000000
        or not 0 <= backtracks <= 32
        or not 0 <= signal_retries <= 12
        or not 0 <= growth <= 1
        or not 0 <= via_limit <= 6
        or board.arcs
        or any(s.arc >= 0 for s in board.segs)
    ):
        raise ValueError("Invalid budget, growth, via count or arc track")
    sizes = _via_sizes(board, via_size)
    variants = board.source.get("branch_vias", ())
    baseline = board if original is None else original
    opened, before = _open(baseline)
    report = dict(
        schema="pair-route/v1",
        accepted=False,
        before=before,
        searches=[],
        backtracks=0,
        pairs=[],
        signals=[],
        signal_searches=[],
        escapes=[],
        rejected=Counter(),
        placements=[],
    )
    jobs = []
    targets = set()
    identifiers = set()
    prior = {}
    branches = set()
    net_pads = board.nets()
    for d in board.diff_pairs:
        names = set(pair_nets(d))
        if len(names) != 2 or names & targets or not d.get("name") or d["name"] in identifiers:
            raise ValueError("Expected unique pair names and net assignments")
        identifiers.add(d["name"])
        targets.update(names)
        if not names & opened and d["name"] not in release:
            continue
        if names & (set(locked) | protected(board)):
            raise ValueError("Locked or protected target " + d["name"])
        if all(len(net_pads.get(n, ())) == 3 for n in names):
            if any(s.net in names for s in board.segs + board.vias):
                raise ValueError("Mirrored pair requires both legs entirely open")
            start, _, end = branch_route.rows(board, d)
            branches.add(d["name"])
        else:
            start, end = terminals(board, d)
        if d["name"] in release and not names & opened:
            prior[d["name"]] = quality(baseline, d, z)
        if not all(math.isfinite(d[k]) and d[k] > 0 for k in ("gap_mil", "width_mil")):
            raise ValueError("Positive pair width and gap required")
        jobs.append((max(math.dist((p.x, p.y), (q.x, q.y)) for p, q in zip(start, end)), d))
    signals = opened - targets
    grounds = ground_routes.infer(board, signals, locked) if allow_controls else {}
    signals -= set(grounds)
    report["ground_targets"] = grounds
    if shorten:
        if opened:
            raise ValueError("Shortening requires a completely connected input board")
        return _shorten(board, z, series, locked, sizes, via_limit, budget, report)
    ordinary = eligible(board, locked) if allow_controls else set()
    planar = planar_routes.infer(board, signals - ordinary, locked) if allow_controls else {}
    feeds = feed_routes.infer(board, signals - ordinary - set(planar), locked) if allow_controls else {}
    rails = (
        rail_routes.infer(board, signals - ordinary - set(planar) - set(feeds), locked)
        if allow_controls
        else {}
    )
    unsupported = signals - ordinary - set(planar) - set(feeds) - set(rails)
    distribution = input_routes.infer(board, unsupported, locked) if allow_controls else {}
    unsupported -= set(distribution)
    if unsupported:
        report.update(reason="Unsupported or locked open nets", unhandled=sorted(unsupported))
        return None, report
    if not jobs and not signals and not grounds:
        report["reason"] = "No open nets"
        return None, report
    ordered = [d for _, d in sorted(jobs, key=lambda item: (-item[0], item[1]["name"]))]
    if prior and board.source.get("pair_reference_gap") and via_limit >= 2:
        # On a constrained rip-up retry reserve the launch and exit sites of
        # reverse-order connector pairs before the newly released bus moves.
        def needs_wrap(pair):
            try:
                frame(board, pair)
                return True
            except ValueError:
                return False

        ordered.sort(key=lambda pair: not needs_wrap(pair))
    # Preserve successful launches on retry. A solved pair can itself
    # supply the transverse band used by the connector crossing search.
    if prefix:
        rank = {name: index for index, name in enumerate(prefix)}
        ordered.sort(key=lambda pair: rank.get(pair["name"], len(rank)))
    if via_limit >= 2:
        # A staggered turn can fit very few via sites. Its transverse rail
        # also locates the return corridor of an adjacent wrapped connector.
        def needs_elbow(pair):
            try:
                elbow_frame(board, pair)
                return True
            except ValueError:
                return False

        ordered.sort(key=lambda pair: 0 if needs_elbow(pair) else (1 if diagonal_entry(board, pair) else 2))
    if deferred:
        ordered.sort(key=lambda pair: pair["name"] in deferred)
    if branches:
        # The reversed point-to-point pair sharing a mirrored connector
        # needs its return before ordinary routes occupy the via band.
        # Keep leading transverse routes, whose copper locates that band.
        connectors = {branch_route.rows(board, d)[1][0].comp for d in ordered if d["name"] in branches}
        mirrored = [d for d in ordered if d["name"] in branches]
        trunk = [d for d in ordered if d["name"] not in branches]
        shared = [
            d
            for d in trunk
            if d["name"] not in deferred
            and far_side_entry(board, d)
            and terminals(board, d)[1][0].comp in connectors
        ]
        if shared:
            first = next(
                (
                    i
                    for i, d in enumerate(trunk)
                    if d["name"] in deferred
                    or not (
                        far_side_entry(board, d)
                        or diagonal_entry(board, d)
                        or (via_limit >= 2 and needs_elbow(d))
                    )
                ),
                len(trunk),
            )
            trunk = (
                [d for d in trunk[:first] if d not in shared]
                + shared
                + [d for d in trunk[first:] if d not in shared]
            )
        ordered = trunk + mirrored
    affected = {n for d in ordered for n in pair_nets(d)} | signals
    initial = _unroute(board, affected)
    anchors, report["dsn_anchors"] = _access_pads(board, ordered, signals | set(grounds))
    if _open(initial)[0] - affected - set(grounds):
        raise ValueError("Net removal disconnected other copper")
    soft = ordinary - signals
    report["targets"] = [d["name"] for d in ordered]
    report["signal_targets"] = sorted(signals)
    report["planar_targets"] = planar
    report["feed_targets"] = feeds
    report["rail_targets"] = rails
    report["distribution_targets"] = distribution
    early = {n: top for n, top in rails.items() if top["pin_escape_widths"]}
    late = {n: top for n, top in rails.items() if n not in early}
    # A wide switched feed must not close the capacitor-side exit of a
    # differential pair. Build these trees before filling ordinary signals.
    report["late_feeds"] = sorted(feeds)
    report["feed_reservations"] = []
    size = next(iter(sizes)) if len(sizes) == 1 else None
    signals = signals - set(planar) - set(feeds) - set(rails) - set(distribution)
    report["displaced_pairs"] = prior
    report["ripped_up"] = {
        "lines": len(board.segs) - len(initial.segs),
        "vias": len(board.vias) - len(initial.vias),
    }

    stalled = None

    def search(current, pending, accepted):
        nonlocal stalled
        if not pending:
            try:
                completed = []
                # Drop temporary escape obstacles before routing actual copper.
                current = replace(current, source=initial.source)
                current = input_routes.reserve(current, distribution, inlet_groups, z, size, budget)
                if grounds:
                    current, accepted = _pack_returns(current, accepted, set(locked) | affected, size)
                current, wide = feed_routes.complete(
                    current, feeds, anchors, z, size, via_limit, budget, report, _check_copper
                )
                report["bias_reservations"] = []
                if distribution and rails:
                    current = signal_maze.reserve_bias_paths(
                        current, anchors, signals, rails, budget, report["bias_reservations"]
                    )
                current, groups = rail_routes.prepare(
                    current, late, anchors, z, size, via_limit, budget, report
                )
                priority = rails
                if grounds and len(rails) > 1:
                    # After the dense core launches are reserved, give the
                    # rail with the most unserved leaves first use of space.
                    prepared = early_groups | groups

                    def leaves(name):
                        item = rails[name]
                        connected = (
                            set(item["bypasses"])
                            | set(item["bypasses"].values())
                            | set(item["bank"])
                            | {item["source"]}
                        )
                        return -len(set(prepared[name]["pins"]) - connected)

                    priority = {n: rails[n] for n in sorted(rails, key=leaves)}
                    report["rail_order"] = list(priority)
                try:
                    current, branches_supply = rail_routes.complete(
                        current, priority, early_groups | groups, z, size, via_limit, budget, _check_copper
                    )
                except ValueError as exc:
                    if not grounds or len(priority) < 2 or not str(exc).startswith("Disconnected"):
                        raise
                    report["rail_retry"] = dict(order=list(priority), reason=str(exc))
                    priority = dict(reversed(priority.items()))
                    report["rail_order"] = list(priority)
                    current, branches_supply = rail_routes.complete(
                        current, priority, early_groups | groups, z, size, via_limit, budget, _check_copper
                    )
                current = replace(current, source=initial.source)
                current, inputs = input_routes.complete(
                    current, distribution, inlet_groups, z, size, via_limit, budget, _check_copper
                )
                current, reservations = ground_routes.reserve(
                    current, grounds, ground_groups, anchors, size, budget
                )
                if signals:
                    exchange = None
                    if stitch_exchange_enabled and grounds and size and accepted:
                        exchange = stitch_exchange.Exchange(
                            accepted, grounds, set(locked) | affected, budget, _pack_returns, stitch_limit
                        )
                    current, completed = signal_maze.complete(
                        current,
                        board,
                        signals,
                        z,
                        anchors,
                        size=size,
                        alternatives=() if via_size else variants,
                        via_limit=via_limit,
                        budget=budget,
                        retries=signal_retries,
                        growth=growth,
                        report=report,
                        verify=_check_copper,
                        exchange=exchange,
                        selective=selective_retry,
                        path_retry=path_retry,
                    )
                    if exchange and any("stitch_exchange" in row for row in completed):
                        accepted = exchange.revised
                current, branches_supply = rail_routes.widen(
                    current,
                    branches_supply,
                    early_groups | groups,
                    z,
                    size,
                    via_limit,
                    budget,
                    growth,
                    _check_copper,
                )
                current, branches_supply = rail_routes.reinforce(
                    current, branches_supply, early_groups | groups, z, budget
                )
                current, inputs = rail_routes.reinforce(current, inputs, inlet_groups, z, budget)
                if distribution:
                    _check_copper(current, set(distribution), branched=True)
                repairs = []

                def recover_ground(candidate, name, pending_pads, log):
                    if not (completed and signal_retries and selective_retry and path_retry):
                        return None
                    fixed = set(locked) | {n for item in repairs for n in item["order"]}
                    result = ground_repair.recover(
                        candidate,
                        name,
                        pending_pads,
                        log,
                        original=board,
                        rows=completed,
                        locked=fixed,
                        anchors=anchors,
                        size=size,
                        budget=budget,
                        z=z,
                        growth=growth,
                        verify=_check_copper,
                    )
                    if result is None:
                        return None
                    rebuilt, changes, detail, proof = result
                    completed[:] = [changes.get(row["net"], row) for row in completed]
                    repairs.append(proof)
                    return rebuilt, detail

                current = ground_routes.complete(
                    current, grounds, reservations, anchors, size, budget, repair=recover_ground
                )
                status, graph = _open(current)
                if status:
                    raise ValueError("final connectivity")
                if branches or (
                    (feeds or signals or rails or distribution or grounds)
                    and current.source.get("hole_gap_mil")
                ):
                    # Recheck after refilling ordinary signals and moving ground vias.
                    report["drill_check"] = branch_route.safe_drills(
                        current, [v for v in current.vias if v not in initial.vias]
                    )
                checked = channels(current, series, z)
                if any(not item["accepted"] for item in checked):
                    raise ValueError("final channel skew")
                controls = {m["net"] for row in accepted for m in row["moves"] if m["reason"] == "reroute"}
                paths = [p for n in sorted(controls) for p in path_changes(initial, current, n, z, growth)]
                si = run_si(current)
                _check_si(run_si(initial), si, affected)
                report.update(
                    accepted=True,
                    ground_repairs=repairs,
                    pairs=accepted,
                    signals=local + wide + branches_supply + inputs + completed,
                    after=graph,
                    channels=checked,
                    control_paths=paths,
                    metrics=si["metrics"],
                    issues=si["issues"],
                    return_paths=si["return_paths"],
                )
                return current
            except ValueError as e:
                report["rejected"][str(e)] += 1
                return None
        d, *rest = pending
        if (
            distribution
            and feeds
            and d["name"] in branches
            and not any(r["name"] in branches for r in accepted)
        ):
            current = feed_routes.reserve_bridges(current, feeds, anchors, report["feed_reservations"])
        log = dict(name=d["name"], checks=Counter(), proposals=0, rejected=Counter())
        if d["name"] in branches:
            log.update(mirrored=True, tie_sizes=list(sizes) if via_size or not variants else variants)
        if d["name"] in deferred:
            log["deferred"] = True
        # A successful prefix is deterministic when no sibling path can
        # be visited. Reuse it only within this one fixed-layout solve and
        # only if the removed copper and every earlier search mode match.
        key = (
            frozenset(release),
            tuple((r["name"], r["name"] in deferred) for r in ordered[: len(accepted) + 1]),
        )
        if prefixes is not None and key in prefixes:
            candidate, details, prior_log = prefixes[key]
            report["searches"].append(dict(prior_log, reused=True))
            return search(candidate, rest, accepted + [details])
        report["searches"].append(log)
        remaining = (
            {n for item in rest for n in pair_nets(item)}
            | signals
            | set(feeds)
            | set(rails)
            | set(distribution)
            | set(grounds)
        )
        # Pin only the new return sites. Other independent ground vias
        # remain movable subject to the existing return-path checks.
        fixed_returns = {
            (m["net"], *m["after"]) for row in accepted for m in row["moves"] if m["reason"] == "stitch"
        }
        options = _solutions(
            current,
            d,
            z,
            series,
            remaining,
            soft,
            set(locked) | affected,
            budget,
            via_limit,
            sizes,
            growth,
            log,
            fixed_returns,
            anchors,
            prior.get(d["name"]),
        )
        for candidate, details in options:
            if grounds:
                candidate, details = _defer_returns(candidate, details, grounds)
            if prefixes is not None and len(prefixes) < 128:
                prefixes[key] = (candidate, details, log)
            winner = search(candidate, rest, accepted + [details])
            if winner is not None:
                return winner
            if report["backtracks"] >= backtracks:
                break
            report["backtracks"] += 1
        if probe_bridges and not log["proposals"]:
            stalled = current, log, rest
        return None

    try:
        ready, local = planar_routes.complete(initial, planar, anchors, z, budget, report, _check_copper)
        ready, inlet_groups = input_routes.prepare(
            ready, distribution, anchors, z, size, via_limit, budget, report
        )
        ready, early_groups = rail_routes.prepare(ready, early, anchors, z, size, via_limit, budget, report)
        if grounds and (not via_limit or not size):
            raise ValueError("Ground fanout requires vias")
        ready, ground_groups = ground_routes.prepare(ready, grounds, anchors, size, budget, report)
    except ValueError as exc:
        report["reason"] = str(exc)
        return None, report
    report["exit_reservations"] = []
    ready = rail_routes.reserve(ready, late, anchors, size)
    if via_limit and size:
        ready = signal_maze.reserve_exits(
            ready, anchors, ordered, signals, size, budget, report["exit_reservations"]
        )
    done = search(ready, ordered, [])
    if done is None:
        report["reason"] = "No complete proposal within the search limits"
        if stalled and stalled[1] is report["searches"][-1]:
            current, failure, pending = stalled
            bridge_recovery.lookahead(
                current, anchors, series, failure, pending, locked, *probe_bridges, size, via_limit, budget
            )
    return done, report


def _layout_search(board, z, series, options, relief_limit, *, original=None, release=(), deferred=()):
    """Solve one placement. A prefix cache is valid only for this placement."""
    locked = options["locked"]
    backtracks = options["backtracks"]
    shorten = options["shorten"]
    attempts = []
    queue = [(tuple(release), 0, (), deferred)]
    seen = {frozenset(release)}
    reordered = set()
    prefixes = {} if backtracks == 0 and relief_limit else None
    while queue and len(attempts) <= relief_limit:
        release, hits, prefix, deferred = queue.pop(0)
        result, report = _attempt(
            board,
            z,
            series,
            release,
            original=original,
            prefix=prefix,
            deferred=deferred,
            prefixes=prefixes,
            **options,
        )
        attempts.append(
            dict(
                released=list(release),
                deferred=list(deferred),
                conflicts=hits,
                accepted=result is not None,
                searches=report["searches"],
                signal_failures=[row for row in report["signal_searches"] if "reason" in row],
                rejected=report["rejected"],
                backtracks=report["backtracks"],
            )
        )
        if shorten or result is not None or "targets" not in report:
            break
        blockers = Counter()
        for log in report["searches"]:
            blockers.update(log.get("routing_obstacles", {}))
            blockers.update(log.get("reverse_routing_obstacles", {}))
            blockers.update(log.get("crossover_obstacles", {}))
        for log in attempts[-1]["signal_failures"]:
            blockers.update(log["routing_obstacles"])
        forbidden = set(locked) | protected(board)
        progress = len({row["name"] for row in report["searches"]})
        solved = tuple(report["targets"][: max(0, progress - 1)])
        for d in board.diff_pairs:
            names = set(pair_nets(d))
            conflicts = sum(blockers[n] for n in names)
            if not conflicts or d["name"] in report["targets"] or names & forbidden:
                continue
            proposal = (*release, d["name"])
            if frozenset(proposal) in seen:
                continue
            try:
                terminals(board, d)
                quality(board, d, z)
            except ValueError:
                continue
            seen.add(frozenset(proposal))
            queue.append((proposal, conflicts, solved, deferred))
        queue.sort(key=lambda t: (len(t[0]), -t[1], t[0]))
        # A newly routed trunk can block the pair just released. Let that
        # trunk find another layer after the constrained escape is secured.
        if (
            not queue
            and solved
            and not any(
                not (s.get("planar") or s.get("feed") or s.get("rail") or s.get("distribution"))
                for s in report["signal_searches"]
            )
        ):
            last = max(report["searches"], key=lambda r: report["targets"].index(r["name"]))
            by_name = {d["name"]: d for d in board.diff_pairs}
            if last.get("channel_stats", {}).get("exit_sites") and not last["proposals"]:
                # Reserve a narrow wrap ahead of competing fanouts. Retain
                # earlier wide connector launches that locate its bus.
                leading = []
                for name in solved:
                    try:
                        elbow_frame(board, by_name[name])
                    except ValueError:
                        if (
                            len(board.nets()[by_name[name]["p"]]) != 2
                            or not far_side_entry(board, by_name[name])
                            and not diagonal_entry(board, by_name[name])
                        ):
                            break
                    leading.append(name)
                order = (*leading, last["name"])
                key = (frozenset(release), order)
                if len(leading) < len(solved) and key not in reordered:
                    queue.append((release, 0, order, deferred))
                    reordered.add(key)
                    continue
            conflicts = Counter(last.get("routing_obstacles", {}))
            conflicts.update(last.get("reverse_routing_obstacles", {}))
            conflicts.update(last.get("crossover_obstacles", {}))
            for n, hits in conflicts.most_common():
                name = next((d["name"] for d in board.diff_pairs if n in pair_nets(d)), None)
                if (
                    name not in solved
                    or name in deferred
                    or name in release
                    or len(board.nets()[by_name[name]["p"]]) != 2
                    or not far_side_entry(board, by_name[name])
                ):
                    continue
                later = (*deferred, name)
                key = (frozenset(release), frozenset(later))
                if key not in reordered:
                    order = solved
                    if last["rejected"]["no safe ground shift"]:
                        # Choose the via escape after the shorter direct
                        # fanouts. They can change which stitch can move.
                        order = tuple(n for n in report["targets"] if n != last["name"])
                    queue.append((release, hits, order, later))
                    reordered.add(key)
                    break
    return result, report, attempts


def route_pairs(
    board,
    z,
    series=(),
    *,
    budget=40000,
    locked=(),
    growth=0.05,
    via_limit=2,
    supply_array=1,
    via_size=None,
    backtracks=4,
    allow_controls=True,
    signal_retries=3,
    stitch_exchange_enabled=True,
    stitch_limit=3,
    selective_retry=True,
    path_retry=True,
    compact_ties=True,
    track_pockets=True,
    relief_limit=2,
    reference_gap=0.0,
    octagonal_reference=False,
    placement_limit=3,
    bridge_recovery_enabled=True,
    move_radius=24,
    locked_refs=(),
    shorten=False,
    pair_exchanges=None,
    balance_returns=True,
    return_corridors=True,
    slide_pair_vias=True,
    return_corners=True,
    return_exchange_enabled=True,
    layer_fit_enabled=True,
    transition_fit_enabled=True,
    prefix_fit_enabled=True,
    save_incumbent=None,
):
    """Retry from the original snapshot, promoting only observed blocking copper."""
    if supply_array not in (1, 4):
        raise ValueError("Invalid parallel supply via count")
    if type(stitch_limit) != int or not 1 <= stitch_limit <= 8:
        raise ValueError("Invalid stitch exchange limit")
    if pair_exchanges is not None and (type(pair_exchanges) != int or not 0 <= pair_exchanges <= 8):
        raise ValueError("Invalid pair exchange budget")
    if shorten and pair_exchanges:
        raise ValueError("Use separate passes for shortening and pair exchange")
    board = replace(
        board,
        source=dict(
            board.source, supply_array=supply_array, compact_ties=compact_ties, track_pockets=track_pockets
        ),
    )
    if not 0 <= relief_limit <= 8:
        raise ValueError("Invalid pair relief budget")
    if not isinstance(placement_limit, int) or not 0 <= placement_limit <= 16 or not 0 <= move_radius <= 100:
        raise ValueError("Invalid placement budget or translation radius")
    if not math.isfinite(reference_gap) or not 0 <= reference_gap <= 100:
        raise ValueError("Invalid via antipad clearance")
    if octagonal_reference and not reference_gap:
        raise ValueError("Octagonal reference requires a positive reference gap")
    if reference_gap:
        board = replace(
            board,
            source=dict(board.source, pair_reference_gap=reference_gap, octagonal_reference=octagonal_reference),
        )
    if octagonal_reference and save_incumbent:
        persist = save_incumbent

        def save_incumbent(candidate, status):
            if not _reference_conflict(candidate, reference_gap):
                persist(candidate, status)
    inferred = layout_relief.infer_channels(board) if not series else []
    series = series or inferred
    options = dict(
        budget=budget,
        locked=locked,
        growth=growth,
        via_limit=via_limit,
        via_size=via_size,
        backtracks=backtracks,
        allow_controls=allow_controls,
        signal_retries=signal_retries,
        stitch_exchange_enabled=stitch_exchange_enabled,
        stitch_limit=stitch_limit,
        selective_retry=selective_retry,
        path_retry=path_retry,
        shorten=shorten,
    )
    initial_options = options
    if bridge_recovery_enabled and series and placement_limit and move_radius and not shorten:
        initial_options = dict(options, probe_bridges=(locked_refs, move_radius))
    result, report, attempts = _layout_search(board, z, series, initial_options, relief_limit)
    layout_log = Counter()
    parent_layout = None
    if not shorten and result is None and series and "targets" in report and placement_limit and move_radius:
        variant_args = board, series, tuple(attempts), locked, locked_refs, move_radius, layout_log
        sizes = _via_sizes(board, via_size)
        preview = next(iter(sizes)) if len(sizes) == 1 and via_limit >= 2 else None
        variants = chain(
            bridge_recovery.signal_relief(*variant_args) if bridge_recovery_enabled else (),
            bridge_recovery.batches(*variant_args, via_size=preview, budget=budget)
            if bridge_recovery_enabled
            else (),
            series_alignment.alignments(*variant_args, via_size=preview, budget=budget),
            layout_relief.alternatives(*variant_args),
        )
        opened, _ = _open(board)
        for _ in range(placement_limit):
            choice = next(variants, None)
            if choice is None:
                break
            variant, changes, release, meta = choice
            if meta.get("strategy") in {"align", "batch", "centre"}:
                # Open pairs are already in the queue. Mark only complete neighbours
                # as displaced so that ordinary deferred-order recovery stays enabled.
                displaced = tuple(
                    d["name"]
                    for d in board.diff_pairs
                    if d["name"] in release and opened.isdisjoint(pair_nets(d))
                )
                result, trial, steps = _layout_search(
                    variant, z, series, options, relief_limit, original=board, release=displaced
                )
                attempts.append(dict(steps[-1], placement=meta, ordering_trials=steps))
                if result is not None:
                    report = trial
                    parent_layout = variant
                    report["placements"] = [dict(c, accepted=True) for c in changes]
                    break
                # Extend a productive branch first. Siblings stay available
                # under the same global bound, all relative to the input board.
                if (
                    bridge_recovery_enabled
                    and meta["strategy"] in {"align", "batch"}
                    and steps[-1]["signal_failures"]
                ):
                    centres = bridge_recovery.signal_relief(
                        board,
                        series,
                        [attempts[-1]],
                        locked,
                        locked_refs,
                        move_radius,
                        layout_log,
                        parent=variant,
                        retained=release,
                        source_offset=len(attempts) - 1,
                    )
                    variants = chain(centres, variants)
                if meta["strategy"] != "align":
                    continue
                extensions = series_alignment.alignments(
                    board,
                    series,
                    steps,
                    locked,
                    locked_refs,
                    move_radius,
                    layout_log,
                    via_size=preview,
                    budget=budget,
                    parent=meta,
                    retained=release,
                )
                variants = chain(extensions, variants)
                continue
            # Keep independent ordering decisions when translating a different
            # channel. Re-derive all paths on the new placement, never reuse
            # the fixed-layout prefix cache or the routes preceding the move.
            deferred = ()
            if meta.get("conflict_chain"):
                delayed = set()
                for prev, later in zip(attempts, attempts[1:]):
                    if "placement" not in later and prev["searches"]:
                        # Keep an order change only if the previously blocked
                        # pair actually found a route on the next attempt.
                        stopped = prev["searches"][-1]["name"]
                        if not any(s["name"] == stopped and s["proposals"] for s in later["searches"]):
                            continue
                        delayed.update(set(later.get("deferred", ())) - set(prev.get("deferred", ())))
                conflict = meta["conflict_chain"]
                deferred = tuple(sorted(delayed - set(release) - {conflict["via_pair"], meta["failed"]}))
            result, trial = _attempt(variant, z, series, release, original=board, deferred=deferred, **options)
            attempts.append(
                dict(
                    placement=meta,
                    deferred=list(deferred),
                    released=sorted(trial["displaced_pairs"]),
                    conflicts=meta["pad_conflicts"],
                    accepted=result is not None,
                    searches=trial["searches"],
                    backtracks=trial["backtracks"],
                    rejected=trial["rejected"],
                    signal_failures=[s for s in trial["signal_searches"] if "reason" in s],
                )
            )
            if result is not None:
                report = trial
                report["placements"] = [dict(c, accepted=True) for c in changes]
                break

    def finish(candidate, status, history, save):
        status.update(placement_rejections=layout_log, inferred_channels=inferred, attempts=history)
        return _finish(
            board,
            candidate,
            status,
            z,
            series,
            budget,
            via_limit,
            via_size,
            locked,
            pair_exchanges,
            balance_returns,
            return_corridors,
            slide_pair_vias,
            return_corners,
            save,
        )

    result, report = finish(result, report, attempts, save_incumbent)
    if (
        result is not None
        and bridge_recovery_enabled
        and series
        and move_radius
        and not shorten
        and sum("placement" in t for t in attempts) < placement_limit
        and attempts
        and attempts[-1].get("placement", {}).get("strategy") in (None, "batch", "align")
        and (not report.get("placements") or parent_layout is not None)
        and report.get("signals")
    ):
        opened, _ = _open(board)

        def solve(candidate, release):
            displaced = tuple(
                d["name"] for d in board.diff_pairs if d["name"] in release and opened.isdisjoint(pair_nets(d))
            )
            return _layout_search(
                candidate, z, series, options, relief_limit, original=board, release=displaced
            )

        preferred = bridge_recovery.polish(
            board,
            parent_layout,
            result,
            report,
            attempts,
            series,
            locked,
            locked_refs,
            move_radius,
            layout_log,
            solve,
            finish,
            remaining=placement_limit - sum("placement" in t for t in attempts),
        )
        if preferred:
            if save_incumbent:
                save_incumbent(
                    result,
                    dict(
                        report, placement_rejections=layout_log, inferred_channels=inferred, attempts=attempts
                    ),
                )
            result, report, attempts = preferred
    if (
        result is not None
        and return_exchange_enabled
        and balance_returns
        and report.get("ground_targets")
        and not board.segs
        and not board.vias
    ):
        from . import return_exchange

        try:
            revised = return_exchange.optimize(result, report, locked, z, budget)
        except ValueError as error:
            report["return_exchange_rejected"] = dict(reason=str(error))
        else:
            if revised is not None:
                if save_incumbent:
                    save_incumbent(result, report)
                result, report = revised
    if (
        result is not None
        and layer_fit_enabled
        and not board.segs
        and not board.vias
        and report.get("ground_targets")
    ):
        from . import layer_fit

        try:
            fitted = layer_fit.optimize(result, report, z, series, locked, budget)
        except ValueError as error:
            report["layer_fit_rejected"] = dict(reason=str(error))
        else:
            if fitted is not None:
                if save_incumbent:
                    save_incumbent(result, report)
                result, report = fitted
    if (
        result is not None
        and transition_fit_enabled
        and not board.segs
        and not board.vias
        and report.get("ground_targets")
    ):
        from . import transition_fit

        try:
            changed = transition_fit.optimize(result, report, z, series, locked, budget)
        except ValueError as error:
            report["transition_fit_rejected"] = dict(reason=str(error))
        else:
            if changed is not None:
                if save_incumbent:
                    save_incumbent(result, report)
                result, report = changed
    if (
        result is not None
        and prefix_fit_enabled
        and not board.segs
        and not board.vias
        and report.get("ground_targets")
    ):
        from . import prefix_fit

        try:
            balanced = prefix_fit.optimize(result, report, z, series, locked, budget)
        except ValueError as error:
            report["prefix_fit_rejected"] = dict(reason=str(error))
        else:
            if balanced is not None:
                if save_incumbent:
                    save_incumbent(result, report)
                result, report = balanced
    if result is not None and octagonal_reference:
        failed = _reference_conflict(result, reference_gap)
        if failed:
            return None, dict(report, accepted=False, reason="Octagonal reference gap", conflict=failed)
    return result, report


def _recover_reference(board, z, series, gap, options, initial, strict, incumbent=None):
    """Try a coarser construction after a blocked signal, retaining any strict solution.

    No incumbent from this pass may escape until the requested full-board
    envelope has been restored and rechecked. Keep all editor rules active.
    """

    def blocked(log):
        return {
            entry["name"]
            for entry in log.get("signal_searches", ())
            if entry.get("reason") and entry.get("name")
        }

    repeated = sorted(blocked(initial) if incumbent is not None else blocked(initial) & blocked(strict))
    coarse = math.ceil(gap) - 1
    if not repeated or coarse <= 0 or options.get("budget", 40000) < 512:
        return
    seed, log = route_pairs(board, z, series, reference_gap=coarse, octagonal_reference=False, **options)

    def reject(reason):
        strict["reference_recovery_rejected"] = dict(
            construction_gap_mil=coarse, blockers=repeated, reason=reason
        )

    if seed is None or not log.get("ground_targets"):
        return reject(log.get("reason") or "Incomplete construction candidate")
    seed = replace(seed, source=dict(seed.source, pair_reference_gap=gap))
    conflict = _reference_conflict(seed, gap)
    if conflict:
        outcome = _fit_reference(seed, log, z, series, options)
        if not outcome:
            return reject(log.get("reference_fit_error") or "Local reference repair unavailable")
        seed, log = outcome
    if _reference_conflict(seed, gap):
        return reject("Requested octagonal reference gap not restored")
    if incumbent is not None:
        from .reference_choice import compare

        choice = compare(incumbent, strict, seed, log, z)
        if not choice:
            return reject("No dominant alternative on the same layout")
        from .return_guard import optimize

        try:
            guarded = optimize(
                seed, log, incumbent, strict, z, series or log.get("inferred_channels", []),
                options.get("locked", ()), options.get("budget", 40000),
            )
            if guarded:
                updated = compare(incumbent, strict, *guarded, z)
                if updated:
                    seed, log = guarded
                    choice = updated
        except ValueError as error:
            log["return_guard_rejected"] = str(error)
        comparison, snapshot = choice
        search = dict(
            attempts=3, mode="compared", construction_gap_mil=coarse, conflict=conflict,
            blockers=repeated, reason=initial["reason"], comparison=comparison,
        )
        return seed, dict(log, reference_search=search, strict_copper=snapshot)
    search = dict(
        attempts=3,
        mode="recovered",
        construction_gap_mil=coarse,
        conflict=conflict,
        blockers=repeated,
        failures=[
            dict(strict=mode, reason=row.get("reason"), signals=sorted(blocked(row)))
            for mode, row in ((False, initial), (True, strict))
        ],
    )
    return seed, dict(log, reference_search=search)


def _fit_reference(candidate, report, z, series, options):
    from .reference_fit import optimize

    try:
        return optimize(
            candidate,
            report,
            z,
            series or report.get("inferred_channels", []),
            options.get("locked", ()),
            options.get("budget", 40000),
        )
    except ValueError as exc:
        report["reference_fit_error"] = str(exc)
        return


def route_adaptive(
    board, z, series=(), *, reference_gap, save_incumbent=None, reference_fit_enabled=True, **options
):
    """Prefer a small local move. Isolate strict and bounded recovery searches from the incumbent."""
    if not math.isfinite(reference_gap) or not 0 < reference_gap <= 100:
        raise ValueError("Adaptive reference requires a positive reference gap up to 100 mil")
    pending = []

    def remember(candidate, status):
        pending.append((candidate, status))

    def run(strict):
        return route_pairs(
            board,
            z,
            series,
            reference_gap=reference_gap,
            octagonal_reference=strict,
            save_incumbent=remember if save_incumbent else None,
            **options,
        )

    candidate, report = run(False)
    decision = dict(attempts=1, mode="verified")
    conflict = _reference_conflict(candidate, reference_gap) if candidate is not None else None
    if conflict and reference_fit_enabled and not board.segs and not board.vias:
        repaired = _fit_reference(candidate, report, z, series, options)
        if repaired:
            pending.clear()
            candidate, report = repaired
            return candidate, dict(report, reference_search=dict(attempts=1, mode="local", conflict=conflict))
    if candidate is None or conflict:
        decision = dict(attempts=2, mode="strict", conflict=conflict, reason=report.get("reason"))
        pending.clear()
        failed = report if candidate is None else None
        candidate, report = run(True)
        if (
            failed
            and (candidate is None or report.get("ground_targets"))
            and reference_fit_enabled
            and not board.segs
            and not board.vias
            and not options.get("shorten")
        ):
            recovered = _recover_reference(board, z, series, reference_gap, options, failed, report, candidate)
            if recovered:
                if candidate is not None and save_incumbent:
                    # Keep the strict route and its own earlier valid stages
                    # in rollback order, never an unfinished construction.
                    for saved, status in pending:
                        save_incumbent(saved, dict(status, reference_search=decision))
                    save_incumbent(candidate, dict(report, reference_search=decision))
                return recovered
            if alternative := report.get("reference_recovery_rejected"):
                decision = dict(
                    decision, attempts=3, mode="failed" if candidate is None else "strict", alternative=alternative
                )
    if save_incumbent:
        for saved, status in pending:
            # Frozen clearance may reject a later stage. Never restore an
            # unchecked fallback from the ordinary construction pass.
            if decision["mode"] == "strict" or not _reference_conflict(saved, reference_gap):
                save_incumbent(saved, dict(status, reference_search=decision))
    return candidate, dict(report, reference_search=decision)


def _reference_conflict(board, gap):
    return next(_reference_conflicts(board, gap), None)


def _reference_conflicts(board, gap):
    """Check the whole candidate, including unchanged and exchanged routes."""
    from .spacing import octagonal_track_gap

    groups = {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")}
    holes = [hole(v) for v in board.vias if not is_gnd(v.net)]
    for s in board.segs:
        if s.net not in groups:
            continue
        wire = trace(s)
        a, b, c, d = wire.bounds(gap)
        for via in holes:
            if groups[s.net] == groups.get(via.net):
                continue
            x, y = via.points[0]
            r = via.radius
            if a - r <= x <= c + r and b - r <= y <= d + r:
                actual = octagonal_track_gap(wire, via)
                if actual < gap - 1e-7:
                    yield dict(track=s.net, via=via.net, xy=(x, y), layer=s.layer, gap_mil=actual)


def _finish(
    board,
    result,
    report,
    z,
    series,
    budget,
    via_limit,
    via_size,
    locked,
    pair_exchanges,
    balance_returns,
    return_corridors,
    slide_pair_vias,
    return_corners,
    save_incumbent,
):
    """Apply the same pair exchanges and return optimization to every competing complete route."""
    limit = pair_exchanges
    if limit is None:
        limit = int(bool(report.get("ground_targets")) and not board.segs and not board.vias)
    standalone = result is None and report.get("reason") == "No open nets"
    if limit and (result is not None or standalone):
        from .pair_exchange import optimize

        candidate = board if standalone else result
        trial = dict(report)
        proposal = optimize(
            candidate,
            z,
            series,
            trial,
            limit=limit,
            budget=budget,
            via_limit=via_limit,
            via_size=via_size,
            locked=locked,
            standalone=standalone,
        )
        if proposal is not None:
            if result is not None and not board.segs and not board.vias:
                from .pocket_refit import improve

                revised = improve(proposal, trial, z, locked, via_limit, budget)
                if revised is not None:
                    proposal, trial = revised
            if proposal.source.get("hole_gap_mil"):
                trial["drill_check"] = branch_route.safe_drills(
                    proposal, [v for v in proposal.vias if v not in board.vias]
                )
            if result is not None and save_incumbent is not None:
                save_incumbent(result, report)
            result, report = proposal, trial
        else:
            report["pair_exchanges"] = trial.get("pair_exchanges", [])
            if standalone:
                report["reason"] = "No admissible pair exchange within budget"
    if (
        balance_returns
        and result is not None
        and report.get("ground_targets")
        and not board.segs
        and not board.vias
    ):
        from .return_balance import optimize as balance_stitches

        try:
            balanced = balance_stitches(result, report, locked, budget)
        except ValueError as error:
            report["return_balance_rejected"] = dict(reason=str(error))
        else:
            if balanced is not None:
                if save_incumbent is not None:
                    save_incumbent(result, report)
                result, report = balanced
        if return_corridors:
            from .return_corridor import optimize as route_return

            try:
                joint = route_return(result, report, z, series, locked, budget)
            except ValueError as error:
                report["return_corridor_rejected"] = dict(reason=str(error))
            else:
                if joint is not None:
                    if save_incumbent is not None:
                        save_incumbent(result, report)
                    result, report = joint
            if slide_pair_vias:
                from .return_slide import optimize as slide_transitions

                try:
                    slid = slide_transitions(result, report, z, series, locked, budget)
                except ValueError as error:
                    report["pair_via_slides_rejected"] = dict(reason=str(error))
                else:
                    if slid is not None:
                        if save_incumbent is not None:
                            save_incumbent(result, report)
                        result, report = slid
                if return_corners:
                    from .return_corner import optimize as refit_corner

                    try:
                        turn = refit_corner(result, report, z, series, locked, budget)
                    except ValueError as error:
                        report["return_corner_rejected"] = dict(reason=str(error))
                    else:
                        if turn is not None:
                            if save_incumbent is not None:
                                save_incumbent(result, report)
                            result, report = turn
    return result, report
