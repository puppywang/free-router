"""Owned, isolated stitching vias available for a local differential fit."""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from .copper import _polygon_edges, _pt_seg_dist
from .layout_relief import source_text
from .model import is_gnd
from .refine import pair_nets
from .return_balance import _movable, _xy
from .route_returns import _annulus, _covered, _fills
from .si import PlaneMap
from .spacing import SpacingIndex
from .via_relief import hole


def available(board, report, fixed):
    if not board.source.get("dsn") or "dsn_to_board_offset" not in board.source:
        return {}
    rows = report["pairs"]
    owners = {d["name"] for d in board.diff_pairs if not fixed.intersection(pair_nets(d))}
    allowed = owners.intersection(report["targets"])
    choices = {}
    for g in sorted(report["ground_targets"]):
        if g in fixed or g not in board.planes or not is_gnd(g):
            continue
        candidates = _movable(board, rows, g)
        if not candidates:
            continue
        fills = _fills(source_text(board), g, tuple(board.source["dsn_to_board_offset"]))
        for i, j, k in candidates:
            v = board.vias[i]
            if rows[j]["name"] in allowed and fills and _annulus(fills, board.planes[g], _xy(v), v.d / 2):
                choices[i] = (rows[j]["name"], k, fills)
    return choices


def select(board, choices, si, grounds, used):
    """Consider only stitches nearest to this pair, with no outside return relying on the site."""
    active = set(grounds.values())
    sites = {}
    for i, (_, _, fills) in choices.items():
        v = board.vias[i]
        if i in used or _xy(v) not in active:
            continue
        if any(
            (r["net"], tuple(r["at"])) not in grounds
            and v.net in r["plane_nets"]
            and (r["nearest_mil"] is None or math.dist(_xy(v), r["at"]) <= r["nearest_mil"] + 0.051)
            for r in si["return_paths"]
        ):
            continue
        sites[i] = fills
    return sites


def support(via, layers, fills, delta, reach):
    """Keep the whole annulus in one original polygon on every required plane."""
    x, y = _xy(via)
    radius = via.d / 2
    bound = radius + math.sqrt(2) * reach
    for layer in sorted(layers):
        for outer, windows in fills[layer]:
            if not _annulus({layer: [(outer, windows)]}, [layer], (x, y), radius):
                continue
            for (a, b, c, d), pts in (outer, *windows):
                if not (a - bound <= x <= c + bound and b - bound <= y <= d + bound):
                    continue
                for (p, q), (u, w) in _polygon_edges(pts):
                    dist, t = _pt_seg_dist(x, y, p, q, u, w)
                    if dist > bound:
                        continue
                    direction = np.array([p + t * (u - p) - x, q + t * (w - q) - y]) / dist
                    yield direction @ delta, max(0.0, dist - radius - 0.002)
            break
        else:
            raise ValueError("Return via outside plane")


def failures(board, sites, si):
    """Check many sites against a single immutable plane map for this candidate."""
    if not sites:
        return
    idx = SpacingIndex(board)
    pm = PlaneMap(board, si["config"])
    for i, fills in sites.items():
        v = board.vias[i]
        g = v.net
        layers = board.planes[g]
        same = [o for o in idx.blockers(replace(hole(v), net=""), board.rules.clearance_of(g)) if o.net == g]
        if len(same) != 1 or same[0].kind != "Via" or same[0].points != (_xy(v),):
            yield i, "Ground stitch touches other ground copper"
            continue
        if not _annulus(fills, layers, _xy(v), v.d / 2) or not _covered(pm, g, layers, _xy(v), v.d / 2):
            yield i, "No ground plane coverage"


def validate(board, sites, si):
    for _, reason in failures(board, sites, si):
        raise ValueError(reason)
