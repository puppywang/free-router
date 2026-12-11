"""Board model shared by every analysis pass.

Units: mil. Keep the editor's origin, y up; the board need not be centred at (0, 0).
Layer names: "Top", "Inner1", "Inner2", ..., "Bottom".
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

ALL_LAYERS = "*"  # pad present on every copper layer (through-hole)


@dataclass(frozen=True)
class PadShape:
    """One layer of copper in board/editor mil, after the complete DSN placement transform.

    circle uses one centre and radius; rect/polygon use their actual boundary vertices;
    path with one/two points is a round/oval copper stroke. Unknown/ambiguous input is
    retained with exact=False and never used as an axis-aligned connectivity proxy.
    Polygon aperture is metadata only: the Specctra polygon reader ignores it.
    """
    kind: str
    layer: str
    points: tuple
    radius: float = 0.0
    exact: bool = True
    aperture: float = 0.0
    source_kind: str = ""

    @property
    def copper_known(self) -> bool:
        if not self.exact:
            return False
        if self.kind == "circle":
            return len(self.points) == 1 and self.radius > 0
        if self.kind in ("rect", "polygon"):
            return len(self.points) >= 3
        return self.kind == "path" and 1 <= len(self.points) <= 2 and self.radius > 0

    def bounds(self):
        if not self.points:
            return None
        radius = self.radius if self.kind in ("circle", "path") else 0.0
        xs, ys = zip(*self.points)
        return min(xs) - radius, min(ys) - radius, max(xs) + radius, max(ys) + radius

    def mapped(self, transform, layer=None):
        """Apply a rigid transform; the caller already knows the input coordinate frame."""
        return PadShape(self.kind, self.layer if layer is None else layer,
                        tuple(transform(x, y) for x, y in self.points), self.radius,
                        self.exact, self.aperture, self.source_kind)


@dataclass
class Pad:
    comp: str
    num: str
    net: str
    x: float
    y: float
    w: float = 20.0
    h: float = 20.0
    layers: frozenset = frozenset({"Top"})
    # Appended for positional compatibility. None is the legacy estimated rectangle;
    # an empty tuple means DSN geometry was unavailable, not permission to estimate it.
    geometry: tuple[PadShape, ...] | None = None

    def geometry_on(self, layer: str) -> tuple[PadShape, ...]:
        return tuple(s for s in self.geometry or () if s.layer in (layer, ALL_LAYERS))

    def geometry_exact_on(self, layer: str) -> bool:
        shapes = self.geometry_on(layer)
        return bool(shapes) and all(s.copper_known for s in shapes)

    @property
    def key(self) -> str:
        return f"{self.comp}.{self.num}"

    @property
    def through(self) -> bool:
        return ALL_LAYERS in self.layers

    def on(self, layer: str) -> bool:
        return self.through or layer in self.layers

    def rect(self, grow: float = 0.0):
        return (self.x - self.w / 2 - grow, self.y - self.h / 2 - grow,
                self.x + self.w / 2 + grow, self.y + self.h / 2 + grow)


@dataclass
class Comp:
    ref: str
    fp: str
    x: float
    y: float
    rot: float
    bbox: tuple  # (x0, y0, x1, y1)
    pads: list = field(default_factory=list)
    fixed: bool = False
    side: str = "Top"
    value: str = ""  # e.g. "100nF" (from board.json or the schematic), "" if unknown

    @property
    def is_connector(self) -> bool:
        # Match a complete conventional designator prefix. A leading P alone
        # also matches power ICs such as PW1 and PSW1, which are not connectors.
        return bool(re.match(r"^(?:J|P|TP|CN|CON|USB)(?:\d|$)", self.ref, re.I)) or "CONN" in self.fp.upper()

    @property
    def is_ic(self) -> bool:
        return len(self.pads) >= 5 and not self.is_connector

    @property
    def is_two_pin(self) -> bool:
        return len(self.pads) == 2


@dataclass
class Seg:
    net: str
    layer: str
    x1: float
    y1: float
    x2: float
    y2: float
    w: float
    # Index into Board.arcs when this chord is part of a discretized arc track; -1 for a straight track.
    arc: int = -1
    # Copper length per unit of chord length: arc length / chord length for an arc's chords, so that
    # lengths and pair skew add up to the true arc length; 1.0 for a straight track.
    scale: float = 1.0

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1) * self.scale


ARC_CHORD_TOL = 0.05  # mil: largest gap between an arc and its chords (sagitta); 1.3 um


@dataclass(frozen=True)
class Arc:
    """An arc track as the editor stores it: start, end and signed sweep in degrees.

    A positive sweep turns counter-clockwise in the editor frame (y up), the same convention as
    EasyEDA's ARC records and the MCP's stitch geometry.
    """
    net: str
    layer: str
    x1: float
    y1: float
    x2: float
    y2: float
    angle: float
    w: float

    def center_radius(self):
        t = math.radians(self.angle)
        dx, dy = self.x2 - self.x1, self.y2 - self.y1
        k = 0.5 / math.tan(t / 2)
        cx, cy = (self.x1 + self.x2) / 2 - dy * k, (self.y1 + self.y2) / 2 + dx * k
        return cx, cy, math.hypot(self.x1 - cx, self.y1 - cy)

    @property
    def length(self) -> float:
        return abs(math.radians(self.angle)) * self.center_radius()[2]

    def points(self, tol: float = ARC_CHORD_TOL) -> list:
        """Start, end and equally spaced points between them, every chord within tol of the arc."""
        cx, cy, r = self.center_radius()
        t = math.radians(self.angle)
        step = 2 * math.acos(max(-1.0, 1 - tol / r)) if r > tol else math.pi / 8
        n = max(2, math.ceil(abs(t) / min(step, math.pi / 8)))
        a0 = math.atan2(self.y1 - cy, self.x1 - cx)
        mid = [(cx + r * math.cos(a0 + t * i / n), cy + r * math.sin(a0 + t * i / n)) for i in range(1, n)]
        return [(self.x1, self.y1), *mid, (self.x2, self.y2)]


def check_arc(net, layer, x1, y1, x2, y2, angle, w) -> Arc:
    """Validate one arc record; an arc that cannot be placed is an error, never silently dropped."""
    vals = (x1, y1, x2, y2, angle, w)
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals):
        raise ValueError(f"arc on {net or '(no net)'}: non-numeric geometry {vals}")
    if not 1e-9 < abs(angle) < 360 or math.hypot(x2 - x1, y2 - y1) < 1e-9:
        raise ValueError(f"arc on {net or '(no net)'}: degenerate (sweep {angle} deg, "
                         f"start ({x1}, {y1}), end ({x2}, {y2}))")
    return Arc(net or "", layer, float(x1), float(y1), float(x2), float(y2), float(angle), float(w))


@dataclass
class Via:
    net: str
    x: float
    y: float
    d: float = 24.0
    drill: float = 12.0


@dataclass
class Rules:
    width: float = 5.0
    clearance: float = 6.3
    per_net: dict = field(default_factory=dict)  # net -> {"width":, "clearance":}

    def width_of(self, net: str) -> float:
        return self.per_net.get(net, {}).get("width", self.width)

    def clearance_of(self, net: str) -> float:
        return self.per_net.get(net, {}).get("clearance", self.clearance)

    def pitch_of(self, net: str) -> float:
        return self.width_of(net) + self.clearance_of(net)


@dataclass
class Board:
    outline: tuple  # (x0, y0, x1, y1)
    layers: list
    comps: dict  # ref -> Comp
    segs: list = field(default_factory=list)
    vias: list = field(default_factory=list)
    rules: Rules = field(default_factory=Rules)
    planes: dict = field(default_factory=dict)  # net -> [layer names] (copper pours)
    diff_pairs: list = field(default_factory=list)  # [{"p":, "n":, "max_skew_mm":?}]
    routed: bool = False  # tracks were supplied
    source: dict = field(default_factory=dict)
    # schematic snapshot: ref -> {"value", "x", "y", "pins": {num: (x, y)}} (any units; only proximity is used)
    sch: dict = field(default_factory=dict)
    # Arc tracks as read; each is also in segs as chords (Seg.arc = its index), so every geometric
    # check, length and connectivity pass sees arcs without special cases.
    arcs: list = field(default_factory=list)

    def track_count(self) -> int:
        """Track primitives as drawn: straight tracks plus arcs (not their chords)."""
        return sum(1 for s in self.segs if s.arc < 0) + len(self.arcs)

    # ---- derived views -------------------------------------------------
    @property
    def pads(self) -> list:
        return [p for c in self.comps.values() for p in c.pads]

    def nets(self) -> dict:
        out: dict = {}
        for p in self.pads:
            if p.net:
                out.setdefault(p.net, []).append(p)
        return out

    def is_plane_net(self, net: str) -> bool:
        return net in self.planes

    def signal_layers(self) -> list:
        return list(self.layers)

    def pad(self, key: str) -> Pad | None:
        ref, _, num = key.partition(".")
        c = self.comps.get(ref)
        if not c:
            return None
        for p in c.pads:
            if p.num == num:
                return p
        return None


GND_NAMES = ("GND", "AGND", "DGND", "PGND", "GNDA", "GNDD", "VSS", "0V")


def is_gnd(net: str) -> bool:
    n = net.upper()
    return n in GND_NAMES or n.startswith("GND") or n.endswith("_GND")
