"""Explain why a shared stitch cannot approach its two fixed signal vias on an integer mil grid."""

import argparse
import json
import math
from collections import Counter
from dataclasses import replace
from pathlib import Path

from free_router.branch_route import via_profile
from free_router.control_maze import protected
from free_router.io_easyeda import load_workdir
from free_router.layout_relief import source_text
from free_router.return_corridor import _needs
from free_router.route_returns import _annulus, _fills
from free_router.si import run_si
from free_router.spacing import SpacingIndex, editor_gaps
from free_router.via_relief import hole, inside

from .audit_pair_trial import digest, read, require, verify_files


def grid(points, radii):
    """Enumerate the closed intersection of Euclidean disks at global integer coordinates."""

    def axis(i):
        return range(
            math.ceil(max(p[i] - r for p, r in zip(points, radii, strict=True))),
            math.floor(min(p[i] + r for p, r in zip(points, radii, strict=True))) + 1,
        )

    ys = axis(1)
    for x in axis(0):
        for y in ys:
            if all(math.dist((x, y), p) <= r + 1e-8 for p, r in zip(points, radii, strict=True)):
                yield x, y


def explain(folder, review, cap):
    require(0 < cap <= 150, "Probe distance must be within 150 mil")
    r = read(folder / "report.json")
    require(
        r["accepted"] and review["trial"] == folder.name and review["sha256"] == digest(folder / "tracks.json"),
        "Incorrect audited copper",
    )
    verify_files(r["outputs"], folder)
    board = load_workdir(folder)
    rules = read(folder / "drc_rules.json")
    board.source.update(
        editor_gaps=editor_gaps(rules), pair_reference_gap=r["options"]["reference_gap"], **via_profile(rules)
    )
    si = run_si(board)
    fixed = protected(board) | set(r["options"]["locked"])
    grounds = set(r["ground_targets"]) - fixed
    rows = r["pairs"]
    results = []
    for maximum, name, k, (i, _), paths, ds in _needs(board, si, rows, grounds):
        if maximum <= cap or fixed & ({p["net"] for p in paths} | set(rows[i]["nets"])):
            continue
        via = board.vias[k]
        others = replace(board, vias=[v for j, v in enumerate(board.vias) if j != k])
        idx = SpacingIndex(others, octagonal_vias=True, via_track_margin=0.25)
        gap = max(board.rules.clearance_of(via.net), idx.gaps.get(("Via", "Via"), 0))
        fills = _fills(source_text(board), via.net, tuple(board.source["dsn_to_board_offset"]))
        layers = board.planes[via.net]
        require(fills and set(layers) <= fills.keys(), "Incomplete plane contours")
        counts = Counter()
        miss = Counter()
        blockers = Counter()
        pts = [p["at"] for p in paths]
        target = {p["net"] for p in paths}
        for xy in grid(pts, [min(cap, a) for a in ds]):
            counts["in_disks"] += 1
            land = replace(hole(via), points=(xy,))
            if not inside(others, land):
                continue
            hits = list(idx.blockers(land, gap))
            if any(ob.net in target for ob in hits):
                continue
            counts["clear_of_pair"] += 1
            absent = [layer for layer in layers if not _annulus(fills, [layer], xy, land.radius)]
            miss.update(absent)
            if absent:
                continue
            counts["full_land"] += 1
            obstacles = {(ob.net, ob.kind) for ob in hits}
            obstacles.update(
                (via.net, o.kind) for o in idx.blockers(replace(land, net=""), gap) if o.net == via.net
            )
            if obstacles:
                blockers.update(obstacles)
            else:
                counts["unobstructed"] += 1
        results.append(
            dict(
                pair=name,
                net=via.net,
                at=pts,
                before_mil=ds,
                via_index=k,
                via_mil=[via.x, via.y],
                diameter=via.d,
                counts={k: counts[k] for k in ("in_disks", "clear_of_pair", "full_land", "unobstructed")},
                missing_by_layer=miss,
                other_obstacles=[dict(net=n, kind=m, sites=c) for (n, m), c in blockers.most_common()],
            )
        )
    return dict(
        trial=folder.name,
        sha256=review["sha256"],
        cap_mil=cap,
        grid_mil=1,
        scope="Fixed copper and existing DSN contours. Site screening only. Counts by layer may overlap.",
        constraints=results,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("routed", "review", "out"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--cap", type=float, required=True, help="Exploratory upper bound in mil")
    args = parser.parse_args()
    result = explain(args.routed, read(args.review), args.cap)
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
    print(json.dumps([(t["pair"], t["counts"], t["missing_by_layer"]) for t in result["constraints"]]))


if __name__ == "__main__":
    main()
