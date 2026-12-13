"""Generate placements for a switched pair and its power bypass from a verified parent."""

from __future__ import annotations

import math
from dataclasses import replace
from itertools import islice

from . import (
    flat_layout,
    mirrored_link,
    port_corridor,
    semantic,
    si,
    transit,
    tree_balance,
    tree_channels,
    tree_cluster,
    tree_feeds,
    tree_paths,
)
from . import side_trees as st
from .link_job import require
from .placement import transformed
from .transit import _coord as xy
from .transit import _pins, _spacing


def _clamp(board, d):
    """Face the positive and negative pads in the order of the plated columns."""
    plug = _pins(board, d.socket, d.pair)
    require(
        plug[1].x > plug[0].x and min(p.y for p in plug) > board.comps[d.clamp].y,
        "Need a socket above the first protection device",
    )
    c = board.comps[d.clamp]
    for angle in range(0, 360, 90):
        r = transformed(c, c.x, c.y, angle)
        left, right = [next(p for p in r.pads if p.net == n) for n in st.pair_nets(d.pair)]
        if abs(left.y - right.y) < 0.1 and left.x < right.x:
            return (c.x, c.y, angle)
    raise ValueError("Cannot orient clamp")


def _supplies(board, chip):
    rows = [
        row
        for row in semantic.decap_analysis(board)
        if board.pad(row["ic_pin"]).comp == chip
        and {p.net for p in board.comps[row["cap"]].pads} == set(board.planes)
    ]
    return sorted(rows, key=lambda r: r["cap"])


def prerequisites(board, trees):
    """Report independent layout restrictions together, before moving any components."""
    first, other = trees
    feeds = []
    problems = []
    for chip in first.switches:
        rows = _supplies(board, chip)
        eligible = [r for r in rows if not r["shared_pin"]]
        if len(eligible) == 1:
            feeds.append(eligible[0])
        else:
            problems.append(
                dict(
                    group="supply",
                    ref=chip,
                    reason="No unique unshared plane capacitor",
                    candidates=[{k: r[k] for k in ("cap", "ic_pin", "shared_pin")} for r in rows],
                )
            )
    for ref, op in [
        (first.clamp, lambda: _clamp(board, first)),
        (first.switches[1], lambda: tree_balance.switch_sites(board, first, other)),
        (other.socket, lambda: st._crossing(board, other)),
    ]:
        try:
            op()
        except ValueError as exc:
            problems.append(dict(group="geometry", ref=ref, reason=str(exc)))
    return feeds, problems


def _places(board, tree, other, feed, owner):
    """Leave the switch output at the edge nearest its mate; carry the bypass on the other side."""
    ic, peer = tree.switches
    cap = board.comps[feed["cap"]]
    host = board.pad(feed["ic_pin"])
    mate = board.comps[peer]
    pitch = tree.pair["width_mil"]
    gap = board.source["spec"]["clearance"]
    for angle in range(0, 360, 90):
        probe = transformed(board.comps[ic], 0, 0, angle)
        p, q = [next(p for p in probe.pads if p.net == n) for n in (tree.pair["p"], other.pair["p"])]
        if not (p.x > 0 and abs(p.x - q.x) < 0.1 and p.y > q.y):
            continue
        step = 4 * pitch
        x = math.floor((mate.bbox[0] - 4 * gap - probe.bbox[2]) / step) * step
        y = math.ceil(mate.y / (2 * pitch)) * 2 * pitch - p.y
        for dx, dy in ((0, 0), (step, 0), (-step, 0), (0, step), (0, -step), (-2 * step, 0)):
            moved = transformed(probe, x + dx, y + dy, angle)
            dest = next(pad for pad in moved.pads if pad.key == host.key)
            target = board.pad(owner["ic_pin"])
            distance = math.dist(xy(target), xy(dest))
            ratio = min(1, owner["dist"] / max(1, distance))
            terminal = st.pin(board, cap.ref, host.net)

            def project(k):
                center = xy(target)[k] + ratio * (xy(dest)[k] - xy(target)[k]) + xy(cap)[k] - xy(terminal)[k]
                return round(center / pitch) * pitch

            for offset in (0, -pitch, pitch, -2 * pitch):
                yield {ic: (moved.x, moved.y, angle), cap.ref: (project(0) + offset, project(1), cap.rot)}


def _cluster(board, first, other, feed):
    """Recover the resistor pitch, landing row above the processor and local capacitor window."""
    a, b = sorted((board.comps[k] for k in other.loads), key=lambda c: c.x)
    require(a.rot == b.rot and a.y == b.y and a.x < b.x, "Need a horizontal resistor bank")
    grid = other.pair["width_mil"]
    gap = board.source["spec"]["clearance"]
    package = max((c for c in board.comps.values() if c.is_ic), key=lambda c: len(c.pads))
    span = b.x - a.x
    y = math.ceil((package.bbox[3] + gap + a.y - a.bbox[1]) / grid) * grid
    x = math.floor((package.bbox[2] - (a.bbox[2] - a.x) - span) / grid) * grid
    (vx, vy), _ = tree_balance.switch_sites(board, first, other)
    cap = board.comps[feed["cap"]]
    lead = math.ceil((cap.bbox[2] - cap.x) / grid) * grid
    edge = math.ceil((cap.bbox[3] - cap.y + 12) / grid) * grid
    return {a.ref: (x, y, a.rot), b.ref: (x + span, y, b.rot), cap.ref: (vx - lead, vy - edge, cap.rot)}


def _distances(b, feeds):
    for feed in feeds:
        pin = b.pad(feed["ic_pin"])
        new = math.dist(xy(pin), xy(st.pin(b, feed["cap"], pin.net)))
        require(new <= feed["dist"] + 1e-6, "Longer supply reach at " + pin.key)
        yield dict(
            ref=feed["cap"],
            pin=pin.key,
            source=feed["owner_source"],
            before_mil=feed["dist"],
            after_mil=new,
            limit_mil=feed["limit"],
        )


def variants(src, args, trees, failures=None):
    first, other = trees
    prior = src.prior
    feeds, problems = prerequisites(prior, trees)
    if problems:
        if failures is not None:
            failures.extend(problems)
        raise ValueError(
            "Unsupported switched-tree layout at " + ", ".join(sorted({p["ref"] for p in problems}))
        )
    caps = {r["cap"] for r in feeds}
    owners = {r["cap"]: r for r in semantic.decap_analysis(src.original) if r["cap"] in caps}
    require(len(caps) == 2 and caps == set(owners), "Missing capacitor association in project")
    refs = {p.comp for d in trees for n in d.names for p in prior.nets()[n]}
    base = flat_layout.aligned(src.original, refs | set(src.plan["plans"]) | caps)
    current = flat_layout.validate(base, src.plan["plans"], src.options["lock_ref"])
    names = src.inherited
    skeleton = replace(
        prior,
        comps=current.comps,
        segs=[s for s in prior.segs if s.net in names],
        vias=[v for v in prior.vias if v.net in names],
        source=dict(prior.source, hole_gap_mil=args.hole_gap),
    )
    bank = set(src.plan.get("bank", {}).get("refs", []))
    require(bank == set(other.loads), "Expected the second bus resistor bank")
    locked = (set(src.plan["plans"]) - bank) | set(args.lock_ref)
    angle = _clamp(skeleton, first)
    cluster = _cluster(skeleton, first, other, feeds[1])
    for moves in _places(skeleton, first, other, feeds[0], owners[feeds[0]["cap"]]):
        moves.update(cluster)
        if angle[2] != current.comps[first.clamp].rot:
            moves[first.clamp] = angle
        if set(moves) & locked or not all(
            mirrored_link.within_limit(b, moves, args.max_move_mm) for b in (prior, src.original)
        ):
            continue
        try:
            board = flat_layout.validate(skeleton, moves, locked)
            _spacing(board, names)
            metrics = list(_distances(board, feeds + list(owners.values())))
        except ValueError:
            continue
        yield board, moves, metrics


def _routed(board, trees, prior, args, ref, reserved, log):
    first, other = trees
    if ref is not None:
        log.update(strategy="opposed", reference=ref)
        return tree_channels.route(board, trees, prior, ref, args.skew, args.budget, log, reserved=reserved)
    q = st.first_tree(board, first, args.skew, args.budget, log)
    r = tree_balance.route(q, first, other, prior, args.skew, args.budget, log, reserved=reserved)
    r, feeds = tree_feeds.reserve(r, other.names)
    r = tree_balance.balance_taps(r, first, args.skew, log)
    return r, feeds, tree_paths.inspect(r, trees, args.skew)


def _paired_options(src, args, board, trees, ref, exchange, rejected):
    """Score the two complete routes together before releasing any ordinary copper."""
    variants = [(board, None)]
    limit = min(src.options.get("bus_skew", args.skew), args.skew)
    if exchange:
        changed, proposal = port_corridor.reserve(board, exchange, limit)
        if proposal:
            variants.append((changed, proposal))
    result = []
    failure = "No paired route"
    for q, proposal in variants:
        log = {}
        try:
            r, feeds, lengths = _routed(
                q,
                trees,
                src.prior,
                args,
                ref,
                bool(proposal or src.plan.get("buses", {}).get("reservation")),
                log,
            )
            if not exchange:
                return [(r, feeds, lengths, log)]
            info = transit.inspect(r, exchange, limit)
            transit_pair = exchange[0]
            branch = trees[1]
            names = transit_pair.names | branch.names
            pairs = si.check_diffpairs(
                r, {n: {"class": "slow_pair", "weight": 0.5} for n in names}, si.SI_DEFAULTS
            )
            split = {a["p"]: a["uncoupled_mid_mm"] for a in pairs if a["p"] in names}
            require(len(split) == 2, "Incomplete corridor pair analysis")
            arm = log[branch.socket]["connector_balance"]
            require(not proposal or "entry" in arm, "No direct branch to reserved port")
            metrics = dict(
                route="outer" if proposal else "central",
                uncoupled_mm=split,
                wire_mm=sum(s.length for s in r.segs if s.net in names) * 0.0254,
                tuning_mm=abs(arm.get("before_mm", 0)),
                vias=sum(v.net in names for v in r.vias),
            )
            if proposal:
                metrics.update(proposal)
            result.append((r, feeds, lengths, log, metrics, info))
        except ValueError as exc:
            failure = str(exc)
            rejected.update(log)
    require(result, failure)
    comparisons = [item[4] for item in result]
    if len(result) == 2:
        central, outer = comparisons
        if (
            outer["wire_mm"] < central["wire_mm"]
            and outer["vias"] <= central["vias"]
            and outer["tuning_mm"] < central["tuning_mm"]
            and all(v <= central["uncoupled_mm"][n] for n, v in outer["uncoupled_mm"].items())
        ):
            result.reverse()
        else:
            result.pop()
    for _, _, _, log, metrics, info in result:
        log["port_exchange"] = dict(chosen=metrics["route"], options=comparisons, paths=info)
    return [item[:4] for item in result]


def candidates(src, args, failures):
    trees = st.discover(src.prior)
    first, other = trees
    released = set(src.options.get("exchange_nets", ()))
    exchange = [d for d in transit.discover(src.prior) if d.names == released] if released else []
    if released:
        require(
            len(exchange) == 1 and released == port_corridor.eligible(src.prior, exchange, src.plan),
            "Invalid through-pair release",
        )
        src = replace(src, inherited=src.inherited | released)
    require(not (first.names | other.names) & src.inherited, "Protected signal in new tree")
    require(
        any((first.names | other.names).intersection(i["nets"]) for i in src.before["issues"]),
        "No open SI finding",
    )
    _, restrictions = prerequisites(src.prior, trees)
    if restrictions:
        failures.extend(restrictions)
        placements = tree_cluster.variants(src, args, trees)
    else:
        placements = ((b, m, f, None) for b, m, f in variants(src, args, trees))
    found = False
    fallback = []
    count = 0
    for i, (board, moves, feed, ref) in enumerate(islice(placements, args.layout_limit)):
        # Preserve one attempt for the original corridor if the shorter
        # alternatives have all failed during ordinary net negotiation.
        if fallback and i == args.layout_limit - 1:
            break
        found = True
        count = i + 1
        rejected = {}
        try:
            routes = _paired_options(src, args, board, trees, ref, exchange, rejected)
        except ValueError as exc:
            failures.append(dict(layout=i, reason=str(exc), search=rejected))
            continue
        for j, (r, feeds, lengths, log) in enumerate(routes):
            plan = dict(
                src.plan,
                plans={**src.plan["plans"], **moves},
                tree_moves=moves,
                tree_search=log,
                feed=feed,
                tree_paths=lengths,
                plane_feeds=feeds,
            )
            if j:
                fallback.append((r, plan))
            else:
                yield i, r, plan
    for index, (r, plan) in enumerate(fallback, count):
        if index >= args.layout_limit:
            break
        yield index, r, plan
    require(found, "No legal placement under the movement, lock and supply constraints")
