"""Jointly replace two local detours and, if necessary, shift one obstructing bypass."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from itertools import islice, product
import math

from .bundle_job import dogleg
from .joint import balance
from .refine import assess, pair_nets, quality, splice
from .shunt import _envelopes, decoupler, translate
from .si import _uncoupled, run_si
from .spacing import SpacingIndex, separation, trace


@dataclass
class Cut:
    remove: tuple
    add: list
    saved: float
    ref: str | None


def windows(board, net, span=10):
    """Walk a short contiguous subpath in either direction. Stop at branches and holes."""
    edges = defaultdict(list)
    holes = {(v.x, v.y) for v in board.vias if v.net == net}
    for i, s in enumerate(board.segs):
        if s.net == net:
            a, b = (s.x1, s.y1), (s.x2, s.y2)
            edges[s.layer, a].append((i, b))
            edges[s.layer, b].append((i, a))
    seen = set()
    for (layer, a), arms in edges.items():
        for i, b in arms:
            path, length = [], 0.
            while i not in path and len(path) < span:
                path.append(i)
                length += board.segs[i].length
                if len(path) >= 2 and a != b:
                    for reverse in (False, True):
                        points = dogleg(b, a)[::-1] if reverse else dogleg(a, b)
                        key = tuple(sorted(path)), min(tuple(points), tuple(points[::-1]))
                        if key in seen:
                            continue
                        seen.add(key)
                        lines = [replace(board.segs[i], x1=x, y1=y, x2=u, y2=v)
                                 for (x, y), (u, v) in zip(points, points[1:])]
                        saved = length-sum(s.length for s in lines)
                        if saved > .5 and min(s.length for s in lines) >= board.segs[i].w:
                            yield tuple(path), lines, saved
                if b in holes or len(edges[layer, b]) != 2:
                    break
                i, b = next(edge for edge in edges[layer, b] if edge[0] != i)


def _cuts(board, net, index, bindings, locked, movable):
    """A movable obstacle must be attributable to exactly one supported package."""
    candidates = []
    for path, lines, saved in windows(board, net):
        blockers = {o.owner for line in lines for o in index.blockers(trace(line))}
        part = None
        if blockers:
            if not movable:
                continue
            refs = {name.split(".")[0] for name in blockers if "." in name and "@" not in name}
            if len(refs) != 1:
                continue
            part, = refs
            if part not in bindings:
                bindings[part] = decoupler(board, part, locked)
            if not bindings[part]:
                continue
            c, via, feed, _ = bindings[part]
            permitted = {p.key for p in c.pads} | {f"{via.net}@{via.x:g},{via.y:g}", feed.net}
            if not blockers <= permitted:
                continue
        candidates.append(Cut(path, lines, saved, part))
    return [Cut((), [], 0., None)] + sorted(candidates, key=lambda x: -x.saved)[:36]


def _uncoupled_length(legs, pads, gap, breakout):
    a, b = legs
    return sum(_uncoupled(s, opposite, pads, gap, breakout)[0]
               for traces, opposite in ((a, b), (b, a)) for s in traces)*.0254/2


def _proposals(board, dp, si, old, choices):
    nets = pair_nets(dp)
    pads = [(p.x, p.y) for p in board.pads if p.net in nets]
    gap = 2*board.rules.pitch_of(nets[0])+4
    breakout = si["config"]["si_breakout_mil"]
    paths = [[(i, s) for i, s in enumerate(board.segs) if s.net == n] for n in nets]
    path = old["path"]
    proposals = []
    clearance = max(dp.get("gap_mil", 0), *(board.rules.clearance_of(n) for n in nets))
    for pair in product(*choices):
        refs = {cut.ref for cut in pair if cut.ref}
        if len(refs) > 1 or not any(cut.remove for cut in pair):
            continue
        skew = abs(path["p"]["mm"]-path["n"]["mm"] - (pair[0].saved-pair[1].saved)*.0254)
        if skew > 6*1.12*(math.sqrt(2)-1)*2*board.rules.pitch_of(nets[0])*.0254:
            continue
        legs = [[s for i, s in rows if i not in cut.remove]+cut.add for rows, cut in zip(paths, pair)]
        if any(s.layer == t.layer and separation(trace(s), trace(t)) + 1e-7 < clearance
               for cut, opposite in zip(pair, reversed(legs)) for s in cut.add for t in opposite):
            continue
        free = _uncoupled_length(legs, pads, gap, breakout)
        if free >= old["uncoupled_mid_mm"]-.001:
            continue
        cost = round(free, 4), len(refs), round(skew, 4), sum(len(c.remove) for c in pair)
        proposals.append((cost, pair, next(iter(refs), None)))
    return sorted(proposals, key=lambda r: r[0])


def compact(board, dp, z, series=(), *, movable=False, locked=(), max_move=60, growth=.05, limit=32):
    """Rank paired shortcuts by uncoupled length, then try restoring the physical skew."""
    nets = pair_nets(dp)
    if set(nets).intersection(locked):
        raise ValueError("Locked target")
    old = quality(board, dp, z)
    info = dict(accepted=False, attempts=0, rejected=Counter())
    if old["unpaired_vias"] or old["uncoupled_mid_mm"] < .001 or not old["path"]["symmetric"]:
        return None, info
    si = run_si(board)
    bindings, envelopes = {}, None
    index = SpacingIndex(board, nets)
    choices = [_cuts(board, n, index, bindings, locked, movable) for n in nets]
    options = _proposals(board, dp, si, old, choices)
    info.update(choices=[len(c)-1 for c in choices], proposals=len(options))
    for _, pair, ref in options[:limit]:
        info["attempts"] += 1
        removed = {i for cut in pair for i in cut.remove}
        segs = [s for i, s in enumerate(board.segs) if i not in removed] + pair[0].add + pair[1].add
        trial = replace(board, segs=segs)
        move = None
        if ref:
            if envelopes is None:
                envelopes = _envelopes(board)
            via = bindings[ref][1]
            returns = [(r["at"], r["nearest_mil"]) for r in si["return_paths"]
                       if r["need"] == "via" and via.net in r["plane_nets"] and r["nearest_mil"] is not None
                       and math.dist(r["at"], (via.x, via.y)) <= r["nearest_mil"]+.06]
            trial, move = translate(trial, bindings[ref], envelopes, max_move, returns)
            if trial is None:
                info["rejected"]["no_safe_translation"] += 1
                continue
        try:
            trial, _ = splice(trial, trial, dp)
            for tuned, tune in islice(balance(trial, dp, z), 8):
                result, detail = assess(trial, tuned, dp, z, old, si, growth, series)
                if result is None:
                    info["rejected"].update(detail["rejected"])
                    continue
                if detail["after"]["uncoupled_mid_mm"] >= old["uncoupled_mid_mm"]-.001:
                    continue
                info.update(accepted=True, before=old, after=detail["after"], tune=tune,
                            bypass=move, removed_mil=[cut.saved for cut in pair])
                return result, info
        except ValueError as exc:
            info["rejected"][str(exc)] += 1
    return None, info
