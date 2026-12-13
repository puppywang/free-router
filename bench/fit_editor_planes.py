"""Fit returns and paired via diameters to measured editor pours, with frozen replay."""

import argparse
import json
from pathlib import Path

from free_router import fill_fit, freeze, native_patch, pair_job, parallel_job
from free_router.bundle_job import tracks
from free_router.io_easyeda import find_inputs
from free_router.link_job import require
from free_router.pair_job import _encode, _read, _sha
from free_router.si import run_si


def analyze(board, source, z, channels, **options):
    net = options["net"]
    repaired, ground = fill_fit.optimize(board, source, **options)
    require(ground["accepted"], f"Remaining land coverage at {ground['unresolved']}")
    gap = ground["measured_clearance_mil"]
    if options["allow_minimum"]:
        candidate, paired = fill_fit.resize_pairs(repaired, net, gap, options["locked"])
    else:
        events = fill_fit.crossings(repaired, net, gap)
        candidate, paired = repaired, {"before": events, "after": events, "changes": []}
    require(not paired["after"], "Remaining centreline-to-antipad conflict")
    settings = {"si_plane_clear_mil": gap}
    initial = run_si(board, settings)
    post = run_si(candidate, settings)
    require(
        not post["issues"] and not post["metrics"]["si_return_missing"],
        "Calibrated SI findings",
    )
    proof = parallel_job._paths(board, candidate, z, channels)
    allowed = {net} | {board.vias[i].net for p in paired["changes"] for i in p["vias"]}
    patch = native_patch.plan(source, tracks(board), tracks(candidate), allowed)
    doc, _ = native_patch._document(source)
    patch.update(document=doc, moves=[])
    require(
        all(len(tracks(candidate)[k]) == patch[k]["count"] for k in ("lines", "vias")),
        "Unexpected editor coalescing",
    )
    return (
        candidate,
        patch,
        {
            "ground": ground,
            "paired": paired,
            "reference_before": initial["issues"],
            "metrics": post["metrics"],
            "paths": proof,
        },
    )


def _fingerprint(rows):
    """The router assigns transient IDs. Match location, item, message and severity."""
    values = []
    for row in rows:
        require(
            row["type"] == "via_dangling"
            and row["severity"] == "warning"
            and len(row["items"]) == 1,
            "Physical finding",
        )
        item = row["items"][0]
        values.append(
            (
                row["description"],
                item["description"],
                item["pos"]["x"],
                item["pos"]["y"],
            )
        )
    return sorted(values)


def _physical(a, before, after):
    if not a.parent_physical:
        return parallel_job._frozen(a.out, a.check_clearance)
    modes = []
    hashes = []
    for folder, work in (
        (a.parent_physical, a.work),
        (a.out / "physical", a.out / "trial"),
    ):
        manifest = _read(folder / "report.json")
        require(
            all(
                manifest["inputs"][str(p.resolve())] == _sha(p)
                for p in a.check_clearance
            ),
            "Unexpected engine",
        )
        modes.append(freeze.checked_reports(folder, work))
        hashes.append(_sha(folder / "report.json"))
    parent, current = modes
    unchanged = {}
    for key, report in current.items():
        require(
            not report["unconnectedItems"] and not parent[key]["unconnectedItems"],
            "Open group",
        )
        old = _fingerprint(parent[key]["violations"])
        actual = _fingerprint(report["violations"])
        require(
            old == actual and (key != "bodies" or not actual),
            "Changed physical warning or body finding",
        )
        if actual:
            unchanged[key] = actual
    freeze.landing_review(current["bodies"], before, after)
    return {
        "clean": sorted(set(current) - set(unchanged)),
        "unchanged_warnings": unchanged,
        "manifests": hashes,
    }


def run(a):
    files = find_inputs(a.work)
    inputs = {
        str(Path(p).resolve()): _sha(p)
        for p in (
            *files.values(),
            a.source,
            a.layer_z,
            a.channels,
            a.selection,
            *a.check_clearance,
        )
        if p
    }
    source = a.source.read_text(encoding="utf8")
    limits = _read(a.selection)["guard_limits_mil"] if a.selection else {}
    before = parallel_job._load(a.work, a.reference_gap)
    require(set(a.lock_net) <= set(before.nets()), "Unknown locked net")
    z, series = _read(a.layer_z), _read(a.channels)
    options = {
        "limits": limits,
        "reach": a.reach,
        "net": a.net,
        "locked": sorted(set(a.lock_net)),
        "allow_minimum": a.allow_minimum,
    }
    after, patch, evidence = analyze(before, source, z, series, **options)
    exports = {
        Path(v).name: Path(v).read_bytes()
        for k, v in files.items()
        if v and k != "tracks"
    }
    exports["tracks.json"] = _encode(tracks(after))
    root = a.out
    if not a.verify:
        root.mkdir(parents=True, exist_ok=False)
        report = pair_job._review(
            root,
            exports,
            *a.check_clearance,
            before,
            after,
            require_clean=not a.parent_physical,
        )
        require(report["passed"], report.get("error", "Physical rejection"))
    physical = _physical(a, before, after)
    require(
        all((root / "trial" / k).read_bytes() == data for k, data in exports.items()),
        "Stale trial",
    )
    replay = parallel_job._load(root / "trial", a.reference_gap)
    require(tracks(replay) == tracks(after), "Changed copper")
    require(
        parallel_job._paths(before, replay, z, series) == evidence["paths"],
        "Changed terminal geometry",
    )
    require(all(_sha(p) == h for p, h in inputs.items()), "Input changed during run")
    exports["patch.json"] = _encode(patch)
    exports["report.json"] = _encode(
        {
            "schema": "fit-editor-planes/v1",
            "inputs": inputs,
            "options": options,
            "reference_gap": a.reference_gap,
            "physical": physical,
            "evidence": evidence,
            "scope": "Offline candidate. Rebuild pours in the editor before acceptance.",
        }
    )
    for k, data in exports.items():
        if a.verify:
            require((root / k).read_bytes() == data, "Modified export " + k)
        else:
            with (root / k).open("xb") as f:
                f.write(data)
    print(
        json.dumps(
            {
                "verify": a.verify,
                "tracks": _sha(root / "tracks.json"),
                "ground": len(evidence["ground"]["moves"]),
                "pairs": len(evidence["paired"]["changes"]),
                "physical": physical["clean"],
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("work", "source", "layer-z", "channels", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--check-clearance", type=Path, nargs=2, required=True)
    parser.add_argument("--selection", type=Path)
    parser.add_argument(
        "--parent-physical",
        type=Path,
        help="compare frozen warnings at identical sites, require clean copper body contacts",
    )
    parser.add_argument("--reference-gap", type=float, required=True)
    parser.add_argument("--lock-net", action="append", default=[])
    parser.add_argument("--reach", type=float, default=24.0)
    parser.add_argument("--net", default="GND")
    parser.add_argument(
        "--allow-minimum",
        action="store_true",
        help="Allow symmetric use of minimum editor via sizes",
    )
    parser.add_argument("--verify", action="store_true")
    run(parser.parse_args())


if __name__ == "__main__":
    main()
