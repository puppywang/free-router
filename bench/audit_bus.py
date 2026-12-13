"""Reconstruct connector-bus improvements from an accepted parent, locked seed and negotiated SES."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from free_router import bus_job as bus
from free_router import clock_access, flat_layout, reseed, si
from free_router import link_job as job
from free_router.io_easyeda import load_board, load_workdir
from free_router.link_job import read, require, save
from free_router.route_evidence import attach_route_evidence

from . import audit_link, trial_view


def same(a, b):
    return json.loads(json.dumps(a, allow_nan=False)) == b


def check_ranked(item, row, assessment):
    """Verify the cost of every eligible result, including the alternatives."""
    audit = read(item / "audit.json")
    job.check_final(
        read(item / "physical/physical.json"),
        read(item / "expanded/physical.json"),
        read(item / "unrouted/physical.json"),
        audit["mechanical"],
        read(item / "solver.json")["pre_existing_violations"],
    )
    require(
        "reason" not in row
        and same(assessment, audit["improvement"])
        and same(assessment["rank"], row["rank"])
        and assessment["after"] == row.get("score"),
        "Changed candidate comparison",
    )
    rail = assessment.get("rail")
    require(
        row.get("rail") == ({k: v for k, v in rail.items() if k != "paths"} if rail else None),
        "Changed rail comparison",
    )


def check_failed(item, row):
    require(
        row.get("reason")
        and not {"score", "rail", "rank"}.intersection(row)
        and not (item / "audit.json").exists(),
        "Missing rank for completed route",
    )


def restore(folder, src, opts, mode, fixed, expected):
    """Check the precise extra movement scope, without inferring it from the edited board."""
    plan = read(folder / "placement.json")
    moves = plan["extra_moves"]
    logs = plan["clocks"]
    allowed = {r["shift"]["ref"] for r in logs.values() if "shift" in r}
    allowed.update(plan.get("bank", {}).get("refs", []))
    require(set(moves) == allowed and not allowed.intersection(src.plan["plans"]), "Unexpected move group")
    require(plan["plans"] == {**src.plan["plans"], **moves}, "Changed parent move")
    for ref, values in moves.items():
        require(
            math.dist(values[:2], (src.prior.comps[ref].x, src.prior.comps[ref].y)) * 0.0254
            <= (opts.max_move_mm if opts.max_move_mm is not None else math.inf) + 1e-8,
            "Excessive displacement",
        )
    require(
        same(expected, plan) and job.tracks(fixed) == read(folder / "critical.json"),
        "Different critical search or copper",
    )
    return replay(folder, src, opts, mode, fixed, moves, plan)


def replay_ranked(folder, src, opts, rows):
    """Regenerate one stream of legal placements, stopping at the first accepted layout."""
    chosen = None
    passed = False
    count = 0
    for name, mode, fixed, plan in bus.attempts(src, opts):
        item = folder.parent / name
        require(count < len(rows), "Missing bus attempt")
        row = rows[count]
        count += 1
        require(
            item.resolve().parent == folder.parent.resolve()
            and row["candidate"] == name
            and row["mode"] == mode,
            "Different bus search order",
        )
        if "rank" not in row:
            check_failed(item, row)
        else:
            rebuilt = restore(item, src, opts, mode, fixed, plan)
            assessment = bus.assess(src, rebuilt[0], opts)
            check_ranked(item, row, assessment)
            passed = True
            if name == folder.name:
                chosen = rebuilt, assessment
        if passed and mode == "whole":
            break
    require(count == len(rows) and chosen is not None, "Different bus search sequence")
    return chosen


def replay(folder, src, opts, mode, fixed, moves, plan):
    raw, dsn = flat_layout.snapshot(src.original, read(src.project["board"]), plan["plans"], opts.lock_ref)
    require(
        raw == read(folder / "board.json") and dsn == (folder / "placement.dsn").read_text(encoding="utf8"),
        "Different editor placement",
    )
    guard = (folder / "guard.dsn").read_text(encoding="utf8")
    job.check_rules(src.original, load_board(str(folder / "board.json"), None, None, str(folder / "guard.dsn")))
    require(
        read(folder / "floorplan.json") == dict(src.original.source["spec"], diff_pairs=fixed.diff_pairs),
        "Unexpected design rule changes",
    )
    warm, policy = reseed.retain(src.prior, fixed, moves, src.inherited, mode)
    require(
        read(folder / "policy.json") == policy
        and reseed.seed(guard, fixed, warm) == (folder / "seed.dsn").read_text(encoding="utf8"),
        "Changed negotiation input",
    )
    result = attach_route_evidence(
        read(folder / "solver.json"), str(folder / "seed.dsn"), str(folder / "rest.ses")
    )
    ev = result["clearance_evidence"]
    require(
        result["exit"] == 0
        and not result["killed"]
        and not result["timed_out"]
        and result["incomplete"] == 0
        and ev["pass"]
        and ev["hashVerified"],
        "Incomplete residual routing or missing clearance proof",
    )
    replay = job._residual(folder, fixed, plane_feeds=bool(plan.get("plane_feeds")))
    rebuilt, duplicates = reseed.unique_segments(replay, {s.net for s in fixed.segs})
    rebuilt.source["hole_gap_mil"] = opts.hole_gap
    residual = rebuilt
    rebuilt, feeds = bus.refine_access(residual, fixed, plan, opts)
    record = read(folder / "access.json")
    proposal = folder / "feed-check" / "proposal.json"
    if getattr(opts, "feed_dsn_pins", False) and feeds.get("contacts"):
        require(same(feeds, read(proposal)), "Different proposed plane contacts")
        baseline, original_feeds = bus.refine_access(residual, fixed, plan)
        if record.get("rejected_contacts"):
            rebuilt, feeds = baseline, original_feeds
            feeds["rejected_contacts"] = record["rejected_contacts"]
        else:
            from . import audit_feeds

            audit_feeds.verify(baseline, rebuilt, feeds["contacts"])
    require(same(feeds, record), "Different return path reconstruction")
    whole = load_workdir(folder)
    require(
        same(duplicates, read(folder / "duplicates.json")) and job.tracks(whole) == job.tracks(rebuilt),
        "SES and exported copper differ",
    )
    require(
        whole.planes == src.prior.planes
        and whole.outline == src.prior.outline
        and not whole.source["pad_geometry"]["unmatched"]
        and not whole.source["pad_geometry"]["warnings"],
        "Incomplete pad or board geometry",
    )
    job.check_rules(src.original, whole)
    keep = lambda b: [s for s in b.segs if s.net in src.inherited]
    require(
        keep(whole) == keep(src.prior)
        and [v for v in whole.vias if v.net in src.inherited]
        == [v for v in src.prior.vias if v.net in src.inherited]
        and all(abs(v.drill - opts.drill) < 1e-7 for v in whole.vias),
        "Changed inherited traces or drill sizes",
    )
    return whole, plan, dsn, guard, ev, policy


def verify(directory, recheck=None):
    report = read(directory / "report.json")
    require(
        report["schema"] == "bus-refit/v2" and report["accepted"] is True, "Expected accepted bus refinement"
    )
    opts = argparse.Namespace(**report["options"])
    src = bus.parent(opts)
    bus.configure(src, opts)
    original, before = audit_link.verify(Path(opts.routed))
    mode = report["candidate"]
    folder = directory / mode
    require(
        mode
        in {f"layout-{i:02d}-{policy}" for i in range(opts.bank_limit + 1) for policy in ("paired", "whole")}
        and folder.resolve().parent == directory.resolve()
        and src.inputs == report["inputs"]
        and bus.outputs(folder) == report["outputs"],
        "Changed refinement or source",
    )
    (whole, plan, dsn, guard, ev, policy), assessment = replay_ranked(folder, src, opts, report["attempts"])
    ranks = {r["candidate"]: r["rank"] for r in report["attempts"] if "rank" in r}
    require(report["before"] == assessment["before"], "Different bus baseline")
    require(
        mode == min(ranks, key=ranks.get) and same(assessment["rank"], ranks[mode]), "Wrong candidate selection"
    )
    checks, results, planes, margins, prior = audit_link.frozen_review(
        folder, whole, src.link, opts, dsn, guard, ev, recheck
    )
    require(
        same(assessment, prior["improvement"])
        and before["link"]["centrelines"] == checks["link"]["centrelines"],
        "Different objective or link on readback",
    )
    if "clock" in before:
        checks["clock"] = before["clock"]
    review = audit_link.describe(
        directory,
        folder,
        checks,
        results,
        planes,
        margins,
        prior,
        recheck,
        report,
        src.original,
        plan["plans"],
        before["tie_shortening_mil"],
        ev,
        src.link,
    )
    review.update(
        improvement=assessment,
        policy=policy,
        parent_sha256=before["sha256"],
        clock_search=plan["clocks"],
        bank=plan.get("bank"),
        prior_access=clock_access.measure(src.prior, plan["clocks"], strict=False),
    )
    return folder, review, original, before


def compare(folder, review, title, assessment):
    data = audit_link.geometry(folder, review, title)
    board = load_workdir(folder)
    after = "improvement" in review
    rows = {}
    board, _ = reseed.unique_segments(board, set())
    status = si.run_si(board)
    bank = review.get("bank") or {}
    for dp in sorted(
        status["diff_pairs"], key=lambda d: -len(assessment["buses"].get(d["p"], {}).get("chain", []))
    ):
        key = dp["p"]
        r = assessment["buses"].get(key)
        names = [dp["p"], dp["n"]]
        if set(names) & set(review["link_nets"]):
            continue
        legs = [
            dict(
                net=n,
                mm=sum(s.length for s in board.segs if s.net == n) * 0.0254,
                vias=sum(v.net == n for v in board.vias),
            )
            for n in names
        ]
        rows[key] = dict(
            legs=legs,
            uncoupled=dp["uncoupled_mid_mm"],
            layer_difference=dp["layer_mismatch_mm"],
            unpaired=len(dp["unpaired_vias"]),
            missing=sum(v["missing"] for v in status["return_paths"] if v["net"] in names),
            placed={k: review["moves_mm"][k] for k in bank.get("refs", [])} if bank.get("net") in names else {},
            matched=r if after else None,
        )
    shifts = {
        n: dict(row["shift"], move_mm=review["moves_mm"][row["shift"]["ref"]])
        for n, row in review.get("clock_search", {}).items()
        if "shift" in row
    }
    extra = set(bank.get("refs", ())) | {r["ref"] for r in shifts.values()}
    data["link"]["moved"] = [k for k in data["link"]["moved"] if k not in extra]
    data["bus"] = dict(
        rows=rows,
        score=assessment["after" if after else "before"],
        clocks=list(assessment["clocks"]),
        access=assessment["access"]
        if after
        else clock_access.measure(board, assessment["clocks"], strict=False),
        shifts=shifts,
    )
    return data


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--routed", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--recheck", nargs=2, type=Path, metavar=("JAR", "NEW_DIRECTORY"))
    p.add_argument("--view", type=Path)
    p.add_argument("--title")
    args = p.parse_args()
    folder, review, original, before = verify(args.routed, args.recheck)
    improvement = review["improvement"]
    if args.view:
        title = args.title or review["trial"]
        trial_view.render(
            dict(
                before=compare(original, before, title, improvement),
                after=compare(folder, review, title, improvement),
                changed=[*improvement["buses"], *improvement["clocks"]],
            ),
            args.view,
        )
    save(args.out, review)
    print(json.dumps(dict(verified=review["trial"], score=improvement["after"], reopened=review["reopened"])))


if __name__ == "__main__":
    main()
