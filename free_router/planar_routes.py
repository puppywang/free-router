"""Route explicitly single-face circuits and recognised crystal legs before the multilayer maze."""

from __future__ import annotations

import math
import re
from dataclasses import replace
from itertools import permutations

from . import signal_maze as sm
from .control_maze import protected
from .io_easyeda import _dsn_layer
from .semantic import _is_cap, gnd_nets
from .si import SI_DEFAULTS, classify_nets
from .spacing import SpacingIndex, trace


def _crystal(board, pads):
    """Look for a crystal, its controller and optionally a two-terminal load capacitor."""
    if len(pads) not in (2, 3):
        return None
    crystal = [
        p
        for p in pads
        if any(k in board.comps[p.comp].fp.upper() for k in ("CRYSTAL", "XTAL"))
        or p.comp.upper().startswith("Y")
    ]
    if len(crystal) != 1:
        return None
    other = [p for p in pads if p != crystal[0]]
    cpu = [p for p in other if len(board.comps[p.comp].pads) > 2 and not board.comps[p.comp].is_connector]
    grounds = gnd_nets(board)
    if len(cpu) != 1 or any(
        not _is_cap(board.comps[p.comp]) or not any(q.net in grounds for q in board.comps[p.comp].pads)
        for p in other
        if p != cpu[0]
    ):
        return None
    crystal_legs = {p.net for p in board.comps[crystal[0].comp].pads if p.net and p.net not in grounds}
    if len(crystal_legs) != 2 or not crystal_legs.issubset(p.net for p in board.comps[cpu[0].comp].pads):
        return None
    return cpu[0].key, crystal[0].key


def infer(board, names, locked):
    """Do not relax the ordinary-net or prewire filters, even for neighbouring circuits."""
    if not names:
        return {}
    spec = board.source.get("spec", {})
    rules = spec.get("net_rules", {})
    cfg = {**SI_DEFAULTS, **(spec.get("analysis") or {})}
    classes = classify_nets(board, cfg)
    fixed = set(locked) | protected(board) | set(board.planes) | gnd_nets(board)
    fixed.update(d[k] for d in board.diff_pairs for k in ("p", "n"))
    fixed.update(s.net for s in board.segs + board.vias)
    plan = {}
    groups = board.nets()
    for net in sorted(set(names) - fixed):
        if any(re.search(rx, net, re.I) for rx in cfg.get("si_critical") or ()):
            continue
        pads = groups.get(net, [])
        if len(pads) < 2 or len({p.key for p in pads}) != len(pads) or any(p.through for p in pads):
            continue
        category = classes.get(net, {}).get("class")
        rule = rules.get(net, {})
        declared = {_dsn_layer(k) for k in rule.get("layers", [])}
        faces = [
            k
            for k in ("Top", "Bottom")
            if k in board.layers and all(p.on(k) and p.geometry_exact_on(k) for p in pads)
        ]
        if len(faces) != 1 or faces[0] not in sm.rules(board, net)[2]:
            continue
        first = None
        if category == "clock":
            first = _crystal(board, pads)
            if not first:
                continue
            kind = "crystal"
        elif (
            category in ("normal", None)
            and declared == set(faces)
            and rule.get("width")
            and rule.get("clearance")
        ):
            kind = "single_face"
            # Keep the path between an IC and its inductor off the bootstrap capacitor.
            inductors = [
                p for p in pads if p.comp.upper().startswith("L") and len(board.comps[p.comp].pads) == 2
            ]
            active = [p for p in pads if len(board.comps[p.comp].pads) > 2]
            if len(inductors) == len(active) == 1:
                first = active[0].key, inductors[0].key
                kind = "inductor"
        else:
            continue
        plan[net] = dict(kind=kind, layer=faces[0], trunk=first)
    return plan


def complete(board, plan, anchors, z, budget, report, verify):
    """Choose the best tree among different terminal orders. Never spend a via here."""
    if not plan:
        return board, []
    pins = replace(board, comps=anchors).nets()
    current = board
    results = []
    for name in sorted(plan, key=lambda n: sm._sort_key(board, pins, n)):
        spec = plan[name]
        pads = pins[name]
        index = SpacingIndex(current, octagonal_tracks=True, octagonal_vias=True)
        log = sm._record(name)
        log.update(planar=spec, round=0, reserved=False)
        report["signal_searches"].append(log)
        if spec["trunk"]:
            lookup = {p.key: p for p in pads}
            pair = tuple(lookup[key] for key in spec["trunk"])
            orders = [pair, pair[::-1]]
        else:
            orders = sorted(permutations(pads, 2), key=lambda ps: -math.dist(*map(sm._xy, ps)))[:6]
        options = []
        for i, pair in enumerate(orders):
            limit = log["checks"] + (budget - log["checks"]) // (len(orders) - i)
            tree = sm.SignalTree(current, name, index, None, 0, log, limit, z)
            try:
                lines, vias = tree.route(pads, first=pair)
                if vias or any(s.layer != spec["layer"] for s in lines):
                    raise ValueError("Nonplanar local circuit")
                verify(replace(current, segs=lines, vias=[]), {name}, branched=True)
                if any(index.blocker(trace(s), tree.gap) for s in lines):
                    raise ValueError("Local circuit clearance")
                trial = replace(current, segs=current.segs + lines)
                paths = sm._paths(board, trial, name, z, 0.0)
                length = sum(s.length for s in lines) * 0.0254
                row = dict(
                    net=name,
                    lines=len(lines),
                    vias=0,
                    paths=paths,
                    length_mm=length,
                    width_mil=tree.width,
                    planar=spec,
                )
                options.append((length, len(lines), trial, row))
            except ValueError as e:
                log.setdefault("rejected", []).append(str(e))
        if not options:
            log["reason"] = "No legal direct single-face tree"
            raise ValueError(log["reason"] + " on " + name)
        _, _, current, row = min(options, key=lambda v: v[:2])
        results.append(row)
    return current, results
