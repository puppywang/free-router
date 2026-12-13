"""Local annulus coverage in a saved EasyEDA Pro solid inner-plane fill.

Accept only one clockwise shell with counterclockwise cutouts. Confirm the
coordinate scale and arc direction against the actual non-plane via centres.
This checks local fill, not electrical properties or global plane impedance.
"""

from __future__ import annotations

import json
import math
from itertools import pairwise

from .copper import _point_in_polygon, _pt_seg_dist
from .io_easyeda import EASYEDA_LAYER
from .native_patch import source_tracks

# POURED coordinates are in ten mil units. Limit arc chord error in mil.
_TOL = 0.005


def _contour(row, centers, arcs=None):
    pts = [(10 * row[0], 10 * row[1])]
    i = 2
    while i < len(row):
        op = row[i]
        i += 1
        if op == "L":
            while i < len(row) and not isinstance(row[i], str):
                pts.append((10 * row[i], 10 * row[i + 1]))
                i += 2
            continue
        if op != "ARC" or not 0 < abs(row[i]) <= 180:
            raise ValueError("Unsupported plane contour")
        angle = math.radians(row[i])
        end = (10 * row[i + 1], 10 * row[i + 2])
        i += 3
        x, y = pts[-1]
        u, v = end
        factor = 1 / math.tan(angle / 2)
        cx, cy = (x + u - (v - y) * factor) / 2, (y + v + (u - x) * factor) / 2
        centers.append((cx, cy))
        radius = math.hypot(x - cx, y - cy)
        if not 0.001 <= radius <= 1e6:
            raise ValueError("Invalid plane arc")
        if arcs is not None:
            arcs.append((cx, cy, radius))
        start = math.atan2(y - cy, x - cx)
        count = math.ceil(abs(angle) / math.sqrt(8 * _TOL / radius))
        for k in range(1, count):
            a = start + angle * k / count
            pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
        pts.append(end)
    if (
        len(pts) < 4
        or math.dist(pts[0], pts[-1]) > 0.0001
        or not all(math.isfinite(x) and math.isfinite(y) for x, y in pts)
    ):
        raise ValueError("Open or invalid plane contour")
    pts[-1] = pts[0]
    orientation = sum(x * v - y * u for (x, y), (u, v) in zip(pts, pts[1:]))
    xs, ys = zip(*pts)
    return (min(xs), min(ys), max(xs), max(ys)), pts, orientation


def _filled(source, net, layers):
    wanted = set(layers)
    pours, fills = {}, {}
    for line in source.splitlines():
        head, sep, body = line.partition("||")
        if not sep:
            continue
        record = json.loads(head)
        kind = record.get("type")
        if kind not in ("POUR", "POURED"):
            continue
        data = json.loads(body.removesuffix("|"))
        if kind == "POUR":
            name = EASYEDA_LAYER.get(data["layerId"])
            if data["netName"] == net and name in wanted:
                if (
                    name in pours
                    or data["pourType"]["pourType"] != "SOLID"
                    or data.get("keepIsland") is not False
                ):
                    raise ValueError("Ambiguous, non-solid or island-retaining plane")
                pours[name] = record["id"]
        else:
            tag, key = json.loads(record["id"])
            if tag != "POURED" or key in fills:
                raise ValueError("Ambiguous fill record")
            fills[key] = data["pourFill"]
    if set(pours) != wanted or not wanted:
        raise ValueError("Missing plane definition")
    for layer, key in pours.items():
        items = fills.get(key, [])
        if len(items) != 1 or items[0]["strokeWidth"] or not items[0]["fill"]:
            raise ValueError("Expected one closed, rebuilt solid plane on " + layer)
        yield layer, items[0]["path"]


def _coverage(contours, x, y, radius):
    """Conservative classification. No polygon boundary may cross the test disk."""
    inside = False
    for (a, b, c, d), points, area in contours:
        margin = radius + _TOL + 0.0001
        if x < a - margin or x > c + margin or y < b - margin or y > d + margin:
            continue
        if any(_pt_seg_dist(x, y, *p, *q)[0] <= margin for p, q in zip(points, points[1:])):
            return "boundary"
        if _point_in_polygon(x, y, points):
            if area > 0:
                return "clear"
            inside = True
    return "copper" if inside else "clear"


def antipad_clearance(source, net, layers, diameter):
    """Largest measured radial clearance for one via diameter on the requested planes."""
    sites = [
        (v[1], v[2])
        for _, v, _ in source_tracks(source)["VIA"]
        if v[0] != net and abs(v[3] - diameter) < 0.0001
    ]
    if not sites:
        raise ValueError("No matching via for plane clearance")
    maxima = {}
    for name, paths in _filled(source, net, layers):
        arcs = []
        for row in paths[1:]:
            _contour(row, [], arcs)
        values = []
        for site in sites:
            radii = [r for x, y, r in arcs if math.dist(site, (x, y)) < 0.02]
            if not radii or min(radii) <= diameter / 2:
                raise ValueError("Unregistered via cutout on " + name)
            values.append(max(radii) - diameter / 2)
        maxima[name] = max(values)
    return maxima


def plane_contacts(source, net, layers, required=()):
    """Verify full annuli for changed vias and absence of plane copper on unrelated vias."""
    vias = [v for _, v, _ in source_tracks(source)["VIA"]]
    targets = {tuple(round(v, 4) for v in p) for p in required}
    results = {}
    for name, paths in _filled(source, net, layers):
        centers = []
        contours = [_contour(k, centers) for k in paths]
        if not contours or contours[0][2] >= 0 or any(p[2] <= 0 for p in contours[1:]):
            raise ValueError("Unsupported plane shell or cutouts")
        full, other, partial = set(), 0, []
        for n, x, y, d, drill in vias:
            kind = _coverage(contours, x, y, d / 2)
            site = (round(x, 4), round(y, 4))
            if n != net:
                if kind != "clear" or not any(math.dist(c, (x, y)) < 0.02 for c in centers):
                    raise ValueError(f"Missing or ambiguous {name} antipad at {site}")
                other += 1
            elif kind == "copper":
                full.add(site)
            elif kind == "boundary" and _coverage(contours, x, y, drill / 2 + 0.1) == "copper":
                partial.append(site)
            else:
                raise ValueError(f"No verified {name} contact at {site}")
        if not other or not targets <= full:
            raise ValueError("No antipad registration or missing annulus coverage on " + name)
        results[name] = dict(
            full_annuli=len(full),
            partial_annuli=partial,
            other_net_antipads=other,
            verified_targets=sorted(targets),
            contours=len(contours),
        )
    return results


def annulus_margins(source, net, layers, requested):
    """Lower bounds on fill beyond a via's outer copper, from the saved plane contours.

    Bind indices from the routing result to the editor by geometry, even when the
    editor reorders vias. A partial annulus has a negative margin.
    """
    layers = tuple(layers)
    plane_contacts(source, net, layers)
    native = [row for _, row, _ in source_tracks(source)["VIA"] if row[0] == net]
    sites = {}
    for index, row in requested.items():
        if row[0] != net or len(row) != 5 or not all(math.isfinite(x) for x in row[1:]):
            raise ValueError("Invalid reference via")
        matches = [
            point for point in native
            if max(abs(a - b) for a, b in zip(point[1:], row[1:], strict=True)) <= .000050001
        ]
        if len(matches) != 1 or matches[0] in sites.values():
            raise ValueError("Missing or ambiguous reference via")
        sites[index] = matches[0]
    output = {}
    for layer, paths in _filled(source, net, layers):
        contours = [_contour(row, []) for row in paths]
        measurements = {}
        for index, (_, x, y, diameter, drill) in sites.items():
            if _coverage(contours, x, y, drill / 2) != "copper":
                raise ValueError("Unverified drill")
            best = math.inf
            closest = None
            for (a, b, c, d), pts, _ in contours:
                if x + best < a or x - best > c or y + best < b or y - best > d:
                    continue
                for p, q in pairwise(pts):
                    distance, t = _pt_seg_dist(x, y, *p, *q)
                    if distance < best:
                        best = distance
                        closest = [u + t * (v - u) for u, v in zip(p, q, strict=True)]
            measurements[index] = {
                "center": [x, y], "closest": closest, "margin_mil": best - diameter / 2 - _TOL - .0001
            }
        output[layer] = measurements
    return output


def trace_reference(source, net, layer, lines):
    """Minimum edge-to-void margin for the full width of each changed segment."""
    from .spacing import segment_distance

    if not lines:
        raise ValueError("No trace sections for plane check")
    ((_, paths),) = _filled(source, net, [layer])
    contours = [_contour(row, []) for row in paths]
    if not contours or contours[0][2] >= 0 or any(p[2] <= 0 for p in contours[1:]):
        raise ValueError("Unsupported plane shell or cutouts")
    proof = []
    for s in lines:
        a, b = (s.x1, s.y1), (s.x2, s.y2)
        if _coverage(contours, *a, s.w / 2) != "copper":
            raise ValueError("Trace endpoint not fully referenced")
        edge = math.inf
        for (x, y, u, v), points, _ in contours:
            if (
                max(a[0], b[0]) + edge < x
                or min(a[0], b[0]) - edge > u
                or max(a[1], b[1]) + edge < y
                or min(a[1], b[1]) - edge > v
            ):
                continue
            edge = min(edge, min(segment_distance(a, b, p, q) for p, q in zip(points, points[1:])))
        clearance = edge - s.w / 2 - _TOL - 0.0001
        if not math.isfinite(clearance) or clearance <= 0:
            raise ValueError(f"Trace crosses a void on {layer} under {s.net}")
        proof.append(
            dict(
                net=s.net,
                signal_layer=s.layer,
                plane=layer,
                plane_net=net,
                start=a,
                end=b,
                margin_mil=clearance,
            )
        )
    return proof


def _new_spans(before, segment):
    """Subtract preserved collinear copper, including existing plated terminal exits."""
    from dataclasses import replace

    a, b = (segment.x1, segment.y1), (segment.x2, segment.y2)
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= 1e-7:
        raise ValueError("Empty trace")
    spans = [(0.0, 1.0)]
    for wire in before.segs:
        if (wire.layer, wire.net, wire.w) != (segment.layer, segment.net, segment.w):
            continue
        vectors = [(wire.x1 - a[0], wire.y1 - a[1]), (wire.x2 - a[0], wire.y2 - a[1])]
        if any(abs(x * dy - y * dx) > 1e-7 * length for x, y in vectors):
            continue
        lo, hi = sorted((x * dx + y * dy) / length**2 for x, y in vectors)
        spans = [
            new
            for start, end in spans
            for new in ((start, min(end, lo)), (max(start, hi), end))
            if (new[1] - new[0]) * length > 1e-7
        ]
    return [
        replace(segment, x1=a[0] + u * dx, y1=a[1] + u * dy, x2=a[0] + v * dx, y2=a[1] + v * dy)
        for u, v in spans
    ]


def changed_references(source, before, after, si, actions):
    """Check changed pair traces against their actual nearest reference plane."""
    proof = []
    for row in actions:
        if not row.get("accepted") or not row.get("paired"):
            continue
        pair = row["paired"]
        changed = [
            s for s in after.segs if s.net in pair["nets"] and s.layer == pair["layer"] and s not in before.segs
        ]
        if pair.get("preserved_tuning"):
            changed = [piece for s in changed for piece in _new_spans(before, s)]
        if {s.net for s in changed} != set(pair["nets"]):
            raise ValueError("Missing simultaneous pair edits")
        refs = si["layers"][pair["layer"]]["refs"]
        if not refs:
            raise ValueError("Missing reference layer")
        for layer in refs:
            names = [n for n, layers in after.planes.items() if layer in layers]
            if len(names) != 1:
                raise ValueError("Ambiguous reference plane")
            proof.extend(trace_reference(source, names[0], layer, changed))
    return proof
