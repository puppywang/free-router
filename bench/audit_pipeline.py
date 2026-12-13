"""Check the stage chain, then reconstruct and optionally reopen the selected flat board."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from free_router.link_job import digest, read, require, save

from . import audit_bus, audit_link, audit_trees, trial_view


def select(directory):
    root = directory.resolve()
    report = read(root / "report.json")
    require(
        report["schema"] == "flat-pipeline/v1" and report["accepted"] is True,
        "Expected an accepted pipeline result",
    )
    stages = ("link", "buses", "trees")
    best = None
    prior = None
    rows = report["stages"]
    require(1 <= len(rows) <= len(stages), "Wrong number of stages")
    for i, row in enumerate(rows):
        name = stages[i]
        base = root / name
        path = base / "report.json"
        require(
            row["stage"] == name and base.resolve().parent == root and digest(path) == row["sha256"],
            "Changed stage manifest",
        )
        stage = read(path)
        require(
            stage["accepted"] is row["accepted"]
            and stage["schema"] == ("flat-link/v1", "bus-refit/v2", "switched-trees/v1")[i],
            "Stage mismatch",
        )
        if prior:
            require(
                Path(stage["options"]["routed"]).resolve() == prior and best["issues"] > 0,
                "Unexpected parent or retry",
            )
        if not row["accepted"]:
            require(
                i == len(rows) - 1 and row["reason"] == (stage.get("reason") or "No legal route accepted"),
                "Incorrect fallback evidence",
            )
            break
        candidate = base / stage["candidate"]
        require(
            candidate.resolve().parent == base and candidate.name == row["candidate"], "Unexpected candidate"
        )
        audit = read(candidate / "audit.json")
        require(
            row["issues"] == len(audit["issues"])
            and row["nets"] == audit["networks"]
            and (not best or (row["issues"] < best["issues"] and row["nets"] == best["nets"])),
            "Wrong stage metrics",
        )
        best = row
        prior = base
    require(
        best
        and report["stage"] == best["stage"]
        and report["candidate"] == best["stage"] + "/" + best["candidate"]
        and report["nets"] == best["nets"]
        and report["issues"] == best["issues"]
        and report["si_clear"] is (not best["issues"])
        and (report["si_clear"] or len(rows) == 3 or not rows[-1]["accepted"]),
        "Wrong pipeline selection",
    )
    return report, prior


def verify(directory, recheck=None):
    report, prior = select(directory)
    handler = {"link": audit_link, "buses": audit_bus, "trees": audit_trees}[report["stage"]]
    folder, review, *parent = handler.verify(prior, recheck)
    require(
        folder.resolve() == (directory / report["candidate"]).resolve()
        and len(review["issues"]) == report["issues"]
        and review["networks"] == report["nets"],
        "Reconstruction differs from selected board",
    )
    review["pipeline"] = report
    return folder, review, parent


def view(folder, review, parent, title, out):
    name = review["pipeline"]["stage"]
    if name == "link":
        audit_link.view(folder, review, title, out)
        return
    original, before = parent
    improvement = review["improvement"]
    if name == "trees":
        first = audit_trees.compare(original, before, title, improvement, "before")
        last = audit_trees.compare(folder, review, title, improvement, "after")
        changed = list(improvement["trees"])
    else:
        first = audit_bus.compare(original, before, title, improvement)
        last = audit_bus.compare(folder, review, title, improvement)
        changed = [*improvement["buses"], *improvement["clocks"]]
    trial_view.render(dict(before=first, after=last, changed=changed), out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--routed", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--recheck", nargs=2, type=Path, metavar=("JAR", "NEW_DIRECTORY"))
    p.add_argument("--view", type=Path)
    p.add_argument("--title")
    args = p.parse_args()
    folder, review, parent = verify(args.routed, args.recheck)
    if args.view:
        view(folder, review, parent, args.title or args.routed.name, args.view)
    save(args.out, review)
    print(
        json.dumps(
            dict(
                verified=review["pipeline"]["candidate"],
                issues=len(review["issues"]),
                reopened=review["reopened"],
                sha256=review["sha256"],
            )
        )
    )


if __name__ == "__main__":
    main()
