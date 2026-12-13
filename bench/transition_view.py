"""Export an offline, audited paired-transition and return-path comparison."""

import argparse
import json
from itertools import pairwise
from pathlib import Path

from free_router import parallel_fit, turn_check
from free_router.copper import pad_copper_distance
from free_router.link_job import require
from free_router.model import is_gnd
from free_router.refine import pair_nets
from free_router.transition_limits import explain
from free_router.tuning_transfer import launches

from .audit_transition_balance import load, read, verify


def _zones(board, indices):
    """Group the removed copper by connected run for before/after zooms."""
    runs = []
    for index in indices:
        s = board.segs[index]
        pts = {(s.x1, s.y1), (s.x2, s.y2)}
        for other in runs[:]:
            net, layer, near = other
            if (s.net, s.layer) == (net, layer) and pts & near:
                pts.update(near)
                runs.remove(other)
        runs.append((s.net, s.layer, pts))
    return [[n, layer, sorted(pts)] for n, layer, pts in runs]


def _launch_rows(boards, dp):
    def endpoint(board, net, point):
        # A trace can end anywhere within the pad copper. Nominal centres
        # in the floorplan are frequently rounded to a tenth of a mil.
        layers = {
            s.layer
            for s in board.segs
            if s.net == net and point in ((s.x1, s.y1), (s.x2, s.y2))
        }
        contacts = [
            p.key
            for p in board.nets()[net]
            if any(pad_copper_distance(p, layer, *point) == 0 for layer in layers)
        ]
        if len(contacts) != 1:
            raise ValueError("Ambiguous launch pad")
        return contacts[0]

    old, new = (launches(board, dp) for board in boards)
    return [
        {
            "leg": "P" if net == dp["p"] else "N",
            "pad": endpoint(boards[0], net, point),
            "old": old[net, point],
            "new": new[net, point],
        }
        for net, point in sorted(old.keys() & new.keys())
    ]


def _join(reviews):
    """Join only verified consecutive snapshots, not their transient edge indices."""
    merged = reviews[0]
    for review in reviews[1:]:
        require(merged["sha256"] == review["before"], "Discontinuous copper history")
        initial = {(r["net"], tuple(r["at"])): r for r in merged["readings"]}
        readings = []
        for row in review["readings"]:
            old = initial.pop((row["net"], tuple(row["before_at"])), None)
            require(
                old and old["reference"] == row["reference"],
                "Missing reference history",
            )
            readings.append(
                {**row, **{key: old[key] for key in ("before_at", "before", "old_mil")}}
            )
        require(
            not initial and merged["pairs"].keys() == review["pairs"].keys(),
            "Changed pairs or returns",
        )
        merged = {
            **review,
            "readings": readings,
            "before": merged["before"],
            "peak_mm": [merged["peak_mm"][0], review["peak_mm"][1]],
            "pairs": {
                n: [merged["pairs"][n][0], r[1]] for n, r in review["pairs"].items()
            },
        }
    return merged


def _reverse(review):
    """Traverse a verified sibling back to its common parent for a side-by-side view."""
    return {
        "before": review["sha256"],
        "sha256": review["before"],
        "peak_mm": review["peak_mm"][::-1],
        "pairs": {k: v[::-1] for k, v in review["pairs"].items()},
        "readings": [
            {
                **r,
                "before_at": r["at"],
                "at": r["before_at"],
                "before": r["after"],
                "after": r["before"],
                "old_mil": r["new_mil"],
                "new_mil": r["old_mil"],
            }
            for r in review["readings"]
        ],
    }


def _guard_markers(board, config, flag_ids):
    """Locate failing samples of the one-cell margin, without inferring an open circuit."""
    import math

    import numpy as np

    from free_router.si import PlaneMap

    if not flag_ids:
        return []
    raster = PlaneMap(board, config)
    cell = raster.cell
    origin = np.array([raster.x0, raster.y0])
    markers = []
    for i in flag_ids:
        v = board.vias[i]
        radius = v.d / 2 + cell
        extent = math.ceil(radius / cell)
        for a in range(-extent, extent + 1):
            for b in range(-extent, extent + 1):
                if math.hypot(a, b) * cell > radius:
                    continue
                pos = np.array([v.x, v.y]) + cell * np.array([a, b])
                layers = [
                    layer
                    for layer in sorted(board.planes[v.net])
                    if raster.at(layer, *pos) != raster.idx[v.net]
                ]
                if layers:
                    center = origin + (np.floor((pos - origin) / cell) + 0.5) * cell
                    markers.append(
                        {
                            "via": i,
                            "center": center.tolist(),
                            "size": cell,
                            "layers": layers,
                        }
                    )
    return markers


def geometry(
    source,
    dest,
    routed,
    z,
    series,
    *,
    through=(),
    alternate=None,
    alternate_source=None,
    alternate_through=(),
    with_comparison=False,
):
    require(
        alternate is not None or (not alternate_through and alternate_source is None),
        "Missing alternate endpoint",
    )
    if alternate_source is not None:
        from .verify_transition_pipeline import checkpoint

        require(
            read(source / "report.json")["schema"]
            == read(alternate_source / "report.json")["schema"]
            and checkpoint(source) == checkpoint(alternate_source),
            "Different common inputs",
        )
    chain = [source, *through, dest]
    reviews = [verify(a, b, routed, z, series) for a, b in pairwise(chain)]
    if alternate is not None:
        other = [alternate_source or source, *alternate_through, alternate]
        history = _join([verify(a, b, routed, z, series) for a, b in pairwise(other)])
        reviews.insert(0, _reverse(history))
    review = _join(reviews)
    report = read(dest / "report.json")
    boards = [load(d, report["reference_gap"]) for d in (alternate or source, dest)]
    before = boards[0]
    comparison = None
    if with_comparison:
        from . import transition_comparison

        comparison = transition_comparison.compare(boards, review)
    markers = None
    if report["schema"] == "pareto-fit/v1" and not alternate:
        from free_router.si import run_si

        first = read(chain[1] / "report.json")["audit"].get("plane_guard")
        if first:
            markers = [
                _guard_markers(board, run_si(board)["config"], flags)
                for board, flags in zip(
                    boards,
                    (first["before"], report["audit"]["plane_guard"]["after"]),
                    strict=True,
                )
            ]
    plan = report["plan"]
    limits = explain(
        boards[1],
        read(z),
        locked=plan["locked"],
        reach=plan["reach_mil"],
        move_stitches=plan.get("move_stitches", False),
    )
    pairs = {d["name"]: d for d in before.diff_pairs}
    groups = {g["pair"]: g for g in report["plan"]["groups"]}
    stats = {
        k: report["audit"][k]
        for k in ("nets", "vias", "parallel_gain_mm", "moved_ground", "moved_signal")
    }
    if through or alternate is not None:
        moved = [v for v, w in zip(before.vias, boards[1].vias, strict=True) if v != w]
        stats["moved_ground"] = sum(is_gnd(v.net) for v in moved)
        stats["moved_signal"] = len(moved) - stats["moved_ground"]
        stats["parallel_gain_mm"] = 0
        groups = {}
        for n, d in pairs.items():
            indexes = turn_check.edits(*boards, set(pair_nets(d)))
            if indexes["segments"] or indexes["removed"]:
                groups[n] = indexes
                a, b = (parallel_fit.measure(board, d) for board in boards)
                stats["parallel_gain_mm"] += min(
                    b[k]["parallel_mm"] - a[k]["parallel_mm"] for k in ("p", "n")
                )
    joint = report["schema"] == "joint-fit/v1" and alternate is None
    owners = {net: name for name, pair in pairs.items() for net in pair_nets(pair)}
    pads = before.nets()
    rows = []
    for name, samples in review["pairs"].items():
        if not samples[0]["steps"]:
            continue
        nets = pair_nets(pairs[name])
        start = min(set.intersection(*({p.comp for p in pads[n]} for n in nets)))
        ends = [
            [p.key for p in sorted(pads[n], key=lambda p: p.comp != start)]
            for n in nets
        ]
        for b, sample in zip(boards, samples, strict=True):
            for step in sample["steps"]:
                for key in ("p", "n"):
                    index = step[key]
                    site = b.vias[index] if isinstance(index, int) else b.pad(index)
                    step[key + "_xy"] = (site.x, site.y)
        group = groups.get(name, {})
        edits = group.get("segments", [])
        readings = [r for r in review["readings"] if r["net"] in nets]
        shared = []
        gain = 0.0
        if joint:
            shared = [
                dict(other, partner=owners[other["net"]])
                for other in review["readings"]
                if other["net"] not in nets
                and other["net"] in owners
                and any(
                    other[k] == site[k] and other["reference"] == site["reference"]
                    for site in readings
                    for k in ("before", "after")
                )
            ]
        a, b = (parallel_fit.measure(board, pairs[name]) for board in boards)
        lengths = [min(m[k]["parallel_mm"] for k in ("p", "n")) for m in (a, b)]
        gain = min(b[k]["parallel_mm"] - a[k]["parallel_mm"] for k in ("p", "n"))
        rows.append(
            {
                "id": name,
                "nets": nets,
                "ends": ends,
                "steps": samples,
                "readings": readings,
                "shared": shared,
                "parallel_gain_mm": gain,
                "parallel_mm": lengths,
                "return_gain_mil": sum(r["old_mil"] - r["new_mil"] for r in readings),
                "edits": edits,
                "removed": group.get("removed", edits),
                "zones": _zones(before, group.get("removed", [])),
                "counts": [sum(s.net in nets for s in b.segs) for b in boards],
                "launches": _launch_rows(boards, pairs[name]),
                "pitch": pairs[name]["width_mil"] + pairs[name]["gap_mil"],
                "limit": pairs[name]["max_skew_mm"],
                "bounds": limits.get(name),
            }
        )
    rows.sort(key=lambda r: (r["id"] not in groups, -r["steps"][0]["peak_mm"]))
    if joint:
        stats["return_gain_mil"] = sum(
            r["return_gain_mil"] for r in rows if r["id"] in groups
        )
    return {
        "joint": joint,
        "comparison": comparison,
        "guard_markers": markers,
        "rows": rows,
        "alternate": alternate is not None,
        "span": before.outline,
        "box": plan["reach_mil"],
        "layers": before.layers,
        "hashes": [review["before"], review["sha256"]],
        "peaks": review["peak_mm"],
        "gap": review["reference_mil"],
        "stats": stats,
        "history": [[r["sha256"], r["peak_mm"]] for r in reviews],
        "vias": [[[v.net, v.x, v.y, v.d, v.drill] for v in b.vias] for b in boards],
        "pads": [
            [p.net, g.layer, g.points, g.radius]
            for p in before.pads
            for g in p.geometry
        ],
        "lines": [
            [[s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w] for s in b.segs]
            for b in boards
        ],
    }


def render(data, out):
    template = (
        Path(__file__).with_name("transition-view.html").read_text(encoding="utf8")
    )
    encoded = json.dumps(
        data, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).replace("<", r"\u003c")
    with out.open("x", encoding="utf8") as f:
        f.write(template.replace("/*DATA*/null", encoded))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("source", "dest", "routed", "layer-z", "channels", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument(
        "--through",
        action="append",
        default=[],
        type=Path,
        help="intermediate stage in order",
    )
    parser.add_argument(
        "--alternate", type=Path, help="verified sibling export from the same source"
    )
    parser.add_argument(
        "--alternate-source", type=Path, help="identical checkpoint from a second run"
    )
    parser.add_argument(
        "--alternate-through",
        action="append",
        default=[],
        type=Path,
        help="intermediate alternate stage",
    )
    parser.add_argument(
        "--comparison-out",
        type=Path,
        help="write a branch comparison with per-leg metrics",
    )
    a = parser.parse_args()
    data = geometry(
        a.source,
        a.dest,
        a.routed,
        a.layer_z,
        a.channels,
        through=a.through,
        alternate=a.alternate,
        alternate_source=a.alternate_source,
        alternate_through=a.alternate_through,
        with_comparison=bool(a.comparison_out),
    )
    render(data, a.out)
    if a.comparison_out:
        with a.comparison_out.open("x", encoding="utf8") as f:
            json.dump(data["comparison"], f, indent=2, allow_nan=False)
    print(data["peaks"], data["hashes"][1])


if __name__ == "__main__":
    main()
