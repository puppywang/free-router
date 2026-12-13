"""Local copper spacing for proposed straight-line reroutes in editor mil.

Shapes are filled polygons or capsules. A circle is a degenerate capsule.
Checks cover explicit copper and board-level DSN keepouts, excluding pours and manufacturing rules.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

from .copper import _crossing_parameter, _point_in_polygon, _polygon_edges, _pt_seg_dist
from .model import ALL_LAYERS, is_gnd


@dataclass(frozen=True)
class Shape:
    net: str
    layer: str
    points: tuple
    radius: float
    owner: str
    kind: str = "Track"

    def bounds(self, extra=0.0):
        xs, ys = zip(*self.points)
        r = self.radius + extra
        return min(xs) - r, min(ys) - r, max(xs) + r, max(ys) + r

    def edges(self):
        if len(self.points) < 3:
            return ((self.points[0], self.points[-1]),)
        return tuple(_polygon_edges(self.points))


def segment_distance(a, b, c, d):
    if _crossing_parameter(a, b, c, d) is not None:
        return 0.0
    return min(
        _pt_seg_dist(*a, *c, *d)[0],
        _pt_seg_dist(*b, *c, *d)[0],
        _pt_seg_dist(*c, *a, *b)[0],
        _pt_seg_dist(*d, *a, *b)[0],
    )


def separation(a, b):
    for first, second in ((a, b), (b, a)):
        if len(first.points) > 2 and _point_in_polygon(*second.points[0], first.points):
            return 0.0
    d = min(segment_distance(p, q, r, s) for p, q in a.edges() for r, s in b.edges())
    return max(0.0, d - a.radius - b.radius)


def octagonal_track_gap(a, b):
    """Conservative track separation with an octagonal clearance envelope.

    The distance between two segments in the octagonal norm is the maximum
    gap along a separating axis, divided by the octagon's support in that
    direction. Include segment normals for imported off-grid tracks.
    """
    (x, y), (u, v) = a.points[0], a.points[-1]
    (s, t), (p, q) = b.points[0], b.points[-1]

    def axis(i, j):
        a0, a1 = x * i + y * j, u * i + v * j
        b0, b1 = s * i + t * j, p * i + q * j
        return max(min(a0, a1) - max(b0, b1), min(b0, b1) - max(a0, a1))

    root = math.sqrt(2)
    distance = max(axis(1, 0), axis(0, 1), axis(1, 1) / root, axis(1, -1) / root)
    for i, j in ((v - y, x - u), (q - t, s - p)):
        if i and j and abs(i) != abs(j):
            support = max(abs(i), abs(j)) + (root - 1) * min(abs(i), abs(j))
            distance = max(distance, axis(i, j) / support)
    return max(0.0, distance - a.radius - b.radius)


def trace(s):
    return Shape(s.net, s.layer, ((s.x1, s.y1), (s.x2, s.y2)), s.w / 2, s.net)


def explicit_copper(board, exclude_routes=()):
    for pad in board.pads:
        if not pad.geometry or any(not g.copper_known for g in pad.geometry):
            raise ValueError(f"Exact pad copper required for {pad.key}")
        for g in pad.geometry:
            yield Shape(pad.net, g.layer, g.points, g.radius, pad.key, "TH Pad" if pad.through else "SMD Pad")
    for s in board.segs:
        if s.net not in exclude_routes:
            if s.arc >= 0:
                raise ValueError("Arc spacing requires an exact arc model")
            yield trace(s)
    for v in board.vias:
        if v.net not in exclude_routes:
            yield Shape(v.net, ALL_LAYERS, ((v.x, v.y),), v.d / 2, f"{v.net}@{v.x:g},{v.y:g}", "Via")


def editor_gaps(rules):
    """Read the default different-net clearance matrix, in mil, by object class."""
    tables = rules.get("config", {}).get("Spacing", {}).get("Safe Spacing", {})
    gaps = {}
    kinds = {"Track", "Via", "SMD Pad", "TH Pad"}
    for definition in tables.values():
        if not isinstance(definition, dict) or not definition.get("isSetDefault"):
            continue
        factor = {"mil": 1.0, "mm": 1 / 0.0254}[definition["unit"]]
        for table in definition["tables"].values():
            if not table.get("status"):
                continue
            for a, row in zip(definition["row"], table["content"]):
                for b, value in zip(definition["column"], row):
                    if a in kinds and b in kinds:
                        distance = float(value) * factor
                        if not math.isfinite(distance) or distance < 0:
                            raise ValueError("Invalid editor clearance")
                        gaps[a, b] = gaps[b, a] = max(distance, gaps.get((a, b), 0))
    return gaps


class SpacingIndex:
    """Check a shape against prior copper, enforcing both nets' clearances."""

    def __init__(
        self, board, exclude_routes=(), *, via_track_margin=0.0, octagonal_tracks=False, octagonal_vias=False
    ):
        self.rules = board.rules
        self.octagonal_vias = octagonal_vias
        self.octagonal_tracks = octagonal_tracks
        self.bins = defaultdict(list)
        self.gaps = board.source.get("editor_gaps", {})
        # A circular distance check can overestimate the gap at a bend
        # beside an imported via. Reserve extra clearance in maze searches
        # without changing the pair's internal pitch or nominal via size.
        self.via_track_floor = (
            max(self.gaps.get(("Via", "Track"), 0.0), self.gaps.get(("Track", "Via"), 0.0)) + via_track_margin
            if via_track_margin and self.gaps
            else 0.0
        )
        feedback = board.source.get("plane_feedback", {})
        self.plane_net = feedback.get("net")
        self.full_width = feedback.get("full_width", False)
        self.plane_guard = feedback.get("guard_mil", 0.0)
        self.reference_gap = board.source.get("pair_reference_gap", 0.0)
        self.octagonal_reference = bool(self.reference_gap and board.source.get("octagonal_reference"))
        self.pair = (
            {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")} if self.reference_gap or self.plane_guard else {}
        )
        self.max_gap = max(
            self.reference_gap, self.via_track_floor, self.plane_guard, max(self.gaps.values(), default=0.0)
        )
        for shape in explicit_copper(board, exclude_routes):
            self.add(shape)
        for area in board.source.get("keepouts", ()):
            if not area["exact"] or area["layer"] not in (*board.layers, ALL_LAYERS):
                raise ValueError(f"Unsupported DSN keepout {area['owner']}")
            self.add(Shape("", area["layer"], area["points"], area["radius"], area["owner"], area["kind"]))

    @staticmethod
    def _cells(bounds):
        x, y, u, v = (math.floor(p / 80) for p in bounds)
        for i in range(x, u + 1):
            for j in range(y, v + 1):
                yield i, j

    def add(self, shape):
        self.max_gap = max(self.max_gap, self.rules.clearance_of(shape.net))
        box = shape.bounds()
        for key in self._cells(box):
            self.bins[key].append((shape, box))

    def required(self, shape, other, gap=0.0):
        """Pair-specific edge clearance shared by construction and collision tests."""
        return self._required(shape, other, max(gap, self.rules.clearance_of(shape.net)))

    def _reference(self, shape, other):
        via, wire = (shape, other) if shape.kind == "Via" else (other, shape)
        return wire.net in self.pair and not is_gnd(via.net) and self.pair.get(via.net) != self.pair[wire.net]

    def fanout_distance(self, diameter, width):
        """Minimum mate centreline offset, padded for five-decimal lattice rounding."""
        if not self.plane_guard:
            return 0.0
        return diameter / 2 + self.plane_guard + (width / 2 if self.full_width else 0) + 0.001

    def _required(self, shape, other, gap):
        required = max(gap, self.rules.clearance_of(other.net), self.gaps.get((shape.kind, other.kind), 0.0))
        if self.plane_guard:
            if shape.kind == other.kind == "Via":
                if shape.net and other.net and self.plane_net in (shape.net, other.net) and shape.net != other.net:
                    required = max(required, self.plane_guard)
            elif {shape.kind, other.kind} == {"Via", "Track"}:
                via, wire = (shape, other) if shape.kind == "Via" else (other, shape)
                if via.net != self.plane_net and wire.net in self.pair and wire.net != via.net:
                    # The partner may approach the void up to its centreline guard.
                    required = max(required, self.plane_guard - (0 if self.full_width else wire.radius))
        # Keep the full pair width clear of unrelated antipads on GND references.
        # Check both insertion orders, including a new via near an earlier pair.
        if (self.reference_gap or self.via_track_floor) and {shape.kind, other.kind} == {"Via", "Track"}:
            required = max(required, self.via_track_floor)
            if self._reference(shape, other):
                required = max(required, self.reference_gap)
        return required

    def blockers(self, shape, gap=0.0, *, include_same=False):
        gap = max(gap, self.rules.clearance_of(shape.net))
        xmin, ymin, xmax, ymax = box = shape.bounds(max(gap, self.max_gap))
        seen = set()
        for key in self._cells(box):
            for other, (x, y, u, v) in self.bins.get(key, ()):
                if u < xmin or x > xmax or v < ymin or y > ymax or id(other) in seen:
                    continue
                if not include_same and shape.net and other.net == shape.net:
                    continue
                if shape.layer != other.layer and ALL_LAYERS not in (shape.layer, other.layer):
                    continue
                if (
                    other.kind == "via_keepout"
                    and shape.kind != "Via"
                    or other.kind == "wire_keepout"
                    and shape.kind != "Track"
                ):
                    continue
                seen.add(id(other))
                required = self._required(shape, other, gap)
                measure = (
                    octagonal_track_gap
                    if self.octagonal_tracks
                    and shape.kind == other.kind == "Track"
                    and len(shape.points) == len(other.points) == 2
                    else separation
                )
                if self.octagonal_vias or self.octagonal_reference:
                    if {shape.kind, other.kind} == {"Via", "Track"} and (
                        self.octagonal_vias or self._reference(shape, other)
                    ):
                        measure = octagonal_track_gap
                # Treat a circular plated land as a zero-length capsule too.
                # A bend beside a large mounting pin can clear the circle in
                # Euclidean distance and still clip the imported DRC envelope.
                if (
                    self.octagonal_tracks
                    and {shape.kind, other.kind} == {"TH Pad", "Track"}
                    and sorted((len(shape.points), len(other.points))) == [1, 2]
                ):
                    measure = octagonal_track_gap
                if measure(shape, other) + 1e-7 < required:
                    yield other

    def blocker(self, shape, gap=0.0, *, include_same=False):
        return next(self.blockers(shape, gap, include_same=include_same), None)
