"""Keep ordinary copper as negotiable DSN routes while replacing complete critical nets."""

from __future__ import annotations

import math
from dataclasses import replace

from . import critical, semantic, via_contacts
from .copper import CopperGraph, _pt_seg_dist, pad_copper_distance
from .refine_search import locked_dsn
from .spacing import SpacingIndex, explicit_copper, separation, trace
from .via_relief import hole


def _grazing_ends(board, cut):
    """Do not seed signal leaves that only touch a pad with the edge of the trace.

    The graph correctly sees physical contact, but an autorouter joining the pad
    again can leave the old end dangling. Plane entries have separate checks.
    """
    nets = board.nets()
    for s in board.segs:
        if s.net not in cut or s.net in board.planes:
            continue
        for x, y in ((s.x1, s.y1), (s.x2, s.y2)):
            distances = [
                d
                for pad in nets.get(s.net, ())
                if pad.geometry_exact_on(s.layer) and (d := pad_copper_distance(pad, s.layer, x, y)) is not None
            ]
            if not distances or not 1e-3 < min(distances) <= s.w / 2 + 1e-6:
                continue
            if any(v.net == s.net and math.hypot(x - v.x, y - v.y) <= v.d / 2 for v in board.vias):
                continue
            if any(
                t is not s
                and t.net == s.net
                and t.layer == s.layer
                and _pt_seg_dist(x, y, t.x1, t.y1, t.x2, t.y2)[0] <= 1e-3
                for t in board.segs
            ):
                continue
            yield s.net


def _fragments(copper, cut):
    """Keep a tree joining surviving terminals per island. Drop single-ended fragments."""
    graph = CopperGraph(copper)
    ids = {"via": set(), "seg": set()}
    for n in sorted(cut):
        for nodes in graph.islands(n):
            terminals = [p for p in nodes if p.startswith(("pad:", "plane:"))]
            if len(terminals) < 2:
                continue
            root = min(terminals, key=lambda x: (not x.startswith("plane:"), x))
            queue = [root]
            parents = {root: None}
            for v in queue:
                for u, _, _ in graph.adj[v]:
                    if u not in parents:
                        queue.append(u)
                        parents[u] = v
            for v in terminals:
                while v is not None:
                    kind, index, *_ = v.split(":")
                    if kind in ("seg", "cut", "via"):
                        ids["seg" if kind == "cut" else kind].add(int(index))
                    v = parents[v]
    partial = replace(
        copper,
        segs=[s for i, s in enumerate(copper.segs) if s.net not in cut or i in ids["seg"]],
        vias=[v for i, v in enumerate(copper.vias) if v.net not in cut or i in ids["via"]],
    )
    # Prefer a fresh route over isolated barrels or partially retained wide power traces.
    exclude = {s.net for s in partial.segs if s.net in cut and s.w > 2 * copper.rules.width}
    exclude.update(_grazing_ends(partial, cut))
    exclude.update(partial.vias[i].net for i in via_contacts.audit(partial)["single_layer_nonplane"])
    for dp in semantic.detect_diff_pairs(copper):
        if {dp["p"], dp["n"]} & cut:
            exclude.update([dp["p"], dp["n"]])
    return replace(
        partial,
        segs=[s for s in partial.segs if s.net not in exclude],
        vias=[v for v in partial.vias if v.net not in exclude],
    )


def retain(original, placed, moved, inherited, mode):
    if mode not in {"paired", "whole"}:
        raise ValueError("Unknown removal policy")
    fixed = {s.net for s in placed.segs}
    if not inherited <= fixed:
        raise ValueError("Missing inherited copper")
    new = [trace(s) for s in placed.segs if s.net not in inherited] + [
        hole(v) for v in placed.vias if v.net not in inherited
    ]
    new.extend(g for g in explicit_copper(placed) if g.kind.endswith("Pad") and g.owner.split(".")[0] in moved)
    # Index only new clearance constraints. Existing clearances are checked by the original and final DRC.
    ix = SpacingIndex(
        replace(placed, segs=[], vias=[], comps={}, source=dict(placed.source, keepouts=[])),
        octagonal_tracks=True,
        octagonal_vias=True,
    )
    for g in new:
        ix.add(g)
    cut = {p.net for ref in moved for p in placed.comps[ref].pads if p.net}

    def keep(s):
        if s.net in fixed:
            return False
        if ix.blocker(s) or any(separation(s, g) < 0.01 for g in new if g.net == s.net):
            cut.add(s.net)
            return False
        return True

    copper = replace(
        placed,
        segs=[s for s in original.segs if keep(trace(s))],
        vias=[v for v in original.vias if keep(hole(v))],
    )
    if mode == "whole":
        warm = replace(
            copper,
            segs=[s for s in copper.segs if s.net not in cut],
            vias=[v for v in copper.vias if v.net not in cut],
        )
    else:
        warm = _fragments(copper, cut)
    nets = {s.net for s in warm.segs + warm.vias}
    return warm, dict(
        mode=mode, obstructed=sorted(cut), negotiable=sorted(nets), segments=len(warm.segs), vias=len(warm.vias)
    )


def seed(guard, fixed, warm):
    """Only the fixed items are excluded from SES. All mutable copper is replaced on import."""
    if {s.net for s in fixed.segs + fixed.vias} & {s.net for s in warm.segs + warm.vias}:
        raise ValueError("Overlapping fixed and negotiable nets")
    text = locked_dsn(guard, fixed, set()).replace("(type protect)", "(type fix)")
    if not warm.segs and not warm.vias:
        return text
    other = locked_dsn(guard, warm, set()).replace("(type protect)", "(type route)")
    (body,) = critical._pcb(critical._tree(other)).kids("wiring")
    (a,) = critical._pcb(critical._tree(text)).kids("wiring")
    return text[: a.e - 1] + other[body.s + len("(wiring") : body.e - 1] + text[a.e - 1 :]


def unique_segments(board, locked):
    """Remove only geometrically identical ordinary SES wires, regardless of direction."""
    seen = {}
    retained = []
    duplicates = []
    for s in board.segs:
        key = (s.net, s.layer, s.w, tuple(sorted(((s.x1, s.y1), (s.x2, s.y2)))))
        if key in seen:
            if s.net in locked or s.arc >= 0 or seen[key].arc >= 0 or s.scale != 1 or seen[key].scale != 1:
                raise ValueError("Duplicate protected segment")
            duplicates.append(key)
        else:
            retained.append(s)
        seen[key] = s
    return replace(board, segs=retained), duplicates
