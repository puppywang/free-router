"""Write a local comparison for one or more independently replayed paired fits."""

import argparse
import json
from pathlib import Path

from free_router.link_job import require
from free_router.refine import pair_nets

from .parallel_trial import _layers, baseline, inspect


def _windows(board, dp):
    """Locate each mutual span on the positive leg."""
    pitch = dp["width_mil"] + dp["gap_mil"]
    negative = [s for s in board.segs if s.net == dp["n"]]
    for s in board.segs:
        if s.net != dp["p"]:
            continue
        dx, dy = (s.x2 - s.x1) / s.length, (s.y2 - s.y1) / s.length
        for t in negative:
            a, b = t.x1 - s.x1, t.y1 - s.y1
            if t.layer != s.layer or abs(dx * (t.y2 - t.y1) - dy * (t.x2 - t.x1)) > 2e-5:
                continue
            distance = dx * b - dy * a
            if abs(abs(distance) - pitch) > 0.5:
                continue
            left, right = sorted((dx * a + dy * b, dx * (t.x2 - s.x1) + dy * (t.y2 - s.y1)))
            lo, hi = max(0, left), min(right, s.length)
            if hi <= lo:
                continue
            x, y = s.x1 - dy * distance / 2, s.y1 + dx * distance / 2
            yield [s.layer, x + lo * dx, y + lo * dy, x + hi * dx, y + hi * dy, hi - lo]


def case(title, src, out):
    report = inspect(src, out)
    return geometry(title, src.board, _layers(src, out), report)


def geometry(title, before, after, report):
    audit = report["audit"]
    pairs = {d["name"]: d for d in before.diff_pairs}
    rows = []
    for item in report["plan"]["groups"]:
        d = pairs[item["pair"]]
        spans = [list(_windows(b, d)) for b in (before, after)]
        lengths = audit["parallel_mm"][item["pair"]]
        for group, mm in zip(spans, lengths, strict=True):
            require(abs(sum(v[-1] for v in group) * 0.0254 - mm) < 1e-6, "Unverified overlay")
        rows.append(
            {
                "net": pair_nets(d),
                "name": item["pair"],
                "pitch": d["width_mil"] + d["gap_mil"],
                "windows": spans,
                "ids": item["segments"],
                "lengths": lengths,
                "details": [item["before"], item["after"]],
            }
        )
    rows.sort(key=lambda r: r["lengths"][0] - r["lengths"][1])
    return {
        "title": title,
        "rows": rows,
        "layers": len(before.layers),
        "bounds": before.outline,
        "audit": {
            k: audit[k]
            for k in ("nets", "vias", "spans", "changed_segments", "gain_mm", "max_span_change_mm")
        },
        "original": report["parent"]["tracks.json"],
        "sha": report["outputs"]["tracks.json"],
        "guards": report["physical"].get("guard_pin_pairs"),
        "vias": [[v.net, v.x, v.y, v.d, v.drill] for v in before.vias],
        "pads": [[p.net, g.layer, g.points, g.radius] for p in before.pads for g in p.geometry],
        "wires": [[[s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w] for s in b.segs] for b in (before, after)],
    }


def render(rows, out):
    page = Path(__file__).with_name("parallel-view.html").read_text(encoding="utf8")
    text = json.dumps(rows, separators=(",", ":"), ensure_ascii=True, allow_nan=False).replace("<", r"\u003c")
    with out.open("x", encoding="utf8") as f:
        f.write(page.replace("/*DATA*/null", text))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case", action="append", nargs=3, metavar=("TITLE", "INPUT", "RESULT"), required=True
    )
    for key in ("router", "layer-z", "prep", "out"):
        parser.add_argument("--" + key, type=Path, required=key in ("router", "out"))
    args = parser.parse_args()
    rows = []
    for title, source, path in args.case:
        src = baseline(Path(source), args.router, args.prep, args.layer_z)
        rows.append(case(title, src, Path(path)))
        print(title, rows[-1]["audit"], flush=True)
    render(rows, args.out)


if __name__ == "__main__":
    main()
