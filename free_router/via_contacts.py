"""Audit via landings against actual pad polygons and copper bodies, independent of router nodes."""
from collections import defaultdict
from dataclasses import replace
import math

from .copper import CopperGraph, connectivity_report, _pt_seg_dist
from .io_easyeda import _dsn_layer
from .model import ALL_LAYERS, Seg
from .semantic import power_nets
from .si import run_si
from .spacing import Shape, SpacingIndex, separation, trace
from .via_relief import hole, inside


def audit(board):
    """Describe explicit copper only. A plane name alone does not prove local fill."""
    pads, lines = defaultdict(list), defaultdict(list)
    for p in board.pads:
        for g in p.geometry or ():
            if g.copper_known:
                pads[p.net].append((p, Shape(p.net, g.layer, g.points, g.radius, p.key)))
    for j, s in enumerate(board.segs):
        lines[s.net].append((j, s, trace(s)))
    rows = []
    for i, v in enumerate(board.vias):
        layers, lands, segments = set(), [], []
        ring = hole(v)
        drill = replace(ring, radius=v.drill/2)
        for p, c in pads[v.net]:
            x, y, u, w = c.bounds(v.d/2)
            if x <= v.x <= u and y <= v.y <= w and separation(c, ring) <= 1e-7:
                layers.update(board.layers if c.layer == ALL_LAYERS else [c.layer])
                lands.append(dict(key=p.key, layer=c.layer, through=p.through,
                                  drill_touches=separation(c, drill) <= 1e-7,
                                  center_offset_mil=math.hypot(p.x-v.x, p.y-v.y)))
        for j, s, c in lines[v.net]:
            x, y, u, w = c.bounds(v.d/2)
            if x <= v.x <= u and y <= v.y <= w and separation(c, ring) <= 1e-7:
                layers.add(s.layer)
                segments.append(dict(layer=s.layer, segment=j, width=s.w,
                                     centerline_mil=_pt_seg_dist(v.x, v.y, s.x1, s.y1, s.x2, s.y2)[0]))
        rows.append(dict(index=i, net=v.net, xy=(v.x, v.y), layers=sorted(layers),
                         on_plane_net=board.is_plane_net(v.net), pads=lands, traces=segments))
    return dict(vias=len(rows), smd_drill_overlap=sum(any(p["drill_touches"] and not p["through"]
                for p in r["pads"]) for r in rows),
                single_layer_nonplane=[r["index"] for r in rows if not r["on_plane_net"] and len(r["layers"]) < 2],
                contacts=rows)


def _groups(board):
    specs = board.source.get("spec", {}).get("prewires", {})
    tags = defaultdict(list)
    if not isinstance(specs, dict):
        return
    for v in specs.get("vias", ()):
        if v.get("tag") and v.get("net") and v.get("at"):
            tags[v["net"], v["tag"]].append(v)
    for (net, tag), rows in sorted(tags.items()):
        if len(rows) != 2:
            continue
        hits = [[i for i, via in enumerate(board.vias) if via.net == net
                 and abs(via.d-v.get("diameter", 0)) < 1e-5 and math.dist((via.x, via.y), v["at"]) <= .1]
                for v in rows]
        if all(len(ids) == 1 for ids in hits) and hits[0] != hits[1]:
            yield net, tag, hits[0][0], hits[1][0]


def complete_feeds(board, si, locked=()):
    """Complete a paired power feed only when both holes already share a full-width straight."""
    log = []
    supplies = power_nets(board)
    contacts = audit(board)["contacts"]
    rules = board.source.get("spec", {}).get("net_rules", {})
    for net, tag, a, b in _groups(board):
        if net not in supplies or net in locked or net in board.planes or net not in rules:
            continue
        if any(net in (dp["p"], dp["n"]) for dp in board.diff_pairs):
            continue
        start, end = sorted((contacts[a], contacts[b]), key=lambda r: len(r["layers"]))
        if (len(start["layers"]) != 1 or len(end["layers"]) != 2 or start["pads"] or end["pads"]
                or start["layers"][0] not in end["layers"]):
            continue
        width = rules[net].get("width", 0)
        if not math.isfinite(width) or width <= 0 or width < board.rules.width_of(net):
            continue
        layer, = set(end["layers"])-set(start["layers"])
        allowed = {_dsn_layer(k) for k in rules[net].get("layers", board.layers)}
        if layer not in allowed or not any(t["layer"] == layer and t["width"] >= width
                                          and t["centerline_mil"] < 1e-6 for t in end["traces"]):
            continue
        def shared(row):
            return {t["segment"] for t in row["traces"] if t["width"] >= width and t["centerline_mil"] < 1e-6}
        if not shared(start) & shared(end):
            continue
        step = Seg(net, layer, *start["xy"], *end["xy"], width)
        if step.length > 3*width or step.length < width or not inside(board, trace(step)):
            continue
        if SpacingIndex(board).blocker(trace(step)):
            continue
        trial = replace(board, segs=board.segs+[step])
        if any(connectivity_report(trial, CopperGraph(trial)).values()):
            continue
        after = run_si(trial)
        if any(after["metrics"][k] > si["metrics"][k] for k in (
                "issues", "si_return_missing", "si_stubs", "si_stub_mm", "si_via_stubs",
                "si_split_crit", "si_slot_crit", "si_noref_crit_mm")):
            continue
        contacts = audit(trial)["contacts"]
        if contacts[start["index"]]["layers"] != end["layers"]:
            continue
        board, si = trial, after
        log.append(dict(net=net, tag=tag, from_xy=start["xy"], to_xy=end["xy"], layer=layer,
                        width_mil=width, length_mil=step.length, accepted=True))
    return board, si, log
