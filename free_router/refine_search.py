"""Bounded re-routing of one declared pair against the current explicit copper."""
from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys

from . import bench, critical
from .dsn import read_dsn
from .io_easyeda import _dsn_layer


# The first two modes vary only the joint search's mid-route via switch.
MODES = {"planar": (0.10, 0.8, False), "mid": (0.10, 0.8, True), "fine": (0.075, 1.4, True)}


def locked_dsn(text, board, target, *, contact_log=None, body_log=None):
    """Replace no placement. Project retained copper into an empty, rule-prepared DSN."""
    root = critical._pcb(critical._tree(text))
    if root.kids("wiring"):
        raise ValueError("Expected a prepared DSN without wiring")
    parsed = read_dsn(text)
    layers = {_dsn_layer(k): k for k in parsed["layers"]}
    dx, dy = board.source["dsn_to_board_offset"]
    pads = [atom[0].strip('"') for struct in root.kids("structure")
            for node in struct.kids("via") for atom in node.atoms()[1:]]
    if board.arcs or set(layers) != set(board.layers):
        raise ValueError("Need matching layers and straight copper")
    wires = [dict(net=s.net, layer=layers[s.layer], width=s.w,
                  pts=[(s.x1 - dx, s.y1 - dy), (s.x2 - dx, s.y2 - dy)])
             for s in board.segs if s.net not in target and s.length > 0]
    vias = []
    for v in board.vias:
        if v.net in target:
            continue
        choices = []
        for key in pads:
            pad = parsed["padstacks"].get(key)
            if (pad and pad["layers"] == set(parsed["layers"]) and pad["shapes"]
                    and all(g.kind == "circle" and g.points == ((0., 0.),)
                            and math.isclose(2*g.radius, v.d, abs_tol=1e-5) for g in pad["shapes"])):
                choices.append(key)
        if len(choices) != 1:
            raise ValueError(f"No unique through-via padstack for {v.d} mil")
        vias.append(dict(net=v.net, x=v.x-dx, y=v.y-dy, padstack=choices[0]))
    if contact_log is not None:
        from .pad_contact import contacts, register
        wires = register(wires, vias, contacts(parsed, board, layers), contact_log,
                         grid_mil=parsed.get("grid_mil"))
    if body_log is not None:
        from .pad_contact import contacts, register_bodies
        wires = register_bodies(wires, vias, contacts(parsed, board, layers), body_log)
    return critical.inject_wiring(text, {"wires": wires, "vias": vias})


def generate(board, pair, directory, mode, router, prep, timeout):
    """Return the local trial and its process/clearance evidence, including failures."""
    directory.mkdir(parents=True)
    target = {pair["p"], pair["n"]}
    spec = dict(board.source["spec"], diff_pairs=[pair])
    raw = Path(board.source["dsn"]).read_text(encoding="utf-8")
    if any(node.kids("plane") for node in critical._pcb(critical._tree(raw)).kids("structure")):
        # Keep the export's real plane cutouts. Do not add a second solid plane on top.
        spec["dsn_planes"] = "off"
    for key in ("route_validation", "prewires"):
        spec.pop(key, None)
    grid, breakout, mid = MODES[mode]
    params = {k: str(v).lower() if isinstance(v, bool) else str(v)
              for k, v in spec.get("router_params", {}).items()
              if k not in ("autorouter.max_passes", "job_timeout", "optimizer.enabled", "optimizer.max_threads")}
    params.update({
        "autorouter.priority_net_classes": ",".join(sorted(target)),
        "autorouter.pair_joint_route": "true",
        "autorouter.pair_joint_midroute_vias": str(mid).lower(),
        "autorouter.pair_joint_grid_mm": str(grid),
        "autorouter.pair_joint_timeout_ms": str(min(10000, timeout*500)),
        "autorouter.pair_joint_max_expansions": "200000",
        "autorouter.pair_joint_breakout_max_mm": str(breakout),
        "autorouter.stagnation_pass_limit": "2",
        "autorouter.residual_repair_max_open": "12",
    })
    spec["router_params"] = params
    plan = directory / "floorplan.json"
    plan.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    dsn, ses = directory / "trial.dsn", directory / "route.ses"
    with (directory / "prepare.log").open("wb") as log:
        subprocess.run([sys.executable, "-B", str(prep), str(board.source["dsn"]), str(dsn), str(plan)],
                       stdout=log, stderr=subprocess.STDOUT, timeout=45, check=True)
    source = locked_dsn(dsn.read_text(encoding="utf-8"), board, target)
    dsn.write_text(source, encoding="utf-8")
    cmd = bench.router_args(str(router), str(dsn), str(ses), 3, timeout, params=params)
    result = bench.run_router(cmd, str(directory / "route.log"), timeout)
    (directory / "router.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    ok = not result.get("timed_out") and critical._stage_result_passes(result)
    return ses if ok else None, result
