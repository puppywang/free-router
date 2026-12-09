"""Automatic net rules (`free-router rules gen`): power widths from estimated current, diff-pair width / gap
from target impedance, clearances from voltage.

Units: mil unless a name says otherwise (`_mm`, `_a`, `_v`, `_ohm`).

Power widths
    Rails are the supply nets of semantic.power_nets plus nets joined to them by a pass element (power diode,
    ferrite bead, inductor, fuse, <= 1 ohm resistor, a transistor between two rails). Each rail's current is the
    sum of what is on it (per-part estimates, see _IC_LOADS; resistor loads V/R; connectors that leave the board
    an allowance) plus what it feeds through pass elements and regulators (switching regulators by power, eff.
    0.85), capped by the rated current of the regulator that makes it. Width: IPC-2221 (I = k dT^0.44 A^0.725,
    k = 0.048 outer / 0.024 inner, A in mil^2), clamped to [default width, max_width] and to what the pads on the
    net allow (a trace must leave its narrowest pin without breaking clearance to the neighbour pins).
    Plane nets (floorplan "pours") only need fanout stubs: width for the largest current through one pad.

Diff pairs
    Edge-coupled microstrip on the outer layer over the adjacent plane. Single-line Z0 and effective permittivity:
    Hammerstad & Jensen (1980) with Wheeler's thickness correction; coupling: Zdiff = 2 Z0 (1 - 0.48 e^(-0.96 s/h))
    (IPC-2141A, National AN-905), then calibrated to the JLC impedance calculator (coated microstrip: solder mask,
    1.6 mil plated copper, trapezoid): Z0 = a HJ(w + dw), coupling A e^(-B s/h) ((w + dw)/h)^C, parameters in
    data/fab_jlc.json. Against 26 calculator widths (4 stackups, 50 ohm single, 90 / 100 ohm pairs, gap 5-10 mil):
    rms 2.1 %, worst 5.2 % (7 % on a stackup left out of the fit); the uncalibrated formulas were 18 % rms, 34 %
    worst, always too wide. Good enough to pick a width; a controlled-impedance order still goes by the calculator.

Clearance
    max(default clearance, IPC-2221 table 6-1 B2 (external, uncoated) for the net's voltage parsed from its name).
"""
from __future__ import annotations

import math
import re

from . import fab
from .model import Board, Comp, is_gnd
from .semantic import _is_cap, detect_diff_pairs, gnd_nets, pair_speed, power_nets, series_parts

MIL_MM = 0.0254
OZ_MIL = 1.378  # 1 oz/ft^2 copper = 35 um
RHO_CU = 1.72e-8  # ohm m (20 C)

# fab capability (data/fab_jlc.json, multilayer 1 oz) and preference for the default signal rule
JLC_MIN_WIDTH, JLC_MIN_CLEAR = fab.min_width(4), fab.min_space(4)
PREF_WIDTH, PREF_CLEAR = 5.0, 6.0

DEFAULTS = {
    "temp_rise_c": 10.0,     # IPC-2221 temperature rise
    "max_width_mil": 40.0,   # never ask for wider traces than this (use a pour instead)
    "offboard_a": 0.5,       # current assumed for a supply pin that leaves the board through a connector
    "switcher_eff": 0.85,
    "secondary_share": 0.2,  # share of an IC's estimate on its other (non-main) supply rails
    "unknown_ic_a": 0.05,
    "drop_pct": 3.0,         # IR-drop budget on a rail (percent of its voltage), along the farthest pad
    "currents": {},          # net -> amps, overrides the estimate
    "uncontrolled": [],      # pair types routed without impedance control, e.g. ["usb"] for USB full speed
}

# ------------------------------------------------------------------------------------------------- stackups
JLC_4L = fab.stackup("JLC04161H-7628")
JLC_2L = fab.stackup("FR4-2L-1.6")


def stackup_of(board: Board, spec: dict) -> dict:
    """floorplan "stackup" over the fab default for the board's layer count. The floorplan may give a JLC stackup
    by name ("JLC04161H-3313", or {"name": ..., overrides}) or its own numbers (dielectric_mm, er, outer_oz ...)."""
    n = len(board.layers)
    user = spec.get("stackup") or {}
    if isinstance(user, str):
        user = {"name": user}
    named = user.get("name") in fab.data()["stackups"]
    dflt = fab.default_stackup(n)
    base = fab.stackup(user["name"]) if named else fab.stackup(dflt) if dflt else dict(JLC_4L)
    out = {**base, **{k: v for k, v in user.items() if v is not None and k != "name"}}
    if user and not named and user.get("name"):
        out["name"] = user["name"]
    own = {k for k in user if k != "name"}
    out["source"] = ("floorplan" if own else f"floorplan（{base['name']}）") if user else \
        (f"默认（{base['source']}）" if dflt else "默认（4 层，未核实）")
    if not dflt and not named and not user.get("dielectric_mm"):
        out["warning"] = f"{n} 层板没有默认叠层，阻抗按 JLC 4 层的 L1-L2 介质估算；请在 floorplan 写 stackup"
    out["layers"] = n
    return out


# ------------------------------------------------------------------------------------------------- formulas
def ipc2221_width(amps: float, dt_c: float = 10.0, oz: float = 1.0, internal: bool = False) -> float:
    """Trace width (mil) for a current, IPC-2221: I = k dT^0.44 A^0.725 (A in mil^2)."""
    if amps <= 0:
        return 0.0
    k = 0.024 if internal else 0.048
    area = (amps / (k * dt_c ** 0.44)) ** (1 / 0.725)
    return area / (oz * OZ_MIL)


def ipc2221_current(width: float, dt_c: float = 10.0, oz: float = 1.0, internal: bool = False) -> float:
    k = 0.024 if internal else 0.048
    return k * dt_c ** 0.44 * (width * oz * OZ_MIL) ** 0.725


# IPC-2221 table 6-1, B2: external conductors, uncoated, sea level -> (max volts, mm)
_B2 = [(15, 0.1), (30, 0.1), (50, 0.6), (100, 0.6), (150, 0.6), (170, 1.25), (250, 1.25), (300, 1.25), (500, 2.5)]


def ipc2221_clearance(volts: float | None) -> float | None:
    """Minimum conductor spacing (mil) for a voltage, IPC-2221 B2; > 500 V: 0.005 mm/V."""
    if volts is None:
        return None
    v = abs(volts)
    for vmax, mm in _B2:
        if v <= vmax:
            return mm / MIL_MM
    return (2.5 + 0.005 * (v - 500)) / MIL_MM


def _z01(u: float) -> float:
    f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
    return 376.73 / (2 * math.pi) * math.log(f / u + math.sqrt(1 + (2 / u) ** 2))


def _eeff0(u: float, er: float) -> float:
    a = 1 + math.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    return (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)


def microstrip_z0(w: float, h: float, t: float, er: float):
    """Single microstrip (any consistent length unit): (Z0 ohm, effective permittivity). Hammerstad & Jensen with
    Wheeler's thickness correction."""
    u, tn = w / h, t / h
    du1 = 0.0
    if tn > 0:
        x = math.sqrt(6.517 * u)
        coth = math.cosh(x) / math.sinh(x)
        du1 = tn / math.pi * math.log(1 + 4 * math.e / (tn * coth ** 2))
    dur = 0.5 * (1 + 1 / math.cosh(math.sqrt(max(er - 1, 0.0)))) * du1
    u1, ur = u + du1, u + dur
    ee = _eeff0(ur, er) * (_z01(u1) / _z01(ur)) ** 2
    return _z01(ur) / math.sqrt(_eeff0(ur, er)), ee


def diff_microstrip_z(w: float, s: float, h: float, t: float, er: float) -> float:
    """Edge-coupled microstrip differential impedance, IPC-2141A approximation (no solder mask)."""
    z0, _ = microstrip_z0(w, h, t, er)
    return 2 * z0 * (1 - 0.48 * math.exp(-0.96 * s / h))


def coated_z0(w: float, h: float, t: float, er: float) -> float:
    """Single microstrip under solder mask, calibrated to the JLC calculator (w = drawn width, mil)."""
    m = fab.impedance_model()
    return m["a"] * microstrip_z0(max(w + m["dw"], 0.1), h, t, er)[0]


def coated_zdiff(w: float, s: float, h: float, t: float, er: float) -> float:
    """Edge-coupled microstrip pair under solder mask, calibrated to the JLC calculator."""
    m = fab.impedance_model()
    lo, hi = m["wh_range"]  # w/h the fit covered: outside it (2-layer boards) the power term would run away
    wh = min(max((w + m["dw"]) / h, lo), hi)
    return 2 * coated_z0(w, h, t, er) * (1 - m["A"] * math.exp(-m["B"] * s / h) * wh ** m["C"])


def outer_copper_mil(oz: float) -> float:
    """Finished outer copper the calculator assumes: 1.6 mil for 1 oz (foil plus plating)."""
    return fab.calculator()["outer_copper_mil"] * oz


def solve_width(target_zd: float, s: float, h: float, t: float, er: float, lo=1.0, hi=200.0, coated: bool = False):
    """Width giving target_zd at gap s (bisection; Zdiff falls as w grows). None if out of [lo, hi].
    coated: the JLC-calibrated model (solder mask), else the plain IPC-2141A formula."""
    z = coated_zdiff if coated else diff_microstrip_z
    f = lambda w: z(w, s, h, t, er) - target_zd  # noqa: E731
    if f(lo) < 0 or f(hi) > 0:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if f(mid) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ------------------------------------------------------------------------------------------------- parsing
_VOLT_RX = re.compile(r"(?<![A-Z])(\d+(?:\.\d+)?)V(\d+)?(?![A-Z])", re.I)


def net_volts(net: str) -> float | None:
    """'+3V3' -> 3.3, '+12V_RAW' -> 12, '1V8' -> 1.8, '+3.3V' -> 3.3, 'VBUS' / 'USB5V' -> 5; None if unknown."""
    n = net.upper()
    for m in _VOLT_RX.finditer(n.replace("_", " ").replace("-", " ").replace("+", " ")):
        v = m.group(1) + ("." + m.group(2) if m.group(2) else "")
        return float(v)
    m = re.search(r"(\d+)V", n)
    if m:
        return float(m.group(1))
    if "VBUS" in n:
        return 5.0
    return None


_R_RX = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([RKM]|OHM|Ω)?(\d*)", re.I)


def res_ohms(value: str) -> float | None:
    """'15k' -> 15000, '330R' -> 330, '4k7' -> 4700, '0R' -> 0; None if unparseable or not fitted (DNP / NC)."""
    v = (value or "").strip()
    if not v or re.search(r"DNP|DNF|\bNC\b|N/?C$", v, re.I):
        return None
    m = _R_RX.match(v)
    if not m:
        return None
    num = m.group(1) + ("." + m.group(3) if m.group(3) else "")
    mult = {"K": 1e3, "M": 1e6}.get((m.group(2) or "").upper(), 1.0)
    return float(num) * mult


def amps_from_text(value: str) -> float | None:
    """'500mA' -> 0.5, '2A' -> 2; None."""
    m = re.search(r"(\d+(?:\.\d+)?)\s*(m?)A\b", value or "", re.I)
    if not m:
        return None
    return float(m.group(1)) * (1e-3 if m.group(2) else 1.0)


# ------------------------------------------------------------------------------------------------- part roles
# (regex on the value, rated output A, kind) -- kind: linear | switching
_REGULATORS = [
    (r"AMS1117|LM1117|NCP1117|AZ1117|SPX1117|TLV1117|LD1117|CJ1117|HT1117", 1.0, "linear"),
    (r"78L\d\d", 0.1, "linear"), (r"78M\d\d", 0.5, "linear"), (r"(?:L|LM|MC|KA|UA)78\d\d", 1.0, "linear"),
    (r"LM317", 1.5, "linear"), (r"AP2112", 0.6, "linear"), (r"XC6206", 0.2, "linear"), (r"XC6220", 1.0, "linear"),
    (r"ME6211", 0.5, "linear"), (r"RT9013", 0.5, "linear"), (r"RT9193", 0.3, "linear"), (r"HT7[35]\d\d", 0.25, "linear"),
    (r"MIC5219|SPX3819", 0.5, "linear"), (r"LP2985", 0.15, "linear"), (r"AP7333|TLV7[0-9]", 0.3, "linear"),
    (r"LP5907", 0.25, "linear"),
    (r"K78\w*-(\d{3,4})", None, "switching"), (r"R-78\w*-(\d(?:\.\d)?)", None, "switching"),
    (r"LM2596|LM2576|MP1584|MP2307|MP2315|TPS5430|TPS54331|TPS563200|SY8113|XL1509", 3.0, "switching"),
    (r"XL4015", 5.0, "switching"), (r"MP1470|SY8089|TPS562200|TLV62569|MT3608", 2.0, "switching"),
    (r"RT8059|TPS6200\d", 1.0, "switching"),
]

# (regex on the value, amps, what) -- the most a part draws in normal use, rounded up
_IC_LOADS = [
    (r"USBLC|PESD|TPD\d|ESD|SRV05|PRTR|SMF\d|SMBJ|SMAJ|P6KE|TVS", 0.0, "ESD / TVS"),
    (r"STM32H7", 0.4, "STM32H7 MCU"), (r"STM32F7", 0.25, "STM32F7 MCU"), (r"STM32[FG]4", 0.15, "STM32F4/G4 MCU"),
    (r"STM32|GD32|AT32|CH32", 0.1, "MCU"), (r"ESP32", 0.5, "ESP32 (Wi-Fi TX peak)"),
    (r"ESP8266|ESP-", 0.4, "ESP8266 (Wi-Fi TX peak)"), (r"RP2040", 0.05, "RP2040"), (r"NRF5", 0.02, "nRF5x"),
    (r"ATMEGA|ATTINY", 0.03, "AVR"),
    (r"TCAN|SN65HVD2|MCP25\d\d|MCP2551|TJA1|ISO1050", 0.075, "CAN transceiver (dominant)"),
    (r"MAX4[89]|SP34|MAX3485|SN65HVD[7-8]|THVD|ISL8", 0.08, "RS-485 transceiver (driving)"),
    (r"LAN87|KSZ8|RTL82|DP838|W5500", 0.15, "Ethernet PHY"),
    (r"CH34|CP210|FT232|FT230", 0.03, "USB-UART"), (r"W25Q|GD25|MX25|IS25", 0.025, "SPI flash"),
    (r"IS42|W98|MT48|APS", 0.15, "SDRAM / PSRAM"), (r"24C|24LC|AT24", 0.005, "EEPROM"),
    (r"DG4\d\d|ADG\d|TS5A|SN74LVC1G66|CD4066", 0.005, "analog switch"),
    (r"LM358|LM324|OPA|TLV\d|MCP60|AD86|LMV", 0.005, "op-amp"),
    (r"DRV8|TB6612|L298|A4988|TMC2", 1.0, "motor driver (check!)"),
    (r"PAM8|MAX98|TPA2", 0.5, "audio amplifier"), (r"WS2812|SK6812", 0.06, "RGB LED"),
    (r"BME|BMP|MPU|ICM|LIS|BMI|LSM|SHT|AHT", 0.01, "sensor"),
    (r"74HC|74LVC|74AHC|SN74", 0.01, "logic"),
]

_DEBUG_RX = re.compile(r"SWD|JTAG|ISP|DEBUG|PROG|UART|SWIM|ICSP", re.I)
_POWER_DIODE_RX = re.compile(r"^(SS|SK|SB|MBR|STPS|B[0-9]|1N58|1N54|1N40|PMEG|BAT|RB|CUS|SL|US1|M7|ES)", re.I)
_TVS_RX = re.compile(r"SMF|SMBJ|SMAJ|SMCJ|P6KE|P4SMA|TVS|PESD|ESD|ZENER|BZT|BZX|MMSZ", re.I)


def _match(table, value):
    for rx, a, what in table:
        m = re.search(rx, value or "", re.I)
        if m:
            return m, a, what
    return None


def regulator_info(c: Comp):
    """(rated A or None, kind) if the part looks like a voltage regulator, else None."""
    if c.ref[:1].upper() not in "UV" and not c.ref.upper().startswith(("IC", "PS", "DC")):
        return None
    hit = _match(_REGULATORS, c.value)
    if not hit:
        return None
    m, rated, kind = hit
    if rated is None and m.groups():
        g = m.group(1)
        rated = float(g) / 1000 if len(g) >= 3 and "." not in g else float(g)
    return rated, kind


def _kind(c: Comp) -> str:
    r = c.ref.upper()
    up = (c.value + " " + c.fp).upper()
    if c.is_connector:
        return "connector"
    if _is_cap(c):
        return "cap"
    if r.startswith("FB") or (r.startswith("L") and c.is_two_pin and ("@" in c.value or "FERRITE" in up or "BEAD" in up)):
        return "ferrite"
    if r.startswith("L") and c.is_two_pin:
        return "inductor"
    if r.startswith("F") and c.is_two_pin:
        return "fuse"
    if r.startswith("D") or r.startswith("LED"):
        if "LED" in up:
            return "led"
        if c.is_two_pin and _TVS_RX.search(c.value or ""):
            return "tvs"
        if c.is_two_pin:
            return "diode"
        return "diode_multi"
    if r.startswith("R") and c.is_two_pin:
        return "resistor"
    if r.startswith("Q"):
        return "transistor"
    if regulator_info(c):
        return "regulator"
    if r.startswith(("Y", "X")) or "CRYSTAL" in up or "XTAL" in up:
        return "crystal"
    if r.startswith(("SW", "S", "K", "BT", "TP", "MH", "H")):
        return "other"
    return "ic"


def _is_pass(c: Comp, kind: str) -> bool:
    if kind in ("ferrite", "inductor", "fuse"):
        return True
    if kind == "diode":
        return bool(_POWER_DIODE_RX.search(c.value or "")) or any(k in c.fp.upper() for k in ("SMA", "SMB", "SMC", "DO-2"))
    if kind == "resistor":
        r = res_ohms(c.value)
        return r is not None and r <= 1.0
    return False


# ------------------------------------------------------------------------------------------------- rails
class PowerTree:
    """Rails, what is on them, and estimated currents."""

    def __init__(self, board: Board, opts: dict | None = None):
        self.b = board
        self.o = {**DEFAULTS, **(opts or {})}
        self.nets = board.nets()
        self.gnds = gnd_nets(board)
        self.kinds = {r: _kind(c) for r, c in board.comps.items()}
        self.rails = self._find_rails()
        self.volts = {n: net_volts(n) for n in self.rails}
        self.edges = []   # (src, dst, ref, kind: pass|linear|switching, directed)
        self.sources = {n: [] for n in self.rails}   # net -> [(ref, what, rated A or None)]
        self.loads = {n: [] for n in self.rails}     # net -> [(ref, amps, what, propagate)]
        self.notes = {n: [] for n in self.rails}
        self.decoupling_only = set()
        self._build()
        self._cur: dict = {}
        self._onboard_memo: dict = {}

    # ---- rails -------------------------------------------------------------------------------------
    def _find_rails(self) -> set:
        rails = set(power_nets(self.b)) - self.gnds
        changed = True
        while changed:
            changed = False
            for ref, c in self.b.comps.items():
                k = self.kinds[ref]
                ns = {p.net for p in c.pads if p.net and p.net not in self.gnds}
                if len(ns) == 2 and _is_pass(c, k) and ns & rails and not ns <= rails:
                    rails |= ns
                    changed = True
        return rails

    def _pads_of(self, ref, net):
        return [p for p in self.b.comps[ref].pads if p.net == net]

    def _build(self):
        b = self.b
        undirected = []
        # pass elements first: diodes point anode -> cathode (pad "K" / "C" / "1" is the cathode, the EasyEDA /
        # LCSC convention), the rest is oriented later, away from the sources
        for ref, c in b.comps.items():
            k = self.kinds[ref]
            on = sorted({p.net for p in c.pads if p.net in self.rails})
            if len(on) != 2 or not (_is_pass(c, k) or k == "transistor"):
                continue
            a, z = on
            if k == "diode":
                nums = {p.num.upper(): p.net for p in c.pads}
                cath = nums.get("K") or nums.get("C") or nums.get("1")
                if cath in on:
                    anode = a if cath == z else z
                    va, vk = self.volts.get(anode), self.volts.get(cath)
                    if va is not None and vk is not None and va + 0.5 < vk:
                        anode, cath = cath, anode
                    self.edges.append((anode, cath, ref, "pass", True))
                    continue
            undirected.append((a, z, ref))
        # a rail without a voltage in its name takes it from the rail across a pass element (IGN_12 -> +12V_RAW)
        links = [(s, d) for s, d, *_ in self.edges] + [(a, z) for a, z, _ in undirected]
        for _ in range(len(links)):
            done = True
            for a, z in links:
                for x, y in ((a, z), (z, a)):
                    if self.volts.get(x) is None and self.volts.get(y) is not None:
                        self.volts[x] = self.volts[y]
                        done = False
            if done:
                break
        for ref, c in b.comps.items():
            k = self.kinds[ref]
            on = sorted({p.net for p in c.pads if p.net in self.rails})
            if k == "regulator":
                rated, rk = regulator_info(c)
                vs = [(self.volts.get(n), n) for n in on]
                known = [t for t in vs if t[0] is not None]
                if len(on) >= 2 and len(known) == len(on):
                    known.sort()
                    out, inp = known[0][1], known[-1][1]
                    if "boost" in c.value.lower() or re.search(r"MT3608", c.value, re.I):
                        out, inp = inp, out
                    self.edges.append((inp, out, ref, rk, True))
                    self.sources[out].append((ref, f"{c.value} {('开关' if rk == 'switching' else '线性')}稳压输出"
                                                   + (f"，额定 {rated:g} A" if rated else ""), rated))
                elif len(on) >= 2:
                    for n in on:
                        self.notes[n].append(f"{ref} {c.value} 是稳压器，但分不清输入 / 输出（网络名里没有电压）")
        # input connectors and switch nodes are sources
        for n in self.rails:
            conns = sorted({p.comp for p in self.nets.get(n, []) if self.kinds[p.comp] == "connector"})
            regulated = any(s[2] is not None or "稳压" in s[1] for s in self.sources[n])
            others = [p for p in self.nets.get(n, []) if self.kinds[p.comp] not in ("cap", "tvs")]
            ind = [p for p in others if self.kinds[p.comp] == "inductor"]
            ics = [p for p in others if self.kinds[p.comp] == "ic"]
            if len(ind) == 1 and len(ics) == 1 and len(others) == 2:
                self.sources[n].append((ics[0].comp, f"{b.comps[ics[0].comp].value} 开关节点", None))
                regulated = True
            if conns and not regulated:
                self.sources[n].append((conns[0], "连接器输入", None))
                for extra in conns[1:]:
                    self.loads[n].append((extra, self.o["offboard_a"],
                                          f"连接器直通到板外（{conns[0]} → {extra}），电流未知，按 {self.o['offboard_a']:g} A",
                                          False))
            elif conns:
                for cc in conns:
                    if _DEBUG_RX.search(b.comps[cc].value or "") or _DEBUG_RX.search(cc):
                        self.loads[n].append((cc, 0.05, f"调试 / 下载接口 {b.comps[cc].value}，按 50 mA", True))
                    else:
                        self.loads[n].append((cc, self.o["offboard_a"],
                                              f"从连接器 {cc} 供到板外，电流未知，按 {self.o['offboard_a']:g} A", True))
        # orient undirected pass elements away from the sources (BFS distance)
        dist = {n: 0 for n in self.rails if self.sources[n]}
        frontier = list(dist)
        adj: dict = {}
        for s, d, ref, k, _ in self.edges:
            adj.setdefault(s, []).append(d)
        for a, z, ref in undirected:
            adj.setdefault(a, []).append(z)
            adj.setdefault(z, []).append(a)
        while frontier:
            nxt = []
            for n in frontier:
                for m in adj.get(n, []):
                    if m not in dist:
                        dist[m] = dist[n] + 1
                        nxt.append(m)
            frontier = nxt
        for a, z, ref in undirected:
            da, dz = dist.get(a, 99), dist.get(z, 99)
            if da == dz:
                for n in (a, z):
                    self.notes[n].append(f"{ref} 两侧都像电源，方向不明，两边都算对方的负载")
                self.edges.append((a, z, ref, "pass", False))
                self.edges.append((z, a, ref, "pass", False))
            else:
                s, d = (a, z) if da < dz else (z, a)
                self.edges.append((s, d, ref, "pass", True))
        # loads
        self._ic_loads()
        fed = {d for _, d, *_ in self.edges}
        for n in self.rails:
            active = {p.comp for p in self.nets.get(n, []) if self.kinds[p.comp] not in ("cap", "tvs")}
            if not self.sources[n] and n not in fed and len(active) == 1 and self.kinds[next(iter(active))] == "ic":
                ref = next(iter(active))
                self.loads[n] = []
                self.notes[n].append(f"只接 {ref} 和电容：是 {b.comps[ref].value} 内部稳压 / 基准的去耦脚，几乎没有电流")
                self.decoupling_only.add(n)
        for ref, c in b.comps.items():
            k = self.kinds[ref]
            if k == "resistor" and not _is_pass(c, k):
                for p in c.pads:
                    other = [q for q in c.pads if q is not p][0]
                    if p.net in self.rails and other.net not in self.rails:
                        r, v = res_ohms(c.value), self.volts.get(p.net)
                        if r and v:
                            self.loads[p.net].append((ref, v / r, f"{c.value} 电阻，按 {v:g} V / R", True))

    def _ic_loads(self):
        b, sh = self.b, self.o["secondary_share"]
        for ref, c in b.comps.items():
            k = self.kinds[ref]
            if k not in ("ic", "transistor", "diode_multi") or k == "regulator":
                continue
            on: dict = {}
            for p in c.pads:  # rails it makes (a switch node of its own regulator) are not its load
                if p.net in self.rails and not any(s[0] == ref for s in self.sources[p.net]):
                    on[p.net] = on.get(p.net, 0) + 1
            if not on:
                continue
            hit = _match(_IC_LOADS, c.value)
            if hit:
                amps, what = hit[1], hit[2]
            elif k == "ic" and len(c.pads) >= 5:
                amps, what = self.o["unknown_ic_a"], f"未知 IC，按 {self.o['unknown_ic_a'] * 1000:g} mA"
            else:
                amps, what = 0.005, "小信号器件"
            # main rail: the most pins, ties to the higher voltage
            main = max(on, key=lambda n: (on[n], self.volts.get(n) or 0))
            for n in on:
                a = amps if n == main else max(0.005, amps * sh) if amps > 0 else 0.0
                tag = what if n == main else f"{what}，副电源按 {sh:.0%}"
                self.loads[n].append((ref, a, f"{c.value}: {tag}", True))

    # ---- currents ---------------------------------------------------------------------------------
    def rated(self, net):
        r = [s[2] for s in self.sources[net] if s[2]]
        return max(r) if r else None

    def _onboard(self, net, stack=()):
        """Current the rail's source has to deliver for on-board loads (pass-through allowances excluded)."""
        if net in self._onboard_memo:
            return self._onboard_memo[net]
        if net in stack:
            return 0.0
        ov = self.o["currents"].get(net)
        if ov is not None:
            return float(ov)
        tot = sum(a for _, a, _, prop in self.loads[net] if prop)
        for s, d, ref, k, _ in self.edges:
            if s != net:
                continue
            i = self._onboard(d, stack + (net,))
            cap = self.rated(d)
            if cap is not None:
                i = min(i, cap)
            if k == "switching":
                vs, vd = self.volts.get(s), self.volts.get(d)
                if vs and vd:
                    i = i * vd / (self.o["switcher_eff"] * vs)
            tot += i
        self._onboard_memo[net] = tot
        return tot

    def current(self, net) -> float:
        if net in self._cur:
            return self._cur[net]
        ov = self.o["currents"].get(net)
        if ov is not None:
            self._cur[net] = float(ov)
            return self._cur[net]
        i = self._onboard(net)
        cap = self.rated(net)
        if cap is not None:
            i = min(i, cap)
        i += sum(a for _, a, _, prop in self.loads[net] if not prop)
        self._cur[net] = i
        return i

    def explain(self, net) -> list:
        """Human-readable reasons, largest first."""
        if self.o["currents"].get(net) is not None:
            return [f"floorplan rules_gen.currents 指定 {float(self.o['currents'][net]):g} A"]
        out = []
        for ref, what, rated in self.sources[net]:
            out.append(f"来源 {ref}：{what}")
        parts = []
        for s, d, ref, k, _ in self.edges:
            if s == net:
                i = self._onboard(d)
                cap = self.rated(d)
                if cap is not None:
                    i = min(i, cap)
                desc = {"pass": "经", "linear": "经线性稳压", "switching": "经开关稳压"}[k]
                if k == "switching" and self.volts.get(s) and self.volts.get(d):
                    i2 = i * self.volts[d] / (self.o["switcher_eff"] * self.volts[s])
                    parts.append((i2, f"{desc} {ref} 供 {d}（{i * 1000:.0f} mA × {self.volts[d]:g}/{self.volts[s]:g} V"
                                      f" / {self.o['switcher_eff']:g}）"))
                else:
                    parts.append((i, f"{desc} {ref} 供 {d}"))
        for ref, a, what, prop in self.loads[net]:
            if a > 0:
                parts.append((a, f"{ref} {what}"))
        parts.sort(key=lambda t: -t[0])
        small = [p for p in parts if p[0] < 0.005]
        for a, what in parts:
            if a >= 0.005:
                out.append(f"{a * 1000:.0f} mA {what}")
        if small:
            out.append(f"另有 {len(small)} 个小负载共 {sum(p[0] for p in small) * 1000:.1f} mA")
        cap = self.rated(net)
        if cap is not None and self._onboard(net) > cap:
            out.append(f"负载估计 {self._onboard(net):.2f} A 超过来源额定 {cap:g} A，按额定计")
        return out + self.notes[net]

    def pad_current(self, net) -> tuple:
        """Largest current through one pad of a net (plane nets: fanout stubs). -> (amps, pad key, why)."""
        best = (0.0, None, "")
        for ref in sorted({p.comp for p in self.nets.get(net, [])}):
            # a through-hole pad joins the plane through its barrel: no stub
            pads = [p for p in self._pads_of(ref, net) if not p.through]
            if not pads:
                continue
            c = self.b.comps[ref]
            k = self.kinds[ref]
            a, why = 0.0, ""
            if net in self.gnds:
                # return current: the supplies a part brings in or makes
                rails = {p.net for p in c.pads if p.net in self.rails}
                if k == "connector":
                    a = sum(self.current(n) for n in rails if any(s[0] == ref for s in self.sources[n]))
                    why = "连接器输入的回流"
                elif k == "regulator":
                    outs = [n for n in rails if any(s[0] == ref for s in self.sources[n])]
                    rk = regulator_info(c)[1]
                    a = sum(self.current(n) for n in outs) * (2 if rk == "switching" else 0.05)
                    why = "开关稳压器的输入加输出回流" if rk == "switching" else "线性稳压器静态电流"
                else:
                    a = max((x for r in rails for (rr, x, _, _) in self.loads[r] if rr == ref), default=0.0)
                    why = "器件自身电流"
            else:
                if any(s[0] == ref for s in self.sources.get(net, [])):
                    a, why = self.current(net), "来源"
                else:
                    for s, d, eref, kk, _ in self.edges:
                        if eref == ref and (s == net or d == net):
                            a, why = self.current(d), f"经 {ref} 的电流"
                    a = max([a] + [x for (rr, x, _, _) in self.loads.get(net, []) if rr == ref])
                    why = why or "负载"
            per = a / max(1, len(pads))
            if per > best[0]:
                best = (per, f"{ref}.{pads[0].num}", why + (f"，分到 {len(pads)} 个焊盘" if len(pads) > 1 else ""))
        return best


# ------------------------------------------------------------------------------------------------- pads
def pad_limit(board: Board, net: str, clearance: float):
    """Widest trace that can leave every pad of the net: min over pads of min(pad's narrow side,
    2 (pitch - neighbour narrow side / 2 - clearance)). -> (limit mil or None, pad key)."""
    best, where = None, None
    for p in board.nets().get(net, []):
        c = board.comps[p.comp]
        narrow = min(p.w, p.h)
        lim = narrow
        for q in c.pads:
            if q.net == net or q is p:
                continue
            d = math.hypot(q.x - p.x, q.y - p.y)
            lim = min(lim, 2 * (d - min(q.w, q.h) / 2 - clearance))
        if best is None or lim < best:
            best, where = lim, p.key
    return best, where


def _route_len_mil(board: Board, net: str, src_refs) -> float:
    pads = board.nets().get(net, [])
    srcs = [p for p in pads if p.comp in src_refs] or pads[:1]
    if not pads:
        return 0.0
    return max(abs(p.x - s.x) + abs(p.y - s.y) for p in pads for s in srcs)


def _mil(v: float) -> str:
    return "<0.1 mil" if v < 0.05 else f"{v:.1f} mil"


def _ceil(v: float, step: float = 0.5) -> float:
    return math.ceil(v / step - 1e-9) * step


# ------------------------------------------------------------------------------------------------- pairs
_PAIR_TYPES = [
    (re.compile(r"USB[ _-]?3|(?:^|_)SS[RT]X"), "usb3", 90.0, True, "USB SuperSpeed（90 Ω 差分）"),
    (re.compile(r"USB|^D[PM]$|^D[+-]$|(?:^|_)HSD\d*[+-]"), "usb", 90.0, True, "USB 2.0（90 Ω 差分）"),
    (re.compile(r"CAN"), "can", 120.0, False, "CAN（120 Ω，慢速总线，阻抗不关键）"),
    (re.compile(r"RS485|RS422|485|422"), "rs485", 120.0, False, "RS-485/422（120 Ω，慢速总线，阻抗不关键）"),
    (re.compile(r"LIN"), "lin", None, False, "LIN（单线，不是差分）"),
    (re.compile(r"ETH|MDI|^TX[PN+-]|^RX[PN+-]|^T[DX]_?[PN+-]|^R[DX]_?[PN+-]|TD\+|RD\+"), "ethernet", 100.0, True,
     "以太网（100 Ω 差分）"),
    (re.compile(r"HDMI|TMDS"), "hdmi", 100.0, True, "HDMI/TMDS（100 Ω 差分）"),
    (re.compile(r"PCIE|PCI_E"), "pcie", 85.0, True, "PCIe（85 Ω 差分）"),
    (re.compile(r"LVDS|MIPI|CSI|DSI|LANE"), "lvds", 100.0, True, "LVDS/MIPI（100 Ω 差分）"),
]


def pair_type(p: str, n: str, board: Board | None = None):
    """Infer the interface, including both legs across series AC-coupling capacitors.

    An anonymous segment is inherited only when both legs agree on one named interface.
    This prevents a USB SuperSpeed capacitor segment from silently receiving generic 100 ohm rules.
    """
    name = (p + " " + n).upper()
    for rx, key, z, crit, what in _PAIR_TYPES:
        if rx.search(p.upper()) or rx.search(n.upper()) or rx.search(name):
            return key, z, crit, what
    if board is not None:
        legs = [{t[0]: t for _, _, other in series_parts(board, net)
                 if (t := pair_type(other.net, other.net))[0] != "generic"} for net in (p, n)]
        common = set(legs[0]) & set(legs[1])
        if len(legs[0]) == len(legs[1]) == len(common) == 1:
            key = next(iter(common))
            kind, z, crit, what = legs[0][key]
            return kind, z, crit, what + "；由两腿串联器件另一侧识别"
    return "generic", 100.0, True, "未知类型，按 100 Ω 差分"


def pair_geometry(zd: float, stack: dict, default_clear: float, min_width: float, max_width: float | None,
                  min_gap: float | None = None):
    """Pick (width, gap) for a target Zdiff on the outer layer, with the JLC-calibrated coated-microstrip model.
    Start at gap = default clearance; widen the gap when the width comes out below min_width, tighten it (down to
    the fab minimum space) when above max_width."""
    h = stack["dielectric_mm"] / MIL_MM
    t = outer_copper_mil(stack["outer_oz"])
    er = stack["er"]
    min_s = min_gap if min_gap is not None else fab.min_space(stack.get("layers", 4), stack["outer_oz"])
    s = max(default_clear, min_s)
    w = solve_width(zd, s, h, t, er, coated=True)
    tried = 0
    while w is not None and w < min_width and tried < 200:
        s += 0.5
        tried += 1
        w = solve_width(zd, s, h, t, er, coated=True)
    while w is not None and max_width is not None and w > max_width and s - 0.5 >= min_s:
        s -= 0.5
        w = solve_width(zd, s, h, t, er, coated=True)
    if w is None:
        return None
    w = round(w * 2) / 2
    return {"width": w, "gap": s, "zdiff": coated_zdiff(w, s, h, t, er),
            "z0": coated_z0(w, h, t, er), "h_mil": h, "t_mil": t, "er": er}


# ------------------------------------------------------------------------------------------------- main
def default_rule(board: Board, spec: dict, limits: dict | None = None) -> dict:
    """The default signal rule. limits: fab.effective() (fab capability, and the editor's DRC rules when known);
    a floorplan value below them is kept but flagged."""
    n = len(board.layers)
    lim = limits or fab.effective(n)
    mw, mc = lim["min_width_mil"], lim["copper_clear_mil"]
    nr = (spec.get("net_rules") or {}).get("default")
    if nr:
        out = {"width": float(nr["width"]), "clearance": float(nr["clearance"]), "source": "floorplan net_rules.default"}
        low = [f"线宽 {out['width']:g} < {mw:g}" if out["width"] < mw - 1e-6 else "",
               f"间距 {out['clearance']:g} < {mc:.2f}" if out["clearance"] < mc - 1e-6 else ""]
        if any(low):
            out["warning"] = "低于" + ("工厂和编辑器 DRC" if limits and "editor" in lim["source"] else "工厂") +                 "下限：" + "，".join(x for x in low if x)
        return out
    if board.source.get("dsn"):
        w, c = board.rules.width, board.rules.clearance
        return {"width": max(w, mw), "clearance": max(c, mc), "source": "DSN 默认规则"}
    src = "JLC 能力" + ("和编辑器 DRC 规则" if "editor" in lim["source"] else "")
    return {"width": max(PREF_WIDTH, mw), "clearance": max(PREF_CLEAR, round(mc, 2)),
            "source": f"{src}（≥{mw:g}/{mc:.3g}，取 {max(PREF_WIDTH, mw):g}/{max(PREF_CLEAR, round(mc, 2)):g}）"}


def generate(board: Board, spec: dict | None = None, analysis_cfg: dict | None = None,
             editor: dict | None = None) -> dict:
    """Suggested net rules for a board. spec: the floorplan dict (net_rules, pours, stackup, diff_pairs, rules_gen).
    editor: fab.editor_limits() of the editor's DRC rules; minimum widths and gaps then follow the stricter of
    the fab and the editor."""
    spec = spec if spec is not None else board.source.get("spec", {})
    opts = {**DEFAULTS, **(spec.get("rules_gen") or {})}
    acfg = {"diff_skew_mm": 1.0, "diff_skew_slow_mm": 10.0, **(spec.get("analysis") or {}), **(analysis_cfg or {})}
    stack = stackup_of(board, spec)
    limits = fab.effective(len(board.layers), stack["outer_oz"], editor)
    dflt = default_rule(board, spec, limits)
    hand = {k: v for k, v in (spec.get("net_rules") or {}).items() if k != "default"}
    tree = PowerTree(board, opts)
    dt = float(opts["temp_rise_c"])
    planes = set(board.planes)
    plane_layers = {l for ls in board.planes.values() for l in ls}
    routable_inner = [l for l in board.layers if l not in ("Top", "Bottom") and l not in plane_layers]
    rows = []
    nets = board.nets()
    for net in sorted(tree.rails | tree.gnds | set(hand)):
        if net not in nets:
            rows.append({"net": net, "class": "missing", "hand": hand.get(net), "note": "板上没有这个网络"})
            continue
        gnd = net in tree.gnds
        rail = net in tree.rails
        if not gnd and not rail:
            rows.append({"net": net, "class": "signal", "current_a": None, "reason": ["不是电源或地，按信号线默认规则"],
                         "width": dflt["width"], "clearance": dflt["clearance"], "hand": hand.get(net)})
            continue
        plane = net in planes
        if plane:
            amps, where, why = tree.pad_current(net)
            reason = [f"有平面（{'/'.join(board.planes[net])}），走线只是扇出短线：按单个焊盘最大电流 "
                      f"{amps * 1000:.0f} mA（{where}，{why}）"]
            if rail:
                reason.append(f"整条电源约 {tree.current(net):.2f} A，由平面承载")
        elif gnd:
            amps = sum(tree.current(n) for n in tree.rails if any(s[2] is None and "连接器" in s[1]
                                                                    for s in tree.sources[n]))
            amps = amps or max((tree.current(n) for n in tree.rails), default=0.0)
            reason = [f"没有地平面：按所有输入电源的回流 {amps:.2f} A"]
        else:
            amps = tree.current(net)
            reason = tree.explain(net) or ["没有找到负载"]
        w_ext = ipc2221_width(amps, dt, stack["outer_oz"])
        w_int = ipc2221_width(amps, dt, stack["inner_oz"], internal=True) if routable_inner else 0.0
        width = max(w_ext, w_int)
        basis = f"IPC-2221 外层 {stack['outer_oz']:g} oz ΔT {dt:g}°C：{_mil(w_ext)}"
        if routable_inner:
            basis += f"；可走内层（{stack['inner_oz']:g} oz）：{_mil(w_int)}"
        drop = None
        v = tree.volts.get(net)
        if rail and not plane and v and amps > 0:
            L = _route_len_mil(board, net, {s[0] for s in tree.sources[net]}) * MIL_MM / 1000  # m
            budget = v * opts["drop_pct"] / 100
            t_m = stack["outer_oz"] * 35e-6
            w_drop = RHO_CU * L * amps / (t_m * budget) / (MIL_MM / 1000)
            drop = {"len_mm": round(L * 1000, 1), "budget_mv": round(budget * 1000), "width_mil": round(w_drop, 1)}
            if w_drop > width:
                basis += f"；压降：最远焊盘约 {L * 1000:.0f} mm，{opts['drop_pct']:g}% 预算 {budget * 1000:.0f} mV 要 {w_drop:.1f} mil"
                width = w_drop
        clamp = []
        if width < dflt["width"]:
            width = dflt["width"]
            clamp.append("不小于默认线宽")
        if width > opts["max_width_mil"]:
            width = float(opts["max_width_mil"])
            clamp.append(f"上限 {opts['max_width_mil']:g} mil（再宽应铺铜）")
        clr_v = ipc2221_clearance(v if v is not None else None)
        clearance = max(dflt["clearance"], clr_v or 0.0)
        lim, lim_pad = pad_limit(board, net, dflt["clearance"])
        width = _ceil(width)
        if lim is not None and width > lim:
            need = width
            width = max(dflt["width"], math.floor(lim * 2) / 2)
            clamp.append(f"受 {lim_pad} 焊盘限制（最宽 {lim:.1f} mil，需要 {need:g}）：主干可在编辑器里手工加宽")
        cls = "gnd" if gnd else ("plane" if plane else "power")
        rows.append({"net": net, "class": cls, "volts": v, "current_a": round(amps, 3), "reason": reason,
                     "basis": basis, "clamp": clamp, "drop": drop, "pad_limit": [round(lim, 1) if lim else None, lim_pad],
                     "width": width, "clearance": round(clearance, 2),
                     "clearance_basis": (f"IPC-2221 B2 {v:g} V 要 {clr_v:.1f} mil" if clr_v else "默认"),
                     "hand": hand.get(net)})
    # ---- diff pairs
    pairs = []
    fp_pairs = {frozenset((d.get("p"), d.get("n"))): d for d in spec.get("diff_pairs") or []}
    for dp in detect_diff_pairs(board):
        P, N = dp["p"], dp["n"]
        key, zd, crit, what = pair_type(P, N, board)
        speed = pair_speed(board, dp)
        relaxed = crit and key in (opts.get("uncontrolled") or ())
        fs_usb = crit and key == "usb" and speed == "fs"
        if relaxed or fs_usb:
            crit = False
        # the same budget semantic.diffpair_analysis uses (slow: CAN / LIN / RS-485, USB full speed)
        slow = speed != "hs"
        skew = dp.get("max_skew_mm", acfg["diff_skew_slow_mm"] if slow else acfg["diff_skew_mm"])
        entry = {"p": P, "n": N, "type": key, "what": what, "speed": speed, "impedance_ohm": zd, "controlled": crit,
                 "max_skew_mm": skew, "existing": fp_pairs.get(frozenset((P, N)))}
        if zd is None:
            entry["note"] = "不是差分对"
            pairs.append(entry)
            continue
        lims = [pad_limit(board, n, dflt["clearance"]) for n in (P, N)]
        lims = [x for x in lims if x[0] is not None]
        lim = min(lims) if lims else (None, None)
        if relaxed:
            entry.update({"width": dflt["width"], "gap": None,
                          "note": f"rules_gen.uncontrolled 含 {key}：不做阻抗控制，用默认线宽，两线尽量并行、等长"})
        elif fs_usb:
            entry.update({"width": dflt["width"], "gap": None,
                          "note": 'USB 全速（板上没有高速 PHY、高速 hub 或带高速 PHY 的 MCU）：阻抗和长度差都不关键，'
                                  '用默认线宽；确实跑高速时在 floorplan diff_pairs 里写 "speed": "hs"'})
        elif not crit:
            entry.update({"width": dflt["width"], "gap": None,
                          "note": "慢速总线（≤1 Mbit/s 量级），阻抗不关键：用默认线宽，两线尽量并行、等长"})
        else:
            ref = "Inner1" if len(board.layers) > 2 else "Bottom"
            ref_net = next((n for n, ls in board.planes.items() if ref in ls), None)
            g = pair_geometry(zd, stack, dflt["clearance"],
                              max(PREF_WIDTH if len(board.layers) > 2 else 0, dflt["width"], limits["pair_width_min_mil"]),
                              lim[0], min_gap=limits["pair_gap_min_mil"])
            notes = []
            if g is None:
                entry.update({"width": dflt["width"], "gap": None, "note": "算不出合适的线宽 / 间距，用默认线宽"})
                pairs.append(entry)
                continue
            if lim[0] is not None and g["width"] > lim[0]:
                notes.append(f"受 {lim[1]} 焊盘限制（最宽 {lim[0]:.1f} mil），线宽取 {math.floor(lim[0] * 2) / 2:g}，"
                             f"阻抗会偏高")
                w = math.floor(lim[0] * 2) / 2
                g["zdiff"] = coated_zdiff(w, g["gap"], g["h_mil"], g["t_mil"], g["er"])
                g["width"] = w
            if key == "usb":
                notes.append("只跑全速（12 Mbit/s，例如 MCU 内置 PHY）时阻抗不关键，可在 rules_gen.uncontrolled 写 usb，"
                             "省下布线空间")
            if len(board.layers) <= 2:
                notes.append("2 层板参考平面在底层（约 1.5 mm），微带差分线很宽也不准；USB 全速可接受，"
                             "高速信号建议 4 层板")
            if not ref_net:
                notes.append(f"相邻层 {ref} 没有声明平面（floorplan pours），阻抗按有完整参考平面计算")
            entry.update({"width": g["width"], "gap": g["gap"], "zdiff_calc": round(g["zdiff"], 1),
                          "z0_calc": round(g["z0"], 1), "ref_layer": ref, "ref_net": ref_net,
                          "note": "；".join(notes) or None})
        entry["hand"] = {n: hand.get(n) for n in (P, N) if hand.get(n)}
        pairs.append(entry)
    return {"default": dflt, "stackup": stack, "limits": limits, "options": {k: opts[k] for k in DEFAULTS if k != "currents"},
            "overrides": opts.get("currents") or {}, "rows": rows, "pairs": pairs,
            "routable_inner": routable_inner}


# ------------------------------------------------------------------------------------------------- apply
def apply(spec: dict, gen: dict, overwrite: bool = False) -> dict:
    """Write suggestions into a floorplan dict (in place). Never replaces a hand value unless overwrite.
    -> {"added": [...], "changed": [...], "kept": [...]}"""
    added, changed, kept = [], [], []
    nr = spec.get("net_rules")
    if nr is None:
        nr = spec["net_rules"] = {}
    if "default" not in nr:
        nr["default"] = {"width": gen["default"]["width"], "clearance": gen["default"]["clearance"]}
        added.append(("net_rules", "default", nr["default"]))
    d = nr["default"]
    for r in gen["rows"]:
        if r["class"] in ("signal", "missing"):
            continue
        new = {"width": r["width"], "clearance": r["clearance"]}
        old = nr.get(r["net"])
        if old is None:
            if new["width"] == d.get("width") and new["clearance"] == d.get("clearance"):
                continue  # same as the default: nothing to write
            nr[r["net"]] = new
            added.append(("net_rules", r["net"], new))
        elif old.get("width") != new["width"] or old.get("clearance") != new["clearance"]:
            if overwrite:
                nr[r["net"]] = {**old, **new}
                changed.append(("net_rules", r["net"], old, new))
            else:
                kept.append(("net_rules", r["net"], old, new))
    dps = spec.get("diff_pairs")
    if dps is None:
        dps = []
    for p in gen["pairs"]:
        if p.get("impedance_ohm") is None:
            continue
        new = {"p": p["p"], "n": p["n"], "impedance_ohm": p["impedance_ohm"]}
        # Only high-speed pairs get a skew budget in the floorplan: dsn_prep declares it in the DSN, where our
        # Freerouting fork length-matches the pair to it. Full-speed / slow pairs keep the analysis default.
        if p.get("speed") == "hs":
            new["max_skew_mm"] = p["max_skew_mm"]
        if p["controlled"] and p.get("gap") is not None:
            new.update({"width_mil": p["width"], "gap_mil": p["gap"]})
        else:
            new["impedance_controlled"] = False
        old = next((x for x in dps if {x.get("p"), x.get("n")} == {p["p"], p["n"]}), None)
        if old is None:
            dps.append(new)
            added.append(("diff_pairs", f"{p['p']}/{p['n']}", new))
            continue
        diff = {k: v for k, v in new.items() if k not in ("p", "n") and old.get(k) != v}
        missing = {k: v for k, v in diff.items() if k not in old}
        clash = {k: v for k, v in diff.items() if k in old}
        # geometry keys the suggestion no longer has (a pair that became uncontrolled, or the reverse): a clash
        stale = {k: None for k in ("width_mil", "gap_mil", "impedance_controlled") if k in old and k not in new}
        if stale:
            clash.update(stale)
            missing = {k: v for k, v in missing.items() if k not in ("width_mil", "gap_mil", "impedance_controlled")}
        if missing:
            old.update(missing)
            added.append(("diff_pairs", f"{p['p']}/{p['n']}", missing))
        if clash:
            if overwrite:
                before = {k: old[k] for k in clash}
                old.update({k: v for k, v in clash.items() if v is not None})
                for k in stale:
                    old.pop(k, None)
                old.update({k: v for k, v in diff.items() if k not in old})  # held back above
                changed.append(("diff_pairs", f"{p['p']}/{p['n']}", before, clash))
            else:
                kept.append(("diff_pairs", f"{p['p']}/{p['n']}", {k: old[k] for k in clash}, clash))
    if dps:
        spec["diff_pairs"] = dps
    return {"added": added, "changed": changed, "kept": kept}


# ------------------------------------------------------------------------------------------------- report
_CLS = {"gnd": "地", "power": "电源", "plane": "电源（平面）", "signal": "信号", "missing": "—"}


def _fmt_rule(r):
    if not r:
        return "—"
    return f"{r.get('width', '?'):g}/{r.get('clearance', '?'):g}" if isinstance(r.get("width"), (int, float)) else str(r)


def report_md(gen: dict, title: str = "") -> str:
    d, st = gen["default"], gen["stackup"]
    L = [f"# 自动网络规则{('：' + title) if title else ''}", ""]
    L.append(f"- 默认信号线：{d['width']:g} mil 线宽 / {d['clearance']:g} mil 间距（来自 {d['source']}）")
    if d.get("warning"):
        L.append(f"- **注意**：默认规则{d['warning']}，编辑器 DRC 会报错")
    lim = gen.get("limits")
    if lim:
        L.append(f"- 下限（{'工厂能力和编辑器 DRC 规则取严' if 'editor' in lim['source'] else '工厂能力'}）："
                 f"线宽 {lim['min_width_mil']:g} mil，线距 {lim['min_space_mil']:.3g} mil，"
                 f"铜到铜 {lim['copper_clear_mil']:.3g} mil，差分对间隙 ≥ {lim['pair_gap_min_mil']:.3g} mil")
    er_pub = f"（板材标称 {st['er_published']:g}）" if st.get("er_published") and st["er_published"] != st["er"] else ""
    L.append(f"- 叠层：{st['name']}，外层 {st['outer_oz']:g} oz，内层 {st['inner_oz']:g} oz，"
             f"外层到参考面 {st['dielectric_mm']:g} mm，εr {st['er']:g}{er_pub}（{st['source']}）")
    L.append("- 差分阻抗按带阻焊的微带线算，已对嘉立创阻抗计算器校准（误差约 2–5%）；下单做阻抗控制以计算器为准")
    if st.get("warning"):
        L.append(f"- 注意：{st['warning']}")
    o = gen["options"]
    L.append(f"- 线宽按 IPC-2221，温升 {o['temp_rise_c']:g}°C；上限 {o['max_width_mil']:g} mil；"
             f"出板电流按 {o['offboard_a']:g} A；压降预算 {o['drop_pct']:g}%")
    if gen["routable_inner"]:
        L.append(f"- 内层 {', '.join(gen['routable_inner'])} 可布线：同时按内层铜厚算，取较宽者")
    L += ["", "## 电源和地", "", "| 网络 | 类别 | 电流估计 | 建议 线宽/间距 mil | 手工值 | 差别 |", "|---|---|---|---|---|---|"]
    detail = []
    for r in gen["rows"]:
        if r["class"] == "missing":
            L.append(f"| {r['net']} | — | — | — | {_fmt_rule(r['hand'])} | 板上没有这个网络 |")
            continue
        sug = f"{r['width']:g}/{r['clearance']:g}"
        hand = r.get("hand")
        if hand:
            dw = r["width"] - hand.get("width", r["width"])
            dc = r["clearance"] - hand.get("clearance", r["clearance"])
            diff = "相同" if abs(dw) < 1e-6 and abs(dc) < 1e-6 else \
                ", ".join(x for x in (f"线宽 {dw:+g}" if abs(dw) >= 1e-6 else "", f"间距 {dc:+g}" if abs(dc) >= 1e-6 else "") if x)
        else:
            diff = "新增" if (r["width"], r["clearance"]) != (d["width"], d["clearance"]) else "同默认"
        cur = "—" if r.get("current_a") is None else (f"{r['current_a'] * 1000:.0f} mA" if r["current_a"] < 1
                                                       else f"{r['current_a']:.2f} A")
        L.append(f"| {r['net']} | {_CLS[r['class']]} | {cur} | {sug} | {_fmt_rule(hand)} | {diff} |")
        if r["class"] != "signal":
            detail.append(f"- **{r['net']}**：" + "；".join(r["reason"][:6]) + "。")
            detail.append(f"  - 线宽：{r['basis']}" + (f"；{'；'.join(r['clamp'])}" if r["clamp"] else "") + "。")
            if r["clearance"] != d["clearance"]:
                detail.append(f"  - 间距：{r['clearance_basis']}。")
    L += ["", "### 估计依据", ""] + detail
    L += ["", "## 差分对", "", "| P / N | 类型 | 目标阻抗 | 建议 线宽/间隙 mil | 计算阻抗 | 长度差预算 | 说明 |",
          "|---|---|---|---|---|---|---|"]
    for p in gen["pairs"]:
        if p.get("impedance_ohm") is None:
            L.append(f"| {p['p']} / {p['n']} | {p['what']} | — | — | — | — | {p.get('note') or ''} |")
            continue
        wg = f"{p['width']:g}/{p['gap']:g}" if p.get("gap") is not None else f"{p['width']:g}/—"
        zc = f"{p['zdiff_calc']:g} Ω" if p.get("zdiff_calc") else "—"
        L.append(f"| {p['p']} / {p['n']} | {p['what']} | {p['impedance_ohm']:g} Ω | {wg} | {zc} | "
                 f"{p['max_skew_mm']:g} mm | {p.get('note') or ''} |")
    L += ["", "阻抗：外层边耦合微带线（带阻焊），Hammerstad–Jensen 单线公式加耦合项，参数对嘉立创阻抗计算器校准过"
          "（26 组对照，线宽误差均方根 2%，最大 5%）。下单做阻抗控制时以板厂计算器为准。", ""]
    return "\n".join(L)
