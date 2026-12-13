"""Shorten an indirect local branch by exchanging two freshly routed signal trees."""

from __future__ import annotations

from dataclasses import replace
from itertools import permutations

from . import signal_maze as sm
from .branch_route import safe_drills
from .spacing import SpacingIndex, trace
from .via_relief import hole


def _targets(board, rows, pins, launches):
    """Identify a long same-face detour with exactly one movable obstacle on the dogleg."""
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    candidates = []
    for n, row in rows.items():
        if n not in launches or len(pins[n]) != 3:
            continue
        root = sm._start(board, pins[n])
        a, b = [p for p in pins[n] if p != root]
        direct = sm._distance(sm._xy(a), sm._xy(b)) * 0.0254
        path = next(p for p in row["paths"] if set(p["terminals"]) == {a.key, b.key})
        if path["mm"] <= 2 * direct or any(p.through for p in pins[n]):
            continue
        width, gap, layers = sm.rules(board, n)
        for layer in layers:
            if root.on(layer) or not (a.on(layer) and b.on(layer)):
                continue
            for start, end in ((a, b), (b, a)):
                lines = sm._lines(n, layer, width, sm.dogleg(sm._xy(start), sm._xy(end)))
                obstacles = [o for s in lines for o in index.blockers(trace(s), gap)]
                owners = {o.net for o in obstacles}
                if len(owners) != 1 or any(o.kind not in ("Track", "Via") for o in obstacles):
                    continue
                other = next(iter(owners))
                if other in rows and len(pins[other]) == 3:
                    candidates.append((path["mm"] - direct, n, other, root, start, end))
    return sorted(candidates, key=lambda item: -item[0])


def _accept(tree, original, before, verify, z, growth):
    """Recheck the new copper in isolation and against every net that stays put."""
    n = tree.name
    lines, vias = tree.lines, tree.vias
    length = sum(s.length for s in lines) * 0.0254
    if len(vias) > before["vias"] or length > before["length_mm"] + 1e-7:
        raise ValueError("Tree growth")
    verify(replace(tree.board, segs=lines, vias=vias), {n}, branched=True)
    if any(tree.index.blocker(s, tree.gap) for s in [*map(trace, lines), *map(hole, vias)]):
        raise ValueError("Tree clearance")
    trial = replace(tree.board, segs=tree.board.segs + lines, vias=tree.board.vias + vias)
    if trial.source.get("hole_gap_mil"):
        safe_drills(trial, vias)
    paths = sm._paths(original, trial, n, z, growth)
    if any(p["mm"] > q["mm"] + min(1.0, growth * q["mm"]) + 1e-7 for p, q in zip(paths, before["paths"])):
        raise ValueError("Tree path growth")
    if sum(p["mm"] for p in paths) >= sum(p["mm"] for p in before["paths"]) - 1e-7:
        raise ValueError("No aggregate path improvement")
    return trial, dict(before, paths=paths, length_mm=length, lines=len(lines), vias=len(vias))


def improve(board, original, results, pins, launches, z, size, via_limit, budget, growth, verify, log):
    if not launches or not size or via_limit < 1:
        return board, results
    rows = {row["net"]: row for row in results}
    used = set()
    stats = sm._record("exchange")
    for _, n, other, root, a, b in _targets(board, rows, pins, launches):
        if stats["checks"] >= budget:
            break
        names = {n, other}
        if used & names:
            continue
        fixed = replace(
            board,
            segs=[s for s in board.segs if s.net not in names],
            vias=[v for v in board.vias if v.net not in names],
        )
        index = SpacingIndex(fixed, octagonal_tracks=True, octagonal_vias=True)
        event = dict(nets=[n, other], local=[a.key, b.key], accepted=False)
        log.append(event)
        initial = stats["checks"]
        try:
            tree = sm.SignalTree(fixed, n, index, size, 0, stats, min(budget, initial + 1500), z)
            tree.route([a, b], first=(a, b))
            tree.via_limit = via_limit
            tree.budget = min(budget, initial + 14000)
            if not tree.connect(root, tree.targets([a, b]), tree.width, tree.budget, launches[n]):
                raise ValueError("No trunk to reserved launch")
            partial, short = _accept(tree, original, rows[n], verify, z, growth)
        except ValueError as error:
            event.update(reason=str(error), checks=stats["checks"] - initial)
            continue
        neighbours = pins[other]
        orders = [
            ps
            for ps in permutations(neighbours, 2)
            if any(all(p.on(k) for p in ps) for k in sm.rules(board, other)[2])
        ]
        index = SpacingIndex(partial, octagonal_tracks=True, octagonal_vias=True)
        options = []
        for pair in orders[:6]:
            if stats["checks"] >= budget:
                break
            tree = sm.SignalTree(
                partial, other, index, size, via_limit, stats, min(budget, stats["checks"] + 30000), z
            )
            try:
                tree.route(neighbours, first=pair)
                trial, rebuilt = _accept(tree, original, rows[other], verify, z, growth)
            except ValueError:
                continue
            options.append((trial, rebuilt))
        event["checks"] = stats["checks"] - initial
        if not options:
            event["reason"] = "No improving joint replacement"
            continue
        board, rebuilt = min(options, key=lambda item: (item[1]["vias"], item[1]["length_mm"]))
        event.update(
            accepted=True,
            removed_vias=sum(rows[k]["vias"] for k in names) - short["vias"] - rebuilt["vias"],
            saved_mm=sum(rows[k]["length_mm"] for k in names) - short["length_mm"] - rebuilt["length_mm"],
        )
        rows[n], rows[other] = short, rebuilt
        used.update(names)
    return board, list(rows.values())
