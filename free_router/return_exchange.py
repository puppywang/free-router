"""Replace an unnecessary signal transition with a shared reference stitch."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import replace

from . import ground_review
from . import return_balance as rb
from . import signal_maze as sm
from .branch_route import safe_drills
from .bundle_job import tracks
from .control_maze import eligible, protected
from .layout_relief import source_text
from .model import Via, is_gnd
from .return_refit import no_regression
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap, run_si
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside


def _available(board, report, locked):
    targets = set(report.get("ground_targets", ())) - set(locked) - protected(board)
    result = {}
    # A through ground via cannot bridge references on different nets.
    for path in report.get("return_paths", ()):
        if path["need"] != "via" or path["missing"] or len(path["plane_nets"]) != 1:
            continue
        g = path["plane_nets"][0]
        if g not in targets or not is_gnd(g) or len(board.planes.get(g, ())) < 2:
            continue
        if not {ref.split("/", 1)[0] for ref in path["refs"]} <= set(board.planes[g]):
            continue
        result.setdefault(g, []).append(path)
    return result


def _donors(board, report, locked):
    excluded = set(locked)
    for key in ("rail_targets", "planar_targets", "distribution_targets", "feed_targets"):
        excluded.update(report.get(key, ()))
    excluded.update(p["net"] for p in report.get("return_paths", ()))
    allowed = eligible(board, excluded)
    pins = board.nets()
    for row in report["signals"]:
        n = row["net"]
        if n not in allowed or "stitch_exchange" in row or row.get("vias") != 2 or len(pins[n]) != 2:
            continue
        a, b = pins[n]
        if a.through or b.through or len(a.layers) != 1 or len(b.layers) != 1 or a.layers & b.layers:
            continue
        vias = [v for v in board.vias if v.net == n]
        if len(vias) == 2 and len({(v.d, v.drill) for v in vias}) == 1:
            yield n, (vias[0].d, vias[0].drill)


def _shorter(board, name, pins, size, z, log, limit):
    from .route_pairs import _check_copper, _unroute

    fixed = _unroute(board, {name})
    index = SpacingIndex(fixed, octagonal_tracks=True, octagonal_vias=True)
    original = sum(s.length for s in board.segs if s.net == name)
    width, gap, layers = sm.rules(board, name)
    if not all(p.layers.intersection(layers) for p in pins):
        return
    pitch = max(width, gap)
    # Reverse the expansion as well as changing pitch. The two pad-centred
    # grids may offer entirely different transition sites.
    for scale in (0.7, 1.0, 1.25):
        for start, end in (pins, pins[::-1]):
            if log["checks"] >= limit:
                return
            tree = sm.SignalTree(fixed, name, index, size, 1, log, min(limit, log["checks"] + 3200), z)
            try:
                if not tree.connect(start, tree.targets([end]), round(pitch * scale, 5), tree.budget):
                    continue
                lines, vias = tree.lines, tree.vias
                if len(vias) != 1 or sum(s.length for s in lines) >= original - 1e-6:
                    continue
                _check_copper(replace(board, segs=lines, vias=vias), {name}, branched=True)
                if any(index.blocker(o, gap) for o in [*map(trace, lines), *map(hole, vias)]):
                    continue
                trial = replace(fixed, segs=fixed.segs + lines, vias=fixed.vias + vias)
                safe_drills(trial, vias)
                (path,) = sm._paths(board, trial, name, z, 0)
                if "before_mm" not in path or path["mm"] >= path["before_mm"] - 1e-7:
                    continue
                return trial, path
            except ValueError:
                continue


def _rank(board, paths, ground, size, config, log, limit):
    layers = board.planes[ground]
    points = [tuple(r["at"]) for r in paths]
    fixed = [rb._xy(v) for v in board.vias if v.net == ground] + [
        (p.x, p.y) for p in board.nets()[ground] if p.through
    ]
    if not fixed or not paths or len(paths) > 96:
        return
    old = [min(math.dist(p, t) for p in fixed) for t in points]
    index = SpacingIndex(board, octagonal_vias=True, octagonal_tracks=True, via_track_margin=0.25)
    gap = max(sm.rules(board, ground)[1], index.gaps.get(("Via", "Via"), 0))
    fills = _fills(source_text(board), ground, tuple(board.source["dsn_to_board_offset"]))
    pm = PlaneMap(board, config)
    if not fills or ground not in pm.idx:
        return
    chosen = None
    seen = set()

    def test(sites, cap):
        nonlocal chosen
        for point in sites:
            if log["checks"] >= cap:
                break
            pt = tuple(round(x, 4) for x in point)
            if pt in seen:
                continue
            seen.add(pt)
            log["checks"] += 1
            distances = [min(d, math.dist(pt, t)) for d, t in zip(old, points)]
            # Only add a stitch that actually lowers the longest return.
            if max(distances) > max(old) - 0.1:
                continue
            score = (tuple(sorted(distances, reverse=True)), pt)
            if chosen and score >= chosen[0]:
                continue
            v = Via(ground, *pt, *size)
            obj = hole(v)
            if (
                not inside(board, obj)
                or index.blocker(replace(obj, net=""), gap)
                or (index.plane_guard and index.blocker(obj, gap))
            ):
                continue
            if not _covered(pm, ground, layers, pt, obj.radius) or not _annulus(fills, layers, pt, obj.radius):
                continue
            try:
                safe_drills(board, [v])
            except ValueError:
                continue
            chosen = score, v

    test(rb._rings(board, sorted(paths, key=lambda r: -r["nearest_mil"]), size, gap), max(0, limit - 150))
    # Axial gaps between the coarse rings can be narrower than one wire.
    # Spend the remaining samples around the longest uncovered transition.
    worst = points[old.index(max(old))]
    step = max(max(old) / 22, size[0] / 5)
    test(
        (
            (worst[0] + i * step, worst[1] + j * step)
            for i in range(-22, 23)
            for j in range(-22, 23)
            if math.hypot(i, j) * step < max(old)
        ),
        limit - 150,
    )
    for step in (2, 0.5, 0.125):
        if not chosen:
            break
        v = chosen[1]
        test(((v.x + i * step, v.y + j * step) for i in range(-3, 4) for j in range(-3, 4)), limit)
    if chosen:
        return chosen[1], max(old), chosen[0][0][0]


def optimize(board, report, locked, z, budget):
    from .route_pairs import _access_pads, _check_si, _open

    if (
        budget < 256
        or report.get("return_exchange")
        or not all(board.source.get(k) for k in ("dsn", "hole_gap_mil", "editor_gaps"))
    ):
        return
    grounds = _available(board, report, locked)
    donors = sorted(_donors(board, report, locked)) if grounds else []
    if not donors:
        return
    anchors, _ = _access_pads(board, [], [n for n, _ in donors])
    pins = replace(board, comps=anchors).nets()
    first = run_si(board)
    if any(p["missing"] for p in first["return_paths"]):
        return
    current = board
    log = sm._record("return")
    updates = {}
    events = []
    limit = min(64000, budget)
    for name, size in donors:
        if log["checks"] >= limit - 256 or len(events) >= 4:
            break
        result = _shorter(current, name, pins[name], size, z, log, min(limit - 256, log["checks"] + 10000))
        if not result:
            continue
        temp, path = result
        for g, paths in sorted(grounds.items(), key=lambda item: -max(p["nearest_mil"] for p in item[1])):
            best = _rank(temp, paths, g, size, first["config"], log, min(limit, log["checks"] + 6400))
            if not best:
                continue
            via, old, new = best
            trial = replace(temp, vias=temp.vias + [via])
            try:
                last = run_si(trial)
                _check_si(first, last, {name} | {s["net"] for s in first["return_paths"]})
                if not no_regression(first, last) or _open(trial)[0]:
                    continue
                safe_drills(trial, trial.vias)
            except ValueError:
                continue
            updates[name] = path
            events.append(dict(signal=name, ground=g, site=rb._xy(via), old_max_mil=old, new_max_mil=new))
            current = trial
            break
    if not events:
        return
    ground_review.review(current, {e["ground"] for e in events})
    final = run_si(current)
    raw = tracks(board)
    names = set(updates)
    old = {k: [(i, v) for i, v in enumerate(raw[k]) if v[0] in names] for k in ("lines", "vias")}
    digest = hashlib.sha256(
        json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    ).hexdigest()
    proof = dict(events=events, checks=log["checks"], old=old, before_sha256=digest)
    signals = []
    for row in report["signals"]:
        n = row["net"]
        if n in updates:
            lines = [s for s in current.segs if s.net == n]
            path = dict(updates[n])
            path.pop("before_mm")
            row = dict(
                row, paths=[path], lines=len(lines), vias=1, length_mm=sum(s.length for s in lines) * 0.0254
            )
        signals.append(row)
    return current, dict(
        report,
        return_exchange=proof,
        signals=signals,
        drill_check=safe_drills(current, current.vias),
        metrics=final["metrics"],
        issues=final["issues"],
        return_paths=final["return_paths"],
    )
