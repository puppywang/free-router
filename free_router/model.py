"""Board model shared by every analysis pass.

Units: mil. Keep the editor's origin, y up; the board need not be centred at (0, 0).
Layer names: "Top", "Inner1", "Inner2", ..., "Bottom".
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

ALL_LAYERS = "*"  # pad present on every copper layer (through-hole)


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

    @property
    def length(self) -> float:
        return math.hypot(self.x2 - self.x1, self.y2 - self.y1)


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
