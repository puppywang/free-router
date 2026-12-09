"""Circuit-aware checks: decoupling capacitors, crystals, differential pairs."""
from __future__ import annotations

import math
import re

from .escape import outward, side_of
from .model import Board, Comp, is_gnd
from .placement import find_legal_near, transformed


def _dist(a, b):
    return math.hypot(a.x - b.x, a.y - b.y)


def _serves_supply(c: Comp) -> bool:
    """Parts that can own decoupling caps: ICs, and small regulators / ICs with few pins (SOT-223 LDO, SOT-23 ...)."""
    return c.is_ic or (len(c.pads) >= 3 and not c.is_connector and c.ref.upper().startswith(("U", "IC", "VR")))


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
_CAP_RX = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([pnuµm]?)(\d*)\s*F?", re.I)
_CAP_MULT = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "": 1.0}


def cap_farads(value: str):
    """'100nF' -> 1e-7, '2.2uF' -> 2.2e-6, '4u7' -> 4.7e-6, '10uF/25V' -> 1e-5; None if unparseable."""
    m = _CAP_RX.match(value or "")
    if not m or (not m.group(2) and "F" not in value.upper()):
        return None
    v = float(m.group(1))
    if m.group(3):  # 4u7 notation
        v = float(f"{m.group(1)}.{m.group(3)}")
    return v * _CAP_MULT[m.group(2).lower() if m.group(2) != "µ" else "µ"]


def _sch_dist(board: Board, cap: Comp, ic_ref: str, net: str, *, page_aware: bool) -> float | None:
    """Same-page distance to the nearest supply pin (or IC origin if pins are unknown)."""
    sc, si = board.sch.get(cap.ref), board.sch.get(ic_ref)
    if not sc or not si:
        return None
    # Page-local coordinates are comparable only with a known common page.
    # Entirely legacy snapshots retain their existing single-page interpretation.
    if page_aware and (not sc.get("pageUuid") or sc["pageUuid"] != si.get("pageUuid")):
        return None
    nums = [p.num for p in board.comps[ic_ref].pads if p.net == net]
    pts = [si["pins"][n] for n in nums if n in si["pins"]] or [(si["x"], si["y"])]
    return min(math.hypot(sc["x"] - x, sc["y"] - y) for x, y in pts)


def decap_pairs(board: Board, owners: dict | None = None, ignore=()) -> list:
    """Assign every 2-pin cap between a power net and GND to its target power pin.

    Owner, in order of trust: `owners` override ({cap: "U3" | "U3.5"}), same-page schematic proximity,
    then the IC with the nearest same-net pin on the PCB. An explicit owner can also be a connector's
    actual same-net power pin. A snapshot without any page IDs retains legacy
    single-page behavior; an unknown page in a page-aware snapshot supplies no proximity evidence.
    Within an owner, pins get one cap each (nearest first) while pins remain. Returns [{cap, power_pad,
    gnd_pad, ic_pad, net, owner_source, shared_pin, farads}].
    """
    owners = owners or {}
    page_aware = any(part.get("pageUuid") for part in board.sch.values())
    gnds = gnd_nets(board)
    pwr = power_nets(board)
    nets = board.nets()
    groups: dict = {}  # (net, ic) -> [(cap, pw, gd, src, fixed_pin)]
    for c in board.comps.values():
        if not _is_cap(c) or c.ref in ignore:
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
        ic_pins = [p for p in nets.get(pw.net, []) if _serves_supply(board.comps[p.comp])]
        ics = sorted({p.comp for p in ic_pins})
        owner, src, pin = None, None, None
        o = owners.get(c.ref)
        if o:
            ref, _, num = str(o).partition(".")
            # An explicit engineering target may be a port bypass capacitor.
            # Honor that declaration only when its real pad shares this supply.
            cand = [p for p in nets.get(pw.net, []) if p.comp == ref and
                    p.comp != c.ref and (not num or p.num == num)]
            if cand:
                owner, src = ref, "config"
                pin = cand[0] if num else None
        if owner is None and not ic_pins:
            continue
        if owner is None and board.sch:
            ds = [(d, ic) for ic in ics
                  for d in [_sch_dist(board, c, ic, pw.net, page_aware=page_aware)] if d is not None]
            if ds:
                owner, src = min(ds)[1], "schematic"
        if owner is None:
            owner = min(ic_pins, key=lambda p: _dist(pw, p)).comp
            src = "pcb" if len(ics) > 1 else "only_ic"
        groups.setdefault((pw.net, owner), []).append((c, pw, gd, src, pin))
    out = []
    for (net, ic), caps in groups.items():
        pins = [p for p in nets[net] if p.comp == ic]
        pairs = sorted(((_dist(pw, ip), ci, ii) for ci, (c, pw, gd, src, fp) in enumerate(caps) if fp is None
                        for ii, ip in enumerate(pins)), key=lambda t: t[0])
        used_c, used_p, assign = set(), set(), {}
        for ci, (c, pw, gd, src, fp) in enumerate(caps):
            if fp is not None:
                assign[ci] = pins.index(fp)
                used_c.add(ci)
                used_p.add(assign[ci])
        for d, ci, ii in pairs:
            if ci in used_c or ii in used_p:
                continue
            assign[ci] = ii
            used_c.add(ci)
            used_p.add(ii)
        for ci, (c, pw, gd, src, fp) in enumerate(caps):
            if ci not in assign:  # more caps than pins: share the nearest pin
                assign[ci] = min(range(len(pins)), key=lambda i: _dist(pw, pins[i]))
            out.append({"cap": c.ref, "power_pad": pw, "gnd_pad": gd, "ic_pad": pins[assign[ci]], "net": net,
                        "owner_source": src, "shared_pin": len(caps) > len(pins), "farads": cap_farads(c.value)})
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


BULK_FARADS = 9.9e-6  # >= this is a bulk / reservoir cap: it only needs to be near, not at, the pin


def decap_analysis(board: Board, graph=None, max_dist: float = 120.0, owners: dict | None = None, ignore=(),
                   bulk_factor: float = 4.0) -> list:
    """Per cap: straight distance power-pad→IC pin, copper path (if routed), GND return stub."""
    res = []
    for pr in decap_pairs(board, owners, ignore):
        pw, gd, ip = pr["power_pad"], pr["gnd_pad"], pr["ic_pad"]
        bulk = pr["farads"] is not None and pr["farads"] >= BULK_FARADS
        r = {"cap": pr["cap"], "net": pr["net"], "ic_pin": ip.key, "dist": _dist(pw, ip), "shared_pin": pr["shared_pin"],
             "owner_source": pr["owner_source"], "value": board.comps[pr["cap"]].value, "bulk": bulk,
             "limit": max_dist * (bulk_factor if bulk else 1.0)}
        if graph is not None and board.routed:
            p = graph.pad_path(pw, ip)
            r["path"] = p[0] if p else None
            r["path_vias"] = p[1] if p else None
            gnd_planes = {f"plane:{n}:{l}" for n, ls in board.planes.items() if is_gnd(n) for l in ls}
            ic_gnd = {f"pad:{q.key}" for q in board.comps[ip.comp].pads if is_gnd(q.net)}
            g = graph.shortest(f"pad:{gd.key}", lambda n: n in gnd_planes or n in ic_gnd)
            r["gnd_stub"] = g[0] if g else None
        r["excess"] = max(0.0, r["dist"] - r["limit"])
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


_SLOW_PAIR_RX = re.compile(r"CAN|LIN|RS485|RS422|485", re.I)
_USB_SS_PAIR_RX = re.compile(r"USB[ _-]?3|(?:^|_)SS[RT]X", re.I)
_USB_PAIR_RX = re.compile(r"USB|^D[PM]$|^D[+-]$|_D[PM]$|(?:^|_)HSD\d*[+-]", re.I)
# Parts that put a USB pair at high speed (480 Mbit/s): ULPI PHYs, HS hubs and bridges, MCUs with an internal HS PHY.
# Without one of these on the pair (directly or through series parts) a USB pair is taken as full speed (12 Mbit/s,
# e.g. an MCU's built-in FS PHY such as STM32H7 / F4 / RP2040 / ESP32-S3), where skew and impedance hardly matter.
_USB_HS_PART_RX = re.compile(
    r"USB33[0-9]{2}|USB334\d|TUSB121\d|USB25\d\d|USB2514|FE1\.1|GL85\d|GL3523|VL822|VL160|CH33[45]|FT2?232H|FT4232H|FT60[01]|"
    r"CH347|CYUSB|CY7C68|LAN95\d\d|LAN78\d\d|AX88\d|RTL815\d|M?IMXRT|STM32F7[23]3|STM32U5[AFG]|STM32H7R|STM32N6|"
    r"CH32V30[57]|ESP32-?P4|LPC55S?[26]|ATSAM[ESV]7|SAM[ESV]7", re.I)


def pair_speed(board: Board, dp: dict) -> str:
    """'hs', 'fs' or 'slow'. Floorplan diff_pairs "speed" wins; CAN / LIN / RS-485 by name are slow; a USB pair is
    full speed unless a high-speed part (ULPI PHY, HS hub / bridge, MCU with an HS PHY) sits on it; others are hs."""
    s = str(dp.get("speed") or "").lower()
    if s in ("hs", "fs", "slow"):
        return s
    P, N = dp["p"], dp["n"]
    if _SLOW_PAIR_RX.search(P):
        return "slow"
    # SuperSpeed TX/RX cannot be classified as the full-speed MCU D+/D- interface.
    if _USB_SS_PAIR_RX.search(P) or _USB_SS_PAIR_RX.search(N):
        return "hs"
    if not (_USB_PAIR_RX.search(P) or _USB_PAIR_RX.search(N)):
        return "hs"
    nets = board.nets()
    reach = {P, N} | {o.net for n in (P, N) for _, _, o in series_parts(board, n)}
    for n in reach:
        for p in nets.get(n, []):
            c = board.comps[p.comp]
            if _USB_HS_PART_RX.search(f"{c.value} {c.fp}"):
                return "hs"
    return "fs"


def series_parts(board: Board, net: str) -> list:
    """2-pin parts in series on a net (one pad on net, the other on a non-GND, non-supply net)."""
    gnds, pwr = gnd_nets(board), power_nets(board)
    out = []
    for p in board.nets().get(net, []):
        c = board.comps[p.comp]
        if c.is_two_pin:
            other = [q for q in c.pads if q is not p][0]
            if other.net and other.net != net and other.net not in gnds and other.net not in pwr:
                out.append((c, p, other))
    return out


def diffpair_analysis(board: Board, default_skew_mm: float = 1.0, slow_skew_mm: float = 10.0) -> list:
    """Per pair: pin adjacency, and if routed: skew, coupling, via symmetry. Budget: the pair's own max_skew_mm,
    else slow_skew_mm for slow pairs (CAN / LIN / RS-485, USB full speed: see pair_speed), else default_skew_mm."""
    nets = board.nets()
    out = []
    for dp in detect_diff_pairs(board):
        P, N = dp["p"], dp["n"]
        speed = pair_speed(board, dp)
        slow = speed != "hs"  # CAN / RS-485 and USB full speed: skew and coupling hardly matter
        budget = dp.get("max_skew_mm", slow_skew_mm if slow else default_skew_mm)
        comps = {p.comp for n in (P, N) for p in nets.get(n, [])}
        r = {"p": P, "n": N, "pads_p": len(nets.get(P, [])), "pads_n": len(nets.get(N, [])),
             "max_skew_mm": budget, "slow_bus": slow, "speed": speed,
             "multidrop": len(nets.get(P, [])) > 2 or len(nets.get(N, [])) > 2,
             # every endpoint is fixed: nothing placement can do, only routing
             "placement_actionable": any(not board.comps[c].fixed for c in comps)}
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
                      "layers": sorted({s.layer for s in sp + sn}), "coupling": coupled / total if total else 0.0})
        out.append(r)
    return out
