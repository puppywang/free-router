"""Replay a bounded set of layout variants against the same bundle seeds."""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import replace
from itertools import islice, product
from pathlib import Path

from .bundle import Search, chain, reroute
from .copper import CopperGraph, connectivity_report
from .io_easyeda import EASYEDA_LAYER, find_inputs, load_board
from .model import Seg
from .placement import transformed
from .spacing import SpacingIndex, explicit_copper, trace


def tracks(board):
    if board.arcs:
        raise ValueError("Bundle export requires straight tracks")
    layers = {name: i for i, name in EASYEDA_LAYER.items()}
    return {"lines": [[s.net, layers[s.layer], s.x1, s.y1, s.x2, s.y2, s.w] for s in board.segs],
            "vias": [[v.net, v.x, v.y, v.d, v.drill] for v in board.vias], "arcs": []}


def dogleg(start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    d = min(abs(dx), abs(dy))
    if d < 1e-7 or abs(abs(dx) - abs(dy)) < 1e-7:
        return [start, end]
    return [start, (start[0] + math.copysign(d, dx), start[1] + math.copysign(d, dy)), end]


def layout_variant(board, patch, nets):
    """Translate specified parts/vias and reconnect explicitly selected terminal tails.

    Each tail lists original track vertices from a retained anchor to the
    landing, then the destination pad or moved via. Reject stale locations.
    """
    if not isinstance(patch, dict) or set(patch) - {"components", "vias", "tails"}:
        raise ValueError("Unrecognized layout variant fields")
    if not patch:
        return board
    protected = nets | {pair[k] for pair in board.diff_pairs for k in ("p", "n")}
    edited = replace(board, comps=board.comps.copy(), segs=board.segs.copy(), vias=board.vias.copy())
    moved = {}
    for ref, (dx, dy) in patch.get("components", {}).items():
        c = board.comps[ref]
        if not c.pads or not all(math.isfinite(d) for d in (dx, dy)):
            raise ValueError(f"Invalid component move {ref}")
        if c.fixed or any(p.net in protected for p in c.pads):
            raise ValueError(f"Cannot move locked component or bundle endpoint {ref}")
        edited.comps[ref] = transformed(c, c.x + dx, c.y + dy)
    for name, (net, x, y, nx, ny) in patch.get("vias", {}).items():
        hits = [i for i, v in enumerate(board.vias) if (v.net, v.x, v.y) == (net, x, y)]
        if len(hits) != 1 or net in protected or not all(math.isfinite(d) for d in (nx, ny)):
            raise ValueError(f"Unexpected via for {name}")
        i = hits[0]
        moved[name] = edited.vias[i] = replace(board.vias[i], x=nx, y=ny)
    added = []
    for tail in patch.get("tails", []):
        net, layer, width = tail["net"], tail["layer"], tail["width"]
        old = [tuple(p) for p in tail["old"]]
        if net in protected or not math.isfinite(width) or width <= 0 or not old or layer not in board.layers:
            raise ValueError("Invalid relief tail")
        for a, b in zip(old, old[1:]):
            matches = [s for s in edited.segs if (s.net, s.layer, s.w) == (net, layer, width)
                       and {(s.x1, s.y1), (s.x2, s.y2)} == {a, b}]
            if len(matches) != 1:
                raise ValueError(f"Stale {net} tail at {a}")
            edited.segs.remove(matches[0])

        def terminal(key):
            obj = moved[key] if key in moved else edited.pad(key)
            if obj is None or obj.net != net or (key not in moved and not obj.on(layer)):
                raise ValueError(f"Wrong landing for {net}")
            return obj.x, obj.y

        start = terminal(tail["from"]) if "from" in tail else old[0]
        path = dogleg(start, terminal(tail["to"]))
        added.extend(Seg(net, layer, *a, *b, width) for a, b in zip(path, path[1:]) if a != b)
    edited.segs.extend(added)
    index = SpacingIndex(edited, nets)
    changed = [trace(s) for s in added]
    for shape in explicit_copper(edited, nets):
        if (shape.owner.split(".")[0] in patch.get("components", {})
                or (len(shape.points) == 1 and any(shape.points[0] == (v.x, v.y) for v in moved.values()))):
            changed.append(shape)
    x, y, u, v = board.outline
    for shape in changed:
        x0, y0, x1, y1 = shape.bounds()
        if not (x <= x0 <= x1 <= u and y <= y0 <= y1 <= v) or index.blocker(shape):
            return None
    return edited


def portfolios(base, pairs, source, pool):
    """Extract only planar, connected, width-matched seeds. Ignore unrelated nets."""
    declared = {(p["p"], p["n"]): p for p in base.diff_pairs}
    options, rejected = [], []
    for pair in pairs:
        if pair not in declared:
            raise ValueError(f"Undeclared pair {pair}")
        unique = {}
        for file, seed in pool.items():
            try:
                lanes = tuple(chain(base, seed, n, source) for n in pair)
                for lane in lanes:
                    width = declared[pair].get("width_mil", base.rules.width_of(lane.net))
                    if abs(lane.width - width) > 1e-5:
                        raise ValueError(f"Wrong width on {lane.net}")
                if lanes[0].layer != lanes[1].layer:
                    raise ValueError("Legs occupy different layers")
                unique.setdefault(lanes, (file, lanes[0].layer))
            except ValueError as ex:
                rejected.append(dict(pair=pair, file=file, reason=str(ex)))
        options.append(list(unique.values()))
    common = set.intersection(*({layer for _, layer in opts} for opts in options))
    choices = []
    for layer in sorted(common):
        combinations = product(*([file for file, on in opts if on == layer] for opts in options))
        choices.extend(islice(combinations, 16 - len(choices)))
    return choices, rejected


def run(args):
    f = find_inputs(args.work)
    if not all(f[k] for k in ("board", "tracks", "floorplan", "dsn")):
        raise ValueError("Need a board, routed tracks, floorplan and DSN")

    def read(path):
        return load_board(f["board"], path, f["floorplan"], f["dsn"], f["sch"])

    base = read(f["tracks"])
    pairs = [tuple(pair) for pair in args.pair]
    nets = {net for pair in pairs for net in pair}
    if not 1 <= len(pairs) <= 4 or len(nets) != 2 * len(pairs):
        raise ValueError("Expected one to four distinct pairs")
    pool = {file: read(file) for file in args.pool}
    choices, rejected = portfolios(base, pairs, args.source, pool)
    files = [f[k] for k in ("board", "tracks", "floorplan", "dsn")] + list(pool)
    patches = [{}]
    if args.relief:
        files.append(args.relief)
        variants = json.loads(Path(args.relief).read_text(encoding="utf-8-sig"))
        if not isinstance(variants, list):
            raise ValueError("Expected a list of layout variants")
        patches.extend(variants)
    if len(patches) > 65:
        raise ValueError("At most 64 optional layout variants")
    config = Search(step=args.step, shift=args.shift, extra=args.extra, budget=args.budget)
    report = {"schema": "bundle-candidate/v1",
              "inputs": {str(p): hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in files},
              "config": vars(config), "source": args.source, "pairs": pairs,
              "seed_options": choices, "rejected_seeds": rejected,
              "scope": "Geometry candidate only. Recheck placement, rules, pours and SI in the target editor.",
              "trials": [], "accepted": False}
    result = None
    if not choices:
        report["trials"].append({"status": "no_compatible_seeds"})
        patches = []
    for i, patch in enumerate(patches):
        variant = layout_variant(base, patch, nets)
        if variant is None:
            report["trials"].append({"status": "relief_blocked", "variant": i})
            continue
        for fileset in choices:
            seeds = {pair: pool[file] for pair, file in zip(pairs, fileset)}
            result, info = reroute(variant, seeds, args.source, config)
            report["trials"].append(dict(info, variant=i, seeds=fileset))
            if result is None:
                continue
            audit = connectivity_report(result, CopperGraph(result))
            if audit["unrouted"] or audit["dangling"]:
                report["trials"][-1].update(status="connectivity", audit=audit)
                result = None
                continue
            moves = [{"ref": ref, "x": result.comps[ref].x, "y": result.comps[ref].y}
                     for ref in patch.get("components", {})]
            report.update(accepted=True, selected=i, patch=patch, moves=moves, audit=audit)
            break
        if result is not None:
            break
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=False)
    if result is not None:
        data = json.dumps(tracks(result), allow_nan=False).encode("utf-8")
        (out / "tracks.json").write_bytes(data)
        report["tracks_sha256"] = hashlib.sha256(data).hexdigest()
    (out / "report.json").write_text(json.dumps(report, indent=2, allow_nan=False), encoding="utf-8")
    print(json.dumps({"out": str(out), "accepted": report["accepted"],
                      "trials": [t["status"] for t in report["trials"]]}))
    return 0 if report["accepted"] else 1
