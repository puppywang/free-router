"""Place a crystal and both load capacitors together and synthesize two short planar trees."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import product

from . import flat_layout, link_paths
from .bundle_job import dogleg
from .coupled_maze import _lines
from .mirrored_link import within_limit
from .model import is_gnd
from .placement import inside_outline, rect_overlap, transformed
from .route_pairs import _check_copper
from .semantic import crystal_analysis, decap_analysis
from .si import run_si
from .spacing import SpacingIndex, trace
from .via_relief import inside


def group(board):
    rows = sorted(crystal_analysis(board), key=lambda r: r["net"])
    if len(rows) != 2 or rows[0]["xtal"] != rows[1]["xtal"]:
        raise ValueError("Expected one two-signal crystal")
    names = {r["net"] for r in rows}
    pins = [board.pad(r["ic_pin"]) for r in rows]
    if len(names) != 2 or pins[0].comp != pins[1].comp:
        raise ValueError("Ambiguous clock host")
    caps = []
    nets = board.nets()
    for r in rows:
        name = r["net"]
        if (
            len(r["load_caps"]) != 1
            or len(nets[name]) != 3
            or any(p.through or not p.on("Top") for p in nets[name])
        ):
            raise ValueError("Expected three top terminals per oscillator net")
        ref = r["load_caps"][0][0]
        c = board.comps[ref]
        if not c.is_two_pin or not any(is_gnd(p.net) for p in c.pads):
            raise ValueError("Expected grounded load capacitor")
        caps.append(ref)
    crystal = board.comps[rows[0]["xtal"]]
    if len(set(caps)) != 2 or any(not is_gnd(p.net) and p.net not in names for p in crystal.pads):
        raise ValueError("Unexpected crystal terminals")
    return crystal.ref, tuple(caps), tuple(p.key for p in pins)


def _xy(p):
    return p.x, p.y


def _pin(c, n):
    (p,) = [p for p in c.pads if p.net == n]
    return p


def _fits(b, c, exclude):
    gap = b.source["spec"]["clearance"]
    return inside_outline(b, c.bbox) and not any(
        rect_overlap(c.bbox, u.bbox, gap) > 1e-7
        for k, u in b.comps.items()
        if k not in exclude and u.side == "Top"
    )


def _caps(b, c, xtal, signal, exclude):
    # Put the load pad facing the crystal pad. The return pad faces outward.
    margin = b.source["spec"]["clearance"] + 1
    for a in (0, 90, 180, 270):
        cap = transformed(c, 0, 0, a)
        pin = _pin(cap, signal.net)
        j = int(abs(pin.y) > abs(pin.x))
        side = 1 if _xy(pin)[j] < 0 else -1
        at = list(_xy(signal))
        for orient in (a, (a + 90) % 360, (a - 90) % 360):
            shifted = transformed(c, 0, 0, orient)
            at[j] = (
                xtal.bbox[j + (2 if side > 0 else 0)] - shifted.bbox[j + (2 if side < 0 else 0)] + side * margin
            )
            for off in (0, -20, 20, -40, 40, -60, 60):
                at[1 - j] = _xy(signal)[1 - j] - _xy(_pin(shifted, signal.net))[1 - j] + off
                cand = transformed(c, *at, orient)
                delta = [abs(u - v) for u, v in zip(_xy(signal), _xy(_pin(cand, signal.net)))]
                if (max(delta) + (math.sqrt(2) - 1) * min(delta)) * 0.0254 <= 3 and _fits(b, cand, exclude):
                    yield cand


def _groups(board, refs, max_move_mm, displaced=None):
    y, caps, hosts = refs
    excluded = {y, *caps, displaced}
    pins = [board.pad(h) for h in hosts]
    center = tuple(sum(coord) * 0.5 for coord in zip(*map(_xy, pins)))
    host = board.comps[pins[0].comp]
    gap = board.source["spec"]["clearance"]
    j = int(
        min(abs(center[0] - host.bbox[k]) for k in [0, 2]) > min(abs(center[1] - host.bbox[k]) for k in [1, 3])
    )
    side = 1 if center[j] > _xy(host)[j] else -1
    for a in (0, 90, 180, 270):
        ref = transformed(board.comps[y], 0, 0, a)
        start = host.bbox[j + (2 if side > 0 else 0)] + side * (gap + 1) - ref.bbox[j + (2 if side < 0 else 0)]
        for offset, depth in product(range(-14, 15), range(10)):
            at = list(center)
            at[j] = start + side * depth * 17
            at[1 - j] += offset * 15
            crystal = transformed(ref, *at)
            if not _fits(board, crystal, excluded):
                continue
            signals = [_pin(crystal, p.net) for p in pins]
            spans = [math.dist(_xy(p), _xy(q)) for p, q in zip(pins, signals)]
            if max(spans) > 250:
                continue
            loads = [list(_caps(board, board.comps[k], crystal, q, excluded)) for k, q in zip(caps, signals)]
            for p, q in product(*loads):
                if rect_overlap(p.bbox, q.bbox, gap) > 1e-7:
                    continue
                plans = {c.ref: (c.x, c.y, c.rot) for c in (crystal, p, q)}
                if not within_limit(board, plans, max_move_mm):
                    continue
                score = (
                    sum(spans)
                    + max(spans)
                    + sum(math.dist(_xy(_pin(k, t.net)), _xy(t)) for k, t in zip((p, q), signals))
                )
                yield score, plans


def _fan(b, y, ref, host, index):
    p = b.pad(host)
    n = p.net
    w = b.rules.width_of(n)
    a = _xy(p)
    u = _xy(_pin(b.comps[y], n))
    v = _xy(_pin(b.comps[ref], n))
    j = int(p.h > p.w)
    lead = list(a)
    lead[j] += math.copysign(max(p.h, p.w) / 2 + w + b.rules.clearance_of(n), a[j] - _xy(b.comps[p.comp])[j])
    for inset in (0, 10, 20, 35, 50, 70):
        tip = list(lead)
        tip[j] += math.copysign(inset, lead[j] - a[j])
        tip = tuple(tip)
        for path in (dogleg(tip, u), dogleg(u, tip)[::-1]):
            start = [a, *path]
            if abs(path[1][j] - tip[j]) < 1e-7:
                chamfer = min(w, abs(path[1][1 - j] - tip[1 - j]) * 0.5)
                first, last = list(tip), list(tip)
                first[j] -= math.copysign(chamfer, tip[j] - a[j])
                last[1 - j] += math.copysign(chamfer, path[1][1 - j] - tip[1 - j])
                start = [a, tuple(first), tuple(last), *path[1:]]
            trunk = _lines(n, "Top", w, start)
            load = _lines(n, "Top", w, dogleg(u, v))
            if sum(s.length for s in trunk) > 250 or sum(s.length for s in load) * 0.0254 > 3:
                continue
            if any(index.blocker(trace(s)) or not inside(b, trace(s)) for s in trunk + load):
                continue
            yield trunk + load


def verify(board, refs):
    y, caps, hosts = refs
    lengths = {}
    for cap, key in zip(caps, hosts):
        n = board.pad(key).net
        end = _pin(board.comps[y], n).key
        path = link_paths._tree(board, n)
        trunk = path(key, end)
        arm = path(end, _pin(board.comps[cap], n).key)
        if (
            trunk > 250 * 0.0254 + 1e-6
            or arm > 3 + 1e-6
            or abs(trunk + arm - path(key, _pin(board.comps[cap], n).key)) > 1e-6
        ):
            raise ValueError("Long or branched clock")
        lengths[n] = dict(host_mm=trunk, load_mm=arm)
    index = SpacingIndex(board)
    if any(
        abs(s.w - board.rules.width_of(s.net)) > 1e-6 or not inside(board, trace(s)) or index.blocker(trace(s))
        for s in board.segs
        if s.net in lengths
    ):
        raise ValueError("Clock width, boundary or clearance")
    _check_copper(board, set(lengths))
    if any(set(lengths).intersection(i["nets"]) for i in run_si(board)["issues"]):
        raise ValueError("Clock SI")
    return lengths


def _nearby(board, refs, locked):
    y, caps, keys = refs
    host = board.pad(keys[0]).comp
    center = tuple(sum(x) / 2 for x in zip(*[_xy(board.pad(k)) for k in keys]))
    fixed = set(locked) | set(board.source["spec"].get("fixed", {}))
    for row in decap_analysis(board):
        ref = row["cap"]
        c = board.comps[ref]
        if (
            ref in fixed
            or c.fixed
            or not c.is_two_pin
            or c.side != "Top"
            or any(p.through for p in c.pads)
            or row["shared_pin"]
            or ref in caps
            or board.pad(row["ic_pin"]).comp != host
            or not any(is_gnd(p.net) for p in c.pads)
            or math.dist(center, _xy(c)) > 250
        ):
            continue
        yield row
    # A local shunt may slide along the same package edge within two fixed radii.
    nets = board.nets()
    for ref, c in board.comps.items():
        if (
            ref in fixed
            or c.fixed
            or not c.is_two_pin
            or c.side != "Top"
            or not ref.startswith("R")
            or any(p.through for p in c.pads)
            or not any(is_gnd(p.net) for p in c.pads)
            or math.dist(center, _xy(c)) > 300
        ):
            continue
        signal = [p for p in c.pads if p.net and not is_gnd(p.net)]
        if len(signal) != 1:
            continue
        n = signal[0].net
        target = [p for p in nets[n] if p.comp == host]
        if len(nets[n]) == 2 and len(target) == 1 and n not in board.planes:
            yield dict(
                cap=ref, ic_pin=target[0].key, dist=math.dist(_xy(signal[0]), _xy(target[0])), shunt=True
            )


def _acceptable(row, candidate, source, distance):
    if row.get("shunt"):
        return distance <= 120 and math.dist(_xy(candidate), _xy(source)) <= 100
    return distance < row["dist"]


def _rehome(board, plans, row, max_move_mm):
    ref = row["cap"]
    c = board.comps[ref]
    gap = board.source["spec"]["clearance"]
    moved = [transformed(board.comps[k], *p) for k, p in plans.items()]
    if not any(rect_overlap(c.bbox, m.bbox, gap) > 1e-7 for m in moved):
        return
    pin = board.pad(row["ic_pin"])
    host = board.comps[pin.comp]
    j = int(pin.h > pin.w)
    side = 1 if _xy(pin)[j] > _xy(host)[j] else -1
    for angle in (0, 90, 180, 270):
        cap = transformed(c, 0, 0, angle)
        if not row.get("shunt") and _xy(_pin(cap, pin.net))[j] * side >= -1:
            continue
        at = list(_xy(pin))
        at[j] = host.bbox[j + (2 if side > 0 else 0)] + side * (gap + 1) - cap.bbox[j + (2 if side < 0 else 0)]
        for i in range(20):
            for sign in (1, -1):
                at[1 - j] = _xy(pin)[1 - j] + i * 10 * sign
                shift = {ref: (*at, angle)}
                if not within_limit(board, shift, max_move_mm):
                    continue
                proposed = transformed(c, *at, angle)
                distance = math.dist(_xy(_pin(proposed, pin.net)), _xy(pin))
                if not _acceptable(row, proposed, c, distance) or any(
                    rect_overlap(proposed.bbox, m.bbox, gap) > 1e-7 for m in moved
                ):
                    continue
                if _fits(board, proposed, {*plans, ref}):
                    return shift
    return None


def _arrangements(original, refs, max_move_mm, locked):
    for row in [None, *list(_nearby(original, refs, locked))[:3]]:
        ref = row["cap"] if row else None
        board = flat_layout.aligned(original, [ref]) if row else original
        layouts = sorted(_groups(board, refs, max_move_mm, ref), key=lambda r: r[0])
        for i, (_, plans) in enumerate(layouts[:840]):
            if row:
                shift = _rehome(board, plans, row, max_move_mm)
                if not shift:
                    continue
                plans.update(shift)
            yield board, plans, i, len(layouts)


def relocation(original, placed, plans, refs, locked=()):
    y, caps, hosts = refs
    moved = set(plans) - {y, *caps}
    if not moved:
        return None
    (row,) = [r for r in _nearby(original, refs, locked) if r["cap"] in moved]
    (ref,) = moved
    gap = original.source["spec"]["clearance"]
    if not any(rect_overlap(original.comps[ref].bbox, placed.comps[k].bbox, gap) > 1e-7 for k in (y, *caps)):
        raise ValueError("Unnecessary decoupling move")
    pin = placed.pad(row["ic_pin"])
    after = math.dist(_xy(_pin(placed.comps[ref], pin.net)), _xy(pin))
    if not _acceptable(row, placed.comps[ref], original.comps[ref], after):
        raise ValueError("Passive placement exceeds allowed distance")
    return dict(
        kind="shunt" if row.get("shunt") else "decoupling",
        ref=ref,
        net=pin.net,
        target=pin.key,
        before_mm=row["dist"] * 0.0254,
        after_mm=after * 0.0254,
    )


def options(original, max_move_mm=None, locked=()):
    refs = group(original)
    y, caps, hosts = refs
    names = {original.pad(h).net for h in hosts}
    b = flat_layout.aligned(original, [y, *caps, original.pad(hosts[0]).comp])
    for aligned, plans, i, count in _arrangements(b, refs, max_move_mm, locked):
        placed = flat_layout.validate(aligned, plans, locked)
        ix = SpacingIndex(placed, octagonal_tracks=True, octagonal_vias=True)
        for routes in product(*(_fan(placed, y, c, h, ix) for c, h in zip(caps, hosts))):
            q = replace(placed, routed=True, segs=placed.segs + routes[0] + routes[1])
            check = SpacingIndex(q, octagonal_tracks=True, octagonal_vias=True)
            if any(check.blocker(trace(s)) for s in q.segs if s.net in names):
                continue
            try:
                detail = verify(q, refs)
            except ValueError:
                continue
            yield (
                q,
                dict(
                    plans=plans,
                    rank=i,
                    choices=count,
                    lengths=detail,
                    passive=relocation(b, placed, plans, refs, locked),
                ),
            )
            break
