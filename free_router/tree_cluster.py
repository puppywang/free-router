"""Place two switches across a shared reference without guessing capacitor ownership."""

from __future__ import annotations

import math
from dataclasses import replace

from . import flat_layout, mirrored_link, semantic, transit
from . import side_trees as st
from .link_job import require
from .placement import transformed
from .transit import _coord as xy


def _oriented(board, ref, names, test):
    for angle in range(0, 360, 90):
        probe = transformed(board.comps[ref], 0, 0, angle)
        pins = [next(p for p in probe.pads if p.net == n) for n in names]
        if test(*pins):
            return probe, pins
    raise ValueError("No opposed pad order on " + ref)


def _positions(b, trees, ref):
    outer, inner = trees
    cap = b.comps[ref]
    grid = inner.pair["width_mil"]
    gap = b.source["spec"]["clearance"]
    require(grid > 0 and gap > 0, "Invalid placement grid")

    def up(v):
        return math.ceil(v / grid) * grid

    def down(v):
        return math.floor(v / grid) * grid

    def clamp(d):
        return _oriented(
            b, d.clamp, st.pair_nets(d.pair), lambda p, n: abs(p.x - n.x) < 0.1 and p.x > 0 and p.y < 0 < n.y
        )[0]

    left, right = clamp(inner), clamp(outer)
    x = down(cap.bbox[0] - 2 * gap - left.bbox[2])
    y = cap.y
    east = up(cap.bbox[2] + gap - right.bbox[0])
    low, high = outer.switches
    a, (_, p) = _oriented(
        b, low, [outer.pair["p"], inner.pair["p"]], lambda o, i: abs(o.y - i.y) < 0.1 and i.y > 0 and i.x > o.x
    )
    z, (_, n) = _oriented(
        b, high, [outer.pair["n"], inner.pair["n"]], lambda o, i: abs(o.y - i.y) < 0.1 and i.y < 0 and i.x > o.x
    )
    r, _ = _oriented(b, outer.loads[0], [outer.pair["p"]], lambda p: abs(p.x) < 0.1 and p.y < 0)
    lower = down(y + left.bbox[1] - gap - a.bbox[3])
    upper = math.ceil(y + left.bbox[3] + gap - z.bbox[1])
    tap = (math.ceil(x + left.bbox[2] + gap - r.bbox[0] + 1), down(cap.bbox[1] - gap - r.bbox[3]), r.rot)
    # Align the two inner switch terminals and keep the outer clamp clear of its neighbours.
    for shift in (2, 3, 1, 4, 0):
        axis = x + shift * grid
        for offset in (0, -grid, grid, -2 * grid, 2 * grid):
            yield {
                left.ref: (x, y, left.rot),
                right.ref: (east, y + offset, right.rot),
                low: (round(axis - p.x, 5), lower, a.rot),
                high: (round(axis - n.x, 5), upper, z.rot),
                r.ref: tap,
            }


def _reach(board, pin, caps):
    pad = board.pad(pin)
    return min((math.dist(xy(pad), xy(st.pin(board, k, pad.net))), k) for k in caps)


def _escort(b, pin, cap, grid, gap):
    """Slide a vertical capacitor beside the switch and align its supply terminal."""
    q = b.comps[cap]
    pad = st.pin(b, cap, pin.net)
    ic = b.comps[pin.comp]
    dx = math.ceil((ic.bbox[2] + gap + q.x - q.bbox[0]) / grid) * grid
    dy = round((pin.y + q.y - pad.y) / grid) * grid
    for step in (0, 1, -1, 2, -2, 3, -3):
        yield (dx, dy + grid * step, q.rot)


def _audit(b, orig, owners, targets, moves, center):
    result = []
    for key, (old, ref, caps) in targets.items():
        new, near = _reach(b, key, caps)
        require(new <= old + 1e-6, "Nearest supply regressed at " + key)
        result.append(
            dict(
                ref=near,
                previous_ref=ref,
                pin=key,
                source="nearest_plane",
                before_mil=old,
                after_mil=new,
                limit_mil=caps[near]["limit"],
            )
        )
    for k, row in sorted(owners.items()):
        if k != center and k not in moves and orig.pad(row["ic_pin"]).comp not in moves:
            continue
        pin = b.pad(row["ic_pin"])
        new = math.dist(xy(pin), xy(st.pin(b, k, pin.net)))
        require(new <= row["dist"] + 1e-6, "Schematic reach regressed at " + pin.key)
        result.append(
            dict(
                ref=k,
                pin=pin.key,
                source=row["owner_source"],
                before_mil=row["dist"],
                after_mil=new,
                limit_mil=row["limit"],
            )
        )
    return result


def common_rail(src, args):
    """Find a unique movable reservoir on a routed supply shared by both switches."""
    trees = st.discover(src.prior)
    switches = trees[0].switches
    rails = set.intersection(*({p.net for p in src.prior.comps[k].pads} for k in switches))
    rails -= set(src.prior.planes)
    locked = set(src.plan["plans"]) | set(args.lock_ref)
    candidates = [r for r in semantic.decap_analysis(src.original) if r["net"] in rails]
    if len(candidates) == 1:
        row = candidates[0]
        cap = src.original.comps[row["cap"]]
        if (
            row["bulk"]
            and row["owner_source"] in ("schematic", "config")
            and cap.ref not in locked
            and not cap.fixed
            and cap.side == "Top"
            and not any(p.through for p in cap.pads)
            and all(sum(p.net == row["net"] for p in src.prior.comps[k].pads) == 1 for k in switches)
        ):
            return cap.ref
    return None


def _reservoir(src, board, trees, cap, grid, locked, args):
    """Centre a bulk capacitor in the free strip alongside a switch, preserving its orientation."""
    part = flat_layout.aligned(src.original, {cap}).comps[cap]
    stock = replace(board, comps={**board.comps, cap: part})
    margin = board.source["spec"]["clearance"]
    for ref in sorted(trees[0].switches, key=lambda k: math.dist(xy(board.comps[k]), xy(part))):
        host = board.comps[ref]
        y = round(host.y / grid) * grid
        bottom = y + part.bbox[1] - part.y - margin
        top = y + part.bbox[3] - part.y + margin
        left = host.bbox[2]
        right = min(
            (
                c.bbox[0]
                for c in board.comps.values()
                if c.ref != cap
                and c.side == "Top"
                and c.bbox[0] > left
                and c.bbox[3] > bottom
                and c.bbox[1] < top
            ),
            default=board.outline[2],
        )
        x = round((left + right) / (2 * grid)) * grid
        move = {cap: (x, y, part.rot)}
        if not all(mirrored_link.within_limit(b, move, args.max_move_mm) for b in (src.prior, src.original)):
            continue
        try:
            result = flat_layout.validate(stock, move, locked)
            transit._spacing(result, src.inherited)
        except ValueError:
            continue
        yield result, move


def variants(src, args, trees):
    prior = src.prior
    outer, inner = trees
    require(set(src.plan.get("bank", {}).get("refs", ())) == set(inner.loads), "No preceding tap bank")
    locked = set(src.plan["plans"]) | set(args.lock_ref)
    owners = {r["cap"]: r for r in semantic.decap_analysis(src.original)}
    refs = {p.comp for d in trees for n in d.names for p in prior.nets()[n]}
    caps = {
        r["cap"]: r
        for r in semantic.decap_analysis(prior)
        if prior.pad(r["ic_pin"]).comp in outer.switches
        and {p.net for p in prior.comps[r["cap"]].pads} == set(prior.planes)
    }
    require(len(caps) >= 2, "Missing local plane capacitors")
    targets = {}
    for k in outer.switches:
        pins = {r["ic_pin"] for r in caps.values() if prior.pad(r["ic_pin"]).comp == k}
        require(len(pins) == 1, "Ambiguous switch supply pin at " + k)
        pin = next(iter(pins))
        targets[pin] = (*_reach(prior, pin, caps), caps)
    mid = tuple(sum(x) / 2 for x in zip(*(xy(prior.comps[k]) for k in outer.switches), strict=True))
    centers = sorted(caps, key=lambda k: (math.dist(xy(prior.comps[k]), mid), k))
    grid = inner.pair["width_mil"]

    def choices(b, placement, trial, center, aligned):
        deficits = [
            trial.pad(pin)
            for pin, (old, _, group) in targets.items()
            if _reach(trial, pin, group)[0] > old + 1e-6
        ]
        if len(deficits) > 1:
            return
        if not deficits:
            yield b, placement
            return
        pin = deficits[0]
        for k in sorted(caps, key=lambda k: (math.dist(xy(pin), xy(trial.comps[k])), k)):
            if (
                k == center
                or k in locked
                or k not in owners
                or owners[k]["bulk"]
                or owners[k]["owner_source"] != "schematic"
            ):
                continue
            if k not in aligned:
                part = flat_layout.aligned(src.original, {k}).comps[k]
                aligned[k] = replace(b, comps={**b.comps, k: part})
            q = aligned[k]
            for move in _escort(
                replace(trial, comps={**trial.comps, k: q.comps[k]}),
                pin,
                k,
                grid,
                b.source["spec"]["clearance"],
            ):
                yield q, {**placement, k: move}

    for center in centers:
        if center not in owners or center in src.plan["plans"]:
            continue
        blank = flat_layout.aligned(src.original, refs | set(src.plan["plans"]) | {center})
        fixed = flat_layout.validate(blank, src.plan["plans"], src.options["lock_ref"])
        b = replace(
            prior,
            comps=fixed.comps,
            segs=[s for s in prior.segs if s.net in src.inherited],
            vias=[v for v in prior.vias if v.net in src.inherited],
            source=dict(prior.source, hole_gap_mil=args.hole_gap),
        )
        aligned = {}
        for placement in _positions(b, trees, center):
            if locked.intersection(placement):
                continue
            try:
                trial = flat_layout.validate(b, placement, locked)
            except ValueError:
                continue
            for current, moves in choices(b, placement, trial, center, aligned):
                if not all(
                    mirrored_link.within_limit(q, moves, args.max_move_mm) for q in (src.original, prior)
                ):
                    continue
                try:
                    board = flat_layout.validate(current, moves, locked)
                    transit._spacing(board, src.inherited)
                    report = _audit(board, src.original, owners, targets, moves, center)
                except ValueError:
                    continue
                yield board, moves, report, center
                cap = getattr(args, "rail_cap", None)
                if cap and cap not in locked and cap not in moves and cap != center:
                    for option, extra in _reservoir(src, board, trees, cap, grid, locked, args):
                        try:
                            feed = _audit(option, src.original, owners, targets, {**moves, **extra}, center)
                        except ValueError:
                            continue
                        yield option, {**moves, **extra}, feed, center
                        break
