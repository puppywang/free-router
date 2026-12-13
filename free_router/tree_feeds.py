"""Reserve explicit reference contacts for paired layer transitions, then retrace the actual copper."""

from __future__ import annotations

import math
from dataclasses import replace

from . import clock_access, semantic, si, via_relief
from . import coupled_maze as cm
from .branch_route import safe_drills
from .link_job import require
from .model import Via
from .spacing import SpacingIndex
from .transit import _coord as xy


def returns(board, names):
    rows = [r for r in si.run_si(board)["return_paths"] if r["net"] in names]
    expected = {(v.net, xy(v)) for v in board.vias if v.net in names}
    require(
        len(rows) == len(expected) == 4 and {(r["net"], tuple(r["at"])) for r in rows} == expected,
        "Incomplete paired transition coverage",
    )
    groups = {}
    for r in rows:
        require(not r["missing"] and r["need"] == "cap" and r["cap"], "Missing nearby reference capacitor")
        groups.setdefault(r["cap"], []).append(r)
    require(
        len(names) in (2, 4)
        and len(groups) * len(names) == 4
        and all(len(batch) == len(names) and {r["net"] for r in batch} == names for batch in groups.values()),
        "Each pair of transitions needs a local reference",
    )
    return groups


def reserve(board, names):
    """Use short axial leads on both capacitor terminals. Reserve the plane vias before ordinary routing."""
    return _reserve(board, returns(board, names))


def shared(board, names, ref):
    """Reserve before routing the second bus. Recheck all four arrivals on the completed trees."""
    rows = [r for r in si.run_si(board)["return_paths"] if r["net"] in names]
    require(
        len(rows) == len(names) == 2
        and {r["net"] for r in rows} == names
        and all(not r["missing"] and r["need"] == "cap" and r["cap"] == ref for r in rows),
        "Inner transitions do not reach the shared reference",
    )
    return _reserve(board, {ref: rows})


def _reserve(board, groups):
    log = {}
    for cap, rows in groups.items():
        entries = []
        for p in board.comps[cap].pads:
            require(
                p.net in board.planes and p.on("Top") and not p.through, "Unexpected reference capacitor pad"
            )
            scale = math.ceil((max(p.w, p.h) / 2 + 12 + board.rules.clearance_of(p.net)) / 5) * 5
            ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
            for dx, dy in ((1, 0), (0, 1), (0, -1), (-1, 0)):
                v = Via(p.net, round(p.x + dx * scale, 5), round(p.y + dy * scale, 5), 24, 12)
                if any(math.dist(xy(v), r["at"]) > r["limit_mil"] for r in rows):
                    continue
                lines = cm._lines(p.net, "Top", board.rules.width_of(p.net), [xy(p), xy(v)])
                if not via_relief._valid(board, ix, v, dict(enumerate(lines))):
                    continue
                try:
                    safe_drills(board, [v])
                except ValueError:
                    continue
                board = replace(board, segs=board.segs + lines, vias=board.vias + [v])
                entries.append(dict(pad=p.key, plane=p.net, at=xy(v)))
                break
            else:
                raise ValueError("No local reference contact on " + p.key)
        log[cap] = entries
    return board, log


def measure(board, names):
    graph = clock_access._graph(board)
    result = []
    for cap, rows in returns(board, names).items():
        for row in rows:
            feeds = list(clock_access._feeds(board, graph, row))
            require(
                all(max(r["radius_mil"], r["lead_mil"]) <= row["limit_mil"] for r in feeds),
                "Remote reference contact on " + cap,
            )
            result.append(dict(net=row["net"], at=row["at"], cap=cap, limit_mil=row["limit_mil"], feeds=feeds))
    return result


def switch_access(original, board, switches):
    """Report the physical supply paths of the switches separately from signal SI.

    Plane nets stop at the first plated contact. For a routed rail, look for
    the closest reachable supply capacitor, without inferring ownership.
    """
    graph = clock_access._graph(board)
    rails = semantic.power_nets(original) | semantic.gnd_nets(original)
    caps = {}
    for row in semantic.decap_pairs(original):
        caps.setdefault(row["net"], set()).add("pad:" + row["power_pad"].key)

    def plated(node):
        return node.startswith("via:") or (node.startswith("pad:") and board.pad(node[4:]).through)

    paths = {}
    for ref in switches:
        for pin in board.comps[ref].pads:
            if not pin.net or pin.net not in rails:
                continue
            plane = pin.net in board.planes
            targets = caps.get(pin.net, set())
            if not plane and not targets:
                continue
            hit = graph.shortest("pad:" + pin.key, plated if plane else targets.__contains__)
            paths[pin.key] = dict(
                net=pin.net,
                kind="plated" if plane else "capacitor",
                contact=hit[2] if hit else None,
                planar_mm=hit[0] * 0.0254 if hit else None,
            )
    return paths
