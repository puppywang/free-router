"""Analyser: turn a placed (optionally routed) board into metrics + attributed, actionable issues.

Every issue carries: where (region), what nets, who is to blame (components + why), suggested moves whose
gain was actually evaluated (what-if: proxy screen, then incremental global routing), and optional persistent
placement rules for the agent.
"""
from __future__ import annotations

import math
import time
from collections import Counter, defaultdict

import numpy as np

from . import __version__
from .congestion import Grid, hotspots, mst_edges, routed_map, routing_nets, rudy_map, total_overflow
from .copper import CopperGraph, connectivity_report, net_routed_length
from .crossing import airwires, crossing_summary, crossings
from .escape import escape_analysis, outward
from .groute import GlobalRouter
from .model import Board
from .placement import find_legal_near, transformed, with_moves
from .semantic import crystal_analysis, decap_analysis, decap_target, diffpair_analysis
from .whatif import evaluate, improves, proxy_metrics

MIL2MM = 0.0254

DEFAULTS = {
    "cell": 50.0,             # grid cell, mil
    "plane_factor": 0.35,     # routing capacity of a plane layer relative to a free layer
    "rudy_thr": 0.6,          # RUDY utilisation considered hot
    "routed_thr": 0.6,        # routed copper utilisation considered hot
    "max_hotspots": 5,
    "decap_max": 120.0,       # mil, cap power pad -> IC pin
    "xtal_max": 250.0,        # mil, crystal pad -> IC pin
    "detour_ratio": 1.8,
    "detour_min_mm": 8.0,
    "escape_depth": 150.0,    # mil in front of a pin row
    "escape_min_pads": 16,
    "diff_skew_mm": 1.0,
    "diff_coupling_min": 0.6,
    "whatif": True,
    "engine": "global",       # "global" = global router for congestion / detours / what-if; "proxy" = RUDY only
    "gr_wrong_way": 2.5,      # cost factor for wiring against a layer's preferred direction
    "gr_via_cost": 4.0,       # via cost in gcell lengths
    "gr_iters": 30,
    "gr_util_thr": 0.9,       # global-route edge utilisation considered hot
    "gr_verify_top": 2,       # proxy-screened candidates per part verified by global routing
    "plane_trace_min_mm": 30.0,
}


def _r(v, n=1):
    return None if v is None else round(float(v), n)


def _rect(r):
    return [round(v, 1) for v in r]


def _movable(board: Board, ref: str) -> bool:
    c = board.comps.get(ref)
    return bool(c) and not c.fixed


class Analyzer:
    def __init__(self, board: Board, cfg: dict | None = None):
        self.b = board
        self.cfg = {**DEFAULTS, **(board.source.get("spec", {}).get("analysis", {})), **(cfg or {})}
        self.grid = Grid.for_board(board, self.cfg["cell"])
        self.issues: list = []
        self.rules: list = []
        self.timing: dict = {}
        self._base = None
        self.gr = None

    # ------------------------------------------------------------------ helpers
    def _t(self, name, t0):
        self.timing[name] = round(time.time() - t0, 3)

    @property
    def base(self):
        if self._base is None:
            self._base = proxy_metrics(self.b, self.grid, self.cfg["rudy_thr"], self.cfg["plane_factor"])
        return self._base

    def _eval(self, moves):
        return evaluate(self.b, moves, self.grid, self.base, rudy_thr=self.cfg["rudy_thr"],
                        plane_factor=self.cfg["plane_factor"])

    def _verify(self, moves, ev):
        """Upgrade a proxy evaluation with incremental global routing (if the global router ran)."""
        if self.gr is None or not moves:
            return ev
        r = self.gr.evaluate_moves(with_moves(self.b, moves), [m["ref"] for m in moves])
        return {**ev, "gain": {**ev["gain"], **r["gain"]}, "verified_by": "global_route"}

    def _pick(self, cands):
        """cands: [(proxy_score, comp, ev, extra)] -> best after global-route verification, or None."""
        cands = sorted((c for c in cands if c[0] > 0.05), key=lambda c: -c[0])
        if not cands:
            return None
        if self.gr is not None:
            ver = []
            for s, t, ev, x in cands[: self.cfg["gr_verify_top"]]:
                ev2 = self._verify([{"ref": t.ref, "x": t.x, "y": t.y, "rot": t.rot}], ev)
                ver.append((improves(ev2["gain"]), t, ev2, x))
            cands = sorted((c for c in ver if c[0] > 0.05), key=lambda c: -c[0])
            if not cands:
                return None
        return cands[0]

    def _move_dict(self, comp, why, ev, extra=None):
        d = {"action": "move" if comp.rot == self.b.comps[comp.ref].rot else "move_rotate", "ref": comp.ref,
             "x": round(comp.x, 1), "y": round(comp.y, 1), "rot": round(comp.rot, 1),
             "dx": round(comp.x - self.b.comps[comp.ref].x, 1), "dy": round(comp.y - self.b.comps[comp.ref].y, 1),
             "why": why, "gain": ev["gain"], "legal": ev["legal"], "verified_by": ev.get("verified_by", "proxy")}
        if ev["blocked_by"]:
            d["blocked_by"] = ev["blocked_by"]
        if extra:
            d.update(extra)
        return d

    def _try_shift(self, ref, away_from, steps=(1, 2, 3, 4)):
        """Try shifting ref away from a point in 8 directions; return best improving legal suggestion."""
        if not self.cfg["whatif"] or not _movable(self.b, ref):
            return None
        c = self.b.comps[ref]
        cands = []
        vx, vy = c.x - away_from[0], c.y - away_from[1]
        dirs = [(math.cos(a), math.sin(a)) for a in np.linspace(0, 2 * math.pi, 8, endpoint=False)]
        dirs.sort(key=lambda d: -(d[0] * vx + d[1] * vy))  # prefer "away"
        for dx, dy in dirs[:5]:
            for k in steps:
                t = transformed(c, c.x + dx * k * self.grid.cell, c.y + dy * k * self.grid.cell)
                ev = self._eval([{"ref": ref, "x": t.x, "y": t.y}])
                if ev["legal"]:
                    cands.append((improves(ev["gain"]), t, ev, None))
        best = self._pick(cands)
        if not best:
            return None
        return self._move_dict(best[1], "shift out of congested region", best[2])

    def _try_rotations(self, ref):
        if not self.cfg["whatif"] or not _movable(self.b, ref):
            return None
        c = self.b.comps[ref]
        cands = []
        for d in (90, 180, 270):
            r = (c.rot + d) % 360
            t = transformed(c, c.x, c.y, r)
            ev = self._eval([{"ref": ref, "x": t.x, "y": t.y, "rot": r}])
            if not ev["legal"]:
                t2, _ = find_legal_near(self.b, c, c.x, c.y, [r], step=10.0, radius=80.0)
                if t2 is None:
                    continue
                t = t2
                ev = self._eval([{"ref": ref, "x": t.x, "y": t.y, "rot": r}])
            cands.append((improves(ev["gain"]), t, ev, d))
        best = self._pick(cands)
        if not best:
            return None
        return self._move_dict(best[1], f"rotate {best[3]}° (untwists air-wires)", best[2])

    def _blame_from_nets(self, net_weight: dict, region=None, top=5):
        """Spread per-net weights to components; parts sitting inside region get an occupant share."""
        score = Counter()
        why = defaultdict(list)
        nets = self.b.nets()
        tot = sum(net_weight.values()) or 1.0
        for net, w in net_weight.items():
            comps = sorted({p.comp for p in nets.get(net, [])})
            for c in comps:
                score[c] += 0.6 * (w / tot) / len(comps)
                why[c].append(net)
        if region is not None:
            area = max(1.0, (region[2] - region[0]) * (region[3] - region[1]))
            for c in self.b.comps.values():
                b = c.bbox
                ow = min(b[2], region[2]) - max(b[0], region[0])
                oh = min(b[3], region[3]) - max(b[1], region[1])
                if ow > 0 and oh > 0:
                    f = min(1.0, ow * oh / area)
                    score[c.ref] += 0.4 * f
                    why[c.ref].insert(0, f"body covers {f:.0%} of region")
        tot = sum(score.values()) or 1.0
        out = []
        for ref, s in score.most_common(top):
            ns = [x for x in why[ref] if not x.startswith("body")]
            body = [x for x in why[ref] if x.startswith("body")]
            reason = "; ".join(body + ([f"nets through region: {', '.join(ns[:4])}" + ("…" if len(ns) > 4 else "")] if ns else []))
            out.append({"ref": ref, "score": round(s / tot, 3), "fixed": self.b.comps[ref].fixed, "why": reason})
        return out

    def add(self, kind, severity, **kw):
        issue = {"kind": kind, "severity": round(float(min(1.0, max(0.0, severity))), 3), **kw}
        self.issues.append(issue)
        return issue

    def rule(self, **kw):
        """Proposed persistent rule, linked to the issue added last."""
        self.rules.append({**kw, "_issue": self.issues[-1] if self.issues else None})

    # ------------------------------------------------------------------ passes
    def run(self) -> dict:
        b, cfg = self.b, self.cfg
        t0 = time.time()
        metrics: dict = {"placement": {}, "routing": None, "semantic": {}}

        t = time.time()
        rudy, cap, per_net = rudy_map(b, self.grid, cfg["plane_factor"], per_net=True)
        wires = airwires(b)
        xpairs = crossings(b, wires)
        metrics["placement"] = {
            "components": len(b.comps), "pads": len(b.pads), "nets": len(b.nets()),
            "routing_nets": len(routing_nets(b)), "airwires": len(wires), "crossings": len(xpairs),
            "mst_mm": _r(sum(math.hypot(a.x - c.x, a.y - c.y) for _, a, c in wires) * MIL2MM),
            "rudy_peak": _r(rudy.max(), 2), "rudy_overflow": _r(total_overflow(rudy, cfg["rudy_thr"]), 2),
        }
        self._base = {"crossings": len(xpairs), "mst_mm": metrics["placement"]["mst_mm"],
                      "rudy_overflow": total_overflow(rudy, cfg["rudy_thr"]), "rudy_peak": float(rudy.max())}
        self._t("placement_maps", t)

        gr_util = None
        if cfg["engine"] == "global":
            t = time.time()
            self.gr = GlobalRouter(b, cell=cfg["cell"], via_cost=cfg["gr_via_cost"], plane_factor=cfg["plane_factor"],
                                   wrong_way=cfg["gr_wrong_way"], max_iters=cfg["gr_iters"])
            gsum = self.gr.run()
            nrep = self.gr.net_report()
            gr_util, _ = self.gr.maps()
            metrics["global_route"] = {**gsum, "util_peak": _r(gr_util.max(), 2),
                                       "vias_by_net_top": sorted(((n, r["vias"]) for n, r in nrep.items() if r["vias"]),
                                                                 key=lambda x: -x[1])[:8]}
            self._t("global_route", t)

        graph = None
        routed_util = None
        if b.routed:
            t = time.time()
            graph = CopperGraph(b)
            conn = connectivity_report(b, graph)
            routed_util, _ = routed_map(b, self.grid, cfg["plane_factor"])
            lens = net_routed_length(b)
            per_layer = Counter()
            for s in b.segs:
                per_layer[s.layer] += s.length
            detours = self._detours(lens)
            ratios = [d["ratio"] for d in detours["all"]]
            metrics["routing"] = {
                "segments": len(b.segs), "vias": len(b.vias), "total_mm": _r(sum(per_layer.values()) * MIL2MM),
                "per_layer_mm": {k: _r(v * MIL2MM) for k, v in sorted(per_layer.items())},
                "unrouted": len(conn["unrouted"]), "dangling": len(conn["dangling"]),
                "detour_p50": _r(np.percentile(ratios, 50), 2) if ratios else None,
                "detour_p90": _r(np.percentile(ratios, 90), 2) if ratios else None,
                "routed_peak": _r(routed_util.max(), 2),
                "routed_overflow": _r(total_overflow(routed_util, cfg["routed_thr"]), 2),
                "vias_by_net_top": Counter(v.net for v in b.vias).most_common(8),
            }
            self._issues_connectivity(conn)
            self._issues_detour(detours["bad"])
            self._issues_plane_traces()
            self._t("routing", t)
        elif self.gr is not None:
            self._issues_detour(self._gr_detours(), source="global")

        t = time.time()
        self._issues_congestion(rudy, per_net, routed_util, gr_util)
        self._t("congestion", t)
        t = time.time()
        self._issues_crossings(xpairs)
        self._t("crossings", t)
        t = time.time()
        self._issues_escape()
        self._t("escape", t)
        t = time.time()
        metrics["semantic"].update(self._issues_decaps(graph))
        metrics["semantic"].update(self._issues_crystals())
        metrics["semantic"].update(self._issues_diffpairs())
        self._t("semantic", t)

        self.issues.sort(key=lambda i: -i["severity"])
        counters = Counter()
        prefix = {"unrouted": "UR", "dangling_copper": "DC", "congestion": "CG", "crossing": "XB", "pin_escape": "PE",
                  "decap_loop": "DL", "crystal": "XT", "diffpair": "DP", "detour": "DT", "plane_net_traces": "PT"}
        for i in self.issues:
            p = prefix.get(i["kind"], "IS")
            counters[p] += 1
            i["id"] = f"{p}{counters[p]}"
        for r in self.rules:
            iss = r.pop("_issue", None)
            r["issue"] = iss["id"] if iss else None
        self.timing["total"] = round(time.time() - t0, 3)
        return {
            "meta": {"tool": "free-router", "version": __version__, "phase": "P2-global-route",
                     "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "units": "mil (lengths in *_mm fields are mm)",
                     "inputs": {k: v for k, v in b.source.items() if k != "spec"}, "config": cfg,
                     "board": {"outline": _rect(b.outline), "layers": b.layers, "planes": b.planes,
                               "fixed": sorted(r for r, c in b.comps.items() if c.fixed)},
                     "timing_s": self.timing},
            "metrics": metrics,
            "issues": self.issues,
            "rules_proposed": self.rules,
            "_maps": {"rudy": rudy, "routed": routed_util, "global": gr_util, "grid": self.grid},
        }

    # ------------------------------------------------------------------ routing-based issues
    def _issues_connectivity(self, conn):
        for u in conn["unrouted"]:
            a, c = u["from"].split(".")[0], u["to"].split(".")[0]
            self.add("unrouted", 1.0, nets=[u["net"]], region=_rect((u["at"][0] - 50, u["at"][1] - 50, u["at"][0] + 50, u["at"][1] + 50)),
                     blame=[{"ref": a, "score": 0.5, "why": f"{u['from']} not connected"},
                            {"ref": c, "score": 0.5, "why": f"{u['to']} not connected"}],
                     detail={"from": u["from"], "to": u["to"], "gap_mm": _r(u["gap"] * MIL2MM, 2),
                             "isolated_pads": u["pads_isolated"]},
                     suggestions=[])
        for d in conn["dangling"]:
            self.add("dangling_copper", 0.25, nets=[d["net"]], region=_rect(d["bbox"]), blame=[],
                     detail={"segments": d["segments"]},
                     suggestions=[{"action": "delete_copper", "net": d["net"], "rect": _rect(d["bbox"]),
                                   "why": "copper island not connected to any pad"}])

    def _detours(self, lens):
        allr, bad = [], []
        for net, pads in routing_nets(self.b).items():
            L = lens.get(net, 0.0)
            if L <= 0:
                continue
            M = sum(e[2] for e in mst_edges([(p.x, p.y) for p in pads]))
            if M <= 1:
                continue
            r = {"net": net, "routed": L, "mst": M, "ratio": L / M, "extra_mm": (L - M) * MIL2MM}
            allr.append(r)
            if r["ratio"] >= self.cfg["detour_ratio"] and r["extra_mm"] >= self.cfg["detour_min_mm"]:
                bad.append(r)
        bad.sort(key=lambda r: -r["extra_mm"])
        return {"all": allr, "bad": bad}

    def _gr_detours(self):
        """Detours predicted by the global router (pre-route boards)."""
        bad = []
        for net, r in self.gr.net_report().items():
            if r["ideal_mm"] <= 0:
                continue
            ratio = r["wire_mm"] / r["ideal_mm"]
            extra = r["wire_mm"] - r["ideal_mm"]
            if ratio >= self.cfg["detour_ratio"] and extra >= self.cfg["detour_min_mm"]:
                bad.append({"net": net, "routed": r["wire_mm"] / MIL2MM, "mst": r["ideal_mm"] / MIL2MM,
                            "ratio": ratio, "extra_mm": extra, "vias": r["vias"]})
        bad.sort(key=lambda r: -r["extra_mm"])
        return bad

    def _issues_plane_traces(self):
        """Plane nets (GND / power pours) carried as long traces on signal layers: usually the autorouter was not
        told about the plane, so it burns routing space and vias on nets that should just drop a via to the pour."""
        b = self.b
        vias = defaultdict(list)
        for v in b.vias:
            vias[v.net].append((v.x, v.y))
        per = defaultdict(lambda: {"long": Counter(), "stub": 0.0, "segs": [], "n": 0})
        for s in b.segs:
            if not b.is_plane_net(s.net) or s.layer in b.planes.get(s.net, []):
                continue
            d = per[s.net]
            near_via = any(min(math.hypot(s.x1 - x, s.y1 - y), math.hypot(s.x2 - x, s.y2 - y)) < 12
                           for x, y in vias[s.net])
            if near_via and s.length < 80:
                d["stub"] += s.length  # pad -> via fanout stub: that is the intended pattern
                continue
            d["long"][s.layer] += s.length
            d["segs"].append(s)
        for net, d in sorted(per.items(), key=lambda kv: -sum(kv[1]["long"].values())):
            mm = sum(d["long"].values()) * MIL2MM
            if mm < self.cfg["plane_trace_min_mm"]:
                continue
            xs = [v for s in d["segs"] for v in (s.x1, s.x2)]
            ys = [v for s in d["segs"] for v in (s.y1, s.y2)]
            layers = sorted(d["long"])
            self.add("plane_net_traces", min(1.0, mm / 300.0), nets=[net],
                     region=_rect((min(xs), min(ys), max(xs), max(ys))), blame=[],
                     detail={"trace_mm_by_layer": {k: _r(v * MIL2MM) for k, v in sorted(d["long"].items())},
                             "fanout_stub_mm": _r(d["stub"] * MIL2MM), "vias": len(vias[net]),
                             "plane_layers": b.planes[net]},
                     suggestions=[{"action": "routing_setup", "net": net,
                                   "why": f"{net} has a pour on {', '.join(b.planes[net])} but {mm:.0f} mm of it is "
                                          f"routed as traces on {', '.join(layers)}: declare the plane in the "
                                          "autorouter input (DSN plane / power layer) or exclude the net and fan "
                                          "out each SMD pad with a short stub + via to the pour"}])
            self.rule(type="plane_fanout", net=net, layers=b.planes[net],
                      why="connect by via to the pour, do not route as traces")

    def _issues_detour(self, bad, source="routed"):
        nets = self.b.nets()
        for r in bad[:12]:
            pads = nets[r["net"]]
            comps = sorted({p.comp for p in pads})
            xs, ys = [p.x for p in pads], [p.y for p in pads]
            sugg = []
            movable = [c for c in comps if _movable(self.b, c)]
            # pull the smallest movable part toward the centroid of its partners on this net
            movable.sort(key=lambda c: len(self.b.comps[c].pads))
            for ref in movable[:1]:
                c = self.b.comps[ref]
                others = [p for p in pads if p.comp != ref]
                if not others:
                    continue
                cx, cy = sum(p.x for p in others) / len(others), sum(p.y for p in others) / len(others)
                tx, ty = c.x + 0.5 * (cx - c.x), c.y + 0.5 * (cy - c.y)
                t, _ = find_legal_near(self.b, c, tx, ty, [c.rot], step=20.0, radius=200.0)
                if t is not None and self.cfg["whatif"]:
                    mv = [{"ref": ref, "x": t.x, "y": t.y}]
                    ev = self._eval(mv)
                    if improves(ev["gain"]) > 0 or self.gr is not None:
                        ev = self._verify(mv, ev)
                        if improves(ev["gain"]) > 0:
                            sugg.append(self._move_dict(t, f"pull toward partners on {r['net']}", ev))
            sev = min(1.0, (r["ratio"] - 1) / 4 + r["extra_mm"] / 60)
            det = {"source": source, "routed_mm": _r(r["routed"] * MIL2MM), "ideal_mm": _r(r["mst"] * MIL2MM),
                   "ratio": _r(r["ratio"], 2)}
            if "vias" in r:
                det["vias"] = r["vias"]
            self.add("detour", sev * (0.7 if source == "routed" else 0.5), nets=[r["net"]],
                     region=_rect((min(xs), min(ys), max(xs), max(ys))),
                     blame=[{"ref": c, "score": round(1 / len(comps), 3), "why": f"endpoint of {r['net']}"} for c in comps],
                     detail=det, suggestions=sugg)

    # ------------------------------------------------------------------ congestion
    def _issues_congestion(self, rudy, per_net, routed_util, gr_util=None):
        cfg, b, g = self.cfg, self.b, self.grid
        sources = []
        if routed_util is not None:
            sources.append(("routed", routed_util, cfg["routed_thr"]))
        if gr_util is not None and gr_util.shape == rudy.shape:
            sources.append(("global", gr_util, cfg["gr_util_thr"]))
        else:
            sources.append(("rudy", rudy, cfg["rudy_thr"]))
        taken = []
        for src, util, thr in sources:
            for h in hotspots(util, g, thr)[: cfg["max_hotspots"]]:
                rect = h["rect"]
                if any(_overlap_frac(rect, r) > 0.5 for r in taken):
                    continue  # already reported from the routed map
                taken.append(rect)
                cells = set(h["cells"])
                if src == "routed":
                    w = Counter()
                    for s in b.segs:
                        if b.is_plane_net(s.net) and s.layer in b.planes.get(s.net, []):
                            continue
                        n = max(1, int(s.length / (g.cell / 4)))
                        for k in range(n):
                            tt = (k + 0.5) / n
                            if g.idx(s.x1 + tt * (s.x2 - s.x1), s.y1 + tt * (s.y2 - s.y1)) in cells:
                                w[s.net] += s.length / n
                    vias = sum(1 for v in b.vias if g.idx(v.x, v.y) in cells)
                elif src == "global":
                    w = Counter(self.gr.nets_in_cells(cells))
                    vias = None
                else:
                    w = Counter({n: float(sum(m[c] for c in cells)) for n, m in per_net.items()})
                    w = Counter({k: v for k, v in w.items() if v > 1e-3})
                    vias = None
                blame = self._blame_from_nets(dict(w.most_common(12)), rect)
                center = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
                sugg = []
                for bl in blame[:4]:
                    if len(sugg) >= 2:
                        break
                    s = self._try_shift(bl["ref"], center)
                    if s:
                        sugg.append(s)
                top_nets = [n for n, _ in w.most_common(10)]
                pitch = b.rules.pitch_of("")
                sev = min(1.0, h["overflow"] / 3.0) * (0.6 + 0.4 * min(1.0, h["peak"] / 1.5))
                det = {"source": src, "peak_util": _r(h["peak"], 2), "mean_util": _r(h["mean"], 2),
                       "cells": len(h["cells"]), "overflow": _r(h["overflow"], 2), "nets_through": len(w)}
                if vias is not None:
                    det["vias_in_region"] = vias
                self.add("congestion", sev, region=_rect(rect), nets=top_nets, blame=blame, detail=det,
                         suggestions=sugg)
                if len(w) >= 4:
                    self.rule(type="reserve_channel", region=_rect(rect), min_width_mil=round(len(w) * pitch, 1),
                              nets=top_nets, why=f"{len(w)} nets squeeze through a {src} hotspot")

    # ------------------------------------------------------------------ crossings
    def _issues_crossings(self, xpairs):
        per_comp, bundles = crossing_summary(self.b, xpairs)
        done = set()
        for (a, c), pairs in sorted(bundles.items(), key=lambda kv: -len(kv[1])):
            if len(pairs) < 2:
                continue
            nets = sorted({n for p in pairs for n in p})
            sugg = []
            for ref in sorted((a, c), key=lambda r: len(self.b.comps[r].pads)):
                s = self._try_rotations(ref)
                if s:
                    sugg.append(s)
                    done.add(ref)
            xs = [p.x for r in (a, c) for p in self.b.comps[r].pads if p.net in nets]
            ys = [p.y for r in (a, c) for p in self.b.comps[r].pads if p.net in nets]
            self.add("crossing", min(1.0, len(pairs) / 6), nets=nets,
                     region=_rect((min(xs), min(ys), max(xs), max(ys))) if xs else None,
                     blame=[{"ref": a, "score": 0.5, "why": f"pin order vs {c}: {len(pairs)} twisted air-wire pairs"},
                            {"ref": c, "score": 0.5, "why": f"pin order vs {a}: {len(pairs)} twisted air-wire pairs"}],
                     detail={"twisted_pairs": len(pairs), "bundle": [a, c]}, suggestions=sugg)
            if sugg:
                best = max(sugg, key=lambda s: improves(s["gain"]))
                self.rule(**{"type": "orient", "ref": best["ref"], "allowed": [best["rot"]],
                                   "why": f"untwists bundle {a}-{c}"})
        # parts with many crossings that are not explained by a twisted bundle
        for ref, n in per_comp.most_common(6):
            if ref in done or n < 4 or not _movable(self.b, ref) or len(self.b.comps[ref].pads) > 16:
                continue
            s = self._try_rotations(ref)
            if s:
                self.add("crossing", min(1.0, n / 12), nets=[], region=_rect(self.b.comps[ref].bbox),
                         blame=[{"ref": ref, "score": 1.0, "why": f"{n} air-wire crossings touch its pins"}],
                         detail={"crossings": n}, suggestions=[s])

    # ------------------------------------------------------------------ pin escape
    def _issues_escape(self):
        cfg = self.cfg
        for e in escape_analysis(self.b, cfg["escape_min_pads"], cfg["escape_depth"]):
            if e["signal_escapes"] < 3:
                continue
            if e["blocked_frac"] < 0.15 and e["pressure"] < 0.8:
                continue
            sev = min(1.0, e["blocked_frac"] * 1.5 + max(0.0, e["pressure"] - 0.5)) * min(1.0, e["signal_escapes"] / 8)
            sugg = []
            ox, oy = outward(e["side"])
            band = e["band"]
            for ref in e["unrelated"][:4]:
                c = self.b.comps.get(ref)
                if not c or not _movable(self.b, ref):
                    continue
                half = max(c.bbox[2] - c.bbox[0], c.bbox[3] - c.bbox[1]) / 2
                if ox:
                    tx = (band[0] if ox < 0 else band[2]) + ox * (half + 20)
                    ty = c.y
                else:
                    tx = c.x
                    ty = (band[1] if oy < 0 else band[3]) + oy * (half + 20)
                t, _ = find_legal_near(self.b, c, tx, ty, [c.rot, (c.rot + 90) % 360], step=20.0, radius=240.0)
                if t is None:
                    continue
                mv = [{"ref": ref, "x": t.x, "y": t.y, "rot": t.rot}]
                ev = self._verify(mv, self._eval(mv))
                sugg.append(self._move_dict(t, f"clear {e['ref']} {e['side']} escape band", ev))
            self.add("pin_escape", sev, region=_rect(band), nets=[],
                     blame=[{"ref": r, "score": round(1 / max(1, len(e["unrelated"])), 3), "fixed": self.b.comps[r].fixed,
                             "why": f"unrelated part inside {e['ref']} {e['side']} escape band"} for r in e["unrelated"]],
                     detail={"part": e["ref"], "side": e["side"], "pins": e["pins"], "signal_escapes": e["signal_escapes"],
                             "plane_pins": e["plane_pins"], "blocked_frac": _r(e["blocked_frac"], 2),
                             "pressure": _r(e["pressure"], 2), "related_parts": e["related"]},
                     suggestions=sugg)
            if e["unrelated"]:
                self.rule(**{"type": "keepout", "rect": _rect(band), "except_nets_of": f"{e['ref']}:{e['side']}",
                                   "why": f"keep {e['ref']} {e['side']} pin-escape band free of unrelated parts"})

    # ------------------------------------------------------------------ semantic
    def _issues_decaps(self, graph):
        cfg = self.cfg
        res = decap_analysis(self.b, graph, cfg["decap_max"])
        out = {"decaps": len(res), "decaps_far": sum(1 for r in res if r["excess"] > 0),
               "decap_dist_p50_mm": _r(np.percentile([r["dist"] for r in res], 50) * MIL2MM, 2) if res else None,
               "decap_dist_max_mm": _r(max((r["dist"] for r in res), default=0) * MIL2MM, 2)}
        by_ic = defaultdict(list)
        for r in res:
            if r["excess"] > 0:
                by_ic[r["ic_pin"].split(".")[0]].append(r)
        for ic, rows in by_ic.items():
            rows.sort(key=lambda r: -r["excess"])
            # greedy sequential targets so suggestions do not collide with each other
            work = self.b
            moves, sugg = [], []
            for r in rows[:12]:
                cap = work.comps[r["cap"]]
                if cap.fixed:
                    continue
                t, info = decap_target(work, cap, work.pad(r["ic_pin"]))
                if t is None:
                    sugg.append({"action": "make_room", "ref": r["cap"], "near_pin": r["ic_pin"],
                                 "target": _rect(info["target"]), "why": "no legal spot next to the pin"})
                    continue
                moves.append({"ref": cap.ref, "x": t.x, "y": t.y, "rot": t.rot})
                work = with_moves(work, [moves[-1]])
                new_d = min(math.hypot(p.x - work.pad(r["ic_pin"]).x, p.y - work.pad(r["ic_pin"]).y)
                            for p in t.pads if p.net == r["net"])
                sugg.append({"ref": cap.ref, "comp": t, "extra": {"near_pin": r["ic_pin"], "side": info["side"],
                                                                   "dist_before_mm": _r(r["dist"] * MIL2MM, 2),
                                                                   "dist_after_mm": _r(new_d * MIL2MM, 2)}})
            final = []
            for s in sugg:
                if "comp" not in s:
                    final.append(s)
                    continue
                if cfg["whatif"]:
                    mv = [{"ref": s["ref"], "x": s["comp"].x, "y": s["comp"].y, "rot": s["comp"].rot}]
                    ev = self._verify(mv, self._eval(mv))
                else:
                    ev = {"gain": {}, "legal": True, "blocked_by": {}}
                final.append(self._move_dict(s["comp"], f"place next to {s['extra']['near_pin']}", ev, s["extra"]))
            batch = None
            if moves and cfg["whatif"]:
                ev = self._verify(moves, self._eval(moves))
                batch = {"moves": len(moves), "gain": ev["gain"], "legal": ev["legal"],
                         "verified_by": ev.get("verified_by", "proxy")}
            excess = sum(r["excess"] for r in rows)
            self.add("decap_loop", min(1.0, excess / (cfg["decap_max"] * 6)), nets=sorted({r["net"] for r in rows}),
                     region=_rect(self.b.comps[ic].bbox),
                     blame=[{"ref": r["cap"], "score": round(r["excess"] / excess, 3) if excess else 0,
                             "why": f"{r['dist'] * MIL2MM:.1f} mm from {r['ic_pin']} ({r['net']})"
                                    + (f", copper path {r['path'] * MIL2MM:.1f} mm/{r['path_vias']} vias"
                                       if r.get("path") is not None else "")} for r in rows],
                     detail={"part": ic, "caps_far": len(rows), "limit_mm": _r(cfg["decap_max"] * MIL2MM, 2),
                             "batch_gain": batch},
                     suggestions=final)
            for r in rows:
                self.rule(**{"type": "near", "ref": r["cap"], "pin": r["ic_pin"],
                                   "max_mil": cfg["decap_max"], "why": f"decoupling for {r['ic_pin']} ({r['net']})"})
        return out

    def _issues_crystals(self):
        res = crystal_analysis(self.b, self.cfg["xtal_max"])
        by_x = defaultdict(list)
        for r in res:
            by_x[r["xtal"]].append(r)
        for xt, rows in by_x.items():
            bad = [r for r in rows if r["excess"] > 0]
            if not bad:
                continue
            c = self.b.comps[xt]
            pins = [self.b.pad(r["ic_pin"]) for r in rows]
            ic = self.b.comps[pins[0].comp]
            sugg = []
            if _movable(self.b, xt):
                from .escape import side_of
                ox, oy = outward(side_of(ic, pins[0]))
                mx, my = sum(p.x for p in pins) / len(pins), sum(p.y for p in pins) / len(pins)
                pw = max(pins[0].w, pins[0].h) / 2
                half = max(c.bbox[2] - c.bbox[0], c.bbox[3] - c.bbox[1]) / 2
                tx, ty = mx + ox * (pw + 60 + half), my + oy * (pw + 60 + half)
                t, _ = find_legal_near(self.b, c, tx, ty, [c.rot, (c.rot + 90) % 360], step=10.0, radius=250.0)
                if t is not None:
                    mv = [{"ref": xt, "x": t.x, "y": t.y, "rot": t.rot}]
                    ev = self._verify(mv, self._eval(mv))
                    new_d = max(min(math.hypot(p.x - q.x, p.y - q.y) for p in t.pads if p.net == r["net"])
                                for r in rows for q in [self.b.pad(r["ic_pin"])])
                    sugg.append(self._move_dict(t, f"crystal next to {', '.join(r['ic_pin'] for r in rows)}", ev,
                                                {"dist_before_mm": _r(max(r["dist"] for r in rows) * MIL2MM, 2),
                                                 "dist_after_mm": _r(new_d * MIL2MM, 2)}))
            worst = max(r["dist"] for r in rows)
            loads = sorted({(x, _r(d * MIL2MM, 2)) for r in rows for x, d in r["load_caps"]})
            self.add("crystal", min(1.0, 0.3 + max(r["excess"] for r in rows) / 250),
                     nets=[r["net"] for r in rows], region=_rect(c.bbox),
                     blame=[{"ref": xt, "score": 1.0,
                             "why": ", ".join(f"{r['net']} {r['dist'] * MIL2MM:.1f} mm to {r['ic_pin']}" for r in rows)}],
                     detail={"dist_mm": _r(worst * MIL2MM, 2), "limit_mm": _r(self.cfg["xtal_max"] * MIL2MM, 2),
                             "load_caps_dist_mm": loads},
                     suggestions=sugg)
            self.rule(type="near", ref=xt, pin=bad[0]["ic_pin"], max_mil=self.cfg["xtal_max"],
                      why="crystal trace length")
            for x, _ in loads:
                self.rule(type="near", ref=x, pin=f"{xt}.*", max_mil=150.0, why="crystal load cap next to crystal")
        return {"crystals": len(by_x),
                "crystal_dist_max_mm": _r(max((r["dist"] for r in res), default=0) * MIL2MM, 2)}

    def _issues_diffpairs(self):
        cfg = self.cfg
        res = diffpair_analysis(self.b, cfg["diff_skew_mm"])
        worst = 0.0
        for r in res:
            problems, sev = [], 0.0
            if r["split_pins"]:
                problems.append("pair pins not adjacent on " + ", ".join(f"{c} ({d * MIL2MM:.1f} mm)" for c, d in r["split_pins"]))
                sev = max(sev, 0.5)
            if self.b.routed and "skew" in r:
                skew_mm = r["skew"] * MIL2MM
                worst = max(worst, skew_mm)
                factor = 0.4 if r["multidrop"] else 1.0
                if skew_mm > r["max_skew_mm"]:
                    problems.append(f"length skew {skew_mm:.2f} mm > {r['max_skew_mm']} mm"
                                    + (" (multi-drop: tree length)" if r["multidrop"] else ""))
                    sev = max(sev, factor * min(1.0, 0.3 + skew_mm / (10 * r["max_skew_mm"])))
                if (r["len_p"] + r["len_n"]) * MIL2MM > 10 and r["coupling"] < cfg["diff_coupling_min"]:
                    problems.append(f"only {r['coupling']:.0%} of length is coupled")
                    sev = max(sev, factor * (cfg["diff_coupling_min"] - r["coupling"]) * 1.2)
                if r["vias_p"] != r["vias_n"]:
                    problems.append(f"via count P/N {r['vias_p']}/{r['vias_n']}")
                    sev = max(sev, 0.3 * factor)
            if not problems:
                continue
            nets = self.b.nets()
            comps = sorted({p.comp for n in (r["p"], r["n"]) for p in nets.get(n, [])})
            pads = [p for n in (r["p"], r["n"]) for p in nets.get(n, [])]
            det = {k: (_r(v * MIL2MM, 2) if k in ("len_p", "len_n", "skew") else v) for k, v in r.items()
                   if k not in ("split_pins", "connector_pin_gap")}
            if "coupling" in det:
                det["coupling"] = _r(det["coupling"], 2)
            if r["connector_pin_gap"]:
                det["connector_pin_gap_mm"] = [(c, _r(d * MIL2MM, 2)) for c, d in r["connector_pin_gap"]]
                sev *= 0.6  # coupling is limited by the connector pinout
            det["problems"] = problems
            self.add("diffpair", sev, nets=[r["p"], r["n"]],
                     region=_rect((min(p.x for p in pads), min(p.y for p in pads), max(p.x for p in pads), max(p.y for p in pads))),
                     blame=[{"ref": c, "score": round(1 / len(comps), 3), "why": "pair endpoint"} for c in comps],
                     detail=det, suggestions=[])
            self.rule(**{"type": "diff_pair", "p": r["p"], "n": r["n"], "same_layer": True,
                               "max_skew_mm": r["max_skew_mm"], "why": "; ".join(problems)})
        return {"diff_pairs": len(res), "diff_worst_skew_mm": _r(worst, 2)}


def _overlap_frac(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / max(1.0, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))


def analyze(board: Board, cfg: dict | None = None) -> dict:
    return Analyzer(board, cfg).run()
