"""Command line: `free-router analyze ...` / `free-router diff ...` / `free-router bench ...`."""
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


def _kv(items):
    out = {}
    for s in items or []:
        k, _, v = s.partition("=")
        if not k or not _:
            raise SystemExit(f"error: expected key=value, got {s!r}")
        out[k.strip()] = v.strip()
    return out


def cmd_bench(a) -> int:
    from . import bench
    if a.bench_cmd == "compare":
        before, after = bench.read_results(a.before), bench.read_results(a.after)
        print(bench.summary_md(after, before))
        return 0
    cfg = bench.load_cases(a.cases)
    only = set(a.only) if a.only else None
    if a.bench_cmd == "calib":
        from . import calib
        if a.rescore:
            out = a.rescore
            print(f"calib rescore {out}{' (re-estimating)' if a.reestimate else ''}", flush=True)
            doc = calib.rescore(out, a.reestimate)
        else:
            out = a.out or os.path.join("runs", "calib-" + time.strftime("%Y%m%d-%H%M%S"))
            print(f"calib -> {out}", flush=True)
            doc = calib.run(cfg, out, only, a.seeds, a.jobs, _kv(a.set) or None, a.variant_seed,
                            lambda s: print("  " + s, flush=True))
        md = calib.summary_md(doc)
        with open(os.path.join(out, "calib.md"), "w", encoding="utf-8") as f:
            f.write(md)
        print()
        print(md)
        return 0
    if a.bench_cmd == "sweep":
        grid = bench.parse_grid(a.grid)
        opts = {k: v for k, v in {"planes": a.planes, "passes": a.passes, "timeout_s": a.timeout,
                                  "params": _kv(a.set) or None}.items() if v is not None}
        out = a.out or os.path.join("runs", "sweep-" + time.strftime("%Y%m%d-%H%M%S"))
        n = len(bench.combos(grid, a.mode))
        print(f"sweep -> {out}: {n} combinations", flush=True)

        def prog(params, r):
            s = f"score {r['score']}" if "score" in r else f"ERROR {r.get('error')}"
            print(f"  {bench.combo_tag(params)} {r['name']}: {s}", flush=True)

        sw = bench.sweep(cfg, out, grid, only, opts, a.jobs, a.mode, prog)
        md = bench.sweep_md(sw)
        with open(os.path.join(out, "sweep.md"), "w", encoding="utf-8") as f:
            f.write(md)
        print()
        print(md)
        return 0
    if a.bench_cmd == "freeze":
        for r in bench.freeze(cfg, only, a.force):
            print(f"{r['name']}: {r['status']}" + (f" -> {r['dir']}" if r.get("dir") else ""))
        return 0
    opts = {k: v for k, v in {"planes": a.planes, "passes": a.passes, "timeout_s": a.timeout,
                              "optimize": a.optimize or None, "params": _kv(a.set) or None}.items() if v is not None}
    out = a.out or os.path.join("runs", "bench-" + time.strftime("%Y%m%d-%H%M%S"))

    def progress(r):
        if "error" in r:
            print(f"  {r['name']}: ERROR {r['error']}", flush=True)
        else:
            f = bench.flat(r)
            print(f"  {r['name']}: score {r['score']}  gate {'ok' if r['gate'] else 'FAIL'}  unrouted {f['unrouted']}  "
                  f"vias {f['vias_signal']}+{f['vias_plane_fanout']}  {f['total_mm']} mm  {f['seconds']} s", flush=True)

    print(f"bench -> {out}", flush=True)
    doc = bench.run(cfg, out, only, opts, a.jobs, progress)
    base = bench.read_results(a.baseline) if a.baseline else None
    md = bench.summary_md(doc, base)
    with open(os.path.join(out, "summary.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print()
    print(md)
    return 0 if doc["total"]["errors"] == 0 else 1


def cmd_score(a) -> int:
    """Score one autorouter session (as bench does), e.g. to pick the best of several routing runs."""
    from . import bench
    f = find_inputs(a.work) if a.work else {"board": None, "floorplan": None, "dsn": None, "sch": None}
    for k in ("board", "floorplan", "dsn", "sch"):
        v = getattr(a, k)
        if v:
            f[k] = None if v == "none" else v
    if not f["board"]:
        print("error: board.json not found (use --work or --board)", file=sys.stderr)
        return 2
    router = {"incomplete": None, "violations": None}
    if a.router_log:
        with open(a.router_log, encoding="utf-8", errors="replace") as fh:
            router = bench.parse_router_log(fh.read())
    m = bench.metrics_for(f["board"], f["floorplan"], f["sch"], a.ses, f["dsn"])
    s = bench.score(router, m)
    if a.router_log is None:  # no router report: gate on our own connectivity only
        s["gate"] = (m.get("unrouted") or 0) == 0
    out = {"ses": a.ses, "router": router, "metrics": m, **s,
           "score_route": round(s["score"] - s["parts"]["diff"], 1), "weights": bench.WEIGHTS}
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _layout_source(a):
    """--case (frozen bench fixture) or --work (live pcb-flow dir) -> (cases cfg, input files, router case)."""
    from . import bench, optimize
    if bool(a.case) == bool(a.work):
        raise SystemExit("error: give exactly one of --case or --work")
    if a.case:
        cfg = bench.load_cases(a.cases)
        case = next((c for c in cfg["cases"] if c["name"] == a.case), None)
        if case is None:
            raise SystemExit(f"error: case {a.case} not in {a.cases}")
        d = os.path.join(cfg["fixtures"], a.case)
        files = {"board": os.path.join(d, "board.json"), "floorplan": os.path.join(d, "floorplan.json"),
                 "dsn": os.path.join(d, "route_raw.dsn"), "sch": os.path.join(d, "sch.json")}
        files = {k: v for k, v in files.items() if os.path.isfile(v)}
        return cfg, files, case
    prep = a.dsn_prep or os.environ.get("EASYEDA_DSN_PREP")
    if not prep:
        raise SystemExit("error: --work needs --dsn-prep (easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py) "
                         "or EASYEDA_DSN_PREP")
    files = optimize.work_files(a.work)
    if a.dsn:
        files["dsn"] = a.dsn
    if not files.get("board") or not files.get("dsn"):
        raise SystemExit(f"error: {a.work}: board.json or route_raw.dsn not found")
    # route like the MCP does for this board: its floorplan's router settings on top of the bench defaults
    spec = _read_json(files["floorplan"]) if files.get("floorplan") else {}
    case = {"params": {k: str(v) for k, v in (spec.get("router_params") or {}).items()}}
    return {"dsn_prep": os.path.abspath(prep), "_base": os.getcwd()}, files, case


def cmd_optimize(a) -> int:
    from . import optimize
    cfg, files, case = _layout_source(a)
    say = lambda s: print("  " + s, flush=True)  # noqa: E731
    if a.cmd == "verify":
        sets = {}
        for p in a.moves:
            mv = _read_json(p)
            mv = mv.get("moves", mv) if isinstance(mv, dict) else mv
            sets[os.path.splitext(os.path.basename(p))[0]] = mv
        out = a.out or os.path.join("runs", "verify-" + time.strftime("%Y%m%d-%H%M%S"))
        print(f"verify -> {out}", flush=True)
        doc = optimize.verify(cfg, files, sets, out, a.seeds, a.jobs, a.tie, case, _kv(a.set) or None, say)
    else:
        opts = {"iters": a.iters, "chains": a.chains, "finalists": a.finalists, "min_gain": a.min_gain,
                "max_moves": a.max_moves, "seeds": a.seeds, "jobs": a.jobs, "tie": a.tie,
                "with_bundle": not a.no_bundle, "move_connectors": a.move_connectors,
                "move_ui": a.move_ui, "lock": a.lock or []}
        out = a.out or os.path.join("runs", "optimize-" + time.strftime("%Y%m%d-%H%M%S"))
        print(f"optimize -> {out}", flush=True)
        doc = optimize.run(cfg, files, out, opts, case, _kv(a.set) or None, say)
    md = optimize.summary_md(doc)
    with open(os.path.join(out, "summary.md"), "w", encoding="utf-8", newline="\n") as f:
        f.write(md)
    print()
    print(md)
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

    sc = sub.add_parser("score", help="score one autorouter session (.ses) like bench does")
    sc.add_argument("--ses", required=True)
    sc.add_argument("--work", help="pcb-flow work dir (board.json, floorplan.json, route.dsn, sch.json)")
    sc.add_argument("--board")
    sc.add_argument("--floorplan")
    sc.add_argument("--dsn", help="the DSN that was routed (exact pads), or 'none'")
    sc.add_argument("--sch")
    sc.add_argument("--router-log", help="Freerouting log: unrouted / new clearance violations for the gate")
    sc.add_argument("--json", action="store_true", help="one-line JSON")
    sc.set_defaults(fn=cmd_score)

    bn = sub.add_parser("bench", help="route a fixed set of boards headless and score the results")
    bsub = bn.add_subparsers(dest="bench_cmd", required=True)
    for name, hlp in (("freeze", "copy each case's live inputs into the fixtures dir"),
                      ("run", "prepare, route and score every case")):
        p = bsub.add_parser(name, help=hlp)
        p.add_argument("--cases", default=os.path.join("bench", "cases.local.json"))
        p.add_argument("--only", nargs="+", help="case names")
        if name == "freeze":
            p.add_argument("--force", action="store_true", help="refresh fixtures that already exist")
        else:
            p.add_argument("--out", help="output dir (default runs/bench-<timestamp>)")
            p.add_argument("--baseline", help="earlier bench output dir to compare against")
            p.add_argument("--planes", choices=("solid", "shared", "off"), help="override dsn_planes for every case")
            p.add_argument("--passes", type=int)
            p.add_argument("--timeout", type=int, help="seconds per case (router budget is 5 s less)")
            p.add_argument("--optimize", action="store_true", help="run Freerouting's optimizer (slow)")
            p.add_argument("--set", action="append", metavar="KEY=VALUE",
                           help="Freerouting router setting, passed as --router.KEY=VALUE (e.g. scoring.via_costs=30)")
            p.add_argument("--jobs", type=int, default=1, help="cases routed in parallel")
        p.set_defaults(fn=cmd_bench)
    p = bsub.add_parser("sweep", help="route every case under every combination of router settings")
    p.add_argument("--cases", default=os.path.join("bench", "cases.local.json"))
    p.add_argument("--only", nargs="+", help="case names")
    p.add_argument("--grid", action="append", required=True, metavar="KEY=V1,V2,...",
                   help="router setting and the values to try, e.g. scoring.via_costs=25,50,100")
    p.add_argument("--mode", choices=("product", "axes"), default="product",
                   help="product = every combination; axes = vary one setting at a time around the first values")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="fixed router setting for every run")
    p.add_argument("--planes", choices=("solid", "shared", "off"))
    p.add_argument("--passes", type=int)
    p.add_argument("--timeout", type=int)
    p.add_argument("--jobs", type=int, default=4, help="routes in parallel")
    p.add_argument("--out")
    p.set_defaults(fn=cmd_bench)
    p = bsub.add_parser("calib", help="rank placement variants by the global router and by Freerouting; correlate")
    p.add_argument("--cases", default=os.path.join("bench", "cases.local.json"))
    p.add_argument("--only", nargs="+", help="case names")
    p.add_argument("--seeds", type=int, default=4, help="routing-order seeds per variant (results are averaged)")
    p.add_argument("--variant-seed", type=int, default=0, help="seed of the random placement variants")
    p.add_argument("--set", action="append", metavar="KEY=VALUE", help="extra Freerouting router setting")
    p.add_argument("--jobs", type=int, default=8, help="routes in parallel")
    p.add_argument("--out")
    p.add_argument("--rescore", metavar="DIR", help="score the saved sessions of an earlier calib run again (no routing)")
    p.add_argument("--reestimate", action="store_true", help="with --rescore: also re-run the global-router estimates")
    p.set_defaults(fn=cmd_bench)
    p = bsub.add_parser("compare", help="compare two bench outputs")
    p.add_argument("before")
    p.add_argument("after")
    p.set_defaults(fn=cmd_bench)

    for name, hlp in (("optimize", "search better placements, screen them, verify the best with Freerouting"),
                      ("verify", "route the base layout and given move sets with Freerouting (several seeds), compare")):
        p = sub.add_parser(name, help=hlp)
        p.add_argument("--case", help="bench case name (frozen fixture from --cases)")
        p.add_argument("--cases", default=os.path.join("bench", "cases.local.json"))
        p.add_argument("--work", help="pcb-flow work dir (board.json, floorplan.json, route_raw.dsn, sch.json)")
        p.add_argument("--dsn-prep", help="dsn_prep.py of the MCP (with --work; or EASYEDA_DSN_PREP)")
        p.add_argument("--dsn", help="raw DSN export of the layout (with --work; default <work>/route_raw.dsn)")
        p.add_argument("--seeds", type=int, default=4, help="routing-order seeds per routed layout")
        p.add_argument("--jobs", type=int, default=8, help="Freerouting runs in parallel")
        p.add_argument("--tie", type=float, default=5.0, help="routed-score difference treated as noise")
        p.add_argument("--set", action="append", metavar="KEY=VALUE", help="extra Freerouting router setting")
        p.add_argument("--out")
        if name == "verify":
            p.add_argument("--moves", nargs="+", required=True,
                           help="JSON move lists [{ref, x, y, rot}] (or {\"moves\": [...]}), one candidate per file")
        else:
            p.add_argument("--iters", type=int, default=4000, help="annealing steps per chain")
            p.add_argument("--chains", type=int, default=8, help="independent search chains (processes)")
            p.add_argument("--finalists", type=int, default=2,
                           help="candidates of each search kind (free / move-limited) verified with Freerouting")
            p.add_argument("--max-moves", type=int, default=8,
                           help="move limit of half the chains (0: all chains unlimited)")
            p.add_argument("--min-gain", type=float, default=3.0,
                           help="estimate gain a search candidate needs before it is routed")
            p.add_argument("--no-bundle", action="store_true", help="do not verify the analyser's own move bundle")
            p.add_argument("--move-connectors", action="store_true", help="let the search move connectors")
            p.add_argument("--move-ui", action="store_true", help="let the search move keys, LEDs, holes, test points")
            p.add_argument("--lock", nargs="+", help="parts the search must not move (also floorplan optimize.lock)")
        p.set_defaults(fn=cmd_optimize)

    a = ap.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
