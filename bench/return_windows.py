"""Identify copper that must change before an isolated stitch can recover the strict return radius."""

import argparse
import json
from pathlib import Path

from free_router.io_easyeda import load_workdir
from free_router.layout_relief import source_text
from free_router.return_window import ReturnWindow
from free_router.route_returns import _fills
from free_router.spacing import editor_gaps

from .audit_pair_trial import digest, read, require, verify_files


def diagnose(folder, audit):
    log = read(folder / "report.json")
    verify_files(log["outputs"], folder)
    guard = audit.get("return_guard")
    require(
        log.get("accepted")
        and guard
        and audit["trial"] == folder.name
        and digest(folder / "tracks.json") == audit["sha256"]
        and all(guard.get(k) == v for k, v in log["return_guard"].items())
        and not audit["issues"],
        "Need a matching verified return fit",
    )
    board = load_workdir(folder)
    board.source.update(
        editor_gaps=editor_gaps(read(folder / "drc_rules.json")),
        pair_reference_gap=log["options"]["reference_gap"],
    )
    d, drill = log["options"]["via_size"]
    windows = {}
    results = []
    for group in guard["groups"]:
        target = group["strict_mil"]
        names = {group["after"]["path"][key]["net"] for key in ("p", "n")}
        for row in guard["readings"]:
            if row["net"] not in names or row["new_mil"] <= target + 1e-7:
                continue
            ground = row["reference"]
            if ground not in windows:
                fills = _fills(source_text(board), ground, tuple(board.source["dsn_to_board_offset"]))
                require(fills and all(fills.get(k) for k in board.planes[ground]), "Missing exported fill")
                windows[ground] = ReturnWindow(board, ground, d, fills)
            info = windows[ground].blockers(group["pair"], row["at"], target)
            results.append(
                {
                    "pair": group["pair"],
                    "signal": row["net"],
                    "ground": ground,
                    "center": row["at"],
                    "target_mil": target,
                    "current_mil": row["new_mil"],
                    **info,
                }
            )
    return {
        "trial": folder.name,
        "sha256": audit["sha256"],
        "via_mil": [d, drill],
        "scope": "Fixed target pair, original plane polygons and isolated via clearance. Candidates need full routing and physical checks.",
        "windows": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--routed", type=Path, required=True)
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = diagnose(args.routed, read(args.review))
    with args.out.open("x", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    main()
