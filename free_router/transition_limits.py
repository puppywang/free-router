"""Conditional upper bounds on progress at a differential transition.

The relaxed problem retains the current bend directions, clearance support
planes and reference owners. Nonlinear readback and DRC can further reduce
the set of available moves. No bound applies to a different topology.
"""

from __future__ import annotations

import math

import numpy as np

from . import fit_stitch, layer_fit, linear_move, transition_balance
from .control_maze import protected
from .pair_path import transition_profile, validate_z
from .refine import pair_nets, quality
from .si import run_si
from .spacing import trace
from .via_relief import hole


def bound(cost, equal, limits, box, *, budget=1000):
    """Bracket the linear optimum by a primal point and a checked dual sum.

    Every component of x is in [-box, box]. A residual from recovering the
    equality multipliers contributes at most box * its L1 norm to the bound.
    """
    if not math.isfinite(box) or box <= 0:
        raise ValueError("Bad movement bound")
    size = len(cost)
    if len(limits) < 2 * size:
        raise ValueError("Missing displacement bounds")
    for j, unit in enumerate(np.eye(size)):
        for k, row in enumerate((unit, -unit)):
            vector, rhs = limits[2 * j + k]
            if not np.array_equal(vector, row) or rhs > box:
                raise ValueError("Unverified displacement bound")
    dual = {}
    solution = linear_move.maximize(cost, equal, limits, budget, allow_stationary=True, dual=dual)
    if solution is None:
        return
    point, steps = solution
    residual = cost.copy().astype(float)
    ceiling = 0.0
    for j, multiplier in dual.items():
        vector, rhs = limits[j]
        residual -= multiplier * vector
        ceiling += max(0.0, rhs) * multiplier
    if equal:
        columns = np.array(equal).T
        coefficients = np.linalg.lstsq(columns, residual, rcond=None)[0]
        residual -= columns @ coefficients
    allowance = float(np.abs(residual).sum()) * box
    upper = ceiling + allowance
    primal = float(cost @ point)
    if not all(math.isfinite(x) for x in (upper, primal, allowance)) or primal > upper + 1e-6:
        return
    return {
        "upper_mil": upper,
        "primal_mil": primal,
        "residual_mil": allowance,
        "steps": steps,
        "weights": dual,
    }


def _describe(source, ids):
    tag, *args = source
    if tag == "clearance":
        a, b = args
        return {
            "constraint": tag,
            "objects": [
                {
                    "net": o.net,
                    "layer": o.layer,
                    "kind": o.kind,
                    "index": ids.get(layer_fit._key(o)),
                    "owner": o.owner,
                }
                for o in (a, b)
            ],
        }
    return {"constraint": tag, "indices": args}


def explain(board, z, *, locked=(), reach=24, move_stitches=True, budget=1000):
    """Measure how far the worst transition can move in the current local model."""
    if not math.isfinite(reach) or not 0 < reach <= 64 or type(budget) is not int or budget < 0:
        raise ValueError("Invalid transition bounds")
    validate_z(board, z)
    fixed = protected(board) | set(locked)
    si = run_si(board)
    choices = transition_balance.available(board, fixed) if move_stitches else {}
    ids = {layer_fit._key(trace(s)): i for i, s in enumerate(board.segs)}
    ids.update({layer_fit._key(hole(v)): i for i, v in enumerate(board.vias)})
    nets = board.nets()
    result = {}
    for dp in board.diff_pairs:
        pair = pair_nets(dp)
        if fixed.intersection(pair) or any(len(nets.get(n, ())) != 2 for n in pair):
            continue
        old = quality(board, dp, z)
        geometry = layer_fit._geometry(board, dp, old, si, local=True)
        if not geometry:
            continue
        profile = transition_profile(board, old["path"], z)
        if profile["peak_mm"] < 0.005:
            continue
        available = fit_stitch.select(board, choices, si, geometry[1], set())
        sources = {}
        problem = transition_balance._prepare(
            board, dp, old, available, geometry, reach, masked_caps=True, sources=sources
        )
        if not problem:
            continue
        m, rows, _ = problem
        _, equal, limits, _, _, _ = m
        _, index, key = max(
            (v[k], i, k) for i, v in enumerate(profile["steps"]) for k in ("forward_mm", "reverse_mm")
        )
        step = profile["steps"][index]
        skew = step["p_mm"] - step["n_mm"]
        if key == "reverse_mm":
            skew -= old["path"]["p"]["mm"] - old["path"]["n"]["mm"]
        cost = -math.copysign(1.0, skew) * rows[index]
        answer = bound(cost, equal, limits, reach, budget=budget)
        if not answer:
            result[dp["name"]] = {"status": "indeterminate"}
            continue
        weights = answer.pop("weights")
        terms = []
        for i, w in sorted(weights.items(), key=lambda item: -item[1]):
            if w < 1e-7:
                continue
            label = ("travel" if i < 2 * len(cost) else "other_geometry",)
            term = _describe(sources.get(i, label), ids)
            term.update(row=i, multiplier=w, slack_mil=float(limits[i][1]))
            terms.append(term)
        gain = min(profile["peak_mm"], answer["upper_mil"] * 0.0254)
        result[dp["name"]] = {
            **answer,
            "peak_mm": profile["peak_mm"],
            "step": index + 1,
            "end": key,
            "max_gain_mm": gain,
            "minimum_peak_mm": profile["peak_mm"] - gain,
            "status": "below_threshold" if gain + 1e-7 < 0.005 else "needs_replay",
            "active": terms,
            "eligible_stitches": sorted(available),
        }
    return result


def run(args):
    import json
    from pathlib import Path

    from .io_easyeda import find_inputs
    from .pair_job import _encode, _read, _sha
    from .parallel_job import _load

    if not math.isfinite(args.reference_gap) or not 0 <= args.reference_gap <= 100:
        raise ValueError("Invalid reference gap")
    files = find_inputs(args.work)
    inputs = {str(Path(p).resolve()): _sha(p) for p in (*files.values(), args.layer_z) if p}
    b = _load(args.work, args.reference_gap)
    if not set(args.lock_net) <= set(b.nets()):
        raise ValueError("Unknown locked net")
    cases = explain(
        b,
        _read(args.layer_z),
        locked=args.lock_net,
        reach=args.reach,
        move_stitches=not args.fixed_ground,
        budget=args.budget,
    )
    if any(_sha(p) != h for p, h in inputs.items()):
        raise ValueError("Input changed during analysis")
    out = Path(args.out)
    report = {
        "schema": "transition-limits/v1",
        "inputs": inputs,
        "pairs": cases,
        "scope": "Local linear model only, with fixed headings, support planes and reference assignments",
        "reach_mil": args.reach,
        "locked": args.lock_net,
        "budget": args.budget,
        "fixed_ground": args.fixed_ground,
        "reference_gap": args.reference_gap,
        "threshold_mm": 0.005,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as f:
        f.write(_encode(report))
    print(json.dumps({k: v["status"] for k, v in cases.items()}))
    return 0
