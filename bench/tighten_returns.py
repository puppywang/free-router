"""Shorten the worst return by rerouting its owning pair under a tighter return limit.

Each round finds the layer transition with the longest return, withholds the
differential pair that owns it, lowers ``si_return_via_mil`` in that fixture to
``--target`` and reroutes the pair with ``route-pairs``. The router then has to
place the pair's transitions and any new stitches together. A round is kept
only when the worst return gets shorter and the smallest ground margin does
not. ``fit-ground`` then polishes the stitches of the accepted copy, under the
original acceptance limit.

When the owning pair alone cannot be rerouted, the failed route report names
what blocked its search. The neighbouring pairs with the most obstacle hits are
then released together with the owner, one at a time, up to ``--neighbours``.
Single-ended nets are released only when they appear among the obstacles and
are listed in ``--movable-nets``, so clock or other sensitive nets never move.

Every subprocess has a timeout, and on expiry the whole process tree, Java
router included, is killed.
"""

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

from free_router import branch_route, fit_ground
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
        if d["name"] not in names:
            continue
        try:
            path = quality(board, d, z)["path"]
            row = {"skew_mm": round(path["skew_mm"], 5), "symmetric": path["symmetric"]}
        except ValueError:
            # Mirrored connector pairs have a surface and a plated branch per leg.
            q = branch_route.branch_quality(board, d, z)
            row = {"skew_mm": {k: round(v, 5) for k, v in q["skew_mm"].items()},
                   "worst_mm": round(q["worst_mm"], 5), "max_skew_mm": q["max_skew_mm"]}
        row["length_mm"] = round(
            sum(((s.x2 - s.x1) ** 2 + (s.y2 - s.y1) ** 2) ** 0.5 * s.scale
                for s in board.segs if s.net in pair_nets(d)) * 0.0254,
            4,
        )
        out[d["name"]] = row
    return out


OBSTACLE_KEYS = ("obstacles", "channel_obstacles", "routing_obstacles")


def blockers(report, board, owner, movable=()):
    """Neighbour pairs and movable nets that blocked ``owner``'s searches, most hits first."""
    pair_of = {net: d["name"] for d in board.diff_pairs for net in pair_nets(d)}
    pairs, nets = Counter(), Counter()
    for attempt in report.get("attempts", []):
        for search in attempt.get("searches", []):
            if search.get("name") != owner:
                continue
            for key in OBSTACLE_KEYS:
                rows = search.get(key) or []
                for name, hits in rows.items() if isinstance(rows, dict) else rows:
                    net = name.split("@", 1)[0]
                    if pair_of.get(net, owner) != owner:
                        pairs[pair_of[net]] += hits
                    elif net in movable:
                        nets[net] += hits
    return [p for p, _ in pairs.most_common()], [n for n, _ in nets.most_common()]


def attempts_after(failed, board, owner, neighbours, movable):
    """Release plans to try once the owner alone failed: movable nets first, then each neighbour."""
    pairs, nets = blockers(failed, board, owner, movable)
    plans = [([owner], nets)] if nets else []
    return plans + [([owner, p], nets) for p in pairs[:neighbours]]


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


def main(argv=None):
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
    p.add_argument("--neighbours", type=int, default=3,
                   help="blocking pairs to try releasing with the owner after it fails alone")
    p.add_argument("--movable-nets", nargs="*", default=[],
                   help="single-ended nets that may be rerouted when they block the owner")
    p.add_argument("--max-growth-mm", type=float, default=1.0,
                   help="reject a reroute that lengthens any released pair by more than this")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    out = Path(a.out)
    require(not out.exists(), "Use a new output directory")
    require(0 < a.target <= 100 and 1 <= a.rounds <= 8 and 0 <= a.neighbours <= 6
            and 0 <= a.max_growth_mm <= 20, "Invalid bounds")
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
        row["attempts"] = []
        plans, accepted = [([pair], [])], None
        while plans and accepted is None:
            pairs, nets = plans.pop(0)
            tag = "+".join(pairs + nets)
            fixture = out / f"r{k}-{tag}-open"
            cmd = py + ["bench.withhold_pairs", "--work", str(current), "--pairs", *pairs,
                        "--strip-route-hints", "--preserve-ground-rules", "--preserve-connector-widths",
                        "--preserve-pin-widths", "--out", str(fixture)]
            code, msg = _run(cmd + (["--nets", *nets] if nets else []), a.timeout)
            require(code == 0, f"Fixture failed: {msg}")
            floor = _read(fixture / "floorplan.json")
            floor.setdefault("analysis", {})[LIMIT] = a.target
            _write(fixture / "floorplan.json", floor)
            routed = out / f"r{k}-{tag}-routed"
            code, msg = _run(py + ["free_router", "route-pairs", "--work", str(fixture), *shared,
                                   "--plane-full-width", *a.route_args, "--out", str(routed)], a.timeout)
            trial = {"pairs": pairs, "nets": nets,
                     "route": msg if code is None else (json.loads(msg) if msg.startswith("{") else msg)}
            row["attempts"].append(trial)
            if code != 0:
                trial["result"] = "Reroute failed under the tighter limit"
                if pairs == [pair] and not nets and (routed / "report.json").exists():
                    plans = attempts_after(_read(routed / "report.json"), board, pair,
                                           a.neighbours, set(a.movable_nets))
                    trial["next"] = [p + n for p, n in plans]
                continue
            candidate = accept_copy(current, routed, out / f"r{k}-{tag}-accept")
            after_board, after, _ = objectives(candidate, a.margin_goal, base)
            trial["rerouted"] = after
            metrics = {"before": pair_report(board, set(pairs), z), "after": pair_report(after_board, set(pairs), z)}
            trial["pair_metrics"] = metrics
            growth = max(metrics["after"][n]["length_mm"] - metrics["before"][n]["length_mm"] for n in pairs)
            trial["max_pair_growth_mm"] = round(growth, 4)
            if growth > a.max_growth_mm + 1e-9:
                trial["result"] = "A released pair grew beyond --max-growth-mm"
            elif (after["worst_return_mil"] < before["worst_return_mil"] - 1e-7
                    and after["minimum_margin_mil"] >= before["minimum_margin_mil"] - 1e-7):
                trial["result"] = "Accepted"
                accepted = candidate
            else:
                trial["result"] = "No improvement without margin loss"
        if accepted is None:
            row["stop"] = "No release plan improved under the tighter limit"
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
    final = {"schema": "tighten-returns/v2", "target_mil": a.target, "margin_goal_mil": a.margin_goal,
             "neighbours": a.neighbours, "movable_nets": a.movable_nets, "max_growth_mm": a.max_growth_mm,
             "input": a.work, "result": str(current), "rounds": rounds,
             "result_tracks_sha256": _sha(current / "tracks.json")}
    _write(out / "report.json", final)
    print(json.dumps({"result": str(current), "rounds": len(rounds),
                      "stop": rounds[-1].get("stop"), "after": rounds[-1].get("after", rounds[-1]["before"])}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
