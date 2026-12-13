"""Revisit a constrained signal tree after a supporting pair changes route."""

from __future__ import annotations

from dataclasses import asdict, replace

from . import signal_maze as sm
from .branch_route import safe_drills
from .control_maze import eligible
from .si import run_si
from .spacing import SpacingIndex, octagonal_track_gap, trace
from .via_relief import hole


def _targets(board, report, locked):
    changed = {
        name
        for item in report.get("pair_exchanges", ())
        if item["accepted"]
        for name in [item["primary"], *item["blockers"]]
    }
    if not changed or not any("track_pocket" in s for s in report.get("signal_searches", ())):
        return
    names = {n for row in report["pairs"] if row["name"] in changed for n in row["nets"]}
    rows = {r["net"]: r for r in report["signals"] if "stitch_exchange" not in r}
    allowed = eligible(board, locked) & rows.keys()
    for entry in reversed(report["signal_searches"]):
        n = entry["name"]
        event = entry.get("track_pocket")
        if n not in allowed or not event or "reason" in entry:
            continue
        if not any(h["net"] in names for h in event["constraints"]):
            continue
        if any(v.net == n and sm._xy(v) == tuple(event["site"]) for v in board.vias):
            yield n, event, rows[n]


def improve(board, report, z, locked, via_limit, budget):
    from . import route_pairs as rp

    reference = board.source.get("pair_reference_gap", 0)
    if not reference or not via_limit:
        return
    target = next(_targets(board, report, locked), None)
    if not target:
        return
    name, event, row = target
    anchors, _ = rp._access_pads(board, [], [name])
    pins = replace(board, comps=anchors).nets()[name]
    by_key = {p.key: p for p in pins}
    if len(by_key) != len(pins):
        return
    first = (by_key[event["pin"]], by_key[event["destination"]])
    old = [s for s in board.segs if s.net == name]
    prior = [v for v in board.vias if v.net == name]
    if len(prior) < 2:
        return
    # Give back some of the clearance consumed by the provisional site.
    # This additional preference applies only to the replacement tree.
    extra = min(1.0, reference / 10)
    fixed = rp._unroute(board, {name})
    strict = replace(fixed, source=dict(fixed.source, pair_reference_gap=reference + extra))
    index = SpacingIndex(strict, octagonal_tracks=True, octagonal_vias=True)
    log = sm._record(name)
    size = tuple(event["size"])
    for order in (first, first[::-1]):
        if log["checks"] >= budget:
            break
        tree = sm.SignalTree(strict, name, index, size, via_limit, log, min(budget, log["checks"] + 14000), z)
        try:
            lines, vias = tree.route(pins, first=order)
            length = sum(s.length for s in lines) * 0.0254
            if len(vias) >= len(prior) or length >= row["length_mm"] - 1e-7:
                continue
            rp._check_copper(replace(board, segs=lines, vias=vias), {name}, branched=True)
            if any(index.blocker(s, tree.gap) for s in [*map(trace, lines), *map(hole, vias)]):
                continue
            trial = replace(fixed, segs=fixed.segs + lines, vias=fixed.vias + vias)
            drills = safe_drills(trial, trial.vias)
            # Zero growth on every measured terminal pair including barrels.
            paths = sm._paths(board, trial, name, z, 0)
            if not all("before_mm" in p for p in paths):
                continue
            for path in paths:
                path.pop("before_mm")
            si = run_si(trial)
            rp._check_si(report, si, {name})
            opened, graph = rp._open(trial)
            if opened:
                continue
        except ValueError:
            continue
        pairs = [trace(s) for s in fixed.segs if s.net in index.pair]
        margin = min((octagonal_track_gap(hole(v), s) - reference for v in vias for s in pairs), default=None)
        if margin is not None and margin <= min(h["slack"] for h in event["constraints"]) + 1e-6:
            continue
        proof = dict(
            signal=name,
            order=[p.key for p in order],
            checks=log["checks"],
            extra_mil=extra,
            old_lines=list(map(asdict, old)),
            old_vias=list(map(asdict, prior)),
            new_margin_mil=margin,
        )
        update = dict(row, paths=paths, length_mm=length, lines=len(lines), vias=len(vias))
        return trial, dict(
            report,
            pocket_refit=proof,
            signals=[update if r["net"] == name else r for r in report["signals"]],
            drill_check=drills,
            metrics=si["metrics"],
            issues=si["issues"],
            return_paths=si["return_paths"],
            after=graph,
        )
