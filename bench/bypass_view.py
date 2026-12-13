"""Replay the published layout patch and render a fixed-view comparison."""

import argparse
import json
from pathlib import Path

from free_router.freeze import checked_reports
from free_router.layout_relief import snapshot

from .audit_pair_trial import digest, read, require, verify_files
from .refine_return_windows import load, verify_edit
from .trial_view import geometry, render


def inspect(folder, checked, after, zfile):
    old = read(folder / "report.json")
    audit = read(checked)
    report = read(after / "report.json")
    verify_files(old["inputs"])
    verify_files(old["outputs"], folder)
    verify_files(report["outputs"], after)
    verify_files(report["outputs"], after / "trial")
    require(
        old["accepted"]
        and report["accepted"]
        and report["parent"] == digest(folder / "tracks.json") == audit["sha256"]
        and report["source_review"] == digest(checked)
        and report["sha256"] == digest(after / "tracks.json")
        and report["physical"]["manifest_sha256"] == digest(after / "physical" / "report.json")
        and str(zfile.resolve()) in old["inputs"],
        "Wrong route or stack",
    )
    modes = checked_reports(after / "physical", after / "trial")
    require(
        set(modes) == {"raw", "registered", "bodies"}
        and all(not m["violations"] and not m["unconnectedItems"] for m in modes.values()),
        "Physical findings",
    )
    gap = old["options"]["reference_gap"]
    a, b = (load(p, gap) for p in (folder, after))
    plan = report["plan"]
    placement = plan["placement"]
    ref = placement["ref"]
    delta = (b.comps[ref].x - a.comps[ref].x, b.comps[ref].y - a.comps[ref].y)
    b.source["layout_delta"] = {ref: delta}
    b.source["dsn"] = a.source["dsn"]
    raw, dsn = snapshot(b, read(folder / "board.json"))
    require(
        raw == read(after / "board.json") and dsn.encode("utf8") == (after / "route.dsn").read_bytes(),
        "Invalid placement patch",
    )
    b = load(after, gap)
    verified = json.loads(json.dumps(verify_edit(a, b, plan, old, audit, read(zfile))))
    require(all(report[k] == v for k, v in verified.items()), "Stale layout measurements")
    before = geometry(folder, audit)
    proof = {k: audit[k] for k in ("pairs", "branches", "channels")}
    proof.update(
        placements=[placement],
        returns=report["returns"],
        sha256=report["sha256"],
        freerouting={k: {"violations": {}, "unconnected": []} for k in modes},
    )
    new = geometry(after, proof)
    pos = plan["stitch"]
    rows = [t for t in report["readings"] if t["after"] == new["holes"][pos][1:3]]
    center = [(u + v) / 2 for u, v in zip(new["holes"][pos][1:3], before["holes"][pos][1:3])]
    key = plan["pair"]
    return {
        "before": before,
        "after": new,
        "changed": [key],
        "bypass": {
            "pair": key,
            "ref": ref,
            "ground": new["holes"][pos][0],
            "owner": report["owner"],
            "power": report["power_pin"],
            "feed": report["owner_path_mm"],
            "lead": [x * 0.0254 for x in report["ground_lead_mil"]],
            "center": center,
            "vias": [pos, plan["ground_via"]],
            "oldLines": [*plan["feeds"], plan["ground_line"]],
            "newLines": list(range(len(a.segs) - 3, len(b.segs))),
            "before_sha256": before["sha"],
            "readings": report["readings"],
            "peak": report["peak_mil"],
            "old": max(t["old_mil"] for t in rows),
            "strict": report["strict_mil"],
            "saved": report["copper_mm"][0] - report["copper_mm"][1],
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("routed", "review", "refined", "layer-z", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    render(inspect(args.routed, args.review, args.refined, args.layer_z), args.out)


if __name__ == "__main__":
    main()
