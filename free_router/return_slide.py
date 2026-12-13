"""Slide a differential transition on both straight arms without changing either path length."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import replace

from . import branch_route, ground_review, via_relief
from .branch_pair import branch_reasons
from .bundle_job import tracks
from .control_maze import protected
from .model import is_gnd
from .pair_path import channels
from .refine import pair_nets, reasons
from .return_corridor import _quality
from .si import run_si
from .spacing import SpacingIndex, trace
from .via_relief import hole, inside


def _options(board, i, limit):
    """Only exact, opposite, straight arms. Preserve serialized segment orientation."""
    via = board.vias[i]
    arms = via_relief.tail(board, via)
    if len(arms) != 2 or any(s.arc >= 0 for _, s in arms):
        return {}
    candidates = {}
    for distance, v, edits in via_relief.slide_options(board, i, limit):
        if not distance:
            continue
        if abs(sum(e.length - board.segs[k].length for k, e in edits.items())) > 1e-7:
            continue
        oriented = {}
        for k, e in edits.items():
            s = board.segs[k]
            if abs((s.x1 - s.x2) * (v.y - via.y) - (s.y1 - s.y2) * (v.x - via.x)) > 1e-6:
                break
            if (s.x2, s.y2) == (via.x, via.y):
                e = replace(e, x1=e.x2, y1=e.y2, x2=e.x1, y2=e.y1)
            oriented[k] = e
        if len(oriented) == 2:
            candidates[round(v.x - via.x, 6), round(v.y - via.y, 6)] = (v, oriented)
    return candidates


def _pairs(board, rows, targets, si, locked):
    indices = {(v.net, (v.x, v.y)): i for i, v in enumerate(board.vias)}
    refs = {
        (r["net"], tuple(r["at"])): r for r in si["return_paths"] if r["need"] == "via" and not r["missing"]
    }
    planes = {}
    ranked = []
    for dp in board.diff_pairs:
        name = dp["name"]
        if name not in targets or name not in rows or set(pair_nets(dp)) & locked:
            continue
        q = rows[name]["after"]
        if "path" in q:
            paths = q["path"]
        elif "paths" in q:
            paths = {l: q["paths"][l]["surface"] for l in ("p", "n")}
        else:
            continue
        steps = [
            [(dp[l], tuple(t["xy"])) for t in paths[l]["transitions"] if t["kind"] == "via"] for l in ("p", "n")
        ]
        if len(steps[0]) != len(steps[1]):
            continue
        for keys in zip(*steps, strict=True):
            if not all(k in refs and k in indices for k in keys):
                continue
            a, b = [refs[k] for k in keys]
            if a["layers"] != b["layers"] or a["plane_nets"] != b["plane_nets"] or len(a["plane_nets"]) != 1:
                continue
            g = a["plane_nets"][0]
            if not is_gnd(g) or g in locked:
                continue
            if g not in planes:
                planes[g] = [(v.x, v.y) for v in board.vias if v.net == g] + [
                    (p.x, p.y) for p in board.nets()[g] if p.through
                ]
            if not planes[g]:
                continue
            old = [min(math.dist(k[1], site) for site in planes[g]) for k in keys]
            ranked.append((dp, tuple(indices[k] for k in keys), g, planes[g], old))
    return sorted(ranked, key=lambda r: (-max(r[-1]), r[0]["name"], r[1]))


def _rank(board, ids, sites, old):
    left, right = [_options(board, i, 24) for i in ids]
    choices = []
    for delta in left.keys() & right.keys():
        legs = (left[delta], right[delta])
        new = [min(math.dist((v.x, v.y), p) for p in sites) for v, _ in legs]
        if any(a > b + 1e-7 for a, b in zip(new, old, strict=True)) or max(new) > max(old) - 0.1:
            continue
        choices.append(((max(new), sum(new), math.hypot(*delta), delta), legs, new))
    return sorted(choices, key=lambda t: t[0])


def _same_length(old, new):
    if "paths" in old:
        if branch_reasons(old, new, 0):
            return False
        paths = [
            (old["paths"][l][end], new["paths"][l][end])
            for l in ("p", "n")
            for end in ("surface", "plated", "tie")
        ]
    else:
        if set(reasons(old, new, 0)) - {"no_gain"}:
            return False
        paths = [(old["path"][l], new["path"][l]) for l in ("p", "n")]
    return all(
        abs(a["mm"] - b["mm"]) < 1e-7
        and [(t["kind"], t["layers"], t["mm"]) for t in a["transitions"]]
        == [(t["kind"], t["layers"], t["mm"]) for t in b["transitions"]]
        for a, b in paths
    )


def _valid_returns(first, last, moved):
    idx = {(r["net"], tuple(r["at"])): r for r in last["return_paths"]}
    if not len(first["return_paths"]) == len(last["return_paths"]) == len(idx):
        return False
    for r in first["return_paths"]:
        key = (r["net"], tuple(r["at"]))
        other = idx.pop(moved.get(key, key), None)
        if (
            not other
            or other["missing"]
            or any(other[k] != r[k] for k in ("refs", "layers", "need", "plane_nets"))
        ):
            return False
        if r["nearest_mil"] is not None and (
            other["nearest_mil"] is None or other["nearest_mil"] > r["nearest_mil"]
        ):
            return False
    return not idx


def optimize(board, report, z, series, locked, budget):
    """Only the empty-board caller owns these signal vias. Never alter drills or any ground copper."""
    from .route_pairs import _check_copper, _check_si, _open

    if (
        budget < 4
        or report.get("pair_via_slides")
        or not report.get("ground_targets")
        or not board.source.get("hole_gap_mil")
    ):
        return
    rows = {r["name"]: dict(r) for r in report["pairs"]}
    fixed = protected(board) | set(locked)
    current = board
    si = run_si(board)
    used = set()
    moved = {}
    groups = []
    checks = 0
    raw = tracks(board)
    limit = min(128, budget // 4)
    for dp, ids, g, sites, old in _pairs(board, rows, report["targets"], si, fixed):
        if checks >= limit:
            break
        if g not in report["ground_targets"]:
            continue
        name = dp["name"]
        nets = set(pair_nets(dp))
        for rank, legs, distances in _rank(current, ids, sites, old):
            if checks >= limit:
                break
            checks += 1
            edits = {j: e for _, changes in legs for j, e in changes.items()}
            if len(edits) != 4 or used.intersection(edits):
                continue
            vias = list(current.vias)
            mapping = dict(moved)
            for i, (v, _) in zip(ids, legs, strict=True):
                mapping[v.net, (vias[i].x, vias[i].y)] = (v.net, (v.x, v.y))
                vias[i] = v
            candidate = replace(current, segs=[edits.get(i, s) for i, s in enumerate(current.segs)], vias=vias)
            idx = SpacingIndex(candidate, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25)
            shapes = [hole(vias[i]) for i in ids] + [trace(s) for s in edits.values()]
            if any(not inside(candidate, obj) or idx.blocker(obj) for obj in shapes):
                continue
            try:
                q = _quality(candidate, dp, z)
                if not _same_length(rows[name]["after"], q):
                    continue
                _check_copper(candidate, nets, branched="paths" in q)
                branch_route.safe_drills(candidate, [vias[i] for i in ids])
                last = run_si(candidate)
                _check_si(si, last, nets)
                if not _valid_returns(si, last, mapping):
                    continue
            except ValueError:
                continue
            groups.append(
                dict(
                    pair=name,
                    ground=g,
                    delta_mil=list(rank[-1]),
                    via_indices=list(ids),
                    line_indices=sorted(edits),
                    old_mil=old,
                    new_mil=distances,
                )
            )
            current = candidate
            moved = mapping
            rows[name]["after"] = q
            used.update(edits)
            break
    if not groups:
        return
    if _open(current)[0]:
        raise ValueError("Open after sliding paired vias")
    drills = branch_route.safe_drills(current, current.vias)
    ground_review.review(current, set(report["ground_targets"]))
    chain = channels(current, series, z)
    prior = {r["name"]: r for r in channels(board, series, z)}
    if any(not r["accepted"] or abs(r["skew_mm"] - prior[r["name"]]["skew_mm"]) > 1e-7 for r in chain):
        raise ValueError("Changed series skew")
    final = run_si(current)
    after = tracks(current)

    def edits_for(key, ids):
        return [dict(index=i, before=raw[key][i], after=after[key][i]) for i in sorted(ids)]

    event = dict(
        groups=groups,
        checks=checks,
        lines=edits_for("lines", used),
        vias=edits_for("vias", {i for u in groups for i in u["via_indices"]}),
        before_sha256=hashlib.sha256(
            json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
        ).hexdigest(),
    )
    return current, dict(
        report,
        pair_via_slides=event,
        pairs=list(rows.values()),
        drill_check=drills,
        channels=chain,
        return_paths=final["return_paths"],
        metrics=final["metrics"],
        issues=final["issues"],
    )
