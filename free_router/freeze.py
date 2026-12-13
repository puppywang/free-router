"""Compare two frozen copper representations, without running the autorouter."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import bench, critical
from .dsn import read_dsn
from .io_easyeda import find_inputs, load_workdir
from .refine_search import locked_dsn
from .via_contacts import audit


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _inspect(router, folder):
    path = folder / "physical.json"
    cmd = [
        *bench.router_cmd(router),
        "-de",
        str(folder / "input.dsn"),
        "-drc",
        str(path),
        "--router.exact_copper=true",
        "--gui.enabled=false",
        "--usage_and_diagnostic_data.disable_analytics=true",
        "--profile.allow_telemetry=false",
    ]
    with (folder / "physical.log").open("wb") as log:
        subprocess.run(
            cmd,
            env={**os.environ, "FREEROUTING__USER_DATA_PATH": bench.router_userdata()},
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=120,
            check=True,
        )
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if data["source"] != "input.dsn" or data["coordinateUnits"] != "mm":
        raise ValueError("Unexpected DRC source or units")
    return data


def _clearances(data):
    return Counter(
        (
            r["type"],
            r["severity"],
            r["description"],
            tuple(sorted((i["description"], i["pos"]["x"], i["pos"]["y"]) for i in r["items"])),
        )
        for r in data["violations"]
        if r["type"] in {"clearance", "holeClearance"}
    )


def compare(raw, registered):
    """Retain both reports. Diagnostic differences never override raw sign-off gates."""
    before, after = map(_clearances, (raw, registered))
    result = dict(
        clearances_added=list((after - before).elements()), clearances_removed=list((before - after).elements())
    )
    for tag, r in (("raw", raw), ("registered", registered)):
        result[tag] = dict(
            disconnected_groups=len(r["unconnectedItems"]),
            violations=Counter(row["type"] for row in r["violations"]),
        )
    return result


def landing_review(data, before, after):
    """Reject new dangling via sites and opens on newly routed tracks.

    Only use the body-contact reconstruction for dangling ends. Earlier
    representations can miss a legitimate landing in the middle of a trace.
    """
    if data.get("coordinateUnits") != "mm":
        raise ValueError("Expected frozen landing positions in mm")

    def tracks(board):
        return Counter((s.net, s.layer, s.x1, s.y1, s.x2, s.y2, s.w) for s in board.segs)

    names = {key[0] for key in tracks(after) - tracks(before)}
    new = [v for v in after.vias if v not in before.vias]

    def on_target(item):
        return any(f"[{name}]" in item["description"] for name in names)

    for row in data["unconnectedItems"]:
        if any(on_target(i) for i in row["items"]):
            raise ValueError("Frozen open on rerouted net")
    for row in data["violations"]:
        if row["type"] not in ("track_dangling", "via_dangling"):
            continue
        if not row.get("items"):
            raise ValueError("Missing frozen landing evidence")
        for item in row["items"]:
            if on_target(item):
                raise ValueError("Frozen dangling copper on rerouted net")
            if row["type"] == "via_dangling" and new:
                dx, dy = after.source["dsn_to_board_offset"]
                x, y = item["pos"]["x"], item["pos"]["y"]
                # Freerouting rounds DRC positions to hundredths of a millimeter.
                if not math.isfinite(math.hypot(x, y)):
                    raise ValueError("Invalid frozen via location")
                if any(math.hypot((v.x - dx) * 0.0254 - x, (v.y - dy) * 0.0254 - y) <= 0.01 for v in new):
                    raise ValueError("New or moved via is dangling in frozen copper")
    return dict(changed_track_nets=sorted(names), new_or_moved_vias=len(new))


def checked_reports(folder, work):
    """Return all three physical reports only if bound to the exact copper snapshot."""
    folder = Path(folder).resolve()
    manifest = json.loads((folder / "report.json").read_bytes())
    paths = find_inputs(str(work))
    for key in ("board", "tracks", "floorplan", "dsn", "sch"):
        if not paths.get(key) and key == "sch":
            continue
        path = Path(paths[key]).resolve()
        if manifest["inputs"].get(str(path)) != _sha(path):
            raise ValueError("Physical input mismatch on " + key)
    reports = {}
    for mode in ("raw", "registered", "bodies"):
        hashes = manifest["outputs"][mode]
        dsn = folder / mode / "input.dsn"
        payload = (folder / mode / "physical.json").read_bytes()
        if (
            _sha(dsn) != hashes["dsn_sha256"]
            or hashlib.sha256(payload).hexdigest() != hashes["physical_sha256"]
        ):
            raise ValueError("Changed frozen DRC evidence for " + mode)
        data = json.loads(payload)
        if data["source"] != "input.dsn" or data["coordinateUnits"] != "mm":
            raise ValueError("Unexpected frozen DRC source or units")
        reports[mode] = data
    return reports


def through_stacks(text, board):
    """Represent actual additional circular through-vias in a frozen import only."""
    root = critical._pcb(critical._tree(text))
    parsed = read_dsn(text)
    nodes = [n for s in root.kids("structure") for n in s.kids("via")]
    keys = {a[0].strip('"') for n in nodes for a in n.atoms()[1:]}
    layers = parsed["layers"]
    existing = set()
    for name in keys:
        pad = parsed["padstacks"].get(name)
        if not pad or pad["layers"] != set(layers) or not pad["shapes"]:
            continue
        shapes = pad["shapes"]
        if all(
            s.kind == "circle" and s.points == ((0.0, 0.0),) and s.radius == shapes[0].radius for s in shapes
        ):
            existing.add(2 * shapes[0].radius)
    missing = sorted({v.d for v in board.vias if not any(abs(v.d - d) < 1e-5 for d in existing)})
    if not missing:
        return text, []
    if len(nodes) != 1 or len(root.kids("library")) != 1 or not existing:
        raise ValueError("Expected a declared circular through-via family")
    if any(not 0 < v.drill < v.d or not math.isfinite(v.d) for v in board.vias if v.d in missing):
        raise ValueError("Invalid additional through-via dimensions")
    names = []
    entries = []
    for i, d in enumerate(missing):
        name = f"frozen_through_{i}"
        if name in parsed["padstacks"] or name in keys:
            raise ValueError("Conflicting frozen padstack name")
        names.append(name)
        value = d / critical._dsn_unit_mil(root)
        circles = " ".join(f"(shape (circle {critical._q(layer)} {value:.12g}))" for layer in layers)
        entries.append(f"(padstack {name} {circles})")
    at = nodes[0].e - 1
    lib = root.kids("library")[0].e - 1
    return critical._splice(
        text, [(at, at, " " + " ".join(names)), (lib, lib, " " + " ".join(entries))]
    ), missing


def run(args, *, emit=True):
    f = find_inputs(args.work)
    if not all(f[k] for k in ("board", "tracks", "floorplan", "dsn")):
        raise ValueError("Expected an original DSN and matching routed board snapshot")
    files = [f[k] for k in ("board", "tracks", "floorplan", "dsn", "sch")] + [args.dsn_prep, args.router]
    inputs = {str(Path(p).resolve()): _sha(p) for p in files if p}
    board = load_workdir(args.work)
    raw = Path(f["dsn"]).read_text(encoding="utf-8")
    spec = {k: v for k, v in board.source["spec"].items() if k not in ("prewires", "route_validation")}
    if any(s.kids("plane") for s in critical._pcb(critical._tree(raw)).kids("structure")):
        spec["dsn_planes"] = "off"
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    plan, prepared = out / "floorplan.json", out / "prepared.dsn"
    plan.write_text(json.dumps(spec), encoding="utf-8")
    with (out / "prep.log").open("wb") as log:
        subprocess.run(
            [sys.executable, "-B", args.dsn_prep, f["dsn"], str(prepared), str(plan)],
            check=True,
            timeout=60,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    text = prepared.read_text(encoding="utf-8")
    text, extra = through_stacks(text, board)
    report = dict(inputs=inputs, scope="Frozen DSN A/B diagnostics only", outputs={}, added_padstack_mil=extra)
    landings = audit(board)
    (out / "via-contacts.json").write_text(json.dumps(landings, indent=2), encoding="utf-8")
    report["via_contacts"] = {k: v for k, v in landings.items() if k != "contacts"}
    observations = []
    contacts = []
    bodies = []
    cases = [("raw", None, None), ("registered", contacts, None)]
    if args.body_contacts:
        cases.append(("bodies", [], bodies))
    for tag, log, body_log in cases:
        folder = out / tag
        folder.mkdir()
        file = folder / "input.dsn"
        file.write_text(locked_dsn(text, board, set(), contact_log=log, body_log=body_log), encoding="utf-8")
        hashes = report["outputs"][tag] = {"dsn_sha256": _sha(file)}
        if args.router:
            observations.append(_inspect(args.router, folder))
            hashes["physical_sha256"] = _sha(folder / "physical.json")
            if _sha(file) != hashes["dsn_sha256"]:
                raise ValueError("Frozen input changed during DRC")
    if any(_sha(p) != h for p, h in inputs.items()):
        raise ValueError("Snapshot changed during DRC")
    if observations:
        report["diagnostics"] = compare(*observations[:2])
        if args.body_contacts:
            report["body_diagnostics"] = compare(observations[0], observations[2])
    if args.body_contacts:
        report["body_contacts"] = Counter(r["kind"] for r in bodies)
        (out / "body-contacts.json").write_text(json.dumps(bodies, indent=2), encoding="utf-8")
    report["registered_tips"] = len(contacts)
    (out / "contacts.json").write_text(json.dumps(contacts, indent=2), encoding="utf-8")
    (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    if emit:
        print(
            json.dumps(
                {
                    "out": str(out),
                    "registered_tips": len(contacts),
                    "scope": report["scope"],
                    "drc_run": bool(observations),
                }
            )
        )
    return 0
