"""Negotiate two branched pairs while freezing every previously optimized signal."""

from __future__ import annotations

import json
from argparse import Namespace
from dataclasses import replace
from pathlib import Path

from . import bus_job as bus
from . import (
    clock_access,
    clock_escape,
    si,
    side_trees,
    transit,
    tree_cluster,
    tree_feeds,
    tree_layout,
    tree_paths,
)
from . import link_job as j
from .io_easyeda import load_workdir
from .link_job import digest, read, require


def _keep(b, names):
    return replace(b, segs=[s for s in b.segs if s.net in names], vias=[v for v in b.vias if v.net in names])


def parent(args):
    root = Path(args.routed).resolve()
    manifest = root / "report.json"
    prev = read(manifest)
    require(
        prev.get("accepted") is True and prev.get("schema") == "bus-refit/v2",
        "Expected accepted refine-bus output",
    )
    opts = Namespace(**prev["options"])
    opts.router, opts.dsn_prep = args.router, args.dsn_prep
    src = bus.parent(opts)
    bus.configure(src, opts)
    folder = (root / prev["candidate"]).resolve()
    allowed = {f"layout-{i:02d}-{mode}" for i in range(opts.bank_limit + 1) for mode in ("paired", "whole")}
    require(
        folder.parent == root
        and folder.name in allowed
        and prev["inputs"] == src.inputs
        and bus.outputs(folder) == prev["outputs"],
        "Changed bus refinement or ancestor",
    )
    plan = read(folder / "placement.json")
    board = load_workdir(folder)
    fixed = j.load_board(
        str(folder / "board.json"),
        str(folder / "critical.json"),
        str(folder / "floorplan.json"),
        str(folder / "guard.dsn"),
    )
    review = read(folder / "audit.json")
    assessment = bus.assess(src, board, opts)
    require(json.loads(json.dumps(assessment, allow_nan=False)) == review["improvement"], "Changed bus quality")
    j.check_final(
        read(folder / "physical/physical.json"),
        read(folder / "expanded/physical.json"),
        read(folder / "unrouted/physical.json"),
        review["mechanical"],
        read(folder / "solver.json")["pre_existing_violations"],
    )
    inherited = {s.net for s in fixed.segs}
    expected = src.inherited | set(plan["clocks"])
    for r in transit.discover(board):
        if r.pair["p"] in assessment["buses"]:
            expected.update(r.names)
    require(
        inherited == expected and j.tracks(_keep(board, inherited)) == j.tracks(fixed),
        "Incomplete fixed routes",
    )
    options = dict(src.options, max_move_mm=opts.max_move_mm, lock_ref=opts.lock_ref, bus_skew=opts.skew)
    options.pop("exchange_nets", None)
    if getattr(args, "port_exchange", False):
        from . import port_corridor

        pairs = [r for r in transit.discover(board) if r.pair["p"] in assessment["buses"]]
        exchange = port_corridor.eligible(board, pairs, plan)
        if exchange:
            options["exchange_nets"] = sorted(exchange)
            inherited = inherited - exchange
    inputs = {
        **src.inputs,
        str(manifest): digest(manifest),
        **{str(folder / p): h for p, h in prev["outputs"].items()},
    }
    return replace(
        src,
        directory=folder,
        prior=board,
        inherited=inherited,
        plan=plan,
        options=options,
        inputs=inputs,
        before=bus.summary(board, si.run_si(board)),
    )


def configure(src, args):
    args.bank_limit = 0
    locked = set(args.lock_ref)
    bus.configure(src, args)
    args.lock_ref = sorted(set(args.lock_ref) | (locked & set(src.plan.get("bank", {}).get("refs", []))))
    require(1 <= args.layout_limit <= 8 and 1 <= args.budget <= 500000, "Invalid tree routing limits")
    require(abs(args.drill - 12) < 1e-7, "Switched pair transitions require verified 12 mil drills")
    if getattr(args, "rail_cap", None):
        require(tree_cluster.common_rail(src, args) == args.rail_cap, "Changed shared supply")


def assess(src, board, args):
    require(
        j.tracks(_keep(board, src.inherited)) == j.tracks(_keep(src.prior, src.inherited)),
        "Changed inherited signal",
    )
    trees = side_trees.discover(src.prior)
    paths = tree_paths.inspect(board, trees, args.skew)
    contact = tree_paths.compare(src.prior, board, trees, args.skew)
    status = si.run_si(board)
    require(
        not any((trees[0].names | trees[1].names).intersection(i["nets"]) for i in status["issues"]),
        "Unresolved switched pair",
    )
    active = {v.net for v in board.vias if v.net in trees[0].names | trees[1].names}
    feeds = tree_feeds.measure(board, active)
    after = bus.summary(board, status)
    rank = bus.quality(src.before, after)
    extra = {}
    if getattr(args, "rail_cap", None):
        power = tree_feeds.switch_access(src.original, board, trees[0].switches)
        loads = [
            r["planar_mm"]
            for r in power.values()
            if r["kind"] == "capacitor"
            and r["contact"]
            and r["contact"].startswith("pad:" + args.rail_cap + ".")
        ]
        require(len(loads) == 2, "Incomplete routed supply to shared capacitor")
        extra["rail"] = dict(cap=args.rail_cap, longest_mm=max(loads), total_mm=sum(loads), paths=power)
        rank = (*rank[:-2], round(max(loads), 6), round(sum(loads), 6), *rank[-2:])
    expected = src.inherited | set(src.options.get("exchange_nets", ()))
    buses = [r for r in transit.discover(src.prior) if r.names <= expected]
    clocks = src.plan["clocks"]
    return dict(
        before=src.before["metrics"],
        after=after["metrics"],
        rank=rank,
        trees=paths,
        contacts=contact,
        unresolved=status["issues"],
        plane_feeds=feeds,
        buses=transit.inspect(board, buses, src.options["bus_skew"]),
        clocks=clock_escape.inspect(board, clocks, status),
        access=clock_access.measure(board, clocks),
        **extra,
        pair_comparison={
            n: dict(before=src.before["pairs"][n], after=row) for n, row in after["pairs"].items()
        },
    )


def run(args):
    args.feed_dsn_pins = True
    src = parent(args)
    configure(src, args)
    rejected = []
    try:
        if args.layout_limit > 1 and tree_layout.prerequisites(src.prior, side_trees.discover(src.prior))[1]:
            args.rail_cap = tree_cluster.common_rail(src, args)
    except ValueError:
        # Normal candidate generation reports unsupported inputs through the stage manifest.
        pass
    candidates = ((i, (fixed, plan)) for i, fixed, plan in tree_layout.candidates(src, args, rejected))
    return bus.negotiate(
        src,
        args,
        "switched-trees/v1",
        candidates,
        failures=rejected,
        moves_key="tree_moves",
        evaluate=assess,
        compare_layouts=2 if getattr(args, "rail_cap", None) else 1,
    )
