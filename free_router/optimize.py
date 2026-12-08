"""Placement optimisation loop (roadmap step 2b): search, screen, verify with the detailed router.

    free-router optimize --case rc4 --out runs/opt-rc4                       # a frozen bench fixture
    free-router optimize --work <pcb_work> --dsn-prep <dsn_prep.py> --out ... # a live pcb-flow work dir
    free-router verify   --case rc4 --moves a.json b.json --out ...          # only stage 3, for given move sets

Stages (the step 2a calibration decides the split, docs/roadmap.md):

1. **Search** (milliseconds per step): simulated annealing on the fast proxy 0.05 * MST mm + 0.3 * air-wire
   crossings, which ranks Freerouting results almost as well as the full estimate (Spearman 0.78 / 0.83 against
   0.79 / 0.83 on RC4 / H723). Several independent chains run in parallel processes. Moves: pull a part toward
   what it connects to, rotate in place, swap two same-footprint parts, shift, and move or rotate an IC together
   with its decoupling caps / crystal as a rigid group. Electrical relations are guards, not costs: a decap may
   not get farther from its IC pin than max(limit, now), likewise crystal and load caps, and the series parts of a
   differential pair may not drift apart. Bodies keep the floorplan clearance. Each chain's best state is pruned:
   moved parts go back to their original pose wherever that costs (almost) nothing, so the result is a short list
   of moves an agent can apply.
2. **Screen** (about a second per candidate): the analyser's pre-route estimate `route_cost` (global route +
   crossings) for every distinct candidate (and the analyser's own move bundle); the best few go on.
3. **Verify** (about a minute per route): Freerouting 2.6 with several routing-order seeds for the base and each
   finalist, scored like `bench`. A finalist wins only if its mean routed score beats the base by more than the
   tie margin (seed noise; 5 points by default), the gate holds, and the full score (with the diff-pair part) is
   not worse beyond the margin. Otherwise the report says that nothing beat the base.
"""
from __future__ import annotations

import copy
import json
import math
import os
import shutil
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np

from . import bench, calib
from . import constraints as cons
from . import history as hist
from .analyze import DEFAULTS as AN_DEFAULTS, analyze
from .congestion import Grid
from .io_easyeda import find_inputs, load_board
from .placement import find_legal_near, legal, transformed, with_moves
from .escape import outward, side_of
from .semantic import crystal_analysis, decap_analysis, decap_target, detect_diff_pairs, gnd_nets, series_parts
from .whatif import ProxyModel

MIL2MM = 0.0254

OPTS = {
    "iters": 4000,          # annealing steps per chain
    "chains": 8,            # independent chains (one process each)
    "t0": 1.0,              # start / end temperature, in score points
    "t1": 0.02,
    "w_mm": 0.05,           # proxy weights (score points per MST mm / per crossing), as in analyze.ROUTE_COST_WEIGHTS
    "w_cross": 0.3,
    "w_constraint": 0.01,   # per mil of accepted-constraint violation (a term may never get worse; fixing pays)
    "prune_eps": 0.3,       # keep a moved part at its original pose if that costs at most this much
    "finalists": 2,         # candidates of each search kind (free / limited) routed with Freerouting
    "max_moves": 8,         # move limit of the limited chains (0: no limited chains)
    "min_gain": 3.0,
    "ovf_rel": 0.25,        # congestion risk: first-pass global overflow above base by > max(ovf_abs, ovf_rel * base)
    "ovf_abs": 5.0,        # a search candidate is routed only if its estimate beats the base by this much
    "seeds": 4,             # routing-order seeds per routed layout
    "tie": 5.0,             # routed-score differences below this are noise (step 2a)
    "jobs": 8,              # parallel Freerouting runs
    "move_connectors": False,
    "move_ui": False,       # keys, LEDs, holes, test points stay where they are unless this is set
    "with_bundle": True,    # also screen and verify the analyser's own move bundle
}
# proposal mix: kind -> probability
MIX = {"pull": 0.35, "rotate": 0.15, "swap": 0.1, "shift": 0.25, "group": 0.15}
# offsets (mil) tried for a rigid group move, nearest first
_GROUP_OFFSETS = sorted(((x, y) for x in range(-80, 81, 20) for y in range(-80, 81, 20)),
                        key=lambda p: (math.hypot(*p), p))


# ---------------------------------------------------------------------------------------------- inputs

def snapshot(files: dict, dst: str) -> str:
    """Copy one layout's inputs into a fixture-like directory (board.json, floorplan.json, route_raw.dsn, sch.json)."""
    os.makedirs(dst, exist_ok=True)
    for key, name in (("board", "board.json"), ("floorplan", "floorplan.json"), ("dsn", "route_raw.dsn"),
                      ("sch", "sch.json")):
        if files.get(key):
            shutil.copy2(files[key], os.path.join(dst, name))
    for need in ("board.json", "route_raw.dsn"):
        if not os.path.isfile(os.path.join(dst, need)):
            raise FileNotFoundError(f"{need} missing (needed to write and route moved layouts)")
    return dst


def work_files(work: str) -> dict:
    """pcb-flow work dir -> input paths; the raw DSN export is what dsn_prep turns into a routable DSN."""
    f = find_inputs(work)
    raw = [os.path.join(d, "route_raw.dsn") for d in (work, os.path.join(work, "work"))]
    f["dsn"] = next((p for p in raw if os.path.isfile(p)), None)
    return f


def load_fixture(d: str):
    sch = os.path.join(d, "sch.json")
    fp = os.path.join(d, "floorplan.json")
    return load_board(os.path.join(d, "board.json"), None, fp if os.path.isfile(fp) else None,
                      os.path.join(d, "route_raw.dsn"), sch if os.path.isfile(sch) else None)


# ---------------------------------------------------------------------------------------------- guards

def _pad(board, ref, num):
    for p in board.comps[ref].pads:
        if p.num == num:
            return p
    return None


def _gdist(board, g) -> float:
    """Distance of one guard: pad-pad, pad to nearest pad of a part, or part centre to part centre."""
    a, b = g["a"], g["b"]
    if a[1] is None and b[1] is None:
        ca, cb = board.comps[a[0]], board.comps[b[0]]
        return math.hypot(ca.x - cb.x, ca.y - cb.y)
    pa = _pad(board, *a)
    if b[1] is None:
        return min(math.hypot(pa.x - q.x, pa.y - q.y) for q in board.comps[b[0]].pads)
    pb = _pad(board, *b)
    return math.hypot(pa.x - pb.x, pa.y - pb.y)


def guards(board, cfg: dict | None = None) -> list:
    """Electrical relations the search must not loosen: [{"a": (ref, pad|None), "b": ..., "max": mil, "why"}].
    Limit = max(rule limit, distance now), so the current layout always passes."""
    cfg = {**AN_DEFAULTS, **(board.source.get("spec", {}).get("analysis", {})), **(cfg or {})}
    out = []
    for r in decap_analysis(board, None, cfg["decap_max"], owners=cfg.get("decap_owner"),
                            ignore=set(cfg.get("decap_ignore", ()))):
        pw = next(p for p in board.comps[r["cap"]].pads if p.net == r["net"])
        ic, _, num = r["ic_pin"].partition(".")
        out.append({"a": (r["cap"], pw.num), "b": (ic, num), "max": max(r["limit"], r["dist"]) + 1.0,
                    "why": f"decap {r['cap']} -> {r['ic_pin']}"})
    for r in crystal_analysis(board, cfg["xtal_max"]):
        p = next(p for p in board.comps[r["xtal"]].pads if p.net == r["net"])
        ic, _, num = r["ic_pin"].partition(".")
        out.append({"a": (r["xtal"], p.num), "b": (ic, num), "max": max(cfg["xtal_max"], r["dist"]) + 1.0,
                    "why": f"crystal {r['xtal']} -> {r['ic_pin']}"})
        for cap, d in r["load_caps"]:
            out.append({"a": (r["xtal"], p.num), "b": (cap, None), "max": max(150.0, d) + 1.0,
                        "why": f"load cap {cap} -> {r['xtal']}"})
    for dp in detect_diff_pairs(board):
        sp = [c for c, _, _ in series_parts(board, dp["p"])]
        sn = [c for c, _, _ in series_parts(board, dp["n"])]
        for c in sp:
            if sn:
                o = min(sn, key=lambda q: math.hypot(q.x - c.x, q.y - c.y))
                d = math.hypot(o.x - c.x, o.y - c.y)
                out.append({"a": (c.ref, None), "b": (o.ref, None), "max": max(150.0, d) + 1.0,
                            "why": f"series parts of {dp['p']} / {dp['n']}"})
    # protection parts (TVS / ESD diodes) stay near the connector pin they protect
    gnds = gnd_nets(board)
    conn_pads: dict = {}
    for c in board.comps.values():
        if c.is_connector:
            for p in c.pads:
                if p.net and p.net not in gnds:
                    conn_pads.setdefault(p.net, []).append(p)
    for c in board.comps.values():
        if c.ref.upper().startswith("D") and not _is_ui(c) and not c.is_connector:
            best = None
            for p in c.pads:
                for q in conn_pads.get(p.net, ()):
                    d = math.hypot(p.x - q.x, p.y - q.y)
                    if best is None or d < best[0]:
                        best = (d, p, q)
            if best:
                d, p, q = best
                out.append({"a": (c.ref, p.num), "b": (q.comp, q.num), "max": max(300.0, d) + 1.0,
                            "why": f"protection {c.ref} -> {q.key}"})
    # inductors of switching regulators: short loop to the IC pin they hang on
    nets = board.nets()
    for c in board.comps.values():
        if not (c.ref.upper().startswith("L") or "IND" in c.fp.upper()) or len(c.pads) != 2:
            continue
        for p in c.pads:
            ics = [q for q in nets.get(p.net, []) if q.comp != c.ref and board.comps[q.comp].is_ic]
            if p.net in gnds or not ics:
                continue
            q = min(ics, key=lambda q: math.hypot(p.x - q.x, p.y - q.y))
            d = math.hypot(p.x - q.x, p.y - q.y)
            out.append({"a": (c.ref, p.num), "b": (q.comp, q.num), "max": max(150.0, d) + 1.0,
                        "why": f"inductor {c.ref} -> {q.key}"})
    # drop duplicates (same pair of ends)
    seen, uniq = set(), []
    for g in out:
        k = (g["a"], g["b"])
        if k not in seen:
            seen.add(k)
            uniq.append(g)
    return uniq


_UI_WORDS = ("KEY", "SWITCH", "BUTTON", "LED", "BUZZER", "SPEAKER", "MIC", "HOLE", "MOUNT", "FIDUCIAL", "TESTPOINT")


def _is_ui(c) -> bool:
    """Parts whose place is set by the enclosure or the user, not by routing: keys, LEDs, holes, test points."""
    fp, ref = c.fp.upper(), c.ref.upper()
    return any(w in fp for w in _UI_WORDS) or ref.startswith(("SW", "LED", "TP", "MH", "H", "FID", "BZ"))


def locked_parts(board, opts: dict) -> list:
    """Parts the search leaves alone besides the floorplan's fixed ones."""
    spec = (board.source.get("spec", {}) or {}).get("optimize", {})
    lock = set(opts.get("lock") or ()) | set(spec.get("lock") or ())
    for r, c in board.comps.items():
        if (not opts.get("move_ui") and _is_ui(c)) or (not opts.get("move_connectors") and c.is_connector):
            lock.add(r)
    return sorted((lock - set(spec.get("free") or ())) & set(board.comps))


def guard_index(gs: list) -> dict:
    idx: dict = {}
    for i, g in enumerate(gs):
        idx.setdefault(g["a"][0], []).append(i)
        idx.setdefault(g["b"][0], []).append(i)
    return idx


def guard_violations(board, gs, idx, refs) -> list:
    out = []
    for i in sorted({i for r in refs for i in idx.get(r, ())}):
        d = _gdist(board, gs[i])
        if d > gs[i]["max"]:
            out.append((gs[i]["why"], round(d - gs[i]["max"], 1)))
    return out


# ---------------------------------------------------------------------------------------------- groups

def ic_groups(board, gs) -> dict:
    """IC -> its decaps and crystal cluster (from the guards), for rigid group moves."""
    grp: dict = {}
    for g in gs:
        a, b = g["a"][0], g["b"][0]
        if g["why"].startswith("decap"):
            grp.setdefault(b, set()).add(a)
        elif g["why"].startswith("crystal"):
            grp.setdefault(b, set()).add(a)
    for g in gs:  # load caps travel with their crystal's IC
        if g["why"].startswith("load cap"):
            x, cap = g["a"][0], g["b"][0]
            for ic, mem in grp.items():
                if x in mem:
                    mem.add(cap)
    return {ic: sorted(m) for ic, m in grp.items() if ic in board.comps}


# ---------------------------------------------------------------------------------------------- search

class Search:
    """One annealing chain over the proxy cost."""

    def __init__(self, board, opts: dict, seed: int, gs=None):
        self.o = {**OPTS, **(opts or {})}
        self.rng = np.random.default_rng(seed)
        self.base = board
        self.b = board
        self.grid = Grid.for_board(board, AN_DEFAULTS["cell"])
        self.margin = float(board.source.get("spec", {}).get("clearance", 8.0))
        self.gs = guards(board) if gs is None else gs
        self.gi = guard_index(self.gs)
        self.groups = ic_groups(board, self.gs)
        self.locked = locked_parts(board, self.o)
        lock = set(self.locked)
        self.movable = sorted(r for r, c in board.comps.items() if not c.fixed and r not in lock)
        self.mov_set = set(self.movable)
        by_fp: dict = {}
        for r in self.movable:
            c = board.comps[r]
            by_fp.setdefault((c.fp, c.side), []).append(r)
        self.swap_groups = [g for g in by_fp.values() if len(g) >= 2]
        self.cwarn: list = []
        cs = cons.load(board, self.cwarn)
        self.cidx = cons.index(board, cs, self.cwarn) if cs else None
        self.pm = ProxyModel(board, self.grid)
        self.pen = self.cidx.penalty(board) if self.cidx is not None else 0.0
        self.cost = self._proxy_cost(self.pm.base) + self.o["w_constraint"] * self.pen
        # a move-limited chain: at most this many parts away from their original pose
        self.max_moved = self.o.get("max_moved")
        self.moved: set = set()
        self.mix = dict(MIX) if self.max_moved is None else {**MIX, "restore": 0.15}
        if self.cidx is not None and any(c["type"] == "near" for c in cs):
            self.mix["near"] = 0.15  # accepted near rules: put violators next to their pin
        tot = sum(self.mix.values())
        self.mix = {k: v / tot for k, v in self.mix.items()}
        self.stats = {k: [0, 0] for k in self.mix}  # kind -> [proposed, accepted]

    def _proxy_cost(self, m) -> float:
        return self.o["w_mm"] * m["mst_mm"] + self.o["w_cross"] * m["crossings"]

    # ---- proposals ---------------------------------------------------------------------------
    def _legal_at(self, c, tx, ty, rots, radius):
        nc, _ = find_legal_near(self.b, c, tx, ty, rots, step=10.0, radius=radius, margin=self.margin)
        return nc

    def _pull(self):
        ref = self.movable[int(self.rng.integers(len(self.movable)))]
        c = self.b.comps[ref]
        own, other = [], []
        for p in c.pads:
            pads = self.pm.nets.get(p.net)
            if pads:
                own.append((p.x, p.y))
                other += [(q.x, q.y) for q in pads if q.comp != ref]
        if not other:
            return None
        ox, oy = np.median(np.asarray(other), axis=0)
        mx, my = np.mean(np.asarray(own), axis=0)
        f = self.rng.uniform(0.3, 1.0)
        tx, ty = c.x + f * (ox - mx), c.y + f * (oy - my)
        rots = [c.rot] if self.rng.uniform() < 0.7 else [(c.rot + 90 * int(self.rng.integers(1, 4))) % 360]
        nc = self._legal_at(c, tx, ty, rots, 150.0)
        return [nc] if nc is not None else None

    def _rotate(self):
        ref = self.movable[int(self.rng.integers(len(self.movable)))]
        c = self.b.comps[ref]
        nc = self._legal_at(c, c.x, c.y, [(c.rot + 90 * int(self.rng.integers(1, 4))) % 360], 60.0)
        return [nc] if nc is not None else None

    def _shift(self, temp_frac):
        ref = self.movable[int(self.rng.integers(len(self.movable)))]
        c = self.b.comps[ref]
        r = 40.0 + 260.0 * temp_frac
        a = self.rng.uniform(0, 2 * math.pi)
        nc = self._legal_at(c, c.x + r * math.cos(a), c.y + r * math.sin(a), [c.rot], 60.0)
        return [nc] if nc is not None else None

    def _swap(self):
        if not self.swap_groups:
            return None
        g = self.swap_groups[int(self.rng.integers(len(self.swap_groups)))]
        a, b = self.rng.choice(g, size=2, replace=False)
        ca, cb = self.b.comps[a], self.b.comps[b]
        return [transformed(ca, cb.x, cb.y, cb.rot), transformed(cb, ca.x, ca.y, ca.rot)]

    def _group(self, temp_frac):
        ics = [ic for ic in self.groups if ic in self.mov_set]
        if not ics:
            return None
        ic = ics[int(self.rng.integers(len(ics)))]
        members = [ic] + [m for m in self.groups[ic] if m in self.mov_set]
        c0 = self.b.comps[ic]
        if self.rng.uniform() < 0.4:
            dr, dx, dy = 90 * int(self.rng.integers(1, 4)), 0.0, 0.0
        else:
            r = 40.0 + 200.0 * temp_frac
            a = self.rng.uniform(0, 2 * math.pi)
            dr, dx, dy = 0, r * math.cos(a), r * math.sin(a)
        ca, sa = round(math.cos(math.radians(dr)), 12), round(math.sin(math.radians(dr)), 12)
        rel = []
        for m in members:
            c = self.b.comps[m]
            vx, vy = c.x - c0.x, c.y - c0.y
            rel.append((c, vx * ca - vy * sa, vx * sa + vy * ca, (c.rot + dr) % 360))
        # the group moves rigidly: search a small spiral of offsets for a spot where every member is legal
        for ox, oy in _GROUP_OFFSETS:
            out = [transformed(c, c0.x + dx + ox + rx, c0.y + dy + oy + ry, r) for c, rx, ry, r in rel]
            nb = copy.copy(self.b)
            nb.comps = dict(self.b.comps)
            for c in out:
                nb.comps[c.ref] = c
            if all(legal(nb, c, self.margin)[0] for c in out):
                return out
        return None

    def _near_fix(self):
        """Put a part that violates an accepted `near` rule next to its target pin (the analyser's decap placement,
        legalised with the floorplan clearance). Its nets are often planes, so `pull` cannot get it there."""
        vs = [v for v in self.cidx.check(self.b)
              if v["type"] == "near" and v.get("target_pad") and v["constraint"]["ref"] in self.mov_set]
        if not vs:
            return None
        v = vs[int(self.rng.integers(len(vs)))]
        c = self.b.comps[v["constraint"]["ref"]]
        tref, _, num = v["target_pad"].partition(".")
        pad = _pad(self.b, tref, num)
        if pad is None:
            return None
        if c.is_two_pin:
            t, _ = decap_target(self.b, c, pad)
            if t is None:
                return None
            nc = self._legal_at(c, t.x, t.y, [t.rot, (t.rot + 180) % 360], 120.0)
        else:
            ox, oy = outward(side_of(self.b.comps[tref], pad))
            off = max(pad.w, pad.h) / 2 + 25 + max(c.bbox[2] - c.bbox[0], c.bbox[3] - c.bbox[1]) / 2
            nc = self._legal_at(c, pad.x + ox * off, pad.y + oy * off, [c.rot, (c.rot + 90) % 360], 200.0)
        return [nc] if nc is not None else None

    def _restore(self):
        """Put a moved part back where it was (lets a move-limited chain trade one moved part for another)."""
        moved = sorted(self.moved)
        if not moved:
            return None
        return [self.base.comps[moved[int(self.rng.integers(len(moved)))]]]

    def propose(self, temp_frac):
        mix = self.mix
        kinds = list(mix)
        kind = kinds[int(self.rng.choice(len(kinds), p=np.asarray([mix[k] for k in kinds])))]
        f = {"pull": self._pull, "rotate": self._rotate, "swap": self._swap, "restore": self._restore,
             "near": self._near_fix,
             "shift": lambda: self._shift(temp_frac), "group": lambda: self._group(temp_frac)}[kind]
        return kind, f()

    def _is_moved(self, c) -> bool:
        c0 = self.base.comps[c.ref]
        return abs(c.x - c0.x) > 0.05 or abs(c.y - c0.y) > 0.05 or abs((c.rot - c0.rot) % 360) > 0.05

    # ---- legality / guards ------------------------------------------------------------------
    def check(self, comps) -> tuple:
        """(ok, board_after) for replacing these comps on the current board."""
        nb = copy.copy(self.b)
        nb.comps = dict(self.b.comps)
        for c in comps:
            nb.comps[c.ref] = c
        for c in comps:
            if not legal(nb, c, self.margin)[0]:
                return False, None
        if guard_violations(nb, self.gs, self.gi, [c.ref for c in comps]):
            return False, None
        if self.max_moved is not None:
            moved = (self.moved - {c.ref for c in comps}) | {c.ref for c in comps if self._is_moved(c)}
            if len(moved) > self.max_moved:
                return False, None
        # accepted constraints (floorplan "constraints"): no term may get worse, as in the analyser's filter
        if self.cidx is not None and self.cidx.worsened(self.b, nb, [c.ref for c in comps]):
            return False, None
        return True, nb

    def delta(self, comps, nb) -> tuple:
        """(cost change, proxy metrics after) of replacing comps; nb is the board after (from check)."""
        ev = self.pm.evaluate([{"ref": c.ref, "x": c.x, "y": c.y, "rot": c.rot} for c in comps])
        d = self._proxy_cost(ev["after"]) - self._proxy_cost(self.pm.base)
        if self.cidx is not None:
            d += self.o["w_constraint"] * self.cidx.delta(self.b, nb, [c.ref for c in comps])
        return d, ev["after"]

    def accept(self, nb, after):
        self.b = nb
        self.moved = {r for r, c in nb.comps.items() if r in self.mov_set and self._is_moved(c)}
        self.pm = ProxyModel(nb, self.grid)
        self.pen = self.cidx.penalty(nb) if self.cidx is not None else 0.0
        self.cost = self._proxy_cost(self.pm.base) + self.o["w_constraint"] * self.pen

    # ---- run ---------------------------------------------------------------------------------
    def run(self) -> dict:
        o = self.o
        n = o["iters"]
        best_cost, best = self.cost, dict(self.b.comps)
        start = self.cost
        for i in range(n):
            frac = 1.0 - i / max(1, n - 1)
            temp = o["t0"] * (o["t1"] / o["t0"]) ** (i / max(1, n - 1))
            kind, comps = self.propose(frac)
            self.stats[kind][0] += 1
            if not comps:
                continue
            ok, nb = self.check(comps)
            if not ok:
                continue
            d, after = self.delta(comps, nb)
            if d <= 0 or self.rng.uniform() < math.exp(-d / temp):
                self.accept(nb, after)
                self.stats[kind][1] += 1
                if self.cost < best_cost - 1e-9:
                    best_cost, best = self.cost, dict(self.b.comps)
        nb = copy.copy(self.base)
        nb.comps = best
        self.accept(nb, None)
        return {"start": round(start, 2), "best": round(best_cost, 2), "stats": self.stats}


def poses(board, base) -> dict:
    """{ref: (x, y, rot)} of the parts whose pose differs from base."""
    out = {}
    for r, c in board.comps.items():
        c0 = base.comps[r]
        if abs(c.x - c0.x) > 0.05 or abs(c.y - c0.y) > 0.05 or abs((c.rot - c0.rot) % 360) > 0.05:
            out[r] = (round(c.x, 2), round(c.y, 2), round(c.rot % 360, 2))
    return out


def prune(s: Search, eps: float, max_moves: int | None = None) -> dict:
    """Send moved parts back to their original pose, cheapest first, while it costs at most eps each (or, above
    max_moves moved parts, whatever it costs) and stays legal and within the guards. Works on s.b in place."""
    base = s.base
    while True:
        moved = poses(s.b, base)
        trials = []
        for r in moved:
            ok, nb = s.check([base.comps[r]])
            if not ok:
                continue
            d, after = s.delta([base.comps[r]], nb)
            trials.append((d, r, nb, after))
        if not trials:
            break
        d, r, nb, after = min(trials, key=lambda t: t[0])
        if d <= eps or (max_moves is not None and len(moved) > max_moves):
            s.accept(nb, after)
        else:
            break
    return poses(s.b, base)


def _chain(args) -> dict:
    """Process worker: one chain on a fixture directory."""
    fixture, opts, seed, max_moved = args
    t0 = time.time()
    board = load_fixture(fixture)
    s = Search(board, {**opts, "max_moved": max_moved}, seed)
    res = s.run()
    full = poses(s.b, board)
    res["best_moved"] = len(full)
    pr = prune(s, s.o["prune_eps"])
    res.update({"constraint_mil": round(s.pen, 1), "seed": seed, "max_moved": max_moved, "cost": round(s.cost, 2), "moves": pr, "seconds": round(time.time() - t0, 1),
                "guards": len(s.gs), "movable": len(s.movable)})
    return res


# ---------------------------------------------------------------------------------------------- candidates

def moves_list(mv: dict) -> list:
    return [{"ref": r, "x": p[0], "y": p[1], "rot": p[2]} for r, p in sorted(mv.items())]


def write_candidate(geo: calib.FixtureGeometry, base, moves: list, dst: str) -> None:
    nb = with_moves(base, moves)
    mv = {m["ref"]: ((nb.comps[m["ref"]].rot - base.comps[m["ref"]].rot) % 360, base.comps[m["ref"]], nb.comps[m["ref"]])
          for m in moves}
    geo.write(dst, mv, nb)


def _key(moves: list):
    return tuple((m["ref"], round(m["x"]), round(m["y"]), round(m["rot"]) % 360) for m in moves)


def _estimate(d):
    return calib.estimate(d)


# ---------------------------------------------------------------------------------------------- routing

def route_all(cfg, case, cands: list, out_dir: str, seeds: int, jobs: int, params: dict, progress=None) -> None:
    """Route every candidate ({"id", "dir"}) with `seeds` routing-order seeds; results into cand["routes"]."""
    exe = bench.find_router()
    tasks = [(c, s) for c in cands for s in range(1, seeds + 1)]
    for c in cands:
        c["routes"] = []
    done = [0]

    def one(t):
        c, s = t
        r = calib.route_one(cfg, case, c, s, exe, params, out_dir)
        row = calib._route_row(r)
        c["routes"].append(row)
        done[0] += 1
        if progress:
            sc = row.get("score_route")
            progress(f"[{done[0]}/{len(tasks)}] {c['id']} s{s}: "
                     + (f"route {sc:.1f}" if sc is not None else str(row.get("error"))))
        return r

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        raw = list(ex.map(one, tasks))
    by = {}
    for (c, _), r in zip(tasks, raw):
        by.setdefault(c["id"], []).append(r)
    for c in cands:
        c["actual"] = calib._actual(by[c["id"]])


def decide(base: dict, cands: list, tie: float, w_con: float = OPTS["w_constraint"], con_min: float = 100.0) -> dict:
    """Pick the winner among routed candidates, or none. Lower scores are better.

    With accepted constraints (constraint_mil on base and candidates): more violation rejects; a candidate that
    routes within the noise of the base but cuts the violation by at least con_min mil also counts as better.
    Winners rank by routed-score change + w_con * violation change."""
    b = base["actual"]
    con0 = base.get("constraint_mil")
    rows = []
    for c in cands:
        a = c["actual"]
        if "score_route" not in a or "score_route" not in b:
            rows.append({"id": c["id"], "verdict": "error"})
            continue
        d_route = round(a["score_route"] - b["score_route"], 2)
        d_full = round(a["score"] - b["score"], 2)
        d_con = round(c["constraint_mil"] - con0, 1) if con0 is not None and c.get("constraint_mil") is not None else 0.0
        reasons = []
        if d_con > 1.0:
            reasons.append(f"accepted constraints violated by {d_con:g} mil more")
        if c.get("illegal"):
            reasons.append(f"overlaps or leaves the board: {c['illegal']}")
        if a["gate_rate"] < b["gate_rate"]:
            reasons.append(f"gate {a['gate_rate']} < base {b['gate_rate']}")
        if a.get("pre_existing", 0) > b.get("pre_existing", 0):
            reasons.append(f"clearance conflicts before routing {a['pre_existing']} > base {b['pre_existing']}")
        if reasons:
            v = "rejected"
        elif d_route >= tie:
            v = "worse"
        elif d_route > -tie:
            v = "better" if d_con <= -con_min else "tie"
        elif d_full > tie:  # routes better, but the diff-pair part got worse
            v = "rejected"
            reasons.append(f"full score (with diff pairs) worse by {d_full}")
        else:
            v = "better"
        rows.append({"id": c["id"], "verdict": v, "d_score_route": d_route, "d_score": d_full, "d_constraint_mil": d_con,
                     "rank": round(d_route + w_con * d_con, 2), "reasons": reasons})
    better = [r for r in rows if r["verdict"] == "better"]
    win = min(better, key=lambda r: r["rank"])["id"] if better else None
    return {"winner": win, "rows": rows, "tie": tie}


# ---------------------------------------------------------------------------------------------- driver

def _router_case(case: dict | None) -> dict:
    case = dict(case or {})
    case.setdefault("timeout_s", 300)
    case.setdefault("passes", 30)
    return case


def run(cfg: dict, files: dict, out_dir: str, opts: dict | None = None, case: dict | None = None,
        params: dict | None = None, progress=None) -> dict:
    """Full loop on one layout. files: {"board", "floorplan", "dsn" (raw DSN), "sch"}."""
    o = {**OPTS, **(opts or {})}
    say = progress or (lambda s: None)
    t0 = time.time()
    os.makedirs(out_dir, exist_ok=True)
    base_dir = snapshot(files, os.path.join(out_dir, "base"))
    base = load_fixture(base_dir)
    geo = calib.FixtureGeometry(base_dir)
    unmatched = sum(1 for r in geo.pin_ref if r is None)
    gs = guards(base)
    locked = locked_parts(base, o)
    say(f"{len(gs)} guards; locked besides fixed parts: {', '.join(locked) or 'none'}")
    doc = {"meta": {"locked": locked, "tool": "free-router optimize", "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "inputs": files,
                    "opts": o, "params": {**calib.DEFAULT_PARAMS, **(params or {})}, "dsn_pins_unmatched": unmatched,
                    "guards": [{**g, "a": list(g["a"]), "b": list(g["b"])} for g in gs]}}

    # 1. search
    # half the chains may move any number of parts (how good can it get?), half at most max_moves parts (an edit
    # an agent or a person would actually make)
    small = o["chains"] // 2 if o["max_moves"] else 0
    jobs = [(base_dir, o, 1000 + k, o["max_moves"] if k < small else None) for k in range(o["chains"])]
    say(f"search: {o['chains']} chains x {o['iters']} steps ({small} limited to {o['max_moves']} moved parts)")
    with ProcessPoolExecutor(max_workers=max(1, min(o["chains"], os.cpu_count() or 1))) as ex:
        chains = list(ex.map(_chain, jobs))
    for ch in chains:
        say(f"  chain {ch['seed']}{' (<= %d)' % ch['max_moved'] if ch['max_moved'] else ''}: proxy {ch['start']} -> "
            f"{ch['best']} ({ch['best_moved']} parts moved), pruned {ch['cost']} with {len(ch['moves'])} moves, "
            f"{ch['seconds']} s")
    doc["chains"] = [{k: v for k, v in ch.items() if k != "moves"} | {"moves": moves_list(ch["moves"])} for ch in chains]

    # 2. screen
    cands, seen = [], set()
    for ch in chains:
        mv = moves_list(ch["moves"])
        if mv and _key(mv) not in seen:
            seen.add(_key(mv))
            src = "search-small" if ch["max_moved"] else "search"
            cands.append({"id": f"{'small' if ch['max_moved'] else 'free'}{ch['seed']}", "source": src, "moves": mv,
                          "proxy": ch["cost"]})
    if o["with_bundle"]:
        rep = analyze(base, {"engine": "global"})
        bm = [{"ref": m["ref"], "x": m["x"], "y": m["y"], "rot": m["rot"]} for m in rep["bundle"].get("moves") or []]
        if bm and _key(bm) not in seen:
            cands.append({"id": "bundle", "source": "analyser bundle", "moves": bm})
    for c in cands:
        c["dir"] = os.path.join(out_dir, "cands", c["id"])
        write_candidate(geo, base, c["moves"], c["dir"])
    say(f"screen: {len(cands)} candidates + base with the global router")
    dirs = [base_dir] + [c["dir"] for c in cands]
    with ProcessPoolExecutor(max_workers=max(1, min(len(dirs), os.cpu_count() or 1))) as ex:
        ests = list(ex.map(_estimate, dirs))
    base_row = {"id": "base", "source": "base", "moves": [], "dir": base_dir, "estimate": ests[0]}
    constraint_mil(base, [base_row] + cands)
    w = o["w_constraint"]
    for c, e in zip(cands, ests[1:]):
        c["estimate"] = e
        c["d_est"] = round((e["est_score"] or 0) - (ests[0]["est_score"] or 0), 1)
        # what the search optimised: the estimate plus the accepted-constraint violation
        c["d_screen"] = round(c["d_est"] + w * ((c.get("constraint_mil") or 0) - (base_row.get("constraint_mil") or 0)), 1)
        # route_cost cannot see congestion (squeezing shortens the wire); first-pass global-route overflow can, but
        # only relative to the same board (the failure level differed between RC4 and H723), so: compared to base
        ovf0, ovf = ests[0].get("gr_overflow_first"), e.get("gr_overflow_first")
        if ovf0 is not None and ovf is not None and ovf - ovf0 > max(o["ovf_abs"], o["ovf_rel"] * ovf0):
            c["congestion_risk"] = round(ovf - ovf0, 1)
    cands.sort(key=lambda c: c["d_screen"])
    # differences the estimate cannot resolve are not worth a minute of routing per seed (step 2a)
    finalists = []
    for src in ("search", "search-small"):
        finalists += [c for c in cands if c["source"] == src and c["d_screen"] <= -o["min_gain"]
                      and "congestion_risk" not in c][: o["finalists"]]
    finalists += [c for c in cands if not c["source"].startswith("search")]  # the bundle is always verified
    for c in cands:
        say(f"  {c['id']}: {len(c['moves'])} moves, est {c['estimate']['est_score']} ({c['d_est']:+})"
            + (f" congestion risk (+{c['congestion_risk']} first-pass overflow)" if "congestion_risk" in c else "")
            + (" -> verify" if c in finalists else ""))

    # 3. verify
    say(f"verify: base + {len(finalists)} x {o['seeds']} seeds with Freerouting")
    route_all(cfg, _router_case(case), [base_row] + finalists, out_dir, o["seeds"], o["jobs"],
              {**calib.DEFAULT_PARAMS, **(params or {})}, say)
    dec = decide(base_row, finalists, o["tie"], o["w_constraint"])
    # the best small edit too: an agent may prefer 8 moves for part of the gain over a re-placement
    if o["max_moves"]:
        small = {c["id"] for c in finalists if len(c["moves"]) <= o["max_moves"]}
        better = [r for r in dec["rows"] if r["verdict"] == "better" and r["id"] in small]
        dec["winner_small"] = min(better, key=lambda r: r["rank"])["id"] if better else None
        dec["max_moves"] = o["max_moves"]
    doc.update({"base": base_row, "candidates": cands, "decision": dec, "seconds": round(time.time() - t0, 1)})
    doc["history_recorded"] = record_history(o.get("history"), finalists, dec)
    for key, name in (("winner", "best_moves.json"), ("winner_small", "best_moves_small.json")):
        if dec.get(key):
            win = next(c for c in finalists if c["id"] == dec[key])
            with open(os.path.join(out_dir, name), "w", encoding="utf-8", newline="\n") as f:
                json.dump(win["moves"], f, indent=1)
    _save(out_dir, doc)
    return doc


def verify(cfg: dict, files: dict, move_sets: dict, out_dir: str, seeds: int = 4, jobs: int = 8, tie: float = 5.0,
           case: dict | None = None, params: dict | None = None, progress=None, history: str | None = None) -> dict:
    """Stage 3 only: route the base and each named move set ({name: [{"ref","x","y","rot"}]})."""
    say = progress or (lambda s: None)
    t0 = time.time()
    base_dir = snapshot(files, os.path.join(out_dir, "base"))
    base = load_fixture(base_dir)
    geo = calib.FixtureGeometry(base_dir)
    cands = []
    for name, mv in move_sets.items():
        mv = [{"ref": m["ref"], "x": m.get("x", base.comps[m["ref"]].x), "y": m.get("y", base.comps[m["ref"]].y),
               "rot": m.get("rot", base.comps[m["ref"]].rot)} for m in mv]
        nb = with_moves(base, mv)
        illegal = {m["ref"]: legal(nb, nb.comps[m["ref"]])[1] or ["outline"] for m in mv
                   if not legal(nb, nb.comps[m["ref"]])[0]}
        c = {"id": name, "source": "given", "moves": mv, "dir": os.path.join(out_dir, "cands", name),
             "illegal": illegal}
        write_candidate(geo, base, mv, c["dir"])
        cands.append(c)
    base_row = {"id": "base", "source": "base", "moves": [], "dir": base_dir}
    constraint_mil(base, [base_row] + cands)
    route_all(cfg, _router_case(case), [base_row] + cands, out_dir, seeds, jobs,
              {**calib.DEFAULT_PARAMS, **(params or {})}, say)
    doc = {"meta": {"tool": "free-router verify", "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "inputs": files,
                    "seeds": seeds, "tie": tie},
           "base": base_row, "candidates": cands, "decision": decide(base_row, cands, tie),
           "seconds": round(time.time() - t0, 1)}
    doc["history_recorded"] = record_history(history, cands, doc["decision"])
    _save(out_dir, doc)
    return doc


def constraint_mil(base, rows: list) -> None:
    """Accepted-constraint violation (mil) of each layout dir in rows -> row["constraint_mil"]; nothing without
    constraints."""
    cs = cons.load(base)
    if not cs:
        return
    idx = cons.index(base, cs)
    for r in rows:
        r["constraint_mil"] = round(idx.penalty(load_fixture(r["dir"])), 1)


HISTORY_MAX_MOVES = 8  # a verdict on a re-placement says little about any single move in it: not recorded


def record_history(path: str | None, cands: list, dec: dict) -> int:
    """Append each routed small move set's verdict to the tried-move history (analyze --history reads it)."""
    if not path:
        return 0
    rows = {r["id"]: r for r in dec["rows"]}
    n = 0
    for c in cands:
        r = rows.get(c["id"])
        if not r or r["verdict"] == "error" or not c["moves"] or len(c["moves"]) > HISTORY_MAX_MOVES:
            continue
        verdict = "worse" if r["verdict"] == "rejected" else r["verdict"]
        hist.record(path, c["moves"], verdict, "verify", d_score_route=r["d_score_route"], d_score=r["d_score"],
                    candidate=c["id"], reasons="; ".join(r.get("reasons") or []))
        n += 1
    return n


def _save(out_dir, doc):
    with open(os.path.join(out_dir, "optimize.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1, default=str)


# ---------------------------------------------------------------------------------------------- report

def _f(v, n=1):
    return "—" if v is None else (f"{v:.{n}f}" if isinstance(v, float) else str(v))


def summary_md(doc: dict) -> str:
    dec = doc["decision"]
    is_opt = "chains" in doc
    L = [f"# {'布局优化' if is_opt else '布局验证'}结果", ""]
    gain = {r["id"]: -r["d_score_route"] for r in dec["rows"] if "d_score_route" in r}
    by_id = {c["id"]: c for c in doc["candidates"]}
    if dec["winner"]:
        L.append(f"**结论：`{dec['winner']}` 比原布局好**：布线分低 {gain[dec['winner']]:.1f}（噪声阈值 {dec['tie']:g}），"
                 f"移动 {len(by_id[dec['winner']]['moves'])} 个器件，清单在 `best_moves.json`。")
        ws = dec.get("winner_small")
        if ws and ws != dec["winner"]:
            L += ["", f"**改动最少的方案：`{ws}`**：只移动 {len(by_id[ws]['moves'])} 个器件，布线分低 {gain[ws]:.1f}，"
                      f"清单在 `best_moves_small.json`。"]
        elif dec.get("max_moves") and not ws:
            L += ["", f"移动不超过 {dec['max_moves']} 个器件的候选都没有在噪声阈值以外胜过原布局。"]
    else:
        L.append(f"**结论：没有候选在噪声阈值（{dec['tie']:g} 分）以外胜过原布局。**")
    L.append("")
    if is_opt:
        L += ["## 搜索", "", "| 链 | 代理代价 起点 → 最好 | 动过的器件 | 剪枝后代价 | 剪枝后移动数 | 用时 s |", "|---|---|---|---|---|---|"]
        for ch in doc["chains"]:
            L.append(f"| {ch['seed']} | {ch['start']} → {ch['best']} | {ch['best_moved']} | {ch['cost']} | {len(ch['moves'])} | {ch['seconds']} |")
        con = doc["base"].get("constraint_mil") is not None
        L += ["", "## 粗筛（全局布线估计 `route_cost`）", "",
              "| 候选 | 来源 | 移动数 | 估计 | 相对原布局 |" + (" 约束违反 mil | 排序值 |" if con else ""),
              "|---|---|---|---|---|" + ("---|---|" if con else ""),
              f"| base | 原布局 | 0 | {_f(doc['base']['estimate']['est_score'])} | — |"
              + (f" {_f(doc['base']['constraint_mil'])} | — |" if con else "")]
        for c in doc["candidates"]:
            risk = f"（拥塞风险：首轮溢出 +{c['congestion_risk']}）" if "congestion_risk" in c else ""
            L.append(f"| {c['id']}{risk} | {c['source']} | {len(c['moves'])} | {_f(c['estimate']['est_score'])} | {c['d_est']:+.1f} |"
                     + (f" {_f(c.get('constraint_mil'))} | {c.get('d_screen', 0):+.1f} |" if con else ""))
        L.append("")
    con = doc["base"].get("constraint_mil") is not None
    L += ["## Freerouting 精评", "", "| 候选 | 布线分 均值 | 标准差 | 全分 | 信号过孔 | 总线长 mm | 未布通 | 门槛通过率 |"
          + (" 约束违反 mil |" if con else "") + " 结论 |", "|---|---|---|---|---|---|---|---|---|" + ("---|" if con else "")]
    verdict = {r["id"]: r for r in dec["rows"]}
    zh = {"better": "更好", "worse": "更差", "tie": "持平", "rejected": "否决", "error": "出错"}
    for c in [doc["base"]] + [c for c in doc["candidates"] if "actual" in c]:
        a = c["actual"]
        v = verdict.get(c["id"])
        vt = "—" if v is None else zh[v["verdict"]] + (f"（{v['d_score_route']:+.1f}）" if "d_score_route" in v else "")
        if v and v.get("reasons"):
            vt += "：" + "；".join(v["reasons"])
        L.append(f"| {c['id']} | {_f(a.get('score_route'))} | {_f(a.get('score_route_sd'))} | {_f(a.get('score'))} | "
                 f"{_f(a.get('vias_signal'))} | {_f(a.get('total_mm'))} | {_f(a.get('unrouted'))} | {_f(a.get('gate_rate'), 2)} |"
                 + (f" {_f(c.get('constraint_mil'))} |" if con else "") + f" {vt} |")
    for win in dict.fromkeys(w for w in (dec.get("winner_small"), dec["winner"]) if w):
        mv = by_id[win]["moves"]
        L += ["", f"## `{win}` 的移动（{len(mv)} 个，坐标 mil）", "", "| 器件 | x | y | rot |", "|---|---|---|---|"]
        L += [f"| {m['ref']} | {m['x']} | {m['y']} | {m['rot']} |" for m in mv]
    L += ["", f"用时 {doc['seconds']} s。"]
    return "\n".join(L) + "\n"
