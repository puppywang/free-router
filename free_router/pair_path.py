"""Measure point-to-point copper paths with a separate graph per physical layer."""
from __future__ import annotations

import heapq
import math
from collections import defaultdict
from dataclasses import replace
from itertools import combinations

from .copper import CopperGraph

MIL_MM = 0.0254


def validate_z(board, z):
    if (not isinstance(z, dict) or set(z) != set(board.layers) or len(z) < 2
            or board.layers[0] != "Top" or board.layers[-1] != "Bottom"
            or any(type(v) not in (float, int) or not math.isfinite(v) for v in z.values())
            or any(z[a] >= z[b] for a, b in zip(board.layers, board.layers[1:]))):
        raise ValueError("Provide increasing copper centre heights in mm for every board layer")


def _landing(pad, layers):
    if pad.through:
        return "Top", "pad:" + pad.key
    choices = [layer for layer in layers if pad.on(layer)]
    if len(choices) != 1:
        raise ValueError(f"Ambiguous landing at {pad.key}")
    return choices[0], "pad:" + pad.key


def _path(board, pads, z, *, branched=False, _graphs=None, _prefix=False):
    """Pad-centre path, including plated-pin barrels from the Top reference."""
    net = pads[0].net
    start, end = (_landing(p, board.layers) for p in pads)
    contacts = board.nets()[net] if branched else pads
    segs = [s for s in board.segs if s.net == net]
    vias = [v for v in board.vias if v.net == net]
    layers = {s.layer for s in segs} | {start[0], end[0]}
    if not segs or not layers.issubset(z) or net in board.planes:
        raise ValueError(f"Missing or unsupported signal path on {net}")
    # A local cache lives for one read-only terminal sweep. Keep separate
    # graphs when a plated endpoint adds a layer absent from the traces.
    key = net, frozenset(layers)
    if branched and _graphs is not None and key in _graphs:
        adj, sites = _graphs[key]
    else:
        adj, sites = _layer_graph(board, contacts, segs, vias, layers, z)
        if branched and _graphs is not None:
            _graphs[key] = adj, sites
    return _measure_path(net, pads, start, end, adj, sites, vias, z, branched, _prefix)


def _layer_graph(board, contacts, segs, vias, layers, z):
    adj = defaultdict(list)
    for layer in sorted(layers):
        comps = {}
        for pad in contacts:
            if pad.on(layer):
                if pad.comp not in comps:
                    comps[pad.comp] = replace(board.comps[pad.comp], pads=[])
                comps[pad.comp].pads.append(pad)
        local = replace(board, layers=[layer], comps=comps, planes={}, vias=vias,
                        segs=[s for s in segs if s.layer == layer])
        for key, edges in CopperGraph(local).adj.items():
            for other, distance, _ in edges:
                adj[layer, key].append(((layer, other), distance * MIL_MM))
    sites = {f"via:{i}": (v.x, v.y) for i, v in enumerate(vias)}
    sites.update({"pad:" + p.key: (p.x, p.y) for p in contacts if p.through})
    for key in sites:
        for a, b in combinations(sorted(layers), 2):
            span = abs(z[a] - z[b])
            adj[a, key].append(((b, key), span))
            adj[b, key].append(((a, key), span))
    return adj, sites


def _measure_path(net, pads, start, end, adj, sites, vias, z, branched, prefix=False):
    prev, best, queue = {}, {start: 0.}, [(0., start)]
    while queue:
        cost, node = heapq.heappop(queue)
        if cost > best[node]:
            continue
        if node == end:
            break
        for other, step in adj[node]:
            d = cost + step
            if d < best.get(other, math.inf) - 1e-10:
                best[other], prev[other] = d, node
                heapq.heappush(queue, (d, other))
    if end not in best:
        raise ValueError(f"Disconnected endpoints on {net}")
    steps, node = [], end
    while node != start:
        parent = prev[node]
        if node[0] != parent[0]:
            kind = "via" if node[1].startswith("via:") else "pin"
            steps.append(dict(kind=kind, layers=[parent[0], node[0]], xy=sites[node[1]],
                              mm=abs(z[node[0]] - z[parent[0]])))
            if prefix:
                steps[-1]["prefix_mm"] = best[parent]
        node = parent
    if not branched and sum(s["kind"] == "via" for s in steps) != len(vias):
        raise ValueError(f"Unused or ambiguous via on {net}")
    barrel = sum(s["mm"] for s in steps)
    return dict(net=net, terminals=[p.key for p in pads], endpoints=[start[0], end[0]],
                mm=best[end], planar_mm=best[end] - barrel, barrel_mm=barrel,
                vias=len(vias), transitions=steps[::-1])


def transition_profile(board, path, z):
    """Compare accumulated conductor lengths at like transitions from each end."""
    if not path["symmetric"]:
        raise ValueError("Different transition orders")
    legs = []
    for key in ("p", "n"):
        leg = path[key]
        pads = [board.pad(pin) for pin in leg["terminals"]]
        physical = _path(board, pads, z, _prefix=True)
        if abs(physical["mm"] - leg["mm"]) > 1e-7:
            raise ValueError("Inconsistent transition measurement")
        legs.append(physical)
    a, b = legs
    values = []
    for p, n in zip(a["transitions"], b["transitions"], strict=True):
        if (p["kind"], p["layers"]) != (n["kind"], n["layers"]):
            raise ValueError("Inconsistent transition pair")
        delta = p["prefix_mm"] - n["prefix_mm"]
        reverse = (a["mm"] - b["mm"]) - delta
        values.append(dict(layers=p["layers"], p_mm=p["prefix_mm"], n_mm=n["prefix_mm"],
                           forward_mm=abs(delta), reverse_mm=abs(reverse)))
    return dict(steps=values, peak_mm=max((max(t["forward_mm"], t["reverse_mm"]) for t in values), default=0.))


def endpoint_changes(before, after, nets, z):
    """Check every terminal combination of neighbouring nets, including mirrored branches."""
    records = []
    for net in sorted(nets):
        pads = before.nets()[net]
        old_graphs, new_graphs = {}, {}
        for pair in combinations(pads, 2):
            old = _path(before, pair, z, branched=True, _graphs=old_graphs)
            new = _path(after, [after.pad(p.key) for p in pair], z, branched=True, _graphs=new_graphs)
            def signature(row):
                return [(t["kind"], t["layers"]) for t in row["transitions"]]
            records.append(dict(net=net, terminals=old["terminals"], before_mm=old["mm"],
                                after_mm=new["mm"], delta_mm=new["mm"]-old["mm"],
                                same_transitions=signature(old) == signature(new)))
    return records


def measure(board, pair, z):
    """Orient both legs from a common component, then compare ordered spans."""
    validate_z(board, z)
    nets = board.nets()
    legs = [nets.get(pair[k], []) for k in ("p", "n")]
    if any(len(pads) != 2 or pads[0].comp == pads[1].comp for pads in legs):
        raise ValueError("Need two distinct terminal components per leg")
    shared = set.intersection(*({p.comp for p in pads} for pads in legs))
    if not shared:
        raise ValueError("Pair has no common endpoint component")
    source = min(shared)
    p, n = [_path(board, sorted(pads, key=lambda x: x.comp != source), z) for pads in legs]

    def signature(leg):
        return leg["endpoints"], [(s["kind"], s["layers"]) for s in leg["transitions"]]

    matched = signature(p) == signature(n)
    gaps = [math.dist(a["xy"], b["xy"]) for a, b in zip(p["transitions"], n["transitions"])
            if a["kind"] == b["kind"] == "via"] if matched else []
    return dict(p=p, n=n, skew_mm=abs(p["mm"] - n["mm"]),
                planar_skew_mm=abs(p["planar_mm"] - n["planar_mm"]),
                symmetric=matched, via_separations_mil=gaps)


def channels(board, definitions, z):
    """Sum series segments by physical polarity, independent of pair naming/order."""
    by_net, results = {}, []
    for dp in board.diff_pairs:
        for key in ("p", "n"):
            if dp[key] in by_net:
                raise ValueError("A differential net must belong to one pair")
            by_net[dp[key]] = dp
    for cfg in definitions:
        positives, budget = cfg["positive_nets"], cfg["max_skew_mm"]
        if (not isinstance(positives, list) or len(positives) < 2
                or type(budget) not in (float, int) or not math.isfinite(budget) or budget < 0):
            raise ValueError("A channel needs ordered positive nets and a finite skew budget")
        legs = [[], []]
        seen = set()
        for net in positives:
            dp = by_net.get(net)
            if not dp or net in seen:
                raise ValueError(f"Unknown or repeated channel segment {net}")
            seen.update((dp["p"], dp["n"]))
            path = measure(board, dp, z)
            if not path["symmetric"]:
                raise ValueError(f"Asymmetric layer transitions on channel segment {net}")
            for i, key in enumerate(("p", "n") if net == dp["p"] else ("n", "p")):
                legs[i].append(path[key])
        lengths = []
        for series in legs:
            used = set()
            for a, b in zip(series, series[1:]):
                common = set.intersection(*({board.pad(k).comp for k in leg["terminals"]} for leg in (a, b)))
                bridges = [ref for ref in common if len(board.comps[ref].pads) == 2 and ref not in used]
                if len(bridges) != 1:
                    raise ValueError(f"Series polarity or two-pin component mismatch at {a['net']}")
                used.add(bridges[0])
            lengths.append(sum(x["mm"] for x in series))
        skew = abs(lengths[0] - lengths[1])
        results.append(dict(name=cfg["name"], positive_nets=positives, lengths_mm=lengths,
                            skew_mm=skew, max_skew_mm=budget, accepted=skew <= budget + 1e-9))
    return results
