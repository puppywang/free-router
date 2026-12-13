"""Return-aware fit for an isolated ground via serving several networks."""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

from . import layer_fit
from .link_job import require
from .return_balance import _xy


def _owners(board, si):
    """Bind to actual nearest centres (including ties), never rounded SI distances."""
    by_net = defaultdict(list)
    for i, v in enumerate(board.vias):
        by_net[v.net].append((_xy(v), i))
    for p in board.pads:
        if p.through:
            by_net[p.net].append((_xy(p), None))
    for r in si["return_paths"]:
        if r["need"] != "via" or len(r["plane_nets"]) != 1:
            continue
        ground = r["plane_nets"][0]
        origin = tuple(r["at"])
        candidates = [(math.dist(origin, xy), i) for xy, i in by_net[ground]]
        require(candidates, "Missing reference copper")
        dist = min(a for a, _ in candidates)
        ids = {i for a, i in candidates if i is not None and a <= dist + 1e-7}
        yield (r["net"], origin), ground, dist, ids


def shared(board, si, choices, grounds, used, locked):
    """Return movable sites and the foreign landing points to retain."""
    targets = set(grounds.values())
    owners = defaultdict(list)
    for key, _, _, ids in _owners(board, si):
        for i in sorted(ids):
            if key not in grounds:
                owners[i].append(key)
    sites = {}
    for i, users in owners.items():
        if i not in choices or i in used or _xy(board.vias[i]) not in targets:
            continue
        if any(net in locked for net, _ in users):
            continue
        sites[i] = (choices[i][2], users)
    return sites


def alternatives(optional, shared):
    """First move only a shared site, then release nearby single-owner sites."""
    if not shared:
        return
    joint = {i: info[0] for i, info in shared.items()}
    yield joint
    if optional:
        yield {**joint, **optional}
    if len(optional) > 1:
        for omit in sorted(optional)[:4]:
            yield {**joint, **{i: v for i, v in optional.items() if i != omit}}


def constrain(board, model, owners):
    _, _, limits, free, *_ = model
    for i, (_, users) in sorted(owners.items()):
        via = board.vias[i]
        centre = _xy(via)
        for _, target in users:
            delta = np.subtract(centre, target)
            limits.extend(layer_fit._disk(free[via.net, centre], delta, math.dist(centre, target)))


def evidence(a, b, before, after, locked):
    """Verify every original nearest stitch still serves its signal after movement."""
    moves = {(v.net, _xy(v)): (w.net, _xy(w)) for v, w in zip(a.vias, b.vias, strict=True) if v != w}
    actual = {key: (net, dist) for key, net, dist, _ in _owners(b, after)}
    result = []
    for key, ref, old, ids in _owners(a, before):
        target = moves.get(key, key)
        require(
            target in actual and actual[target][0] == ref and actual[target][1] <= old + 1e-7,
            "Longer reference distance",
        )
        for i in sorted(ids):
            if a.vias[i] == b.vias[i]:
                continue
            dist = math.dist(target[1], _xy(b.vias[i]))
            require(key[0] not in locked and dist <= old + 1e-7, "Released return owner")
            result.append({"via": i, "net": key[0], "from_mil": old, "to_mil": dist})
    return result
