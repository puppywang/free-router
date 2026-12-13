"""Trace clock return capacitors to their first plated contacts without plane shortcuts."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import product

from . import si, via_relief
from .branch_route import safe_drills
from .bundle_job import dogleg
from .copper import CopperGraph
from .coupled_maze import _lines
from .explicit_graph import contact_groups
from .spacing import SpacingIndex, explicit_copper, separation, trace
from .transit import _coord as xy


def _graph(board):
    # Do not let a shortest path traverse a pour or jump between different barrels.
    return CopperGraph(replace(board, planes={}))


def _feeds(board, graph, clock):
    cap = board.comps[clock["cap"]]
    refs = set(clock["plane_nets"])
    if len(refs) != 2 or not cap.is_two_pin or {p.net for p in cap.pads} != refs:
        raise ValueError("Ambiguous clock return capacitor")
    for p in cap.pads:
        if p.through or not set(board.planes.get(p.net, ())).intersection(board.layers[1:-1]):
            raise ValueError("No internal reference for " + p.key)

        def access(node):
            return node.startswith("via:") or (node.startswith("pad:") and board.pad(node[4:]).through)

        match = graph.shortest("pad:" + p.key, access)
        if not match:
            raise ValueError("No explicit plane access at " + p.key)
        lead, _, entry = match
        pt = graph.node_xy[entry]
        yield dict(
            pad=p.key,
            plane=p.net,
            entry=entry,
            point_mil=pt,
            lead_mil=lead,
            radius_mil=math.dist(clock["at"], pt),
        )


def measure(board, names, *, strict=True):
    if not names:
        return {}
    graph = _graph(board)
    rows = [r for r in si.run_si(board)["return_paths"] if r["net"] in names]
    result = {}
    for r in rows:
        if r["need"] != "cap" or not r.get("cap") or r["net"] in result:
            raise ValueError("Unsupported clock plane transition")
        feeds = list(_feeds(board, graph, r))
        limit = r["limit_mil"]
        if strict and any(f["radius_mil"] > limit or f["lead_mil"] > limit for f in feeds):
            raise ValueError("Remote plane access on " + r["net"])
        result[r["net"]] = dict(limit_mil=limit, at=r["at"], cap=r["cap"], feeds=feeds)
    if {v.net for v in board.vias if v.net in names} != set(result):
        raise ValueError("Unmeasured clock transition")
    return result


def _private(board, feed):
    # Only a dedicated pad-to-via island may be replaced; preserve any shared power tree.
    if not feed["entry"].startswith("via:"):
        return None
    i = int(feed["entry"].split(":")[1])
    n = feed["plane"]
    pad = board.pad(feed["pad"])
    (island,) = [s for s in _graph(board).islands(n) if feed["entry"] in s]
    ends = {node for node in island if node.startswith(("pad:", "via:"))}
    if ends != {feed["entry"], "pad:" + pad.key}:
        return None
    ids = {int(node.split(":")[1]) for node in island if node.startswith("seg:")}
    if not ids:
        return None
    group = dict(pads=[pad.key], via_count=1, through_pad=False, lines=len(ids))
    if group not in contact_groups(board, {n})[n]:
        return None
    rules = {(board.segs[j].layer, board.segs[j].w) for j in ids}
    if len(rules) != 1:
        return None
    layer, w = rules.pop()
    if not pad.on(layer) or layer not in (board.layers[0], board.layers[-1]):
        return None
    return i, ids, layer, w


def _shorten(board, clk, feed, peers=(), blockers=None, *, snap=False):
    parts = _private(board, feed)
    if parts is None:
        return None
    i, ids, layer, width = parts
    pad = board.pad(feed["pad"])
    via = board.vias[i]
    if snap:
        origin = board.source.get("dsn_pad_origins", {}).get(pad.key)
        if not origin or math.dist(origin, xy(pad)) > 0.1 or not pad.geometry_exact_on(layer):
            return None
        pad = replace(pad, x=round(origin[0], 5), y=round(origin[1], 5))
    bare = replace(
        board,
        segs=[s for j, s in enumerate(board.segs) if j not in ids],
        vias=[v for j, v in enumerate(board.vias) if j != i],
    )
    ix = SpacingIndex(bare, octagonal_tracks=True, octagonal_vias=True)
    same = [g for g in explicit_copper(bare) if g.net == pad.net and g.owner != pad.key]
    options = []
    for dx, dy in product(range(-48, 49, 2), repeat=2):
        pt = tuple(round(a + b, 3) for a, b in zip(xy(pad), (dx, dy)))
        move = math.dist(pt, xy(via))
        radius = math.dist(pt, clk["at"])
        if move > 40 or radius > min(clk["limit_mil"], feed["radius_mil"]):
            continue
        distances = [math.dist(pt, other["at"]) for other, _ in peers]
        if any(d > min(row["limit_mil"], link["radius_mil"]) for d, (row, link) in zip(distances, peers)):
            continue
        for path in (dogleg(xy(pad), pt), dogleg(pt, xy(pad))):
            lines = _lines(pad.net, layer, width, path)
            length = sum(s.length for s in lines)
            if lines and length < feed["lead_mil"] and min(s.length for s in lines) >= width * 0.5:
                if peers:
                    score = (max(radius, *distances), length, radius + sum(distances))
                else:
                    score = radius + length
                options.append((score, move, pt, lines))
    for _, move, pt, lines in sorted(options, key=lambda row: row[:3]):
        new = replace(via, x=pt[0], y=pt[1])
        if not via_relief._valid(bare, ix, new, dict(enumerate(lines))):
            if blockers is not None:
                blockers.update(obj for obj in ix.blockers(via_relief.hole(new)) if obj.kind == "Track")
            continue
        updated = [via_relief.hole(new), *(trace(s) for s in lines)]
        if any(
            separation(obj, g) <= 1e-6
            for obj in updated
            for g in same
            if obj.layer == g.layer or "*" in (obj.layer, g.layer)
        ):
            continue
        candidate = replace(board, segs=bare.segs + lines, vias=board.vias.copy())
        candidate.vias[i] = new
        try:
            safe_drills(candidate, [new])
        except ValueError:
            continue
        return candidate
    return None


def refine(board, names):
    initial = measure(board, names, strict=False)
    for name in sorted(initial):
        for feed in initial[name]["feeds"]:
            clk = initial[name]
            if max(feed["radius_mil"], feed["lead_mil"]) <= clk["limit_mil"]:
                continue
            candidate = _shorten(board, clk, feed)
            if candidate is not None:
                board = candidate
    return board, dict(initial=initial, final=measure(board, names))


def _arrivals(board, caps):
    graph = _graph(board)
    arrivals = {}
    for row in si.run_si(board)["return_paths"]:
        if row.get("cap") not in caps or row["need"] != "cap":
            continue
        for link in _feeds(board, graph, row):
            arrivals.setdefault(link["pad"], []).append((row, link))
    return arrivals


def _snapshot(rows):
    return [
        dict(
            net=r["net"],
            at=r["at"],
            radius_mil=f["radius_mil"],
            lead_mil=f["lead_mil"],
            point_mil=f["point_mil"],
            entry=f["entry"],
            plane=f["plane"],
        )
        for r, f in rows
    ]


def optimize(board, fixed, plan, locked, *, shove=False, snap=True):
    """Tighten generated plane feeds only if every transition using the pad benefits or ties."""
    reserved = {f["pad"]: f for batch in plan["plane_feeds"].values() for f in batch}
    clocks = {r["path"]["cap"] for r in plan["clocks"].values() if r.get("path", {}).get("cap")}
    caps = (set(plan["plane_feeds"]) | clocks) - set(locked)
    caps = {ref for ref in caps if not board.comps[ref].fixed}
    if not caps:
        return board, []
    from . import feed_shove
    from .control_maze import protected

    excluded = protected(board)
    arrivals = _arrivals(board, caps)
    changes = []
    attempts = 0
    for pad in sorted(arrivals, key=lambda k: (-max(f["radius_mil"] for _, f in arrivals[k]), k)):
        rows = arrivals[pad]
        row, link = rows[0]
        if link["plane"] in excluded:
            continue
        parts = _private(board, link)
        if not parts:
            continue
        i, ids, _, _ = parts
        if pad in reserved:
            anchor = reserved[pad]
            if anchor["plane"] != link["plane"] or tuple(anchor["at"]) != xy(board.vias[i]):
                continue
        elif (
            row["cap"] not in clocks
            or board.vias[i] in fixed.vias
            or any(board.segs[j] in fixed.segs for j in ids)
        ):
            continue
        blockers = set() if shove else None
        trial = _shorten(board, row, link, rows[1:], blockers, snap=snap)
        shift = None
        if trial is None and blockers and attempts < 8:
            for moved, shift in feed_shove.alternatives(board, fixed, blockers):
                attempts += 1
                trial = _shorten(moved, row, link, rows[1:], snap=snap)
                if trial is not None or attempts >= 8:
                    break
        if trial is None:
            continue
        updated = _arrivals(trial, caps)
        if arrivals.keys() != updated.keys() or any(arrivals[k] != updated[k] for k in arrivals if k != pad):
            continue
        after = updated[pad]
        if len(after) != len(rows) or not _private(trial, after[0][1]):
            continue
        if any(
            r != s
            or new["entry"] != old["entry"]
            or new["plane"] != old["plane"]
            or new["lead_mil"] >= min(old["lead_mil"], r["limit_mil"] + 1e-7)
            or new["radius_mil"] > min(old["radius_mil"], r["limit_mil"])
            for (r, old), (s, new) in zip(rows, after)
        ):
            continue
        changes.append(dict(pad=pad, before=_snapshot(rows), after=_snapshot(after)))
        if shift:
            changes[-1]["shove"] = shift
        board, arrivals = trial, updated
    return board, changes
