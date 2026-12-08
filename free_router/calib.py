"""Calibration: does the global router rank placements the way Freerouting does?

    free-router bench calib --only rc4 h723 --seeds 4 --jobs 8 --out runs/calib-x

For each bench case, a set of placement variants is derived from the frozen fixture (the analyser's suggested move
bundle, random legal jitter of unfixed parts at several strengths, swaps of same-footprint parts). Each variant is
written as its own fixture (board.json and route_raw.dsn moved together), then

  * estimated: free-router's pre-route analysis with the global router (placement + global_route metrics);
  * routed: Freerouting 2.6, several routing-order seeds, scored like `bench run` (mean over the seeds).

The report gives rank correlations (Spearman, Kendall) between every estimate and the routed results, per board.

`--plan squeeze` replaces the variants by a congestion family: the unfixed parts pulled toward their centroid at
several strengths, down to bodies overlapping while the pads keep the router clearance (see SQUEEZE_PLAN).
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from . import bench
from .analyze import ROUTE_COST_WEIGHTS, analyze
from .io_easyeda import load_board
from .placement import _spiral, find_legal_near, transformed

DEFAULT_PARAMS = {"scoring.default_undesired_direction_trace_cost": "1.25"}  # the MCP default since step 4
SEED_KEY = "autorouter.item_order_seed"

# (kind, strength, repeats): jitter = (parts moved, radius mil); swap = number of same-footprint swaps
PLAN = [("jitter", (3, 60), 2), ("jitter", (6, 100), 2), ("jitter", (10, 150), 2), ("jitter", (15, 200), 2),
        ("jitter", (25, 250), 2), ("jitter", (40, 300), 2), ("swap", 1, 2), ("swap", 2, 2), ("swap", 4, 2),
        ("swap", 8, 2), ("mixed", ((10, 150), 3), 2)]
# congestion: pull the unfixed parts toward their centroid; squeeze = (factor on the offsets, body margin mil).
# Margin 8 keeps bodies apart as everywhere else; 0 lets them touch; below 0 they may overlap by that much while
# every pad keeps the router clearance to other pads (router-legal, not courtyard-legal; see _spot).
SQUEEZE_PLAN = [("squeeze", s, 1) for s in ((0.8, 8), (0.6, 8), (0.4, 8), (0.6, 0), (0.3, 0), (0.6, -8), (0.3, -8),
                                             (0.6, -12), (0.3, -12), (0.6, -16), (0.3, -16), (0.3, -30))]
PLANS = {"default": PLAN, "squeeze": SQUEEZE_PLAN}

# estimate columns: (key, header); every one is "lower should mean a better routed result"
EST_COLS = [("est_score", "估计布线代价"), ("est_v0", "旧估计（v0）"), ("gr_wire_mm", "全局布线线长"), ("gr_vias_signal", "全局信号过孔"),
            ("gr_vias_plane", "全局平面过孔"), ("gr_overflow", "全局溢出"), ("gr_overflow_fanout", "扇出溢出"),
            ("gr_overflow_first", "首轮溢出"), ("mst_mm", "MST 线长"), ("crossings", "飞线交叉"),
            ("rudy_overflow", "RUDY 溢出"), ("severity", "问题严重度")]
ACT_COLS = [("score_route", "布线分"), ("vias_signal", "信号过孔"), ("total_mm", "总线长"),
            ("plane_net_trace_mm", "平面网络走线"), ("unrouted", "未布通")]
# first guess (v0), kept for comparison: global-route numbers at the bench.WEIGHTS exchange rates
EST_V0_WEIGHTS = {"gr_vias_signal": 1.0, "gr_vias_plane": 0.25, "gr_wire_mm": 0.05, "gr_overflow": 20.0,
                  "gr_overflow_fanout": 5.0}


# ---------------------------------------------------------------------------------------------- variant files

_PIN = re.compile(r"\(pin (\S+) (\(rotate ([-\d.]+)\) )?(\S+) ([-\d.]+) ([-\d.]+)\)")


class FixtureGeometry:
    """A fixture's board.json and route_raw.dsn, with every DSN library pin tied to its board.json component."""

    def __init__(self, fixture: str):
        self.dir = fixture
        with open(os.path.join(fixture, "board.json"), encoding="utf-8") as f:
            self.raw = json.load(f)
        with open(os.path.join(fixture, "route_raw.dsn"), encoding="utf-8", errors="replace") as f:
            self.dsn = f.read()
        m = re.search(r"\(resolution (\w+)", self.dsn)
        if m and m.group(1).lower() != "mil":
            raise ValueError(f"{fixture}: DSN unit {m.group(1)} not supported (mil only)")
        b = re.search(r"\(boundary\s*\(path \S+ [\d.]+ ([-\d.\s]+)\)", self.dsn)
        nums = [float(v) for v in b.group(1).split()]
        xs, ys = nums[0::2], nums[1::2]
        self.ox, self.oy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        lib = self.dsn.find("(library")
        net = self.dsn.find("(network", lib)
        self.lib = (lib, net)
        pins = [(m.start(), m.end(), m) for m in _PIN.finditer(self.dsn, lib, net)]
        bp = [(c["des"], p["x"], p["y"]) for c in self.raw["comps"] for p in c["pins"]]
        B = np.array([(x, y) for _, x, y in bp], float).reshape(-1, 2)
        self.pin_ref = []  # per DSN pin: owning component ref or None
        for _, _, m in pins:
            x, y = float(m.group(5)) - self.ox, float(m.group(6)) - self.oy
            d = np.abs(B[:, 0] - x) + np.abs(B[:, 1] - y) if len(B) else np.array([])
            i = int(np.argmin(d)) if len(d) else -1
            self.pin_ref.append(bp[i][0] if i >= 0 and d[i] < 3.0 else None)
        # unmatched pins (mounting holes ...) follow the component whose body holds them
        for k, (_, _, m) in enumerate(pins):
            if self.pin_ref[k] is None:
                x, y = float(m.group(5)) - self.ox, float(m.group(6)) - self.oy
                for c in self.raw["comps"]:
                    bb = c["bbox"]
                    if bb["minX"] <= x <= bb["maxX"] and bb["minY"] <= y <= bb["maxY"]:
                        self.pin_ref[k] = c["des"]
                        break
        self.pins = pins

    def write(self, dst: str, moves: dict, board) -> None:
        """Write a moved fixture. moves: {ref: (dx_rot_deg, old_comp, new_comp)} from the Board model."""
        os.makedirs(dst, exist_ok=True)
        for n in ("floorplan.json", "sch.json"):
            if os.path.isfile(os.path.join(self.dir, n)):
                shutil.copy2(os.path.join(self.dir, n), os.path.join(dst, n))
        raw = copy.deepcopy(self.raw)
        for c in raw["comps"]:
            if c["des"] not in moves:
                continue
            d, old, new = moves[c["des"]]
            c["x"], c["y"], c["rot"] = new.x, new.y, new.rot
            c["bbox"] = {"minX": new.bbox[0], "minY": new.bbox[1], "maxX": new.bbox[2], "maxY": new.bbox[3]}
            for p in c["pins"]:
                p["x"], p["y"] = _move_pt(p["x"], p["y"], old, new, d)
        with open(os.path.join(dst, "board.json"), "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False)
        out, last = [], 0
        for (s, e, m), ref in zip(self.pins, self.pin_ref):
            if ref not in moves:
                continue
            d, old, new = moves[ref]
            x, y = _move_pt(float(m.group(5)) - self.ox, float(m.group(6)) - self.oy, old, new, d)
            r = ((float(m.group(3)) if m.group(3) else 0.0) + d) % 360
            rot = f"(rotate {r:g}) " if r else ""
            out += [self.dsn[last:s], f"(pin {m.group(1)} {rot}{m.group(4)} {x + self.ox:.2f} {y + self.oy:.2f})"]
            last = e
        out.append(self.dsn[last:])
        with open(os.path.join(dst, "route_raw.dsn"), "w", encoding="utf-8", newline="\n") as f:
            f.write("".join(out))


def _move_pt(x, y, old, new, d):
    a = math.radians(d)
    c, s = round(math.cos(a), 12), round(math.sin(a), 12)
    lx, ly = x - old.x, y - old.y
    return round(new.x + lx * c - ly * s, 3), round(new.y + lx * s + ly * c, 3)


# ---------------------------------------------------------------------------------------------- variants

def _movable(board):
    return sorted(r for r, c in board.comps.items() if not c.fixed)


def _jitter(board, rng, k, radius, moved):
    refs = _movable(board)
    for ref in rng.choice(refs, size=min(k, len(refs)), replace=False):
        c = board.comps[ref]
        ang, rad = rng.uniform(0, 2 * math.pi), radius * math.sqrt(rng.uniform(0.25, 1.0))
        rot = (c.rot + rng.choice([90, 180, 270])) % 360 if rng.uniform() < 0.3 else c.rot
        nc, _ = find_legal_near(board, c, c.x + rad * math.cos(ang), c.y + rad * math.sin(ang), [rot],
                                step=10.0, radius=150.0)
        if nc is not None:
            _apply(board, moved, ref, nc)


def _swap(board, rng, n, moved):
    groups: dict = {}
    for r in _movable(board):
        c = board.comps[r]
        groups.setdefault((c.fp, c.side), []).append(r)
    pairs = [g for g in groups.values() if len(g) >= 2]
    for _ in range(n):
        if not pairs:
            return
        g = pairs[int(rng.integers(len(pairs)))]
        a, b = rng.choice(g, size=2, replace=False)
        ca, cb = board.comps[a], board.comps[b]
        _apply(board, moved, a, transformed(ca, cb.x, cb.y, cb.rot))
        _apply(board, moved, b, transformed(cb, ca.x, ca.y, ca.rot))


def _spot(board, comp, tx, ty, radius=150.0, step=10.0, margin=8.0, pad_gap=None):
    """Nearest spot for comp around (tx, ty), same rotation. pad_gap None: placement.find_legal_near (bodies apart by
    margin). Otherwise bodies may overlap by up to -margin (margin < 0) as long as every pad stays pad_gap away from
    the pads of other parts (a dense, router-legal packing). Returns the moved Comp or None."""
    if pad_gap is None:
        return find_legal_near(board, comp, tx, ty, [comp.rot], step=step, radius=radius, margin=margin)[0]
    d, dx, dy = _spiral(step, radius)
    em = board.source.get("spec", {}).get("edge_margin", 40)
    x0, y0, x1, y1 = board.outline
    b = comp.bbox
    bx0, by0, bx1, by1 = tx + dx + b[0] - comp.x, ty + dy + b[1] - comp.y, tx + dx + b[2] - comp.x, ty + dy + b[3] - comp.y
    ok = (bx0 >= x0 + em) & (by0 >= y0 + em) & (bx1 <= x1 - em) & (by1 <= y1 - em)
    reach = radius + max(b[2] - b[0], b[3] - b[1]) + pad_gap + 10
    others = [c for c in board.comps.values() if c.ref != comp.ref and c.side == comp.side
              and c.bbox[0] < tx + reach and c.bbox[2] > tx - reach and c.bbox[1] < ty + reach and c.bbox[3] > ty - reach]
    if others:
        O = np.array([c.bbox for c in others], float)
        w = np.minimum(bx1[:, None], O[None, :, 2]) + margin - np.maximum(bx0[:, None], O[None, :, 0])
        h = np.minimum(by1[:, None], O[None, :, 3]) + margin - np.maximum(by0[:, None], O[None, :, 1])
        ok &= ~((w > 0) & (h > 0)).any(axis=1)
        P = np.array([(p.x, p.y, p.w / 2, p.h / 2) for c in others for p in c.pads], float).reshape(-1, 4)
        for p in comp.pads:  # pad rectangles closer than pad_gap on both axes = conflict
            if not len(P):
                break
            px, py = tx + dx + p.x - comp.x, ty + dy + p.y - comp.y
            gx = np.abs(px[:, None] - P[None, :, 0]) - p.w / 2 - P[None, :, 2]
            gy = np.abs(py[:, None] - P[None, :, 1]) - p.h / 2 - P[None, :, 3]
            ok &= ~((gx < pad_gap) & (gy < pad_gap)).any(axis=1)
    i = np.flatnonzero(ok)
    return transformed(comp, tx + dx[i[0]], ty + dy[i[0]]) if len(i) else None


def _pad_gap(board) -> float:
    """Smallest pad-to-pad gap a dense squeeze keeps: the board's largest net clearance + 2 mil, at least 8 mil."""
    rules = board.source.get("spec", {}).get("net_rules") or {}
    cl = [float(r.get("clearance") or 0) for r in rules.values() if isinstance(r, dict)] if isinstance(rules, dict) else []
    return max(8.0, max(cl, default=0.0) + 2.0)


def _squeeze(board, factor, moved, centre=None, margin=8.0) -> list:
    """Pull every unfixed part toward centre (default: centroid of the unfixed parts) so that its offset shrinks to
    factor; nearest parts first, each legalised with _spot (same rotation; margin as there, pads checked when
    margin < 8). A part with no legal spot near its target tries points further out on the way back to where it was
    (so a crowded centre compacts instead of leaving holes). Returns the parts that found no spot and stayed put."""
    pad_gap = _pad_gap(board) if margin < 8 else None
    refs = _movable(board)
    if not refs:
        return []
    if centre is None:
        centre = (float(np.mean([board.comps[r].x for r in refs])), float(np.mean([board.comps[r].y for r in refs])))
    cx, cy = centre
    stuck = []
    for ref in sorted(refs, key=lambda r: (math.hypot(board.comps[r].x - cx, board.comps[r].y - cy), r)):
        c = board.comps[ref]
        tx, ty = cx + factor * (c.x - cx), cy + factor * (c.y - cy)
        if abs(tx - c.x) < 1e-6 and abs(ty - c.y) < 1e-6:
            continue
        nc = None
        for t in (0.0, 0.2, 0.4, 0.6, 0.8):  # fraction of the way back toward the original position
            nc = _spot(board, c, tx + t * (c.x - tx), ty + t * (c.y - ty), margin=margin, pad_gap=pad_gap)
            if nc is not None:
                break
        if nc is None:
            stuck.append(ref)
        elif (nc.x, nc.y) != (c.x, c.y):
            _apply(board, moved, ref, nc)
    return stuck


def _apply(board, moved, ref, nc):
    if ref not in moved:
        moved[ref] = board.comps[ref]  # original pose
    board.comps[ref] = nc


def make_variants(case_name: str, fixture: str, out_dir: str, seed: int = 0, plan: str = "default") -> list:
    """Write the variant fixtures for one case; returns [{"id", "kind", "strength", "dir", "moved", "stuck"}].
    plan: a key of PLANS; the squeeze plan has no suggested-bundle variant."""
    geo = FixtureGeometry(fixture)
    sch = os.path.join(fixture, "sch.json")
    base = load_board(os.path.join(fixture, "board.json"), None, os.path.join(fixture, "floorplan.json"),
                      os.path.join(fixture, "route_raw.dsn"), sch if os.path.isfile(sch) else None)
    rng = np.random.default_rng(seed)
    specs = [("base", None, {})]
    if plan == "default":
        rep = analyze(base, {"engine": "global"})
        sug = rep["bundle"].get("moves") or []
        if sug:
            specs.append(("suggested", len(sug), {"moves": sug}))
    for kind, strength, reps in PLANS[plan]:
        for _ in range(reps):
            specs.append((kind, strength, {}))
    out = []
    for i, (kind, strength, extra) in enumerate(specs):
        b = copy.copy(base)
        b.comps = dict(base.comps)
        moved: dict = {}
        stuck: list = []
        if kind == "suggested":
            for m in extra["moves"]:
                _apply(b, moved, m["ref"], transformed(b.comps[m["ref"]], m.get("x"), m.get("y"), m.get("rot")))
        elif kind == "jitter":
            _jitter(b, rng, *strength, moved)
        elif kind == "swap":
            _swap(b, rng, strength, moved)
        elif kind == "mixed":
            _jitter(b, rng, *strength[0], moved)
            _swap(b, rng, strength[1], moved)
        elif kind == "squeeze":
            stuck = _squeeze(b, strength[0], moved, margin=strength[1])
        vid = f"{case_name}-{i:02d}-{kind}"
        d = os.path.join(out_dir, "variants", vid)
        mv = {r: ((b.comps[r].rot - old.rot) % 360, old, b.comps[r]) for r, old in moved.items()}
        geo.write(d, mv, b)
        out.append({"id": vid, "case": case_name, "kind": kind, "strength": strength, "dir": d,
                    "moved": sorted(moved), "stuck": sorted(stuck)})
    return out


# ---------------------------------------------------------------------------------------------- estimate / route

def estimate(vdir: str) -> dict:
    sch = os.path.join(vdir, "sch.json")
    board = load_board(os.path.join(vdir, "board.json"), None, os.path.join(vdir, "floorplan.json"),
                       os.path.join(vdir, "route_raw.dsn"), sch if os.path.isfile(sch) else None)
    t0 = time.time()
    rep = analyze(board, {"engine": "global", "whatif": False})
    m = rep["metrics"]
    p, g = m["placement"], m.get("global_route") or {}
    e = {"gr_wire_mm": g.get("wire_mm"), "gr_vias_signal": g.get("vias_signal"), "gr_vias_plane": g.get("vias_plane"),
         "gr_overflow": g.get("overflow"), "gr_overflow_fanout": g.get("overflow_fanout"),
         "gr_overflow_first": g.get("overflow_first_pass"), "gr_failed": len(g.get("failed_nets") or []),
         "mst_mm": p.get("mst_mm"), "crossings": p.get("crossings"), "rudy_overflow": p.get("rudy_overflow"),
         "severity": round(sum(i["severity"] for i in rep["issues"]), 2), "seconds": round(time.time() - t0, 2)}
    e["est_score"] = (m.get("route_cost") or {}).get("value")
    e["est_v0"] = round(sum(w * (e.get(k) or 0) for k, w in EST_V0_WEIGHTS.items()), 1)
    return e


def route_one(cfg, case, v, seed, exe, params, out_root) -> dict:
    d = os.path.join(out_root, "routes", v["id"], f"s{seed}")
    os.makedirs(d, exist_ok=True)
    timeout_s = case.get("timeout_s", 300)
    res = {"seed": seed}
    try:
        dsn, ses = os.path.join(d, "route.dsn"), os.path.join(d, "route.ses")
        bench.prepare_dsn(cfg, v["dir"], dsn, case.get("planes"))
        args = bench.router_args(exe, dsn, ses, case.get("passes", 30), timeout_s, False,
                                 {**case.get("params", {}), **params, SEED_KEY: str(seed)})
        res["router"] = bench.run_router(args, os.path.join(d, "router.log"), timeout_s)
        if not os.path.isfile(ses):
            raise RuntimeError(f"no session (exit {res['router']['exit']})")
        res["metrics"] = bench.session_metrics(v["dir"], ses, dsn)
        res.update(bench.score(res["router"], res["metrics"]))
    except Exception as e:  # noqa: BLE001 - one broken route must not sink the run
        res["error"] = f"{type(e).__name__}: {e}"
    return res


def _actual(routes: list) -> dict:
    ok = [r for r in routes if "error" not in r]
    if not ok:
        return {"errors": len(routes)}
    fl = [bench.flat({**r, "name": ""}) for r in ok]
    mean = lambda k: round(float(np.mean([f[k] or 0 for f in fl])), 2)  # noqa: E731
    return {"score_route": mean("score_route"), "score": mean("score"), "vias_signal": mean("vias_signal"),
            "vias_plane_fanout": mean("vias_plane_fanout"), "total_mm": mean("total_mm"),
            "plane_net_trace_mm": mean("plane_net_trace_mm"), "unrouted": mean("unrouted"),
            "score_route_min": min(f["score_route"] for f in fl), "score_route_sd": round(float(np.std([f["score_route"] for f in fl])), 1),
            "gate_rate": round(sum(bool(r.get("gate")) for r in ok) / len(routes), 2), "errors": len(routes) - len(ok),
            # clearance conflicts already in the placement (pads too close): more than the base layout = illegal move
            "pre_existing": max(r["router"].get("pre_existing_violations") or 0 for r in ok)}


# ---------------------------------------------------------------------------------------------- statistics

def _rank(a):
    a = np.asarray(a, float)
    o = np.argsort(a, kind="mergesort")
    r = np.empty(len(a))
    r[o] = np.arange(len(a), dtype=float)
    for v in np.unique(a):  # average ranks for ties
        m = a == v
        r[m] = r[m].mean()
    return r


def spearman(x, y) -> float | None:
    if len(x) < 3:
        return None
    rx, ry = _rank(x), _rank(y)
    if rx.std() == 0 or ry.std() == 0:
        return None
    return round(float(np.corrcoef(rx, ry)[0, 1]), 3)


def kendall(x, y) -> float | None:
    """Kendall tau-b."""
    n = len(x)
    if n < 3:
        return None
    c = d = tx = ty = 0
    for i in range(n):
        for j in range(i + 1, n):
            a, b = np.sign(x[i] - x[j]), np.sign(y[i] - y[j])
            if a == 0 and b == 0:
                continue
            if a == 0:
                tx += 1
            elif b == 0:
                ty += 1
            elif a == b:
                c += 1
            else:
                d += 1
    den = math.sqrt((c + d + tx) * (c + d + ty))
    return round((c - d) / den, 3) if den else None


def correlations(rows: list) -> dict:
    ok = [r for r in rows if "score_route" in r["actual"]]
    out = {}
    for ek, _ in EST_COLS:
        pts = [(r["estimate"][ek], r["actual"]) for r in ok if r["estimate"].get(ek) is not None]
        out[ek] = {ak: {"spearman": spearman([p[0] for p in pts], [p[1][ak] for p in pts]),
                        "kendall": kendall([p[0] for p in pts], [p[1][ak] for p in pts])} for ak, _ in ACT_COLS}
    return out


def split_half(rows: list) -> dict | None:
    """Noise ceiling: Spearman between the mean routed score of the odd and the even seeds, and the Spearman-Brown
    estimate for the full seed count. An estimate cannot rank better than the routed results agree with themselves."""
    ok = [r for r in rows if len([x for x in r["routes"] if x.get("score_route") is not None]) >= 2]
    if len(ok) < 3:
        return None
    a, b = [], []
    for r in ok:
        v = [x["score_route"] for x in r["routes"] if x.get("score_route") is not None]
        a.append(float(np.mean(v[0::2])))
        b.append(float(np.mean(v[1::2])))
    rho = spearman(a, b)
    if rho is None:
        return None
    return {"half": rho, "full": round(2 * rho / (1 + rho), 3) if rho > -1 else None}


RES_BINS = (5.0, 15.0)  # routed-score differences (points) for the pairwise resolution


def pairwise_resolution(rows: list, est_key: str) -> dict:
    """How often the estimate orders two variants like the routed score does, by size of the routed difference."""
    ok = [r for r in rows if "score_route" in r["actual"] and r["estimate"].get(est_key) is not None]
    lo, hi = RES_BINS
    bins = {f"<{lo:g}": [0, 0], f"{lo:g}-{hi:g}": [0, 0], f">{hi:g}": [0, 0]}
    for i in range(len(ok)):
        for j in range(i + 1, len(ok)):
            da = ok[i]["actual"]["score_route"] - ok[j]["actual"]["score_route"]
            de = ok[i]["estimate"][est_key] - ok[j]["estimate"][est_key]
            k = f"<{lo:g}" if abs(da) < lo else f"{lo:g}-{hi:g}" if abs(da) < hi else f">{hi:g}"
            bins[k][1] += 1
            bins[k][0] += int(np.sign(da) == np.sign(de) and da != 0)
    return {k: {"agree": a, "pairs": n, "rate": round(a / n, 2) if n else None} for k, (a, n) in bins.items()}


def top_k_overlap(rows: list, est_key: str, k: int = 3) -> dict:
    """Of the k best variants by the estimate, how many are among the k best routed ones; and the routed rank of
    the estimate's favourite (1 = best)."""
    ok = [r for r in rows if "score_route" in r["actual"] and r["estimate"].get(est_key) is not None]
    if len(ok) < k:
        return {}
    by_est = sorted(ok, key=lambda r: r["estimate"][est_key])
    by_act = sorted(ok, key=lambda r: r["actual"]["score_route"])
    best = {r["id"] for r in by_act[:k]}
    return {"overlap": sum(r["id"] in best for r in by_est[:k]), "k": k,
            "pick_routed_rank": 1 + [r["id"] for r in by_act].index(by_est[0]["id"]), "n": len(ok)}


def auc(score, label) -> float | None:
    """Probability that a positive scores above a negative (ties count half); None without both classes."""
    pos = [s for s, l in zip(score, label) if l]
    neg = [s for s, l in zip(score, label) if not l]
    if not pos or not neg:
        return None
    return round(sum((p > n) + 0.5 * (p == n) for p in pos for n in neg) / (len(pos) * len(neg)), 3)


def unrouted_auc(rows: list) -> dict:
    """Per estimate: AUC for "some connection left unrouted" (mean over the seeds > 0); higher estimate = predicted
    failure. None when every variant routes (or none does)."""
    ok = [r for r in rows if "score_route" in r["actual"]]
    fail = [r["actual"]["unrouted"] > 0 for r in ok]
    return {k: auc([r["estimate"].get(k) or 0 for r in ok], fail) for k, _ in EST_COLS}


# ---------------------------------------------------------------------------------------------- driver

def run(cfg, out_dir, only=None, seeds=4, jobs=4, params=None, variant_seed=0, progress=None, plan="default") -> dict:
    exe = bench.find_router()
    params = {**DEFAULT_PARAMS, **(params or {})}
    cases = [c for c in cfg["cases"] if not only or c["name"] in only]
    os.makedirs(out_dir, exist_ok=True)
    t0 = time.time()
    variants = []
    for c in cases:
        fx = os.path.join(cfg["fixtures"], c["name"])
        for v in make_variants(c["name"], fx, out_dir, variant_seed, plan):
            v["estimate"] = estimate(v["dir"])
            variants.append(v)
        if progress:
            progress(f"{c['name']}: {sum(v['case'] == c['name'] for v in variants)} variants estimated")
    by_case = {c["name"]: c for c in cases}
    jobs_list = [(v, s) for v in variants for s in range(1, seeds + 1)]
    lock = threading.Lock()
    done = {"n": 0}

    def one(job):
        v, s = job
        r = route_one(cfg, by_case[v["case"]], v, s, exe, params, out_dir)
        with lock:
            done["n"] += 1
            if progress and (done["n"] % 10 == 0 or done["n"] == len(jobs_list)):
                progress(f"routed {done['n']}/{len(jobs_list)} ({time.time() - t0:.0f} s)")
        return v["id"], r

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        results = list(ex.map(one, jobs_list))
    rows = []
    for v in variants:
        rs = [r for vid, r in results if vid == v["id"]]
        rows.append({k: v[k] for k in ("id", "case", "kind", "strength", "moved", "stuck", "estimate")}
                    | {"actual": _actual(rs), "routes": [_route_row(r) for r in rs]})
    meta = {"tool": "free-router bench calib", "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "router": {"version": bench.ROUTER_VERSION, "params": params}, "seeds": seeds,
            "variant_seed": variant_seed, "plan_name": plan, "plan": PLANS[plan], "est_weights": ROUTE_COST_WEIGHTS,
            "weights": bench.WEIGHTS, "seconds": round(time.time() - t0, 1)}
    return _finish(out_dir, meta, rows, list(by_case))


def _route_row(r: dict) -> dict:
    row = {k: r.get(k) for k in ("seed", "score", "gate", "error")}
    row["timed_out"] = bool((r.get("router") or {}).get("timed_out"))
    if "error" not in r:
        f = bench.flat({**r, "name": ""})
        row.update({k: f[k] for k in ("score_route", "vias_signal", "total_mm", "unrouted")})
    return row


def _finish(out_dir, meta, rows, names) -> dict:
    doc = {"meta": meta, "rows": rows,
           "cases": {n: {"correlations": correlations([r for r in rows if r["case"] == n]),
                         "top3": {k: top_k_overlap([r for r in rows if r["case"] == n], k) for k, _ in EST_COLS},
                         "reliability": split_half([r for r in rows if r["case"] == n]),
                         "unrouted_auc": unrouted_auc([r for r in rows if r["case"] == n]),
                         "resolution": {k: pairwise_resolution([r for r in rows if r["case"] == n], k)
                                        for k in ("est_score", "est_v0")}} for n in names}}
    with open(os.path.join(out_dir, "calib.json"), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2, default=str)
    return doc


def rescore(out_dir: str, reestimate: bool = False, progress=None) -> dict:
    """Score the saved sessions of an earlier calib run again (after a change to the metrics or the scoring), and
    optionally re-run the estimates (after a change to the global router). No routing."""
    with open(os.path.join(out_dir, "calib.json"), encoding="utf-8") as f:
        doc = json.load(f)
    t0 = time.time()
    for row in doc["rows"]:
        vdir = os.path.join(out_dir, "variants", row["id"])
        if reestimate:
            row["estimate"] = estimate(vdir)
        rs = []
        for old in row["routes"]:
            d = os.path.join(out_dir, "routes", row["id"], f"s{old['seed']}")
            r = {"seed": old["seed"]}
            try:
                with open(os.path.join(d, "router.log"), encoding="utf-8", errors="replace") as fh:
                    txt = fh.read()
                # the run time is not in the log: keep the timeout flag recorded by the run (false for older runs)
                r["router"] = {**bench.parse_router_log(txt), "seconds": None, "timed_out": bool(old.get("timed_out"))}
                if not os.path.isfile(os.path.join(d, "route.ses")):
                    raise RuntimeError("no session")
                r["metrics"] = bench.session_metrics(vdir, os.path.join(d, "route.ses"), os.path.join(d, "route.dsn"))
                r.update(bench.score(r["router"], r["metrics"]))
            except Exception as e:  # noqa: BLE001
                r["error"] = f"{type(e).__name__}: {e}"
            rs.append(r)
        row["actual"], row["routes"] = _actual(rs), [_route_row(r) for r in rs]
        if progress:
            progress(row["id"])
    meta = {**doc["meta"], "rescored": time.strftime("%Y-%m-%dT%H:%M:%S"), "reestimated": reestimate,
            "est_weights": ROUTE_COST_WEIGHTS if reestimate else doc["meta"].get("est_weights"),
            "weights": bench.WEIGHTS, "rescore_seconds": round(time.time() - t0, 1)}
    return _finish(out_dir, meta, doc["rows"], list(doc["cases"]))


def _f(v):
    return "—" if v is None else f"{v:+.2f}"


def summary_md(doc: dict) -> str:
    m = doc["meta"]
    L = [f"# 校准：全局布线估计 vs Freerouting 实际结果 {m['created']}", "",
         f"Freerouting {m['router']['version']}，参数 {json.dumps(m['router']['params'], ensure_ascii=False)}，"
         f"每个布局 {m['seeds']} 个布线顺序种子取均值；总耗时 {m['seconds']} s。", "",
         "相关系数是 Spearman（括号里是 Kendall τ-b）。正值表示估计越小、实际越好，和预期方向一致；"
         "接近 0 表示估计排不出顺序。", ""]
    for name, c in doc["cases"].items():
        rows = [r for r in doc["rows"] if r["case"] == name]
        ok = [r for r in rows if "score_route" in r["actual"]]
        rel = c.get("reliability") or {}
        L += [f"## {name}（{len(rows)} 个布局，{len(ok)} 个有布线结果）", "",
              f"噪声上限：奇偶种子两半之间的 Spearman {rel.get('half', '—')}，按全部种子折算约 {rel.get('full', '—')}；"
              "估计和实际的相关不可能稳定地超过它。", "",
              "| 估计 \\ 实际 | " + " | ".join(h for _, h in ACT_COLS) + " | 前 3 重合 | 估计最优的实际名次 |",
              "|---|" + "---|" * (len(ACT_COLS) + 2)]
        for ek, eh in EST_COLS:
            cc = c["correlations"][ek]
            t3 = c["top3"].get(ek) or {}
            L.append(f"| {eh} | " + " | ".join(f"{_f(cc[ak]['spearman'])} ({_f(cc[ak]['kendall'])})" for ak, _ in ACT_COLS)
                     + f" | {t3.get('overlap', '—')}/{t3.get('k', 3)} | {t3.get('pick_routed_rank', '—')}/{t3.get('n', '—')} |")
        ua = c.get("unrouted_auc") or {}
        if any(v is not None for v in ua.values()):
            nf = sum(r["actual"]["unrouted"] > 0 for r in ok)
            L += ["", f"预测布不通：{nf}/{len(ok)} 个布局平均留下未布通连接。各项估计的 AUC（估计越大越可能布不通；"
                  "0.5 = 随机，1 = 完全分开）：", "",
                  "| " + " | ".join(eh for ek, eh in EST_COLS) + " |", "|" + "---|" * len(EST_COLS),
                  "| " + " | ".join("—" if ua.get(ek) is None else f"{ua[ek]:.2f}" for ek, _ in EST_COLS) + " |"]
        res = c.get("resolution") or {}
        if res.get("est_score"):
            ks = list(res["est_score"])
            L += ["", "两两比较时估计排对顺序的比例，按实际布线分差分档：", "",
                  "| 估计 | " + " | ".join(f"分差 {k}" for k in ks) + " |", "|---|" + "---|" * len(ks)]
            for ek, eh in (("est_score", "估计布线代价"), ("est_v0", "旧估计（v0）")):
                rr = res.get(ek) or {}
                L.append(f"| {eh} | " + " | ".join(
                    f"{rr[k]['rate']:.0%}（{rr[k]['pairs']} 对）" if rr.get(k, {}).get("rate") is not None else "—"
                    for k in ks) + " |")
        L += ["", "| 布局 | 挪动元件 | 估计布线代价 | 全局线长 | 全局信号过孔 | 全局溢出 | 布线分均值（标准差） | 信号过孔 | 总线长 | 未布通 | 门槛通过率 | 布线前冲突 |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in sorted(rows, key=lambda r: r["actual"].get("score_route", 1e9)):
            e, a = r["estimate"], r["actual"]
            if "score_route" not in a:
                L.append(f"| {r['id']} | {len(r['moved'])} | {e['est_score']} | — | — | — | 出错 | | | | | |")
                continue
            L.append(f"| {r['id']} | {len(r['moved'])} | {e['est_score']} | {e['gr_wire_mm']} | {e['gr_vias_signal']} | "
                     f"{e['gr_overflow']} | {a['score_route']}（{a['score_route_sd']}） | {a['vias_signal']} | "
                     f"{a['total_mm']} | {a['unrouted']} | {a['gate_rate']:.0%} | {a['pre_existing']} |")
        L.append("")
    return "\n".join(L)
