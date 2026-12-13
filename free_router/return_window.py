"""Bound the return sites reachable without moving a protected pair or changing a fill."""

from __future__ import annotations

import math
from collections import Counter, deque
from dataclasses import replace

from .model import ALL_LAYERS
from .route_returns import _annulus
from .spacing import Shape, SpacingIndex


class ReturnWindow:
    """Conservative continuous clearance search for an isolated round ground stitch.

    'excluded' certifies the disk is covered by forbidden sets. 'candidate'
    checks only the explicit copper and polygon model; it still needs drill,
    raster, routing and electrical checks. Exhaustion never implies exclusion.
    """

    def __init__(self, board, ground, diameter, fills):
        if not math.isfinite(diameter) or diameter <= 0 or ground not in board.planes:
            raise ValueError("Invalid return via or ground plane")
        self.index = SpacingIndex(board, octagonal_vias=True, via_track_margin=0.25)
        self.fills = fills
        self.layers = board.planes[ground]
        self.radius = diameter / 2
        self.ground = ground
        self.pairs = {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")}
        self.pads = {p.key: p.comp for p in board.pads}

    def _label(self, obj):
        if obj.kind.endswith("Pad"):
            return "component/" + self.pads[obj.owner]
        if obj.kind in ("Via", "Track"):
            if obj.net in self.pairs:
                return "pair/" + self.pairs[obj.net]
            return "net/" + obj.net
        return "fixed/" + obj.owner

    def _hit(self, point, radius, retain):
        obj = Shape(self.ground, ALL_LAYERS, (point,), radius, self.ground, "Via")
        # A new isolated stitch must avoid both other nets and ground pads.
        for shape in (obj, replace(obj, net="")):
            for other in self.index.blockers(shape):
                if not shape.net and other.net != self.ground:
                    continue
                label = self._label(other)
                if retain is None or label in retain:
                    return label
        if not _annulus(self.fills, self.layers, point, radius):
            return "fixed/plane"
        return None

    def search(self, center, target, *, retain=None, budget=4096):
        if not math.isfinite(target) or target <= 0 or not all(map(math.isfinite, center)):
            raise ValueError("Invalid return disk")
        queue = deque([(*center, target)])
        cuts = Counter()
        visited = 0
        while queue and visited < budget:
            x, y, half = queue.popleft()
            visited += 1
            dx, dy = max(0, abs(x - center[0]) - half), max(0, abs(y - center[1]) - half)
            if math.hypot(dx, dy) > target + 1e-7:
                cuts["outside"] += 1
                continue
            # Every full via centred in this square contains this smaller
            # concentric disk. Its collision excludes the entire square.
            inner = self.radius - math.sqrt(2) * half - 1e-6
            if inner > 0 and (hit := self._hit((x, y), inner, retain)):
                cuts[hit] += 1
                continue
            if math.dist((x, y), center) <= target and not self._hit((x, y), self.radius, retain):
                return {"status": "candidate", "point": [x, y], "visited": visited}
            if half < 1e-6:
                return {"status": "unknown", "visited": visited}
            h = half / 2
            queue.extend((x + u * h, y + v * h, h) for u in (-1, 1) for v in (-1, 1))
        if queue:
            return {"status": "unknown", "visited": visited}
        return {"status": "excluded", "visited": visited, "cuts": dict(cuts)}

    def blockers(self, name, center, target, *, budget=4096):
        """Find individually necessary owners with this pair and the ground polygons fixed."""
        own = "pair/" + name
        full = self.search(center, target, budget=budget)
        result = {"all": full}
        if full["status"] != "excluded":
            return result
        alone = self.search(center, target, retain={own}, budget=budget)
        result["pair_only"] = alone
        if alone["status"] != "candidate":
            return result
        # A first-hit proof can omit a second obstacle which independently
        # covers the same cells. Test nearby owners even if they got no cuts.
        cover = Shape(self.ground, ALL_LAYERS, (tuple(center),), self.radius + target, self.ground, "Via")
        nearby = {self._label(o) for o in self.index.blockers(cover)}
        nearby.update(
            self._label(o) for o in self.index.blockers(replace(cover, net="")) if o.net == self.ground
        )
        direct = set(full["cuts"]) - {"outside", own, "fixed/plane"}
        labels = sorted(direct) + sorted(nearby - direct - {own})
        if len(labels) > 12:
            result["untested"] = labels[12:]
        tests = {}
        for label in labels[:12]:
            tests[label] = self.search(center, target, retain={own, label}, budget=budget)
        result["retained"] = tests
        result["necessary"] = [key for key, t in tests.items() if t["status"] == "excluded"]
        return result
