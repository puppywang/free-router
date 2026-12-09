"""Routing-quality benchmark: route a fixed set of boards headless, read the sessions back, score them.

    free-router bench freeze --cases bench/cases.local.json      # copy each case's inputs into bench/fixtures/<name>/
    free-router bench run    --cases bench/cases.local.json --out runs/bench-x [--baseline runs/bench-y]
    free-router bench compare runs/bench-y runs/bench-x

A case is a frozen pcb-flow snapshot: floorplan.json, board.json, route_raw.dsn (as exported by the editor), and
optionally sch.json. Each run prepares the DSN with the MCP's dsn_prep.py (net rules, planes), routes it with the
Freerouting 2.6 native CLI under a hard time limit, and analyses the session with free-router.

Board data stays out of the repository: the cases file and the fixtures are local (see .gitignore).
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import fab
from .analyze import analyze
from .io_easyeda import load_board
from .semantic import diffpair_analysis
from .si import si_metrics

MIL2MM = 0.0254

ROUTER_VERSION = "2.6.0"
FIXTURE_FILES = {  # fixture name -> candidate paths inside a pcb_work dir
    "floorplan.json": ("floorplan.json",),
    "board.json": ("work/board.json", "board.json"),
    "route_raw.dsn": ("work/route_raw.dsn", "route_raw.dsn"),
    "sch.json": ("work/sch.json", "sch.json", "work/sch_geometry.json"),
}
REQUIRED = ("floorplan.json", "board.json", "route_raw.dsn")

# Score v1: lower is better. Gate items dominate; the rest are rough exchange rates between metrics
# (1 signal via ~ 20 mm of trace ~ 5 mm of plane-net trace). Recalibrate once editor DRC results are in.
WEIGHTS = {
    "unrouted": 200.0,             # per connection left open (router report or our connectivity, whichever is worse)
    "new_violations": 100.0,       # per clearance violation the router introduced
    "timed_out": 50.0,             # router hit the time limit
    "vias_signal": 1.0,
    "vias_plane_fanout": 0.25,
    "total_mm": 0.05,
    "plane_net_trace_mm": 0.2,     # GND / power routed as long traces although the net has a plane
    "plane_layer_signal_mm": 0.2,  # signal traces on an inner plane layer (cut the plane)
    "detour_p90": 20.0,            # per unit of p90 detour ratio above 1
    "diff_skew_over_mm": 5.0,      # per mm of skew above the pair's budget
    "diff_via_mismatch": 5.0,      # per via of P/N via-count difference
    "diff_uncoupled": 10.0,        # per pair: (1 - coupled fraction)
}


# ---------------------------------------------------------------------------------------------- cases / fixtures

def load_cases(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    base = os.path.dirname(os.path.abspath(path))
    cfg["_base"] = base
    cfg["fixtures"] = os.path.normpath(os.path.join(base, cfg.get("fixtures", "fixtures")))
    names = [c["name"] for c in cfg.get("cases", [])]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate case names in {path}")
    return cfg


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def freeze(cfg: dict, only=None, force=False) -> list:
    """Copy each case's inputs from its live pcb_work dir into <fixtures>/<name>/ with a meta.json."""
    out = []
    for case in cfg["cases"]:
        if only and case["name"] not in only:
            continue
        src = case["source"]
        dst = os.path.join(cfg["fixtures"], case["name"])
        if os.path.isdir(dst) and not force:
            out.append({"name": case["name"], "status": "exists (use --force to refresh)", "dir": dst})
            continue
        found = {}
        for name, cands in FIXTURE_FILES.items():
            p = next((os.path.join(src, c) for c in cands if os.path.isfile(os.path.join(src, c))), None)
            if p:
                found[name] = p
        missing = [n for n in REQUIRED if n not in found]
        if missing:
            out.append({"name": case["name"], "status": f"missing {missing} in {src}"})
            continue
        os.makedirs(dst, exist_ok=True)
        meta = {"source": src, "frozen": time.strftime("%Y-%m-%dT%H:%M:%S"), "files": {}}
        for name, p in found.items():
            shutil.copy2(p, os.path.join(dst, name))
            meta["files"][name] = {"from": p, "mtime": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(os.path.getmtime(p))),
                                   "sha256": _sha(p)}
        # board.json and the DSN come from separate exports; a large gap means they may disagree
        gap = abs(os.path.getmtime(found["board.json"]) - os.path.getmtime(found["route_raw.dsn"])) / 60
        meta["board_dsn_gap_min"] = round(gap, 1)
        with open(os.path.join(dst, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        st = "frozen" + (f" (warning: board.json and route_raw.dsn exported {gap:.0f} min apart)" if gap > 10 else "")
        out.append({"name": case["name"], "status": st, "dir": dst, "files": sorted(found)})
    return out


# ---------------------------------------------------------------------------------------------- router

def find_router() -> str:
    """The router to run: FREEROUTING_CLI (the native CLI, or a Freerouting .jar such as a fork build), else the
    native CLI the MCP installed. A .jar is run with `java -jar` (see router_cmd)."""
    p = os.environ.get("FREEROUTING_CLI")
    if p:
        if not os.path.isfile(p):
            raise FileNotFoundError(f"FREEROUTING_CLI={p} does not exist")
        if _is_jar(p):
            find_java()  # fail early, not once per route
        return p
    roots = [os.environ.get("EASYEDA_MCP_ROUTERS")]
    if os.environ.get("LOCALAPPDATA"):
        roots.append(os.path.join(os.environ["LOCALAPPDATA"], "easyeda-mcp", "routers"))
    roots.append(os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"), "easyeda-mcp", "routers"))
    exe = "freerouting-cli" + (".exe" if os.name == "nt" else "")
    for r in filter(None, roots):
        hits = sorted(glob.glob(os.path.join(r, f"freerouting-{ROUTER_VERSION}", "**", exe), recursive=True))
        if hits:
            return hits[0]
    raise FileNotFoundError(f"Freerouting {ROUTER_VERSION} CLI not found: run the MCP tool pcb_flow_router_setup "
                            "or set FREEROUTING_CLI")


def _is_jar(p) -> bool:
    return str(p).lower().endswith(".jar")


def find_java() -> str:
    """Java for a .jar router: FREEROUTING_JAVA (the java executable or a JDK / JRE home), else `java` on PATH.
    Freerouting 2.6 needs Java 25; the PATH java may be older, so FREEROUTING_JAVA is the usual way."""
    p = os.environ.get("FREEROUTING_JAVA")
    if p:
        if os.path.isdir(p):
            p = os.path.join(p, "bin", "java" + (".exe" if os.name == "nt" else ""))
        if not os.path.isfile(p):
            raise FileNotFoundError(f"FREEROUTING_JAVA={os.environ['FREEROUTING_JAVA']}: no java executable there")
        return p
    p = shutil.which("java")
    if not p:
        raise FileNotFoundError("FREEROUTING_CLI is a .jar but no java found: set FREEROUTING_JAVA")
    return p


def router_cmd(exe) -> list:
    """Command prefix that starts the router: the native CLI itself, or `java [FREEROUTING_JAVA_OPTS] -jar <jar>`."""
    if _is_jar(exe):
        return [find_java(), *os.environ.get("FREEROUTING_JAVA_OPTS", "").split(), "-jar", exe]
    return [exe]


def _hms(s):
    s = int(s)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _kill_tree(proc):
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=30)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()


# Always passed unless a run overrides it. Freerouting's automatic neck-down narrows traces near small pins to
# 3 mil: below the fab minimum, and widening them back to the net rule on import breaks pad clearance (step 2b DRC).
# Turning it off cost nothing measurable on rc4 / h723 / case3 (4 seeds each).
# Fixed router settings. fanout / max_threads are also in the user's freerouting.json (%APPDATA%/freerouting), which
# every Freerouting build reads at a lower priority than the command line; set here so results don't depend on it.
ROUTER_FIXED = {"automatic_neckdown": "false", "fanout.enabled": "false", "max_threads": "1"}


def router_args(exe, dsn, ses, passes, timeout_s, optimize=False, params=None) -> list:
    budget = max(10, int(timeout_s) - 5)
    args = [*router_cmd(exe), "-de", dsn, "-do", ses,f"--router.autorouter.max_passes={passes}", f"--router.job_timeout={_hms(budget)}"]
    if not optimize:
        args.append("--router.optimizer.enabled=false")
    args += ["--router.optimizer.max_threads=1", "--gui.enabled=false",
             "--usage_and_diagnostic_data.disable_analytics=true", "--profile.allow_telemetry=false"]
    for k, v in sorted({**ROUTER_FIXED, **(params or {})}.items()):
        args.append(f"--router.{k}={v}")
    return args


def router_userdata() -> str:
    """Freerouting's user data folder for bench runs (FREEROUTING__USER_DATA_PATH, default <temp>/free-router-freerouting).

    Kept apart from the user's own (%APPDATA%/freerouting): a build with another version string re-saves the
    freerouting.json it finds there and drops its router settings, which changes every later run of any build."""
    path = os.environ.get("FREEROUTING__USER_DATA_PATH") or os.path.join(tempfile.gettempdir(), "free-router-freerouting")
    os.makedirs(path, exist_ok=True)
    return path


def run_router(args, log_path, timeout_s) -> dict:
    """Run the router with a hard limit (its own budget + 30 s); on overrun kill it with its children."""
    env = {**os.environ, "FREEROUTING__USAGE_AND_DIAGNOSTIC_DATA__DISABLE_ANALYTICS": "true",
           "FREEROUTING__USER_DATA_PATH": router_userdata()}
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    dsn = args[args.index("-de") + 1]
    ses = args[args.index("-do") + 1]
    input_sha_at_start = _sha(dsn)
    artifacts = (ses, ses + ".violations.json")
    for artifact in artifacts:
        if (os.path.normcase(os.path.realpath(dsn)) == os.path.normcase(os.path.realpath(artifact))
                or (os.path.exists(artifact) and os.path.samefile(dsn, artifact))):
            raise ValueError("Router input must not alias an output artifact.")
    # No caller may accidentally score a previous run when the new process writes no SES.
    for artifact in artifacts:
        if os.path.isfile(artifact):
            os.remove(artifact)
    t0 = time.time()
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, env=env, **kw)
        killed = False
        try:
            proc.wait(timeout=timeout_s + 30)
        except subprocess.TimeoutExpired:
            killed = True
            _kill_tree(proc)
    secs = time.time() - t0
    with open(log_path, encoding="utf-8", errors="replace") as f:
        txt = f.read()
    from .route_evidence import attach_route_evidence
    return attach_route_evidence(
        {"exit": proc.returncode, "killed": killed, "seconds": round(secs, 1),
         # the router stops itself at its budget (timeout_s - 5) and writes its best result
         "timed_out": killed or secs >= max(10, int(timeout_s) - 5) - 1,
         "input_dsn_file": os.path.abspath(dsn), "output_ses_file": os.path.abspath(ses),
         "input_dsn_sha256_at_start": input_sha_at_start, **parse_router_log(txt)},
        dsn, ses, expected_input_sha=input_sha_at_start)


def parse_router_log(txt: str) -> dict:
    """Read raw counts; only artifact-bound set evidence can exclude pre-existing violations."""
    pre_match = re.search(r"Board has (\d+) pre-existing clearance", txt)
    pre = int(pre_match[1]) if pre_match else 0
    m = re.findall(r"incomplete connections: (\d+), clearance violations: (\d+)"
                   r"|\((\d+) unrouted and (\d+) violations\)", txt)
    last = (m[-1][:2] if m[-1][0] else m[-1][2:]) if m else None
    inc, vio = tuple(map(int, last)) if last else (None, None)
    return {"incomplete": inc, "violations": vio if pre == 0 else None, "total_violations": vio,
            "pre_existing_violations": pre, "pre_existing_reported": pre_match is not None,
            "violation_count_delta": None if vio is None else vio - pre}


# ---------------------------------------------------------------------------------------------- metrics

def _inner(layer: str) -> bool:
    return not re.match(r"(?i)^(top|bottom)", layer)


def session_metrics(fixture: str, ses: str, dsn: str) -> dict:
    """Quality metrics of a routed session, from free-router's own reading of the copper."""
    sch = os.path.join(fixture, "sch.json")
    return metrics_for(os.path.join(fixture, "board.json"), os.path.join(fixture, "floorplan.json"),
                       sch if os.path.isfile(sch) else None, ses, dsn)


FAB_MIN_WIDTH = fab.min_width(4)  # mil: JLCPCB multilayer minimum trace width (0.09 mm), data/fab_jlc.json


def fab_min_width(floorplan, layers: int = 4) -> float:
    """Smallest trace width the fab makes: floorplan "min_width" (mil), else the fab file's minimum for the layer
    count (JLC: 4 mil on 1-2 layers, 3.5 mil multilayer)."""
    dflt = fab.min_width(layers)
    try:
        with open(floorplan, encoding="utf-8") as f:
            v = json.load(f).get("min_width")
        return float(v) if v else dflt
    except (OSError, TypeError, ValueError):
        return dflt


def metrics_for(board_path, floorplan, sch, ses, dsn) -> dict:
    board = load_board(board_path, ses, floorplan, dsn, sch)
    # SI runs separately below (reported, not scored), so "issues" / "severity" stay comparable with older results
    rep = analyze(board, {"engine": "proxy", "whatif": False, "plane_trace_min_mm": 0.0, "si": False})
    r = rep["metrics"]["routing"] or {}
    plane_net_mm = sum(sum(i["detail"]["trace_mm_by_layer"].values()) for i in rep["issues"] if i["kind"] == "plane_net_traces")
    plane_layers = {l for ls in board.planes.values() for l in ls if _inner(l)}
    plane_sig_mm = sum(s.length for s in board.segs if s.layer in plane_layers and not board.is_plane_net(s.net)) * MIL2MM
    pairs = []
    for d in diffpair_analysis(board):
        if d["multidrop"] or "skew" not in d:
            continue
        pairs.append({"p": d["p"], "n": d["n"], "skew_mm": round(d["skew"] * MIL2MM, 2), "budget_mm": d["max_skew_mm"],
                      "vias_p": d["vias_p"], "vias_n": d["vias_n"], "coupling": round(d["coupling"], 2),
                      "speed": d.get("speed", "hs")})
    min_w = fab_min_width(floorplan, len(board.layers))
    thin = sorted({round(s.w, 2) for s in board.segs if s.w < min_w - 0.01})
    return {
        "unrouted": r.get("unrouted"), "dangling": r.get("dangling"),
        # router neck-downs below the fab minimum: not manufacturable, and widening them on import breaks clearance
        "thin_traces": sum(1 for s in board.segs if s.w < min_w - 0.01), "thin_widths": thin, "min_width": min_w,
        "vias_signal": r.get("vias_signal"), "vias_plane_fanout": r.get("vias_plane_fanout"),
        "vias_stitch": r.get("vias_stitch"), "total_mm": r.get("total_mm"),
        "per_layer_mm": r.get("per_layer_mm"),
        "plane_net_trace_mm": round(plane_net_mm, 1), "plane_layer_signal_mm": round(plane_sig_mm, 1),
        "detour_p50": r.get("detour_p50"), "detour_p90": r.get("detour_p90"),
        "diff_pairs": pairs,
        "issues": len(rep["issues"]), "severity": round(sum(i["severity"] for i in rep["issues"]), 2),
        "si": si_metrics(board),  # signal-integrity counts (free_router/si.py); reported, not part of the score
    }


def score(router: dict, m: dict) -> dict:
    """Weighted score (lower is better) with its parts, and the pass/fail gate."""
    W = WEIGHTS
    unrouted = max(router.get("incomplete") or 0, m.get("unrouted") or 0)
    parts = {
        "unrouted": W["unrouted"] * unrouted,
        "new_violations": W["new_violations"] * max(0, router.get("violations") or 0),
        "timed_out": W["timed_out"] * bool(router.get("timed_out")),
        "vias_signal": W["vias_signal"] * (m.get("vias_signal") or 0),
        "vias_plane_fanout": W["vias_plane_fanout"] * (m.get("vias_plane_fanout") or 0),
        "total_mm": W["total_mm"] * (m.get("total_mm") or 0),
        "plane_net_trace_mm": W["plane_net_trace_mm"] * m.get("plane_net_trace_mm", 0),
        "plane_layer_signal_mm": W["plane_layer_signal_mm"] * m.get("plane_layer_signal_mm", 0),
        "detour_p90": W["detour_p90"] * max(0.0, (m.get("detour_p90") or 1.0) - 1.0),
        "diff": sum(W["diff_skew_over_mm"] * max(0.0, p["skew_mm"] - p["budget_mm"])
                    + W["diff_via_mismatch"] * abs(p["vias_p"] - p["vias_n"])
                    # coupling only matters at high speed (not CAN / RS-485 / USB full speed); results without
                    # "speed" (before 2026-12-08) count every pair as high speed
                    + W["diff_uncoupled"] * (1 - p["coupling"]) * (p.get("speed", "hs") == "hs")
                    for p in m.get("diff_pairs", [])),
    }
    evidence = router.get("clearance_evidence")
    clearance_ok = (evidence.get("pass") is True if evidence is not None
                    else router.get("pre_existing_violations", 0) == 0)
    gate = (unrouted == 0 and router.get("violations") == 0 and router.get("incomplete") is not None
            and clearance_ok and router.get("exit") in (None, 0) and not router.get("killed")
            and not m.get("thin_traces"))
    completion_verified = router.get("exit") == 0 and not router.get("killed")
    return {"score": round(sum(parts.values()), 1), "parts": {k: round(v, 1) for k, v in parts.items()},
            "gate": gate, "completion_verified": completion_verified,
            "job_gate": gate and completion_verified}


# ---------------------------------------------------------------------------------------------- run

def prepare_dsn(cfg, fixture, dst, planes=None) -> dict:
    """route_raw.dsn -> routable DSN via the MCP's dsn_prep.py (net rules, planes, NPTH clearance)."""
    prep = cfg.get("dsn_prep") or os.environ.get("EASYEDA_DSN_PREP")
    if not prep:
        raise FileNotFoundError("set \"dsn_prep\" in the cases file (easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py)")
    prep = os.path.normpath(os.path.join(cfg["_base"], prep))
    args = [sys.executable, "-I", prep, os.path.join(fixture, "route_raw.dsn"), dst, os.path.join(fixture, "floorplan.json")]
    if planes:
        args.append(planes)
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"dsn_prep failed: {(p.stderr or p.stdout)[-1500:]}")
    return {"log": p.stdout.strip()}


def run_case(cfg, case, out_dir, opts, exe) -> dict:
    name = case["name"]
    fixture = os.path.join(cfg["fixtures"], name)
    d = os.path.join(out_dir, name)
    os.makedirs(d, exist_ok=True)
    res = {"name": name}
    try:
        if not os.path.isdir(fixture):
            raise FileNotFoundError(f"no fixture {fixture}: run `free-router bench freeze` first")
        planes = opts.get("planes") or case.get("planes")
        passes = opts.get("passes") or case.get("passes", 30)
        timeout_s = opts.get("timeout_s") or case.get("timeout_s", 300)
        params = {**case.get("params", {}), **(opts.get("params") or {})}
        dsn, ses = os.path.join(d, "route.dsn"), os.path.join(d, "route.ses")
        for p in (dsn, ses):
            if os.path.exists(p):
                os.remove(p)
        res["prep"] = prepare_dsn(cfg, fixture, dsn, planes)
        res["settings"] = {"planes": planes or "(floorplan)", "passes": passes, "timeout_s": timeout_s,
                           "optimize": bool(opts.get("optimize")), "params": params}
        if opts.get("critical_first"):  # route the critical nets alone, lock them, then the rest
            from . import critical
            res["settings"]["critical_first"] = opts["critical_first"]
            files = {"board": os.path.join(fixture, "board.json"), "floorplan": os.path.join(fixture, "floorplan.json")}
            if os.path.isfile(os.path.join(fixture, "sch.json")):
                files["sch"] = os.path.join(fixture, "sch.json")
            with open(files["floorplan"], encoding="utf-8") as f:
                spec = json.load(f)
            cf = critical.route_critical_first(exe, dsn, ses, os.path.join(d, "router.log"), files, passes, timeout_s,
                                               params, pairs=opts["critical_first"], optimize=opts.get("optimize", False),
                                               jobs=opts.get("critical_jobs", 2), floorplan=spec)
            res["router"], res["critical"] = cf["router"], cf["critical"]
        else:
            args = router_args(exe, dsn, ses, passes, timeout_s, opts.get("optimize", False), params)
            res["router"] = run_router(args, os.path.join(d, "router.log"), timeout_s)
        if not os.path.isfile(ses):
            raise RuntimeError(f"router wrote no session (exit {res['router']['exit']}), see {os.path.join(d, 'router.log')}")
        res["metrics"] = session_metrics(fixture, ses, dsn)
        from .route_evidence import attach_route_evidence
        res["router"] = attach_route_evidence(
            res["router"], res["router"].get("input_dsn_file", dsn), ses)
        res.update(score(res["router"], res["metrics"]))
    except Exception as e:  # one broken case must not sink the run
        res["error"] = f"{type(e).__name__}: {e}"
        res["gate"] = False
        res["job_gate"] = False
    with open(os.path.join(d, "result.json"), "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    return res


def run(cfg, out_dir, only=None, opts=None, jobs=1, progress=None) -> dict:
    opts = opts or {}
    exe = find_router()
    cases = [c for c in cfg["cases"] if not only or c["name"] in only]
    os.makedirs(out_dir, exist_ok=True)
    lock = threading.Lock()

    def one(c):
        r = run_case(cfg, c, out_dir, opts, exe)
        if progress:
            with lock:
                progress(r)
        return r

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        results = list(ex.map(one, cases))
    doc = {"meta": {"tool": "free-router bench", "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "router": {"exe": os.path.basename(exe), "version": ROUTER_VERSION}, "options": opts,
                    "weights": WEIGHTS, "seconds": round(time.time() - t0, 1)},
           "cases": results,
           "total": {"score": round(sum(r.get("score", 0) for r in results), 1),
                     "gate": all(r.get("gate") for r in results),
                     "errors": sum(1 for r in results if "error" in r)}}
    with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    return doc


# ---------------------------------------------------------------------------------------------- reporting

COLS = [  # (key, header, lower is better?)
    ("score", "综合分", True), ("unrouted", "未布通", True), ("new_violations", "新增违规", True),
    ("vias_signal", "信号过孔", True), ("vias_plane_fanout", "平面扇出过孔", True), ("total_mm", "总线长 mm", True),
    ("plane_net_trace_mm", "平面网络走线 mm", True), ("plane_layer_signal_mm", "平面层信号线 mm", True),
    ("detour_p90", "绕行 p90", True), ("diff_worst_skew_mm", "差分最大长度差 mm", True), ("seconds", "耗时 s", True),
]


def flat(r: dict) -> dict:
    """One row of comparable numbers for a case result."""
    if "error" in r:
        return {}
    m, rt = r["metrics"], r["router"]
    return {"score": r["score"], "score_route": round(r["score"] - r["parts"].get("diff", 0.0), 1),
            "unrouted": max(rt.get("incomplete") or 0, m.get("unrouted") or 0),
            "new_violations": rt.get("violations"), "vias_signal": m["vias_signal"],
            "vias_plane_fanout": m["vias_plane_fanout"], "total_mm": m["total_mm"],
            "plane_net_trace_mm": m["plane_net_trace_mm"], "plane_layer_signal_mm": m["plane_layer_signal_mm"],
            "detour_p90": m["detour_p90"],
            "diff_worst_skew_mm": max((p["skew_mm"] for p in m["diff_pairs"]), default=None),
            "seconds": rt["seconds"]}


def _fmt(v):
    if v is None:
        return "—"
    if isinstance(v, float):
        return f"{v:.1f}" if abs(v) >= 10 else f"{v:.2f}"
    return str(v)


def summary_md(doc: dict, baseline: dict | None = None) -> str:
    base = {c["name"]: c for c in (baseline or {}).get("cases", [])}
    o = doc["meta"]["options"]
    lines = [f"# 布线评测 {doc['meta']['created']}", "",
             f"Freerouting {doc['meta']['router']['version']}；选项：{json.dumps(o, ensure_ascii=False) if o else '各板默认'}；"
             f"总耗时 {doc['meta']['seconds']} s。", "",
             f"**合计综合分 {doc['total']['score']}**（越低越好），门槛 {'全部通过' if doc['total']['gate'] else '**未通过**'}"
             + (f"，{doc['total']['errors']} 块板出错" if doc["total"]["errors"] else "") + "。", ""]
    if baseline:
        lines += [f"对比基线：{baseline['meta']['created']}，合计综合分 {baseline['total']['score']} → {doc['total']['score']}"
                  f"（{doc['total']['score'] - baseline['total']['score']:+.1f}）。格内为「本次（变化）」，变差的项加粗。", ""]
    lines += ["| 板 | 门槛 | " + " | ".join(h for _, h, _ in COLS) + " |", "|---|---|" + "---|" * len(COLS)]
    for r in doc["cases"]:
        if "error" in r:
            lines.append(f"| {r['name']} | 出错 | {r['error'][:120]} |" + " |" * (len(COLS) - 1))
            continue
        cur, prev = flat(r), flat(base.get(r["name"], {})) if r["name"] in base else {}
        cells = []
        for k, _, lower in COLS:
            v, b = cur.get(k), prev.get(k)
            s = _fmt(v)
            if b is not None and v is not None and k != "seconds":
                dv = v - b
                if abs(dv) > 1e-9:
                    worse = dv > 0 if lower else dv < 0
                    s = f"{s} ({dv:+.1f})" if isinstance(dv, float) else f"{s} ({dv:+d})"
                    s = f"**{s}**" if worse else s
            cells.append(s)
        thin = (r.get("metrics") or {}).get("thin_traces")
        g = "通过" if r["gate"] else "**未通过**" + (f"（{thin} 段线细于 {r['metrics']['min_width']} mil）" if thin else "")
        lines.append(f"| {r['name']} | {g} | " + " | ".join(cells) + " |")
    lines += ["", "说明：综合分权重见 results.json 的 `meta.weights`；未布通取布线器报告和 free-router 连通性分析中较大的一个；"
              "新增违规已扣除布线前就存在的违规；线宽低于工厂最小线宽（floorplan `min_width`，没写时多层板 3.5 mil、1–2 层板 4 mil）也算不通过。"]
    pairs = [(r["name"], p) for r in doc["cases"] if "metrics" in r for p in r["metrics"]["diff_pairs"]]
    if pairs:
        spd = {"hs": "高速", "fs": "USB 全速", "slow": "慢速总线"}
        lines += ["", "## 差分对", "", "| 板 | 对 | 速率 | 长度差 mm（预算） | P/N 过孔 | 耦合比例 |", "|---|---|---|---|---|---|"]
        for n, p in pairs:
            lines.append(f"| {n} | {p['p']} / {p['n']} | {spd.get(p.get('speed', 'hs'), p.get('speed'))} | "
                         f"{p['skew_mm']}（{p['budget_mm']}） | {p['vias_p']} / {p['vias_n']} | {p['coupling']:.0%} |")
        lines += ["", "耦合比例只对高速差分对计分；USB 全速、CAN / RS-485 只看长度差（预算 10 mm）和 P/N 过孔数。"]
    lines += si_md(doc, base)
    lines += critical_md(doc["cases"])
    return "\n".join(lines) + "\n"


SI_COLS = [("si_noref_crit_mm", "关键网络无参考 mm"), ("si_noref_mm", "全部无参考 mm"), ("si_split_crit", "关键跨分割"),
           ("si_slot_crit", "关键跨缝隙"), ("si_return_missing", "换层缺回流"), ("si_stub_mm", "残桩 mm"),
           ("si_via_stubs", "过孔残桩"), ("si_diff_layer_mm", "差分 P/N 不同层 mm")]


def si_md(doc: dict, base: dict) -> list:
    """Signal-integrity table of a bench summary (reported, not scored); worse than the baseline in bold."""
    rows = [r for r in doc["cases"] if (r.get("metrics") or {}).get("si")]
    if not rows:
        return []
    out = ["", "## 信号完整性（只报告，不计入综合分）", "",
           "| 板 | " + " | ".join(h for _, h in SI_COLS) + " |", "|---|" + "---|" * len(SI_COLS)]
    for r in rows:
        cur = r["metrics"]["si"]
        prev = ((base.get(r["name"]) or {}).get("metrics") or {}).get("si") or {}
        cells = []
        for k, _ in SI_COLS:
            v, b = cur.get(k), prev.get(k)
            c = _fmt(v)
            if b is not None and v is not None and abs(v - b) > 1e-9:
                d = v - b
                c = f"{c} ({d:+.1f})" if isinstance(d, float) else f"{c} ({d:+d})"
                c = f"**{c}**" if d > 0 else c
            cells.append(c)
        out.append(f"| {r['name']} | " + " | ".join(cells) + " |")
    out += ["", "关键网络：差分对、时钟、USB 等高速网络。换层缺回流：关键网络过孔两侧的参考平面不同，附近又没有回流过孔"
            "或缝合电容。规则见 README「信号完整性检查」。"]
    return out


def critical_md(cases: list) -> list:
    """Section on the critical-first runs (bench run --critical-first), empty otherwise."""
    rows = [r for r in cases if r.get("critical")]
    if not rows:
        return []
    out = ["", "## 关键网络先布", "",
           "先只布关键网络（差分对），多种试法里挑最好的一次，锁定（`protect`）后再布其余网络。", "",
           "| 板 | 关键网络 | 选中的试法 | 第 1 步代价 | 锁定走线 / 过孔 | 布完后原样保留 | 第 1 步耗时 s | 备注 |",
           "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        c = r["critical"]
        lk = c.get("locked") or {}
        kept = "—" if "intact" not in c else ("是" if c["intact"] else "**否**：" + "；".join(c.get("problems", [])[:3]))
        out.append(f"| {r['name']} | {'、'.join(c.get('pairs') or c.get('nets') or []) or '—'} | {c.get('chosen') or '—'} | "
                   f"{(c.get('stage1') or {}).get('cost', '—')} | {lk.get('wires', 0)} / {lk.get('vias', 0)} | {kept} | "
                   f"{c.get('stage1_seconds')} | {c.get('fallback') or ''} |")
    return out


def read_results(path: str) -> dict:
    p = os.path.join(path, "results.json") if os.path.isdir(path) else path
    with open(p, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------------------------- parameter sweep

def parse_grid(items) -> dict:
    """["scoring.via_costs=25,50,100", ...] -> {"scoring.via_costs": ["25", "50", "100"], ...}"""
    grid = {}
    for s in items or []:
        k, _, v = s.partition("=")
        vals = [x.strip() for x in v.split(",") if x.strip()]
        if not k or not vals:
            raise ValueError(f"expected key=v1,v2,..., got {s!r}")
        grid[k.strip()] = vals
    return grid


def combos(grid: dict, mode="product") -> list:
    """All combinations ("product"), or one parameter at a time around each one's first value ("axes")."""
    keys = list(grid)
    if mode == "axes":
        base = {k: grid[k][0] for k in keys}
        out = [dict(base)]
        for k in keys:
            out += [{**base, k: v} for v in grid[k][1:]]
        return out
    out = [{}]
    for k in keys:
        out = [{**c, k: v} for c in out for v in grid[k]]
    return out


def combo_tag(params: dict) -> str:
    if not params:
        return "default"
    return "_".join(f"{k.split('.')[-1]}-{v}" for k, v in sorted(params.items()))


def sweep(cfg, out_dir, grid, only=None, opts=None, jobs=1, mode="product", progress=None) -> dict:
    """Route every case under every parameter combination; one bench-style results.json per combination."""
    opts = opts or {}
    exe = find_router()
    cases = [c for c in cfg["cases"] if not only or c["name"] in only]
    runs = combos(grid, mode)
    os.makedirs(out_dir, exist_ok=True)
    lock = threading.Lock()

    def one(job):
        params, case = job
        o = {**opts, "params": {**(opts.get("params") or {}), **params}}
        r = run_case(cfg, case, os.path.join(out_dir, combo_tag(params)), o, exe)
        if progress:
            with lock:
                progress(params, r)
        return combo_tag(params), r

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        done = list(ex.map(one, [(p, c) for p in runs for c in cases]))
    rows = []
    for params in runs:
        tag = combo_tag(params)
        res = [r for t, r in done if t == tag]
        doc = {"meta": {"tool": "free-router bench", "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
                        "router": {"exe": os.path.basename(exe), "version": ROUTER_VERSION},
                        "options": {**opts, "params": params}, "weights": WEIGHTS, "seconds": None},
               "cases": res,
               "total": {"score": round(sum(r.get("score", 0) for r in res), 1), "gate": all(r.get("gate") for r in res),
                         "errors": sum(1 for r in res if "error" in r)}}
        with open(os.path.join(out_dir, tag, "results.json"), "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
        rows.append({"tag": tag, "params": params, "total": doc["total"],
                     "cases": {r["name"]: {**flat(r), "gate": r.get("gate"), "error": r.get("error")} for r in res}})
    out = {"meta": {"created": time.strftime("%Y-%m-%dT%H:%M:%S"), "grid": grid, "mode": mode, "options": opts,
                    "cases": [c["name"] for c in cases], "weights": WEIGHTS, "seconds": round(time.time() - t0, 1)},
           "runs": rows}
    with open(os.path.join(out_dir, "sweep.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    return out


def sweep_md(sw: dict) -> str:
    names = sw["meta"]["cases"]
    rows = sorted(sw["runs"], key=lambda r: (not r["total"]["gate"], r["total"]["score"]))
    keys = list(sw["meta"]["grid"])
    lines = [f"# 参数扫描 {sw['meta']['created']}", "",
             f"{len(sw['runs'])} 组参数 × {len(names)} 块板，方式 `{sw['meta']['mode']}`，总耗时 {sw['meta']['seconds']} s。"
             "按合计综合分排序（门槛未通过的排在后面）。每块板一格：综合分 / 信号过孔 / 总线长 mm。", "",
             "| # | " + " | ".join(k.split(".")[-1] for k in keys) + " | 合计 | 门槛 | " + " | ".join(names) + " |",
             "|---|" + "---|" * (len(keys) + 2 + len(names))]
    for i, r in enumerate(rows, 1):
        cells = []
        for n in names:
            c = r["cases"].get(n, {})
            cells.append("出错" if c.get("error") else
                         f"{_fmt(c.get('score'))} / {c.get('vias_signal')} / {_fmt(c.get('total_mm'))}"
                         + ("" if c.get("gate") else " ✗"))
        lines.append(f"| {i} | " + " | ".join(str(r["params"].get(k, "")) for k in keys)
                     + f" | {r['total']['score']} | {'通过' if r['total']['gate'] else '未通过'} | " + " | ".join(cells) + " |")
    if SEED_KEY in sw["meta"]["grid"]:
        lines += ["", *seed_groups_md(sw)]
    lines += ["", "## 每块板的最好参数", "", "| 板 | 参数 | 综合分 | 信号过孔 | 总线长 mm |", "|---|---|---|---|---|"]
    for n in names:
        ok = [r for r in sw["runs"] if r["cases"].get(n, {}).get("gate")]
        if ok:
            b = min(ok, key=lambda r: r["cases"][n]["score"])
            c = b["cases"][n]
            lines.append(f"| {n} | `{b['tag']}` | {c['score']} | {c['vias_signal']} | {_fmt(c['total_mm'])} |")
    return "\n".join(lines) + "\n"


SEED_KEY = "autorouter.item_order_seed"


def seed_groups(sw: dict) -> list:
    """Runs that differ only in the routing-order seed, pooled: per board mean / best / gate rate."""
    import statistics
    groups = {}
    for r in sw["runs"]:
        key = tuple(sorted((k, v) for k, v in r["params"].items() if k != SEED_KEY))
        groups.setdefault(key, []).append(r)
    out = []
    for key, rs in groups.items():
        g = {"params": dict(key), "seeds": len(rs), "cases": {}}
        for n in sw["meta"]["cases"]:
            cs = [r["cases"].get(n, {}) for r in rs]
            ok = [c for c in cs if not c.get("error") and c.get("score") is not None]
            if not ok:
                continue
            mean = lambda k: round(statistics.mean(c[k] for c in ok), 1)  # noqa: E731
            g["cases"][n] = {"score_mean": mean("score"), "score_best": min(c["score"] for c in ok),
                             "route_mean": mean("score_route"), "vias_mean": mean("vias_signal"),
                             "mm_mean": mean("total_mm"), "gate": f"{sum(1 for c in ok if c.get('gate'))}/{len(cs)}"}
        g["route_mean_total"] = round(sum(c["route_mean"] for c in g["cases"].values()), 1)
        g["score_mean_total"] = round(sum(c["score_mean"] for c in g["cases"].values()), 1)
        out.append(g)
    return sorted(out, key=lambda g: g["route_mean_total"])


def seed_groups_md(sw: dict) -> list:
    names = sw["meta"]["cases"]
    keys = [k for k in sw["meta"]["grid"] if k != SEED_KEY]
    lines = ["## 按种子汇总", "",
             "同一组参数、不同布线顺序种子的结果合在一起看。按「布线分」均值合计排序；布线分是综合分去掉差分对一项，"
             "差分对受布线顺序影响很大，单独看。每块板一格：布线分均值 / 综合分均值（最好） / 信号过孔均值 / 线长均值 mm / 门槛通过数。", "",
             "| " + " | ".join(k.split(".")[-1] for k in keys) + " | 种子数 | 布线分合计 | 综合分合计 | " + " | ".join(names) + " |",
             "|" + "---|" * (len(keys) + 3 + len(names))]
    for g in seed_groups(sw):
        cells = []
        for n in names:
            c = g["cases"].get(n)
            cells.append("—" if not c else f"{c['route_mean']} / {c['score_mean']}（{c['score_best']}） / {c['vias_mean']} / "
                                         f"{c['mm_mean']:.0f} / {c['gate']}")
        lines.append("| " + " | ".join(str(g["params"].get(k, "")) for k in keys)
                     + f" | {g['seeds']} | {g['route_mean_total']} | {g['score_mean_total']} | " + " | ".join(cells) + " |")
    return lines
