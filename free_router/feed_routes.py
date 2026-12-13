"""Wide switched-supply trees with one plated load and two grounded bypass components."""

from __future__ import annotations

import math
import re
from dataclasses import replace
from itertools import permutations

from . import signal_maze as sm
from .control_maze import protected
from .model import Via
from .semantic import _is_cap, gnd_nets, power_nets
from .spacing import SpacingIndex, trace
from .via_relief import hole


def infer(board, names, locked):
    if not names:
        return {}
    spec = board.source.get("spec", {})
    table = spec.get("net_rules", {})
    banned = set(locked) | protected(board) | set(board.planes)
    banned.update(s.net for s in board.segs + board.vias)
    banned.update(dp[leg] for dp in board.diff_pairs for leg in ("p", "n"))
    pins = board.nets()
    grounds = gnd_nets(board)
    plan = {}
    for n in sorted((set(names) & power_nets(board)) - banned):
        if any(re.search(rx, n, re.I) for rx in (spec.get("analysis") or {}).get("si_critical") or ()):
            continue
        rule = table.get(n, {})
        pads = pins.get(n, [])
        if (
            len(pads) != 4
            or len({p.comp for p in pads}) != 4
            or not (rule.get("clearance") and rule.get("width"))
        ):
            continue
        load = [p for p in pads if p.through and board.comps[p.comp].is_connector]
        caps = [
            p
            for p in pads
            if not p.through
            and _is_cap(board.comps[p.comp])
            and any(other.net in grounds for other in board.comps[p.comp].pads)
        ]
        drivers = [
            p
            for p in pads
            if not p.through and len(board.comps[p.comp].pads) > 2 and not board.comps[p.comp].is_connector
        ]
        if len(load) == 1 and len(caps) == 2 and len(drivers) == 1:
            plan[n] = dict(driver=drivers[0].key, load=load[0].key, caps=[p.key for p in caps])
    return plan


def _score(row):
    """Count the worst bypass path to the load as well as the driver's path."""
    feed = row["feed"]
    to_load = {
        next(p for p in path["terminals"] if p != feed["load"]): path["mm"]
        for path in row["paths"]
        if feed["load"] in path["terminals"]
    }
    row["cap_to_load_mm"] = {p: to_load[p] for p in feed["caps"]}
    return row["length_mm"] + row["trunk_mm"] + max(row["cap_to_load_mm"].values()) + 0.5 * row["vias"]


def reserve_bridges(board, plan, anchors, log):
    """Protect a same-face driver to capacitor path before routing a mirrored trunk.

    Cutting this bridge strands two outer terminals. Each may then need a
    separate via in addition to the one needed for the opposite face.
    """
    areas = list(board.source.get("keepouts", ()))
    pins = replace(board, comps=anchors)
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    for name, top in plan.items():
        driver = pins.pad(top["driver"])
        caps = [pins.pad(k) for k in top["caps"]]
        if all(p.layers == driver.layers for p in caps):
            continue
        tree = sm.SignalTree(board, name, index, None, 0, sm._record(name), 12)
        for cap in caps:
            if cap.layers != driver.layers:
                continue
            layer = next(k for k in tree.layers if cap.on(k))
            a, b = sm._xy(cap), sm._xy(driver)
            for points in (sm.dogleg(a, b), sm.dogleg(b, a)[::-1]):
                lines = sm._lines(name, layer, tree.width, points)
                if lines and all(tree.clear(trace(s)) for s in lines):
                    areas.extend(
                        dict(
                            owner=name,
                            layer=layer,
                            points=sm._ends(s),
                            radius=s.w / 2,
                            kind="Track",
                            exact=True,
                        )
                        for s in lines
                    )
                    log.append(dict(net=name, layer=layer, points=points))
                    break
    return replace(board, source=dict(board.source, keepouts=areas))


def _retap(current, candidate, row, pads, index, size, via_limit, budget, log, z, verify):
    """Reconnect a plated load to a new tap closer to its driver on the outer face."""
    name = row["net"]
    if not size or row["vias"] >= via_limit or not row["vias"]:
        return candidate, row
    driver, load = [next(p for p in pads if p.key == row["feed"][key]) for key in ("driver", "load")]
    lines = [s for s in candidate.segs if s.net == name]
    vias = [v for v in candidate.vias if v.net == name]
    # The branch must be an isolated inner-layer chain ending at a via.
    # Never break an arbitrary junction or an existing surface connection.
    branch = [s for s in lines if s.layer not in ("Top", "Bottom")]
    if not branch or len({s.layer for s in branch}) != 1 or sm._ends(branch[0])[0] != sm._xy(load):
        return candidate, row
    if any(sm._ends(s)[1] != sm._ends(t)[0] for s, t in zip(branch, branch[1:])):
        return candidate, row
    tail = sm._ends(branch[-1])[1]
    kept = [s for s in lines if s not in branch]
    if not any((v.x, v.y) == tail for v in vias) or len({s.layer for s in kept if tail in sm._ends(s)}) != 2:
        return candidate, row
    tree = sm.SignalTree(current, name, index, size, 0, log, budget, z)
    tree.vias = vias
    sites = {}
    for s in kept:
        if not driver.on(s.layer):
            continue
        count = math.ceil(s.length / max(size[1], tree.width / 4))
        for i in range(count + 1):
            if log["checks"] >= budget:
                return candidate, row
            pt = sm._round((s.x1 + (s.x2 - s.x1) * i / count, s.y1 + (s.y2 - s.y1) * i / count))
            if tree.via(pt, ()):
                sites[pt] = s
    if not sites:
        return candidate, row
    try:
        if not tree.connect(load, {branch[0].layer: sorted(sites)}, tree.width, budget):
            return candidate, row
        pt = sm._ends(tree.lines[-1])[1]
        s = sites[pt]
        if pt not in sm._ends(s):
            i = kept.index(s)
            kept[i : i + 1] = [replace(s, x2=pt[0], y2=pt[1]), replace(s, x1=pt[0], y1=pt[1])]
        updated = kept + tree.lines
        holes = vias + [Via(name, *pt, *size)]
        verify(replace(current, segs=updated, vias=holes), {name}, branched=True)
        trial = replace(current, segs=current.segs + updated, vias=current.vias + holes)
        paths = sm._paths(current, trial, name, z, 0.0)
    except ValueError:
        return candidate, row
    length = sum(s.length for s in updated) * 0.0254
    trunk = next(p["mm"] for p in paths if set(p["terminals"]) == {driver.key, load.key})
    if length >= row["length_mm"] or trunk >= row["trunk_mm"]:
        return candidate, row
    changed = dict(row, lines=len(updated), vias=len(holes), length_mm=length, trunk_mm=trunk, paths=paths)
    if _score(changed) >= _score(row):
        return candidate, row
    log["retap"] = dict(at=pt, before_trunk_mm=row["trunk_mm"], before_length_mm=row["length_mm"])
    return trial, changed


def complete(board, plan, anchors, z, size, via_limit, budget, report, verify):
    """Explore alternative roots and junctions before allocating channels to other signals."""
    if not plan:
        return board, []
    current = board
    results = []
    pins = replace(board, comps=anchors).nets()
    for name, topology in plan.items():
        pads = pins[name]
        index = SpacingIndex(current, octagonal_tracks=True, octagonal_vias=True)
        log = sm._record(name)
        log.update(feed=topology, round=0, reserved=False)
        report["signal_searches"].append(log)
        options = []
        orders = list(permutations(pads, 2))
        for i, pair in enumerate(orders):
            limit = log["checks"] + min(9000, (budget - log["checks"]) // (len(orders) - i))
            tree = sm.SignalTree(current, name, index, size, via_limit, log, limit, z)
            try:
                lines, vias = tree.route(pads, first=pair)
                if len(vias) > via_limit:
                    continue
                verify(replace(current, segs=lines, vias=vias), {name}, branched=True)
                if any(index.blocker(s, tree.gap) for s in [*map(trace, lines), *map(hole, vias)]):
                    continue
                trial = replace(current, segs=current.segs + lines, vias=current.vias + vias)
                paths = sm._paths(board, trial, name, z, 0.0)
            except ValueError:
                continue
            length = sum(s.length for s in lines) * 0.0254
            trunk = next(p for p in paths if set(p["terminals"]) == {topology["driver"], topology["load"]})
            row = dict(
                net=name,
                lines=len(lines),
                vias=len(vias),
                paths=paths,
                length_mm=length,
                width_mil=tree.width,
                feed=topology,
                trunk_mm=trunk["mm"],
            )
            options.append((_score(row), len(vias), trial, row))
        log["solutions"] = len(options)
        if not options:
            log["reason"] = "No legal wide feed"
            raise ValueError(log["reason"] + " on " + name)
        _, _, candidate, row = min(options, key=lambda v: v[:2])
        current, row = _retap(current, candidate, row, pads, index, size, via_limit, budget, log, z, verify)
        results.append(row)
    return current, results
