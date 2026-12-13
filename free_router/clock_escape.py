"""Route a clock from a surface pin to a plated header with a nearby return capacitor."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import product

from . import flat_layout, semantic, si
from . import signal_maze as sm
from .bundle_job import dogleg
from .coupled_maze import _lines
from .mirrored_link import within_limit
from .model import Via
from .placement import transformed
from .spacing import SpacingIndex, explicit_copper, trace
from .transit import _coord as xy
from .transit import supported
from .via_relief import hole, inside


def clocks(board, status):
    result = set()
    for issue in status["issues"]:
        if issue["kind"] != "si_return_path" or issue["class"] != "clock":
            continue
        (n,) = issue["nets"]
        pads = board.nets()[n]
        if (
            len(pads) == 2
            and sum(p.through for p in pads) == 1
            and any(not p.through and p.on("Top") and board.comps[p.comp].is_ic for p in pads)
            and all(supported(board, [n], side) for side in ("Top", "Bottom"))
        ):
            result.add(n)
    return sorted(result)


def _sides(board):
    inner = board.layers[1:-1]
    if len(inner) != 2:
        raise ValueError("Need two distinct internal references for this clock search")
    refs = [[n for n, layers in board.planes.items() if layer in layers] for layer in inner]
    nets = [n for row in refs for n in row]
    if any(len(row) != 1 for row in refs) or len(set(nets)) != 2:
        raise ValueError("Expected two separate reference planes")
    return set(nets)


def _caps(b, start):
    planes = _sides(b)
    return [
        c
        for c in b.comps.values()
        if c.is_two_pin
        and c.ref.startswith("C")
        and {p.net for p in c.pads} == planes
        and math.dist(xy(c), xy(start)) <= 335
    ]


def _routed(b, prior, n):
    start, end = sorted(b.nets()[n], key=lambda p: p.through)
    ix = SpacingIndex(b, octagonal_tracks=True, octagonal_vias=True)
    rails = semantic.power_nets(prior) - set(b.planes)
    for obj in explicit_copper(prior):
        if obj.kind in ("Via", "Track") and obj.net in rails:
            ix.add(obj)
    row = sm._record(n)
    tree = sm.SignalTree(b, n, ix, (24, 12), 0, row, 20000)
    tree.layers = ["Top"]
    tree.z = {"Top": 0}
    for path in [dogleg(xy(start), xy(end)), dogleg(xy(end), xy(start))[::-1]]:
        lines = _lines(n, "Top", tree.width, path)
        if lines and all(tree.clear(trace(s)) for s in lines):
            return replace(b, segs=b.segs + lines), dict(checks=row["checks"], planar=True)
    opts = []
    for c in _caps(b, start):
        for i, k in product(range(-14, 15), repeat=2):
            pt = round(start.x + 10 * i, 5), round(start.y + 10 * k, 5)
            cap, far = sorted(math.dist(xy(p), pt) for p in c.pads)
            if cap > si.SI_DEFAULTS["si_return_cap_mil"] - 4 or not tree.via(pt, []):
                continue
            # Allow space for a short lead-out beyond the farther capacitor pad.
            crowded = far + tree.size[0] + tree.gap > si.SI_DEFAULTS["si_return_cap_mil"]
            opts.append(
                (crowded, math.dist(xy(start), pt) + 0.32 * math.dist(pt, xy(end)) + 0.6 * cap, pt, cap, c.ref)
            )
    preferred = [r for r in sorted(opts) if not r[0]][:5]
    remaining = sorted((r for r in opts if r not in preferred), key=lambda r: r[1:])
    for _, cost, pt, cap, ref in (preferred + remaining)[:28]:
        if row["checks"] >= 32000:
            break
        tree = sm.SignalTree(b, n, ix, (24, 12), 0, row, 36000)
        tree.layers = ["Top"]
        tree.z = {"Top": 0}
        if not tree.connect(start, {"Top": {pt}}, 6, row["checks"] + 1200):
            continue
        t = sm.SignalTree(b, n, ix, None, 0, row, 36000)
        t.layers = ["Bottom"]
        t.z = {"Bottom": 0}
        if not t.connect(end, {"Bottom": {pt}}, 10, row["checks"] + 2200):
            continue
        return (
            replace(b, segs=b.segs + tree.lines + t.lines, vias=b.vias + [Via(n, *pt, 24, 12)]),
            dict(checks=row["checks"], via=pt, cap=ref, distance_mil=cap),
        )
    return None


def _moves(board, original, start, max_move_mm, locked):
    subjects = []
    for row in semantic.decap_analysis(original):
        key, ref = row["ic_pin"], row["cap"]
        pin = board.pad(key)
        c = board.comps[ref]
        if (
            row["shared_pin"]
            or row["excess"] <= 0
            or pin.comp != start.comp
            or c.fixed
            or ref in locked
            or not c.is_two_pin
            or any(p.through for p in c.pads)
            or {p.net for p in c.pads} != _sides(board)
        ):
            continue
        subjects.append((math.dist(xy(pin), xy(start)), ref, key, row["dist"]))
    for dist, ref, key, before in sorted(subjects)[:3]:
        if dist > 150:
            continue
        pin = board.pad(key)
        part = board.comps[ref]
        host = board.comps[start.comp]
        j = int(pin.h > pin.w)
        side = 1 if xy(pin)[j] > xy(host)[j] else -1
        for angle in (0, 90, 180, 270):
            zero = transformed(part, 0, 0, angle)
            (power,) = [p for p in zero.pads if p.net == pin.net]
            if xy(power)[j] * side >= -1:
                continue
            at = list(xy(pin))
            margin = board.source["spec"]["clearance"] + 5
            at[j] = round(
                host.bbox[j + (2 if side > 0 else 0)] + side * margin - zero.bbox[j + (2 if side < 0 else 0)], 1
            )
            for step in range(13):
                for sign in (-1, 1) if step else (1,):
                    at[1 - j] = round(xy(pin)[1 - j] + step * sign * 10, 1)
                    move = {ref: (*at, angle)}
                    if not within_limit(board, move, max_move_mm):
                        continue
                    try:
                        changed = flat_layout.validate(board, move, locked)
                    except ValueError:
                        continue
                    after = math.dist(xy(changed.pad(power.key)), xy(pin))
                    if after >= before or after > 120:
                        continue
                    ix = SpacingIndex(changed, octagonal_tracks=True, octagonal_vias=True)
                    if any(ix.blocker(trace(s)) for s in changed.segs):
                        continue
                    yield changed, move, dict(ref=ref, target=key, before_mil=before, after_mil=after)


def route(b, prior, original, n, max_move_mm, locked):
    result = _routed(b, prior, n)
    if result:
        routed, path = result
        return routed, {}, dict(path=path)
    (start,) = [p for p in b.nets()[n] if not p.through]
    for i, (moved, plan, details) in enumerate(_moves(b, original, start, max_move_mm, locked)):
        if i >= 8:
            break
        result = _routed(moved, prior, n)
        if result:
            routed, path = result
            return routed, plan, dict(path=path, shift=details)
    raise ValueError("No return-aware clock route on " + n)


def inspect(board, names, status):
    ix = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    report = {}
    for n in names:
        segs = [s for s in board.segs if s.net == n]
        vias = [v for v in board.vias if v.net == n]
        returns = [r for r in status["return_paths"] if r["net"] == n]
        if (
            not segs
            or len(vias) > 1
            or len(returns) != len(vias)
            or any(r["missing"] or r["need"] != "cap" for r in returns)
            or any(s.layer not in {"Top", "Bottom"} or abs(s.w - board.rules.width_of(n)) > 1e-6 for s in segs)
            or any(
                not inside(board, g) or ix.blocker(g)
                for g in [*(trace(s) for s in segs), *(hole(v) for v in vias)]
            )
        ):
            raise ValueError("Clock reference or clearance failure on " + n)
        report[n] = dict(planar_mm=sum(s.length for s in segs) * 0.0254, vias=len(vias), returns=returns)
    return report
