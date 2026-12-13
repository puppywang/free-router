"""Compare an independently reviewed cold route to fixed-layout controls and an editor readback."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from pathlib import Path

from free_router.copper import CopperGraph, connectivity_report
from free_router.dsn import read_dsn
from free_router.io_easyeda import load_workdir
from free_router.layout_relief import source_text
from free_router.native_patch import source_tracks
from free_router.plane_feedback import calibrate, profile
from free_router.si import run_si

from .audit_pair_trial import digest, read, require, verify_files


def distances(board, feedback):
    """Use an independent clamped projection on each finite straight segment."""
    ground = feedback["net"]
    gap = feedback["clearance_mil"]
    vias = [v for v in board.vias if v.net != ground]
    lands = [
        min(math.hypot(g.x - v.x, g.y - v.y) - (g.d + v.d) / 2 - gap for v in vias)
        for g in board.vias
        if g.net == ground
    ]
    closest = {}
    hits = Counter()
    edge_hits = Counter()
    names = {d[k]: d["name"] for d in board.diff_pairs for k in ("p", "n")}
    for s in board.segs:
        if s.net not in names:
            continue
        name = names[s.net]
        x, y = s.x2 - s.x1, s.y2 - s.y1
        length2 = x * x + y * y
        require(s.arc < 0 and length2 > 0, "Need nonempty straight segments")
        for v in vias:
            if v.net == s.net:
                continue
            a, b = v.x - s.x1, v.y - s.y1
            u = min(1, max(0, (a * x + b * y) / length2))
            margin = math.hypot(a - u * x, b - u * y) - v.d / 2 - gap
            edge = margin - s.w / 2
            if margin < -1e-7:
                hits[name] += 1
            if edge < -1e-7:
                edge_hits[name] += 1
            if name not in closest or edge < closest[name]["edge_mil"]:
                closest[name] = {
                    "edge_mil": edge,
                    "center_mil": margin,
                    "net": s.net,
                    "via_net": v.net,
                    "via_at": [v.x, v.y],
                }
    return {
        "ground_count": len(lands),
        "ground_conflicts": sum(m < -1e-7 for m in lands),
        "ground_margin_mil": min(lands),
        "centerline_conflicts": hits,
        "edge_conflicts": edge_hits,
        "edge_margin_mil": min(r["edge_mil"] for r in closest.values()),
        "by_pair": closest,
    }


def measure(b, feedback):
    require(
        not any(connectivity_report(b, CopperGraph(b)).values()),
        "Incomplete comparison board",
    )
    require(
        all([v.d, v.drill] == feedback["via_size_mil"] for v in b.vias),
        "Mixed via sizes",
    )
    probes = []
    for cell in (2.5, 2, 1, 0.5):
        si = run_si(
            b, {"si_plane_clear_mil": feedback["clearance_mil"], "si_cell_mil": cell}
        )
        probes.append(
            {
                "grid_mil": cell,
                "issues": [[r["kind"], r["nets"]] for r in si["issues"]],
                "returns": len(si["return_paths"]),
                "missing": si["metrics"]["si_return_missing"],
                "max_return_mil": max(
                    (r["nearest_mil"] for r in si["return_paths"]), default=None
                ),
                "unpaired_vias": si["metrics"]["si_diff_unpaired_vias"],
                "uncoupled_mid_mm": si["metrics"]["si_diff_uncoupled_mid_mm"],
            }
        )
    return {
        "copper_sha256": digest(b.source["tracks"]),
        "nets": len(b.nets()),
        "vias": len(b.vias),
        "lines": len(b.segs),
        "length_mm": sum(s.length for s in b.segs) * 0.0254,
        "raster": probes,
        **distances(b, feedback),
    }


def rounding_sensitivity(board, cfg):
    """Simulate decimal mil exports without changing the authoritative copper."""
    from dataclasses import replace

    guard = cfg["guard_mil"] - cfg["clearance_mil"]
    rows = []

    def rounded(item, names, digits):
        return replace(
            item, **{key: round(getattr(item, key), digits) for key in names}
        )

    for precision in (4, 3, 2):
        trial = replace(
            board,
            segs=[rounded(s, ("x1", "y1", "x2", "y2"), precision) for s in board.segs],
            vias=[rounded(v, ("x", "y"), precision) for v in board.vias],
        )
        result = distances(trial, cfg)
        land, edge = result["ground_margin_mil"], result["edge_margin_mil"]
        rows.append(
            {
                "decimal_places_mil": precision,
                "ground_margin_mil": land,
                "edge_margin_mil": edge,
                "full_width_guard_met": min(land, edge) >= guard - 1e-7,
            }
        )
    return rows


def placement_check(editor, candidate):
    """Compare component origins and exact DSN contacts, including repeated shell pads."""
    before, after = editor.comps, candidate.comps
    require(before.keys() == after.keys(), "Component set changed")
    moved = []
    for ref, a in sorted(before.items()):
        b = after[ref]
        require(a.fp == b.fp, "Footprint changed on " + ref)
        if (
            a.side != b.side
            or abs(math.remainder(a.rot - b.rot, 360)) > 1e-7
            or math.dist((a.x, a.y), (b.x, b.y)) > 1e-7
        ):
            moved.append(ref)

    def pins(board):
        dx, dy = board.source["dsn_to_board_offset"]
        dsn = read_dsn(source_text(board))
        return Counter(
            (p["ref"], p["pin"], p["net"], round(p["x"] + dx, 5), round(p["y"] + dy, 5))
            for p in dsn["pins"]
        )

    old, new = pins(editor), pins(candidate)
    require(old and old.total() == new.total(), "DSN contact count changed")
    return {
        "components": len(before),
        "moved": moved,
        "matching_contacts": (old & new).total(),
        "dsn_contacts": old.total(),
        "same_outline": editor.outline == candidate.outline,
    }


def reinforced_check(parent, folder, review, cfg):
    """Bind one additive edit to the cold proof, then read the frozen result independently."""
    from free_router.freeze import checked_reports
    from free_router.plane_feedback import review as plane_review
    from free_router.return_refit import no_regression

    job = read(folder / "report.json")
    require(
        job["accepted"] and job["schema"] == "reinforce-returns/v1", "Wrong post-pass"
    )
    verify_files(job["inputs"])
    verify_files(job["outputs"], folder)
    require(
        job["inputs"].get(str((parent / "tracks.json").resolve())) == review["sha256"],
        "Different parent tracks",
    )
    for name, sha in job["outputs"].items():
        require(digest(folder / "trial" / name) == sha, "Changed frozen snapshot")
        if name != "tracks.json":
            require(digest(parent / name) == sha, "Non-copper change")
    frozen = checked_reports(folder / "physical", folder / "trial")
    require(
        set(frozen) == {"raw", "registered", "bodies"}
        and not any(r["violations"] or r["unconnectedItems"] for r in frozen.values())
        and digest(folder / "physical/report.json")
        == job["physical"]["manifest_sha256"],
        "Reinforced DRC failed",
    )
    original = read(parent / "tracks.json")
    copper = read(folder / "tracks.json")
    via = job["plan"]["groups"][0]["via"]
    require(
        via["net"] == cfg["net"]
        and copper
        == {
            **original,
            "vias": [
                *original["vias"],
                [via[k] for k in ("net", "x", "y", "d", "drill")],
            ],
        },
        "Expected a single appended stitch",
    )
    board = load_workdir(folder)
    old, new = run_si(load_workdir(parent)), run_si(board)
    target = job["plan"]["stats"]["target_mil"]
    require(
        no_regression(old, new)
        and not new["issues"]
        and max(p["nearest_mil"] for p in new["return_paths"])
        <= target
        < max(p["nearest_mil"] for p in old["return_paths"]),
        "Return distance mismatch",
    )
    proof = plane_review(board, cfg)
    require(proof["passed"], "Post-pass clearance")
    # Signal copper and layout are byte-identical. Reuse only the unchanged
    # pair lengths and recompute everything affected by the added ground via.
    view = {
        "sha256": digest(folder / "tracks.json"),
        "pairs": review["pairs"],
        "branches": review["branches"],
        "channels": review["channels"],
        "returns": new["return_paths"],
        "plane_feedback": {"profile": cfg, **proof},
        "freerouting": {mode: {"unconnected": [], "violations": {}} for mode in frozen},
    }
    return board, view


def compare(folder, review, control, live, *, reinforced=None, view=None):
    report = read(folder / "report.json")
    verify_files(report["inputs"])
    verify_files(report["outputs"], folder)
    data = read(review)
    require(
        report["accepted"] and data["sha256"] == digest(folder / "tracks.json"),
        "Unreviewed copper",
    )
    q = load_workdir(folder)
    before = load_workdir(control)
    editor = load_workdir(live)
    require(
        read(before.source["board"]) == read(q.source["board"])
        and before.outline == q.outline,
        "Layout changed",
    )
    cfg = q.source["plane_feedback"]
    proof = report["plane_feedback"]
    path = Path(proof["source"])
    require(
        digest(path) == cfg["source_sha256"] == report["inputs"][str(path)],
        "Unbound calibration",
    )
    source = path.read_text(encoding="utf-8-sig")
    evidence = calibrate(
        q,
        read(q.source["board"]),
        source,
        cfg["via_size_mil"],
        full_width=cfg.get("full_width", False),
    )
    evidence["source_sha256"] = digest(path)
    require(
        profile(evidence) == cfg == data["plane_feedback"]["profile"],
        "Calibration mismatch",
    )
    saved = source_tracks(source)
    copper = read(editor.source["tracks"])
    for key, rows in (("VIA", "vias"), ("LINE", "lines")):
        require(
            Counter(row for _, row, _ in saved[key])
            == Counter(map(tuple, copper[rows])),
            "Wrong editor copper",
        )
    if reinforced:
        q, proof_view = reinforced_check(folder, reinforced, data, cfg)
    result = measure(q, cfg)
    extra = cfg["guard_mil"] - cfg["clearance_mil"]
    require(
        result["ground_margin_mil"] >= extra - 1e-7
        and not result["centerline_conflicts"],
        "Guard violation",
    )
    if cfg.get("full_width"):
        require(result["edge_margin_mil"] >= extra - 1e-7, "Edge guard violation")
    if view:
        from .trial_view import geometry, payload, render

        page = geometry(reinforced, proof_view) if reinforced else payload(folder, data)
        render({"after": page}, view)
    return {
        "schema": "plane-comparison/v1",
        "cold_sha256": data["sha256"],
        "source_sha256": cfg["source_sha256"],
        "placement_vs_editor": placement_check(editor, q),
        "clearance_mil": cfg["clearance_mil"],
        "source_partial_annuli": {
            k: len(r["partial_annuli"]) for k, r in evidence["contacts"].items()
        },
        "editor": measure(editor, cfg),
        "control": measure(before, cfg),
        "candidate": result,
        "rounded_candidate": rounding_sensitivity(q, cfg),
        "scope": "Via antipads on a single ground net. Only the editor input has actual repoured contours.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("routed", "review", "control", "live", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--reinforced", type=Path)
    parser.add_argument("--view", type=Path)
    args = parser.parse_args()
    record = compare(
        args.routed,
        args.review,
        args.control,
        args.live,
        reinforced=args.reinforced,
        view=args.view,
    )
    with args.out.open("x", encoding="utf8") as f:
        json.dump(record, f, indent=2, allow_nan=False)
    for key in ("editor", "control", "candidate"):
        row = record[key]
        print(
            key,
            row["ground_conflicts"],
            row["centerline_conflicts"],
            row["edge_conflicts"],
            row["edge_margin_mil"],
            [len(r["issues"]) for r in row["raster"]],
        )


if __name__ == "__main__":
    main()
