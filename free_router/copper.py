"""Copper connectivity graph built from routed segments, vias, pads and planes.

Gives, per net: connected islands, unrouted gaps (pad groups that are not joined),
dangling copper (islands without pads), and shortest copper paths between pads.
"""
from __future__ import annotations

import heapq
import math
from collections import defaultdict

import numpy as np

from .model import Board, Pad


def _pt_seg_dist(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 <= 1e-12:
        return math.hypot(px - ax, py - ay), 0.0
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy)), t


def _in_rect(px, py, r, grow=0.0):
    return r[0] - grow <= px <= r[2] + grow and r[1] - grow <= py <= r[3] + grow


class CopperGraph:
    """Weighted graph; node ids are strings: 'pad:U1.5', 'seg:12:a', 'seg:12:b', 'via:3', 'plane:GND:Inner1'."""

    def __init__(self, board: Board):
        self.board = board
        self.adj: dict = defaultdict(list)  # node -> [(node, length, vias)]
        self.node_net: dict = {}
        self.node_xy: dict = {}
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
            self._edge(a, c, s.length)
        for i, v in enumerate(b.vias):
            self._node(f"via:{i}", v.net, (v.x, v.y))

        for net in set(by_net_segs) | set(by_net_vias) | set(nets):
            segs = by_net_segs.get(net, [])
            vias = by_net_vias.get(net, [])
            pads = nets.get(net, [])
            self._connect_net(net, segs, vias, pads)

        # planes: every via / through-hole pad of the net touches the pour on that layer
        for net, layers in b.planes.items():
            for lay in layers:
                pn = f"plane:{net}:{lay}"
                self._node(pn, net, None)
                for i in by_net_vias.get(net, []):
                    self._edge(pn, f"via:{i}", 0.0)
                for p in nets.get(net, []):
                    if p.on(lay):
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
                # segment-to-pad
                for p in pads:
                    if p.on(s.layer) and _in_rect(px, py, p.rect(), s.w / 2):
                        self._edge(nid, f"pad:{p.key}", math.hypot(px - p.x, py - p.y))
                # segment-to-via
                for vi in via_ids:
                    v = b.vias[vi]
                    if math.hypot(px - v.x, py - v.y) <= v.d / 2 + s.w / 2:
                        self._edge(nid, f"via:{vi}", math.hypot(px - v.x, py - v.y))
        for vi in via_ids:
            v = b.vias[vi]
            for p in pads:
                if _in_rect(v.x, v.y, p.rect(), v.d / 2):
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
