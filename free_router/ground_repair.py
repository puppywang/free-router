"""Recover a sealed plane exit by rerouting only the intersecting new signal traces."""

from __future__ import annotations

from dataclasses import asdict, replace
from itertools import permutations

from . import ground_routes as gr
from . import signal_maze as sm
from .branch_route import safe_drills
from .control_maze import eligible
from .spacing import SpacingIndex, trace
from .via_relief import hole


def candidates(board, original, rows, locked):
    nets = board.nets()
    allowed = eligible(board, locked)
    fixed = {v.net for v in original.segs + original.vias + board.vias}
    allowed -= fixed
    return {
        row["net"]
        for row in rows
        if row["net"] in allowed
        and "stitch_exchange" not in row
        and not row["vias"]
        and len(nets[row["net"]]) == 2
    }


def _replace(board, victims, lines, vias=()):
    return replace(
        board, segs=[s for s in board.segs if s.net not in victims] + lines, vias=board.vias + list(vias)
    )


def _plan(board, name, pending, allowed, anchors, size, log, budget):
    # Suppress only the traces in a private view. Pads, drills, protected copper,
    # constraints, and the complete set of return sites remain in the index.
    preview = _replace(board, allowed, [])
    tree, pins = gr._build(preview, name, anchors, size, budget, log)
    for pad in pending:
        p = pins[pad.key]
        if not (
            gr._launch(tree, p, tree.width, 65, 5)
            or gr._launch(tree, p, tree.width, 101, 3, grid=True)
            or gr._launch(tree, p, tree.width, 130, 2)
        ):
            raise ValueError("No movable ground obstruction at " + p.key)
    vias = tree.vias[sum(v.net == name for v in board.vias) :]
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    victims = set()
    for shape in [*map(trace, tree.lines), *map(hole, vias)]:
        for hit in index.blockers(shape, tree.gap):
            if hit.net not in allowed or hit.kind != "Track":
                raise ValueError("Fixed obstacle on ground path")
            victims.add(hit.net)
    if not 1 <= len(victims) <= 2:
        raise ValueError("No local ground exchange")
    fixed = _replace(board, victims, tree.lines, vias)
    safe_drills(fixed, vias)
    return fixed, victims, tree.lines, vias


def recover(board, name, pending, state, *, original, rows, locked, anchors, size, budget, z, growth, verify):
    allowed = candidates(board, original, rows, locked)
    if not allowed or state["checks"] >= budget:
        return
    log = sm._record(name)
    log.update(checks=state["checks"], launches={})
    try:
        fixed, victims, lines, vias = _plan(board, name, pending, allowed, anchors, size, log, budget)
    except ValueError:
        return
    by_name = {row["net"]: row for row in rows}
    pins = replace(board, comps=anchors).nets()
    checks = log["checks"] - state["checks"]
    for order in permutations(sorted(victims)):
        trial = fixed
        replacements = {}
        try:
            for net in order:
                index = SpacingIndex(trial, octagonal_tracks=True, octagonal_vias=True)
                tree = sm.SignalTree(trial, net, index, size, 0, log, min(budget, log["checks"] + 16000), z)
                segs, _ = tree.route(pins[net])
                verify(replace(trial, segs=segs, vias=[]), {net}, branched=True)
                if any(index.blocker(trace(s), tree.gap) for s in segs):
                    raise ValueError("Ground repair trace clearance")
                trial = _replace(trial, (), segs)
                # Bound detours against both the freshly routed automatic result
                # and any pre-existing terminal path on the input board.
                sm._paths(board, trial, net, z, growth)
                paths = sm._paths(original, trial, net, z, growth)
                replacements[net] = dict(
                    by_name[net], paths=paths, lines=len(segs), length_mm=sum(s.length for s in segs) * 0.0254
                )
        except ValueError:
            continue
        evidence = dict(
            ground=name,
            pins=sorted(log["launches"]),
            order=list(order),
            checks=log["checks"] - state["checks"],
            preview_checks=checks,
            prior_checks=state["checks"],
            lines=list(map(asdict, lines)),
            vias=list(map(asdict, vias)),
            removed=[asdict(s) for s in board.segs if s.net in victims],
        )
        return trial, replacements, log, evidence
