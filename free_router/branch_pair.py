"""Coupled trunk compaction for mirrored three-pad pairs, preserving the connector ties."""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
import math

from .copper import CopperGraph, connectivity_report
from .pair_path import _path, validate_z
from .phase import _edit, _ends, _imbalance, _links, _next, _offset, _self_clear
from .refine import pair_nets, _other_issues
from .si import check_diffpairs, run_si, SI_DEFAULTS
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside, slide_options


def editor_skew_limit(rules):
    """EasyEDA's differential rule compares summed planar copper, including both branches."""
    options = rules.get("config", {}).get("Physics", {}).get("Differential Pair", {})
    values = []
    for row in options.values():
        if not isinstance(row, dict) or not row.get("isSetDefault"):
            continue
        form = row.get("form", {})
        # The first spelling is present in the Pro export.
        length = form.get("differentailPairLenTolerMax", form.get("differentialPairLenTolerMax"))
        unit = form.get("toleranceUnit", row.get("unit"))
        if (unit not in ("mil", "mm") or type(length) not in (int, float)
                or not math.isfinite(length) or length < 0):
            raise ValueError("Unknown editor differential length rule")
        values.append(length*(.0254 if unit == "mil" else 1.))
    if not values:
        raise ValueError("Branch search requires the editor differential length tolerance")
    return min(values)


def planar_delta(board, dp):
    return sum(s.length*(1 if s.net == dp["p"] else -1)
               for s in board.segs if s.net in pair_nets(dp))*.0254


def branch_quality(board, dp, z):
    """Orient legs by component, then match surface and through pins independently."""
    validate_z(board, z)
    nets = pair_nets(dp)
    budget = dp.get("max_skew_mm")
    if type(budget) not in (int, float) or not math.isfinite(budget) or budget <= 0:
        raise ValueError("Explicit branch skew budget required")
    connectors, paths = set(), {}
    for leg, net in zip(("p", "n"), nets):
        pads = board.nets().get(net, [])
        counts = Counter(p.comp for p in pads)
        if sorted(counts.values()) != [1, 2]:
            raise ValueError("Need a source and a two-pin connector per leg")
        source, = (p for p in pads if counts[p.comp] == 1)
        surface, plated = sorted([p for p in pads if p != source], key=lambda p: p.through)
        if surface.through or not plated.through:
            raise ValueError("Expected one surface and one through pin on each leg")
        connectors.add((source.comp, surface.comp))
        paths[leg] = {name: _path(board, [a, b], z, branched=True)
                      for name, a, b in (("surface", source, surface), ("plated", source, plated),
                                         ("tie", surface, plated))}
    if len(connectors) != 1:
        raise ValueError("Mismatched components on branched pair")
    skew = {k: abs(paths["p"][k]["mm"]-paths["n"][k]["mm"]) for k in ("surface", "plated")}
    cfg = {**SI_DEFAULTS, **(board.source.get("spec", {}).get("analysis") or {})}
    rows = check_diffpairs(board, {n: {"weight": 1, "class": "diff"} for n in nets}, cfg)
    if len(rows) != 1:
        raise ValueError("No unique branch SI rule")
    row = rows[0]
    signed = planar_delta(board, dp)
    return dict(paths=paths, skew_mm=skew, worst_mm=max(skew.values()), max_skew_mm=budget,
                signed_planar_mm=signed, planar_total_skew_mm=abs(signed),
                planar_limit_mm=board.source.get("editor_skew_mm"),
                layer_mismatch_mm=row["layer_mismatch_mm"], uncoupled_mid_mm=row["uncoupled_mid_mm"],
                unpaired_vias=len(row["unpaired_vias"]))


def trunk_bound(before, after):
    """Conditional lower bound for a common signed change to both routes and planar total.

    Changing ties, layer spans or the path topology need not preserve this relation.
    Continuous displacements ignore obstacles, so this is a lower bound only.
    """
    def deltas(q):
        return [q["paths"]["p"][k]["mm"] - q["paths"]["n"][k]["mm"]
                for k in ("surface", "plated")] + [q["signed_planar_mm"]]
    a, b = deltas(before), deltas(after)
    shifts = [new-old for old, new in zip(a, b)]
    limit = before.get("planar_limit_mm")
    if (limit is None or limit != after.get("planar_limit_mm") or max(shifts)-min(shifts) > 1e-7
            or abs(b[2]) > limit+1e-9):
        return None
    for leg in ("p", "n"):
        prev, curr = before["paths"][leg], after["paths"][leg]
        if abs(prev["tie"]["mm"]-curr["tie"]["mm"]) > 1e-7:
            return None
        if any(_signature(prev[k]) != _signature(curr[k]) for k in ("surface", "plated", "tie")):
            return None
    # Project the unconstrained minimax solution onto the editor tolerance interval.
    step = min(limit-a[2], max(-limit-a[2], -(a[0]+a[1])/2))
    lower = max(abs(v+step) for v in a[:2])
    return dict(scope="Common signed length change only, fixed ties and transitions",
                best_continuous_shift_mm=step, observed_shift_mm=shifts[0],
                lower_bound_mm=lower, remaining_mm=max(0., after["worst_mm"]-lower))


def _signature(path):
    return path["endpoints"], [(t["kind"], t["layers"]) for t in path["transitions"]]


def branch_reasons(old, new, growth=.05):
    why = set()
    if old.get("planar_limit_mm") is not None and new["planar_total_skew_mm"] > old["planar_limit_mm"]+1e-9:
        why.add("editor_planar_skew")
    if new["worst_mm"] > new["max_skew_mm"]+1e-8 or new["worst_mm"] > old["worst_mm"]+1e-8:
        why.add("endpoint_skew")
    for field in ("layer_mismatch_mm", "uncoupled_mid_mm", "unpaired_vias"):
        if new[field] > old[field]:
            why.add(field)
    for leg in ("p", "n"):
        for name, path in new["paths"][leg].items():
            prev = old["paths"][leg][name]
            if name == "tie" and path["mm"] > prev["mm"] + 1e-7:
                why.add("connector_tie_growth")
            if name != "tie" and path["mm"] > prev["mm"]*(1+growth)+1e-7:
                why.add("path_growth")
            if _signature(prev) != _signature(path):
                other = new["paths"]["p" if leg == "n" else "n"][name]
                if _signature(path) != _signature(other):
                    why.add("transition_regression")
    return sorted(why)


def _turns(seed, pitch):
    """Find a diagonal bevel between long orthogonal legs, independent of rotation."""
    links = _links(seed)
    for i, s in enumerate(seed.segs):
        a, b = _ends(s)
        if s.length < pitch or abs(abs(s.x2-s.x1)-abs(s.y2-s.y1)) > .15:
            continue
        first, last = (_next(links, s, i, p) for p in (a, b))
        if not first or not last:
            continue
        (j, c), (k, d) = first, last
        u, v = [seed.segs[t] for t in (j, k)]
        if any(t.length < pitch*2 or (t.x1-t.x2)*(t.y1-t.y2) for t in (u, v)):
            continue
        if (u.x1 == u.x2) == (v.x1 == v.x2):
            continue
        # Only convex corners, never fold a zigzag inward onto itself.
        if (a[0]-c[0])*(b[0]-a[0])+(a[1]-c[1])*(b[1]-a[1]) <= 0:
            continue
        if (d[0]-b[0])*(b[0]-a[0])+(d[1]-b[1])*(b[1]-a[1]) <= 0:
            continue
        yield s, ((j, d), (k, c), (i, c))


def _inset(seed, turn, distance, fixed):
    current, touched = seed, set()
    for i, (x, y) in turn:
        s = current.segs[i]
        cross = (s.x2-s.x1)*(y-s.y1)-(s.y2-s.y1)*(x-s.x1)
        edits = _offset(current, _links(current), i, math.copysign(distance, cross), max_travel=2*distance)
        if not edits:
            return
        current = _edit(current, edits)
        touched.update(edits)
    edits = {i: current.segs[i] for i in touched}
    if any(s.length < s.w/2 or fixed.blocker(trace(s)) or not inside(seed, trace(s)) for s in edits.values()):
        return
    if _self_clear(seed, current, touched):
        return edits


def _clear(seed, fixed, gap):
    idx = SpacingIndex(replace(seed, comps={}, segs=[], vias=[]))
    for shape in [*map(hole, seed.vias), *map(trace, seed.segs)]:
        if not inside(seed, shape) or fixed.blocker(shape) or idx.blocker(shape, gap):
            return False
        idx.add(shape)
    return True


def _slides(seed, fixed, pitch, gap):
    """Only slide one via of a close matched pair on a straight trunk, never the lone via."""
    yield seed, None
    for i, original in enumerate(seed.vias):
        partners = [v for v in seed.vias if v.net != original.net
                    and math.hypot(v.x-original.x, v.y-original.y) <= 2*pitch+4]
        if len(partners) != 1:
            continue
        mate, = partners
        for dist, v, edits in slide_options(seed, i, min(25, math.ceil(2*pitch))):
            if not dist or math.hypot(mate.x-v.x, mate.y-v.y) > 2*pitch+4:
                continue
            trial = _edit(seed, edits, i, v)
            if _clear(trial, fixed, gap) and _self_clear(seed, trial, edits, i):
                yield trial, dict(net=v.net, start=(original.x, original.y), end=(v.x, v.y))

def _polish(seed, dp, z, fixed, budget):
    """Trim the longer leg of the worse endpoint, rechecking all six paths."""
    states, actions = 0, []
    initial = branch_quality(seed, dp, z)
    current = initial
    for _ in range(4):
        name = max(current["skew_mm"], key=current["skew_mm"].get)
        longer = max(current["paths"], key=lambda leg: current["paths"][leg][name]["mm"])
        links, best = _links(seed), None
        for i, s in enumerate(seed.segs):
            if s.net != dp[longer] or states >= budget:
                continue
            for d in (4, -4, 3, -3, 2, -2, 1, -1, .5, -.5, .25, -.25):
                if states >= budget:
                    break
                states += 1
                edits = _offset(seed, links, i, d, max_travel=8)
                if (not edits or any(t.length < t.w/2 for t in edits.values())
                        or sum(seed.segs[j].length-t.length for j, t in edits.items()) < .05):
                    continue
                trial = _edit(seed, edits)
                if abs(planar_delta(trial, dp)) > seed.source["editor_skew_mm"]-1e-5:
                    continue
                if not _clear(trial, fixed, dp["gap_mil"]) or not _self_clear(seed, trial, edits):
                    continue
                q = branch_quality(trial, dp, z)
                if any(q["paths"][leg][key]["mm"] > initial["paths"][leg][key]["mm"]+1e-7
                       for leg in ("p", "n") for key in ("surface", "plated", "tie")):
                    continue
                if q["worst_mm"] < (current if best is None else best[0])["worst_mm"]-.001:
                    best = q, trial, dict(net=s.net, original=_ends(s), offset_mil=d)
        if best is None:
            break
        current, seed, action = best
        actions.append(action)
    return seed, actions, states


def compact_branches(board, dp, z, series, *, locked=(), budget=500):
    """Jointly contract corresponding bevels. Rank by the worse of two end-to-end skews."""
    if any(set(pair_nets(dp)).intersection(row.get("positive_nets", ())) for row in series):
        raise ValueError("Branched series channels need an explicit topology")
    nets = pair_nets(dp)
    if set(nets).intersection(locked):
        raise ValueError("Locked branched pair")
    before = branch_quality(board, dp, z)
    if before["planar_limit_mm"] is None:
        raise ValueError("Editor planar skew rule required")
    initial_delta = planar_delta(board, dp)
    width, gap = dp.get("width_mil"), dp.get("gap_mil")
    if (not width or not gap or not all(math.isfinite(x) and x > 0 for x in (width, gap))
            or width < board.source.get("spec", {}).get("min_width", 0)
            or any(abs(s.w-width) > .1+1e-7 for s in board.segs if s.net in nets)):
        raise ValueError("Explicit near-nominal pair width and gap required")
    seed = replace(board, segs=[replace(s, w=width) for s in board.segs if s.net in nets],
                   vias=[v for v in board.vias if v.net in nets])
    fixed = SpacingIndex(board, nets)
    pitch = width+gap
    turns = list(_turns(seed, pitch))
    states, choices = 0, []
    log = dict(accepted=False, before=before, trials=[])
    for a, first in turns:
        if a.net != nets[0]:
            continue
        for b, second in turns:
            if b.net != nets[1] or a.layer != b.layer:
                continue
            if max(min(math.dist(x, y) for y in _ends(b)) for x in _ends(a)) > 3*pitch:
                continue
            variants = [[(d, change) for d in range(1, min(16, math.ceil(pitch))+1)
                         if (change := _inset(seed, turn, d, fixed))] for turn in (first, second)]
            for dp_mil, p in variants[0]:
                for dn_mil, n in variants[1]:
                    if states >= budget:
                        break
                    states += 1
                    trial = _edit(seed, {**p, **n})
                    if not _clear(trial, fixed, gap):
                        continue
                    saved = [sum(seed.segs[i].length-s.length for i, s in edits.items())*.0254
                             for edits in (p, n)]
                    if min(saved) <= 0:
                        continue
                    if abs(initial_delta-saved[0]+saved[1]) > before["planar_limit_mm"]-1e-5:
                        continue
                    paths = before["paths"]
                    skew = max(abs(paths["p"][k]["mm"]-saved[0]-paths["n"][k]["mm"]+saved[1])
                               for k in ("surface", "plated"))
                    # Equal contractions can create room for a sub-mil correction.
                    if skew <= before["worst_mm"]+.001:
                        choices.append((round(skew, 3), -sum(saved), trial, [dp_mil, dn_mil]))
            if states >= budget:
                break
        if states >= budget:
            break
    log.update(states=states, feasible=len(choices))
    original = run_si(board)
    for _, _, trial, inset in sorted(choices, key=lambda x: x[:2])[:5]:
        trial, polish, count = _polish(trial, dp, z, fixed, budget-log["states"])
        log["states"] += count
        slides = sorted(_slides(trial, fixed, pitch, gap), key=lambda x: _imbalance(x[0], nets[0]))
        for candidate, move in slides:
            if len(log["trials"]) >= 24:
                return None, log
            updated = replace(board, segs=[s for s in board.segs if s.net not in nets]+candidate.segs,
                              vias=[v for v in board.vias if v.net not in nets]+candidate.vias)
            after = branch_quality(updated, dp, z)
            why = branch_reasons(before, after, growth=0.)
            if after["worst_mm"] >= before["worst_mm"]-1e-6:
                why.append("no_skew_gain")
            log["trials"].append(dict(inset_mil=inset, move=move, rejected=why))
            if why:
                continue
            if any(connectivity_report(updated, CopperGraph(updated)).values()):
                why.append("connectivity")
                continue
            si = run_si(updated)
            old = _other_issues(original)
            if (any(level > old.get(key, -1) for key, level in _other_issues(si).items())
                    or any(si["metrics"][k] > original["metrics"][k] for k in (
                        "issues", "si_return_missing", "si_stubs", "si_stub_mm", "si_via_stubs",
                        "si_split_crit", "si_slot_crit", "si_noref_crit_mm"))
                    or any(r["missing"] and r["net"] in nets for r in si["return_paths"])):
                why.append("si_regression")
                continue
            log.update(accepted=True, after=after, move=move, inset_mil=inset, polish=polish,
                       trunk_bound=trunk_bound(before, after))
            return updated, log
    return None, log
