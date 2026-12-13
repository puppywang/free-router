"""Slide a blocking rail between parallel bends without moving either terminal."""

from __future__ import annotations

import math
from dataclasses import replace

from . import semantic, si
from .control_maze import protected
from .junction_relief import _adjacent, _vector
from .spacing import SpacingIndex, explicit_copper, separation, trace
from .via_relief import inside


def _flip(s):
    return replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1)


def _triple(board, j):
    mid = board.segs[j]
    direction = _vector(mid)
    if not direction or all(direction):
        return
    left = _adjacent(board, j, _flip(mid))
    right = _adjacent(board, j, mid)
    if not left or not right:
        return
    i, prev = left
    k, nxt = right
    prev = _flip(prev)
    diag = _vector(nxt)
    if i == k or not diag or not all(diag) or _vector(prev) != diag:
        return
    if sum(a * b for a, b in zip(direction, diag)) != 1:
        return
    if any(s.w != mid.w or s.arc >= 0 or s.scale != 1 for s in (prev, mid, nxt)):
        return
    return {i: prev, j: mid, k: nxt}, diag


def _touches(lines, objects):
    return {
        (i, n) for i, s in lines.items() for n, obj in enumerate(objects) if separation(trace(s), obj) <= 1e-7
    }


def _positions(board, index, j):
    parts = _triple(board, j)
    if not parts:
        return
    lines, diag = parts
    (i, prev), (_, mid), (k, nxt) = lines.items()
    bare = replace(board, segs=[s for m, s in enumerate(board.segs) if m not in lines])
    same = [obj for obj in explicit_copper(bare) if obj.net == mid.net and obj.layer in (mid.layer, "*")]
    touches = _touches(lines, same)
    # Only a continuation on the two fixed ends is allowed. Reject hidden tees,
    # even if another path could maintain connectivity after cutting one off.
    for arm, n in touches:
        if arm == j:
            return
        s = lines[arm]
        end = (s.x1, s.y1) if arm == i else (s.x2, s.y2)
        if not any(math.dist(end, p) < 1e-6 for p in same[n].points):
            return
    for step in (6, 5, 4, 3, 2, 1):
        for sign in (1, -1):
            dx, dy = (sign * step * v for v in diag)
            a, b = mid.x1 + dx, mid.y1 + dy
            c, d = mid.x2 + dx, mid.y2 + dy
            changes = {
                i: replace(prev, x2=a, y2=b),
                j: replace(mid, x1=a, y1=b, x2=c, y2=d),
                k: replace(nxt, x1=c, y1=d),
            }
            if any(s.length < s.w or _vector(s) != _vector(lines[idx]) for idx, s in changes.items()):
                continue
            if abs(sum(s.length for s in changes.values()) - sum(s.length for s in lines.values())) > 1e-7:
                continue
            if any(not inside(board, trace(s)) or index.blocker(trace(s)) for s in changes.values()):
                continue
            updated = _touches(changes, same)
            # The middle trace may enter the annulus already terminating
            # an arm. The arm must still reach that exact via centre.
            if not touches <= updated or any(
                arm != j or same[n].kind != "Via" or not ({(i, n), (k, n)} & touches)
                for arm, n in updated - touches
            ):
                continue
            trial = replace(board, segs=board.segs.copy())
            for idx, s in changes.items():
                trial.segs[idx] = s if _vector(s) == _vector(board.segs[idx]) else _flip(s)
            yield (
                trial,
                dict(
                    net=mid.net,
                    layer=mid.layer,
                    before=[trace(s).points for s in lines.values()],
                    after=[trace(s).points for s in changes.values()],
                    delta_mil=[dx, dy],
                    width_mil=mid.w,
                ),
            )


def alternatives(board, fixed, blockers):
    """Only residual power tracks actually encountered by the via search are eligible."""
    if not blockers:
        return
    excluded = set(board.planes) | protected(board) | {s.net for s in fixed.segs + fixed.vias}
    excluded.update(d[k] for d in board.diff_pairs for k in ("p", "n"))
    cfg = {**si.SI_DEFAULTS, **(board.source.get("spec", {}).get("analysis") or {})}
    excluded.update(si.classify_nets(board, cfg))
    rails = semantic.power_nets(board) - excluded
    index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    for j, s in enumerate(board.segs):
        if s.net in rails and trace(s) in blockers:
            yield from _positions(board, index, j)
