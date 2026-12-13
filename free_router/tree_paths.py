"""Read branched planar lengths and the ordered layer changes from explicit copper."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import replace

from .copper import CopperGraph
from .link_job import require
from .refine import pair_nets
from .transit import _spacing


def _paths(board, n, driver, coverage=None):
    adj = defaultdict(list)
    count = 0

    def edge(a, b, length, index=None):
        nonlocal count
        adj[a].append((b, length, index))
        adj[b].append((a, length, index))
        count += 1

    for i, s in enumerate(board.segs):
        if s.net != n:
            continue
        require(
            s.arc < 0 and s.layer in ("Top", "Bottom") and s.length > 0 and s.scale == 1, "Invalid tree edge"
        )
        x, y = abs(s.x2 - s.x1), abs(s.y2 - s.y1)
        require(min(x, y, abs(x - y)) <= 2e-5, "Non-octilinear tree segment")
        edge((s.layer, s.x1, s.y1), (s.layer, s.x2, s.y2), s.length, i)
    for v in board.vias:
        if v.net == n:
            edge(("Top", v.x, v.y), ("Bottom", v.x, v.y), 0.0)
    require(count and len(adj) == count + 1, "Missing, cyclic or split tree on " + n)
    pads = {}
    for p in board.nets()[n]:
        sites = [u for u in adj if p.on(u[0]) and math.dist(u[1:], (p.x, p.y)) < 0.101]
        require(len(sites) == 1 and p.key not in pads, "Ambiguous tree endpoint at " + p.key)
        pads[p.key] = sites[0]
    require(
        len(set(pads.values())) == len(pads) and all(len(adj[v]) > 1 or v in pads.values() for v in adj),
        "Repeated or dangling tree terminal",
    )
    (src,) = [p for p in board.nets()[n] if p.comp == driver]
    path = {pads[src.key]: (0.0, [pads[src.key][0]], ())}
    queue = [pads[src.key]]
    upstream = {}
    for here in queue:
        dist, layers, transitions = path[here]
        for u, dl, index in adj[here]:
            if u not in path:
                upstream[u] = here, index
                changed = u[0] != here[0]
                path[u] = (
                    dist + dl,
                    layers + [u[0]] if changed else layers,
                    transitions + (u[1:],) if changed else transitions,
                )
                queue.append(u)
    require(len(path) == len(adj), "Disconnected tree on " + n)
    if coverage is not None:
        for key, node in pads.items():
            while node in upstream:
                node, index = upstream[node]
                if index is not None:
                    coverage.setdefault(index, set()).add(key)
    distances = dict(
        net=n,
        origin=src.key,
        endpoints={
            k: dict(planar_mm=path[v][0] * 0.0254, layers=path[v][1]) for k, v in pads.items() if k != src.key
        },
        total_mm=sum(s.length for s in board.segs if s.net == n) * 0.0254,
        vias=sum(v.net == n for v in board.vias),
    )
    return distances, {key: path[v][2] for key, v in pads.items()}


def tuning_region(board, tree, net, target):
    """Select a common trunk or an exclusive branch from its actual downstream terminals."""
    coverage = {}
    _paths(board, net, tree.host, coverage)
    switch = tree.switches[pair_nets(tree.pair).index(net)]
    refs = {"clamp": tree.clamp, "connector": tree.socket, "switch": switch}
    keys = {k: next(p.key for p in board.comps[r].pads if p.net == net) for k, r in refs.items()}
    terminals = set(keys.values())
    wanted = terminals if target == "clamp" else {keys[target]}
    return {i for i, pads in coverage.items() if pads & terminals == wanted}


def _paired(a, b):
    """The ith barrel needs its own mate on the same branch in traversal order."""
    require(
        len(a) == len(b) and all(math.dist(v, w) <= 60 for v, w in zip(a, b)),
        "Missing ordered pair of transitions",
    )


def measure(board, d):
    legs, barrels = zip(*(_paths(board, n, d.host) for n in pair_nets(d.pair)))
    out = dict(p=legs[0], n=legs[1])
    for key, refs in (("clamp", (d.clamp,) * 2), ("connector", (d.socket,) * 2), ("switch", d.switches)):
        ends = []
        paths = []
        for leg, ref, sites in zip(legs, refs, barrels):
            (pad,) = [p for p in board.comps[ref].pads if p.net == leg["net"]]
            ends.append(leg["endpoints"][pad.key])
            paths.append(sites[pad.key])
        _paired(*paths)
        require(ends[0]["layers"] == ends[1]["layers"], "Asymmetric layer transitions to " + ref)
        out[key + "_delta_mm"] = ends[0]["planar_mm"] - ends[1]["planar_mm"]
        out[key + "_layers"] = ends[0]["layers"]
    return out


def inspect(board, trees, limit):
    require(len(trees) == 2 and math.isfinite(limit) and limit > 0, "Invalid tree check")
    names = trees[0].names | trees[1].names
    _spacing(board, names)
    results = {}
    pattern = []
    for d in trees:
        row = measure(board, d)
        bound = min(d.pair.get("max_skew_mm", limit), limit)
        require(
            abs(row["clamp_delta_mm"]) <= bound + 1e-7 and row["clamp_layers"] == ["Top"],
            "Driver-to-clamp skew or layer change",
        )
        require(
            max(abs(row[k + "_delta_mm"]) for k in ("connector", "switch")) <= bound + 1e-7,
            "Connector or switch branch skew",
        )
        count = row["p"]["vias"]
        require(count == row["n"]["vias"] and count <= 2, "Unexpected barrel count")
        require(
            row["connector_layers"] == (["Top", "Bottom"] if count else ["Top"])
            and row["switch_layers"] == (["Top", "Bottom", "Top"] if count == 2 else ["Top"]),
            "Unexpected branch topology",
        )
        pattern.append(count)
        results[row["p"]["net"]] = row
    require(pattern in ([0, 2], [1, 1]), "Unrecognized paired transition pattern")
    return results


def contacts(board, trees):
    """Measure the same copper-contact distances on arbitrary parents and generated trees."""
    g = CopperGraph(replace(board, planes={}))
    result = {}
    for d in trees:
        taps = {}
        for refs in ((d.clamp,) * 2, (d.socket,) * 2, d.switches):
            legs = []
            for n, ref in zip(pair_nets(d.pair), refs):
                a, z = [next(p for p in board.comps[k].pads if p.net == n) for k in (d.host, ref)]
                row = g.pad_path(a, z)
                require(row is not None, "No copper path to " + z.key)
                legs.append(dict(net=n, pad=z.key, mm=row[0] * 0.0254, vias=row[1]))
            taps[" / ".join(dict.fromkeys(refs))] = dict(legs=legs, skew_mm=abs(legs[0]["mm"] - legs[1]["mm"]))
        result[d.pair["p"]] = taps
    return result


def compare(prior, board, trees, limit):
    old, new = contacts(prior, trees), contacts(board, trees)
    bounds = {d.pair["p"]: min(limit, d.pair.get("max_skew_mm", limit)) for d in trees}
    for name, rows in new.items():
        for ref, row in rows.items():
            before = old[name][ref]
            require(
                row["skew_mm"] <= min(bounds[name], before["skew_mm"]) + 1e-7
                and all(v["vias"] <= u["vias"] for u, v in zip(before["legs"], row["legs"])),
                "Path regression to " + ref,
            )
    return dict(before=old, after=new)
