"""Compare two physically verified tree routes at identical placement and initial fixed copper."""

import argparse
from pathlib import Path

from free_router.io_easyeda import load_workdir
from free_router.link_job import digest, read, require, save

from . import audit_feeds, audit_trees, trial_view


def compare(first, last, left, right):
    require(left["parent_sha256"] == right["parent_sha256"], "Different upstream copper")
    for name in ("board.json", "floorplan.json", "placement.dsn", "critical.json", "guard.dsn"):
        require(digest(first / name) == digest(last / name), "Different placement, seed or rules")
    for review in (left, right):
        require(not review["issues"], "Unresolved signal integrity findings")
    require(not read(first / "access.json").get("contacts"), "Expected an unoptimized reference")
    moves = read(last / "access.json").get("contacts")
    require(moves, "No accepted update to compare")
    result = audit_feeds.verify(load_workdir(first), load_workdir(last), moves)
    return dict(result, hashes=[left["sha256"], right["sha256"]])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("before", "after", "out", "view"):
        parser.add_argument("--" + key, required=True, type=Path)
    parser.add_argument("--title", default="回流电容接入孔对照")
    args = parser.parse_args()
    first, left, *_ = audit_trees.verify(args.before)
    last, right, *_ = audit_trees.verify(args.after)
    proof = compare(first, last, left, right)
    frames = {}
    for stage, folder, review in (("before", first, left), ("after", last, right)):
        frames[stage] = audit_trees.compare(folder, review, args.title, review["improvement"], "after")
    trial_view.render(dict(**frames, changed=list(proof["contacts"]), feeds=proof), args.view)
    save(args.out, proof)
    print(proof["improved"], "of", proof["arrivals"], "improved", proof["worst_mil"])


if __name__ == "__main__":
    main()
