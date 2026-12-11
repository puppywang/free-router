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
from . import constraints as cons
from . import history as hist
from .congestion import Grid, hotspots, mst_edges, routed_map, routing_nets, rudy_map, total_overflow
from .copper import CopperGraph, connectivity_report, net_routed_length
from .crossing import airwires, crossing_summary, crossings
from .escape import escape_analysis, outward
from .groute import GlobalRouter
from .model import Board
from .placement import find_legal_near, legal, rect_overlap, transformed, with_moves
from .semantic import crystal_analysis, decap_analysis, decap_target, diffpair_analysis, series_parts
from .si import SI_DEFAULTS, run_si
from .whatif import ProxyModel, improves

MIL2MM = 0.0254

DETOUR_MIN_MST = 40.0  # mil

# Pre-route estimate of the routed score (bench score without the diff-pair part), from the step 2a calibration
# (docs/roadmap.md): global-route wire length ranks routed length well; air-wire crossings rank routed vias better
# than the global router's own via count, which swings with its settings. Overflow terms are kept for congested
# boards but were not exercised by the calibration (no variant overflowed).
ROUTE_COST_WEIGHTS = {"gr_wire_mm": 0.05, "crossings": 0.3, "gr_overflow": 20.0, "gr_overflow_fanout": 5.0}


def route_cost(metrics: dict) -> dict | None:
    """Estimated routing cost (lower is better) from placement + global-route metrics; None without a global route."""
    g, p = metrics.get("global_route"), metrics.get("placement") or {}
    if not g:
        return None
    vals = {"gr_wire_mm": g.get("wire_mm"), "crossings": p.get("crossings"), "gr_overflow": g.get("overflow"),
            "gr_overflow_fanout": g.get("overflow_fanout")}
    parts = {k: _r(w * (vals[k] or 0), 1) for k, w in ROUTE_COST_WEIGHTS.items()}
    return {"value": _r(sum(parts.values()), 1), "parts": parts}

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
    "diff_skew_slow_mm": 10.0,  # CAN / LIN / RS-485 pairs (names matching CAN|LIN|RS485)
    "diff_coupling_min": 0.6,
    "whatif": True,
    "engine": "global",       # "global" = global router for congestion / detours / what-if; "proxy" = RUDY only
    "gr_wrong_way": 2.5,      # cost factor for wiring against a layer's preferred direction
    "gr_via_cost": 4.0,       # via cost in gcell lengths
    "gr_iters": 30,
    "gr_util_thr": 0.9,       # global-route edge utilisation considered hot
    "gr_verify_top": 2,       # proxy-screened candidates per part verified by global routing
    "plane_trace_min_mm": 30.0,
    "bundle_max": 8,          # moves in the recommended jointly-legal bundle
    "history_tol_mil": 20.0,  # a suggestion matches a tried move (analyze --history) within this distance
    "si": True,               # post-route signal-integrity checks (free_router/si.py) when the board is routed
    **SI_DEFAULTS,            # their thresholds (si_*)
    # "decap_owner": {"C30": "U3"} or {"C30": "U3.5"}  -- which IC (pin) a decoupling cap serves
    # "decap_ignore": ["C26"]                           -- caps that are not decoupling (filters, bulk elsewhere)
}

# issue kinds whose move suggestions follow from a rule (distance to a pin, a free escape band, a pair layout, an
# accepted constraint) rather than from a routing gain: a tabu match demotes them instead of dropping them
RULE_DRIVEN = ("decap_loop", "crystal", "pin_escape", "diffpair", "constraint")

# issue kinds this version can report (diff uses it to tell "new problem" from "new check")
CHECKS = ("unrouted", "dangling_copper", "congestion", "crossing", "pin_escape", "decap_loop", "crystal", "diffpair",
          "detour", "plane_net_traces", "constraint")
SI_CHECKS = ("si_reference", "si_return_path", "si_stub", "si_via_stub", "si_diffpair")  # only when routed and cfg si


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
        self._proxy = None
        self.gr = None
        # accepted constraints: floorplan.json "constraints" (+ cfg "constraints", e.g. from --config)
        self.cwarn: list = []
        spec_c = board.source.get("spec", {}).get("constraints") or []
        extra = self.cfg.pop("constraints", None) or []
        self.constraints = cons.load((spec_c if isinstance(spec_c, list) else []) + list(extra), self.cwarn)
        self.cidx = cons.index(board, self.constraints, self.cwarn) if self.constraints else None
        self.rejected: list = []  # suggestions dropped because they would violate an accepted constraint
        # tabu memory (analyze --history / cfg "history": a path or an already loaded history)
        h = self.cfg.pop("history", None)
        self.history_path = h if isinstance(h, str) else None
        self.history = hist.load(h) if isinstance(h, str) else (h or hist.empty())
        self.tabu: list = []  # suggestions that match a move tried before without improvement

    # ------------------------------------------------------------------ helpers
    def _t(self, name, t0):
        self.timing[name] = round(time.time() - t0, 3)

    @property
    def proxy(self) -> ProxyModel:
        if self._proxy is None:
            self._proxy = ProxyModel(self.b, self.grid, self.cfg["rudy_thr"], self.cfg["plane_factor"])
        return self._proxy

    @property
    def base(self):
        return self.proxy.base

    def _eval(self, moves):
        return self.proxy.evaluate(moves)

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
        c0 = self.b.comps[comp.ref]
        d = {"action": "move" if comp.rot == c0.rot else "move_rotate", "ref": comp.ref,
             "from": [round(c0.x, 1), round(c0.y, 1), round(c0.rot, 1)],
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
        # a "move" onto the part's current pose is not a suggestion
        kw["suggestions"] = [s for s in kw.get("suggestions", [])
                             if not (s.get("action") == "move" and math.hypot(s.get("dx", 99), s.get("dy", 99)) < 10.0)]
        issue = {"kind": kind, "severity": round(float(min(1.0, max(0.0, severity))), 3), **kw}
        issue["suggestions"] = self._filter_suggestions(issue, issue["suggestions"])
        self.issues.append(issue)
        return issue

    # ------------------------------------------------------------------ accepted constraints
    def _filter_suggestions(self, issue, suggs):
        """Drop moves that would newly violate (or worsen) an accepted constraint; a group (crystal + load caps)
        is judged together and dropped together."""
        if self.cidx is None and not self.history["entries"]:
            return suggs
        groups = defaultdict(list)
        for s in suggs:
            if s.get("action") in ("move", "move_rotate") and s.get("ref") in self.b.comps:
                groups[s.get("group") or id(s)].append(s)
        drop, demote = set(), set()
        for g in groups.values():
            mv = [{"ref": s["ref"], "x": s["x"], "y": s["y"], "rot": s["rot"]} for s in g]
            bad = self.cidx.worsened(self.b, with_moves(self.b, mv), [m["ref"] for m in mv]) if self.cidx else []
            tried = [e for e in (hist.match(self.history, m, self.cfg["history_tol_mil"]) for m in mv)
                     if e is not None and e.get("verdict") in ("worse", "tie")]
            if tried and not bad:
                e = tried[0]
                info = {"verdict": e["verdict"], "source": e.get("source"), "time": e.get("time"),
                        "delta": e.get("delta") or {}, "moves_in_entry": len(e.get("moves", []))}
                action = "demoted" if issue["kind"] in RULE_DRIVEN else "dropped"
                (demote if action == "demoted" else drop).update(id(s) for s in g)
                for s in g:
                    if action == "demoted":
                        s["tabu"] = info
                    self.tabu.append({"_issue": issue, "ref": s["ref"], "to": {"x": s["x"], "y": s["y"], "rot": s["rot"]},
                                      "why": s.get("why"), "action": action, **info})
            if bad:
                drop |= {id(s) for s in g}
                for s in g:
                    self.rejected.append({"_issue": issue, "ref": s["ref"], "to": {"x": s["x"], "y": s["y"], "rot": s["rot"]},
                                          "why": s.get("why"), "violates": [
                                              {"constraint": c["id"], "type": c["type"], "before_mil": a, "after_mil": b}
                                              for c, a, b in bad]})
        keep = [s for s in suggs if id(s) not in drop]
        return [s for s in keep if id(s) not in demote] + [s for s in keep if id(s) in demote]

    def _bundle_veto(self, unit, trial, new_pose):
        """Extra bundle filter (hook in _suggested_moves): reason to skip this unit, or None."""
        tabu = [m for m in unit if m.get("_s", {}).get("tabu")]
        if tabu:
            return f"tried before without improvement ({tabu[0]['_s']['tabu']['verdict']}, history)"
        if self.cidx is not None:
            bad = self.cidx.worsened(self.b, trial, list(new_pose))
            if bad:
                ids = ", ".join(sorted({c["id"] for c, _, _ in bad}))
                for m in unit:
                    self.rejected.append({"issue": m["issue"], "ref": m["ref"], "to": dict(m["to"]), "why": m["why"],
                                          "in_bundle": True, "violates": [
                                              {"constraint": c["id"], "type": c["type"], "before_mil": a, "after_mil": b}
                                              for c, a, b in bad]})
                return f"together with the bundle it violates accepted constraint {ids}"
        return None

    def _no_whatif(self):
        return {"gain": {}, "legal": True, "blocked_by": {}}

    def _ev(self, mv):
        return self._verify(mv, self._eval(mv)) if self.cfg["whatif"] else self._no_whatif()

    def _push_out(self, c, rect, margin=10.0):
        """Nearest legal pose of part c (same rotation) whose body is clear of rect, or None."""
        b = c.bbox
        shifts = [(rect[0] - b[2] - margin, 0.0), (rect[2] - b[0] + margin, 0.0),
                  (0.0, rect[1] - b[3] - margin), (0.0, rect[3] - b[1] + margin)]
        for dx, dy in sorted(shifts, key=lambda d: abs(d[0]) + abs(d[1])):
            t, _ = find_legal_near(self.b, c, c.x + dx, c.y + dy, [c.rot], step=10.0, radius=120.0)
            if t is not None and rect_overlap(t.bbox, rect) == 0:
                return t
        return None

    def _near_target(self, c, pad):
        """Legal pose of part c just outside the pin row of pad (as decap placement does), or None."""
        if c.is_two_pin:
            return decap_target(self.b, c, pad)[0]
        from .escape import side_of
        ox, oy = outward(side_of(self.b.comps[pad.comp], pad))
        half = max(c.bbox[2] - c.bbox[0], c.bbox[3] - c.bbox[1]) / 2
        off = max(pad.w, pad.h) / 2 + 25 + half
        return find_legal_near(self.b, c, pad.x + ox * off, pad.y + oy * off, [c.rot, (c.rot + 90) % 360],
                               step=10.0, radius=250.0)[0]

    def _issues_constraints(self):
        """Accepted constraints the current placement violates, with a fix where one is obvious."""
        if self.cidx is None:
            return {}
        b = self.b
        vs = self.cidx.check(b)
        moved = {s["ref"]: i for i in self.issues for s in i.get("suggestions", [])
                 if s.get("action") in ("move", "move_rotate")}
        for v in vs:
            c, t, amt = v["constraint"], v["type"], v["amount_mil"]
            sugg, also = [], None
            if t == "near":
                ref, tref = v["refs"]
                region = _union_rect([b.comps[ref].bbox, b.comps[tref].bbox])
                sev = 0.5 + 0.5 * min(1.0, amt / max(50.0, c["max_mil"]))
                if ref in moved:
                    also = moved[ref]
                elif _movable(b, ref):
                    tgt = b.pad(v["target_pad"])
                    tc = self._near_target(b.comps[ref], tgt)
                    if tc is not None:
                        mv = [{"ref": ref, "x": tc.x, "y": tc.y, "rot": tc.rot}]
                        after = self.cidx.amounts(with_moves(b, mv), [ref]).get(c["id"], 0.0)
                        if after < amt:
                            d_after = c["max_mil"] + after
                            sugg.append(self._move_dict(tc, f"satisfy {c['id']}: within {c['max_mil']:g} mil of "
                                                            f"{c['pin']}", self._ev(mv),
                                                        {"near_pin": v["target_pad"], "constraint": c["id"],
                                                         "dist_before_mm": _r(v["dist_mil"] * MIL2MM, 2),
                                                         "dist_after_mm": _r(d_after * MIL2MM, 2)}))
            elif t == "orient":
                ref = v["refs"][0]
                comp = b.comps[ref]
                region, sev = comp.bbox, 0.6
                if ref in moved:
                    also = moved[ref]
                elif _movable(b, ref):
                    rot = min(v["allowed"], key=lambda a: min(abs(a - comp.rot) % 360, 360 - abs(a - comp.rot) % 360))
                    tc = transformed(comp, comp.x, comp.y, rot)
                    if not legal(b, tc)[0]:
                        tc, _ = find_legal_near(b, comp, comp.x, comp.y, [rot], step=10.0, radius=80.0)
                    if tc is not None:
                        mv = [{"ref": ref, "x": tc.x, "y": tc.y, "rot": tc.rot}]
                        sugg.append(self._move_dict(tc, f"satisfy {c['id']}: rotate to an allowed angle ({rot:g}°)",
                                                    self._ev(mv), {"constraint": c["id"]}))
            else:
                region = v["rect"]
                sev = min(1.0, 0.4 + amt / 200.0)
                for ref in v["refs"][:3]:
                    if ref in moved:
                        also = also or moved[ref]
                        continue
                    tc = self._push_out(b.comps[ref], v["rect"])
                    if tc is None:
                        continue
                    mv = [{"ref": ref, "x": tc.x, "y": tc.y, "rot": tc.rot}]
                    sugg.append(self._move_dict(tc, f"satisfy {c['id']}: move out of the {t.replace('_', ' ')}",
                                                self._ev(mv), {"constraint": c["id"]}))
            det = {"constraint": c["id"], "type": t, "amount_mil": amt, "problems": [v["detail"]]}
            for k in ("dist_mil", "rot", "allowed", "parts", "fixed_inside"):
                if k in v:
                    det[k] = v[k]
            if c.get("why"):
                det["rule_why"] = c["why"]
            if also is not None:
                det["_also"] = also  # resolved to the issue id that already suggests moving the part
            self.add("constraint", sev, region=_rect(region), nets=[], detail=det, suggestions=sugg,
                     blame=[{"ref": r, "score": round(1 / len(v["refs"]), 3), "fixed": b.comps[r].fixed,
                             "why": v["detail"]} for r in v["refs"]])
        return {"violations": len(vs), "penalty_mil": _r(sum(v["amount_mil"] for v in vs))}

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
            metrics["route_cost"] = route_cost(metrics)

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
                "segments": b.track_count(), "arcs": len(b.arcs), "vias": len(b.vias), **self._via_kinds(),
                "total_mm": _r(sum(per_layer.values()) * MIL2MM),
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
            if cfg["si"]:
                t = time.time()
                metrics["si"] = self._issues_si()
                self._t("si", t)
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
        t = time.time()
        cstat = self._issues_constraints()
        self._t("constraints", t)

        self.issues.sort(key=lambda i: -i["severity"])
        counters = Counter()
        prefix = {"unrouted": "UR", "dangling_copper": "DC", "congestion": "CG", "crossing": "XB", "pin_escape": "PE",
                  "decap_loop": "DL", "crystal": "XT", "diffpair": "DP", "detour": "DT", "plane_net_traces": "PT",
                  "constraint": "CN", "si_reference": "SR", "si_return_path": "RP", "si_stub": "SB",
                  "si_via_stub": "VS", "si_diffpair": "SD"}
        for i in self.issues:
            p = prefix.get(i["kind"], "IS")
            counters[p] += 1
            i["id"] = f"{p}{counters[p]}"
        for r in self.rules:
            iss = r.pop("_issue", None)
            r["issue"] = iss["id"] if iss else None
        for i in self.issues:
            if "_also" in i.get("detail", {}):
                i["detail"]["see_issue"] = i["detail"].pop("_also")["id"]
        for x in self.rejected + self.tabu:
            if "_issue" in x:
                x["issue"] = x.pop("_issue")["id"]
        # a rule that is already an accepted constraint is not proposed again; the rest get ids for `rules accept`
        proposed, accepted = [], []
        for r in self.rules:
            dup = cons.duplicate_of(r, self.constraints) if self.constraints else None
            if dup is not None:
                accepted.append({"type": r["type"], "issue": r["issue"], "constraint": dup["id"]})
            else:
                proposed.append({"id": f"R{len(proposed) + 1}", **r})
        self.rules = proposed
        t = time.time()
        moves, bundle = self._suggested_moves()
        self._t("bundle", t)
        self.timing["total"] = round(time.time() - t0, 3)
        return {
            "meta": {"tool": "free-router", "version": __version__, "phase": "P2-global-route",
                     "created": time.strftime("%Y-%m-%dT%H:%M:%S"), "units": "mil (lengths in *_mm fields are mm)",
                     "inputs": {k: v for k, v in b.source.items() if k != "spec"}, "config": cfg,
                     "board": {"outline": _rect(b.outline), "layers": b.layers, "planes": b.planes,
                               "fixed": sorted(r for r, c in b.comps.items() if c.fixed)},
                     "timing_s": self.timing,
                     "checks": list(CHECKS) + (list(SI_CHECKS) if b.routed and cfg["si"] else []),
                     "engine": cfg["engine"], "has_schematic": bool(b.sch),
                     "history": {"path": self.history_path, "entries": len(self.history["entries"])}},
            "metrics": metrics,
            "issues": self.issues,
            "rules_proposed": self.rules,
            "rules_already_accepted": accepted,
            "constraints": {"accepted": len(self.constraints),
                            "placement": len(self.cidx.constraints) if self.cidx else 0,
                            "routing_rules": cons.routing_rules(self.constraints), **cstat,
                            "warnings": self.cwarn},
            "rejected_by_constraint": [{k: v for k, v in x.items() if not k.startswith("_")} for x in self.rejected],
            "tabu": self.tabu,
            "suggested_moves": moves,
            "bundle": bundle,
            "_maps": {"rudy": rudy, "routed": routed_util, "global": gr_util, "grid": self.grid},
        }

    def _via_kinds(self):
        """Split routed vias: signal nets, plane-net vias with copper attached (fan-out), bare plane vias (stitching)."""
        b = self.b
        ends = defaultdict(list)
        for sg in b.segs:
            ends[sg.net] += [(sg.x1, sg.y1), (sg.x2, sg.y2)]
        sig = fan = stitch = 0
        for v in b.vias:
            if not b.is_plane_net(v.net):
                sig += 1
                continue
            r = v.d / 2 + 4
            touch = any(abs(x - v.x) <= r and abs(y - v.y) <= r for x, y in ends[v.net]) or any(
                p.net == v.net and p.rect(4)[0] <= v.x <= p.rect(4)[2] and p.rect(4)[1] <= v.y <= p.rect(4)[3]
                for p in b.pads)
            if touch:
                fan += 1
            else:
                stitch += 1
        return {"vias_signal": sig, "vias_plane_fanout": fan, "vias_stitch": stitch}

    # ------------------------------------------------------------------ cross-issue view
    def _worth(self, m):
        """Benefit - routing cost of one suggestion, in 'via' units (positive = worth doing)."""
        s, kind = m["_s"], m["kind"]
        sc = improves(m["gain"]) if m["gain"] else 0.0
        if s.get("dist_after_mm") is not None and s.get("dist_before_mm") is not None:
            sc += (s["dist_before_mm"] - s["dist_after_mm"]) / (1.5 if kind == "crystal" else 5.0)
        if "pair_gap_before_mm" in s:
            sc += 2.0
        if kind == "pin_escape":
            sc += 0.5 * m["severity"]
        if s.get("constraint"):  # fixes an accepted constraint
            sc += 2.0
        return sc

    def _suggested_moves(self):
        """Flat list of every move suggestion (with from/to pose, conflicts, dependencies) and a recommended bundle:
        a greedy, jointly legal set across issues, evaluated together."""
        b, cfg = self.b, self.cfg
        flat = []
        for i in self.issues:
            for s in i.get("suggestions", []):
                if s.get("action") not in ("move", "move_rotate") or s.get("ref") not in b.comps:
                    continue
                c = b.comps[s["ref"]]
                anchor = (s.get("near_pin") or "").split(".")[0] or s.get("partner")
                flat.append({"issue": i["id"], "kind": i["kind"], "severity": i["severity"], "ref": s["ref"],
                             "value": c.value or None,
                             "from": {"x": round(c.x, 1), "y": round(c.y, 1), "rot": round(c.rot, 1)},
                             "to": {"x": s["x"], "y": s["y"], "rot": s["rot"]},
                             "delta_mm": _r(math.hypot(s["dx"], s["dy"]) * MIL2MM, 2), "legal": s["legal"],
                             "gain": s["gain"], "why": s["why"], "group": s.get("group"),
                             "anchor": anchor if anchor in b.comps and anchor != s["ref"] else None, "_s": s})
        by_ref = defaultdict(list)
        for m in flat:
            by_ref[m["ref"]].append(m)
        for m in flat:
            other = sorted({o["issue"] for o in by_ref[m["ref"]] if o is not m and (
                abs(o["to"]["x"] - m["to"]["x"]) > 1 or abs(o["to"]["y"] - m["to"]["y"]) > 1
                or o["to"]["rot"] != m["to"]["rot"])})
            if other:
                m["conflicts_with"] = m["_s"]["conflicts_with"] = other
            if m["anchor"] and m["anchor"] in by_ref:
                # computed against the anchor's current pose: stale if the anchor is moved too
                m["depends_on"] = m["_s"]["depends_on"] = m["anchor"]
        # units: a group (crystal + load caps) is all-or-nothing
        units, seen = [], {}
        for m in flat:
            k = m["group"] or f"{m['issue']}:{m['ref']}"
            if k not in seen:
                seen[k] = len(units)
                units.append([])
            units[seen[k]].append(m)
        # round-robin: the best unit of every issue (by severity) first, then the rest
        units.sort(key=lambda u: (-u[0]["severity"], -self._worth(u[0])))
        rank, first, rest = Counter(), [], []
        for u in units:
            (first if rank[u[0]["issue"]] == 0 else rest).append(u)
            rank[u[0]["issue"]] += 1
        units = first + rest
        def follow(to, anchor_ref, anchor_to):
            """Carry a target placed next to anchor_ref along with the anchor's move (rigid transform)."""
            a0 = b.comps[anchor_ref]
            dr = (anchor_to["rot"] - a0.rot) % 360
            ca, sa = math.cos(math.radians(dr)), math.sin(math.radians(dr))
            vx, vy = to["x"] - a0.x, to["y"] - a0.y
            return {"x": round(anchor_to["x"] + vx * ca - vy * sa, 1), "y": round(anchor_to["y"] + vx * sa + vy * ca, 1),
                    "rot": round((to["rot"] + dr) % 360, 1)}

        chosen, skipped, used = [], [], {}
        for u in units:
            refs = [m["ref"] for m in u]
            reason = None
            if len(chosen) + len(u) > cfg["bundle_max"]:
                reason = "bundle full"
            elif not all(m["legal"] for m in u):
                reason = "not legal on its own"
            elif any(r in used for r in refs):
                reason = "part already moved by a higher-priority suggestion"
            elif self._worth(u[0]) <= 0:
                reason = "routing cost exceeds the benefit"
            else:
                # targets: own anchors already moved by the bundle -> follow them; chosen parts anchored to a part
                # this unit moves -> they follow it (IC first, then its caps, whatever order they were picked in)
                tos = {m["ref"]: (follow(m["to"], m["anchor"], used[m["anchor"]]) if m.get("anchor") in used
                                  else dict(m["to"])) for m in u}
                upd = {c["ref"]: follow(c["to0"], c["anchor"], tos[c["anchor"]]) for c in chosen
                       if c.get("anchor") in tos}
                new_pose = {**{c["ref"]: c["to"] for c in chosen}, **upd, **tos}
                trial = with_moves(b, [{"ref": r, **t} for r, t in new_pose.items()])
                bad = {r: legal(trial, trial.comps[r])[1] for r in new_pose if not legal(trial, trial.comps[r])[0]}
                if bad:
                    reason = f"collides with other bundle moves: {bad}"
                elif (veto := self._bundle_veto(u, trial, new_pose)):
                    reason = veto
                else:
                    for c in chosen:
                        if c["ref"] in upd:
                            c["to"] = upd[c["ref"]]
                            c["followed"] = c["anchor"]
                    for m in u:
                        e = {**m, "to0": dict(m["to"]), "to": tos[m["ref"]]}
                        if tos[m["ref"]] != m["to"]:
                            e["followed"] = m["anchor"]
                        chosen.append(e)
                        used[m["ref"]] = tos[m["ref"]]
            if reason:
                skipped += [{"issue": m["issue"], "ref": m["ref"], "reason": reason} for m in u]
        for c in chosen:
            if c.get("followed"):
                c["why"] += f" (target carried along with {c['followed']}'s move)"
        bundle = {"moves": [{"ref": m["ref"], **m["to"]} for m in chosen],
                  "detail": [{k: v for k, v in m.items() if not k.startswith("_") and k != "to0"} for m in chosen],
                  "skipped": skipped, "gain": None}
        if chosen and cfg["whatif"]:
            mv = bundle["moves"]
            ev = self._verify(mv, self._eval(mv))
            bundle.update(gain=ev["gain"], legal=ev["legal"], blocked_by=ev["blocked_by"] or None,
                          verified_by=ev.get("verified_by", "proxy"))
        return [{k: v for k, v in m.items() if not k.startswith("_")} for m in flat], bundle

    # ------------------------------------------------------------------ routing-based issues
    def _issues_si(self):
        """Post-route SI checks (si.py) as issues; returns the SI metrics block."""
        res = run_si(self.b, self.cfg)
        if not res.get("enabled"):
            return None
        keep = ("kind", "severity", "id", "nets", "region", "class", "critical")
        for i in res["issues"]:
            det = {"why": i["why"], "class": i["class"], "critical": i["critical"],
                   **{k: v for k, v in i.items() if k not in keep and k != "why"}}
            self.add(i["kind"], i["severity"], nets=i["nets"], region=i.get("region"), blame=[], detail=det,
                     suggestions=[])
        m = {k: v for k, v in res["metrics"].items() if k not in ("critical_nets", "issues", "planes")}
        m["critical_nets"] = len(res["metrics"]["critical_nets"])
        if res["notes"]:
            m["notes"] = res["notes"]
        return m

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
            # ratio against at least 1 mm: two pads of a net side by side would turn any short hop into a huge ratio
            r = {"net": net, "routed": L, "mst": M, "ratio": L / max(M, DETOUR_MIN_MST), "extra_mm": (L - M) * MIL2MM}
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
            if mm < self.cfg["plane_trace_min_mm"] or not d["segs"]:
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
                o = self.b.comps[e["ref"]]
                self.rule(**{"type": "keepout", "rect": _rect(band), "except_nets_of": f"{e['ref']}:{e['side']}",
                             "anchor": [round(o.x, 1), round(o.y, 1), round(o.rot, 1)],  # the band follows the part
                             "why": f"keep {e['ref']} {e['side']} pin-escape band free of unrelated parts"})

    # ------------------------------------------------------------------ semantic
    def _issues_decaps(self, graph):
        cfg = self.cfg
        res = decap_analysis(self.b, graph, cfg["decap_max"], owners=cfg.get("decap_owner"),
                             ignore=set(cfg.get("decap_ignore", ())))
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
            # an owner guessed from PCB proximity among several ICs on the same rail may simply be wrong
            guessed = [r["cap"] for r in rows if r["owner_source"] == "pcb"]
            sev = min(1.0, excess / (cfg["decap_max"] * 6)) * (1.0 - 0.4 * len(guessed) / len(rows))
            det = {"part": ic, "caps_far": len(rows), "limit_mm": _r(cfg["decap_max"] * MIL2MM, 2),
                   "owner_sources": dict(Counter(r["owner_source"] for r in rows)), "batch_gain": batch}
            if guessed:
                det["owner_guessed"] = guessed
                det["note"] = ("owner of these caps guessed from PCB proximity (several ICs share the rail); give "
                               "a schematic snapshot (work/sch.json) or analysis.decap_owner to make it reliable")
            self.add("decap_loop", sev, nets=sorted({r["net"] for r in rows}),
                     region=_rect(self.b.comps[ic].bbox),
                     blame=[{"ref": r["cap"], "score": round(r["excess"] / excess, 3) if excess else 0,
                             "why": (f"{r['value']} " if r["value"] else "") + ("bulk, " if r["bulk"] else "")
                                    + f"{r['dist'] * MIL2MM:.1f} mm from {r['ic_pin']} ({r['net']})"
                                    + (f", copper path {r['path'] * MIL2MM:.1f} mm/{r['path_vias']} vias"
                                       if r.get("path") is not None else "")
                                    + f"; owner by {r['owner_source']}"} for r in rows],
                     detail=det, suggestions=final)
            for r in rows:
                self.rule(**{"type": "near", "ref": r["cap"], "pin": r["ic_pin"],
                                   "max_mil": round(r["limit"], 1), "why": f"decoupling for {r['ic_pin']} ({r['net']})"})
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
                if t is not None and (abs(t.x - c.x) > 0.5 or abs(t.y - c.y) > 0.5 or t.rot != c.rot):
                    group = f"cluster:{xt}"
                    mv = [{"ref": xt, "x": t.x, "y": t.y, "rot": t.rot}]
                    new_d = max(min(math.hypot(p.x - q.x, p.y - q.y) for p in t.pads if p.net == r["net"])
                                for r in rows for q in [self.b.pad(r["ic_pin"])])
                    extra = {"dist_before_mm": _r(max(r["dist"] for r in rows) * MIL2MM, 2),
                             "dist_after_mm": _r(new_d * MIL2MM, 2), "group": group}
                    # the load caps travel with the crystal: same offset, rotated with it
                    work = with_moves(self.b, mv)
                    dr = (t.rot - c.rot) % 360
                    ca, sa = math.cos(math.radians(dr)), math.sin(math.radians(dr))
                    cap_moves = []
                    for x in sorted({x for r in rows for x, _ in r["load_caps"]}):
                        lc = work.comps[x]
                        if lc.fixed:
                            continue
                        vx, vy = lc.x - c.x, lc.y - c.y
                        tx2, ty2 = t.x + vx * ca - vy * sa, t.y + vx * sa + vy * ca
                        r2 = (lc.rot + dr) % 360
                        t2, _ = find_legal_near(work, lc, tx2, ty2, [r2, (r2 + 180) % 360], step=10.0, radius=150.0)
                        if t2 is None:
                            continue
                        cap_moves.append((t2, {"ref": x, "x": t2.x, "y": t2.y, "rot": t2.rot}))
                        work = with_moves(work, [cap_moves[-1][1]])
                    allmv = mv + [m for _, m in cap_moves]
                    ev = self._verify(allmv, self._eval(allmv))
                    if cap_moves:
                        extra["group_moves"] = len(allmv)
                    sugg.append(self._move_dict(t, f"crystal next to {', '.join(r['ic_pin'] for r in rows)}"
                                                + (" (move together with its load caps)" if cap_moves else ""),
                                                ev, extra))
                    for t2, m in cap_moves:
                        xt_pads = [p for p in work.comps[xt].pads if p.net]
                        d2 = min(math.hypot(p.x - q.x, p.y - q.y) for p in t2.pads for q in xt_pads if p.net == q.net) \
                            if any(p.net == q.net for p in t2.pads for q in xt_pads) else None
                        sugg.append(self._move_dict(t2, f"load cap follows {xt}", ev,
                                                    {"group": group, "dist_to_crystal_mm": _r(d2 * MIL2MM, 2)
                                                     if d2 is not None else None}))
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

    def _pair_series_moves(self, P, N):
        """A pair with one series part on each leg (e.g. 22R USB terminations): put them side by side, parallel,
        with matching pad order. Returns at most one verified suggestion (the better of moving either part)."""
        sp, sn = series_parts(self.b, P), series_parts(self.b, N)
        if len(sp) != 1 or len(sn) != 1:
            return []
        (cp, pp, op), (cn, pn, on) = sp[0], sn[0]
        gap_before = math.hypot(cp.x - cn.x, cp.y - cn.y)
        thick = lambda c: min(c.bbox[2] - c.bbox[0], c.bbox[3] - c.bbox[1])
        parallel = round((cp.rot - cn.rot) % 180) == 0
        if parallel and gap_before <= (thick(cp) + thick(cn)) / 2 + 25:
            return []
        best = None
        for mover, mpad, anchor, apad, aother in ((cp, pp, cn, pn, on), (cn, pn, cp, pp, op)):
            if mover.fixed:
                continue
            ax, ay = aother.x - apad.x, aother.y - apad.y
            L = math.hypot(ax, ay) or 1.0
            px, py = -ay / L, ax / L
            off = (thick(mover) + thick(anchor)) / 2 + 12
            for sgn in (1, -1):
                tx, ty = anchor.x + sgn * px * off, anchor.y + sgn * py * off
                rots = [anchor.rot % 360, (anchor.rot + 180) % 360]

                def order_err(r, tx=tx, ty=ty, mover=mover, mpad=mpad, apad=apad):
                    t = transformed(mover, tx, ty, r)
                    q = [x for x in t.pads if x.num == mpad.num][0]
                    return math.hypot(q.x - apad.x, q.y - apad.y)
                rots.sort(key=order_err)
                t, _ = find_legal_near(self.b, mover, tx, ty, rots[:1], step=10.0, radius=80.0)
                if t is None:
                    continue
                mv = [{"ref": mover.ref, "x": t.x, "y": t.y, "rot": t.rot}]
                ev = self._verify(mv, self._eval(mv)) if self.cfg["whatif"] else {"gain": {}, "legal": True, "blocked_by": {}}
                score = improves(ev["gain"]) if ev["gain"] else 0.0
                if best is None or score > best[0]:
                    best = (score, t, ev, anchor.ref)
        if best is None:
            return []
        return [self._move_dict(best[1], f"series part beside {best[3]}: parallel, same pad order", best[2],
                                {"partner": best[3], "pair_gap_before_mm": _r(gap_before * MIL2MM, 2)})]

    def _issues_diffpairs(self):
        cfg = self.cfg
        res = diffpair_analysis(self.b, cfg["diff_skew_mm"], cfg["diff_skew_slow_mm"])
        worst = 0.0
        for r in res:
            problems, sev = [], 0.0
            if r["split_pins"]:
                problems.append("pair pins not adjacent on " + ", ".join(f"{c} ({d * MIL2MM:.1f} mm)" for c, d in r["split_pins"]))
                sev = max(sev, 0.5)
            sug = self._pair_series_moves(r["p"], r["n"])
            if sug and sug[0].get("pair_gap_before_mm", 0) > 2.5:
                problems.append(f"series parts {sug[0]['ref']}/{sug[0]['partner']} are "
                                f"{sug[0]['pair_gap_before_mm']} mm apart or not parallel")
                sev = max(sev, 0.5)
            if self.b.routed and "skew" in r:
                skew_mm = r["skew"] * MIL2MM
                factor = 0.4 if r["multidrop"] else 1.0
                if not r["multidrop"]:
                    worst = max(worst, skew_mm)
                if skew_mm > r["max_skew_mm"] and not r["multidrop"]:
                    # tree length of a multi-drop bus (CAN with stubs / split termination) is not a skew
                    problems.append(f"length skew {skew_mm:.2f} mm > {r['max_skew_mm']} mm")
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
            if not r["placement_actionable"]:
                sev *= 0.25
                det["note"] = "all endpoints are fixed: a routing constraint, not a placement problem"
            if r["slow_bus"]:
                sev *= 0.5
            det["problems"] = problems
            self.add("diffpair", sev, nets=[r["p"], r["n"]],
                     region=_rect((min(p.x for p in pads), min(p.y for p in pads), max(p.x for p in pads), max(p.y for p in pads))),
                     blame=[{"ref": c, "score": round(1 / len(comps), 3), "why": "pair endpoint"} for c in comps],
                     detail=det, suggestions=sug)
            self.rule(**{"type": "diff_pair", "p": r["p"], "n": r["n"], "same_layer": True,
                               "max_skew_mm": r["max_skew_mm"], "why": "; ".join(problems)})
        return {"diff_pairs": len(res), "diff_worst_skew_mm": _r(worst, 2)}


def _union_rect(rects):
    return (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects))


def _overlap_frac(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / max(1.0, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))


def analyze(board: Board, cfg: dict | None = None) -> dict:
    return Analyzer(board, cfg).run()
