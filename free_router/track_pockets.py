"""Off-grid via centres between the clearance envelopes of three octilinear tracks."""

from __future__ import annotations

import math
from itertools import product

from .coupled_maze import _round
from .model import Via
from .spacing import octagonal_track_gap, trace
from .via_relief import hole

ROOT2 = math.sqrt(2)
DIAG = 1 / ROOT2
NORMALS = ((1, 0), (DIAG, DIAG), (0, 1), (-DIAG, DIAG), (-1, 0), (-DIAG, -DIAG), (0, -1), (DIAG, -DIAG))


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1]


def _faces(tree, origin, reach):
    """Group nearby finite tracks by the normal of the edge facing the candidate."""
    faces = [{} for _ in NORMALS]
    via = hole(Via(tree.name, *origin, *tree.size))
    for s in tree.board.segs:
        if s.net == tree.name:
            continue
        dx, dy = s.x2 - s.x1, s.y2 - s.y1
        if not dx and not dy:
            continue
        if abs(dy) < 1e-6:
            axis = 2
        elif abs(dx) < 1e-6:
            axis = 0
        elif abs(abs(dx) - abs(dy)) < 1e-6:
            axis = 3 if dx * dy > 0 else 1
        else:
            continue
        wire = trace(s)
        gap = tree.index.required(via, wire, tree.gap)
        if octagonal_track_gap(via, wire) > reach + gap + via.radius:
            continue
        for k in (axis, axis + 4):
            normal = NORMALS[k]
            # Signed offset of the via-centre limit in local pad coordinates.
            depth = (
                max(_dot(pt, normal) for pt in wire.points)
                - _dot(origin, normal)
                + gap
                + via.radius
                + wire.radius
            )
            if -reach - via.radius <= depth <= reach:
                faces[k].setdefault(round(depth, 8), []).append((wire, gap))
    return [sorted(side.items(), key=lambda item: abs(item[0]))[:12] for side in faces]


def _centres(faces):
    # A bounded triangle on eight compass headings has angular gaps 135, 90,
    # 135 degrees. Intersect all three offset lines at a common extra clearance.
    for k, u in enumerate(NORMALS):
        v = NORMALS[(k + 2) % 8]
        for (a, left), (b, lower), (c, upper) in product(faces[k], faces[(k + 3) % 8], faces[(k + 5) % 8]):
            slack = -(a + (b + c) * DIAG) / (1 + ROOT2)
            if slack < 0:
                continue
            x, y = a + slack, (b - c) * DIAG
            yield (x * u[0] + y * v[0], x * u[1] + y * v[1]), slack, (left, lower, upper)


def sites(tree, origin):
    """Yield candidates only where all three finite track envelopes are active."""
    reach = 4 * tree.size[0]
    options = {}
    for delta, slack, sides in _centres(_faces(tree, origin, reach)):
        if math.hypot(*delta) > reach or slack > tree.size[0] / 2:
            continue
        pt = _round((origin[0] + delta[0], origin[1] + delta[1]))
        if pt in options or pt == origin:
            continue
        via = hole(Via(tree.name, *pt, *tree.size))
        hits = []
        for side in sides:
            for wire, gap in side:
                distance = octagonal_track_gap(via, wire)
                if abs(distance - gap - slack) < 1e-5:
                    hits.append(
                        dict(
                            net=wire.net,
                            layer=wire.layer,
                            points=wire.points,
                            width=2 * wire.radius,
                            required=gap,
                            slack=distance - gap,
                        )
                    )
                    break
            else:
                break
        if len(hits) == 3:
            options[pt] = hits
    return sorted(
        options.items(), key=lambda row: (-min(h["slack"] for h in row[1]), math.dist(row[0], origin), row[0])
    )[:48]
