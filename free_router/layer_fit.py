"""Joint length redistribution between layers at existing differential transitions."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from dataclasses import replace

import numpy as np

from . import fit_stitch, linear_move
from .branch_route import safe_drills
from .bundle_job import tracks
from .control_maze import protected
from .model import is_gnd
from .pair_path import channels
from .phase import _ends, _self_clear
from .refine import pair_nets, quality, reasons
from .return_balance import _xy
from .return_corner import _direction
from .return_slide import _valid_returns
from .si import run_si
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside


def _key(g):
    return g.net, g.layer, g.points


def _axis(a, b):
    # Keep one separating direction for each pair of convex copper bodies.
    # For tracks use the same octagonal bound as the clearance index.
    axes = [(1, 0), (0, 1), (1, 1), (1, -1)]
    if a.kind == b.kind == "Via" or b.kind.endswith("Pad"):
        axes.extend((x - u, y - v) for x, y in a.points for u, v in b.points)
    best = None
    for x, y in axes:
        length = math.hypot(x, y)
        if not length:
            continue
        x, y = x / length, y / length
        pa = [s * x + t * y for s, t in a.points]
        pb = [s * x + t * y for s, t in b.points]
        for gap, d in ((min(pb) - max(pa), 1), (min(pa) - max(pb), -1)):
            if best is None or gap > best[0]:
                best = gap, (d * x, d * y)
    return best


def _disk(shift, delta, limit, sides=16):
    # A polygon inside the allowed disk with a vertex in the old direction
    # leaves zero displacement feasible even at a tight return limit.
    base = math.atan2(delta[1], delta[0])
    support = limit * math.cos(math.pi / sides)
    for k in range(sides):
        alpha = base + (2 * k + 1) * math.pi / sides
        axis = np.array([math.cos(alpha), math.sin(alpha)])
        yield axis @ shift, max(0.0, support - axis @ delta)


def _model(board, dp, signals, grounds, reach, shrink=False, sites=None, *, local=False, joint=(), planar=False, compact=False, pin_vias=False, reduce_layers=False, sources=None, variable_pitch=False, disk_sides=16, repair=False):
    nets = pair_nets(dp)
    copper = {i: s for i, s in enumerate(board.segs) if s.net in nets}
    vias = {i: v for i, v in enumerate(board.vias) if v.net in nets}
    anchors = {(p.net, _xy(p)) for p in board.pads if p.net in nets}
    if pin_vias:
        anchors.update((v.net, _xy(v)) for v in vias.values())
    neighbors = defaultdict(list)
    for s in copper.values():
        a, b = _ends(s)
        if s.arc >= 0 or s.scale != 1 or not s.length:
            return
        if not _direction(a, b):
            if not local:
                return
            # Decimal exports can leave a tiny residual on nominal diagonals.
            # Retain their actual slopes. Anchor all other unsupported shapes.
            if abs(abs(b[0] - a[0]) - abs(b[1] - a[1])) > 0.000025:
                anchors.update(((s.net, a), (s.net, b)))
        neighbors[s.net, a].append(b)
        neighbors[s.net, b].append(a)
    # Keep both terminals fixed. Only intermediate bends move.
    movable = sorted(k for k, v in neighbors.items() if len(v) == 2 and k not in anchors)
    stitches = {}
    for i in sites or ():
        v = board.vias[i]
        key = v.net, _xy(v)
        movable.append(key)
        vias[i] = v
        stitches[_xy(v)] = key
    if not movable or len(movable) > (96 if local else 64) or (not vias and not planar) or not dp.get("width_mil") or not dp.get("gap_mil"):
        return
    n = len(movable) * 2
    free = {k: m for k, m in zip(movable, np.eye(n).reshape(-1, 2, n))}
    zero = np.zeros((2, n))
    equal = []
    limits = []
    for delta in free.values():
        for row in delta:
            limits.extend(((row, reach), (-row, reach)))
    total = {net: np.zeros(n) for net in nets}
    layers = defaultdict(lambda: np.zeros(n))
    before = Counter()
    shapes = {}
    for line_id, s in copper.items():
        a, b = _ends(s)
        u, v = (free.get((s.net, p), zero) for p in (a, b))
        diff = v - u
        # Do not snap near-diagonals or change the fixed direction of an imported segment.
        dx, dy = _direction(a, b) or (b[0] - a[0], b[1] - a[1])
        unit = math.hypot(dx, dy)
        equal.append(dy * diff[0] - dx * diff[1])
        length = (dx * diff[0] + dy * diff[1]) / unit
        if sources is not None:
            sources[len(limits)] = ("minimum_length", line_id)
        limits.append((-length, max(0.0, s.length - s.w - (0.02 if compact else 0.05))))
        total[s.net] += length
        sign = 1 if s.net == nets[0] else -1
        layers[s.layer] += length * sign
        before[s.layer] += s.length * sign
        obj = trace(s)
        shapes[_key(obj)] = (obj, (u, v))
    if not pin_vias and len(layers) != 2 and not (planar and local and len(layers) == 1 and not vias):
        return
    # A private pad may overlap the beginning of the next bend, so avoid
    # changing the geometry entering a pad when the first arm is short.
    tips = {(s.net, pt) for s in copper.values() for pt in _ends(s) if len(neighbors[s.net, pt]) == 1}
    for net, pt in sorted(tips):
        end = neighbors[net, pt][0]
        if math.dist(end, pt) < max(22, dp["width_mil"] * 3):
            equal.extend(free.get((net, end), zero))
    if repair:
        # The seed can have a different routing topology and length.
        # Its parent-relative length constraints are added by the caller.
        pass
    elif shrink:
        equal.append(total[nets[0]] - total[nets[1]])
        limits.append((total[nets[0]], 0.0))
    else:
        equal.extend(total.values())
    name = max(layers, key=lambda k: abs(before[k]))
    cost = -math.copysign(1, before[name]) * layers[name]
    if repair:
        cost = np.zeros(n)
    elif reduce_layers:
        # Permit the old signed mismatch to approach, but never pass, zero.
        limits.append((-cost, 0.0))
    elif local:
        # Equal shortening plus a fixed signed difference on one routing
        # layer also preserves the signed difference on the other.
        equal.append(layers[name])
    if sources is not None:
        sources[len(limits)] = ("layer_difference", name)
    limits.append((cost, abs(before[name])))
    for i, v in vias.items():
        pt = _xy(v)
        delta = free.get((v.net, pt), zero if local else None)
        if delta is None:
            return
        if sites and i in sites:
            for limit in fit_stitch.support(v, board.planes[v.net], sites[i], delta, reach):
                limits.append(limit)
                if len(limits) > 16384:
                    return
        elif not pin_vias:
            if (v.net, pt) not in grounds:
                return
            g = grounds[v.net, pt]
            relative = delta - free.get(stitches.get(g), zero)
            if sources is not None:
                sources.update((j, ("return", i)) for j in range(len(limits),len(limits)+disk_sides))
            limits.extend(_disk(relative, np.subtract(pt, g), math.dist(pt, g), disk_sides))
        obj = hole(v)
        shapes[_key(obj)] = (obj, (delta,))
    for p, m in signals:
        if not local and not {p, m} <= free.keys():
            return
        a, b = (free.get(k, zero) for k in (p, m))
        d = np.subtract(p[1], m[1])
        limits.extend(_disk(a - b, d, max(math.hypot(*d), 2 * (dp["width_mil"] + dp["gap_mil"]) + 4), disk_sides))
    ix = SpacingIndex(board, joint, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    for obj, offsets in shapes.values():
        probe = replace(obj, net="") if is_gnd(obj.net) else obj
        for other in ix.blockers(probe, max(ix.max_gap, ix.reference_gap, dp["gap_mil"]) + 2.83 * reach):
            right = shapes.get(_key(other))
            if right and _key(obj) >= _key(other):
                continue
            gap, axis = _axis(obj, other)
            required = ix.required(obj, other) + obj.radius + other.radius
            if right and obj.kind == other.kind == "Track":
                required = max(required, dp["gap_mil"] + obj.radius + other.radius)
            # Leave some manufacturing headroom at unrelated signal vias.
            # Never demand more than the existing axis can accommodate.
            reserve = 0.002
            if ix.reference_gap and {obj.kind, other.kind} == {"Via", "Track"}:
                via, wire = (obj, other) if obj.kind == "Via" else (other, obj)
                if wire.net in ix.pair and not is_gnd(via.net) and ix.pair.get(via.net) != ix.pair[wire.net]:
                    reserve = 0.25
            margin = gap - required
            if right and obj.kind == other.kind == "Track" and margin < 0.6 and (not repair or margin >= -1e-5):
                a, b = obj.points
                c, d = other.points
                if abs((a[0] - b[0]) * (d[1] - c[1]) - (a[1] - b[1]) * (d[0] - c[0])) < 1e-5:
                    normal = axis @ (offsets[0] - right[1][0])
                    if variable_pitch:
                        # Keep the existing mutual run within the measured
                        # pitch band. The ordinary clearance rows below
                        # still impose the exact pair and editor minima.
                        limits.append((-normal, max(0.0, 0.49 - margin)))
                    else:
                        equal.append(normal)
            # Conservative support planes can overestimate pad or via widths.
            # Validate exact clearance again on reconstructed candidates.
            if margin < -1e-5 and not repair:
                for delta in offsets:
                    equal.extend(delta)
                if right:
                    for delta in right[1]:
                        equal.extend(delta)
                continue
            for a, da in zip(obj.points, offsets):
                for b, db in zip(other.points, right[1] if right else [zero] * len(other.points)):
                    clearance = np.dot(np.subtract(b, a), axis) - required
                    dk = axis @ (da - db)
                    if np.any(dk):
                        if sources is not None:
                            sources[len(limits)] = ("clearance", obj, other)
                        bound = clearance - reserve
                        limits.append((dk, bound if repair and clearance < -1e-5 else max(0.0, bound)))
                        if len(limits) > 16384:
                            return
    return cost - (0.02 * total[nets[0]] if shrink else 0), equal, limits, free, copper, vias


def _build(board, model, solution, scale):
    cost, equal, limits, free, copper, vias = model
    offsets = {k: o @ solution * scale for k, o in free.items()}

    def move(net, p):
        delta = offsets.get((net, p))
        if delta is None or max(abs(delta)) < 1e-7:
            return p
        return tuple(round(float(x + d), 8) for x, d in zip(p, delta))

    trial = replace(board, segs=board.segs.copy(), vias=board.vias.copy())
    for j, s in copper.items():
        a, b = [move(s.net, p) for p in _ends(s)]
        trial.segs[j] = replace(s, x1=a[0], y1=a[1], x2=b[0], y2=b[1])
    for i, v in vias.items():
        x, y = move(v.net, _xy(v))
        trial.vias[i] = replace(v, x=x, y=y)
    return trial


def _geometry(board, dp, prior, si, *, local=False):
    path = prior["path"]
    if (
        not path["symmetric"]
        or not path["via_separations_mil"]
        or prior["uncoupled_mid_mm"]
        or prior["unpaired_vias"]
        or (not local and prior["layer_mismatch_mm"] < 0.05)
    ):
        return
    signals = list(
        zip(
            *[
                [(dp[k], tuple(t["xy"])) for t in path[k]["transitions"] if t["kind"] == "via"]
                for k in ("p", "n")
            ],
            strict=True,
        )
    )
    needs = {(p["net"], tuple(p["at"])): p for p in si["return_paths"]}
    grounds = {}
    for pair in signals:
        for key in pair:
            p = needs.get(key)
            if not p or p["need"] != "via" or len(p["plane_nets"]) != 1 or p["missing"]:
                return
            g = p["plane_nets"][0]
            if not is_gnd(g):
                return
            sites = [_xy(v) for v in board.vias if v.net == g] + [
                _xy(pin) for pin in board.nets().get(g, ()) if pin.through
            ]
            if not sites:
                return
            grounds[key] = min(sites, key=lambda pt: math.dist(pt, key[1]))
    return signals, grounds


def _validate(board, trial, dp, old, si, z, series, grounds, sites=None, *, local=False, joint_moves=None, masked_caps=False):
    from .route_pairs import _check_copper, _check_si

    names = set(pair_nets(dp))
    ids = [j for j, s in enumerate(board.segs) if s.net in names]
    holes = [i for i, v in enumerate(board.vias) if v.net in names]
    lines = [j for j in ids if board.segs[j] != trial.segs[j]]
    vias = [j for j in holes if board.vias[j] != trial.vias[j]]
    if not lines or (not local and not vias):
        raise ValueError("No transition change")
    stitches = {i: sites[i] for i in sites or () if board.vias[i] != trial.vias[i]}
    positions = {_xy(board.vias[i]): _xy(trial.vias[i]) for i in stitches}
    moves = {}
    for i in holes:
        a, b = board.vias[i], trial.vias[i]
        key = a.net, _xy(a)
        site = grounds[key]
        if math.dist(_xy(b), positions.get(site, site)) > math.dist(_xy(a), site) + 1e-7:
            raise ValueError("Return farther away")
        if i in vias:
            moves[key] = (b.net, _xy(b))
    for j in lines:
        a, b = board.segs[j], trial.segs[j]
        if local:
            dx, dy = a.x2 - a.x1, a.y2 - a.y1
            ux, uy = b.x2 - b.x1, b.y2 - b.y1
            turned = abs(dx * uy - dy * ux) > 1e-6 * a.length or dx * ux + dy * uy <= 0
        else:
            turned = _direction(*_ends(a)) != _direction(*_ends(b))
        if turned or b.length < min(a.length, a.w) - 2e-6:
            raise ValueError("Collapsed bend")
    index = SpacingIndex(trial, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
    bodies = [trace(trial.segs[j]) for j in lines] + [hole(trial.vias[i]) for i in [*vias, *stitches]]
    if any(not inside(trial, s) or index.blocker(s) for s in bodies):
        raise ValueError("Layer clearance")

    def sub(b):
        return replace(b, segs=[b.segs[j] for j in ids], vias=[b.vias[j] for j in holes])

    changed = [i for i, j in enumerate(ids) if j in lines] + [
        len(ids) + i for i, j in enumerate(holes) if j in vias
    ]
    if not _self_clear(sub(board), sub(trial), changed, masked_caps=masked_caps):
        raise ValueError("New copper contact")
    _check_copper(trial, names)
    new = quality(trial, dp, z)
    if (
        set(reasons(old, new, 1e-8 if local else 0)) - ({"no_gain"} if local else set())
        or (not local and new["layer_mismatch_mm"] >= old["layer_mismatch_mm"])
        or new["path"]["skew_mm"] > old["path"]["skew_mm"] + 1e-7
    ):
        raise ValueError("Pair regression")
    for leg in ("p", "n"):

        def steps(q, mapping):
            return [
                (
                    t["kind"],
                    t["layers"],
                    t["mm"],
                    mapping.get((dp[leg], tuple(t["xy"])), (dp[leg], tuple(t["xy"])))[1],
                )
                for t in q["path"][leg]["transitions"]
            ]

        if steps(old, moves) != steps(new, {}):
            raise ValueError("Transition order")
    safe_drills(trial, [trial.vias[i] for i in [*vias, *stitches]])
    fit_stitch.validate(trial, stitches, si)
    previous = {r["name"]: r["skew_mm"] for r in channels(board, series, z)}
    if any(not r["accepted"] or r["skew_mm"] > previous[r["name"]] + 1e-7 for r in channels(trial, series, z)):
        raise ValueError("Channel regression")
    last = run_si(trial)
    _check_si(si, last, names)
    if not _valid_returns(si, last, joint_moves or moves):
        raise ValueError("Reference regression")
    return new, last


def _prefer(after, fixed):
    """Avoid moving a ground stitch for a numerical tie or a tiny length gain."""
    layer_gain = fixed["layer_mismatch_mm"] - after["layer_mismatch_mm"]
    saved = fixed["path"]["p"]["mm"] - after["path"]["p"]["mm"]
    return layer_gain >= 0 and saved >= -1e-7 and (layer_gain > 0.015 or saved > 0.01)


def optimize(board, report, z, series, locked, budget):
    """Fit a connected pair, first alone, then with isolated ground stitches."""
    from .route_pairs import _open

    if (
        budget < 512
        or report.get("layer_fit")
        or not report.get("ground_targets")
        or not all(board.source.get(k) for k in ("hole_gap_mil", "editor_gaps"))
    ):
        return
    fixed = protected(board) | set(locked)
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    candidates = [
        d
        for d in board.diff_pairs
        if d["name"] in report["targets"]
        and d["name"] in rows
        and not fixed.intersection(pair_nets(d))
        and "path" in rows[d["name"]]["after"]
    ]
    current = board
    si = run_si(board)
    if any(p["missing"] for p in si["return_paths"]):
        return
    groups = []
    attempts = []
    choices = fit_stitch.available(board, report, fixed) if candidates else {}
    used = set()
    remaining = min(budget, 8192)
    for dp in sorted(candidates, key=lambda d: -rows[d["name"]]["after"]["layer_mismatch_mm"]):
        name = dp["name"]
        old = rows[name]["after"]
        if remaining < 128 or len(groups) >= 6:
            break
        geometry = _geometry(current, dp, old, si)
        if not geometry:
            continue
        signals, grounds = geometry
        optional = fit_stitch.select(current, choices, si, grounds, used)
        winner = None
        for sites in [{}, optional] if optional else [{}]:
            for reach in (16, 8, 3):
                if remaining < 128:
                    break
                model = _model(current, dp, signals, grounds, reach, True, sites)
                if model is None:
                    break
                limit = min(remaining, 384)
                result = linear_move.maximize(*model[:3], limit)
                event = dict(
                    pair=name,
                    reach_mil=reach,
                    stitch_indices=sorted(sites),
                    variables=len(model[0]),
                    constraints=len(model[2]),
                    pivots=result[1] if result else None,
                )
                attempts.append(event)
                remaining -= limit
                if not result:
                    continue
                for scale in (1.0, 0.875, 0.5):
                    trial = _build(current, model, result[0], scale)
                    moved = [i for i in sites if trial.vias[i] != current.vias[i]]
                    try:
                        new, last = _validate(current, trial, dp, old, si, z, series, grounds, sites)
                        if winner and not _prefer(new, winner[2]["after"]):
                            event["retained_fixed"] = True
                            break
                        if moved:
                            from . import ground_review

                            ground_review.review(trial, {trial.vias[i].net for i in moved})
                    except ValueError as exc:
                        event.setdefault("rejected", []).append(str(exc))
                        continue
                    group = dict(pair=name, reach_mil=reach, scale=scale, before=old, after=new, stitches=[])
                    winner = trial, last, group, moved
                    break
                else:
                    continue
                break
        if winner is None:
            continue
        current, si, group, moved = winner
        for i in moved:
            owner, k, _ = choices[i]
            moves = list(rows[owner]["moves"])
            moves[k] = dict(moves[k], after=list(_xy(current.vias[i])))
            rows[owner]["moves"] = moves
            used.add(i)
            group["stitches"].append(dict(index=i, owner=owner, move_index=k))
        rows[name]["after"] = group["after"]
        groups.append(group)
    if not groups:
        return
    if _open(current)[0]:
        raise ValueError("Open after joint layer optimization")
    raw = tracks(board)
    final = tracks(current)

    def changes(key):
        return [
            dict(index=i, before=a, after=b)
            for i, (a, b) in enumerate(zip(raw[key], final[key], strict=True))
            if a != b
        ]

    digest = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    ).hexdigest()
    proof = dict(
        groups=groups, attempts=attempts, lines=changes("lines"), vias=changes("vias"), before_sha256=digest
    )
    return current, dict(
        report,
        layer_fit=proof,
        pairs=list(rows.values()),
        channels=channels(current, series, z),
        drill_check=safe_drills(current, current.vias),
        return_paths=si["return_paths"],
        metrics=si["metrics"],
        issues=si["issues"],
    )
