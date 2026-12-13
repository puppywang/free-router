"""Post-route signal-integrity checks on a routed board (step 3 of docs/roadmap.md).

Checks, each returning issues with location, net(s), length and a one-line Chinese explanation:

1. Reference plane: every signal segment is referenced to the nearest other layer in the stack that holds a pour.
   Its centre line is sampled over a raster of that layer's copper (pours minus the antipads / clearance cut-outs
   of other nets' vias, through-hole pads and, on shared plane layers, other nets' traces and pads). Lengths over no
   copper are "no reference"; a trace that leaves one net's pour and lands on another net's pour on the same layer
   crosses a split. Critical nets (diff pairs, clocks, high-speed buses) weigh more than ordinary nets. Length
   referenced to a power plane rather than GND is reported for critical nets (acceptable, worth knowing).
2. Return path at layer changes: a via of a critical net whose two sides reference different planes needs a return
   path nearby: a via (or through-hole pad) of the plane net when both planes are the same net, a stitching cap
   between the two plane nets when they differ.
3. Stubs on critical nets: T-branches from the main pad-to-pad path to a third pad or to a dead end, and via barrel
   stubs (a through via whose signal uses only some of the layers; low severity).
4. Diff pair extras (not repeated from semantic.diffpair_analysis): P/N length on different layers, layer changes of
   one leg with no matching via on the other, and uncoupled length away from the pads (split around an obstacle).

Units: mil inside, *_mm fields in mm. Pour geometry comes from floorplan.json "pours" (rects x0/x1/y0/y1, or
"points"/"polygon" [[x, y], ...]); a plane net without geometry covers the board outline.
"""
from __future__ import annotations

import heapq
import math
import re
from collections import defaultdict

import numpy as np

from .model import Board, is_gnd

MIL2MM = 0.0254

SI_DEFAULTS = {
    "si_cell_mil": 2.5,          # raster cell of the plane copper map
    "si_step_mil": 2.5,          # sampling step along a trace
    "si_plane_clear_mil": None,  # antipad / pour clearance; None = the board's default clearance rule
    "si_min_gap_mil": 8.0,       # shorter runs over no copper are raster noise (a trace cutting a plane leaves ~18 mil)
    "si_noref_min_mm": 0.5,      # per net: less no-reference length than this is not an issue
    "si_return_via_mil": 100.0,  # a layer change between same-net planes needs a plane-net via this close
    "si_return_cap_mil": 150.0,  # ... between different-net planes a stitching / decoupling cap this close
    "si_stub_mm": 3.0,           # T-branch / dead-end stub on a critical net
    "si_stub_slow_mm": 25.0,     # ... on a slow bus (CAN / LIN / RS-485): only very long stubs
    "si_breakout_mil": 100.0,    # diff pairs: uncoupled length this close to a pad is breakout, not a split
    "si_diff_layer_mm": 1.0,     # diff pairs: P/N per-layer length mismatch worth reporting
    "si_critical": [],           # extra net-name regexes treated as critical (weight 1)
    "si_ignore": [],             # net-name regexes left out of every SI check
}

WEIGHT = {"diff": 1.0, "highspeed": 1.0, "clock": 1.0, "user": 1.0, "slow_pair": 0.5, "normal": 0.25}
CRITICAL_MIN_WEIGHT = 0.5

_CLOCK_RX = re.compile(r"CLK|SCK|SCLK|MCLK|BCLK|LRCK|XTAL|OSC|MCO|XIN|XOUT|HSE|LSE|(^|_)X(IN|OUT|I|O)(_|$)", re.I)
_HS_RX = re.compile(r"USB.*D[PMN+-]|^D[PM+-]$|ETH|RMII|RGMII|SDIO|SDMMC|QSPI|OSPI|HDMI|LVDS|MIPI|PCIE|SATA|DDR|DQS|"
                    r"TMDS|SERDES|(^|_)RF(_|$)|ANT", re.I)

KIND_ZH = {"split": "跨平面分割", "void": "跨平面空洞/缝隙", "outside": "超出参考平面范围", "noref": "没有参考平面"}


# ---------------------------------------------------------------------------------------------- nets
def classify_nets(board: Board, cfg: dict) -> dict:
    """net -> {"class", "weight"} for signal nets (GND, supplies and plane nets are left out)."""
    from .semantic import detect_diff_pairs, gnd_nets, pair_speed, power_nets
    skip = gnd_nets(board) | power_nets(board) | set(board.planes)
    ign = [re.compile(r, re.I) for r in cfg.get("si_ignore") or []]
    user = [re.compile(r, re.I) for r in cfg.get("si_critical") or []]
    pair_cls = {}
    for dp in detect_diff_pairs(board):
        c = "slow_pair" if pair_speed(board, dp) != "hs" else "diff"  # CAN / RS-485 and USB full speed
        pair_cls[dp["p"]] = pair_cls[dp["n"]] = c
    xtal = set()
    for c in board.comps.values():
        up = c.fp.upper()
        if c.ref.upper().startswith("Y") or "CRYSTAL" in up or "XTAL" in up:
            xtal |= {p.net for p in c.pads if p.net}
    names = set(board.nets()) | {s.net for s in board.segs} | {v.net for v in board.vias}
    out = {}
    for n in sorted(names):
        if not n or n in skip or any(r.search(n) for r in ign):
            continue
        if any(r.search(n) for r in user):
            c = "user"
        elif n in pair_cls:
            c = pair_cls[n]
        elif _HS_RX.search(n):
            c = "highspeed"
        elif n in xtal or _CLOCK_RX.search(n):
            c = "clock"
        else:
            c = "normal"
        out[n] = {"class": c, "weight": WEIGHT[c]}
    return out


# ---------------------------------------------------------------------------------------------- plane copper map
def _layer_name(l) -> str:
    from .io_easyeda import EASYEDA_LAYER
    s = str(l)
    if s.lstrip("-").isdigit():
        return EASYEDA_LAYER.get(int(s), s)
    return s


def pour_shapes(board: Board) -> list:
    """[{"net", "layer", "rect": (x0, y0, x1, y1)} | {"net", "layer", "poly": [(x, y), ...]}] sorted by priority
    (lowest first: painted first, overwritten by the ones after). Explicit "priority" (higher wins) first, else the
    smaller pour wins (an island of another net inside a plane)."""
    spec = (board.source or {}).get("spec") or {}
    out, seen = [], set()
    for i, p in enumerate(spec.get("pours") or []):
        net = p.get("net")
        if not net:
            continue
        lays = [_layer_name(l) for l in p.get("layers") or []] or ["Top", "Bottom"]
        pts = p.get("points") or p.get("polygon")
        if pts:
            poly = [(float(a), float(b)) for a, b in pts]
            xs, ys = [q[0] for q in poly], [q[1] for q in poly]
            geo, area = {"poly": poly}, _poly_area(poly) or (max(xs) - min(xs)) * (max(ys) - min(ys))
        elif all(k in p for k in ("x0", "x1", "y0", "y1")):
            r = (min(p["x0"], p["x1"]), min(p["y0"], p["y1"]), max(p["x0"], p["x1"]), max(p["y0"], p["y1"]))
            geo, area = {"rect": tuple(float(v) for v in r)}, (r[2] - r[0]) * (r[3] - r[1])
        else:
            geo, area = {"rect": tuple(board.outline)}, _rect_area(board.outline)
        for lay in lays:
            out.append({"net": net, "layer": lay, **geo, "_prio": (float(p.get("priority", 0)), -area, i)})
            seen.add((net, lay))
    for net, lays in board.planes.items():  # planes declared without geometry: the whole board
        for lay in lays:
            if (net, lay) not in seen:
                out.append({"net": net, "layer": lay, "rect": tuple(board.outline),
                            "_prio": (0.0, -_rect_area(board.outline), 10 ** 6)})
    out.sort(key=lambda s: s["_prio"])
    return out


def _rect_area(r):
    return (r[2] - r[0]) * (r[3] - r[1])


def _poly_area(poly):
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(poly, poly[1:] + poly[:1]))) / 2


class PlaneMap:
    """Raster of pour copper per plane layer: label = index into self.nets, -1 = no copper."""

    def __init__(self, board: Board, cfg: dict, shapes: list | None = None):
        self.b = board
        self.cell = float(cfg["si_cell_mil"])
        clr = cfg.get("si_plane_clear_mil")
        self.clear = float(board.rules.clearance if clr is None else clr)
        if feedback := board.source.get("plane_feedback"):
            self.clear = max(self.clear, feedback["clearance_mil"])
        x0, y0, x1, y1 = board.outline
        self.x0, self.y0 = x0, y0
        self.nx = max(1, int(math.ceil((x1 - x0) / self.cell)))
        self.ny = max(1, int(math.ceil((y1 - y0) / self.cell)))
        self.shapes = pour_shapes(board) if shapes is None else shapes
        self.nets = sorted({s["net"] for s in self.shapes})
        self.idx = {n: i for i, n in enumerate(self.nets)}
        self.layers = {}  # layer -> int16 [ny, nx]
        self.cover = {}   # layer -> bool [ny, nx]: inside some pour outline (before clearance cut-outs)
        for lay in sorted({s["layer"] for s in self.shapes}, key=lambda l: board.layers.index(l) if l in board.layers else 99):
            self.layers[lay] = self._build(lay)

    def nets_on(self, layer) -> list:
        return sorted({s["net"] for s in self.shapes if s["layer"] == layer})

    # -- raster helpers ------------------------------------------------------
    def _span(self, lo, hi, axis):
        org, n = (self.x0, self.nx) if axis == 0 else (self.y0, self.ny)
        a = max(0, int(math.floor((lo - org) / self.cell)))
        b = min(n, int(math.ceil((hi - org) / self.cell)) + 1)
        return a, b

    def _centres(self, i0, i1, j0, j1):
        xs = self.x0 + (np.arange(i0, i1) + 0.5) * self.cell
        ys = self.y0 + (np.arange(j0, j1) + 0.5) * self.cell
        return np.meshgrid(xs, ys)

    def _build(self, lay):
        b, c = self.b, self.clear
        lab = np.full((self.ny, self.nx), -1, np.int16)
        order = [s for s in self.shapes if s["layer"] == lay]
        for s in order:
            k = self.idx[s["net"]]
            if "rect" in s:
                r = s["rect"]
                i0, i1 = self._span(r[0], r[2], 0)
                j0, j1 = self._span(r[1], r[3], 1)
                X, Y = self._centres(i0, i1, j0, j1)
                m = (X >= r[0]) & (X <= r[2]) & (Y >= r[1]) & (Y <= r[3])
            else:
                poly = s["poly"]
                xs, ys = [q[0] for q in poly], [q[1] for q in poly]
                i0, i1 = self._span(min(xs), max(xs), 0)
                j0, j1 = self._span(min(ys), max(ys), 1)
                X, Y = self._centres(i0, i1, j0, j1)
                m = _in_poly(X, Y, poly)
            sub = lab[j0:j1, i0:i1]
            sub[m] = k
        self.cover[lay] = lab >= 0
        # pours of different nets keep the clearance between them: a later (higher-priority) pour pushes the
        # earlier ones back
        r = int(math.ceil(c / self.cell))
        nets_here = []
        for s in order:
            k = self.idx[s["net"]]
            if k not in nets_here:
                nets_here.append(k)
        for pos, k in enumerate(nets_here):
            higher = [h for h in nets_here[pos + 1:] if h != k]
            if not higher:
                continue
            dil = _dilate(np.isin(lab, higher), r)
            lab[(lab == k) & dil] = -1
        # other nets' copper cuts the pour: vias and through-hole pads on every layer, traces and pads on this one
        for v in b.vias:
            self._cut_circle(lab, v.x, v.y, v.d / 2 + c, v.net)
        for p in b.pads:
            if not p.on(lay):
                continue
            if p.through and abs(p.w - p.h) < 1.0:  # round through-hole pin (DSN gives only its bounding box)
                self._cut_circle(lab, p.x, p.y, p.w / 2 + c, p.net)
            else:
                self._cut_rect(lab, p.rect(c), p.net)
        for s in b.segs:
            if s.layer == lay:
                self._cut_capsule(lab, s, s.w / 2 + c)
        return lab

    def _keep(self, sub, net):
        k = self.idx.get(net, -2)
        return sub != k

    def _cut_circle(self, lab, x, y, r, net):
        i0, i1 = self._span(x - r, x + r, 0)
        j0, j1 = self._span(y - r, y + r, 1)
        if i0 >= i1 or j0 >= j1:
            return
        X, Y = self._centres(i0, i1, j0, j1)
        sub = lab[j0:j1, i0:i1]
        sub[((X - x) ** 2 + (Y - y) ** 2 <= r * r) & self._keep(sub, net)] = -1

    def _cut_rect(self, lab, r, net):
        i0, i1 = self._span(r[0], r[2], 0)
        j0, j1 = self._span(r[1], r[3], 1)
        if i0 >= i1 or j0 >= j1:
            return
        X, Y = self._centres(i0, i1, j0, j1)
        sub = lab[j0:j1, i0:i1]
        sub[(X >= r[0]) & (X <= r[2]) & (Y >= r[1]) & (Y <= r[3]) & self._keep(sub, net)] = -1

    def _cut_capsule(self, lab, s, r):
        i0, i1 = self._span(min(s.x1, s.x2) - r, max(s.x1, s.x2) + r, 0)
        j0, j1 = self._span(min(s.y1, s.y2) - r, max(s.y1, s.y2) + r, 1)
        if i0 >= i1 or j0 >= j1:
            return
        X, Y = self._centres(i0, i1, j0, j1)
        sub = lab[j0:j1, i0:i1]
        sub[(_seg_dist(X, Y, s.x1, s.y1, s.x2, s.y2) <= r) & self._keep(sub, s.net)] = -1

    def at(self, layer, xs, ys) -> np.ndarray:
        return self._look(self.layers.get(layer), xs, ys, -1)

    def covered(self, layer, xs, ys) -> np.ndarray:
        return self._look(self.cover.get(layer), xs, ys, False)

    def _look(self, arr, xs, ys, empty):
        xs, ys = np.asarray(xs, float), np.asarray(ys, float)
        if arr is None:
            return np.full(xs.shape, empty, np.int16 if empty == -1 else bool)
        i = np.floor((xs - self.x0) / self.cell).astype(int)
        j = np.floor((ys - self.y0) / self.cell).astype(int)
        ok = (i >= 0) & (i < self.nx) & (j >= 0) & (j < self.ny)
        out = np.full(xs.shape, empty, arr.dtype)
        out[ok] = arr[j[ok], i[ok]]
        return out


def _dilate(mask, r):
    if r <= 0:
        return mask
    out = mask.copy()
    ny, nx = mask.shape
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dx * dx + dy * dy > r * r or (dx == 0 and dy == 0):
                continue
            ys0, ys1 = max(0, dy), ny + min(0, dy)
            xs0, xs1 = max(0, dx), nx + min(0, dx)
            out[ys0:ys1, xs0:xs1] |= mask[ys0 - dy:ys1 - dy, xs0 - dx:xs1 - dx]
    return out


def _in_poly(X, Y, poly):
    inside = np.zeros(X.shape, bool)
    n = len(poly)
    for k in range(n):
        (xa, ya), (xb, yb) = poly[k], poly[(k + 1) % n]
        if ya == yb:
            continue
        cond = (ya > Y) != (yb > Y)
        xc = xa + (Y - ya) * (xb - xa) / (yb - ya)
        inside ^= cond & (X < xc)
    return inside


def _seg_dist(X, Y, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 <= 1e-12:
        return np.hypot(X - ax, Y - ay)
    t = np.clip(((X - ax) * dx + (Y - ay) * dy) / L2, 0.0, 1.0)
    return np.hypot(X - (ax + t * dx), Y - (ay + t * dy))


# ---------------------------------------------------------------------------------------------- reference layers
def reference_layers(board: Board, pm: PlaneMap) -> dict:
    """signal layer -> {"refs": [plane layers], "dist": layers apart, "kind": "plane" | "coplanar" | "none"}.

    The reference of a layer is the nearest *other* layer holding a pour (ties: both, GND first). A layer with no
    other pour layer but a pour of its own (2-layer board, bottom traces inside the bottom GND pour) is coplanar."""
    planes = [l for l in board.layers if l in pm.layers]
    out = {}
    for i, lay in enumerate(board.layers):
        cand = [(abs(board.layers.index(p) - i), p) for p in planes if p != lay]
        if cand:
            d = min(c[0] for c in cand)
            refs = [p for dd, p in cand if dd == d]
            refs.sort(key=lambda p: (not any(is_gnd(n) for n in pm.nets_on(p)), board.layers.index(p)))
            out[lay] = {"refs": refs, "dist": d, "kind": "plane"}
        elif lay in pm.layers:
            out[lay] = {"refs": [], "dist": 0, "kind": "coplanar"}
        else:
            out[lay] = {"refs": [], "dist": None, "kind": "none"}
    return out


def _ref_label(pm, refs, xs, ys):
    """Label under the samples on the first reference layer with copper there (-1 = none)."""
    lab = np.full(np.shape(xs), -1, np.int16)
    for r in refs:
        cur = pm.at(r, xs, ys)
        take = (lab < 0) & (cur >= 0)
        lab[take] = cur[take]
    return lab


def _ref_layer_at(pm, refs, x, y):
    for r in refs:
        if pm.at(r, [x], [y])[0] >= 0:
            return r
    return refs[0] if refs else None


# ---------------------------------------------------------------------------------------------- 1. reference plane
def check_reference(board: Board, pm: PlaneMap, refmap: dict, classes: dict, cfg: dict) -> dict:
    step, min_gap = float(cfg["si_step_mil"]), float(cfg["si_min_gap_mil"])
    nets_stats = defaultdict(lambda: {"length_mm": 0.0, "noref_mm": 0.0, "split": 0, "split_mm": 0.0,
                                      "slot": 0, "powerref_mm": 0.0, "coplanar_mm": 0.0, "ref_nets": defaultdict(float),
                                      "events": []})
    # own-net vias / through-hole pads leave an antipad under the trace's own start: not a reference defect
    own = defaultdict(list)
    for v in board.vias:
        own[v.net].append((v.x, v.y, v.d / 2 + pm.clear + pm.cell))
    for p in board.pads:
        if p.through:
            own[p.net].append((p.x, p.y, max(p.w, p.h) / 2 + pm.clear + pm.cell))
    own = {n: np.array(v) for n, v in own.items()}
    gnd_idx = {i for i, n in enumerate(pm.nets) if is_gnd(n)}

    chain = None  # running state over consecutive segments of one polyline
    for s in board.segs:
        if s.net not in classes:
            _flush(chain, nets_stats, pm, min_gap)
            chain = None
            continue
        st = nets_stats[s.net]
        st["length_mm"] += s.length * MIL2MM
        ref = refmap.get(s.layer, {"kind": "none", "refs": []})
        if ref["kind"] != "plane":
            key = "coplanar_mm" if ref["kind"] == "coplanar" else "noref_mm"
            st[key] += s.length * MIL2MM
            _flush(chain, nets_stats, pm, min_gap)
            if ref["kind"] == "none":
                st["events"].append({"kind": "noref", "layer": s.layer, "ref": None, "len_mm": s.length * MIL2MM,
                                     "at": _mid(s), "nets": []})
            chain = None
            continue
        n = max(1, int(math.ceil(s.length / step)))
        t = (np.arange(n) + 0.5) / n
        xs, ys = s.x1 + t * (s.x2 - s.x1), s.y1 + t * (s.y2 - s.y1)
        dl = s.length / n
        lab = _ref_label(pm, ref["refs"], xs, ys)
        o = own.get(s.net)
        keep = np.ones(n, bool)
        if o is not None and len(o):
            d2 = (xs[:, None] - o[None, :, 0]) ** 2 + (ys[:, None] - o[None, :, 1]) ** 2
            keep = ~((d2 <= o[None, :, 2] ** 2).any(axis=1) & (lab < 0))  # copper there still counts
        for k in set(lab[keep & (lab >= 0)].tolist()):
            st["ref_nets"][pm.nets[k]] += float((lab[keep] == k).sum()) * dl * MIL2MM
            if k not in gnd_idx:
                st["powerref_mm"] += float((lab[keep] == k).sum()) * dl * MIL2MM
        cont = (chain is not None and chain["net"] == s.net and chain["layer"] == s.layer
                and abs(chain["end"][0] - s.x1) < 0.5 and abs(chain["end"][1] - s.y1) < 0.5)
        if not cont:
            _flush(chain, nets_stats, pm, min_gap)
            chain = {"net": s.net, "layer": s.layer, "refs": ref["refs"], "runs": []}
        chain["end"] = (s.x2, s.y2)
        runs = chain["runs"]  # [label, length, x0, y0, x1, y1]
        for k in range(n):
            if not keep[k]:
                continue
            L = int(lab[k])
            if runs and runs[-1][0] == L:
                r = runs[-1]
                r[1] += dl
                r[4], r[5] = xs[k], ys[k]
            else:
                runs.append([L, dl, xs[k], ys[k], xs[k], ys[k]])
    _flush(chain, nets_stats, pm, min_gap)
    return nets_stats


def _mid(s):
    return ((s.x1 + s.x2) / 2, (s.y1 + s.y2) / 2)


def _flush(chain, nets_stats, pm, min_gap):
    """Classify the runs over no copper of a finished polyline: split (pour A → gap → pour B), outside (beyond the
    pour outline) or void (a hole / slot in the pour)."""
    if not chain or not chain["runs"]:
        return
    st = nets_stats[chain["net"]]
    runs = chain["runs"]
    for i, r in enumerate(runs):
        if r[0] >= 0:
            # direct label change A -> B with no gap in between (raster rounding): still a split
            if i > 0 and runs[i - 1][0] >= 0 and runs[i - 1][0] != r[0]:
                a, b = pm.nets[runs[i - 1][0]], pm.nets[r[0]]
                st["split"] += 1
                st["events"].append({"kind": "split", "layer": chain["layer"], "ref": _ref_layer_at(pm, chain["refs"], r[2], r[3]),
                                     "len_mm": 0.0, "at": (r[2], r[3]), "nets": [a, b]})
            continue
        left = runs[i - 1][0] if i > 0 else None
        right = runs[i + 1][0] if i + 1 < len(runs) else None
        at = ((r[2] + r[4]) / 2, (r[3] + r[5]) / 2)
        refl = chain["refs"][0]
        inside = any(pm.covered(l, [at[0]], [at[1]])[0] for l in chain["refs"])
        if left is not None and right is not None and left != right:
            kind = "split"
        elif not inside:
            kind = "outside"  # beyond the pour outline (board edge, pour drawn smaller than the board)
        else:
            kind = "void"     # a hole in the pour: antipads, a cut by other copper on a shared plane layer
        if kind != "split" and r[1] < min_gap:
            continue
        mm = r[1] * MIL2MM
        st["noref_mm"] += mm
        ev = {"kind": kind, "layer": chain["layer"], "ref": refl, "len_mm": mm, "at": at,
              "nets": [pm.nets[x] for x in (left, right) if x is not None and x >= 0]}
        if kind == "split":
            st["split"] += 1
            st["split_mm"] += mm
        elif kind == "void" and left is not None and right is not None:
            st["slot"] += 1  # crossed a slot: copper on both sides, none under the trace
        st["events"].append(ev)


# ---------------------------------------------------------------------------------------------- 2. return path
def _touch_layers(board, v, segs_by_net, pads_by_net):
    lays = set()
    for s in segs_by_net.get(v.net, []):
        tol = v.d / 2 + s.w / 2
        if math.hypot(s.x1 - v.x, s.y1 - v.y) <= tol or math.hypot(s.x2 - v.x, s.y2 - v.y) <= tol:
            lays.add(s.layer)
    for p in pads_by_net.get(v.net, []):
        r = p.rect(v.d / 2)
        if r[0] <= v.x <= r[2] and r[1] <= v.y <= r[3]:
            if p.geometry and all(g.copper_known for g in p.geometry):
                from .spacing import Shape, separation

                for g in p.geometry:
                    pad = Shape(p.net, g.layer, g.points, g.radius, p.key)
                    if separation(pad, Shape(v.net, g.layer, ((v.x, v.y),), v.d / 2, v.net)) <= 1e-7:
                        lays.update(board.layers if g.layer == "*" else [g.layer])
                continue
            lays |= set(board.layers) if p.through else set(p.layers)
    return lays


def _plane_net_near(pm, layer, x, y, r):
    """Majority pour net on a ring around (x, y): the plane the return current flows in next to a via."""
    ang = np.linspace(0, 2 * math.pi, 16, endpoint=False)
    for rr in (r, 1.5 * r, 2.5 * r):
        lab = pm.at(layer, x + rr * np.cos(ang), y + rr * np.sin(ang))
        lab = lab[lab >= 0]
        if len(lab):
            return pm.nets[int(np.bincount(lab).argmax())]
    return None


def return_via_subset(paths, sites, plane_net, plane_layers):
    """Choose indices from a mutually legal set of via sites on verified planes.

    Preserve the best achievable worst return distance, then minimize via count
    by exact set cover. The caller must recheck the selected sites in the editor.
    """
    targets = [p for p in paths if p["missing"] and p["need"] == "via"
               and p["plane_nets"] == [plane_net]]
    if not targets:
        return []
    if len(targets) > 16 or len(sites) > 128:
        raise ValueError("Split large return problems into local groups")
    distances = []
    for p in targets:
        if not {x.split("/", 1)[0] for x in p["refs"]}.issubset(plane_layers):
            raise ValueError("Return site planes do not cover the signal references")
        row = [math.dist(p["at"], site) for site in sites]
        if any(not math.isfinite(d) for d in row) or min(row, default=math.inf) > p["limit_mil"]:
            raise ValueError(f"No eligible return site for {p['net']}")
        distances.append(row)
    worst = max(map(min, distances))
    best = {0: ()}
    for i, column in enumerate(zip(*distances)):
        mask = sum(1 << j for j, d in enumerate(column) if d <= min(worst, targets[j]["limit_mil"]))
        for covered, used in list(best.items()):
            new = mask | covered
            if new not in best or len(used) + 1 < len(best[new]):
                best[new] = used + (i,)
    return list(best[(1 << len(targets)) - 1])


def check_return_path(board: Board, pm: PlaneMap, refmap: dict, classes: dict, cfg: dict) -> list:
    crit = {n for n, c in classes.items() if c["weight"] >= CRITICAL_MIN_WEIGHT}
    segs_by_net, pads_by_net = defaultdict(list), defaultdict(list)
    for s in board.segs:
        segs_by_net[s.net].append(s)
    for p in board.pads:
        pads_by_net[p.net].append(p)
    caps = [c for c in board.comps.values() if c.is_two_pin and (c.ref.upper().startswith("C") or "CAP" in c.fp.upper())]
    out = []
    for v in board.vias:
        if v.net not in crit:
            continue
        lays = _touch_layers(board, v, segs_by_net, pads_by_net)
        if len(lays) < 2:
            continue
        sides = {}
        for lay in sorted(lays, key=board.layers.index):
            ref = refmap.get(lay, {})
            if ref.get("kind") != "plane":
                continue
            rl = ref["refs"][0]
            net = _plane_net_near(pm, rl, v.x, v.y, v.d / 2 + pm.clear + 2 * pm.cell)
            if net:
                sides[lay] = (rl, net)
        planes = set(sides.values())
        if len({p[0] for p in planes}) < 2:
            continue  # same reference layer on both sides (or a side without reference, reported by check 1)
        pnets = sorted({p[1] for p in planes})
        rec = {"net": v.net, "at": (v.x, v.y), "layers": sorted(sides, key=board.layers.index),
               "refs": [f"{sides[l][0]}/{sides[l][1]}" for l in sorted(sides, key=board.layers.index)],
               "plane_nets": pnets, "weight": classes[v.net]["weight"]}
        if len(pnets) == 1:
            thr = float(cfg["si_return_via_mil"])
            pts = [(u.x, u.y) for u in board.vias if u.net == pnets[0]]
            pts += [(p.x, p.y) for p in pads_by_net.get(pnets[0], []) if p.through]
            d = min((math.hypot(x - v.x, y - v.y) for x, y in pts), default=math.inf)
            rec.update({"need": "via", "nearest_mil": None if math.isinf(d) else round(d, 1), "limit_mil": thr})
        else:
            thr = float(cfg["si_return_cap_mil"])
            best, bref = math.inf, None
            for c in caps:
                if {p.net for p in c.pads} >= set(pnets[:2]):
                    d = min(math.hypot(p.x - v.x, p.y - v.y) for p in c.pads)
                    if d < best:
                        best, bref = d, c.ref
            rec.update({"need": "cap", "nearest_mil": None if math.isinf(best) else round(best, 1), "cap": bref,
                        "limit_mil": thr})
        rec["missing"] = rec["nearest_mil"] is None or rec["nearest_mil"] > thr
        out.append(rec)
    return out


# ---------------------------------------------------------------------------------------------- 3. stubs
def _dijkstra(adj, srcs):
    dist = {s: 0.0 for s in srcs}
    prev = {s: None for s in srcs}
    pq = [(0.0, s) for s in srcs]
    heapq.heapify(pq)
    while pq:
        d, x = heapq.heappop(pq)
        if d > dist.get(x, math.inf) + 1e-9:
            continue
        for y, w, _ in adj[x]:
            nd = d + w
            if nd < dist.get(y, math.inf) - 1e-9:
                dist[y], prev[y] = nd, x
                heapq.heappush(pq, (nd, y))
    return dist, prev


def _path(prev, node):
    out = []
    while node is not None:
        out.append(node)
        node = prev[node]
    return out


_PROTECT_RX = re.compile(r"ESD|TVS|USBLC|PESD|PRTR|SRV05|TPD\d|SP0\d|SMF|SMAJ|SMBJ|RCLAMP|NUP\d", re.I)


def _through_part(board: Board, pad, skip_nets) -> bool:
    """Is this pad a candidate end of a net's main path (a driver, receiver or in-line part)? Protection diodes,
    shunt parts to GND / a supply (termination, load caps, pull-ups) and test points are not."""
    c = board.comps[pad.comp]
    if c.ref.upper().startswith("TP") or _PROTECT_RX.search(f"{c.value} {c.fp}") or c.ref.upper().startswith("D"):
        return False
    if c.is_two_pin:
        other = [q for q in c.pads if q is not pad]
        if other and (other[0].net in skip_nets or not other[0].net):
            return False
    return True


def _split_at_tees(segs, vias) -> list:
    """Split segments where another segment's end (same net and layer) or a via lands on their interior, so a
    T-junction is a graph node: the copper graph would otherwise route a branch through the far segment ends."""
    from .model import Seg
    cuts = defaultdict(list)  # segment index -> [t]
    for i, s in enumerate(segs):
        L = s.length
        if L < 1e-6:
            continue
        pts = [((t.x1, t.y1), t.w) for t in segs if t is not s and t.net == s.net and t.layer == s.layer]
        pts += [((t.x2, t.y2), t.w) for t in segs if t is not s and t.net == s.net and t.layer == s.layer]
        pts += [((v.x, v.y), v.d) for v in vias if v.net == s.net]
        for (px, py), w in pts:
            dx, dy = s.x2 - s.x1, s.y2 - s.y1
            t = ((px - s.x1) * dx + (py - s.y1) * dy) / (L * L)
            if not (1e-3 < t < 1 - 1e-3) or t * L < 0.5 or (1 - t) * L < 0.5:
                continue
            if math.hypot(px - (s.x1 + t * dx), py - (s.y1 + t * dy)) <= max(s.w, w) / 2 + 0.5:
                cuts[i].append(t)
    out = []
    for i, s in enumerate(segs):
        ts = [0.0] + sorted(set(round(t, 6) for t in cuts.get(i, []))) + [1.0]
        for a, b in zip(ts, ts[1:]):
            out.append(Seg(s.net, s.layer, s.x1 + a * (s.x2 - s.x1), s.y1 + a * (s.y2 - s.y1),
                           s.x1 + b * (s.x2 - s.x1), s.y1 + b * (s.y2 - s.y1), s.w, s.arc, s.scale))
    return out


def check_stubs(board: Board, classes: dict, cfg: dict) -> dict:
    """Branches off the main pad-to-pad path (to a third pad or a dead end) and via barrel stubs, on critical nets."""
    from .copper import CopperGraph
    from .semantic import gnd_nets, power_nets
    crit = {n for n, c in classes.items() if c["weight"] >= CRITICAL_MIN_WEIGHT}
    skip_nets = gnd_nets(board) | power_nets(board) | set(board.planes)
    cvias = [v for v in board.vias if v.net in crit]
    sub = Board(outline=board.outline, layers=board.layers, comps=board.comps,
                segs=_split_at_tees([s for s in board.segs if s.net in crit], cvias), vias=cvias,
                rules=board.rules, planes={}, routed=True)
    g = CopperGraph(sub)
    nets = board.nets()
    stubs, barrels = [], []
    for net in sorted(crit):
        pads = [p for p in nets.get(net, [])]
        if len(pads) < 2 or not any(s.net == net for s in sub.segs):
            continue
        thr = float(cfg["si_stub_slow_mm"] if classes[net]["class"] == "slow_pair" else cfg["si_stub_mm"])
        pn = [f"pad:{p.key}" for p in pads]
        runs = {a: _dijkstra(g.adj, [a]) for a in pn}
        # the main path joins drivers / receivers / in-line parts; protection, shunt and test pads hang off it
        ends = [f"pad:{p.key}" for p in pads if _through_part(board, p, skip_nets)]
        ends = ends if len(ends) >= 2 else pn
        best = None
        for i, a in enumerate(ends):
            for b in ends[i + 1:]:
                d = runs[a][0].get(b)
                if d is not None and (best is None or d > best[0]):
                    best = (d, a, b)
        if best is None:
            continue
        tree = set(_path(runs[best[1]][1], best[2]))
        rest = [p for p in pn if p not in tree]
        while rest:  # attach the other pads, nearest first: each attachment path is a branch
            dist, prev = _dijkstra(g.adj, list(tree))
            reach = [p for p in rest if p in dist]
            if not reach:
                break
            c = min(reach, key=lambda p: dist[p])
            path = _path(prev, c)
            if dist[c] * MIL2MM > thr:
                att = g.node_xy.get(path[-1]) or g.node_xy.get(c)
                stubs.append({"net": net, "kind": "branch", "to": c[4:], "len_mm": round(dist[c] * MIL2MM, 2),
                              "at": att, "limit_mm": thr, "weight": classes[net]["weight"]})
            tree |= set(path)
            rest.remove(c)
        # dead ends: a segment end touching nothing but its own segment
        dist, _ = _dijkstra(g.adj, list(tree))
        for nid, nb in g.adj.items():
            if not nid.startswith("seg:") or g.node_net.get(nid) != net or nid in tree:
                continue
            i, end = nid.split(":")[1:]
            other = f"seg:{i}:{'b' if end == 'a' else 'a'}"
            if any(y != other and not y.startswith(f"cut:{i}:") for y, _, _ in nb):
                continue
            d = dist.get(nid)
            if d is not None and d * MIL2MM > thr:
                stubs.append({"net": net, "kind": "dead_end", "to": None, "len_mm": round(d * MIL2MM, 2),
                              "at": g.node_xy[nid], "limit_mm": thr, "weight": classes[net]["weight"]})
    # via barrel stubs: a through via whose signal uses only part of the stack
    if len(board.layers) > 2:
        segs_by_net, pads_by_net = defaultdict(list), defaultdict(list)
        for s in board.segs:
            segs_by_net[s.net].append(s)
        for p in board.pads:
            pads_by_net[p.net].append(p)
        last = len(board.layers) - 1
        for v in board.vias:
            if v.net not in crit:
                continue
            lays = _touch_layers(board, v, segs_by_net, pads_by_net)
            idx = sorted(board.layers.index(l) for l in lays if l in board.layers)
            if len(idx) < 2:
                continue
            extra = idx[0] + (last - idx[-1])
            if extra > 0:
                barrels.append({"net": v.net, "at": (v.x, v.y), "layers": [board.layers[i] for i in idx],
                                "stub_layers": extra, "weight": classes[v.net]["weight"]})
    return {"stubs": stubs, "barrels": barrels}


# ---------------------------------------------------------------------------------------------- 4. diff pairs
def _coverage_intervals(s, others, pads, gap, breakout):
    """Intervals on the supporting line of a chord, before clipping and union.

    Work in distance along the chord. An arc's chord inherits its share of the arc
    length. Each capsule consists of an oriented rectangle and two end discs.
    """
    x, y = s.x1, s.y1
    length = math.hypot(s.x2 - x, s.y2 - y)
    if length == 0:
        return 0., []
    ux, uy = (s.x2 - x) / length, (s.y2 - y) / length
    covered = []

    def disc(cx, cy, radius):
        dx, dy = cx - x, cy - y
        det = radius**2 - (dx*uy - dy*ux)**2
        if det > 0:
            delta, centre = math.sqrt(det), dx*ux + dy*uy
            covered.append((centre - delta, centre + delta))

    for px, py in pads:
        disc(px, py, breakout)
    for t in others:
        if t.layer != s.layer:
            continue
        disc(t.x1, t.y1, gap)
        dx, dy = t.x2 - t.x1, t.y2 - t.y1
        size = math.hypot(dx, dy)
        if not size:
            continue
        disc(t.x2, t.y2, gap)
        vx, vy = dx / size, dy / size
        a, b = x - t.x1, y - t.y1
        lo, hi = 0., length
        for base, slope, left, right in (
                (a*vx + b*vy, ux*vx + uy*vy, 0., size),
                (a*vy - b*vx, ux*vy - uy*vx, -gap, gap)):
            if abs(slope) < 1e-12:
                if base < left - 1e-9 or base > right + 1e-9:
                    break
            else:
                t1, t2 = (left - base) / slope, (right - base) / slope
                lo, hi = max(lo, min(t1, t2)), min(hi, max(t1, t2))
        else:
            if hi > lo:
                covered.append((lo, hi))

    return length, covered


def _uncoupled(s, others, pads, gap, breakout):
    """Uncovered length of one centreline after union of partner capsules and pad discs."""
    length, covered = _coverage_intervals(s, others, pads, gap, breakout)
    if not length:
        return 0., None
    x, y = s.x1, s.y1
    ux, uy = (s.x2 - x) / length, (s.y2 - y) / length
    cursor, total, spot = 0., 0., None
    covered.append((length, length))
    for lo, hi in sorted(covered):
        if lo > cursor + 1e-9:
            total += lo - cursor
            d = (lo + cursor) / 2
            spot = spot or (x + ux*d, y + uy*d)
        cursor = max(cursor, hi)
        if cursor >= length:
            break
    return total * s.length / length, spot


def check_diffpairs(board: Board, classes: dict, cfg: dict) -> list:
    from .semantic import detect_diff_pairs
    nets = board.nets()
    out = []
    for dp in detect_diff_pairs(board):
        P, N = dp["p"], dp["n"]
        if P not in classes or N not in classes:
            continue
        sp = [s for s in board.segs if s.net == P]
        sn = [s for s in board.segs if s.net == N]
        if not sp or not sn:
            continue
        lay_p, lay_n = defaultdict(float), defaultdict(float)
        for s in sp:
            lay_p[s.layer] += s.length
        for s in sn:
            lay_n[s.layer] += s.length
        mismatch = sum(abs(lay_p[l] - lay_n[l]) for l in set(lay_p) | set(lay_n)) / 2 * MIL2MM
        pitch = board.rules.width_of(P) + board.rules.clearance_of(P)
        vd = max(4 * pitch, 60.0)
        vp = [v for v in board.vias if v.net == P]
        vn = [v for v in board.vias if v.net == N]
        unpaired = [(v.x, v.y, v.net) for a, b in ((vp, vn), (vn, vp)) for v in a
                    if min((math.hypot(v.x - u.x, v.y - u.y) for u in b), default=math.inf) > vd]
        gap = 2 * pitch + 4
        pads = [(p.x, p.y) for n in (P, N) for p in nets.get(n, [])]
        bo = float(cfg["si_breakout_mil"])
        mid, spots = 0.0, []
        for legs, others in ((sp, sn), (sn, sp)):
            for s in legs:
                free, spot = _uncoupled(s, others, pads, gap, bo)
                mid += free
                if spot is not None:
                    spots.append(spot)
        mid_mm = mid / 2 * MIL2MM  # both legs counted: per-pair length
        out.append({"p": P, "n": N, "class": classes[P]["class"], "weight": classes[P]["weight"],
                    "layer_mismatch_mm": round(mismatch, 2),
                    "len_by_layer_mm": {l: [round(lay_p[l] * MIL2MM, 1), round(lay_n[l] * MIL2MM, 1)]
                                        for l in sorted(set(lay_p) | set(lay_n), key=board.layers.index)},
                    "unpaired_vias": [(round(x, 1), round(y, 1), n) for x, y, n in unpaired],
                    "uncoupled_mid_mm": round(mid_mm, 6), "uncoupled_at": spots[:5],
                    "multidrop": len(nets.get(P, [])) > 2 or len(nets.get(N, [])) > 2})
    return out


# ---------------------------------------------------------------------------------------------- driver
def _xy(p):
    return [round(float(p[0]), 1), round(float(p[1]), 1)] if p else None


def _region(pts, pad=40.0):
    pts = [p for p in pts if p]
    if not pts:
        return None
    xs, ys = [float(p[0]) for p in pts], [float(p[1]) for p in pts]
    return [round(min(xs) - pad, 1), round(min(ys) - pad, 1), round(max(xs) + pad, 1), round(max(ys) + pad, 1)]


def run_si(board: Board, cfg: dict | None = None) -> dict:
    """All SI checks on a routed board -> {"metrics", "issues", "nets", "layers", "notes", ...}."""
    spec = (board.source or {}).get("spec") or {}
    cfg = {**SI_DEFAULTS, **(spec.get("analysis") or {}), **(cfg or {})}
    if feedback := board.source.get("plane_feedback"):
        cfg["si_plane_clear_mil"] = max(cfg.get("si_plane_clear_mil") or 0, feedback["clearance_mil"])
    res = {"enabled": True, "notes": [], "issues": []}
    if not board.routed or not board.segs:
        res.update({"enabled": False, "notes": ["没有布线：跳过信号完整性检查"], "metrics": None})
        return res
    classes = classify_nets(board, cfg)
    pm = PlaneMap(board, cfg)
    refmap = reference_layers(board, pm)
    res["layers"] = {l: {**refmap[l], "pours": pm.nets_on(l)} for l in board.layers}
    res["plane_clear_mil"] = pm.clear
    if not pm.layers:
        res["notes"].append("板上没有铺铜平面：所有走线都没有参考平面，跳过逐线检查（2 层板建议在底层铺 GND）")
    stats = check_reference(board, pm, refmap, classes, cfg) if pm.layers else {}
    rets = check_return_path(board, pm, refmap, classes, cfg) if pm.layers else []
    st = check_stubs(board, classes, cfg)
    dps = check_diffpairs(board, classes, cfg)

    crit = lambda n: classes[n]["weight"] >= CRITICAL_MIN_WEIGHT  # noqa: E731
    issues = []
    nets_out = {}
    for net, s in sorted(stats.items()):
        c = classes[net]
        nets_out[net] = {"class": c["class"], "weight": c["weight"], "length_mm": round(s["length_mm"], 1),
                         "noref_mm": round(s["noref_mm"], 2), "split": s["split"], "split_mm": round(s["split_mm"], 2),
                         "slot": s["slot"], "powerref_mm": round(s["powerref_mm"], 1), "coplanar_mm": round(s["coplanar_mm"], 1),
                         "ref_nets_mm": {k: round(v, 1) for k, v in sorted(s["ref_nets"].items())}}
        if not s["split"] and not (s["slot"] and crit(net)) and s["noref_mm"] < cfg["si_noref_min_mm"]:
            continue
        evs = sorted(s["events"], key=lambda e: (e["kind"] != "split", -e["len_mm"]))
        w = c["weight"]
        sev = w * min(1.0, 0.4 * s["split"] + 0.15 * s["slot"] + s["noref_mm"] / 10.0)
        top = evs[0]
        if top["kind"] == "split":
            why = (f"{net} 在 {top['layer']} 上跨过 {top['ref']} 的 {'/'.join(top['nets'])} 平面分割"
                   f"（{_xy(top['at'])} mil），回流被迫绕行")
        elif top["kind"] == "noref":
            why = f"{net} 在 {top['layer']} 上共 {s['noref_mm']:.1f} mm 走线没有相邻的参考平面层"
        else:
            where = "空洞或缝隙（反焊盘、被其他走线切开）" if top["kind"] == "void" else "铺铜范围外"
            why = (f"{net} 有 {s['noref_mm']:.1f} mm 走在参考平面的{where}上方，"
                   f"最长一段在 {top['layer']} {_xy(top['at'])} mil（参考 {top['ref']}）")
        extra = [f"{s['split']} 处跨分割" if s["split"] else "", f"{s['slot']} 处横跨缝隙" if s["slot"] else ""]
        extra = [e for e in extra if e]
        if extra and not (top["kind"] == "split" and s["split"] == 1 and not s["slot"]):
            why += "；" + "、".join(extra)
        issues.append({"kind": "si_reference", "severity": round(min(1.0, sev), 3), "nets": [net], "class": c["class"],
                       "critical": crit(net), "why": why, "region": _region([e["at"] for e in evs[:8]]),
                       "noref_mm": round(s["noref_mm"], 2), "split": s["split"], "slot": s["slot"],
                       "events": [{**e, "at": _xy(e["at"]), "len_mm": round(e["len_mm"], 2)} for e in evs[:8]]})
    by_net = defaultdict(list)
    for r in rets:
        if r["missing"]:
            by_net[r["net"]].append(r)
    for net, rs in sorted(by_net.items()):
        r0 = rs[0]
        need = "回流过孔" if r0["need"] == "via" else "缝合/退耦电容"
        near = f"最近 {r0['nearest_mil']:.0f} mil" if r0["nearest_mil"] is not None else "附近没有"
        why = (f"{net} 的过孔 {_xy(r0['at'])} 从 {r0['layers'][0]}（参考 {r0['refs'][0]}）换到 {r0['layers'][-1]}"
               f"（参考 {r0['refs'][-1]}），{r0['limit_mil']:.0f} mil 内没有{need}（{near}）")
        if len(rs) > 1:
            why += f"；共 {len(rs)} 个过孔"
        issues.append({"kind": "si_return_path", "severity": round(min(0.6, r0["weight"] * (0.2 + 0.1 * len(rs))), 3),
                       "nets": [net], "class": classes[net]["class"], "critical": True, "why": why,
                       "region": _region([r["at"] for r in rs]),
                       "vias": [{k: (_xy(v) if k == "at" else v) for k, v in r.items() if k != "weight"} for r in rs]})
    sb = defaultdict(list)
    for x in st["stubs"]:
        sb[x["net"]].append(x)
    for net, xs in sorted(sb.items()):
        xs.sort(key=lambda x: -x["len_mm"])
        x0 = xs[0]
        tgt = f"通向 {x0['to']}" if x0["kind"] == "branch" else "末端悬空"
        why = f"{net} 在 {_xy(x0['at'])} mil 有 {x0['len_mm']:.1f} mm 的分支残桩（{tgt}，阈值 {x0['limit_mm']:g} mm）"
        if len(xs) > 1:
            why += f"；共 {len(xs)} 处"
        tot = sum(x["len_mm"] for x in xs)
        issues.append({"kind": "si_stub", "severity": round(min(0.6, x0["weight"] * (0.1 + tot / 20.0)), 3),
                       "nets": [net], "class": classes[net]["class"], "critical": True, "why": why,
                       "region": _region([x["at"] for x in xs]), "stub_mm": round(tot, 2),
                       "stubs": [{**{k: v for k, v in x.items() if k != "weight"}, "at": _xy(x["at"])} for x in xs]})
    bb = defaultdict(list)
    for x in st["barrels"]:
        bb[x["net"]].append(x)
    for net, xs in sorted(bb.items()):
        x0 = xs[0]
        why = (f"{net} 的过孔 {_xy(x0['at'])} 只用到 {x0['layers'][0]}–{x0['layers'][-1]}，多出 {x0['stub_layers']} 层"
               f"孔壁是残桩" + (f"；共 {len(xs)} 个" if len(xs) > 1 else "") + "（通孔板常见，影响小）")
        issues.append({"kind": "si_via_stub", "severity": round(min(0.2, 0.05 * len(xs) * x0["weight"]), 3),
                       "nets": [net], "class": classes[net]["class"], "critical": True, "why": why,
                       "region": _region([x["at"] for x in xs]),
                       "vias": [{**{k: v for k, v in x.items() if k != "weight"}, "at": _xy(x["at"])} for x in xs]})
    for d in dps:
        probs, sev = [], 0.0
        if d["layer_mismatch_mm"] > max(cfg["si_diff_layer_mm"], 0.0):
            lb = "，".join(f"{l} {a}/{b}" for l, (a, b) in d["len_by_layer_mm"].items())
            probs.append(f"P/N 走在不同层 {d['layer_mismatch_mm']:.1f} mm（各层 P/N mm：{lb}）")
            sev += d["layer_mismatch_mm"] / 20.0
        if d["unpaired_vias"]:
            probs.append(f"{len(d['unpaired_vias'])} 个换层过孔旁边没有另一条腿的过孔")
            sev += 0.1 * len(d["unpaired_vias"])
        if d["uncoupled_mid_mm"] > 2.0 and not d["multidrop"]:
            probs.append(f"离开焊盘后仍有 {d['uncoupled_mid_mm']:.1f} mm 两条腿分开走（绕障碍拆开）")
            sev += d["uncoupled_mid_mm"] / 30.0
        if not probs:
            continue
        pts = [tuple(v[:2]) for v in d["unpaired_vias"]] + list(d["uncoupled_at"])
        dw = 0.3 if d["class"] == "slow_pair" else d["weight"]  # CAN / RS-485: slow edges, layer moves matter little
        issues.append({"kind": "si_diffpair", "severity": round(min(0.6, dw * (0.1 + sev)), 3),
                       "nets": [d["p"], d["n"]], "class": d["class"], "critical": True,
                       "why": f"差分对 {d['p']}/{d['n']}：" + "；".join(probs), "region": _region(pts),
                       **{k: d[k] for k in ("layer_mismatch_mm", "len_by_layer_mm", "unpaired_vias", "uncoupled_mid_mm")}})
    issues.sort(key=lambda i: -i["severity"])
    pre = {"si_reference": "SR", "si_return_path": "RP", "si_stub": "SB", "si_via_stub": "VS", "si_diffpair": "SD"}
    cnt = defaultdict(int)
    for i in issues:
        cnt[i["kind"]] += 1
        i["id"] = f"{pre[i['kind']]}{cnt[i['kind']]}"

    cn = [n for n in stats if crit(n)]
    res["metrics"] = {
        "planes": {l: pm.nets_on(l) for l in pm.layers},
        "si_noref_mm": round(sum(s["noref_mm"] for s in stats.values()), 1),
        "si_noref_crit_mm": round(sum(stats[n]["noref_mm"] for n in cn), 1),
        "si_split": sum(s["split"] for s in stats.values()),
        "si_split_crit": sum(stats[n]["split"] for n in cn),
        "si_split_mm": round(sum(s["split_mm"] for s in stats.values()), 2),
        "si_slot": sum(s["slot"] for s in stats.values()),
        "si_slot_crit": sum(stats[n]["slot"] for n in cn),
        "si_powerref_crit_mm": round(sum(stats[n]["powerref_mm"] for n in cn), 1),
        "si_return_checked": len(rets), "si_return_missing": sum(1 for r in rets if r["missing"]),
        "si_stubs": len(st["stubs"]), "si_stub_mm": round(sum(x["len_mm"] for x in st["stubs"]), 1),
        "si_via_stubs": len(st["barrels"]),
        "si_diff_layer_mm": round(sum(d["layer_mismatch_mm"] for d in dps), 1),
        "si_diff_unpaired_vias": sum(len(d["unpaired_vias"]) for d in dps),
        "si_diff_uncoupled_mid_mm": round(sum(d["uncoupled_mid_mm"] for d in dps if not d["multidrop"]), 1),
        "critical_nets": sorted(n for n in classes if crit(n)),
        "issues": len(issues),
    }
    res.update({"issues": issues, "nets": nets_out, "return_paths": rets, "stubs": st["stubs"],
                "via_stubs": st["barrels"], "diff_pairs": dps, "config": {k: cfg[k] for k in SI_DEFAULTS}})
    return res


# ---------------------------------------------------------------------------------------------- report
CLASS_ZH = {"diff": "差分对", "highspeed": "高速", "clock": "时钟", "user": "指定", "slow_pair": "慢速差分（CAN 等）",
            "normal": "普通"}


def report_md(res: dict, title: str = "信号完整性检查", top: int = 30) -> str:
    L = [f"# {title}", ""]
    for n in res.get("notes", []):
        L.append(f"- {n}")
    if not res.get("enabled"):
        return "\n".join(L) + "\n"
    m = res["metrics"]
    L += ["## 叠层与参考平面", "", "| 层 | 本层铺铜 | 参考层 | 说明 |", "|---|---|---|---|"]
    for l, r in res["layers"].items():
        kind = {"plane": f"隔 {r['dist']} 层", "coplanar": "只有本层铺铜（共面）", "none": "没有"}[r["kind"]]
        L.append(f"| {l} | {', '.join(r['pours']) or '—'} | {', '.join(r['refs']) or '—'} | {kind} |")
    L += ["", f"平面避让间距按 {res['plane_clear_mil']:g} mil 计。", "", "## 指标", "",
          f"- 关键网络 {len(m['critical_nets'])} 个：{', '.join(m['critical_nets']) or '—'}",
          f"- 无参考平面长度：全部 {m['si_noref_mm']} mm，关键网络 {m['si_noref_crit_mm']} mm",
          f"- 跨平面分割：全部 {m['si_split']} 处，关键网络 {m['si_split_crit']} 处",
          f"- 横跨平面缝隙（两边有铜、走线下方没有）：全部 {m['si_slot']} 处，关键网络 {m['si_slot_crit']} 处",
          f"- 关键网络参考电源平面（而不是 GND）的长度：{m['si_powerref_crit_mm']} mm",
          f"- 换参考平面的关键过孔：{m['si_return_checked']} 个，其中缺回流路径 {m['si_return_missing']} 个",
          f"- 关键网络分支残桩：{m['si_stubs']} 处，共 {m['si_stub_mm']} mm；过孔孔壁残桩 {m['si_via_stubs']} 个",
          f"- 差分对：P/N 不同层 {m['si_diff_layer_mm']} mm，不成对的换层过孔 {m['si_diff_unpaired_vias']} 个，"
          f"中段未耦合 {m['si_diff_uncoupled_mid_mm']} mm", ""]
    iss = res["issues"]
    L += [f"## 问题（{len(iss)}）", ""]
    if not iss:
        L.append("没有发现问题。")
    for i in iss[:top]:
        L.append(f"- **{i['id']}** {i['severity']:.2f} · {CLASS_ZH.get(i.get('class'), '')} · {i['why']}"
                 + (f" · 区域 {i['region']}" if i.get("region") else ""))
    if len(iss) > top:
        L.append(f"- …… 另有 {len(iss) - top} 条，见 JSON")
    crit = [(n, s) for n, s in res["nets"].items() if s["weight"] >= CRITICAL_MIN_WEIGHT]
    if crit:
        L += ["", "## 关键网络参考平面", "", "| 网络 | 类别 | 线长 mm | 无参考 mm | 跨分割 | 跨缝隙 | 参考平面（mm） |",
              "|---|---|---|---|---|---|---|"]
        for n, s in crit:
            refs = "，".join(f"{k} {v}" for k, v in s["ref_nets_mm"].items()) or "—"
            L.append(f"| {n} | {CLASS_ZH[s['class']]} | {s['length_mm']} | {s['noref_mm']} | {s['split']} | {s['slot']} "
                     f"| {refs} |")
    L += ["", "坐标单位 mil，原点在板中心，y 轴向上；长度单位 mm。"]
    return "\n".join(L) + "\n"


def si_metrics(board: Board, cfg: dict | None = None) -> dict | None:
    """Compact SI numbers for bench (None when the board is not routed)."""
    res = run_si(board, cfg)
    if not res.get("enabled"):
        return None
    m = res["metrics"]
    return {k: m[k] for k in ("si_noref_mm", "si_noref_crit_mm", "si_split", "si_split_crit", "si_split_mm",
                              "si_slot", "si_slot_crit", "si_powerref_crit_mm", "si_return_checked", "si_return_missing", "si_stubs",
                              "si_stub_mm", "si_via_stubs", "si_diff_layer_mm", "si_diff_unpaired_vias",
                              "si_diff_uncoupled_mid_mm")}
