"""Multi-objective fit of isolated ground stitches on a calibrated reference plane.

Three objectives, never trading one against another:

1. **Antipad margin.** Move isolated stitches whose annulus sits close to a
   foreign via's measured antipad until the gap reaches ``goal`` mil. A pad
   fanout via with one straight arm may slide along that arm instead.
2. **Return distance.** Add calibrated stitches, one at a time, until every
   layer transition has a ground via within ``target`` mil.
3. **Via count.** Optionally drop isolated stitches that no return relies on.

Signal copper, foreign vias, other pad-attached ground vias and the via size
are never changed. Every accepted step keeps the whole board inside the measured
plane clearance, the modelled planes connected and each return distance at or
below ``max(before, target)``. The worst return and the smallest margin never grow.
"""

from __future__ import annotations

import math
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np

from . import branch_route, ground_review, plane_access, plane_feedback
from .control_maze import protected
from .link_job import require
from .model import Seg, Via
from .route_returns import _annulus, _covered, _fills, stitch
from .si import PlaneMap, run_si
from .spacing import Shape, SpacingIndex, separation, trace
from .via_relief import hole, inside, tail

STEP = 0.5  # lattice pitch of candidate moves in mil


def _config(board):
    cfg = board.source.get("plane_feedback")
    require(cfg and cfg.get("full_width"), "Need calibrated full-width clearance")
    return cfg


def margins(board, cfg):
    """Annulus-to-antipad gap of every ground via, in mil, keyed by via index."""
    net, gap = cfg["net"], cfg["clearance_mil"]
    foreign = np.array([(v.x, v.y, v.d) for v in board.vias if v.net != net])
    require(len(foreign), "Expected signal vias on the reference plane")
    out = {}
    for i, v in enumerate(board.vias):
        if v.net == net:
            d = np.hypot(foreign[:, 0] - v.x, foreign[:, 1] - v.y) - (foreign[:, 2] + v.d) / 2
            out[i] = float(d.min()) - gap
    return out


def isolated(board, net):
    """Ground vias carrying no trace and touching no pad: pure plane stitches."""
    pads = [
        Shape(p.net, g.layer, g.points, g.radius, p.key)
        for p in board.nets().get(net, [])
        for g in p.geometry
    ]
    lines = [trace(s) for s in board.segs if s.net == net]
    result = set()
    for i, v in enumerate(board.vias):
        if v.net != net or tail(board, v):
            continue
        h = hole(v)
        if any(separation(h, s) < 1e-7 for s in lines) or any(separation(h, p) < 1e-7 for p in pads):
            continue
        result.add(i)
    return result


def _returns(si):
    rows = si["return_paths"]
    require(
        rows and not any(p["missing"] or p["nearest_mil"] is None for p in rows),
        "Need a routed board with covered return paths",
    )
    return {(p["net"], tuple(p["at"])): p["nearest_mil"] for p in rows}


def returns_ok(old, new, target):
    """Same transitions, none beyond ``max(old, target)``, and no larger worst case."""
    return (
        old.keys() == new.keys()
        and all(new[k] <= max(old[k], target) + 1e-7 for k in old)
        and max(new.values()) <= max(old.values()) + 1e-7
    )


class Sites:
    """Spacing, plane cover and drill checks for one ground stitch position."""

    def __init__(self, board, cfg, si):
        self.board = board
        self.net = cfg["net"]
        self.size = tuple(cfg["via_size_mil"])
        self.layers = set(board.planes[self.net])
        self.pm = PlaneMap(board, si["config"])
        self.fills = (
            _fills(
                Path(board.source["dsn"]).read_text(encoding="utf-8-sig"),
                self.net,
                tuple(board.source["dsn_to_board_offset"]),
            )
            if board.source.get("dsn")
            else {}
        )

    def legal(self, board, index, via):
        copper = hole(via)
        gap = max(board.rules.clearance_of(self.net), index.gaps.get(("Via", "Via"), 0))
        if not inside(board, copper) or index.blocker(copper, gap, include_same=True):
            return False
        site = (via.x, via.y)
        if not _covered(self.pm, self.net, self.layers, site, via.d / 2):
            return False
        if not _annulus(self.fills, self.layers, site, via.d / 2):
            return False
        try:
            branch_route.safe_drills(board, [via])
        except ValueError:
            return False
        return True


def _accept(board, cfg, base, target):
    """Whole-board checks for a candidate, returning its return map or ``None``."""
    si = run_si(board)
    if si["issues"]:
        return None
    try:
        new = _returns(si)
    except ValueError:
        return None
    if not returns_ok(base, new, target):
        return None
    if not plane_feedback.review(board, cfg)["passed"]:
        return None
    return new


def _connected(board, net):
    return all(plane_access.assess(board, net, cell)["model_connected"] for cell in (2.0, 1.0))


def _offsets(reach):
    count = int(reach / STEP)
    g = np.arange(-count, count + 1) * STEP
    a, b = np.meshgrid(g, g)
    keep = (a * a + b * b <= reach * reach) & ((a != 0) | (b != 0))
    return a[keep], b[keep]


def _widen(board, cfg, sites, base, i, goal, target, reach, stats):
    """Move one stitch to the nearest lattice site reaching ``goal``, else the widest gain."""
    net, gap = cfg["net"], cfg["clearance_mil"]
    v = board.vias[i]
    foreign = np.array([(u.x, u.y, u.d) for u in board.vias if u.net != net])
    dx, dy = _offsets(reach)
    x, y = np.round(v.x + dx, 4), np.round(v.y + dy, 4)
    m = (
        np.min(
            np.hypot(x[:, None] - foreign[None, :, 0], y[:, None] - foreign[None, :, 1])
            - (foreign[None, :, 2] + v.d) / 2,
            axis=1,
        )
        - gap
    )
    now = margins(board, cfg)[i]
    shift = np.hypot(dx, dy)
    good = np.flatnonzero(m >= goal)
    order = list(good[np.argsort(shift[good], kind="stable")])
    # Fall back to the largest partial improvement when the goal is out of reach.
    rest = np.flatnonzero((m < goal) & (m > now + STEP / 2))
    order += list(rest[np.lexsort((shift[rest], -m[rest]))])
    fixed = replace(board, vias=board.vias[:i] + board.vias[i + 1 :])
    index = SpacingIndex(fixed, octagonal_vias=True)
    tried = 0
    for k in order:
        moved = replace(v, x=float(x[k]), y=float(y[k]))
        if not sites.legal(fixed, index, moved):
            continue
        trial = replace(board, vias=board.vias.copy())
        trial.vias[i] = moved
        tried += 1
        stats["tested"] += 1
        new = _accept(trial, cfg, base, target)
        if new is not None and _connected(trial, net):
            return trial, new, {"op": "move", "index": i, "before": asdict(v), "after": asdict(moved),
                                "margin_before": now, "margin_after": float(m[k])}
        if tried >= 40:
            break
    return None


def arm(board, i, net):
    """The single straight trace of a pad fanout via, oriented away from the via."""
    v = board.vias[i]
    arms = tail(board, v)
    if len(arms) != 1:
        return None
    j, s = arms[0]
    if s.arc >= 0:
        return None
    h = hole(v)
    lines = [trace(t) for k, t in enumerate(board.segs) if t.net == net and k != j]
    pads = [Shape(p.net, g.layer, g.points, g.radius, p.key) for p in board.nets().get(net, []) for g in p.geometry]
    if any(separation(h, t) < 1e-7 for t in lines) or any(separation(h, p) < 1e-7 for p in pads):
        return None
    if math.hypot(s.x2 - s.x1, s.y2 - s.y1) < STEP:
        return None
    return j, s


def _slide(board, cfg, sites, base, i, goal, target, reach, stats):
    """Slide a fanout via along its own arm, keeping the far end and direction."""
    net, gap = cfg["net"], cfg["clearance_mil"]
    found = arm(board, i, net)
    if found is None:
        return None
    j, s = found
    v = board.vias[i]
    length = math.hypot(s.x2 - s.x1, s.y2 - s.y1)
    ux, uy = (s.x1 - s.x2) / length, (s.y1 - s.y2) / length  # far end -> via
    foreign = np.array([(u.x, u.y, u.d) for u in board.vias if u.net != net])
    now = margins(board, cfg)[i]
    options = []
    for k in range(1, int(reach / STEP) + 1):
        for sign in (1, -1):
            t = length + sign * k * STEP
            if t < v.d / 2 + s.w / 2:
                continue
            x, y = round(s.x2 + ux * t, 4), round(s.y2 + uy * t, 4)
            m = float(np.min(np.hypot(foreign[:, 0] - x, foreign[:, 1] - y) - (foreign[:, 2] + v.d) / 2)) - gap
            if m > now + STEP / 2:
                options.append((m < goal - 1e-7, -m if m < goal else 0.0, k, x, y, m))
    options.sort()
    segs = board.segs[:j] + board.segs[j + 1 :]
    fixed = replace(board, segs=segs, vias=board.vias[:i] + board.vias[i + 1 :])
    index = SpacingIndex(fixed, octagonal_vias=True, octagonal_tracks=True)
    tried = 0
    orig = board.segs[j]
    head = (orig.x1, orig.y1) == (v.x, v.y)
    for *_, x, y, m in options:
        moved = replace(v, x=x, y=y)
        # Keep the stored orientation; only the via end moves.
        line = replace(orig, x1=x, y1=y) if head else replace(orig, x2=x, y2=y)
        if not sites.legal(fixed, index, moved) or index.blocker(trace(line)) or not inside(board, trace(line)):
            continue
        trial = replace(board, segs=board.segs.copy(), vias=board.vias.copy())
        trial.vias[i] = moved
        trial.segs[j] = line
        tried += 1
        stats["tested"] += 1
        new = _accept(trial, cfg, base, target)
        if new is not None and _connected(trial, net):
            return trial, new, {"op": "slide", "index": i, "segment": j, "before": asdict(v), "after": asdict(moved),
                                "segment_before": asdict(orig), "segment_after": asdict(line),
                                "margin_before": now, "margin_after": m}
        if tried >= 40:
            break
    return None


def _reinforce(board, cfg, sites, base, goal, target, stats):
    """Add the single calibrated stitch that best reduces the over-target returns."""
    si = run_si(board)
    over = [dict(p, missing=True, limit_mil=target) for p in si["return_paths"] if p["nearest_mil"] > target]
    if not over:
        return None
    net = cfg["net"]
    pools = []
    # Sites meeting the target first, then any site that shortens one return.
    loose = [[dict(p, limit_mil=p["nearest_mil"] - 1.0)] for p in over if p["nearest_mil"] - 1.0 > 0]
    groups = [over, *([p] for p in over)] if len(over) > 1 else [over]
    for group in [*groups, *loose]:
        try:
            trial, _, _ = stitch(board, dict(si, return_paths=group), {p["net"] for p in group}, (), sites.size)
        except ValueError:
            continue
        pools.extend(trial.vias[len(board.vias) :])
    index = SpacingIndex(board, octagonal_vias=True)
    best = None
    seen = set()
    for via in pools:
        if (via.x, via.y) in seen:
            continue
        seen.add((via.x, via.y))
        one = replace(board, vias=[*board.vias, via])
        if margins(one, cfg)[len(board.vias)] < goal or not sites.legal(board, index, via):
            continue
        stats["tested"] += 1
        new = _accept(one, cfg, base, target)
        if new is None:
            continue
        score = (_excess(new, target), max(new.values()), sum(new.values()))
        if best is None or score < best[0]:
            best = score, via, one, new
    if best is None or best[0][0] >= _excess(base, target) - 1e-7:
        return None
    _, via, one, new = best
    if not _connected(one, net):
        return None
    return one, new, {"op": "add", "after": asdict(via), "margin_after": margins(one, cfg)[len(board.vias)],
                      "worst_after_mil": best[0][1], "excess_after_mil": best[0][0]}


def _excess(returns, target):
    return sum(max(0.0, r - target) for r in returns.values())


def _prune(board, cfg, base, target, allowed, stats, goal=0.0):
    """Drop one isolated stitch: a thin one first, then the one changing the returns least.

    Removing a stitch below the margin goal also raises the margin objectives,
    and pruning cheaper stitches first can make a thin one indispensable.
    """
    m = margins(board, cfg)
    best = None
    for i in sorted(allowed):
        trial = replace(board, vias=board.vias[:i] + board.vias[i + 1 :])
        stats["tested"] += 1
        new = _accept(trial, cfg, base, target)
        if new is None:
            continue
        cost = (m[i] >= goal - 1e-7, sum(new.values()) - sum(base.values()))
        if best is None or cost < best[0]:
            best = cost, i, trial, new
    if best is None:
        return None
    _, i, trial, new = best
    if not _connected(trial, cfg["net"]):
        return None
    return trial, new, {"op": "remove", "index": i, "before": asdict(board.vias[i])}


def summary(board, cfg, goal):
    m = margins(board, cfg)
    r = _returns(run_si(board))
    return {
        "vias": len(board.vias),
        "ground_vias": len(m),
        "minimum_margin_mil": min(m.values()),
        "below_goal": sum(x < goal - 1e-7 for x in m.values()),
        "margin_deficit_mil": sum(max(0.0, goal - x) for x in m.values()),
        "worst_return_mil": max(r.values()),
        "return_sum_mil": sum(r.values()),
    }


def optimize(board, *, goal=3.0, target=None, reach=16.0, max_add=4, prune=False, locked=()):
    cfg = _config(board)
    net = cfg["net"]
    require(net not in set(locked) | protected(board), "Locked ground net")
    require(math.isfinite(goal) and 0 <= goal <= 20, "Invalid margin goal")
    require(math.isfinite(reach) and STEP <= reach <= 60, "Invalid move reach")
    require(target is None or (math.isfinite(target) and 0 < target <= 100), "Invalid return target")
    require(0 <= max_add <= 16, "Invalid stitch limit")
    si = run_si(board)
    base = _returns(si)
    limit = max(base.values()) if target is None else target
    stats = {"goal_mil": goal, "target_mil": target, "reach_mil": reach, "tested": 0,
             "before": summary(board, cfg, goal)}
    plan = {"groups": [], "stats": stats}
    sites = Sites(board, cfg, si)
    current = board

    # 1. Margin: worst stitch first; re-rank after each move.
    stuck = set()
    while True:
        m = margins(current, cfg)
        free = isolated(current, net)
        queue = sorted(
            (g, i)
            for i, g in m.items()
            if (i in free or arm(current, i, net)) and g < goal - 1e-7 and i not in stuck
        )
        if not queue:
            break
        _, i = queue[0]
        move = _widen if i in free else _slide
        step = move(current, cfg, sites, base, i, goal, limit, reach, stats)
        if step is None:
            stuck.add(i)
            continue
        current, base, row = step
        plan["groups"].append(row)
        if row["margin_after"] < goal:
            stuck.add(i)

    # 2. Returns: add stitches while the worst transition exceeds the target.
    added = 0
    while target is not None and added < max_add and max(base.values()) > target + 1e-7:
        step = _reinforce(current, cfg, sites, base, goal, target, stats)
        if step is None:
            break
        current, base, row = step
        plan["groups"].append(row)
        added += 1

    # 3. Via count: drop stitches no return needs, never one this job added or moved.
    if prune:
        touched = {(g["after"]["x"], g["after"]["y"]) for g in plan["groups"] if "after" in g}
        while True:
            free = {i for i in isolated(current, net) if (current.vias[i].x, current.vias[i].y) not in touched}
            step = _prune(current, cfg, base, limit, free, stats, goal)
            if step is None:
                break
            current, base, row = step
            plan["groups"].append(row)

    stats["after"] = summary(current, cfg, goal)
    if plan["groups"] and not _improved(stats["before"], stats["after"]):
        plan["groups"] = []
        plan["rejected"] = "No objective improved"
        return board, plan
    return (current if plan["groups"] else board), plan


def _improved(a, b):
    return (
        b["minimum_margin_mil"] >= a["minimum_margin_mil"] - 1e-7
        and b["below_goal"] <= a["below_goal"]
        and b["worst_return_mil"] <= a["worst_return_mil"] + 1e-7
        and b["margin_deficit_mil"] <= a["margin_deficit_mil"] + 1e-7
        and (
            b["minimum_margin_mil"] > a["minimum_margin_mil"] + 1e-7
            or b["below_goal"] < a["below_goal"]
            or b["margin_deficit_mil"] < a["margin_deficit_mil"] - 1e-3
            or b["worst_return_mil"] < a["worst_return_mil"] - 1e-7
            or b["vias"] < a["vias"]
        )
    )


def replay(before, plan):
    """Apply the recorded steps to the input board."""
    vias, segs = before.vias.copy(), before.segs.copy()
    for g in plan["groups"]:
        if g["op"] == "move":
            require(asdict(vias[g["index"]]) == g["before"], "Replay mismatch")
            vias[g["index"]] = Via(**g["after"])
        elif g["op"] == "slide":
            require(
                asdict(vias[g["index"]]) == g["before"] and asdict(segs[g["segment"]]) == g["segment_before"],
                "Replay mismatch",
            )
            vias[g["index"]] = Via(**g["after"])
            segs[g["segment"]] = Seg(**g["segment_after"])
        elif g["op"] == "add":
            vias.append(Via(**g["after"]))
        elif g["op"] == "remove":
            require(asdict(vias[g["index"]]) == g["before"], "Replay mismatch")
            del vias[g["index"]]
        else:
            raise ValueError("Unknown ground fit step")
    return replace(before, vias=vias, segs=segs)


def review(before, after, plan, z, series):
    """Independent proof: replay, invariants, calibrated plane and pair paths."""
    from .parallel_job import _paths

    cfg = _config(before)
    net = cfg["net"]
    stats = plan["stats"]
    goal, target = stats["goal_mil"], stats["target_mil"]
    require(
        [s for s in before.segs if s.net != net] == [s for s in after.segs if s.net != net]
        and len(before.segs) == len(after.segs),
        "Changed signal copper",
    )
    require(
        [v for v in before.vias if v.net != net] == [v for v in after.vias if v.net != net],
        "Changed foreign via",
    )
    replayed = replay(before, plan)
    require(replayed.vias == after.vias and replayed.segs == after.segs, "Result differs from recorded steps")
    for g in plan["groups"]:
        if g["op"] == "slide":
            a, b = Seg(**g["segment_before"]), Seg(**g["segment_after"])
            v, w = g["before"], g["after"]
            ends = [(a.x1, a.y1), (a.x2, a.y2)]
            require((v["x"], v["y"]) in ends, "Slide arm does not start at the via")
            far = ends[1] if ends[0] == (v["x"], v["y"]) else ends[0]
            moved = [(b.x1, b.y1), (b.x2, b.y2)]
            require(
                (a.layer, a.w, a.net, a.arc) == (b.layer, b.w, b.net, b.arc)
                and set(moved) == {far, (w["x"], w["y"])}
                and abs((v["x"] - far[0]) * (w["y"] - far[1]) - (v["y"] - far[1]) * (w["x"] - far[0]))
                < 1e-3 * max(1.0, math.dist(far, (v["x"], v["y"]))),
                "Slide left the original arm",
            )
    free = isolated(before, net)
    original = {(v.x, v.y): i for i, v in enumerate(before.vias)}
    kept = {(v.x, v.y) for v in after.vias}
    slid = {g["index"] for g in plan["groups"] if g["op"] == "slide"}
    for i, v in enumerate(before.vias):
        if v.net == net and i not in free and i not in slid:
            require((v.x, v.y) in kept, "Changed pad-attached ground via")
    arms = {(g["after"]["x"], g["after"]["y"]) for g in plan["groups"] if g["op"] == "slide"}
    for v in after.vias:
        if v.net == net and (v.x, v.y) not in original:
            require([v.d, v.drill] == cfg["via_size_mil"], "Uncalibrated stitch size")
            if (v.x, v.y) in arms:
                require(len(tail(after, v)) == 1, "Slid via lost its arm")
            else:
                require(not tail(after, v), "New stitch carries a trace")
    proof = plane_feedback.review(after, cfg)
    require(proof["passed"], "Calibrated clearance regression")
    branch_route.safe_drills(after, [v for v in after.vias if (v.x, v.y) not in original])
    ground_review.review(after, {net})
    old, new = run_si(before), run_si(after)
    require(not new["issues"], "SI findings")
    a, b = _returns(old), _returns(new)
    limit = max(a.values()) if target is None else target
    require(returns_ok(a, b, limit), "Return regression")
    first, last = summary(before, cfg, goal), summary(after, cfg, goal)
    require(first == stats["before"] and last == stats["after"], "Stale objective record")
    require(_improved(first, last), "No verified objective gain")
    return {
        "gain_mm": 0.0,
        "return_gain_mil": first["worst_return_mil"] - last["worst_return_mil"],
        "margin_gain_mil": last["minimum_margin_mil"] - first["minimum_margin_mil"],
        "objectives": {"before": first, "after": last},
        "returns": new["return_paths"],
        "geometry": proof,
        **_paths(before, after, z, series),
    }
