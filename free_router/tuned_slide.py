"""Offset an axial differential run while preserving an existing length tuning jog."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

from .fanout_escape import _endpoints, _fixed_lines
from .model import is_gnd
from .paired_clearance import margin
from .refine import pair_nets, quality, reasons, splice
from .spacing import trace


def _chains(board, net, layer):
    """Order a surface section from either end. Stop at a drill or a fork."""
    starts = defaultdict(list)
    stops = {(v.x, v.y) for v in board.vias if v.net == net}
    for i, s in enumerate(board.segs):
        if s.net == net and s.layer == layer:
            a, b = _endpoints(s)
            starts[a].append((i, b))
            starts[b].append((i, a))
    for first in starts:
        if len(starts[first]) != 1:
            continue
        lines = []
        pts = [first]
        point = first
        while len(lines) < len(starts):
            options = [(j, q) for j, q in starts[point] if j not in lines]
            if len(options) != 1:
                break
            j, point = options[0]
            lines.append(j)
            pts.append(point)
            if point in stops:
                break
        if lines:
            yield pts, lines


def _sections(board, net, layer, pattern):
    for points, ids in _chains(board, net, layer):
        for off in range(len(ids) - len(pattern) + 1):
            pts = points[off : off + len(pattern) + 1]
            if all(
                (v[1] - p[1]) > 0 and abs(v[0] - p[0] - slope * (v[1] - p[1])) < 0.0001
                for p, v, slope in zip(pts, pts[1:], pattern)
            ):
                yield pts, ids[off : off + len(pattern)]


def _view(board, axis, across, along):
    def project(a):
        return a[axis] * across, a[1 - axis] * along

    segs = [
        replace(s, x1=u[0], y1=u[1], x2=v[0], y2=v[1])
        for s in board.segs
        for u, v in [tuple(project(p) for p in _endpoints(s))]
    ]
    vias = [replace(v, x=project((v.x, v.y))[0], y=project((v.x, v.y))[1]) for v in board.vias]
    return replace(board, segs=segs, vias=vias)


def _edits(board, pair, layer, axis, across, along, start, end, span):
    # Local +x points toward the obstructed far-side pad. Local +y
    # follows both runs. Only translate a complete jog, including its crown.
    local = _view(board, axis, across, along)
    names = pair_nets(pair)
    pitch = pair["gap_mil"] + pair["width_mil"]
    frozen = set().union(*(_fixed_lines(board, n) for n in names))

    def move(net, pts):
        def xy(p):
            u, v = round(p[0] * across, 4), round(p[1] * along, 4)
            return (v, u) if axis else (u, v)

        seed = next(s for s in board.segs if s.net == net and s.layer == layer)
        return [
            replace(seed, x1=a[0], y1=a[1], x2=b[0], y2=b[1])
            for p, q in zip(pts, pts[1:])
            for a, b in [(xy(p), xy(q))]
        ]

    for left, right in (names, names[::-1]):
        for p, ids in _sections(local, left, layer, [1, 0, -1, 0, 1, 0]):
            for q, jds in _sections(local, right, layer, [1, 0, 1]):
                if frozen.intersection(ids + jds):
                    continue
                if not pitch - 1e-6 <= q[1][0] - p[1][0] <= pitch * 1.1:
                    continue
                if not (start < p[1][0] < q[1][0] < end and p[1][1] < p[5][1] < q[2][1] < p[-1][1]):
                    continue
                for d in range(1, span + 1):
                    if p[1][0] - p[0][0] <= d or q[1][0] - q[0][0] <= d:
                        break
                    # The entry shortens by d on both axes. Restore this
                    # exact diagonal length beyond the moving section.
                    y = q[2][1] - d + pitch / 2
                    if min(p[-1][1] - y - d, y - p[5][1]) < pitch:
                        continue
                    a = [
                        p[0],
                        (p[1][0] - d, p[1][1] - d),
                        *((x - d, t) for x, t in p[2:6]),
                        (p[5][0] - d, y),
                        (p[5][0], y + d),
                        p[-1],
                    ]
                    c = [q[0], (q[1][0] - d, q[1][1] - d), (q[2][0] - d, q[2][1] - d), q[-1]]
                    yield set(ids + jds), move(left, a) + move(right, c), d


def tuned_options(board, pair, layer, axis, across, along, start, end, z, gap, span, locked):
    names = pair_nets(pair)
    if set(names).intersection(locked):
        return
    prev = quality(board, pair, z)
    for cut, add, d in _edits(board, pair, layer, axis, across, along, start, end, span):
        shapes = list(map(trace, add))
        if any(margin(v, shapes) < gap for v in board.vias if not is_gnd(v.net) and v.net not in names):
            continue
        seed = replace(
            board,
            segs=[s for j, s in enumerate(board.segs) if s.net in names and j not in cut] + add,
            vias=[v for v in board.vias if v.net in names],
        )
        try:
            result, resized = splice(board, seed, pair)
            current = quality(result, pair, z)
        except ValueError:
            continue
        if resized or set(reasons(prev, current, 0)) - {"no_gain"}:
            continue
        if any(
            abs(prev["path"][k]["mm"] - current["path"][k]["mm"]) > 1e-7
            or prev["path"][k]["transitions"] != current["path"][k]["transitions"]
            for k in ("p", "n")
        ):
            continue
        vector = [0, 0]
        vector[axis] = -across * d
        yield (
            result,
            dict(
                nets=list(names),
                pair=pair["name"],
                layer=layer,
                delta_mil=vector,
                before=prev,
                after=current,
                preserved_tuning=True,
            ),
        )
