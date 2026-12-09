"""Command line: `free-router analyze ...` / `diff` / `rules accept|check|gen` / `history record` / `bench ...` / `si`."""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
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
    if a.history:
        cfg["history"] = a.history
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
             "suggested_moves": len(rep["suggested_moves"]), "schematic": bool(board.sch),
             "constraints": {k: rep["constraints"].get(k) for k in ("accepted", "violations", "penalty_mil")},
             "rejected_by_constraint": len(rep["rejected_by_constraint"]), "tabu": len(rep["tabu"])}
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


def _json_indent(text: str):
    """Indent of a JSON file's first nested line (None for a one-line file), to rewrite it in the same style."""
    for line in text.splitlines()[1:]:
        if line.strip():
            n = len(line) - len(line.lstrip(" "))
            return n or None
    return None


def _write_json_atomic(path: str, obj, indent, newline: str = "\n") -> None:
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".fr-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as f:
            json.dump(obj, f, ensure_ascii=False, indent=indent)
            f.write("\n")
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def _rule_brief(r: dict) -> str:
    t = r.get("type")
    if t == "near":
        return f"near {r.get('ref')}→{r.get('pin')} ≤{r.get('max_mil')} mil"
    if t == "orient":
        return f"orient {r.get('ref')} {r.get('allowed')}"
    if t == "keepout":
        return f"keepout {r.get('except_nets_of') or ''} {r.get('rect')}".replace("  ", " ")
    if t == "reserve_channel":
        return f"reserve_channel {r.get('region')} ≥{r.get('min_width_mil')} mil"
    if t == "diff_pair":
        return f"diff_pair {r.get('p')}/{r.get('n')}"
    if t == "plane_fanout":
        return f"plane_fanout {r.get('net')}"
    return str(t)


def cmd_rules_accept(a) -> int:
    """Copy selected proposed rules of a report into floorplan.json "constraints" (with a .bak of the old file)."""
    from . import constraints as cons
    if not a.ids and not a.type:
        print("error: choose rules with --ids and/or --type", file=sys.stderr)
        return 2
    rp = os.path.join(a.report, "report.json") if os.path.isdir(a.report) else a.report
    report = _read_json(rp)
    rules = report.get("rules_proposed", [])
    if a.ids:
        known = {r.get("id") for r in rules}
        unknown = [i for i in a.ids if i not in known]
        if unknown:
            print(f"error: no proposed rule {', '.join(unknown)} in {rp} (ids: {', '.join(sorted(known - {None})) or '-'})",
                  file=sys.stderr)
            return 2
    sel = [r for r in rules if (not a.ids or r.get("id") in a.ids) and (not a.type or r.get("type") in a.type)]
    with open(a.floorplan, encoding="utf-8", newline="") as f:  # keep its line endings
        text = f.read()
    spec = json.loads(text)
    if not isinstance(spec, dict):
        print(f"error: {a.floorplan} is not a JSON object", file=sys.stderr)
        return 2
    existing = spec.get("constraints") or []
    have = cons.load(existing)
    used = {c.get("id") for c in existing if isinstance(c, dict)}
    added, skipped = [], []
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S")
    for r in sel:
        new = {k: v for k, v in r.items() if k not in ("id", "issue")}
        dup = cons.duplicate_of(new, have)
        if dup is not None:
            skipped.append({"rule": r.get("id"), "what": _rule_brief(r), "reason": f"duplicate of {dup['id']}"})
            continue
        warn = []
        if not cons.load([new], warn) or warn:
            skipped.append({"rule": r.get("id"), "what": _rule_brief(r), "reason": "; ".join(warn) or "invalid"})
            continue
        n = 1
        while f"K{n}" in used:
            n += 1
        cid = f"K{n}"
        used.add(cid)
        entry = {"id": cid, **new, "source": {"rule": r.get("id"), "issue": r.get("issue"),
                                              "report_created": report.get("meta", {}).get("created"),
                                              "accepted": stamp}}
        existing.append(entry)
        have += cons.load([entry])
        added.append({"id": cid, "rule": r.get("id"), "what": _rule_brief(r)})
    backup = None
    if added and not a.dry_run:
        backup = a.floorplan + ".bak"
        shutil.copy2(a.floorplan, backup)
        spec["constraints"] = existing  # appended at the end if new; other keys keep their order
        _write_json_atomic(a.floorplan, spec, _json_indent(text), "\r\n" if "\r\n" in text else "\n")
    if a.json:
        print(json.dumps({"floorplan": a.floorplan, "backup": backup, "dry_run": a.dry_run, "selected": len(sel),
                          "added": added, "skipped": skipped}, ensure_ascii=False))
    else:
        print(f"{len(sel)} rule(s) selected from {rp}")
        for x in added:
            print(f"  added   {x['id']} ← {x['rule']}: {x['what']}")
        for x in skipped:
            print(f"  skipped {x['rule']}: {x['what']} ({x['reason']})")
        if added:
            print(f"{'would write' if a.dry_run else 'written'} {a.floorplan}" + (f" (backup {backup})" if backup else ""))
    return 0


def _board_from_args(a):
    """Placement-only board from --work and/or --board/--floorplan/--dsn/--sch."""
    f = find_inputs(a.work) if a.work else {"board": None, "tracks": None, "floorplan": None, "dsn": None, "sch": None}
    for k in ("board", "floorplan", "dsn", "sch"):
        v = getattr(a, k, None)
        if v:
            f[k] = None if v == "none" else v
    if not f["board"]:
        return None, f
    return load_board(f["board"], None, f["floorplan"], f["dsn"], f["sch"]), f


def cmd_rules_check(a) -> int:
    """List the accepted constraints the current (or a what-if) placement violates."""
    from . import constraints as cons
    board, f = _board_from_args(a)
    if board is None:
        print("error: board.json not found (use --work or --board)", file=sys.stderr)
        return 2
    if a.moves:
        mv = _read_json(a.moves)
        mv = mv.get("moves", mv) if isinstance(mv, dict) else mv
        unknown = [m["ref"] for m in mv if m["ref"] not in board.comps]
        if unknown:
            print(f"error: unknown refs in moves: {unknown}", file=sys.stderr)
            return 2
        board = with_moves(board, mv)
    warns: list = []
    cs = cons.load(board, warns)
    idx = cons.index(board, cs, warns)
    vs = idx.check(board)
    out = {"floorplan": f["floorplan"], "constraints": len(cs), "placement": len(idx.constraints),
           "routing_rules": idx.routing, "violations": [
               {"id": v["constraint"]["id"], "type": v["type"], "refs": v["refs"], "amount_mil": v["amount_mil"],
                "detail": v["detail"]} for v in vs],
           "penalty_mil": round(idx.penalty(board), 1), "warnings": warns}
    if a.json:
        print(json.dumps(out, ensure_ascii=False))
        return 0
    print(f"{len(cs)} constraint(s) in {f['floorplan']}: {len(idx.constraints)} placement, {len(idx.routing)} routing; "
          f"{len(vs)} violated, penalty {out['penalty_mil']} mil")
    for v in out["violations"]:
        print(f"  {v['id']} {v['type']}: {v['detail']} [{v['amount_mil']} mil]")
    for w in warns:
        print(f"  warning: {w}")
    return 0


def cmd_history(a) -> int:
    from . import history as hist
    mv = _read_json(a.moves)
    delta = {}
    for k, v in _kv(a.delta).items():
        try:
            delta[k] = float(v)
        except ValueError:
            delta[k] = v
    try:
        e = hist.record(a.history, mv, a.verdict, a.source, **delta)
    except ValueError as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    print(json.dumps(e, ensure_ascii=False) if a.json else
          f"recorded {len(e['moves'])} move(s) as {e['verdict']} ({e['source']}) in {a.history}")
    return 0


def _kv(items):
    out = {}
    for s in items or []:
        k, _, v = s.partition("=")
        if not k or not _:
            raise SystemExit(f"error: expected key=value, got {s!r}")
        out[k.strip()] = v.strip()
    return out


def _critical_arg(p):
    p.add_argument("--critical-first", nargs="?", const="p2p", choices=("p2p", "all"),
                   help="route the differential pairs alone first (several tries, best kept), lock them, then "
                        "route the rest; p2p (default) = two-pad pairs, all = multi-drop buses too")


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
                            lambda s: print("  " + s, flush=True), a.plan)
        md = calib.summary_md(doc)
        with open(os.path.join(out, "calib.md"), "w", encoding="utf-8") as f:
            f.write(md)
        print()
        print(md)
        return 0
    if a.bench_cmd == "sweep":
        grid = bench.parse_grid(a.grid)
        opts = {k: v for k, v in {"planes": a.planes, "passes": a.passes, "timeout_s": a.timeout,
                                  "params": _kv(a.set) or None, "critical_first": a.critical_first}.items()
                if v is not None}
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
                              "optimize": a.optimize or None, "params": _kv(a.set) or None,
                              "critical_first": a.critical_first}.items() if v is not None}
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
    from .route_evidence import attach_route_evidence
    router = attach_route_evidence(router, f["dsn"], a.ses)
    m = bench.metrics_for(f["board"], f["floorplan"], f["sch"], a.ses, f["dsn"])
    router = attach_route_evidence(router, f["dsn"], a.ses)
    s = bench.score(router, m)
    # Connectivity can be reported without router evidence, but it cannot certify clearance.
    s["connectivity_gate"] = m.get("unrouted") == 0 and not m.get("thin_traces")
    out = {"ses": a.ses, "router": router, "metrics": m, **s,
           "score_route": round(s["score"] - s["parts"]["diff"], 1), "weights": bench.WEIGHTS}
    print(json.dumps(out, ensure_ascii=False) if a.json else json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_si(a) -> int:
    """Post-route signal-integrity checks (si.py) on a routed board: Chinese report or JSON."""
    from . import si
    if a.case:
        from . import bench
        cfg = bench.load_cases(a.cases)
        d = os.path.join(cfg["fixtures"], a.case)
        if not os.path.isdir(d):
            print(f"error: no fixture {d}", file=sys.stderr)
            return 2
        f = {"board": os.path.join(d, "board.json"), "floorplan": os.path.join(d, "floorplan.json"),
             "dsn": os.path.join(d, "route_raw.dsn"), "sch": os.path.join(d, "sch.json"), "tracks": None}
        f = {k: (v if v and os.path.isfile(v) else None) for k, v in f.items()}
    else:
        f = find_inputs(a.work) if a.work else {"board": None, "tracks": None, "floorplan": None, "dsn": None, "sch": None}
    for k in ("board", "floorplan", "dsn", "sch"):
        v = getattr(a, k)
        if v:
            f[k] = None if v == "none" else v
    if a.ses:
        f["tracks"] = a.ses
    if not f["board"]:
        print("error: board.json not found (use --work, --case or --board)", file=sys.stderr)
        return 2
    if not f["tracks"]:
        print("error: no routing: give --ses (a .ses or tracks.json), or a work dir with work/tracks.json", file=sys.stderr)
        return 2
    board = load_board(f["board"], f["tracks"], f["floorplan"], f["dsn"], f["sch"])
    res = si.run_si(board, _read_json(a.config) if a.config else None)
    md = si.report_md(res, f"信号完整性检查：{os.path.basename(f['tracks'])}", a.top)
    if a.out:
        os.makedirs(a.out, exist_ok=True)
        with open(os.path.join(a.out, "si.json"), "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=1, default=float)
        with open(os.path.join(a.out, "si.md"), "w", encoding="utf-8") as fh:
            fh.write(md)
    if a.json:
        print(json.dumps({"inputs": f, "metrics": res.get("metrics"), "notes": res["notes"], "issues": res["issues"]},
                         ensure_ascii=False, default=float))
    else:
        print(md)
    return 0


def _case_files(cases_path: str, name: str):
    """Bench case name -> (cases cfg, frozen fixture files, case)."""
    from . import bench
    cfg = bench.load_cases(cases_path)
    case = next((c for c in cfg["cases"] if c["name"] == name), None)
    if case is None:
        raise SystemExit(f"error: case {name} not in {cases_path}")
    d = os.path.join(cfg["fixtures"], name)
    files = {"board": os.path.join(d, "board.json"), "floorplan": os.path.join(d, "floorplan.json"),
             "dsn": os.path.join(d, "route_raw.dsn"), "sch": os.path.join(d, "sch.json")}
    return cfg, {k: v for k, v in files.items() if os.path.isfile(v)}, case


def _layout_source(a):
    """--case (frozen bench fixture) or --work (live pcb-flow dir) -> (cases cfg, input files, router case)."""
    from . import optimize
    if bool(a.case) == bool(a.work):
        raise SystemExit("error: give exactly one of --case or --work")
    if a.case:
        return _case_files(a.cases, a.case)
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


_VERDICT = {"stricter": "编辑器更严：布线按编辑器", "looser": "编辑器更松：DRC 查不出工厂做不了的", "same": "一致",
            "missing": "编辑器没有这条"}


def cmd_fab_check(a) -> int:
    """Fab capability vs the editor's DRC rules. Exit 0 always: 'looser' is a warning, not an error."""
    from . import fab
    with open(a.editor_rules, encoding="utf-8") as f:
        ed = fab.editor_limits(json.load(f))
    rows = fab.check(ed, a.layers, a.oz)
    eff = fab.effective(a.layers, a.oz, ed)
    if a.json:
        print(json.dumps({"editor": ed, "check": rows, "effective": eff, "fab": fab.data()["name"],
                          "checked": fab.data()["checked"]}, ensure_ascii=False, indent=1))
        return 0
    print(f"# 工厂能力（{fab.data()['name']}，{fab.data()['checked']} 核对，{a.layers} 层 {a.oz:g} oz）对编辑器 DRC 规则\n")
    print("| 项目 | 工厂 | 编辑器 | 取值 | 结论 |\n|---|---|---|---|---|")
    for r in rows:
        ev = "—" if r["editor"] is None else f"{r['editor']:g} {r['unit']}"
        print(f"| {r['label']} | {r['fab']:g} {r['unit']} | {ev} | {r.get('effective', r['fab']):g} {r['unit']} | "
              f"{_VERDICT[r['verdict']]} |")
    print(f"\n布线下限：线宽 {eff['min_width_mil']:g} mil，线距 {eff['min_space_mil']:.3g} mil，"
          f"铜到铜 {eff['copper_clear_mil']:.3g} mil，差分对线宽 ≥ {eff['pair_width_min_mil']:g} mil、"
          f"间隙 ≥ {eff['pair_gap_min_mil']:.3g} mil")
    return 0


def cmd_fab_show(a) -> int:
    from . import fab
    out = {"capability": fab.capability(a.layers), "stackups": {n: fab.stackup(n) for n in fab.stackup_names(a.layers)},
           "default_stackup": fab.default_stackup(a.layers), "checked": fab.data()["checked"],
           "sources": fab.data()["sources"]}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def cmd_rules_gen(a) -> int:
    """Suggest net rules (power widths from current, diff-pair width / gap from impedance); --apply writes them."""
    from . import autorules
    if bool(a.case) == bool(a.work):
        print("error: give exactly one of --case or --work", file=sys.stderr)
        return 2
    if a.case:
        _, files, _ = _case_files(a.cases, a.case)
    else:
        files = find_inputs(a.work)
    if not files.get("board"):
        print("error: board.json not found", file=sys.stderr)
        return 2
    target = a.floorplan or files.get("floorplan")
    if a.apply and a.case and not a.floorplan:
        print("error: bench fixtures are frozen; with --case give --floorplan <copy> to write to", file=sys.stderr)
        return 2
    if a.apply and not target:
        print("error: no floorplan.json to write (give --floorplan)", file=sys.stderr)
        return 2
    # --floorplan naming a new file starts from the board's own floorplan
    src = target if target and os.path.isfile(target) else files.get("floorplan")
    text = None
    if src:
        with open(src, encoding="utf-8", newline="") as f:  # keep its line endings
            text = f.read()
    spec = json.loads(text) if text else {}
    if not isinstance(spec, dict):
        print(f"error: {src} is not a JSON object", file=sys.stderr)
        return 2
    board = load_board(files["board"], None, src, files.get("dsn"), files.get("sch"))
    rules_path = a.editor_rules or files.get("drc_rules")
    editor = None
    if rules_path and rules_path != "none":
        from . import fab
        with open(rules_path, encoding="utf-8") as f:
            editor = fab.editor_limits(json.load(f))
    gen = autorules.generate(board, spec, editor=editor)
    if editor:
        gen["editor_rules"] = rules_path
    result = None
    if a.apply:
        result = autorules.apply(spec, gen, overwrite=a.overwrite)
        if result["added"] or result["changed"]:
            if os.path.isfile(target):
                shutil.copy2(target, target + ".bak")
            _write_json_atomic(target, spec, _json_indent(text) if text else 2,
                               "\r\n" if text and "\r\n" in text else "\n")
    if a.json:
        print(json.dumps({"floorplan": target, "rules": gen, "applied": result}, ensure_ascii=False, default=str))
        return 0
    print(autorules.report_md(gen, a.case or os.path.basename(os.path.normpath(a.work))))
    if result is not None:
        print("## 写入")
        print()
        for kind, what, new in result["added"]:
            print(f"- 新增 {kind} {what}: {json.dumps(new, ensure_ascii=False)}")
        for kind, what, old, new in result["changed"]:
            shown = {k: ("（删除）" if v is None else v) for k, v in new.items()}
            print(f"- 覆盖 {kind} {what}: {json.dumps(old, ensure_ascii=False)} → {json.dumps(shown, ensure_ascii=False)}")
        for kind, what, old, new in result["kept"]:
            print(f"- 保留手工值 {kind} {what}: {json.dumps(old, ensure_ascii=False)}（建议 {json.dumps(new, ensure_ascii=False)}，"
                  f"要替换加 --overwrite）")
        if result["added"] or result["changed"]:
            print(f"- 已写入 {target}" + (f"（备份 {target}.bak）" if os.path.isfile(target + ".bak") else ""))
        else:
            print("- 没有要写的内容")
    return 0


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
        doc = optimize.verify(cfg, files, sets, out, a.seeds, a.jobs, a.tie, case, _kv(a.set) or None, say, a.history)
    else:
        opts = {"iters": a.iters, "chains": a.chains, "finalists": a.finalists, "min_gain": a.min_gain,
                "max_moves": a.max_moves, "seeds": a.seeds, "jobs": a.jobs, "tie": a.tie,
                "with_bundle": not a.no_bundle, "move_connectors": a.move_connectors,
                "move_ui": a.move_ui, "history": a.history, "lock": a.lock or []}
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
    an.add_argument("--history", help="tabu history JSON (see `history record`): drop / demote moves tried before "
                                      "without improvement")
    an.add_argument("--json", action="store_true", help="print a JSON brief instead of the Markdown summary")
    an.set_defaults(fn=cmd_analyze)

    ru = sub.add_parser("rules", help="accepted placement rules (floorplan.json \"constraints\")")
    rsub = ru.add_subparsers(dest="rules_cmd", required=True)
    p = rsub.add_parser("accept", help="copy proposed rules of a report into floorplan.json constraints")
    p.add_argument("--report", required=True, help="report.json, or the analysis output dir holding it")
    p.add_argument("--ids", nargs="+", metavar="ID", help="rule ids from rules_proposed, e.g. R1 R3")
    p.add_argument("--type", nargs="+", choices=("near", "orient", "keepout", "reserve_channel", "diff_pair",
                                                 "plane_fanout"), help="every proposed rule of these types")
    p.add_argument("--floorplan", required=True, help="floorplan.json to update (a .bak copy is written first)")
    p.add_argument("--dry-run", action="store_true", help="show what would be added, write nothing")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_rules_accept)
    p = rsub.add_parser("check", help="list accepted constraints the placement violates")
    p.add_argument("--work", help="pcb-flow work dir (holds floorplan.json and work/board.json ...)")
    p.add_argument("--board")
    p.add_argument("--floorplan")
    p.add_argument("--dsn", help="Specctra DSN for exact pads, or 'none'")
    p.add_argument("--sch", help="schematic snapshot, or 'none'")
    p.add_argument("--moves", help="JSON list of {ref, x?, y?, rot?} applied first (check a what-if)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_rules_check)
    p = rsub.add_parser("gen", help="suggest net rules: power widths from estimated current, diff pairs from impedance")
    p.add_argument("--work", help="pcb-flow work dir (board.json, floorplan.json, route.dsn / route_raw.dsn, sch.json)")
    p.add_argument("--case", help="bench case name (frozen fixture from --cases)")
    p.add_argument("--cases", default=os.path.join("bench", "cases.local.json"))
    p.add_argument("--floorplan", help="floorplan.json to read and (with --apply) write; default the board's own")
    p.add_argument("--apply", action="store_true", help="write net_rules / diff_pairs into the floorplan (.bak first)")
    p.add_argument("--overwrite", action="store_true", help="with --apply: also replace existing hand values")
    p.add_argument("--editor-rules", help="the editor's DRC rule configuration (JSON of pcb_Drc."
                                          "getCurrentRuleConfiguration); with --work, drc_rules.json there is used "
                                          "by default; 'none' to ignore it")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_rules_gen)

    fb = sub.add_parser("fab", help="fab parameters (data/fab_jlc.json) and the editor's DRC rules against them")
    fsub = fb.add_subparsers(dest="fab_cmd", required=True)
    p = fsub.add_parser("check", help="fab capability vs the editor's DRC rules, item by item")
    p.add_argument("--editor-rules", required=True, help="JSON of pcb_Drc.getCurrentRuleConfiguration()")
    p.add_argument("--layers", type=int, default=4)
    p.add_argument("--oz", type=float, default=1.0, help="outer copper weight")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_fab_check)
    p = fsub.add_parser("show", help="capability and stackups")
    p.add_argument("--layers", type=int, default=4)
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_fab_show)

    hs = sub.add_parser("history", help="tabu memory of tried moves")
    hsub = hs.add_subparsers(dest="history_cmd", required=True)
    p = hsub.add_parser("record", help="append the outcome of a set of moves")
    p.add_argument("--history", required=True, help="history JSON (created if missing)")
    p.add_argument("--moves", required=True, help="JSON list of {ref, x, y, rot} (or {moves: [...]}, e.g. a bundle)")
    p.add_argument("--verdict", required=True, choices=("better", "worse", "tie"))
    p.add_argument("--source", default="manual", choices=("verify", "diff", "manual"))
    p.add_argument("--delta", action="append", metavar="KEY=VALUE", help="outcome, e.g. score_route=+3.1 (repeatable)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_history)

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

    p = sub.add_parser("si", help="post-route signal-integrity checks: reference planes, return paths, stubs")
    p.add_argument("--work", help="pcb-flow work dir (board.json, floorplan.json, tracks.json ...)")
    p.add_argument("--case", help="bench case name (frozen fixture from --cases); needs --ses")
    p.add_argument("--cases", default=os.path.join("bench", "cases.local.json"))
    p.add_argument("--ses", help="routing to check: a Specctra session (.ses) or tracks.json (default: work/tracks.json)")
    p.add_argument("--board")
    p.add_argument("--floorplan")
    p.add_argument("--dsn", help="Specctra DSN for exact pads, or 'none'")
    p.add_argument("--sch", help="schematic snapshot, or 'none'")
    p.add_argument("--config", help="JSON with si_* thresholds (see si.SI_DEFAULTS)")
    p.add_argument("--out", help="also write si.json and si.md here")
    p.add_argument("--top", type=int, default=30, help="issues listed in the report")
    p.add_argument("--json", action="store_true", help="print JSON (metrics + issues) instead of the report")
    p.set_defaults(fn=cmd_si)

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
            _critical_arg(p)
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
    _critical_arg(p)
    p.set_defaults(fn=cmd_bench)
    p = bsub.add_parser("calib", help="rank placement variants by the global router and by Freerouting; correlate")
    p.add_argument("--cases", default=os.path.join("bench", "cases.local.json"))
    p.add_argument("--only", nargs="+", help="case names")
    p.add_argument("--seeds", type=int, default=4, help="routing-order seeds per variant (results are averaged)")
    p.add_argument("--variant-seed", type=int, default=0, help="seed of the random placement variants")
    p.add_argument("--plan", choices=("default", "squeeze"), default="default",
                   help="variant family: default = suggested bundle, jitter, swaps; squeeze = pull the parts together")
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
        p.add_argument("--history", help="tried-move history to append verdicts of small move sets to "
                                         "(read by analyze --history)")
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
