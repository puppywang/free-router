"""Critical nets first: route the differential pairs alone, lock them, then route the rest (both with Freerouting).

    stage 1  the prepared DSN with only the critical nets in (network); every other pin stays on the board as a
             net-less pin, i.e. an obstacle. Several tries (P before N, costs, single layer, ...), each scored by
             the pair metrics (skew over budget, P/N via mismatch, coupling) plus vias and length; the best wins.
    stage 2  the full DSN with the winner's wires and vias added under (wiring ...) as `(type protect)`.
             Freerouting reads protect as USER_FIXED: not routable, never ripped up or deleted, written back to
             the session as protect. The rest is routed with the normal settings.

Freerouting 2.6 wire / via types (io/specctra/parser/Wiring.calcFixed): `fix` -> INPUT_FIXED (permanent, and left
out of the session), `shove_fixed` -> SHOVE_FIXED (may not be shoved, may be ripped), `normal` -> UNFIXED, anything
else (`protect`, `route`, ...) -> USER_FIXED. We use protect, so the locked copper comes back in the session and
can be checked. The router detects differential pairs by name but does not route them as pairs; this module is
the workaround, without a router of our own.

DSN text is edited in place (only the network scope and the wiring scope change), so everything dsn_prep wrote
survives byte for byte.
"""
from __future__ import annotations

import math
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor

from .dsn import _kid, _kids, parse_sexpr
from .route_evidence import SCHEMA as CLEARANCE_SCHEMA, attach_route_evidence

MIL2MM = 0.0254
# stage 1 routes, besides the critical nets, every net with a pad this close to a critical pad (plane nets: only
# those pads), so the locked routes leave their escapes open; the context copper itself is thrown away
CONTEXT_MIL = 150.0
LOCK_TYPE = "protect"
# stage-1 try cost: the bench "diff" terms per pair (multi-drop pairs: no skew term), plus vias and length at the
# bench exchange rates, plus a heavy penalty per connection the try left open
STAGE1_WEIGHTS = {"skew_over_mm": 5.0, "via_mismatch": 5.0, "uncoupled": 10.0, "vias": 1.0, "mm": 0.05,
                  "incomplete": 200.0, "violations": 100.0}


# ---------------------------------------------------------------------------------------------- s-expression spans

class _Node:
    __slots__ = ("s", "e", "items")

    def __init__(self, s):
        self.s, self.e, self.items = s, None, []  # items: _Node or (text, start, end)

    @property
    def head(self):
        return self.items[0][0] if self.items and isinstance(self.items[0], tuple) else None

    def atoms(self):
        return [i for i in self.items if isinstance(i, tuple)]

    def kids(self, name=None):
        return [i for i in self.items if isinstance(i, _Node) and (name is None or i.head == name)]


def _tree(text: str) -> _Node:
    """Span tree of an s-expression file. Handles `(string_quote ")` like Specctra readers do."""
    root = _Node(0)
    stack = [root]
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "(":
            node = _Node(i)
            stack[-1].items.append(node)
            stack.append(node)
            i += 1
        elif c == ")":
            if len(stack) > 1:
                stack.pop().e = i + 1
            i += 1
        elif c.isspace():
            i += 1
        elif c == '"':
            prev = stack[-1].items[-1] if stack[-1].items else None
            if isinstance(prev, tuple) and prev[0] == "string_quote":
                stack[-1].items.append(('"', i, i + 1))
                i += 1
                continue
            j = text.find('"', i + 1)
            j = n - 1 if j < 0 else j
            stack[-1].items.append((text[i + 1:j], i, j + 1))
            i = j + 1
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in '()"':
                j += 1
            stack[-1].items.append((text[i:j], i, j))
            i = j
    for node in stack[1:]:
        node.e = n
    root.e = n
    return root


def _pcb(root: _Node) -> _Node:
    k = root.kids()
    if not k:
        raise ValueError("not a DSN: no top-level scope")
    return k[0]


def _q(name: str) -> str:
    """A name as a DSN token (quoted if it would not survive as a bare atom)."""
    return f'"{name}"' if not name or re.search(r'[\s()"]', name) else name


def _splice(text: str, edits: list) -> str:
    """edits: [(start, end, replacement)], non-overlapping."""
    out, pos = [], 0
    for s, e, r in sorted(edits, key=lambda t: t[0]):
        out += [text[pos:s], r]
        pos = e
    out.append(text[pos:])
    return "".join(out)


def _cut(text: str, node: _Node):
    """Edit that removes a node together with the whitespace before it."""
    s = node.s
    while s > 0 and text[s - 1].isspace():
        s -= 1
    return (s, node.e, "")


def _dsn_unit_mil(pcb: _Node) -> float:
    """Mil per DSN coordinate unit: (unit ...) if given, else the unit of (resolution ...)."""
    scale = {"mil": 1.0, "inch": 1000.0, "mm": 1 / 0.0254, "um": 1 / 25.4, "cm": 10 / 0.0254}
    for name in ("unit", "resolution"):
        k = pcb.kids(name)
        if k and len(k[0].atoms()) > 1:
            return scale.get(k[0].atoms()[1][0].lower(), 1.0)
    return 1.0


# ---------------------------------------------------------------------------------------------- DSN edits

def dsn_nets(text: str) -> list:
    pcb = _pcb(_tree(text))
    net = (pcb.kids("network") or [None])[0]
    return [k.atoms()[1][0] for k in net.kids("net") if len(k.atoms()) > 1] if net else []


def restrict_dsn(text: str, keep, use_layer=None, pins: dict | None = None, layer_nets=None) -> str:
    """Stage-1 DSN: only the nets in `keep` stay in (network); classes lose the other nets (empty classes go).
    Pins of dropped nets stay in the library and placement, so they remain obstacles. Planes are untouched
    (Freerouting creates a plane's net if the network does not list it).
    pins: {net: pin ids} keeps those nets with only the listed pins (e.g. the pins of a plane net next to the
    critical pads, so their fanout is part of stage 1). use_layer: restrict `layer_nets` (default: every kept
    net) to these routing layers (class circuit `use_layer`)."""
    pins = {n: set(v) for n, v in (pins or {}).items() if v}
    keep = set(keep) | set(pins)
    layer_nets = set(keep if layer_nets is None else layer_nets) if use_layer else set()
    pcb = _pcb(_tree(text))
    net = (pcb.kids("network") or [None])[0]
    if net is None:
        raise ValueError("DSN has no (network ...) scope")
    edits = []
    in_class = set()
    ul = f"(use_layer {' '.join(_q(l) for l in use_layer or [])})"

    def cls_text(name, members, k, layered):
        sub = k.kids()
        body = " ".join(text[c.s:c.e] for c in sub if not (layered and c.head == "circuit"))
        if layered:
            inner = "".join(" " + text[i.s:i.e] for c in sub if c.head == "circuit" for i in c.kids()
                            if i.head != "use_layer")
            body += f" (circuit {ul}{inner})"
        return f"(class {_q(name)} {' '.join(_q(m) for m in members)} {body})"

    for k in net.kids():
        a = k.atoms()
        if k.head == "net":
            name = a[1][0] if len(a) > 1 else None
            if name not in keep:
                edits.append(_cut(text, k))
            elif name in pins:
                pl = (k.kids("pins") or [None])[0]
                if pl is not None:
                    ids = [t[0] for t in pl.atoms()[1:] if t[0] in pins[name]]
                    edits.append((pl.s, pl.e, f"(pins {' '.join(_q(i) for i in ids)})"))
        elif k.head == "class" and len(a) >= 2:
            kept = [t[0] for t in a[2:] if t[0] in keep]
            if not kept:
                edits.append(_cut(text, k))
                continue
            in_class |= set(kept)
            lay = [m for m in kept if m in layer_nets]
            rest = [m for m in kept if m not in layer_nets]
            parts = []
            if rest:
                parts.append(cls_text(a[1][0], rest, k, False))
            if lay:
                parts.append(cls_text(a[1][0] + ("_fr_layer" if rest else ""), lay, k, True))
            edits.append((k.s, k.e, "\n    ".join(parts)))
    loose = sorted(n for n in layer_nets - in_class)
    if loose:
        cls = f"\n    (class fr_critical_layer {' '.join(_q(n) for n in loose)} (circuit {ul}))\n  "
        edits.append((net.e - 1, net.e - 1, cls))
    return _splice(text, edits)


def context_pins(text: str, nets, radius_mil: float) -> dict:
    """Nets with a pad within radius_mil of a pad of `nets` (pad centres), for routing them along in stage 1 so
    the critical routes leave their escapes open. -> {"nets": whole signal nets, "pins": {plane net: [pin ids]}}
    (a plane net only brings its nearby pins: they just need a fanout via into the plane)."""
    from .dsn import read_dsn
    if radius_mil <= 0:
        return {"nets": [], "pins": {}}
    d = read_dsn(text)
    pcb = _pcb(_tree(text))
    st = (pcb.kids("structure") or [None])[0]
    planes = {p.atoms()[1][0] for p in (st.kids("plane") if st else []) if len(p.atoms()) > 1}
    nets = set(nets)
    crit = [(p["x"], p["y"]) for p in d["pins"] if p["net"] in nets]
    near_nets, near_pins = set(), {}
    r2 = radius_mil * radius_mil
    for p in d["pins"]:
        if not p["net"] or p["net"] in nets:
            continue
        if any((p["x"] - x) ** 2 + (p["y"] - y) ** 2 <= r2 for x, y in crit):
            if p["net"] in planes:
                near_pins.setdefault(p["net"], []).append(f"{p['ref']}-{p['pin']}")
            else:
                near_nets.add(p["net"])
    return {"nets": sorted(near_nets), "pins": {k: sorted(v) for k, v in sorted(near_pins.items())}}


def inject_wiring(text: str, copper: dict, lock: str = LOCK_TYPE) -> str:
    """Add the copper (in mil, as read_copper returns it) to the DSN's (wiring ...) as `(type <lock>)` items."""
    pcb = _pcb(_tree(text))
    k = 1.0 / _dsn_unit_mil(pcb)
    f = lambda v: f"{v * k:.4f}".rstrip("0").rstrip(".")  # noqa: E731
    lines = []
    for w in copper.get("wires", []):
        pts = " ".join(f"{f(x)} {f(y)}" for x, y in w["pts"])
        lines.append(f"    (wire (path {_q(w['layer'])} {f(w['width'])} {pts}) (net {_q(w['net'])}) (type {lock}))")
    for v in copper.get("vias", []):
        lines.append(f"    (via {_q(v['padstack'])} {f(v['x'])} {f(v['y'])} (net {_q(v['net'])}) (type {lock}))")
    if not lines:
        return text
    body = "\n".join(lines) + "\n"
    wiring = pcb.kids("wiring")
    if wiring:
        return _splice(text, [(wiring[0].e - 1, wiring[0].e - 1, "\n" + body + "  ")])
    return _splice(text, [(pcb.e - 1, pcb.e - 1, "  (wiring\n" + body + "  )\n")])


# ---------------------------------------------------------------------------------------------- session copper

def read_copper(ses_text: str, nets=None) -> dict:
    """Wires and vias of a session (optionally only `nets`), in mil, with their fixed type (None = normal)."""
    root = parse_sexpr(ses_text)
    routes = _kid(root, "routes") or []
    scale = {"mil": 1.0, "inch": 1000.0, "mm": 1 / 0.0254, "um": 1 / 25.4, "cm": 10 / 0.0254}
    res = _kid(routes, "resolution")
    k = scale.get(res[1].lower(), 1.0) / float(res[2]) if res and len(res) > 2 else 1.0
    out = {"wires": [], "vias": []}
    for net in _kids(_kid(routes, "network_out") or [], "net"):
        name = net[1]
        if nets is not None and name not in nets:
            continue
        for w in _kids(net, "wire"):
            p = _kid(w, "path")
            t = _kid(w, "type")
            if not p or len(p) < 7:
                continue
            nums = [float(v) * k for v in p[3:] if not isinstance(v, list)]
            out["wires"].append({"net": name, "layer": p[1], "width": float(p[2]) * k,
                                 "pts": list(zip(nums[0::2], nums[1::2])), "type": t[1] if t else None})
        for v in _kids(net, "via"):
            if len(v) >= 4:
                t = _kid(v, "type")
                out["vias"].append({"net": name, "padstack": v[1], "x": float(v[2]) * k, "y": float(v[3]) * k,
                                    "type": t[1] if t else None})
    return out


def copper_summary(copper: dict) -> dict:
    """Per net: length by layer (mil), sorted via positions (0.01 mil)."""
    out = {}
    for w in copper["wires"]:
        n = out.setdefault(w["net"], {"len": {}, "vias": []})
        L = sum(math.dist(a, b) for a, b in zip(w["pts"], w["pts"][1:]))
        n["len"][w["layer"]] = n["len"].get(w["layer"], 0.0) + L
    for v in copper["vias"]:
        out.setdefault(v["net"], {"len": {}, "vias": []})["vias"].append((round(v["x"], 2), round(v["y"], 2)))
    for n in out.values():
        n["vias"].sort()
    return out


def check_intact(locked: dict, final: dict, tol_mil: float = 0.5) -> dict:
    """Did the locked stage-1 copper come back unchanged in the final session? Same vias, same length per layer,
    and no extra unlocked copper on those nets."""
    a, b = copper_summary(locked), copper_summary(final)
    problems = []
    for net, x in a.items():
        y = b.get(net)
        if y is None:
            problems.append(f"{net}: missing")
            continue
        if x["vias"] != y["vias"]:
            problems.append(f"{net}: vias {len(x['vias'])} -> {len(y['vias'])}")
        for layer in set(x["len"]) | set(y["len"]):
            d = y["len"].get(layer, 0.0) - x["len"].get(layer, 0.0)
            if abs(d) > tol_mil:
                problems.append(f"{net}: {layer} length {d * MIL2MM:+.2f} mm")
    nets = set(a)
    extra = sum(1 for w in final["wires"] if w["net"] in nets and w["type"] is None) + \
        sum(1 for v in final["vias"] if v["net"] in nets and v["type"] is None)
    if extra:
        problems.append(f"{extra} unlocked wire(s)/via(s) on locked nets")
    return {"intact": not problems, "problems": problems}


# ---------------------------------------------------------------------------------------------- which nets

def critical_nets(board, floorplan: dict | None = None, pairs: str = "p2p") -> dict:
    """Pairs from semantic.detect_diff_pairs (floorplan diff_pairs first, then by name). pairs="p2p": only pairs
    whose nets have two pads each (the ones bench scores), "all": multi-drop buses too, "none": no pairs.
    Plus floorplan "critical_nets" (plain nets, routed in stage 1 too)."""
    from .semantic import detect_diff_pairs
    nets = board.nets()
    out_pairs = []
    if pairs != "none":
        for dp in detect_diff_pairs(board):
            multi = len(nets.get(dp["p"], [])) > 2 or len(nets.get(dp["n"], [])) > 2
            if pairs == "all" or not multi:
                out_pairs.append({"p": dp["p"], "n": dp["n"], "multidrop": multi})
    extra = [n for n in (floorplan or {}).get("critical_nets", []) if n in nets]
    names = sorted({x for p in out_pairs for x in (p["p"], p["n"])} | set(extra))
    return {"pairs": out_pairs, "nets": names}


# ---------------------------------------------------------------------------------------------- stage 1

def signal_layers(text: str) -> list:
    pcb = _pcb(_tree(text))
    st = (pcb.kids("structure") or [None])[0]
    out = []
    for lay in (st.kids("layer") if st else []):
        t = lay.kids("type")
        if len(lay.atoms()) > 1 and (not t or len(t[0].atoms()) < 2 or t[0].atoms()[1][0] == "signal"):
            out.append(lay.atoms()[1][0])
    return out


def tries(layers=(), seq: bool = True, seeds=(2, 3)) -> list:
    """Stage-1 tries. With only a few nets Freerouting often finishes in the first pass, where the routing-order
    seed changes nothing; so variety comes from the order of P and N, the costs, and the layers, and from the
    seed only when the context nets make the router rip up and retry:
      base       both nets of every pair routed together, the caller's settings;
      seed<k>    the same with routing-order seed k;
      p-first    P routed and locked, then N routed against it (n-first: the other way round);
      via200     via cost 200 (fewer layer changes);
      dir2.5     Freerouting's own direction cost 2.5 instead of the caller's;
      only-<L>   the critical nets restricted to one signal layer (no vias at all)."""
    from .bench import SEED_KEY
    out = [{"id": "base", "order": None, "params": {}, "use_layer": None}]
    out += [{"id": f"seed{k}", "order": None, "params": {SEED_KEY: str(k)}, "use_layer": None} for k in seeds]
    if seq:
        out += [{"id": "p-first", "order": "p", "params": {}, "use_layer": None},
                {"id": "n-first", "order": "n", "params": {}, "use_layer": None}]
    out += [{"id": "via200", "order": None, "params": {"scoring.via_costs": "200"}, "use_layer": None},
            {"id": "dir2.5", "order": None, "params": {"scoring.default_undesired_direction_trace_cost": "2.5"},
             "use_layer": None}]
    out += [{"id": f"only-{l}", "order": None, "params": {}, "use_layer": [l]} for l in layers]
    return out


def try_cost(pairs: list, nets: list, copper: dict, router: dict) -> dict:
    W = STAGE1_WEIGHTS
    s = copper_summary(copper)
    mm = sum(v for n in nets for v in s.get(n, {"len": {}})["len"].values()) * MIL2MM
    vias = sum(len(s.get(n, {"vias": []})["vias"]) for n in nets)
    diff = 0.0
    for p in pairs:
        diff += W["via_mismatch"] * abs(p["vias_p"] - p["vias_n"]) + W["uncoupled"] * (1 - p["coupling"])
        if not p.get("multidrop"):
            diff += W["skew_over_mm"] * max(0.0, p["skew_mm"] - p["budget_mm"])
    inc = router.get("incomplete")
    bad = W["incomplete"] * (inc if inc is not None else 99) + W["violations"] * max(0, router.get("violations") or 0)
    return {"cost": round(diff + W["vias"] * vias + W["mm"] * mm + bad, 2), "diff": round(diff, 2),
            "vias": vias, "mm": round(mm, 2)}


def _pair_metrics(board_files: dict, ses: str, dsn: str, pairs: list) -> list:
    from .io_easyeda import load_board
    from .semantic import diffpair_analysis
    board = load_board(board_files["board"], ses, board_files.get("floorplan"), dsn, board_files.get("sch"))
    want = {(p["p"], p["n"]): p for p in pairs}
    out = []
    for d in diffpair_analysis(board):
        p = want.get((d["p"], d["n"]))
        if p is None or "skew" not in d:
            continue
        out.append({"p": d["p"], "n": d["n"], "multidrop": p["multidrop"], "skew_mm": round(d["skew"] * MIL2MM, 2),
                    "budget_mm": d["max_skew_mm"], "vias_p": d["vias_p"], "vias_n": d["vias_n"],
                    "coupling": round(d["coupling"], 2)})
    return out


def _stage_result_passes(router):
    """Only proved, completed routing may supply copper to another stage."""
    evidence = router.get("clearance_evidence")
    if (any(type(router.get(k)) is not int or router[k] != 0
            for k in ("exit", "incomplete", "violations"))
            or router.get("killed")
            or not isinstance(evidence, dict) or evidence.get("pass") is not True
            or evidence.get("newCount") != 0
            or evidence.get("outputCount") != router.get("total_violations")):
        return False
    if evidence.get("schema") == CLEARANCE_SCHEMA:
        return evidence.get("hashVerified") is True
    # A real legacy run is admissible only through the shared absolute-zero proof.
    return (evidence.get("schema") is None and evidence.get("hashVerified") is False
            and evidence.get("policy") == "legacy-zero-total"
            and evidence.get("baselineCount") == 0 and evidence.get("outputCount") == 0
            and router.get("pre_existing_violations", 0) == 0)


def _route_stage(exe, dsn_text, d, tag, passes, timeout_s, params):
    from . import bench
    dsn, ses = os.path.join(d, f"{tag}.dsn"), os.path.join(d, f"{tag}.ses")
    with open(dsn, "w", encoding="utf-8", newline="\n") as f:
        f.write(dsn_text)
    if os.path.exists(ses):
        os.remove(ses)
    r = bench.run_router(bench.router_args(exe, dsn, ses, passes, timeout_s, False, params),
                         os.path.join(d, f"{tag}.log"), timeout_s)
    if not os.path.isfile(ses):
        raise RuntimeError(f"stage {tag}: router wrote no session (exit {r['exit']})")
    # Recheck the exact stage files before reading any copper for later injection.
    r = attach_route_evidence(r, dsn, ses)
    if not _stage_result_passes(r):
        error = (r.get("clearance_evidence") or {}).get("error") or "incomplete or abnormal routing process"
        raise RuntimeError(f"stage {tag}: unverified routing cannot supply locked copper: {error}")
    with open(ses, encoding="utf-8", errors="replace") as f:
        return r, f.read(), dsn, ses


def run_try(exe, full_text, sel, t, d, board_files, passes, timeout_s, params, ctx=None) -> dict:
    """One stage-1 try -> {"id", "router", "copper", "pairs", cost...}. ctx: context_pins() result, routed along
    but not kept."""
    p = {**params, **t["params"]}
    ul = t.get("use_layer")
    ctx = ctx or {"nets": [], "pins": {}}

    def restrict(nets):
        return restrict_dsn(full_text, list(nets) + ctx["nets"], ul, ctx["pins"], layer_nets=nets)
    res = {"id": t["id"], "order": t["order"]}
    try:
        if t["order"] in ("p", "n"):
            first = [pr[t["order"]] for pr in sel["pairs"]]
            r1, s1, _, _ = _route_stage(exe, restrict(first), d, f"{t['id']}-a", passes, timeout_s, p)
            c1 = read_copper(s1, set(first))
            text = inject_wiring(restrict(sel["nets"]), c1)
            r, ses_text, dsn, ses = _route_stage(exe, text, d, t["id"], passes, timeout_s, p)
            r["seconds"] = round(r["seconds"] + r1["seconds"], 1)
            if r1.get("incomplete"):
                r["incomplete"] = (r.get("incomplete") or 0) + r1["incomplete"]
        else:
            r, ses_text, dsn, ses = _route_stage(exe, restrict(sel["nets"]), d, t["id"], passes, timeout_s, p)
        res["router"] = r  # Keep exit status, raw counts and the bound evidence for candidate selection.
        res["copper"] = read_copper(ses_text, set(sel["nets"]))
        res["pairs"] = _pair_metrics(board_files, ses, dsn, sel["pairs"])
        res.update(try_cost(res["pairs"], sel["nets"], res["copper"], r))
    except Exception as e:  # noqa: BLE001 - a failed try just loses
        res["error"] = f"{type(e).__name__}: {e}"
        res["cost"] = math.inf
    return res


# ---------------------------------------------------------------------------------------------- both stages

def route_critical_first(exe, dsn_path: str, ses_path: str, log_path: str, board_files: dict, passes: int,
                         timeout_s: int, params: dict | None = None, pairs: str = "p2p", jobs: int = 4,
                         floorplan: dict | None = None, only_tries=None, optimize: bool = False,
                         context_mil: float = CONTEXT_MIL, fallback: bool = True) -> dict:
    """Route `dsn_path` (a prepared DSN) critical nets first. Writes the final session to `ses_path` and the
    stage-2 router log to `log_path`; stage-1 files go to <dir of ses_path>/critical/.

    board_files: {"board", "floorplan", "sch"} of the layout (for pair detection and pair metrics).
    Returns {"router": stage-2 router report (seconds = both stages), "critical": what was locked and how}.
    Falls back to a plain route (critical.fallback) when there is nothing to lock, when no try routes every
    critical connection, or (fallback=True) when stage 2 leaves a connection open or adds a violation.

    Stage 1 also routes the nets with a pad within context_mil of a critical pad (context_pins), and throws
    their copper away: without them the shortest critical routes box in neighbouring pins (on RC4 the USB pair
    left SWDIO, SWCLK, VCORE and three plane fanouts unrouted)."""
    from . import bench
    from .io_easyeda import load_board
    params = dict(params or {})
    t0 = time.time()
    with open(dsn_path, encoding="utf-8", errors="replace") as f:
        full = f.read()
    board = load_board(board_files["board"], None, board_files.get("floorplan"), dsn_path, board_files.get("sch"))
    sel = critical_nets(board, floorplan, pairs)
    have = set(dsn_nets(full))
    sel["nets"] = [n for n in sel["nets"] if n in have]
    sel["pairs"] = [p for p in sel["pairs"] if p["p"] in have and p["n"] in have]
    info = {"pairs_mode": pairs, "nets": sel["nets"], "pairs": [f"{p['p']}/{p['n']}" for p in sel["pairs"]],
            "tries": [], "chosen": None, "fallback": None}
    d = os.path.join(os.path.dirname(os.path.abspath(ses_path)), "critical")
    os.makedirs(d, exist_ok=True)
    locked = None
    if not sel["nets"]:
        info["fallback"] = "no critical nets"
    else:
        ctx = context_pins(full, sel["nets"], context_mil)
        info["context"] = {"radius_mil": context_mil, **ctx}
        ts = tries(signal_layers(full), bool(sel["pairs"]), (2, 3) if ctx["nets"] or ctx["pins"] else ())
        if only_tries:
            ts = [t for t in ts if t["id"] in only_tries]
        budget = max(30, min(120, int(timeout_s)))
        with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(ts)))) as ex:
            done = list(ex.map(lambda t: run_try(exe, full, sel, t, d, board_files, passes, budget, params, ctx), ts))
        info["tries"] = [{k: v for k, v in r.items() if k != "copper"} for r in done]
        ok = [r for r in done if "error" not in r and _stage_result_passes(r["router"])]
        if not ok:
            info["fallback"] = "no stage-1 try passed connectivity and clearance evidence gates"
        else:
            best = min(ok, key=lambda r: (r["cost"], r["id"]))
            info["chosen"] = best["id"]
            info["stage1"] = {k: best[k] for k in ("cost", "diff", "vias", "mm", "pairs")}
            locked = {"wires": best["copper"]["wires"], "vias": best["copper"]["vias"]}
    info["stage1_seconds"] = round(time.time() - t0, 1)
    text = inject_wiring(full, locked) if locked else full
    stage2_dsn = os.path.join(d, "stage2.dsn")
    with open(stage2_dsn, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    if os.path.exists(ses_path):
        os.remove(ses_path)
    router = bench.run_router(bench.router_args(exe, stage2_dsn, ses_path, passes, timeout_s, optimize, params),
                              log_path, timeout_s)
    router["stage2_seconds"] = router["seconds"]
    if locked and os.path.isfile(ses_path):
        with open(ses_path, encoding="utf-8", errors="replace") as f:
            final = read_copper(f.read(), set(sel["nets"]))
        info.update(check_intact(locked, final))
        info["locked"] = {"wires": len(locked["wires"]), "vias": len(locked["vias"])}
    if locked and fallback and (not os.path.isfile(ses_path) or not _stage_result_passes(router)):
        # the locked routes cost routability: keep the gate, route once more without them
        info["fallback"] = (f"stage 2 failed its routing/evidence gate: {router.get('incomplete')} unrouted / "
                            f"{router.get('violations')} new violations / exit {router.get('exit')}; "
                            "routed again without locks")
        info["stage2_failed"] = {k: router.get(k) for k in ("incomplete", "violations", "seconds")}
        info["intact"] = None
        os.replace(log_path, os.path.join(d, "stage2-failed.log"))
        if os.path.exists(ses_path):
            os.replace(ses_path, os.path.join(d, "stage2-failed.ses"))
        failed_evidence = os.path.join(d, "stage2-failed.ses.violations.json")
        if os.path.exists(ses_path + ".violations.json"):
            os.replace(ses_path + ".violations.json", failed_evidence)
        elif os.path.exists(failed_evidence):
            os.remove(failed_evidence)  # Do not leave a prior attempt's proof beside this archive.
        router = bench.run_router(bench.router_args(exe, dsn_path, ses_path, passes, timeout_s, optimize, params),
                                  log_path, timeout_s)
        router["stage2_seconds"] = router["seconds"]
    router["seconds"] = round(time.time() - t0, 1)
    return {"router": router, "critical": info}
