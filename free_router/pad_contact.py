"""Optional frozen-DSN representation for editors rounding wire tips independently of pins."""
from __future__ import annotations

from collections import Counter, defaultdict
import math

from .copper import _point_in_polygon, _polygon_edges, _pt_seg_dist


def inradius(g, x, y):
    """Radius of a disk definitely contained in one exact copper shape."""
    if not g.copper_known:
        return 0.
    if g.kind in ("circle", "path"):
        return max(0., g.radius-_pt_seg_dist(x, y, *g.points[0], *g.points[-1])[0])
    if not _point_in_polygon(x, y, g.points):
        return 0.
    return min(_pt_seg_dist(x, y, *a, *b)[0] for a, b in _polygon_edges(g.points))


def register(wires, vias, pins, log, *, grid_mil=None):
    """Redirect only the in-pad end of an isolated straight wire.

    All old and new end copper must lie inside the same pad disk. A split on the
    outer segment is permitted only on its exact line after DSN serialization.
    Wire widths and every hole are preserved. Inputs are in DSN mil coordinates.
    """
    index = defaultdict(list)
    for pin in pins:
        index[pin["net"]].append(pin)
    ends = Counter((w["net"], w["layer"], p) for w in wires for p in w["pts"])
    holes = {(v["net"], v["x"], v["y"]) for v in vias}
    result = []
    for w in wires:
        line = w["pts"]
        if len(line) != 2:
            raise ValueError("Expected separate straight segments")
        both = []
        for side, start in enumerate(line):
            end = line[1-side]
            both.append([start])
            if ends[w["net"], w["layer"], start] != 1 or (w["net"], *start) in holes:
                continue
            hits = [p for p in index[w["net"]] if w["layer"] in p["radius"]
                    and math.dist(start, p["xy"]) <= .1]
            if len(hits) != 1 or hits[0]["xy"] == start:
                continue
            pin, = hits
            center = pin["xy"]
            # A rotated pin's analytical centre may sit just off its DSN
            # node. Redirecting a tip already on that exact node creates a
            # second rounding step in the writer and a spurious tiny bend.
            if grid_mil and 0 < grid_mil <= .01:
                node = tuple(math.floor(v / grid_mil + .5) * grid_mil for v in center)
                if math.dist(node, start) < 1e-8:
                    continue
            radius = pin["radius"][w["layer"]]
            room = radius-w["width"]/2-math.dist(start, center)-.02
            size = math.dist(start, end)
            if room < .25 or size <= .25:
                continue
            # Keep at least half the old straight segment to protect opposite endpoints.
            d = min(room, size/2)
            join = tuple(round(x+(u-x)*d/size, 4) for x, u in zip(start, end))
            if abs((end[1]-start[1])*(join[0]-start[0])-(end[0]-start[0])*(join[1]-start[1])) > 1e-8:
                continue
            both[side] = [center, join]
            log.append(dict(pin=pin["key"], net=w["net"], layer=w["layer"], center=center, tip=start,
                            join=join, radius_mil=radius, width_mil=w["width"]))
        points = both[0]+both[1][::-1]
        result.append(dict(w, pts=[p for i, p in enumerate(points) if i == 0 or points[i-1] != p]))
    return result


def contacts(parsed, board, layers):
    """Require both the raw DSN net assignment and the editor pad key."""
    nets = {name: net for net, names in parsed["nets"].items() for name in names}
    for p in parsed["pins"]:
        key = p["ref"]+"."+p["pin"]
        pad = board.pad(key)
        if not pad or not pad.net or nets.get(p["ref"]+"-"+p["pin"]) != pad.net:
            continue
        x, y = p["x"], p["y"]
        dx, dy = board.source["dsn_to_board_offset"]
        radius = {layer: max([0.] + [inradius(g, x+dx, y+dy) for g in pad.geometry_on(name)])
                  for name, layer in layers.items() if pad.on(name)}
        yield dict(key=key, net=pad.net, xy=(x, y), radius=radius)

def register_bodies(wires, vias, pins, log):
    """Diagnostic only. Expose pin/via/trace contacts using paths wholly inside existing copper.

    Use an inscribed pad disk or one trace capsule as a witness. Never join across a
    clearance, change the drill or bend an external segment. No production export.
    """
    result = list(wires)
    index = defaultdict(list)
    for w in wires:
        index[w["net"], w["layer"]].append(w)
    via_index = defaultdict(list)
    for v in vias:
        via_index[v["net"]].append((v["x"], v["y"]))

    def witness(net, layer, key, point, other, room, detail):
        distance = math.dist(point, other)
        width = min(5., math.floor((room-.02)*200)/100)
        if distance < .001 or width < 1:
            return
        result.append(dict(net=net, layer=layer, width=width, pts=[point, other]))
        log.append(dict(kind=key, net=net, layer=layer, start=point, end=other, carrier=detail,
                        width_mil=width, radial_margin_mil=room-width/2))

    def on_line(point, w):
        choices = []
        for a, b in zip(w["pts"], w["pts"][1:]):
            _, t = _pt_seg_dist(*point, *a, *b)
            p = tuple(round(x+t*(y-x), 4) for x, y in zip(a, b))
            if abs((b[1]-a[1])*(p[0]-a[0])-(b[0]-a[0])*(p[1]-a[1])) <= 1e-8:
                choices.append((math.dist(p, point), p))
        return min(choices, default=(math.inf, None))

    for pin in pins:
        net, center = pin["net"], pin["xy"]
        for layer, radius in pin["radius"].items():
            if radius <= .52:
                continue
            for via in via_index[net]:
                distance = math.dist(center, via)
                if distance <= .1:
                    witness(net, layer, "pin_via", center, via, radius-distance, pin["key"])
            distances = [on_line(center, w) for w in index[net, layer]]
            if distances:
                distance, point = min(distances)
                if distance < radius:
                    witness(net, layer, "pin_trace", center, point, radius-distance, pin["key"])

    for (net, layer), lines in index.items():
        for via in via_index[net]:
            if any(via in w["pts"] for w in lines):
                continue
            inside = [(w["width"]/2-d, p, w) for w in lines for d, p in [on_line(via, w)]
                      if 0 < d < w["width"]/2]
            if inside:
                room, p, w = max(inside, key=lambda v: v[0])
                witness(net, layer, "via_trace", via, p, room, w)
    return result
