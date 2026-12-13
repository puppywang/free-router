"""Copper connectivity graph built from routed segments, vias, pads and planes.

Gives, per net: connected islands, unrouted gaps (pad groups that are not joined),
dangling copper (islands without pads), and shortest copper paths between pads.
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict

import numpy as np

from .model import Board, Pad, PadShape


def _pt_seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 <= 1e-12:
        return math.hypot(px - ax, py - ay), 0.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy)), t


def _in_rect(px, py, r, grow=0.0):
    return r[0] - grow <= px <= r[2] + grow and r[1] - grow <= py <= r[3] + grow


def _polygon_edges(points):
    return zip(points, points[1:] + points[:1])


def _point_in_polygon(x, y, points):
    inside = False
    for (ax, ay), (bx, by) in _polygon_edges(points):
        distance, _ = _pt_seg_dist(x, y, ax, ay, bx, by)
        if distance <= 1e-9:
            return True
        if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def shape_copper_distance(shape: PadShape, x: float, y: float):
    """Euclidean distance to known filled copper, or None for an unsupported shape."""
    if not shape.copper_known:
        return None
    if shape.kind == "circle":
        cx, cy = shape.points[0]
        return max(0.0, math.hypot(x - cx, y - cy) - shape.radius)
    if shape.kind == "path":
        a, b = shape.points[0], shape.points[-1]
        distance, _ = _pt_seg_dist(x, y, *a, *b)
        return max(0.0, distance - shape.radius)
    if _point_in_polygon(x, y, shape.points):
        return 0.0
    return min(_pt_seg_dist(x, y, *a, *b)[0] for a, b in _polygon_edges(shape.points))


def pad_copper_distance(pad: Pad, layer: str, x: float, y: float):
    """Known DSN copper distance on one layer. None means it cannot prove contact.

    Legacy estimated rectangles intentionally stay a separate graph path; callers
    requiring exact geometry should first require pad.geometry_exact_on(layer).
    """
    values = [distance for shape in pad.geometry_on(layer)
              if (distance := shape_copper_distance(shape, x, y)) is not None]
    return min(values) if values else None


def _crossing_parameter(a, b, c, d):
    ax, ay = a
    rx, ry = b[0] - ax, b[1] - ay
    sx, sy = d[0] - c[0], d[1] - c[1]
    denominator = rx * sy - ry * sx
    if abs(denominator) <= 1e-12:
        return None  # collinear contacts are covered by vertex projections
    qx, qy = c[0] - ax, c[1] - ay
    t = (qx * sy - qy * sx) / denominator
    u = (qx * ry - qy * rx) / denominator
    if -1e-10 <= t <= 1 + 1e-10 and -1e-10 <= u <= 1 + 1e-10:
        return max(0.0, min(1.0, t))
    return None


def _shape_parameters(shape, segment):
    a, b = (segment.x1, segment.y1), (segment.x2, segment.y2)
    candidates = {0.0, 1.0}
    for x, y in shape.points:
        candidates.add(_pt_seg_dist(x, y, *a, *b)[1])
    if shape.kind in ("rect", "polygon"):
        edges = _polygon_edges(shape.points)
    elif shape.kind == "path" and len(shape.points) > 1:
        edges = zip(shape.points, shape.points[1:])
    else:
        edges = ()
    for c, d in edges:
        t = _crossing_parameter(a, b, c, d)
        if t is not None:
            candidates.add(t)
    return candidates


def pad_trace_contacts(pad: Pad, segment):
    """Actual centreline positions whose copper touches the pad, including segment bodies.

    Each contact becomes a split node later, with its proportional segment length.
    No contact creates a zero-length shortcut to an entire unsplit segment.
    """
    if not pad.on(segment.layer):
        return ()
    grow = segment.w / 2
    box = pad.rect(grow)
    if (max(segment.x1, segment.x2) < box[0] or min(segment.x1, segment.x2) > box[2] or
            max(segment.y1, segment.y2) < box[1] or min(segment.y1, segment.y2) > box[3]):
        return ()
    if pad.geometry is None:
        # Preserve the old estimated AABB semantics when no real DSN was supplied.
        x0, y0, x1, y1 = box
        shapes = (PadShape("rect", segment.layer,
                           ((x0, y0), (x1, y0), (x1, y1), (x0, y1))),)
        threshold = 0.0
    else:
        shapes = tuple(shape for shape in pad.geometry_on(segment.layer) if shape.copper_known)
        threshold = grow
    result = set()
    projection = _pt_seg_dist(pad.x, pad.y, segment.x1, segment.y1, segment.x2, segment.y2)[1]
    for shape in shapes:
        for t in _shape_parameters(shape, segment) | {projection}:
            x = segment.x1 + t * (segment.x2 - segment.x1)
            y = segment.y1 + t * (segment.y2 - segment.y1)
            distance = shape_copper_distance(shape, x, y)
            if distance is not None and distance <= threshold + 1e-9:
                result.add(round(t, 12))
    return tuple(sorted(result))


class CopperGraph:
    """Weighted graph; node ids are strings: 'pad:U1.5', 'seg:12:a', 'seg:12:b', 'via:3', 'plane:GND:Inner1'."""

    def __init__(self, board: Board):
        self.board = board
        self.adj: dict = defaultdict(list)  # node -> [(node, length, vias)]
        self.node_net: dict = {}
        self.node_xy: dict = {}
        self._cuts: dict = {}
        self._build()

    # ------------------------------------------------------------------
    def _edge(self, a, b, length, vias=0):
        self.adj[a].append((b, length, vias))
        self.adj[b].append((a, length, vias))

    def _node(self, nid, net, xy):
        self.node_net[nid] = net
        self.node_xy[nid] = xy
        self.adj.setdefault(nid, [])

    def _build(self):
        b = self.board
        by_net_segs = defaultdict(list)
        for i, s in enumerate(b.segs):
            by_net_segs[s.net].append(i)
        by_net_vias = defaultdict(list)
        for i, v in enumerate(b.vias):
            by_net_vias[v.net].append(i)
        nets = b.nets()

        for p in b.pads:
            self._node(f"pad:{p.key}", p.net, (p.x, p.y))
        for i, s in enumerate(b.segs):
            a, c = f"seg:{i}:a", f"seg:{i}:b"
            self._node(a, s.net, (s.x1, s.y1))
            self._node(c, s.net, (s.x2, s.y2))
            self._cuts[i] = {0.0: a, 1.0: c}
        for i, v in enumerate(b.vias):
            self._node(f"via:{i}", v.net, (v.x, v.y))

        for net in set(by_net_segs) | set(by_net_vias) | set(nets):
            segs = by_net_segs.get(net, [])
            vias = by_net_vias.get(net, [])
            pads = nets.get(net, [])
            self._connect_net(net, segs, vias, pads)

        # Contacts in the middle of a segment are real graph nodes. Link consecutive
        # cuts using their actual distance, retaining every part of the original line.
        for i, cuts in self._cuts.items():
            ordered = sorted(cuts.items())
            for (ta, a), (tb, bnode) in zip(ordered, ordered[1:]):
                self._edge(a, bnode, (tb - ta) * b.segs[i].length)

        # planes: every via / through-hole pad of the net touches the pour on that layer
        for net, layers in b.planes.items():
            for lay in layers:
                pn = f"plane:{net}:{lay}"
                self._node(pn, net, None)
                for i in by_net_vias.get(net, []):
                    self._edge(pn, f"via:{i}", 0.0)
                for p in nets.get(net, []):
                    if p.on(lay) and (p.geometry is None or p.geometry_exact_on(lay)):
                        self._edge(pn, f"pad:{p.key}", 0.0)

    def _connect_net(self, net, seg_ids, via_ids, pads):
        b = self.board
        segs = [b.segs[i] for i in seg_ids]
        if segs:
            lo_x = np.array([min(t.x1, t.x2) - t.w for t in segs])
            hi_x = np.array([max(t.x1, t.x2) + t.w for t in segs])
            lo_y = np.array([min(t.y1, t.y2) - t.w for t in segs])
            hi_y = np.array([max(t.y1, t.y2) + t.w for t in segs])
        for k, i in enumerate(seg_ids):
            s = b.segs[i]
            for end, (px, py) in (("a", (s.x1, s.y1)), ("b", (s.x2, s.y2))):
                nid = f"seg:{i}:{end}"
                # segment-to-segment (same layer): endpoint touching another segment
                near = np.nonzero((lo_x <= px) & (px <= hi_x) & (lo_y <= py) & (py <= hi_y))[0]
                for k2 in near:
                    j = seg_ids[k2]
                    if j == i:
                        continue
                    t = b.segs[j]
                    if t.layer != s.layer:
                        continue
                    tol = max(s.w, t.w) / 2 + 0.5
                    d, u = _pt_seg_dist(px, py, t.x1, t.y1, t.x2, t.y2)
                    if d <= tol:
                        if u <= 1e-6:
                            self._edge(nid, f"seg:{j}:a", d)
                        elif u >= 1 - 1e-6:
                            self._edge(nid, f"seg:{j}:b", d)
                        else:  # T-junction: split weights proportionally
                            self._edge(nid, f"seg:{j}:a", d + u * t.length)
                            self._edge(nid, f"seg:{j}:b", d + (1 - u) * t.length)
                # segment-to-via
                for vi in via_ids:
                    v = b.vias[vi]
                    if math.hypot(px - v.x, py - v.y) <= v.d / 2 + s.w / 2:
                        self._edge(nid, f"via:{vi}", math.hypot(px - v.x, py - v.y))
            # Editors can merge collinear tracks across a pad. Keep the real
            # landing on the track even when both endpoints are outside it.
            for p in pads:
                for t in pad_trace_contacts(p, s):
                    x = s.x1 + t * (s.x2 - s.x1)
                    y = s.y1 + t * (s.y2 - s.y1)
                    if t not in self._cuts[i]:
                        cut = f"cut:{i}:{len(self._cuts[i])}"
                        self._node(cut, net, (x, y))
                        self._cuts[i][t] = cut
                    self._edge(self._cuts[i][t], f"pad:{p.key}", math.hypot(x - p.x, y - p.y))
        for vi in via_ids:
            v = b.vias[vi]
            for p in pads:
                if p.geometry is None:
                    touches = _in_rect(v.x, v.y, p.rect(), v.d / 2)
                else:
                    touches = any(d <= v.d / 2 + 1e-9 for shape in p.geometry
                                  if (d := shape_copper_distance(shape, v.x, v.y)) is not None)
                if touches:
                    self._edge(f"via:{vi}", f"pad:{p.key}", math.hypot(v.x - p.x, v.y - p.y))
            # a via sitting on a segment's body (not endpoint) also connects
            for i in seg_ids:
                s = b.segs[i]
                d, u = _pt_seg_dist(v.x, v.y, s.x1, s.y1, s.x2, s.y2)
                if d <= v.d / 2 + s.w / 2 and 1e-6 < u < 1 - 1e-6:
                    self._edge(f"via:{vi}", f"seg:{i}:a", u * s.length)
                    self._edge(f"via:{vi}", f"seg:{i}:b", (1 - u) * s.length)
        # overlapping pads of the same net (e.g. thermal / multi-pad pins) connect directly
        for i, p in enumerate(pads):
            for q in pads[i + 1:]:
                if p.comp == q.comp and p.num == q.num:
                    self._edge(f"pad:{p.key}", f"pad:{q.key}", 0.0)

    # ------------------------------------------------------------------
    def islands(self, net: str) -> list:
        nodes = [n for n, nn in self.node_net.items() if nn == net]
        seen, out = set(), []
        for n in nodes:
            if n in seen:
                continue
            comp, stack = [], [n]
            seen.add(n)
            while stack:
                x = stack.pop()
                comp.append(x)
                for y, _, _ in self.adj[x]:
                    if y not in seen:
                        seen.add(y)
                        stack.append(y)
            out.append(comp)
        return out

    def shortest(self, src: str, dst_pred, via_cost: float = 0.0):
        """Dijkstra from node `src` to the first node satisfying dst_pred. Returns (length, vias, node) or None."""
        best = {src: 0.0}
        pq = [(0.0, 0.0, 0, src)]
        while pq:
            cost, d, nv, x = heapq.heappop(pq)
            if cost > best.get(x, math.inf) + 1e-9:
                continue
            if x != src and dst_pred(x):
                return d, nv, x
            for y, w, vv in self.adj[x]:
                nn = nv + vv + (1 if y.startswith("via:") else 0)
                nd = d + w
                nc = nd + nn * via_cost
                if nc < best.get(y, math.inf) - 1e-9:
                    best[y] = nc
                    heapq.heappush(pq, (nc, nd, nn, y))
        return None

    def pad_path(self, a: Pad, b: Pad):
        tgt = f"pad:{b.key}"
        return self.shortest(f"pad:{a.key}", lambda n: n == tgt)


def net_routed_length(board: Board) -> dict:
    out = defaultdict(float)
    for s in board.segs:
        out[s.net] += s.length
    return dict(out)


def connectivity_report(board: Board, graph: CopperGraph) -> dict:
    """Per net: unrouted pad groups (with the closest gap) and dangling copper islands."""
    nets = board.nets()
    unrouted, dangling = [], []
    for net, pads in nets.items():
        if len(pads) < 2:
            continue
        isl = graph.islands(net)
        with_pads = []
        for comp in isl:
            ps = [n[4:] for n in comp if n.startswith("pad:")]
            if ps:
                with_pads.append(ps)
            elif any(n.startswith("seg:") for n in comp):
                xy = [graph.node_xy[n] for n in comp if graph.node_xy.get(n)]
                xs, ys = [p[0] for p in xy], [p[1] for p in xy]
                dangling.append({"net": net, "bbox": (min(xs), min(ys), max(xs), max(ys)),
                                 "segments": sum(1 for n in comp if n.endswith(":a"))})
        if len(with_pads) > 1:
            # closest pad pair between the main island and each other island
            with_pads.sort(key=len, reverse=True)
            main = [board.pad(k) for k in with_pads[0]]
            for grp in with_pads[1:]:
                other = [board.pad(k) for k in grp]
                best = min(((math.hypot(p.x - q.x, p.y - q.y), p, q) for p in main for q in other), key=lambda t: t[0])
                unrouted.append({"net": net, "from": best[1].key, "to": best[2].key, "gap": best[0],
                                 "at": ((best[1].x + best[2].x) / 2, (best[1].y + best[2].y) / 2),
                                 "pads_isolated": grp})
    return {"unrouted": unrouted, "dangling": dangling}
