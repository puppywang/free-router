"""Circuit-aware checks: decoupling capacitors, crystals, differential pairs."""
from __future__ import annotations

import math
import re

from .escape import outward, side_of
from .model import Board, Comp, is_gnd
from .placement import find_legal_near, transformed


def _dist(a, b):
    return math.hypot(a.x - b.x, a.y - b.y)


def _is_cap(c: Comp) -> bool:
    return c.is_two_pin and (c.ref.upper().startswith("C") or c.fp.upper().startswith("C0") or "CAP" in c.fp.upper())


def gnd_nets(board: Board) -> set:
    return {n for n in board.nets() if is_gnd(n)}


_POWER_RX = re.compile(r"^\+|^-\d|VCC|VDD|VCORE|VCAP|VBAT|VREF|VIN|VBUS|VSYS|VLDO|VSMPS|\d+V\d*|_CAP$", re.I)


def power_nets(board: Board) -> set:
    """Nets that carry supply: by name, or with >= 2 caps to GND (bulk/decoupling banks)."""
    gnds = gnd_nets(board)
    caps_to_gnd: dict = {}
    for c in board.comps.values():
        if _is_cap(c):
            a, b = c.pads
            for x, y in ((a, b), (b, a)):
                if y.net in gnds and x.net and x.net not in gnds:
                    caps_to_gnd[x.net] = caps_to_gnd.get(x.net, 0) + 1
    out = {n for n in board.nets() if n not in gnds and _POWER_RX.search(n)}
    out |= {n for n, k in caps_to_gnd.items() if k >= 2}
    return out


# --------------------------------------------------------------------------- decoupling
def decap_pairs(board: Board) -> list:
    """Assign every 2-pin cap between a power net and GND to an IC power pin (greedy nearest, one cap per pin
    while pins remain). Returns [{cap, power_pad, gnd_pad, ic_pad}]."""
    gnds = gnd_nets(board)
    pwr = power_nets(board)
    nets = board.nets()
    by_net: dict = {}
    for c in board.comps.values():
        if not _is_cap(c):
            continue
        a, b = c.pads
        if a.net in gnds and b.net and b.net not in gnds:
            pw, gd = b, a
        elif b.net in gnds and a.net and a.net not in gnds:
            pw, gd = a, b
        else:
            continue
        if pw.net not in pwr:
            continue
        by_net.setdefault(pw.net, []).append((c, pw, gd))
    out = []
    for net, caps in by_net.items():
        ic_pins = [p for p in nets.get(net, []) if board.comps[p.comp].is_ic]
        if not ic_pins:
            continue
        pairs = sorted(((_dist(pw, ip), ci, ii) for ci, (c, pw, gd) in enumerate(caps) for ii, ip in enumerate(ic_pins)),
                       key=lambda t: t[0])
        used_c, used_p, assign = set(), set(), {}
        for d, ci, ii in pairs:
            if ci in used_c or ii in used_p:
                continue
            assign[ci] = ii
            used_c.add(ci)
            used_p.add(ii)
        for ci, (c, pw, gd) in enumerate(caps):
            if ci not in assign:  # more caps than pins: share the nearest pin
                assign[ci] = min(range(len(ic_pins)), key=lambda i: _dist(pw, ic_pins[i]))
            out.append({"cap": c.ref, "power_pad": pw, "gnd_pad": gd, "ic_pad": ic_pins[assign[ci]], "net": net,
                        "shared_pin": len(caps) > len(ic_pins)})
    return out


def decap_target(board: Board, cap: Comp, ic_pad, gap: float = 25.0):
    """Ideal legal spot for a cap next to an IC pin: just outside the pin row, cap axis parallel to the IC edge,
    GND end toward the nearest IC GND pin. Returns (Comp or None, info)."""
    ic = board.comps[ic_pad.comp]
    side = side_of(ic, ic_pad)
    ox, oy = outward(side)
    # cap's local pad axis angle
    a, b = cap.pads
    ang = math.degrees(math.atan2(b.y - a.y, b.x - a.x)) - cap.rot
    want = 90.0 if side in ("W", "E") else 0.0
    rots = [(want - ang) % 360, (want - ang + 180) % 360]
    half = max(cap.bbox[2] - cap.bbox[0], cap.bbox[3] - cap.bbox[1]) / 2
    thick = min(cap.bbox[2] - cap.bbox[0], cap.bbox[3] - cap.bbox[1]) / 2
    pad_out = (ic_pad.w if side in ("W", "E") else ic_pad.h) / 2
    tx = ic_pad.x + ox * (pad_out + gap + thick)
    ty = ic_pad.y + oy * (pad_out + gap + thick)
    # prefer the rotation whose GND pad lands nearest an IC GND pin
    gnds = gnd_nets(board)
    ic_gnd = [p for p in ic.pads if p.net in gnds]

    def score(r):
        t = transformed(cap, tx, ty, r)
        g = [p for p in t.pads if p.net in gnds]
        return min((_dist(g[0], q) for q in ic_gnd), default=0.0) if g else 0.0

    rots.sort(key=score)
    best, d = find_legal_near(board, cap, tx, ty, rots, step=10.0, radius=max(120.0, 2 * half))
    return best, {"side": side, "target": (tx, ty), "offset": d}


def decap_analysis(board: Board, graph=None, max_dist: float = 120.0) -> list:
    """Per cap: straight distance power-pad→IC pin, copper path (if routed), GND return stub."""
    res = []
    for pr in decap_pairs(board):
        pw, gd, ip = pr["power_pad"], pr["gnd_pad"], pr["ic_pad"]
        r = {"cap": pr["cap"], "net": pr["net"], "ic_pin": ip.key, "dist": _dist(pw, ip), "shared_pin": pr["shared_pin"]}
        if graph is not None and board.routed:
            p = graph.pad_path(pw, ip)
            r["path"] = p[0] if p else None
            r["path_vias"] = p[1] if p else None
            gnd_planes = {f"plane:{n}:{l}" for n, ls in board.planes.items() if is_gnd(n) for l in ls}
            ic_gnd = {f"pad:{q.key}" for q in board.comps[ip.comp].pads if is_gnd(q.net)}
            g = graph.shortest(f"pad:{gd.key}", lambda n: n in gnd_planes or n in ic_gnd)
            r["gnd_stub"] = g[0] if g else None
        r["excess"] = max(0.0, r["dist"] - max_dist)
        res.append(r)
    return res


# --------------------------------------------------------------------------- crystals
def crystal_analysis(board: Board, max_dist: float = 250.0) -> list:
    gnds = gnd_nets(board)
    nets = board.nets()
    out = []
    for c in board.comps.values():
        up = c.fp.upper()
        if not (c.ref.upper().startswith("Y") or "CRYSTAL" in up or "XTAL" in up):
            continue
        for p in c.pads:
            if not p.net or p.net in gnds:
                continue
            ic = [q for q in nets.get(p.net, []) if q.comp != c.ref and board.comps[q.comp].is_ic]
            if not ic:
                continue
            q = min(ic, key=lambda q: _dist(p, q))
            loads = [x for x in nets.get(p.net, []) if x.comp != c.ref and _is_cap(board.comps[x.comp])]
            out.append({"xtal": c.ref, "net": p.net, "ic_pin": q.key, "dist": _dist(p, q),
                        "load_caps": [(x.comp, _dist(p, x)) for x in loads],
                        "excess": max(0.0, _dist(p, q) - max_dist)})
    return out


# --------------------------------------------------------------------------- differential pairs
_PAIR_PATTERNS = [
    (re.compile(r"^(.*)_H$"), "{}_L"), (re.compile(r"^(.*)H$"), "{}L"),
    (re.compile(r"^(.*)_P$"), "{}_N"), (re.compile(r"^(.*)\+$"), "{}-"),
    (re.compile(r"^(.*)DP(.*)$"), "{}DM{}"), (re.compile(r"^(.*)D\+(.*)$"), "{}D-{}"),
]


def detect_diff_pairs(board: Board) -> list:
    names = set(board.nets())
    found, seen = [], set()
    for spec in board.diff_pairs:
        if spec.get("p") in names and spec.get("n") in names:
            found.append(dict(spec))
            seen |= {spec["p"], spec["n"]}
    for n in sorted(names):
        if n in seen:
            continue
        for rx, fmt in _PAIR_PATTERNS:
            m = rx.match(n)
            if not m:
                continue
            other = fmt.format(*m.groups())
            if other in names and other not in seen and other != n:
                found.append({"p": n, "n": other})
                seen |= {n, other}
                break
    return found


def _sample(seg, step):
    n = max(1, int(seg.length // step))
    for k in range(n):
        t = (k + 0.5) / n
        yield seg.x1 + t * (seg.x2 - seg.x1), seg.y1 + t * (seg.y2 - seg.y1), seg.length / n


def _pt_seg(px, py, s):
    dx, dy = s.x2 - s.x1, s.y2 - s.y1
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - s.x1) * dx + (py - s.y1) * dy) / L2))
    return math.hypot(px - s.x1 - t * dx, py - s.y1 - t * dy)


def diffpair_analysis(board: Board, default_skew_mm: float = 1.0) -> list:
    nets = board.nets()
    out = []
    for dp in detect_diff_pairs(board):
        P, N = dp["p"], dp["n"]
        r = {"p": P, "n": N, "pads_p": len(nets.get(P, [])), "pads_n": len(nets.get(N, [])),
             "max_skew_mm": dp.get("max_skew_mm", default_skew_mm)}
        # pins of the pair on the same part should be adjacent
        split, conn_gap = [], []
        for c in board.comps.values():
            pp = [p for p in c.pads if p.net == P]
            nn = [p for p in c.pads if p.net == N]
            if pp and nn:
                d = min(_dist(a, b) for a in pp for b in nn)
                if d > 4 * max(board.rules.pitch_of(P), 20):
                    # a connector's pinout is given, not a layout choice
                    (conn_gap if c.is_connector else split).append((c.ref, d))
        r["split_pins"] = split
        r["connector_pin_gap"] = conn_gap
        if board.routed:
            sp = [s for s in board.segs if s.net == P]
            sn = [s for s in board.segs if s.net == N]
            lp, ln = sum(s.length for s in sp), sum(s.length for s in sn)
            vp = sum(1 for v in board.vias if v.net == P)
            vn = sum(1 for v in board.vias if v.net == N)
            gap = 2 * (board.rules.width_of(P) + board.rules.clearance_of(P)) + 4
            coupled = total = 0.0
            for s in sp:
                others = [t for t in sn if t.layer == s.layer]
                for x, y, w in _sample(s, 10.0):
                    total += w
                    if others and min(_pt_seg(x, y, t) for t in others) <= gap:
                        coupled += w
            r.update({"len_p": lp, "len_n": ln, "skew": abs(lp - ln), "vias_p": vp, "vias_n": vn,
                      "layers": sorted({s.layer for s in sp + sn}), "coupling": coupled / total if total else 0.0,
                      "multidrop": r["pads_p"] > 2 or r["pads_n"] > 2})
        out.append(r)
    return out
