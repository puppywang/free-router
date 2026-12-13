"""Create a reproducible open-net fixture, excluding all target traces and vias."""

import argparse
import hashlib
import json
import math
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from free_router import (
    critical,
    feed_routes,
    ground_routes,
    input_routes,
    planar_routes,
    rail_routes,
)
from free_router.control_maze import eligible, protected
from free_router.copper import pad_copper_distance
from free_router.io_easyeda import find_inputs, load_workdir
from free_router.layout_relief import relocate, snapshot
from free_router.model import is_gnd
from free_router.spacing import editor_gaps


def without_wiring(payload):
    """For isolated benchmarks use tracks.json as the only explicit routing input."""
    text = payload.decode("utf-8-sig")
    nodes = critical._pcb(critical._tree(text)).kids("wiring")
    cleared = critical._splice(text, [critical._cut(text, node) for node in nodes])
    return cleared.encode("utf8"), sum(len(n.kids()) for n in nodes)


def terminal_rules(board, floor):
    """Keep only the declared width of an IC pin-to-via escape, never its route or via location."""
    floor = deepcopy(floor)
    nets = board.nets()
    table = floor.get("net_rules", {})
    pre = floor.get("prewires") or {}
    for row in pre.get("wires", ()):
        net = row["net"]
        width = row.get("width")
        rule = table.get(net, {})
        path = row.get("points", ())
        if (
            type(width) not in (int, float)
            or width <= 0
            or not floor.get("min_width", 0) <= width < rule.get("width", 0)
            or len(path) < 2
        ):
            continue
        pads = [
            p for p in nets.get(net, ()) if any(math.dist((p.x, p.y), pt) <= 0.1 for pt in (path[0], path[-1]))
        ]
        if len(pads) != 1 or not board.comps[pads[0].comp].is_ic:
            continue
        pin = pads[0]
        other = path[-1] if math.dist((pin.x, pin.y), path[0]) <= 0.1 else path[0]
        if math.dist((pin.x, pin.y), other) <= 0.1:
            continue
        if not any(
            v["net"] == net and v.get("at") and math.dist(v["at"], other) <= 0.1 for v in pre.get("vias", ())
        ):
            continue
        widths = rule.setdefault("pin_escape_widths", {})
        if widths.setdefault(pads[0].key, width) != width:
            raise ValueError("Conflicting escape widths at " + pads[0].key)
    return floor


def connector_rules(board, floor):
    """Keep widths at mixed-contact power connectors. Discard the mating pin and all route geometry."""
    floor = deepcopy(floor)
    nets = board.nets()
    for row in (floor.get("prewires") or {}).get("wires", ()):
        name = row["net"]
        rule = floor.get("net_rules", {}).get(name, {})
        width = row.get("width")
        path = row.get("points", ())
        if (
            type(width) not in (int, float)
            or width <= 0
            or not floor.get("min_width", 0) <= width < rule.get("width", 0)
            or len(path) < 2
        ):
            continue
        ends = [
            p for p in nets.get(name, ()) if any(math.dist((p.x, p.y), pt) <= 0.1 for pt in (path[0], path[-1]))
        ]
        if not ends or not board.comps[ends[0].comp].is_connector:
            continue
        if len(ends) == 2 and ends[0].comp == ends[1].comp and ends[0].through != ends[1].through:
            p = next(p for p in ends if not p.through)
        elif len(ends) == 1 and ends[0].through and math.dist(path[0], path[-1]) > 0.1:
            p = ends[0]
        else:
            continue
        if rule.setdefault("connector_escape_widths", {}).setdefault(p.key, width) != width:
            raise ValueError("Conflicting connector widths at " + p.key)
    return floor


def ground_rules(board, floor):
    """Keep terminal gauges and the count of declared thermal holes, never their positions."""
    floor = deepcopy(floor)
    pre = floor.get("prewires") or {}
    for name, layers in board.planes.items():
        if not is_gnd(name) or len(layers) < 2:
            continue
        cfg = floor.get("net_rules", {}).get(name, {})
        if not cfg.get("width") or not cfg.get("clearance"):
            continue
        pads = [p for p in board.nets().get(name, ()) if not p.through]
        gauges = {}
        for row in pre.get("wires", ()):
            if row["net"] != name or not row.get("points") or row["width"] <= cfg["width"]:
                continue
            for p in pads:
                if any(math.dist((p.x, p.y), q) <= 0.1 for q in (row["points"][0], row["points"][-1])):
                    gauges[p.key] = max(row["width"], gauges.get(p.key, 0))
        thermal = {}
        for p in pads:
            if not board.comps[p.comp].is_ic or len(p.layers) != 1:
                continue
            face = next(iter(p.layers))
            locations = {
                tuple(v["at"])
                for v in pre.get("vias", ())
                if v["net"] == name and v.get("at") and pad_copper_distance(p, face, *v["at"]) == 0
            }
            if len(locations) >= 4:
                thermal[p.key] = len(locations)
        cfg["ground_fanout"] = dict(terminal_widths=gauges, thermal_counts=thermal)
    return floor


def select_routable(board, strip_hints=False):
    """Classify a detached copy. Do not use previous route geometry to choose targets."""
    wired = {s.net for s in board.segs}
    spec = dict(board.source.get("spec", {}))
    if strip_hints:
        spec.pop("prewires", None)
    opened = replace(board, segs=[], vias=[], source=dict(board.source, spec=spec))
    groups = opened.nets()
    available = wired - protected(opened) - set(opened.planes)
    selected = set()
    for d in opened.diff_pairs:
        legs = {d["p"], d["n"]}
        if (
            len(legs) == 2
            and legs <= available
            and len({len(groups.get(k, ())) for k in legs}) == 1
            and len(groups.get(d["p"], ())) in (2, 3)
        ):
            selected.update(legs)
    selected |= eligible(opened, ()) & wired
    selected.update(planar_routes.infer(opened, wired - selected, ()))
    selected.update(feed_routes.infer(opened, wired - selected, ()))
    selected.update(rail_routes.infer(opened, wired - selected, ()))
    selected.update(input_routes.infer(opened, wired - selected, ()))
    selected.update(ground_routes.infer(opened, wired - selected, ()))
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True)
    parser.add_argument("--pairs", nargs="+", default=[])
    parser.add_argument(
        "--preserve-ground-rules",
        action="store_true",
        help="enable plane fanout and retain the approved thermal hole counts and ground terminal widths",
    )
    parser.add_argument(
        "--preserve-connector-widths",
        action="store_true",
        help="keep mixed-contact connector pin widths without the original connections",
    )
    parser.add_argument(
        "--preserve-pin-widths",
        action="store_true",
        help="keep IC pin escape widths from protected fanout declarations without their geometry",
    )
    parser.add_argument(
        "--all-routable",
        action="store_true",
        help="select complete paired, ordinary, single-face and switched-feed targets automatically",
    )
    parser.add_argument(
        "--strip-route-hints",
        action="store_true",
        help="remove target prewires and the redundant DSN wiring section from the isolated test fixture",
    )
    parser.add_argument("--nets", nargs="+", default=[], help="also remove every track and via on these nets")
    parser.add_argument(
        "--shift-components",
        action="append",
        nargs="+",
        help="offset detached components by DX DY in mil followed by references, repeat for different shifts",
    )
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    files = find_inputs(args.work)
    blob = {k: Path(p).read_bytes() for k, p in files.items() if p}
    floor = json.loads(blob["floorplan"])
    if args.preserve_ground_rules:
        if not args.strip_route_hints:
            parser.error("--preserve-ground-rules requires --strip-route-hints")
        floor = ground_rules(load_workdir(args.work), floor)
    if args.preserve_connector_widths:
        if not args.strip_route_hints:
            parser.error("--preserve-connector-widths requires --strip-route-hints")
        floor = connector_rules(load_workdir(args.work), floor)
    if args.preserve_pin_widths:
        if not args.strip_route_hints:
            parser.error("--preserve-pin-widths requires --strip-route-hints")
        floor = terminal_rules(load_workdir(args.work), floor)
    pairs = {p["name"]: p for p in floor.get("diff_pairs", ())}
    names = {pairs[key][leg] for key in args.pairs for leg in ("p", "n")}
    names.update(args.nets)
    if args.all_routable:
        if names:
            parser.error("Use either --all-routable or explicit pairs and nets")
        source_board = load_workdir(args.work)
        source_board.source["spec"] = floor
        names = select_routable(source_board, args.strip_route_hints)
    if not names:
        parser.error("Provide at least one pair or net")
    source = json.loads(blob["tracks"])
    if source.get("arcs") or names - {s[0] for s in source["lines"]}:
        raise ValueError("Require a straight-track fixture with existing copper on each requested net")
    outputs = {"arcs": []}
    stats = {}
    for k in ("lines", "vias"):
        outputs[k] = [s for s in source[k] if s[0] not in names]
        stats[k] = len(source[k]) - len(outputs[k])
    payload = json.dumps(outputs, allow_nan=False).encode()
    evidence = dict(
        parent={str(Path(files[k]).resolve()): hashlib.sha256(v).hexdigest() for k, v in blob.items()},
        pairs=args.pairs,
        removed=stats,
        nets=sorted(names),
        tracks_sha256=hashlib.sha256(payload).hexdigest(),
    )
    if args.all_routable:
        evidence["retained"] = sorted({s[0] for s in outputs["lines"]})
    if args.preserve_ground_rules:
        evidence["preserved_ground_rules"] = {
            n: r["ground_fanout"] for n, r in floor["net_rules"].items() if "ground_fanout" in r
        }
    if args.preserve_connector_widths:
        evidence["preserved_connector_widths"] = {
            n: r["connector_escape_widths"]
            for n, r in floor["net_rules"].items()
            if r.get("connector_escape_widths")
        }
    if args.preserve_pin_widths:
        evidence["preserved_pin_widths"] = {
            n: r["pin_escape_widths"] for n, r in floor["net_rules"].items() if r.get("pin_escape_widths")
        }
    if args.strip_route_hints:
        pre = floor.get("prewires") or {}
        evidence["withheld_hints"] = {}
        for kind in ("wires", "vias"):
            if kind in pre:
                rows = pre[kind]
                pre[kind] = [r for r in rows if r["net"] not in names]
                evidence["withheld_hints"][kind] = len(rows) - len(pre[kind])
        blob["floorplan"] = json.dumps(floor, ensure_ascii=False, allow_nan=False).encode("utf8")
    if args.shift_components:
        offsets = {}
        for group in args.shift_components:
            if len(group) < 3:
                parser.error("Provide DX DY followed by one or more components")
            delta = tuple(map(float, group[:2]))
            for ref in group[2:]:
                if ref in offsets:
                    parser.error("Repeated component " + ref)
                offsets[ref] = delta
        board = load_workdir(args.work)
        board.source["editor_gaps"] = editor_gaps(json.loads(blob["drc_rules"]))
        if any(r not in board.comps or any(p.net not in names for p in board.comps[r].pads) for r in offsets):
            raise ValueError("Require detached components")
        shifted, moves = relocate(board, offsets, names)
        raw, dsn = snapshot(shifted, json.loads(blob["board"]))
        blob["board"] = json.dumps(raw, allow_nan=False).encode()
        blob["dsn"] = dsn.encode("utf8")
        evidence["fixture_offsets"] = moves
    if args.strip_route_hints:
        blob["dsn"], evidence["dsn_wiring_removed"] = without_wiring(blob["dsn"])
    out.mkdir(parents=True, exist_ok=False)
    for key, content in blob.items():
        (out / Path(files[key]).name).write_bytes(payload if key == "tracks" else content)
    (out / "withheld.json").write_text(json.dumps(evidence, indent=2), encoding="utf8")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
