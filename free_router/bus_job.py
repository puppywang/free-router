"""Compare two rip-up policies against the same verified high-speed board and signal gates."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from itertools import islice
from pathlib import Path

from . import (
    clock_access,
    clock_escape,
    crystal_route,
    mirrored_link,
    reseed,
    si,
    tap_bank,
    transit,
)
from . import link_job as j
from .io_easyeda import load_workdir
from .link_job import digest, read, require, save
from .route_evidence import attach_route_evidence


def outputs(directory):
    return {
        p.relative_to(directory).as_posix(): digest(p)
        for p in directory.rglob("*")
        if p.is_file() and p.suffix != ".log"
    }


def metrics(board, status):
    return dict(
        issues=len(status["issues"]),
        severity=round(sum(r["severity"] for r in status["issues"]), 6),
        missing_returns=sum(r["missing"] for r in status["return_paths"]),
        unpaired=status["metrics"]["si_diff_unpaired_vias"],
        layer_mismatch_mm=status["metrics"]["si_diff_layer_mm"],
        mid_mm=status["metrics"]["si_diff_uncoupled_mid_mm"],
        vias=len(board.vias),
        wire_mm=round(sum(s.length for s in board.segs) * 0.0254, 6),
    )


def quality(before, after):
    def findings(rows):
        return {(r["kind"], tuple(sorted(r["nets"]))) for r in rows["issues"]}

    a, b = before["metrics"], after["metrics"]
    require(findings(after) <= findings(before), "New signal integrity finding")
    for field in ("issues", "missing_returns", "severity", "unpaired", "layer_mismatch_mm", "mid_mm"):
        require(b[field] <= a[field], "Signal integrity regression: " + field)
    require(b["issues"] < a["issues"], "No signal integrity improvement")
    old, new = before.get("pairs", {}), after.get("pairs", {})
    require(old.keys() == new.keys(), "Changed differential pair coverage")
    for n in sorted(old):
        for k in old[n]:
            require(new[n][k] <= old[n][k], f"Pair regression {n} / {k}")
    return tuple(
        b[k]
        for k in (
            "issues",
            "missing_returns",
            "unpaired",
            "layer_mismatch_mm",
            "mid_mm",
            "severity",
            "vias",
            "wire_mm",
        )
    )


def summary(board, status):
    pairs = {}
    for r in status["diff_pairs"]:
        pairs[r["p"]] = dict(
            layer_mm=r["layer_mismatch_mm"],
            unpaired=len(r["unpaired_vias"]),
            uncoupled_mm=r["uncoupled_mid_mm"],
            missing_p=sum(v["missing"] for v in status["return_paths"] if v["net"] == r["p"]),
            missing_n=sum(v["missing"] for v in status["return_paths"] if v["net"] == r["n"]),
        )
    return dict(metrics=metrics(board, status), issues=status["issues"], pairs=pairs)


@dataclass
class Source:
    directory: Path
    project: dict
    original: object
    prior: object
    link: object
    inherited: set
    plan: dict
    before: dict
    options: dict
    inputs: dict


def parent(args):
    base = Path(args.routed).resolve()
    raw = base / "report.json"
    previous = read(raw)
    require(
        previous.get("accepted") is True and previous.get("schema") == "flat-link/v1",
        "Expected accepted route-link output",
    )
    folder = (base / previous["candidate"]).resolve()
    require(folder.parent == base and folder.name.startswith("attempt-"), "Unexpected parent folder")
    spec = previous["options"]
    project = j.raw_inputs(spec["work"])
    anchors = {str(Path(p).resolve()): digest(p) for p in [*project.values(), args.router, args.dsn_prep]}
    require(
        anchors == previous["inputs"] and outputs(folder) == previous["outputs"],
        "Parent or project was changed",
    )
    proof = attach_route_evidence(
        read(folder / "solver.json"), str(folder / "seed.dsn"), str(folder / "rest.ses")
    )
    require(proof["clearance_evidence"]["pass"] and proof["incomplete"] == 0, "Parent evidence failed")
    original = j.initial(project)
    prior = load_workdir(folder)
    link = mirrored_link.discover(original, spec["skew"])
    plan = read(folder / "placement.json")
    inherited = set(link.names)
    if spec.get("clock"):
        refs = crystal_route.group(original)
        clock = crystal_route.verify(prior, refs)
        require(clock == plan["clock"]["lengths"], "Changed parent clock")
        inherited.update(clock)
    review = read(folder / "audit.json")
    j.check_final(
        read(folder / "physical/physical.json"),
        read(folder / "expanded/physical.json"),
        read(folder / "unrouted/physical.json"),
        review["mechanical"],
        proof["pre_existing_violations"],
    )
    require(
        mirrored_link.verify(prior, link, j.levels(prior))["centrelines"] == review["link"]["centrelines"],
        "Changed parent link",
    )
    baseline, duplicates = reseed.unique_segments(prior, inherited)
    return Source(
        folder,
        project,
        original,
        prior,
        link,
        inherited,
        plan,
        dict(summary(baseline, si.run_si(baseline)), duplicates=duplicates),
        spec,
        {**anchors, str(raw): digest(raw), **{str(folder / p): h for p, h in previous["outputs"].items()}},
    )


def configure(src, args):
    require(0 <= args.bank_limit <= 8, "Invalid resistor bank limit")
    require(1 <= args.passes <= 150 and 15 <= args.timeout <= 1200, "Invalid routing limits")
    require(math.isfinite(args.skew) and args.skew > 0, "Invalid bus skew")
    require(set(args.lock_ref) <= set(src.prior.comps), "Unknown locked component")
    # Parent placements are immutable even when an additional lock names one of them.
    args.lock_ref = sorted(set(src.options["lock_ref"]) | (set(args.lock_ref) - set(src.plan["plans"])))
    args.drill = src.options["drill"]
    args.hole_gap = src.options["hole_gap"]
    bound = src.options.get("max_move_mm")
    if args.max_move_mm is None:
        args.max_move_mm = bound
    elif (
        not math.isfinite(args.max_move_mm)
        or args.max_move_mm < 0
        or (bound is not None and args.max_move_mm > bound)
    ):
        raise ValueError("Displacement limit must respect the parent limit")


def selected(src):
    names = {n for r in src.before["issues"] for n in r["nets"]}
    buses = [bus for bus in transit.discover(src.prior) if names & bus.names]
    clocks = clock_escape.clocks(src.prior, src.before)
    return buses, clocks


def propose(src, args):
    prior = src.prior
    buses, clocks = selected(src)
    require(buses or clocks, "No eligible bus or clock finding")
    fixed = replace(prior, segs=[s for s in prior.segs if s.net in src.inherited], vias=[])
    require(not any(v.net in src.inherited for v in prior.vias), "Unsupported non-planar parent")
    report = {}
    if buses:
        fixed, report = transit.synthesize(fixed, buses, args.skew, args.budget)
        if getattr(args, "reserve_ports", False):
            from . import port_corridor

            fixed, reservation = port_corridor.reserve(fixed, buses, args.skew)
            if reservation:
                report.update(reservation=reservation, paths=transit.inspect(fixed, buses, args.skew))
    moves = {}
    clock_log = {}
    for n in clocks:
        locked = set(args.lock_ref) | set(src.plan["plans"]) | set(moves)
        fixed, shift, clock_log[n] = clock_escape.route(fixed, prior, src.original, n, args.max_move_mm, locked)
        moves.update(shift)
    return fixed, dict(
        src.plan, plans={**src.plan["plans"], **moves}, extra_moves=moves, buses=report, clocks=clock_log
    )


def layouts(src, args):
    fixed, base = propose(src, args)
    locked = set(args.lock_ref) | set(base["plans"])
    names = {n for r in src.before["issues"] for n in r["nets"]}
    if args.bank_limit:
        for group in tap_bank.groups(fixed, names, locked):
            options = tap_bank.options(fixed, *group, locked, args.max_move_mm)

            def attach(item):
                board, shift, bank = item
                return board, dict(
                    base,
                    plans={**base["plans"], **shift},
                    extra_moves={**base["extra_moves"], **shift},
                    bank=bank,
                )

            first = next(options, None)
            if not first:
                continue
            yield attach(first)
            if args.bank_limit > 1:

                def cost(row):
                    b, p = row
                    return tap_bank.retry_cost(src.prior, b, p["extra_moves"], p["bank"], src.inherited)

                pool = sorted(map(attach, islice(options, 24)), key=cost)
                yield from pool[: args.bank_limit - 1]
            break
    yield fixed, base


def attempts(src, args):
    for i, (fixed, plan) in enumerate(layouts(src, args)):
        for mode in ("paired", "whole"):
            yield f"layout-{i:02d}-{mode}", mode, fixed, plan


def assess(src, board, args):
    buses, clocks = selected(src)
    status = si.run_si(board)
    names = set(clocks).union(*(bus.names for bus in buses))
    require(not any(names.intersection(row["nets"]) for row in status["issues"]), "Unresolved selected net")
    paths = transit.inspect(board, buses, args.skew)
    clock = clock_escape.inspect(board, clocks, status)
    if src.options.get("clock"):
        require(
            crystal_route.verify(board, crystal_route.group(src.original)) == src.plan["clock"]["lengths"],
            "Crystal copper changed",
        )
    after = summary(board, status)
    rank = quality(src.before, after)
    return dict(
        before=src.before["metrics"],
        after=after["metrics"],
        rank=rank,
        buses=paths,
        clocks=clock,
        access=clock_access.measure(board, clocks),
        parent_duplicates=src.before["duplicates"],
        pair_comparison={
            n: dict(before=src.before["pairs"][n], after=row) for n, row in after["pairs"].items()
        },
    )


def refine_access(board, fixed, plan, opts=None):
    board, feeds = clock_access.refine(board, plan["clocks"])
    if plan.get("plane_feeds"):
        from . import junction_relief

        board, moves = junction_relief.refine(board, fixed)
        if moves:
            feeds["junctions"] = moves
        if getattr(opts, "refine_feeds", False):
            board, changes = clock_access.optimize(
                board,
                fixed,
                plan,
                opts.lock_ref,
                shove=getattr(opts, "feed_shove", False),
                snap=getattr(opts, "feed_dsn_pins", False),
            )
            feeds["contacts"] = changes
            feeds["final"] = clock_access.measure(board, plan["clocks"])
    return board, feeds


def validated_route(folder, raw, fixed, plan, args, check):
    """Hold a proposed feed replacement aside until the full board passes."""
    board, feeds = refine_access(raw, fixed, plan, args)
    if not feeds.get("contacts"):
        save(folder / "access.json", feeds)
        return check(folder, board)
    stage = folder.resolve() / "feed-check"
    stage.mkdir()
    save(stage / "proposal.json", feeds)
    try:
        result = check(stage, board)
    except ValueError as exc:
        # Keep all rejected evidence and re-run every gate on the unmodified
        # residual. A failure of that second validation must still propagate.
        board, feeds = refine_access(raw, fixed, plan)
        feeds["rejected_contacts"] = str(exc)
        save(folder / "access.json", feeds)
        return check(folder, board)
    # Publish the validated artifacts to the canonical paths. The job has
    # just created both directories. Never replace another attempt's files.
    for name in (
        "pre-fill.dsn",
        "physical",
        "expanded",
        "unrouted",
        "windows.json",
        "route.dsn",
        "tracks.json",
    ):
        src = stage / name
        dst = stage.parent / name
        require(src.resolve().parent == stage and not dst.exists(), "Unexpected validation path")
        src.rename(dst)
    save(folder / "access.json", feeds)
    return result


def solve(folder, mode, src, fixed, plan, args, *, moves_key="extra_moves", evaluate=assess):
    warm, policy = reseed.retain(src.prior, fixed, plan[moves_key], src.inherited, mode)
    save(folder / "policy.json", policy)
    guard, real, grown = j._prepare(folder, src.project, src.original, fixed, src.link, plan, args, warm=warm)
    solver = j._solve(folder, args)
    board = j._residual(folder, fixed, plane_feeds=bool(plan.get("plane_feeds")))
    board.source["hole_gap_mil"] = args.hole_gap
    require(all(abs(v.drill - args.drill) < 1e-7 and v.d > args.drill for v in board.vias), "Unverified hole")
    board, duplicates = reseed.unique_segments(board, {s.net for s in fixed.segs})
    save(folder / "duplicates.json", duplicates)

    def check(target, trial):
        score = evaluate(src, trial, args)
        return score, j.finish(target, trial, src.link, guard, real, grown, solver, args)

    score, audit = validated_route(folder, board, fixed, plan, args, check)
    save(folder / "audit.json", dict(audit, improvement=score))
    return score


def run(args):
    src = parent(args)
    configure(src, args)
    return negotiate(src, args, "bus-refit/v2", enumerate(layouts(src, args)))


def negotiate(src, args, schema, candidates, *, failures=None, compare_layouts=1, **solver):
    """Compare both rip-up policies and a bounded set of alternative placements."""
    base = Path(args.out).resolve()
    base.mkdir(parents=True, exist_ok=False)
    options = vars(args).copy()
    options.pop("fn", None)
    options["routed"] = str(Path(args.routed).resolve())
    log = dict(
        schema=schema,
        accepted=False,
        options=options,
        inputs=src.inputs,
        attempts=[],
        before=src.before["metrics"],
    )
    if failures is not None:
        log["layout_failures"] = failures
    best = None
    try:
        for count, (i, (fixed, plan)) in enumerate(candidates, 1):
            for mode in ("paired", "whole"):
                key = f"layout-{i:02d}-{mode}"
                folder = base / key
                folder.mkdir()
                row = dict(candidate=key, mode=mode)
                log["attempts"].append(row)
                try:
                    score = solve(folder, mode, src, fixed, plan, args, **solver)
                    row.update(score=score["after"], rank=score["rank"])
                    if "rail" in score:
                        row["rail"] = {k: v for k, v in score["rail"].items() if k != "paths"}
                    if best is None or score["rank"] < best:
                        best = score["rank"]
                        log.update(accepted=True, candidate=key, outputs=outputs(folder))
                except ValueError as exc:
                    row["reason"] = str(exc)
                print(json.dumps(row), flush=True)
            if best is not None and count >= compare_layouts:
                break
        require(all(digest(p) == h for p, h in src.inputs.items()), "Source changed while routing")
        require(best is not None, "No improvement survived the layout and routing checks")
    except ValueError as exc:
        log.update(accepted=False, reason=str(exc))
    save(base / "report.json", log)
    print(
        json.dumps(
            dict(
                out=str(base),
                accepted=log["accepted"],
                candidate=log.get("candidate"),
                reason=log.get("reason"),
            )
        )
    )
    return 0 if log["accepted"] else 1
