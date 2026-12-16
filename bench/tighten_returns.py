"""Shorten the worst return by rerouting its owning pair under a tighter return limit.

Each round finds the layer transition with the longest return, withholds the
differential pair that owns it, lowers ``si_return_via_mil`` in that fixture to
``--target`` and reroutes the pair with ``route-pairs``. The router then has to
place the pair's transitions and any new stitches together. A round is kept
only when the worst return gets shorter and the smallest ground margin does
not. ``fit-ground`` then polishes the stitches of the accepted copy, under the
original acceptance limit.

Every subprocess has a timeout, and on expiry the whole process tree, Java
router included, is killed.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from free_router import fit_ground
from free_router.io_easyeda import load_workdir
from free_router.link_job import require
from free_router.refine import pair_nets, quality
from free_router.si import run_si

LIMIT = "si_return_via_mil"


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _write(path, data):
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _run(cmd, timeout, env=None):
    """Run a bounded child process; kill its whole tree if it overruns."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            proc.kill()
        proc.communicate()
        return None, "timeout"
    last = (out.strip().splitlines() or [""])[-1]
    return proc.returncode, last if proc.returncode == 0 else (last or err.strip()[-400:])


def objectives(work, goal, limit=None):
    """Objective summary and return table under an explicit acceptance limit."""
    board = load_workdir(work)
    if limit is not None:
        board.source["spec"].setdefault("analysis", {})[LIMIT] = limit
    cfg = board.source["plane_feedback"]
    rows = run_si(board)["return_paths"]
    return board, fit_ground.summary(board, cfg, goal), rows


def owner(board, net):
    for d in board.diff_pairs:
        if net in pair_nets(d):
            return d["name"]
    return None


def pair_report(board, names, z):
    out = {}
    for d in board.diff_pairs:
        if d["name"] in names:
            path = quality(board, d, z)["path"]
            out[d["name"]] = {
                "skew_mm": round(path["skew_mm"], 5),
                "symmetric": path["symmetric"],
                "length_mm": round(
                    sum(((s.x2 - s.x1) ** 2 + (s.y2 - s.y1) ** 2) ** 0.5 * s.scale
                        for s in board.segs if s.net in pair_nets(d)) * 0.0254,
                    4,
                ),
            }
    return out


def accept_copy(source, routed, dest):
    """Routed copper with the input's floorplan, after checking only expected keys differ."""
    a, b = _read(Path(source) / "floorplan.json"), _read(Path(routed) / "floorplan.json")
    for key in set(a) | set(b):
        if a.get(key) == b.get(key):
            continue
        if key == "analysis":
            x, y = dict(a[key]), dict(b[key])
            x.pop(LIMIT, None), y.pop(LIMIT, None)
            require(x == y, "Unexpected analysis change")
        elif key == "net_rules":
            x, y = a[key], b[key]
            require(set(x) == set(y), "Changed net rule set")
            for net in x:
                if x[net] != y[net]:
                    p, q = dict(x[net]), dict(y[net])
                    p.pop("ground_fanout", None), q.pop("ground_fanout", None)
                    require(p == q, f"Unexpected net rule change on {net}")
        else:
            raise ValueError(f"Unexpected floorplan change: {key}")
    dest.mkdir(parents=True)
    for f in Path(routed).iterdir():
        if f.is_file() and f.name != "report.json":
            shutil.copyfile(f, dest / f.name)
    shutil.copyfile(Path(source) / "floorplan.json", dest / "floorplan.json")
    return dest


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--work", required=True, help="routed workdir with calibrated plane feedback")
    p.add_argument("--target", type=float, required=True, help="return distance goal in mil")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--margin-goal", type=float, default=3.0)
    p.add_argument("--layer-z", required=True)
    p.add_argument("--channels", required=True)
    p.add_argument("--check-clearance", nargs=2, required=True, metavar=("ROUTER", "DSN_PREP"))
    p.add_argument("--route-args", nargs=argparse.REMAINDER, default=[],
                   help="remaining arguments are passed to route-pairs")
    p.add_argument("--timeout", type=int, default=1800, help="seconds per child process")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    out = Path(a.out)
    require(not out.exists(), "Use a new output directory")
    require(0 < a.target <= 100 and 1 <= a.rounds <= 8, "Invalid bounds")
    out.mkdir(parents=True)
    z = _read(a.layer_z)
    py = [sys.executable, "-B", "-m"]
    shared = ["--layer-z", a.layer_z, "--channels", a.channels, "--check-clearance", *a.check_clearance]
    current = Path(a.work)
    base = _read(current / "floorplan.json").get("analysis", {}).get(LIMIT)
    rounds = []
    for k in range(a.rounds):
        board, before, rows = objectives(current, a.margin_goal, base)
        worst = max(rows, key=lambda r: r["nearest_mil"])
        row = {"round": k, "input": str(current), "before": before, "worst": worst["net"],
               "at": worst["at"], "tracks_sha256": _sha(current / "tracks.json")}
        rounds.append(row)
        if worst["nearest_mil"] <= a.target:
            row["stop"] = "Target met"
            break
        pair = owner(board, worst["net"])
        if not pair:
            row["stop"] = "Worst return has no owning pair"
            break
        row["pair"] = pair
        fixture = out / f"r{k}-{pair}-open"
        code, msg = _run(py + ["bench.withhold_pairs", "--work", str(current), "--pairs", pair,
                               "--strip-route-hints", "--preserve-ground-rules", "--preserve-connector-widths",
                               "--preserve-pin-widths", "--out", str(fixture)], a.timeout)
        require(code == 0, f"Fixture failed: {msg}")
        floor = _read(fixture / "floorplan.json")
        floor.setdefault("analysis", {})[LIMIT] = a.target
        _write(fixture / "floorplan.json", floor)
        routed = out / f"r{k}-{pair}-routed"
        code, msg = _run(py + ["free_router", "route-pairs", "--work", str(fixture), *shared,
                               "--plane-full-width", *a.route_args, "--out", str(routed)], a.timeout)
        row["route"] = msg if code is None else (json.loads(msg) if msg.startswith("{") else msg)
        if code != 0:
            row["stop"] = "Reroute failed under the tighter limit"
            break
        accepted = accept_copy(current, routed, out / f"r{k}-{pair}-accept")
        after_board, after, _ = objectives(accepted, a.margin_goal, base)
        row["rerouted"] = after
        row["pairs"] = {"before": pair_report(board, {pair}, z), "after": pair_report(after_board, {pair}, z)}
        if not (after["worst_return_mil"] < before["worst_return_mil"] - 1e-7
                and after["minimum_margin_mil"] >= before["minimum_margin_mil"] - 1e-7):
            row["stop"] = "Reroute did not improve without margin loss"
            break
        polished = out / f"r{k}-{pair}-ground"
        code, msg = _run(py + ["free_router", "fit-ground", "--work", str(accepted), *shared,
                               "--reference-gap", "12.5", "--margin-goal", str(a.margin_goal),
                               "--target-mil", str(a.target), "--out", str(polished)], a.timeout)
        row["ground"] = msg if code is None or not msg.startswith("{") else json.loads(msg)
        if code == 0:
            code, _ = _run(py + ["free_router", "fit-ground", "--work", str(accepted), *shared,
                                 "--reference-gap", "12.5", "--margin-goal", str(a.margin_goal),
                                 "--target-mil", str(a.target), "--out", str(polished), "--verify"], a.timeout)
            require(code == 0, "Ground fit replay failed")
            current = polished
        else:
            current = accepted
        row["result"] = str(current)
        row["after"] = objectives(current, a.margin_goal, base)[1]
    final = {"schema": "tighten-returns/v1", "target_mil": a.target, "margin_goal_mil": a.margin_goal,
             "input": a.work, "result": str(current), "rounds": rounds,
             "result_tracks_sha256": _sha(current / "tracks.json")}
    _write(out / "report.json", final)
    print(json.dumps({"result": str(current), "rounds": len(rounds),
                      "stop": rounds[-1].get("stop"), "after": rounds[-1].get("after", rounds[-1]["before"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
