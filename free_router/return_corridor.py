"""Recover space for a shared return via by searching both legs of a blocking pair."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass, replace
from itertools import islice, pairwise, product

from . import branch_route, ground_review, plane_access
from .branch_pair import branch_reasons
from .bundle_job import tracks
from .control_maze import protected
from .layout_relief import source_text
from .model import is_gnd
from .pair_path import channels
from .phase import _ends, _links, _next, _self_clear
from .refine import pair_nets, quality, reasons
from .return_balance import _movable, _rings, _xy
from .return_refit import no_regression
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap, run_si
from .spacing import SpacingIndex, octagonal_track_gap, trace
from .via_relief import hole, inside


@dataclass(frozen=True)
class Span:
    """Polyline in traversal order with equal and opposite diagonal end turns."""

    layer: str
    ids: tuple
    points: tuple
    axis: tuple
    normal: tuple
    shape: tuple
    reach: float

    def moved(self, board, distance):
        if not 0 < distance <= self.reach:
            raise ValueError("Outside the paired turn")
        pts = [self.points[0]]
        for j, (x, y) in enumerate(self.points[1:-1], 1):
            shift = (j == len(self.ids) - 1) - (j == 1)
            pts.append(
                tuple(
                    round(v + distance * (a * shift + n), 6)
                    for v, a, n in zip((x, y), self.axis, self.normal, strict=True)
                )
            )
        pts.append(self.points[-1])
        for k, (p, q) in enumerate(pairwise(pts)):
            i = self.ids[k]
            old = board.segs[i]
            if self.points[k] != (old.x1, old.y1):
                p, q = q, p
            yield i, replace(old, x1=p[0], y1=p[1], x2=q[0], y2=q[1])


def _span(board, indices, points):
    edges = [(u - x, v - y) for (x, y), (u, v) in pairwise(points)]
    dx, dy = edges[1]
    if bool(dx) == bool(dy):
        return
    axis = (int(math.copysign(1, dx)) if dx else 0, int(math.copysign(1, dy)) if dy else 0)
    normal = (
        int(math.copysign(1, edges[-1][0])) if not dx else 0,
        int(math.copysign(1, edges[-1][1])) if not dy else 0,
    )
    directions = []
    lengths = []
    for i, (x, y) in enumerate(edges):
        f = x * axis[0] + y * axis[1]
        s = x * normal[0] + y * normal[1]
        if f <= 0 or (i % 2 and s != 0) or (not i % 2 and abs(abs(s) - f) > 1e-6):
            return
        directions.append((s > 0) - (s < 0))
        lengths.append(f)
    if directions[0] != -1 or directions[-1] != 1:
        return
    first = board.segs[indices[0]]
    reach = min(lengths[0], lengths[-1]) - first.w
    if reach > 0:
        return Span(first.layer, tuple(indices), tuple(points), axis, normal, tuple(directions), reach)


def _spans(board, net, links, lands):
    """Stop at a branch, layer change, width change or plated landing."""
    for i, s in enumerate(board.segs):
        if s.net != net or s.arc >= 0 or abs(abs(s.x1 - s.x2) - abs(s.y1 - s.y2)) > 1e-6:
            continue
        for a, b in (_ends(s), _ends(s)[::-1]):
            points = [a, b]
            ids = [i]
            while len(ids) < 7 and (net, points[-1]) not in lands:
                edge = _next(links, s, ids[-1], points[-1])
                if not edge:
                    break
                j, end = edge
                if j in ids or end in points or board.segs[j].w != s.w or board.segs[j].arc >= 0:
                    break
                points.append(end)
                ids.append(j)
                if len(ids) in (3, 5, 7):
                    span = _span(board, ids, points)
                    if span:
                        yield span


def _matches(board, dp):
    links = _links(board)
    lands = {(v.net, _xy(v)) for v in board.vias}
    lands.update((p.net, (p.x, p.y)) for p in board.pads)
    pitch = dp["width_mil"] + max(dp["gap_mil"], *(board.rules.clearance_of(n) for n in pair_nets(dp)))
    groups = [list(_spans(board, n, links, lands)) for n in pair_nets(dp)]
    for a, b in product(*groups):
        if (a.layer, a.axis, a.normal, a.shape) != (b.layer, b.axis, b.normal, b.shape):
            continue
        if a.axis[0] + a.axis[1] < 0:
            continue
        if any(math.dist(p, q) > 3 * pitch for p, q in zip(a.points, b.points, strict=True)):
            continue
        # The matched straight sections must stay on the same sides.
        offsets = [
            sum((x - y) * n for x, y, n in zip(p, q, a.normal, strict=True))
            for p, q in zip(a.points[1:-1], b.points[1:-1], strict=True)
        ]
        if min(offsets) * max(offsets) <= 0 or max(map(abs, offsets)) > 2 * pitch:
            continue
        yield a, b


def _needs(board, si, rows, eligible):
    """Consider only paired via transitions that share a removable job-created stitch."""
    lookup = {(p["net"], tuple(p["at"])): p for p in si["return_paths"] if p["need"] == "via"}
    ranked = []
    for ground in sorted(eligible):
        movable = {k: (i, j) for k, i, j in _movable(board, rows, ground)}
        if not movable:
            continue
        fixed = [((p.x, p.y), -1) for p in board.nets()[ground] if p.through]
        fixed.extend((_xy(v), k) for k, v in enumerate(board.vias) if v.net == ground)
        nearest = {}
        owners = Counter()
        for key, path in lookup.items():
            if path["plane_nets"] != [ground]:
                continue
            d, k = min((math.dist(key[1], xy), k) for xy, k in fixed)
            nearest[key] = (d, k)
            owners[k] += 1
        for row in rows:
            after = row["after"]
            if "path" in after:
                paths = after["path"]
            elif "paths" in after:
                paths = {leg: after["paths"][leg]["surface"] for leg in ("p", "n")}
            else:
                continue
            steps = [
                [(n, tuple(t["xy"])) for t in paths[leg]["transitions"] if t["kind"] == "via"]
                for leg, n in zip(("p", "n"), row["nets"], strict=True)
            ]
            if len(steps[0]) != len(steps[1]):
                continue
            for left, right in zip(*steps, strict=True):
                if left not in nearest or right not in nearest:
                    continue
                a, k = nearest[left]
                b, h = nearest[right]
                if k != h or k not in movable or owners[k] != 2:
                    continue
                ranked.append((max(a, b), row["name"], k, movable[k], [lookup[left], lookup[right]], (a, b)))
    return sorted(ranked, key=lambda t: (-t[0], t[1], t[2]))


def _sites(board, need, distances, via, gap):
    # A point on the perpendicular bisector is at equal distance from the
    # signal vias. Also sample arcs near either via for asymmetric escapes.
    a, b = [complex(*p["at"]) for p in need]
    if abs(a - b) > 1e-6:
        direction = 1j * (b - a) / abs(a - b)
        for k in range(1, min(400, math.ceil(max(distances) * 2)) + 1):
            for side in (1, -1):
                site = (a + b) / 2 + direction * k * side / 2
                yield site.real, site.imag
    yield from _rings(board, need, (via.d, via.drill), gap)


def _blocked(board, si, need, distances, via, eligible, limit):
    rest = replace(board, vias=[v for v in board.vias if v is not via])
    index = SpacingIndex(rest, octagonal_vias=True, via_track_margin=0.25)
    ground = via.net
    gap = max(board.rules.clearance_of(ground), index.gaps.get(("Via", "Via"), 0))
    layers = board.planes[ground]
    pm = PlaneMap(rest, si["config"])
    fills = _fills(source_text(board), ground, tuple(board.source["dsn_to_board_offset"]))
    if not fills or ground not in pm.idx:
        return
    offers = []
    for pt in sorted({(round(x, 4), round(y, 4)) for x, y in _sites(board, need, distances, via, gap)}):
        ds = [math.dist(pt, p["at"]) for p in need]
        if max(ds) > max(distances) - 0.1 or any(d > t + 1e-7 for d, t in zip(ds, distances, strict=True)):
            continue
        offers.append((max(ds), sum(ds), pt, ds))
    for _, _, pt, ds in sorted(offers)[:limit]:
        obj = replace(hole(via), points=(pt,))
        if not inside(rest, obj):
            continue
        obstacles = list(index.blockers(obj, gap))
        if not obstacles or any(o.kind != "Track" or o.net not in eligible for o in obstacles):
            continue
        blockers = {eligible[o.net] for o in obstacles}
        if len(blockers) != 1:
            continue
        if any(o.net == ground for o in index.blockers(replace(obj, net=""), gap)):
            continue
        if not _annulus(fills, layers, pt, obj.radius) or not _covered(pm, ground, layers, pt, obj.radius):
            continue
        yield blockers.pop(), pt, ds, {(o.net, o.layer, o.points) for o in obstacles}


def _routes(board, dp, via, sites, limit, log):
    """Simultaneously reserve the return annulus and compact the two adjacent paths."""
    nets = set(pair_nets(dp))
    gap = max(dp["gap_mil"], *(board.rules.clearance_of(n) for n in nets))
    via_gap = max(
        gap,
        board.rules.clearance_of(via.net),
        board.source.get("editor_gaps", {}).get(("Via", "Track"), 0) + 0.25,
    )
    proposals = []
    for a, b in _matches(board, dp):
        ids = set(a.ids + b.ids)
        original = {(s.net, s.layer, _ends(s)) for i in ids for s in [board.segs[i]]}
        candidates = [r for r in sites if r[2] <= original]
        if not candidates:
            continue
        fixed = replace(
            board,
            segs=[s for i, s in enumerate(board.segs) if i not in ids],
            vias=[v for v in board.vias if v is not via],
        )
        index = SpacingIndex(fixed, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
        cap = min(a.reach, b.reach, 4 * (dp["width_mil"] + gap))
        for k in range(math.floor(2 * cap), 0, -1):
            if log["shifts"] >= limit:
                break
            log["shifts"] += 1
            shift = k / 2
            edits = dict((*a.moved(board, shift), *b.moved(board, shift)))
            shapes = [trace(s) for s in edits.values()]
            if any(not inside(board, s) or index.blocker(s, gap) for s in shapes):
                continue
            if any(octagonal_track_gap(x, y) < gap - 1e-7 for x in shapes for y in shapes if x.net != y.net):
                continue
            for pt, ds, hits in candidates:
                if log["combinations"] >= limit:
                    break
                log["combinations"] += 1
                land = replace(hole(via), points=(pt,))
                if any(octagonal_track_gap(land, s) < via_gap - 1e-7 for s in shapes):
                    continue
                proposals.append(((max(ds), sum(ds), -shift), pt, ds, edits, shift))
                break
            if log["combinations"] >= limit:
                break
        if max(log["shifts"], log["combinations"]) >= limit:
            break
    for _, pt, ds, edits, shift in sorted(proposals, key=lambda t: t[0]):
        yield (
            replace(
                board,
                segs=[edits.get(i, s) for i, s in enumerate(board.segs)],
                vias=[replace(v, x=pt[0], y=pt[1]) if v is via else v for v in board.vias],
            ),
            edits,
            ds,
            shift,
        )


def _quality(board, dp, z):
    if len(board.nets()[dp["p"]]) == 3:
        return branch_route.validate(board, dp, z)
    return quality(board, dp, z)


def _savings(old, new):
    if "path" in old:
        if set(reasons(old, new, 0)) - {"no_gain"} or new["path"]["skew_mm"] > old["path"]["skew_mm"] + 1e-7:
            raise ValueError("pair quality regression")
        paths = [(old["path"][leg], new["path"][leg]) for leg in ("p", "n")]
    else:
        if branch_reasons(old, new, 0) or new["planar_total_skew_mm"] > old["planar_total_skew_mm"] + 1e-7:
            raise ValueError("branch quality regression")
        if any(new["skew_mm"][k] > v + 1e-7 for k, v in old["skew_mm"].items()):
            raise ValueError("endpoint skew regression")
        for leg in ("p", "n"):
            if abs(new["paths"][leg]["tie"]["mm"] - old["paths"][leg]["tie"]["mm"]) > 1e-7:
                raise ValueError("changed connector tie")
        paths = [
            (old["paths"][leg][k], new["paths"][leg][k]) for k in ("surface", "plated") for leg in ("p", "n")
        ]
    savings = [a["mm"] - b["mm"] for a, b in paths]
    if min(savings) <= 1e-6 or max(savings) - min(savings) > 1e-6:
        raise ValueError("unequal savings")
    if any(a["transitions"] != b["transitions"] for a, b in paths):
        raise ValueError("signal transitions changed")
    return min(savings)


def _validate(board, candidate, dp, z, series, si, ids, old):
    from .route_pairs import _check_copper, _check_si, _open

    names = set(pair_nets(dp))
    subset = [i for i, s in enumerate(board.segs) if s.net in names]
    before = replace(
        board, segs=[board.segs[i] for i in subset], vias=[v for v in board.vias if v.net in names]
    )
    after = replace(before, segs=[candidate.segs[i] for i in subset])
    if not _self_clear(before, after, [j for j, i in enumerate(subset) if i in ids]):
        raise ValueError("unexpected own-net contact")
    new = _quality(candidate, dp, z)
    saving = _savings(old, new)
    _check_copper(candidate, names, branched="paths" in old)
    if _open(candidate)[0]:
        raise ValueError("lost connectivity")
    chain = channels(candidate, series, z)
    previous = {c["name"]: c for c in channels(board, series, z)}
    if any(not c["accepted"] or c["skew_mm"] > previous[c["name"]]["skew_mm"] + 1e-7 for c in chain):
        raise ValueError("series channel quality")
    final = run_si(candidate)
    _check_si(si, final, names)
    if not no_regression(si, final):
        raise ValueError("return regression")
    return new, saving, final, chain


def optimize(board, report, z, series, locked, budget):
    """Evaluate return sites together with alternate routes for a single obstructing pair."""
    if report.get("return_corridor") or budget < 3:
        return
    if not report.get("ground_targets") or not board.source.get("dsn") or not board.source.get("hole_gap_mil"):
        return
    forbidden = set(locked) | protected(board)
    grounds = {n for n in report["ground_targets"] if is_gnd(n) and n not in forbidden}
    if not grounds:
        return
    rows = [dict(r, moves=list(r["moves"])) for r in report["pairs"]]
    by_name = {r["name"]: r for r in rows}
    participating = {
        d["name"]: d
        for d in board.diff_pairs
        if d["name"] in by_name and d["name"] in report["targets"] and not forbidden.intersection(pair_nets(d))
    }
    si = run_si(board)
    if any(r["missing"] for r in si["return_paths"]):
        return
    stats = Counter()
    rejects = Counter()
    limit = min(4000, budget // 3)
    sites_left = limit
    for _, target, k, (i, j), need, old_dist in _needs(board, si, rows, grounds):
        if target not in participating or rows[i]["name"] not in participating:
            continue
        eligible = {n: name for name, d in participating.items() if name != target for n in pair_nets(d)}
        via = board.vias[k]
        groups = {}
        allowance = min(600, sites_left)
        sites_left -= allowance
        for key, pt, ds, hits in _blocked(board, si, need, old_dist, via, eligible, allowance):
            groups.setdefault(key, []).append((pt, ds, hits))
        for name, sites in groups.items():
            dp = participating[name]
            old = _quality(board, dp, z)
            options = _routes(board, dp, via, sites, limit, stats)
            for candidate, edits, new_dist, shift in islice(options, 3):
                try:
                    new, saving, final, chain = _validate(board, candidate, dp, z, series, si, edits, old)
                    drills = branch_route.safe_drills(candidate, candidate.vias)
                    ground_review.review(candidate, {via.net})
                    if not all(plane_access.assess(candidate, via.net, c)["model_connected"] for c in (1, 2)):
                        raise ValueError("disconnected plane")
                except ValueError as exc:
                    rejects[str(exc)] += 1
                    continue
                raw = tracks(board)
                digest = hashlib.sha256(
                    json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
                ).hexdigest()
                after = tracks(candidate)
                move = rows[i]["moves"][j]
                rows[i]["moves"][j] = dict(move, after=list(_xy(candidate.vias[k])))
                by_name[name]["after"] = new
                event = dict(
                    target=target,
                    blocker=name,
                    via_index=k,
                    source_pair=rows[i]["name"],
                    move_index=j,
                    before=raw["vias"][k],
                    after=after["vias"][k],
                    before_sha256=digest,
                    edits=[
                        dict(index=t, before=raw["lines"][t], after=after["lines"][t]) for t in sorted(edits)
                    ],
                    shift_mil=shift,
                    saved_per_leg_mm=saving,
                    old_mil=old_dist,
                    new_mil=new_dist,
                    transitions=[(r["net"], r["at"]) for r in need],
                    checks=dict(stats),
                    rejected=rejects,
                )
                return candidate, dict(
                    report,
                    return_corridor=event,
                    pairs=rows,
                    drill_check=drills,
                    channels=chain,
                    return_paths=final["return_paths"],
                    metrics=final["metrics"],
                    issues=final["issues"],
                )
        if not sites_left or max(stats["shifts"], stats["combinations"]) >= limit:
            break
