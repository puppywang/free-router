"""Remove a terminal-free cyclic spur from a two-terminal normal signal."""
from collections import defaultdict
from dataclasses import replace

from .copper import CopperGraph, connectivity_report, pad_trace_contacts
from .model import is_gnd
from .pair_path import endpoint_changes
from .si import classify_nets, run_si
from .spacing import separation, trace
from .via_relief import hole


def _lobes(lines):
    """Cut one explicit junction at a time. Retain paths between two distinct junctions."""
    adj = defaultdict(list)
    for i, s in lines.items():
        a, b = (s.x1, s.y1), (s.x2, s.y2)
        adj[a].append((i, b))
        adj[b].append((i, a))
    for root, entries in adj.items():
        if len(entries) < 3:
            continue
        visited = {root}
        for _, start in entries:
            if start in visited:
                continue
            pending, edges, nodes = [start], set(), set()
            while pending:
                p = pending.pop()
                if p in visited:
                    continue
                visited.add(p)
                nodes.add(p)
                for i, other in adj[p]:
                    edges.add(i)
                    if other not in visited:
                        pending.append(other)
            # E >= V including the cut vertex. Exclude duplicates and open stubs.
            if len(edges) > len(nodes) and len(nodes) >= 2 and len(edges) < len(lines):
                yield root, edges


def _isolated(lines, root, edges, pads, vias):
    for i in edges:
        s = lines[i]
        shape = trace(s)
        if any(pad_trace_contacts(pad, s) for pad in pads):
            return False
        if any(separation(shape, via) < 1e-7 for via in vias):
            return False
        for j, t in lines.items():
            if j in edges:
                continue
            other = trace(t)
            if separation(shape, other) > 1e-7:
                continue
            if root not in shape.points or root not in other.points:
                return False
            # Collinear backtracking or overlap at a shallow angle is ambiguous.
            a, b = [next((q for q in c.points if q != root), root) for c in (shape, other)]
            if sum((x-r)*(y-r) for x, y, r in zip(a, b, root)) > 1e-8:
                return False
    return True


def prune(board, z, si, locked=()):
    classes = classify_nets(board, si["config"])
    protected = set(locked) | {d[key] for d in board.diff_pairs for key in ("p", "n")}
    accepted = []
    for net, pads in sorted(board.nets().items()):
        if (net in protected or is_gnd(net) or board.is_plane_net(net) or len(pads) != 2
                or classes.get(net, {}).get("class") != "normal"
                or any(not p.geometry or any(not g.copper_known for g in p.geometry) for p in pads)):
            continue
        layers = defaultdict(dict)
        for i, s in enumerate(board.segs):
            if s.net == net:
                layers[s.layer][i] = s
        vias = [hole(v) for v in board.vias if v.net == net]
        options = []
        for layer, lines in layers.items():
            if any(s.arc >= 0 or s.length <= 0 for s in lines.values()):
                continue
            for root, edges in _lobes(lines):
                if _isolated(lines, root, edges, pads, vias):
                    options.append((sum(lines[i].length for i in sorted(edges)), layer, root, edges))
        for length, layer, root, edges in sorted(options, key=lambda r: -r[0]):
            candidate = replace(board, segs=[s for i, s in enumerate(board.segs) if i not in edges])
            try:
                paths = endpoint_changes(board, candidate, [net], z)
            except ValueError:
                continue
            if not paths or any(abs(row["delta_mm"]) > 1e-7 or not row["same_transitions"] for row in paths):
                continue
            if any(connectivity_report(candidate, CopperGraph(candidate)).values()):
                continue
            after = run_si(candidate)
            if any(after["metrics"][k] > si["metrics"][k] for k in (
                    "issues", "si_return_missing", "si_stubs", "si_stub_mm", "si_via_stubs",
                    "si_split_crit", "si_slot_crit", "si_noref_crit_mm")):
                continue
            accepted.append(dict(net=net, layer=layer, root=root, removed=len(edges),
                                 removed_mm=length*.0254, paths=paths, accepted=True))
            board, si = candidate, after
            break
    return board, si, accepted
