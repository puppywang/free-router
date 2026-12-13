"""Rebuild a switched-pair refinement from the original link, bus and negotiated copper evidence."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

from free_router import bus_job as bus
from free_router import link_job as job
from free_router import side_trees, tree_feeds, tree_job, tree_layout
from free_router.link_job import read, require, save

from . import audit_bus, audit_link, trial_view
from .audit_bus import same


def restore(folder, src, opts, report):
    rejected = []
    attempts = []
    chosen = None
    compare = bool(getattr(opts, "rail_cap", None))
    rows = report["attempts"]
    for count, (index, fixed, plan) in enumerate(tree_layout.candidates(src, opts, rejected), 1):
        for mode in ("paired", "whole"):
            name = f"layout-{index:02d}-{mode}"
            item = folder.parent / name
            require(len(attempts) < len(rows), "Missing tree attempt")
            row = rows[len(attempts)]
            attempts.append(name)
            require(
                row["candidate"] == name
                and row["mode"] == mode
                and item.resolve().parent == folder.parent.resolve(),
                "Different tree search order",
            )
            if "rank" not in row:
                audit_bus.check_failed(item, row)
                continue
            require(
                same(plan, read(item / "placement.json")) and job.tracks(fixed) == read(item / "critical.json"),
                "Different branch geometry, movement or search history",
            )
            rebuilt = audit_bus.replay(item, src, opts, mode, fixed, plan["tree_moves"], plan)
            assessment = tree_job.assess(src, rebuilt[0], opts)
            audit_bus.check_ranked(item, row, assessment)
            if name == folder.name:
                chosen = rebuilt, assessment
        if count >= (2 if compare else 1) and any("rank" in r for r in rows[: len(attempts)]):
            break
    require(
        chosen is not None and same(rejected, report["layout_failures"]) and len(attempts) == len(rows),
        "Different automatic search sequence",
    )
    return chosen


def verify(directory, recheck=None):
    report = read(directory / "report.json")
    require(
        report["schema"] == "switched-trees/v1" and report["accepted"] is True,
        "Expected accepted switched trees",
    )
    opts = argparse.Namespace(**report["options"])
    src = tree_job.parent(opts)
    tree_job.configure(src, opts)
    original, before, _, _ = audit_bus.verify(Path(opts.routed))
    key = report["candidate"]
    folder = directory / key
    require(
        src.directory == original.resolve()
        and folder.resolve().parent == directory.resolve()
        and folder.name == key
        and report["inputs"] == src.inputs
        and bus.outputs(folder) == report["outputs"],
        "Changed tree refinement or source",
    )
    (whole, plan, dsn, guard, ev, policy), assessment = restore(folder, src, opts, report)
    ranks = {r["candidate"]: r["rank"] for r in report["attempts"] if "rank" in r}
    require(
        ranks
        and key == min(ranks, key=ranks.get)
        and same(assessment["rank"], ranks[key])
        and report["before"] == assessment["before"]
        and all(r["score"] == assessment["after"] for r in report["attempts"] if r["candidate"] == key),
        "Wrong selected candidate or baseline",
    )
    checks, results, planes, margins, prior = audit_link.frozen_review(
        folder, whole, src.link, opts, dsn, guard, ev, recheck
    )
    require(
        same(assessment, prior["improvement"])
        and same(plan["tree_paths"], prior["improvement"]["trees"])
        and before["link"]["centrelines"] == checks["link"]["centrelines"],
        "Different verified signal paths",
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
    switches = side_trees.discover(src.prior)[0].switches
    review.update(
        improvement=assessment,
        policy=policy,
        parent_sha256=before["sha256"],
        new_placements=plan["tree_moves"],
        displacement_mm={
            k: math.dist((src.prior.comps[k].x, src.prior.comps[k].y), v[:2]) * 0.0254
            for k, v in plan["tree_moves"].items()
        },
        search=plan["tree_search"],
        bypass=plan["feed"],
        switch_access={
            k: tree_feeds.switch_access(src.original, b, switches)
            for k, b in (("before", src.prior), ("after", whole))
        },
        junctions=read(folder / "access.json").get("junctions", []),
        alternatives=report["attempts"],
    )
    return folder, review, original, before


def compare(folder, review, title, assessment, stage):
    data = audit_bus.compare(folder, review, title, assessment)
    new = stage == "after"
    data["bus"].update(score=assessment[stage], shifts={}, access=review["improvement"]["access"])
    if new:
        data["bus"].update(
            switch_access=review["switch_access"],
            bypass=review["bypass"],
            alternatives=[r for r in review["alternatives"] if "rail" in r],
            selected=folder.name,
        )
    rows = data["bus"]["rows"]
    for r in rows.values():
        r["placed"] = {}
    for name, paths in assessment["contacts"][stage].items():
        r = rows[name]
        r["contacts"] = paths
        if new:
            r["tree"] = assessment["trees"][name]
            r["placed"] = review["displacement_mm"]
            r["feeds"] = [a for a in assessment["plane_feeds"] if a["net"] in {leg["net"] for leg in r["legs"]}]
    data["bus"]["rows"] = dict(sorted(rows.items(), key=lambda x: (int("contacts" not in x[1]), x[0])))
    data["link"]["moved"] = []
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
    assessment = review["improvement"]
    if args.view:
        title = args.title or review["trial"]
        trial_view.render(
            dict(
                before=compare(original, before, title, assessment, "before"),
                after=compare(folder, review, title, assessment, "after"),
                changed=list(assessment["trees"]),
            ),
            args.view,
        )
    save(args.out, review)
    print(json.dumps(dict(verified=review["trial"], score=assessment["after"], reopened=review["reopened"])))


if __name__ == "__main__":
    main()
