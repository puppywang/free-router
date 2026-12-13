"""Reconstruct the exact copper before signal via savings funded new return stitches."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import replace
from pathlib import Path

from free_router.bundle_job import tracks
from free_router.control_maze import eligible, protected
from free_router.io_easyeda import EASYEDA_LAYER
from free_router.model import Seg, Via, is_gnd
from free_router.route_pairs import _check_copper
from free_router.signal_maze import _paths, rules
from free_router.spacing import SpacingIndex
from free_router.via_relief import hole, inside


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def restore(board, plan, raw):
    """Remove only the recorded new sites and changed ordinary networks."""
    events = plan["events"]
    names = {event["signal"] for event in events}
    sites = {(e["ground"], *e["site"]) for e in events}
    _require(
        1 <= len(names) == len(sites) == len(events) <= 4 and tracks(board) == raw,
        "Invalid return exchange count",
    )
    _require(all(sum(tuple(v[:3]) == site for v in raw["vias"]) == 1 for site in sites), "Return site absent")
    earlier = {"lines": [], "vias": [], "arcs": []}
    for key in ("lines", "vias"):
        left = [v for v in raw[key] if v[0] not in names and (key != "vias" or tuple(v[:3]) not in sites)]
        last = -1
        for i, item in plan["old"][key]:
            _require(
                type(i) is int and last < i <= len(left) and item[0] in names, "Unrelated or repeated trace"
            )
            left.insert(i, item)
            last = i
        earlier[key] = left
    serialized = json.dumps(earlier, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    _require(hashlib.sha256(serialized).hexdigest() == plan["before_sha256"], "Stale return exchange baseline")
    prev = replace(
        board,
        segs=[Seg(n, EASYEDA_LAYER[k], *s) for n, k, *s in earlier["lines"]],
        vias=[Via(*v) for v in earlier["vias"]],
    )
    _require(len(prev.vias) == len(board.vias) and tracks(prev) == earlier, "Different drill count or layer")
    return prev, earlier


def _maximum(board, paths, g):
    sites = [(v.x, v.y) for v in board.vias if v.net == g] + [(p.x, p.y) for p in board.nets()[g] if p.through]
    needs = [p for p in paths if p["plane_nets"] == [g] and p["need"] == "via" and not p["missing"]]
    _require(
        needs
        and sites
        and len(board.planes[g]) >= 2
        and all({s.split("/", 1)[0] for s in p["refs"]} <= set(board.planes[g]) for p in needs),
        "No common plane for this return",
    )
    return max(min(math.dist(p["at"], pt) for pt in sites) for p in needs)


def review(board, report, si, missing, z, *, raw=None):
    from .audit_pair_trial import check_distances, reference_maps

    plan = report.get("return_exchange")
    if not plan:
        return board, si, raw, None
    opts = report["options"]
    _require(
        not missing.segs
        and not missing.vias
        and opts.get("return_exchange_enabled")
        and opts["balance_returns"]
        and 0 < plan["checks"] <= min(opts["budget"], 64000),
        "Unexpected return exchange",
    )
    if raw is None:
        raw = json.loads(Path(board.source["tracks"]).read_text(encoding="utf-8-sig"))
    prev, raw = restore(board, plan, raw)
    first, initial, final = reference_maps(prev, si)
    readings = check_distances(prev, board, initial, final, {}, {})
    locked = set(opts["locked"]) | protected(board)
    planes = set(report["ground_targets"]) - locked
    allowed = eligible(board, locked) & set(report["signal_targets"])
    allowed.difference_update(p["net"] for p in first["return_paths"])
    for key in ("rail_targets", "distribution_targets", "feed_targets", "planar_targets"):
        allowed.difference_update(report.get(key, ()))
    rows = {r["net"]: r for r in report["signals"]}
    state = prev
    stats = []
    for event in plan["events"]:
        g, n = event["ground"], event["signal"]
        _require(
            n in allowed and g in planes and is_gnd(g) and "stitch_exchange" not in rows[n],
            "Protected signal or ground",
        )
        pins = board.nets()[n]
        _require(
            len(pins) == 2
            and all(not p.through and len(p.layers) == 1 for p in pins)
            and not pins[0].layers & pins[1].layers,
            "Unexpected return exchange terminal",
        )
        via = next(v for v in board.vias if v.net == g and (v.x, v.y) == tuple(event["site"]))
        old = [v for v in prev.vias if v.net == n]
        new = [v for v in board.vias if v.net == n]
        _require(
            len(old) == 2
            and len(new) == rows[n]["vias"] == 1
            and all((v.d, v.drill) == (via.d, via.drill) for v in old + new),
            "Different signal hole savings",
        )
        index = SpacingIndex(
            replace(board, vias=[v for v in board.vias if v is not via]),
            octagonal_vias=True,
            octagonal_tracks=True,
            via_track_margin=0.25,
        )
        gap = max(rules(board, g)[1], index.gaps.get(("Via", "Via"), 0))
        obj = replace(hole(via), net="")
        _require(inside(board, obj) and not index.blocker(obj, gap), "Obstructed return stitch")
        before, after = ([s for s in q.segs if s.net == n] for q in (prev, board))
        width, _, layers = rules(board, n)
        _require(
            all(s.w == width and s.layer in layers for s in before + after)
            and sum(s.length for s in after) < sum(s.length for s in before),
            "No planar saving",
        )
        for lines, vias in ((before, old), (after, new)):
            _check_copper(replace(board, segs=lines, vias=vias), {n}, branched=True)
        (path,) = _paths(prev, board, n, z, 0)
        _require(path.get("before_mm", 0) > path["mm"] + 1e-7 and path["vias"] == 1, "Wrong electrical saving")
        a = _maximum(state, first["return_paths"], g)
        state = replace(state, vias=state.vias + [via])
        b = _maximum(state, first["return_paths"], g)
        _require(
            a - b >= 0.1 - 1e-7 and math.dist([a, b], [event["old_max_mil"], event["new_max_mil"]]) < 1e-6,
            "Stitch does not improve the worst return",
        )
        stats.append(dict(signal=n, before_mm=path["before_mm"], after_mm=path["mm"]))
    return prev, first, raw, dict(plan, paths=stats, readings=readings)
