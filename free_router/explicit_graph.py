"""Check contact between explicit copper bodies without using a plane or pad-name shortcuts."""

from __future__ import annotations

from collections import defaultdict
from itertools import combinations

from .model import ALL_LAYERS
from .spacing import explicit_copper, separation


def contact_groups(board, names=None):
    """Connect touching filled shapes. Only the same plated object bridges layers.

    Keep physically distinct occurrences of a pad number separate, even for
    connector shields. The result describes the imported DSN pad and hole
    envelopes, not final poured copper or the exact drilled annulus.
    """
    bodies = defaultdict(list)
    bridges = {}
    plated = [i if pad.through else None for i, pad in enumerate(board.pads) for _ in pad.geometry or ()]
    for idx, obj in enumerate(explicit_copper(board)):
        if not obj.net or (names is not None and obj.net not in names):
            continue
        if idx < len(plated) and plated[idx] is not None:
            bridges[obj.net, len(bodies[obj.net])] = plated[idx]
        bodies[obj.net].append(obj)
    summary = {}
    for net, objects in bodies.items():
        parents = list(range(len(objects)))

        def find(i):
            while parents[i] != i:
                parents[i] = parents[parents[i]]
                i = parents[i]
            return i

        bounds = [o.bounds(1e-7) for o in objects]
        for i, j in combinations(range(len(objects)), 2):
            a, b = objects[i], objects[j]
            if (net, i) not in bridges or bridges[net, i] != bridges.get((net, j)):
                if a.layer != b.layer and ALL_LAYERS not in (a.layer, b.layer):
                    continue
                x, y, u, v = bounds[i]
                x2, y2, u2, v2 = bounds[j]
                if x > u2 or y > v2 or x2 > u or y2 > v or separation(a, b) > 1e-7:
                    continue
            parents[find(i)] = find(j)
        groups = defaultdict(list)
        for i, o in enumerate(objects):
            groups[find(i)].append(o)
        islands = []
        for group in groups.values():
            pads = sorted({o.owner for o in group if o.kind.endswith("Pad")})
            islands.append(
                dict(
                    pads=pads,
                    via_count=sum(o.kind == "Via" for o in group),
                    through_pad=any(o.kind == "TH Pad" for o in group),
                    lines=sum(o.kind == "Track" for o in group),
                )
            )
        summary[net] = islands
    return summary


def review(board, targets):
    """Reject a split target even if the ordinary graph joins duplicate pin numbers."""
    groups = contact_groups(board)
    split = sorted(n for n in targets if len(groups.get(n, ())) != 1)
    if split:
        raise ValueError("Disconnected explicit target copper: " + ", ".join(split))
    ordinary = {n: len(islands) for n, islands in groups.items() if n not in board.planes}
    planes = {}
    for name in board.planes:
        rows = groups.get(name, [])
        planes[name] = dict(
            groups=len(rows),
            pad_groups=sum(bool(r["pads"]) for r in rows),
            hole_only=sum(not r["pads"] and r["via_count"] > 0 and not r["lines"] for r in rows),
            without_plated_access=[r for r in rows if not r["via_count"] and not r["through_pad"]],
        )
    return dict(
        targets=len(targets),
        non_plane_nets=len(ordinary),
        non_plane_splits={n: groups[n] for n, size in ordinary.items() if size > 1},
        planes=planes,
    )
