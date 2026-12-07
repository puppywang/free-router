"""Command line: `free-router analyze ...` / `free-router diff ...`."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from .analyze import analyze
from .io_easyeda import find_inputs, load_board
from .placement import with_moves
from .render import render
from .report import diff_md, diff_reports, write_report


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def cmd_analyze(a) -> int:
    f = find_inputs(a.work) if a.work else {"board": None, "tracks": None, "floorplan": None, "dsn": None, "sch": None}
    for k in ("board", "tracks", "floorplan", "dsn", "sch"):
        v = getattr(a, k)
        if v:
            f[k] = None if v == "none" else v
    if a.preroute:
        f["tracks"] = None
    if not f["board"]:
        print("error: board.json not found (use --work or --board)", file=sys.stderr)
        return 2
    cfg = _read_json(a.config) if a.config else {}
    if a.no_whatif:
        cfg["whatif"] = False
    if a.engine:
        cfg["engine"] = a.engine
    board = load_board(f["board"], f["tracks"], f["floorplan"], f["dsn"], f["sch"])
    if a.moves:
        mv = _read_json(a.moves)
        mv = mv.get("moves", mv) if isinstance(mv, dict) else mv
        unknown = [m["ref"] for m in mv if m["ref"] not in board.comps]
        if unknown:
            print(f"error: unknown refs in moves: {unknown}", file=sys.stderr)
            return 2
        board = with_moves(board, mv)  # copper is dropped: the result is a pre-route analysis
        board.source = {**board.source, "moves": a.moves}
    rep = analyze(board, cfg)
    out = a.out or os.path.join("runs", time.strftime("%Y%m%d-%H%M%S"))
    paths = write_report(rep, out, a.top)
    if not a.no_render:
        paths["overlay"] = render(board, rep, os.path.join(out, "overlay.png"), heat="auto", top_issues=a.top)
        if board.routed:
            paths["rudy"] = render(board, rep, os.path.join(out, "rudy.png"), heat="rudy", top_issues=a.top,
                                   show_tracks=False)
            if rep["_maps"].get("global") is not None:
                paths["global"] = render(board, rep, os.path.join(out, "global.png"), heat="global",
                                         top_issues=a.top, show_tracks=False)
    m = rep["metrics"]
    brief = {"out": out, "files": paths, "issues": len(rep["issues"]), "rules": len(rep["rules_proposed"]),
             "placement": m["placement"], "global_route": m.get("global_route"), "routing": m["routing"],
             "semantic": m["semantic"],
             "top": [f"{i['id']} {i['kind']} {i['severity']}" for i in rep["issues"][:a.top]],
             "bundle": {k: rep["bundle"].get(k) for k in ("moves", "gain", "legal")},
             "suggested_moves": len(rep["suggested_moves"]), "schematic": bool(board.sch)}
    if a.json:
        print(json.dumps(brief, ensure_ascii=False, default=str))
    else:
        with open(paths["summary"], encoding="utf-8") as fh:
            print(fh.read())
        print(f"\n[written] {json.dumps(paths, ensure_ascii=False)}")
    return 0


def cmd_diff(a) -> int:
    ra = _read_json(os.path.join(a.before, "report.json") if os.path.isdir(a.before) else a.before)
    rb = _read_json(os.path.join(a.after, "report.json") if os.path.isdir(a.after) else a.after)
    dd = diff_reports(ra, rb)
    if a.json:
        print(json.dumps(dd, ensure_ascii=False))
    else:
        print(diff_md(dd))
    return 0


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="free-router", description="Routability analysis with placement feedback.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    an = sub.add_parser("analyze", help="analyse a placed (optionally routed) board")
    an.add_argument("--work", help="pcb-flow work dir (holds floorplan.json and work/board.json ...)")
    an.add_argument("--board")
    an.add_argument("--tracks", help="tracks.json, a Specctra session (.ses) from the autorouter, or 'none'")
    an.add_argument("--floorplan")
    an.add_argument("--dsn", help="Specctra DSN for exact pads, or 'none'")
    an.add_argument("--sch", help="schematic parts snapshot (values, decap ownership), or 'none'")
    an.add_argument("--preroute", action="store_true", help="ignore tracks: placement-only analysis")
    an.add_argument("--moves", help="JSON list of {ref, x?, y?, rot?} applied before analysis (implies --preroute)")
    an.add_argument("--config", help="JSON with analyser thresholds (see analyze.DEFAULTS)")
    an.add_argument("--out", help="output directory (default runs/<timestamp>)")
    an.add_argument("--top", type=int, default=12)
    an.add_argument("--no-render", action="store_true")
    an.add_argument("--no-whatif", action="store_true", help="skip what-if move evaluation (faster)")
    an.add_argument("--engine", choices=("global", "proxy"),
                    help="global = run the global router (default); proxy = RUDY / air-wire estimates only")
    an.add_argument("--json", action="store_true", help="print a JSON brief instead of the Markdown summary")
    an.set_defaults(fn=cmd_analyze)

    df = sub.add_parser("diff", help="compare two analysis runs")
    df.add_argument("before")
    df.add_argument("after")
    df.add_argument("--json", action="store_true")
    df.set_defaults(fn=cmd_diff)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
