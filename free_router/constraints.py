"""Accepted placement constraints: schema, checks, and a cheap penalty for placement optimisers.

floorplan.json may carry `"constraints": [{...}]`. Every entry uses the field names of the analyser's
`rules_proposed`, so a proposed rule can be copied in unchanged (`free-router rules accept`). Units: mil, board frame
(the editor's origin is preserved, y up); rects are [x0, y0, x1, y1].

| type | fields | violated when (amount_mil) |
|---|---|---|
| near | ref, pin ("U1.48" or "Y1.*"), max_mil | pad distance - max_mil, measured as the analyser does: between the pads of ref and the target pad(s) that share a non-GND net (decap power pad -> IC pin, crystal pad -> clock pin, load cap -> crystal pad); without a shared net, nearest pads |
| orient | ref, allowed: [rot, ...] | rotation not in allowed (±0.5°); amount = how far the outermost pad sits from where the nearest allowed rotation would put it |
| keepout | rect, except_nets_of? ("U1:W"), anchor? ([x, y, rot] of U1 when proposed) | movable parts on U1's side of the board that share no non-GND net with U1's W pins overlap rect; amount = sum of penetration depths. With anchor the rect follows U1 if U1 moves |
| reserve_channel | region, min_width_mil, nets? | movable parts intrude into the channel strip: region widened to >= min_width_mil, its short side cut to min_width_mil (centred), i.e. a corridor along the long side; amount = sum of penetration depths |
| diff_pair | p, n, ... | routing rule, not checked here (see routing_rules) |
| plane_fanout | net, layers | routing rule |

Optional on every entry: "id" (assigned "c<n>" when missing), "source", "why", "weight" (penalty factor, default 1).
Fixed parts never count as intruders (nothing can move them); they are listed in the violation detail only.

Penalty: `penalty(board, idx_or_constraints, refs=None)` = sum of weight * amount_mil (mil, 0 when every constraint is
satisfied). It is a sum of terms, and which terms depend on which part is decided once, when the index is built,
independent of where parts are: near/orient terms depend on their refs, keepout/channel terms are one per
(constraint, movable part) and depend on that part (and on the keepout's anchor part). So for two boards that differ
only in the poses of `refs`:

    full(new) == full(old) - penalty(old, idx, refs) + penalty(new, idx, refs)       (exact up to float rounding)
"""
from __future__ import annotations

import math

from .escape import side_groups
from .model import Board, is_gnd

PLACEMENT_TYPES = ("near", "orient", "keepout", "reserve_channel")
ROUTING_TYPES = ("diff_pair", "plane_fanout")
TYPES = PLACEMENT_TYPES + ROUTING_TYPES
ROT_TOL = 0.5  # degrees
MIL2MM = 0.0254
_SIDES = ("E", "N", "W", "S")  # counter-clockwise order: a 90° CCW turn moves a side one step right


# --------------------------------------------------------------------------- schema
def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _rect_ok(r):
    return isinstance(r, (list, tuple)) and len(r) == 4 and all(_num(v) for v in r)


def _norm_rect(r):
    x0, y0, x1, y1 = (float(v) for v in r)
    return [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]


def _validate(c: dict):
    """Normalised copy of one constraint, or (None, reason)."""
    t = c.get("type")
    c = dict(c)
    if t == "near":
        if "max_mil" not in c and _num(c.get("max_mm")):
            c["max_mil"] = round(c.pop("max_mm") / MIL2MM, 1)
        if not isinstance(c.get("ref"), str) or not c["ref"]:
            return None, "near needs ref"
        pin = c.get("pin")
        if not isinstance(pin, str) or "." not in pin or not pin.split(".")[0] or not pin.split(".", 1)[1]:
            return None, "near needs pin as 'REF.num' or 'REF.*'"
        if not _num(c.get("max_mil")) or c["max_mil"] < 0:
            return None, "near needs max_mil >= 0"
    elif t == "orient":
        if not isinstance(c.get("ref"), str) or not c["ref"]:
            return None, "orient needs ref"
        al = c.get("allowed")
        al = [al] if _num(al) else al
        if not isinstance(al, list) or not al or not all(_num(a) for a in al):
            return None, "orient needs allowed: [rot, ...]"
        c["allowed"] = [float(a) % 360 for a in al]
    elif t == "keepout":
        if not _rect_ok(c.get("rect")):
            return None, "keepout needs rect [x0, y0, x1, y1]"
        c["rect"] = _norm_rect(c["rect"])
        en = c.get("except_nets_of")
        if en is not None:
            ref, _, side = str(en).partition(":")
            if not ref or (side and side not in _SIDES):
                return None, "keepout except_nets_of must be 'REF' or 'REF:W|E|N|S'"
        an = c.get("anchor")
        if an is not None and not (isinstance(an, (list, tuple)) and len(an) == 3 and all(_num(v) for v in an)):
            return None, "keepout anchor must be [x, y, rot]"
    elif t == "reserve_channel":
        if not _rect_ok(c.get("region")):
            return None, "reserve_channel needs region [x0, y0, x1, y1]"
        c["region"] = _norm_rect(c["region"])
        if "min_width_mil" not in c and _num(c.get("min_width_mm")):
            c["min_width_mil"] = round(c.pop("min_width_mm") / MIL2MM, 1)
        if not _num(c.get("min_width_mil")) or c["min_width_mil"] < 0:
            return None, "reserve_channel needs min_width_mil >= 0"
    elif t == "diff_pair":
        if not c.get("p") or not c.get("n"):
            return None, "diff_pair needs p and n"
    elif t == "plane_fanout":
        if not c.get("net"):
            return None, "plane_fanout needs net"
    if "weight" in c and (not _num(c["weight"]) or c["weight"] < 0):
        return None, "weight must be a number >= 0"
    return c, None


def load(src, warnings: list | None = None) -> list:
    """Normalised constraints from a Board (its floorplan spec), a floorplan dict, or a list of constraints.

    Invalid entries are dropped, unknown types kept (ignored by check / penalty); both add a message to `warnings`.
    Every returned entry has an "id" ("c<n>" by position when the file gave none)."""
    warnings = [] if warnings is None else warnings
    if isinstance(src, Board):
        src = src.source.get("spec", {})
    items = src.get("constraints", []) if isinstance(src, dict) else (src or [])
    if not isinstance(items, list):
        warnings.append("constraints must be a list; ignored")
        return []
    out, ids = [], set()
    for k, c in enumerate(items):
        tag = f"constraints[{k}]"
        if not isinstance(c, dict) or not isinstance(c.get("type"), str):
            warnings.append(f"{tag}: not an object with a type; dropped")
            continue
        if c["type"] not in TYPES:
            warnings.append(f"{tag}: unknown type {c['type']!r}; kept but ignored")
            out.append(dict(c))
        else:
            n, why = _validate(c)
            if n is None:
                warnings.append(f"{tag} ({c['type']}): {why}; dropped")
                continue
            out.append(n)
        cid = out[-1].get("id")
        if not cid or cid in ids:
            cid = f"c{k + 1}"
            while cid in ids:
                cid += "'"
            out[-1]["id"] = cid
        ids.add(cid)
    return out


def routing_rules(constraints: list) -> list:
    """Accepted routing-side rules (diff_pair, plane_fanout): not placement violations, kept for the router setup."""
    return [c for c in constraints if c.get("type") in ROUTING_TYPES]


# --------------------------------------------------------------------------- duplicates
def rule_key(c: dict):
    """Identity of a rule / constraint for de-duplication (None: compare by geometry, see duplicate_of)."""
    t = c.get("type")
    if t == "near":
        return ("near", c.get("ref"), c.get("pin"))
    if t == "orient":
        return ("orient", c.get("ref"))
    if t == "keepout" and c.get("except_nets_of"):
        return ("keepout", c["except_nets_of"])
    if t == "diff_pair":
        return ("diff_pair", frozenset((c.get("p"), c.get("n"))))
    if t == "plane_fanout":
        return ("plane_fanout", c.get("net"))
    return None


def _overlap_frac(a, b):
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / max(1.0, min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1])))


def duplicate_of(rule: dict, constraints: list):
    """The constraint `rule` duplicates (same key; rect-based ones overlapping by more than half), or None."""
    k = rule_key(rule)
    for c in constraints:
        if c.get("type") != rule.get("type"):
            continue
        if k is not None:
            if rule_key(c) == k:
                return c
            continue
        field = "region" if rule.get("type") == "reserve_channel" else "rect"
        if _rect_ok(rule.get(field)) and _rect_ok(c.get(field)) and _overlap_frac(rule[field], c[field]) > 0.5:
            return c
    return None


# --------------------------------------------------------------------------- geometry helpers
def _depth(b, r) -> float:
    """Penetration depth of bbox b into rect r (distance to push it out along one axis); 0 if disjoint."""
    w = min(b[2], r[2]) - max(b[0], r[0])
    if w <= 0:
        return 0.0
    h = min(b[3], r[3]) - max(b[1], r[1])
    if h <= 0:
        return 0.0
    return w if w < h else h


def _ang(a, b) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def _rot_side(side: str, deg: float) -> str:
    k = int(round(deg / 90.0)) % 4
    return _SIDES[(_SIDES.index(side) + k) % 4]


def channel_strip(c: dict):
    """The corridor a reserve_channel keeps free: region widened to >= min_width, short side cut to min_width."""
    x0, y0, x1, y1 = c["region"]
    mw = float(c["min_width_mil"])
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w, h = max(x1 - x0, mw), max(y1 - y0, mw)
    if w >= h:  # corridor runs along x: its width is measured in y
        h = mw
    else:
        w = mw
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


# --------------------------------------------------------------------------- index
class ConstraintIndex:
    """Pre-indexed placement constraints of one board (parts, nets and fixed flags; poses may change later).

    Build once per optimiser run; evaluate with any board whose comps were replaced by placement.transformed /
    with_moves (same refs and pad order). Constraints naming unknown parts are skipped (see .warnings)."""

    def __init__(self, board: Board, constraints: list, warnings: list | None = None):
        self.warnings = [] if warnings is None else warnings
        self.constraints = [c for c in constraints if c.get("type") in PLACEMENT_TYPES]
        self.routing = routing_rules(constraints)
        self.terms: list = []  # (code, k, data...)
        self.by_ref: dict = {}  # ref -> tuple of term ids
        self.by_con: list = []  # k -> [term ids]
        self.fixed_in: dict = {}  # k -> fixed refs inside keepout / channel (reported, not penalised)
        by_ref: dict = {}
        for k, c in enumerate(self.constraints):
            self.by_con.append([])
            getattr(self, "_index_" + c["type"])(board, k, c, by_ref)
        self.by_ref = {r: tuple(sorted(set(v))) for r, v in by_ref.items()}

    def _term(self, k, deps, by_ref, *data):
        tid = len(self.terms)
        self.terms.append((self.constraints[k]["type"], k, *data))
        self.by_con[k].append(tid)
        for r in deps:
            by_ref.setdefault(r, []).append(tid)

    def _missing(self, board, c, *refs):
        miss = [r for r in refs if r not in board.comps]
        if miss:
            self.warnings.append(f"constraint {c['id']} ({c['type']}): unknown part {', '.join(miss)}; skipped")
        return bool(miss)

    # -- building
    def _index_near(self, board, k, c, by_ref):
        tref, _, num = c["pin"].partition(".")
        if self._missing(board, c, c["ref"], tref):
            return
        a, t = board.comps[c["ref"]], board.comps[tref]
        tgt = list(range(len(t.pads))) if num == "*" else [i for i, p in enumerate(t.pads) if p.num == num]
        if not tgt:
            self.warnings.append(f"constraint {c['id']} (near): {c['pin']} has no such pad; skipped")
            return
        # the analyser's measure: pads on the same net (decap power pad -> IC pin; crystal pad -> clock pin;
        # load cap -> crystal pad), GND pairs only if nothing else is shared, any pair if no net is shared
        pairs = [(i, j) for i, p in enumerate(a.pads) for j in tgt if p.net and p.net == t.pads[j].net]
        sig = [(i, j) for i, j in pairs if not is_gnd(a.pads[i].net)]
        pairs = sig or pairs or [(i, j) for i in range(len(a.pads)) for j in tgt]
        if not pairs:
            self.warnings.append(f"constraint {c['id']} (near): {c['ref']} has no pads; skipped")
            return
        self._term(k, {c["ref"], tref}, by_ref, c["ref"], tref, tuple(pairs), float(c["max_mil"]))

    def _index_orient(self, board, k, c, by_ref):
        if self._missing(board, c, c["ref"]):
            return
        comp = board.comps[c["ref"]]
        r = max((math.hypot(p.x - comp.x, p.y - comp.y) for p in comp.pads), default=0.0)
        if r < 10.0:
            b = comp.bbox
            r = max(10.0, math.hypot(b[2] - b[0], b[3] - b[1]) / 2)
        self._term(k, {c["ref"]}, by_ref, c["ref"], tuple(c["allowed"]), r)

    def _intruders(self, k, cands, rect_of, by_ref, owner=None):
        """One term per movable candidate part (its intrusion); fixed parts are only remembered for the report."""
        fixed = []
        for comp in cands:
            if comp.fixed:
                fixed.append(comp.ref)
                continue
            self._term(k, {comp.ref} | ({owner} if owner else set()), by_ref, comp.ref, rect_of)
        self.fixed_in[k] = fixed

    def _index_keepout(self, board, k, c, by_ref):
        owner, side = None, None
        if c.get("except_nets_of"):
            owner, _, side = c["except_nets_of"].partition(":")
            if self._missing(board, c, owner):
                return
        o = board.comps.get(owner) if owner else None
        anchor = None
        if o is not None and c.get("anchor") is not None:
            anchor = tuple(float(v) for v in c["anchor"])
        related: set = set()
        if o is not None:
            if side:
                s_now = _rot_side(side, (o.rot - anchor[2]) if anchor else 0.0)
                pads = side_groups(o).get(s_now, [])
            else:
                pads = o.pads
            related = {p.net for p in pads if p.net and not is_gnd(p.net)}
        cands = []
        for comp in board.comps.values():
            if comp.ref == owner or (o is not None and comp.side != o.side):
                continue
            if related and any(p.net in related for p in comp.pads):
                continue  # serves the owner's pins: allowed in its escape band
            cands.append(comp)
        rect = tuple(c["rect"])
        rect_of = ("anchored", owner, anchor, rect) if anchor else ("static", rect)
        self._intruders(k, cands, rect_of, by_ref, owner if anchor else None)

    def _index_reserve_channel(self, board, k, c, by_ref):
        self._intruders(k, list(board.comps.values()), ("static", channel_strip(c)), by_ref)

    # -- evaluation
    @staticmethod
    def rect_now(board: Board, rect_of):
        """Current keepout / channel rect (an anchored keepout follows its owner part rigidly)."""
        if rect_of[0] == "static":
            return rect_of[1]
        _, owner, (ax, ay, ar), rect = rect_of
        o = board.comps[owner]
        if abs(o.x - ax) < 1e-9 and abs(o.y - ay) < 1e-9 and _ang(o.rot, ar) < 1e-9:
            return rect
        a = math.radians(o.rot - ar)
        ca, sa = math.cos(a), math.sin(a)
        xs, ys = [], []
        for x in (rect[0], rect[2]):
            for y in (rect[1], rect[3]):
                vx, vy = x - ax, y - ay
                xs.append(o.x + vx * ca - vy * sa)
                ys.append(o.y + vx * sa + vy * ca)
        return (min(xs), min(ys), max(xs), max(ys))

    def _eval(self, board: Board, tid: int) -> float:
        t = self.terms[tid]
        code = t[0]
        if code == "near":
            _, _, ra, rb, pairs, mx = t
            pa, pb = board.comps[ra].pads, board.comps[rb].pads
            d = min(math.hypot(pa[i].x - pb[j].x, pa[i].y - pb[j].y) for i, j in pairs)
            return d - mx if d > mx else 0.0
        if code == "orient":
            _, _, ref, allowed, r = t
            rot = board.comps[ref].rot
            dev = min(_ang(rot, a) for a in allowed)
            return 2.0 * r * math.sin(math.radians(dev) / 2) if dev > ROT_TOL else 0.0
        _, _, ref, rect_of = t  # keepout / reserve_channel: one part's intrusion
        return _depth(board.comps[ref].bbox, self.rect_now(board, rect_of))

    def touched(self, refs) -> set:
        """Term ids that depend on any of refs."""
        out: set = set()
        for r in refs:
            out.update(self.by_ref.get(r, ()))
        return out

    def penalty(self, board: Board, refs=None) -> float:
        """Sum of weight * amount_mil over all terms (refs=None) or over the terms that depend on refs."""
        ids = range(len(self.terms)) if refs is None else self.touched(refs)
        s = 0.0
        cons = self.constraints
        for tid in ids:
            v = self._eval(board, tid)
            if v:
                s += v * cons[self.terms[tid][1]].get("weight", 1.0)
        return s

    def delta(self, old: Board, new: Board, refs) -> float:
        """penalty(new) - penalty(old) for boards that differ only in the poses of refs."""
        return self.penalty(new, refs) - self.penalty(old, refs)

    def amounts(self, board: Board, refs=None) -> dict:
        """{constraint id: unweighted amount_mil} over all terms or those depending on refs (only touched ids)."""
        ids = range(len(self.terms)) if refs is None else self.touched(refs)
        out: dict = {}
        for tid in ids:
            cid = self.constraints[self.terms[tid][1]]["id"]
            out[cid] = out.get(cid, 0.0) + self._eval(board, tid)
        return out

    def worsened(self, before: Board, after: Board, refs, tol: float = 1.0) -> list:
        """Constraints a move of refs (before -> after) newly violates or makes worse:
        [(constraint, amount_before, amount_after)] (amounts over the flagged terms, mil).

        A term counts if it was satisfied and is now violated by more than tol, or if it grows by more than tol
        and its own subject moved (the near / orient part, the part intruding a keepout or channel). Moving the
        other end of an already violated rule (e.g. an IC whose far-away decap is the part that has to move) is
        not counted."""
        refs = set(refs)
        flagged: dict = {}
        for tid in self.touched(refs):
            x, y = self._eval(before, tid), self._eval(after, tid)
            if y <= tol or y <= x + tol:
                continue
            if x > 0 and self.terms[tid][2] not in refs:
                continue
            k = self.terms[tid][1]
            fa, fb = flagged.get(k, (0.0, 0.0))
            flagged[k] = (fa + x, fb + y)
        return [(self.constraints[k], round(x, 1), round(y, 1)) for k, (x, y) in sorted(flagged.items())]

    # -- full check
    def check(self, board: Board) -> list:
        out = []
        for k, c in enumerate(self.constraints):
            tids = self.by_con[k]
            if not tids:
                continue
            vals = [(tid, self._eval(board, tid)) for tid in tids]
            amount = sum(v for _, v in vals)
            if amount <= 0:
                continue
            t0 = self.terms[tids[0]]
            v = {"constraint": c, "type": c["type"], "refs": [], "amount_mil": round(amount, 1), "detail": ""}
            if c["type"] == "near":
                _, _, ra, rb, pairs, mx = t0
                pa, pb = board.comps[ra].pads, board.comps[rb].pads
                i, j = min(pairs, key=lambda ij: math.hypot(pa[ij[0]].x - pb[ij[1]].x, pa[ij[0]].y - pb[ij[1]].y))
                v["refs"] = [ra, rb]
                d = mx + amount
                v["dist_mil"] = round(d, 1)
                v["pad"], v["target_pad"] = pa[i].key, pb[j].key
                v["detail"] = (f"{ra} is {d:.0f} mil ({d * MIL2MM:.2f} mm) from {c['pin']}, "
                               f"max {mx:g} mil ({mx * MIL2MM:.2f} mm)")
            elif c["type"] == "orient":
                _, _, ref, allowed, _ = t0
                rot = board.comps[ref].rot
                v["refs"] = [ref]
                v["rot"] = rot
                v["allowed"] = list(allowed)
                v["detail"] = f"{ref} at {rot:g}°, allowed {', '.join(f'{a:g}' for a in allowed)}°"
            else:
                parts = sorted(((self.terms[tid][2], round(x, 1)) for tid, x in vals if x > 0), key=lambda p: -p[1])
                rect = self.rect_now(board, t0[3])
                v["refs"] = [r for r, _ in parts]
                v["parts"] = [{"ref": r, "depth_mil": d} for r, d in parts]
                v["rect"] = [round(x, 1) for x in rect]
                what = (f"{c['except_nets_of']} keepout" if c["type"] == "keepout" and c.get("except_nets_of")
                        else c["type"])
                v["detail"] = f"{', '.join(f'{r} ({d:g} mil)' for r, d in parts)} inside the {what} {v['rect']}"
                if self.fixed_in.get(k):
                    v["fixed_inside"] = self.fixed_in[k]
            out.append(v)
        return out


def index(board: Board, constraints: list, warnings: list | None = None) -> ConstraintIndex:
    return ConstraintIndex(board, constraints, warnings)


def _idx(board, constraints):
    return constraints if isinstance(constraints, ConstraintIndex) else ConstraintIndex(board, constraints)


def check(board: Board, constraints) -> list:
    """Violations of the placement constraints (a list, or a ConstraintIndex):
    [{"constraint", "type", "refs", "amount_mil" (> 0), "detail", + per-type fields}]."""
    return _idx(board, constraints).check(board)


def penalty(board: Board, constraints, refs=None) -> float:
    """Scalar penalty in mil (sum of weight * amount_mil; 0 when satisfied). Pass a ConstraintIndex built once
    (a plain list is re-indexed on every call). refs: only the terms that depend on these parts, see module doc."""
    return _idx(board, constraints).penalty(board, refs)
