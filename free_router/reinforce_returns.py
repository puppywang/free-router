"""Add one isolated ground via only if it covers every over-target return."""

from __future__ import annotations

import math
from dataclasses import asdict, replace

from . import branch_route, ground_review, plane_access, plane_feedback
from .control_maze import protected
from .link_job import require
from .return_refit import no_regression
from .route_returns import stitch
from .si import run_si


def _check(si):
    rows = si["return_paths"]
    require(
        rows and not any(p["missing"] or p["nearest_mil"] is None for p in rows),
        "Need a routed board with covered return paths",
    )
    return max(p["nearest_mil"] for p in rows)


def optimize(board, *, target, locked=()):
    """Use the router's annulus search, then try each site alone against the whole board."""
    cfg = board.source.get("plane_feedback")
    require(cfg and cfg.get("full_width"), "Need calibrated full-width clearance")
    require(math.isfinite(target) and 0 < target <= 100, "Invalid return target")
    ground = cfg["net"]
    require(ground not in set(locked) | protected(board), "Locked ground net")
    si = run_si(board)
    worst = _check(si)
    stats = {"target_mil": target, "before_mil": worst, "tested": 0}
    plan = {"groups": [], "stats": stats}
    if worst <= target:
        return board, plan
    paths = [
        dict(p, missing=True, limit_mil=target)
        for p in si["return_paths"]
        if p["nearest_mil"] > target
    ]
    names = {p["net"] for p in paths}
    require(all(set(p["plane_nets"]) == {ground} for p in paths), "Mixed return planes")
    try:
        trial, _, _ = stitch(
            board,
            dict(si, return_paths=paths),
            names,
            locked,
            tuple(cfg["via_size_mil"]),
        )
    except ValueError as exc:
        plan["rejected"] = str(exc)
        return board, plan
    best = None
    for via in trial.vias[len(board.vias) :]:
        stats["tested"] += 1
        one = replace(board, vias=[*board.vias, via])
        candidate = run_si(one)
        if not no_regression(si, candidate) or _check(candidate) > target:
            continue
        if candidate["issues"] or not plane_feedback.review(one, cfg)["passed"]:
            continue
        score = sorted(
            (p["nearest_mil"] for p in candidate["return_paths"]), reverse=True
        )
        if best is None or score < best[0]:
            best = score, via, one
    if best is None:
        return board, plan
    score, via, result = best
    plan["groups"].append({"via": asdict(via), "after_mil": score[0]})
    return result, plan


def review(before, after, plan, z, series):
    from .parallel_job import _paths

    cfg = before.source["plane_feedback"]
    ground = cfg["net"]
    require(
        before.segs == after.segs
        and len(after.vias) == len(before.vias) + 1
        and before.vias == after.vias[:-1]
        and after.vias[-1].net == ground
        and asdict(after.vias[-1]) == plan["groups"][0]["via"],
        "Expected only one appended ground stitch",
    )
    proof = plane_feedback.review(after, cfg)
    require(proof["passed"], "Calibrated clearance regression")
    branch_route.safe_drills(after, after.vias)
    ground_review.review(after, {ground})
    for cell in (2, 1):
        require(
            plane_access.assess(after, ground, cell)["model_connected"], "Open plane"
        )
    old, new = run_si(before), run_si(after)
    require(
        not new["issues"]
        and no_regression(old, new)
        and _check(new) <= plan["stats"]["target_mil"] < _check(old),
        "Unverified return improvement",
    )
    return {
        "gain_mm": 0.0,
        "return_gain_mil": _check(old) - _check(new),
        "returns": new["return_paths"],
        "geometry": proof,
        **_paths(before, after, z, series),
    }
