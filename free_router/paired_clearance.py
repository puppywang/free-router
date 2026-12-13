"""Clear a new non-ground antipad by translating both legs of a coupled section."""

from __future__ import annotations

import math
from dataclasses import replace

from .fanout_escape import _fixed_lines, _xy
from .model import is_gnd
from .pair_slide import offsets
from .refine import pair_nets, quality, reasons, splice
from .spacing import separation, trace
from .via_relief import hole


def _near(shape, point, reach):
    a, b, c, d = shape.bounds(reach)
    return a <= point[0] <= c and b <= point[1] <= d


def nearby(board, critical, center, reach):
    return [trace(s) for s in board.segs if s.net in critical and _near(trace(s), center, reach)]


def margin(via, lines):
    disk = hole(via)
    return min(
        (separation(disk, s) for s in lines if s.net != via.net and _near(s, _xy(via), via.d / 2 + 100)),
        default=100.0,
    )


def _translations(board, pair, distance, span, forbidden):
    """Match the actual parallel middle segments, even if input directions differ."""
    names = pair_nets(pair)
    if set(names) & set(forbidden):
        return
    segments = [s for s in board.segs if s.net in names]
    locked = [board.segs[i] for name in names for i in _fixed_lines(board, name)]
    pitch = pair["gap_mil"] + pair["width_mil"]
    options = {name: {} for name in names}
    for changes, meta in offsets(segments, board.vias, pitch, span, step=1):
        if any(segments[i] in locked for i in changes):
            continue
        dx, dy = (round(v, 4) for v in meta["delta_mil"])
        mid = list(changes)[1]
        key = (meta["layer"], dx, dy)
        options[meta["net"]].setdefault(key, []).append((mid, changes))
    first, second = (options[n] for n in names)
    for layer, x, y in sorted(first.keys() & second.keys(), key=lambda k: (math.hypot(*k[1:]), k)):
        for i, u in first[layer, x, y]:
            for j, v in second[layer, x, y]:
                a, b = segments[i], segments[j]
                if not (distance(a) or distance(b)):
                    continue
                if not pair["gap_mil"] - 1e-7 <= separation(trace(a), trace(b)) <= pair["gap_mil"] * 1.1:
                    continue
                if abs(a.length - b.length) > 0.2:
                    continue
                # Equal signed motion plus coincident headings preserves the coupling gap.
                av = (a.x2 - a.x1, a.y2 - a.y1)
                bv = (b.x2 - b.x1, b.y2 - b.y1)
                if abs(av[0] * bv[1] - av[1] * bv[0]) > 1e-4:
                    continue
                changed = {
                    k: replace(s, x1=round(s.x1, 4), y1=round(s.y1, 4), x2=round(s.x2, 4), y2=round(s.y2, 4))
                    for k, s in {**u, **v}.items()
                }
                out = [changed.get(k, s) for k, s in enumerate(segments)]
                yield (
                    out,
                    list(changed.values()),
                    dict(layer=layer, delta_mil=[x, y], pair=pair["name"], nets=list(names)),
                )


def clear_pair(board, via, z, critical, gap, locked, span):
    """Move one affected pair only if both exact leg lengths and all transitions survive."""
    disk = hole(via)

    def shadow(s):
        t = trace(s)
        return _near(t, _xy(via), via.d / 2 + gap) and separation(t, disk) < gap

    affected = {s.net for s in board.segs if s.net in critical and shadow(s)}
    if not affected:
        return board, None
    pairs = [d for d in board.diff_pairs if affected <= set(pair_nets(d))]
    if len(pairs) != 1 or not span:
        raise ValueError("No movable pair at antipad")
    (pair,) = pairs
    names = pair_nets(pair)
    prev = quality(board, pair, z)
    for lines, changed, action in _translations(board, pair, shadow, span, locked):
        if any(shadow(s) for s in lines):
            continue
        if any(
            margin(v, list(map(trace, changed))) < gap
            for v in board.vias
            if not is_gnd(v.net) and v.net not in names
        ):
            continue
        seed = replace(board, segs=lines, vias=[v for v in board.vias if v.net in names])
        try:
            updated, resized = splice(board, seed, pair)
            if resized:
                continue
            after = quality(updated, pair, z)
        except ValueError:
            continue
        if set(reasons(prev, after, 0)) - {"no_gain"}:
            continue
        if any(
            abs(prev["path"][leg]["mm"] - after["path"][leg]["mm"]) > 1e-7
            or prev["path"][leg]["transitions"] != after["path"][leg]["transitions"]
            for leg in ("p", "n")
        ):
            continue
        action.update(before=prev, after=after)
        return updated, action
    raise ValueError("No length-preserving pair clearance")
