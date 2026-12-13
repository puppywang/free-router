"""Remove avoidable paired transitions by jointly routing a closed group of pairs."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import replace
from itertools import islice

from . import route_pairs as rp
from .branch_route import safe_drills
from .control_maze import protected
from .explicit_graph import review
from .pair_path import channels
from .refine import pair_nets, quality, reasons
from .return_refit import retarget
from .si import run_si
from .spacing import SpacingIndex, trace


def groups(board, z, permitted, locked):
    """Project buried spans onto the shared endpoint face to find actual blocking pairs."""
    skip = set(locked) | protected(board)
    pins = board.nets()
    eligible = {}
    owners = {}
    for dp in board.diff_pairs:
        nets = set(pair_nets(dp))
        if dp["name"] not in permitted or skip & nets or any(len(pins.get(n, ())) != 2 for n in nets):
            continue
        if any(
            type(dp.get(k)) not in (int, float) or not math.isfinite(dp[k]) or dp[k] <= 0
            for k in ("width_mil", "gap_mil")
        ):
            continue
        try:
            before = quality(board, dp, z)
        except ValueError:
            continue
        if not before["path"]["symmetric"] or before["unpaired_vias"]:
            continue
        eligible[dp["name"]] = (dp, before)
        owners.update({n: dp["name"] for n in nets})
    choices = []
    index = SpacingIndex(board)
    for name, (dp, before) in eligible.items():
        path = before["path"]
        faces = {face for k in ("p", "n") for face in path[k]["endpoints"]}
        if len(faces) != 1 or min(path[k]["vias"] for k in ("p", "n")) < 2:
            continue
        layer = next(iter(faces))
        nets = set(pair_nets(dp))
        hits = Counter()
        fixed = 0
        for s in board.segs:
            if s.net not in nets or s.layer == layer:
                continue
            for o in index.blockers(trace(replace(s, layer=layer))):
                if o.net in nets:
                    continue
                if o.kind in ("Track", "Via") and o.net in owners:
                    hits[owners[o.net]] += 1
                else:
                    fixed += 1
        # Never free a whole bus on the strength of a corridor estimate.
        if len(hits) > 2 or (not hits and fixed):
            continue
        blockers = sorted(hits, key=lambda k: (-hits[k], k))
        saving = sum(path[k]["barrel_mm"] for k in ("p", "n"))
        choices.append((fixed, len(hits), -saving, name, blockers, hits))
    for fixed, _, _, name, blockers, hits in sorted(choices):
        yield (
            [eligible[k] for k in [name, *blockers]],
            dict(primary=name, blockers=blockers, projected_hits=dict(hits), fixed_hits=fixed),
        )


def _allowed(old, new, primary):
    if set(reasons(old, new, 0)) - {"no_gain"}:
        return False
    p, q = old["path"], new["path"]
    if q["skew_mm"] > p["skew_mm"] + 1e-6:
        return False
    if primary:
        return all(q[k]["vias"] == 0 and q[k]["mm"] < p[k]["mm"] - 1e-6 for k in ("p", "n"))
    return all(q[k]["vias"] <= p[k]["vias"] and q[k]["mm"] <= p[k]["mm"] + 1e-6 for k in ("p", "n"))


def _surface(current, dp, z, series, pending, locked, limit, size, anchors, old, event):
    """Sample distinct launch grids before committing a route across the obstacle."""
    gap = max(
        dp["gap_mil"],
        current.source.get("editor_gaps", {}).get(("Track", "Track"), 0),
        *(current.rules.clearance_of(n) for n in pair_nets(dp)),
    )
    pitch = dp["width_mil"] + gap + 0.1
    steps = [round(pitch * 0.66, 3)]
    if limit >= 6000:
        steps.extend([pitch * 0.5 + 0.1, math.ceil(pitch * 0.5)])
    steps = list(dict.fromkeys(steps))
    choices = []
    for j, step in enumerate(steps):
        quota = limit // (len(steps) - j)
        limit -= quota
        if not quota:
            continue
        log = dict(name=dp["name"], step_mil=step, checks=Counter(), rejected=Counter(), proposals=0)
        event["searches"].append(log)
        for candidate, row in rp._solutions(
            current,
            dp,
            z,
            series,
            pending,
            set(),
            locked,
            quota,
            0,
            {size},
            0,
            log,
            (),
            anchors,
            old,
            surface_step=step,
        ):
            if _allowed(old, row["after"], True):
                path = row["after"]["path"]
                log["length_mm"] = path["p"]["mm"] + path["n"]["mm"]
                row["step_mil"] = step
                choices.append(((log["length_mm"], path["skew_mm"]), candidate, row))
                break
    for _, candidate, row in sorted(choices, key=lambda option: option[0]):
        yield candidate, row


def _group(board, items, event, z, series, budget, via_limit, size):
    names = {n for dp, _ in items for n in pair_nets(dp)}
    anchors, _ = rp._access_pads(board, [dp for dp, _ in items])
    pristine = rp._unroute(board, names)
    locked = set(board.nets())
    baseline = run_si(board)
    original = {row["name"]: row for row in channels(board, series, z)}
    event.update(searches=[], rejected=Counter(), accepted=False)
    # Share one check budget between the surface route, displaced pairs and retries.
    remaining = budget

    def solve(current, i, rows):
        nonlocal remaining
        if i == len(items):
            try:
                if rp._open(current)[0]:
                    raise ValueError("exchange connectivity")
                changed = [v for v in current.vias if v.net in names]
                if changed:
                    safe_drills(current, changed)
                review(current, names)
                final = run_si(current)
                rp._check_si(baseline, final, names)
                for c in channels(current, series, z):
                    if not c["accepted"] or c["skew_mm"] > original[c["name"]]["skew_mm"] + 1e-6:
                        raise ValueError("serial channel regression")
                if len(current.vias) >= len(board.vias):
                    raise ValueError("no via saving")
            except ValueError as exc:
                event["rejected"][str(exc)] += 1
                return
            return current, rows, final
        if remaining < 1:
            return
        dp, old = items[i]
        pending = {n for other, _ in items[i + 1 :] for n in pair_nets(other)}
        limit = remaining // (len(items) - i)
        if i and limit >= 12000:
            # Reserve enough checks to retry a different surface corridor
            # when the first route strands its companion.
            limit = limit * 2 // 3
        if not limit:
            return
        remaining -= limit
        # No signal is soft, no ground can move. A partial group is never published.
        if i == 0:
            candidates = _surface(current, dp, z, series, pending, locked, limit, size, anchors, old, event)
        else:
            log = dict(name=dp["name"], checks=Counter(), rejected=Counter(), proposals=0)
            event["searches"].append(log)
            cap = min(via_limit, old["path"]["p"]["vias"], old["path"]["n"]["vias"])
            candidates = rp._solutions(
                current, dp, z, series, pending, set(), locked, limit, cap, {size}, 0, log, (), anchors, old
            )
        for routed, row in islice(candidates, 4):
            if row["moves"] or not _allowed(old, row["after"], i == 0):
                event["rejected"]["pair quality"] += 1
                continue
            result = solve(routed, i + 1, rows + [row])
            if result is not None:
                return result
            if remaining <= 0:
                break

    winner = solve(pristine, 0, [])
    if winner:
        current, rows, _ = winner
        event.update(
            accepted=True,
            saved_vias=len(board.vias) - len(current.vias),
            before={dp["name"]: q for dp, q in items},
            saved_mm=sum(
                q["path"][k]["mm"] - row["after"]["path"][k]["mm"]
                for (_, q), row in zip(items, rows)
                for k in ("p", "n")
            ),
        )
    return winner


def optimize(board, z, series, report, *, limit, budget, via_limit, via_size, locked, standalone=False):
    """Keep a valid incumbent until a complete, independently checked exchange exists."""
    if not limit:
        return None
    permitted = {dp["name"] for dp in board.diff_pairs} if standalone else set(report["targets"])
    records = report["pair_exchanges"] = []
    sizes = {(v.d, v.drill) for v in board.vias}
    size = tuple(via_size) if via_size else next(iter(sizes)) if len(sizes) == 1 else None
    if not size:
        return None
    rows = {r["name"]: r for r in report["pairs"]}
    current = board
    tried = set()
    final = None
    while len(records) < limit and permitted:
        choice = next(
            ((g, e) for g, e in groups(current, z, permitted, locked) if e["primary"] not in tried), None
        )
        if choice is None:
            break
        items, event = choice
        records.append(event)
        tried.add(event["primary"])
        try:
            winner = _group(current, items, event, z, series, budget, via_limit, size)
        except ValueError as exc:
            event.update(accepted=False, reason=str(exc))
            continue
        if not winner:
            continue
        current, updates, final = winner
        for row in updates:
            key = row["name"]
            permitted.discard(key)
            if key in rows:
                row = dict(row, moves=rows[key]["moves"], neighbour_paths=rows[key]["neighbour_paths"])
                try:
                    current, final, row, changes = retarget(
                        current, final, row, event["before"][key], report.get("ground_targets"), locked
                    )
                    if changes:
                        report.setdefault("return_adjustments", []).extend(changes)
                except ValueError as exc:
                    event["rejected"]["return refit: " + str(exc)] += 1
            rows[key] = row
    if final is None:
        return None
    if standalone:
        changed = {n for row in rows.values() for n in row["nets"]}
        report.update(
            exchange_only=True,
            targets=list(rows),
            signal_targets=[],
            control_paths=[],
            displaced_pairs={k: q for e in records if e["accepted"] for k, q in e["before"].items()},
            ripped_up=dict(
                lines=sum(s.net in changed for s in board.segs), vias=sum(v.net in changed for v in board.vias)
            ),
        )
        report.pop("reason", None)
    report.update(
        pairs=list(rows.values()),
        accepted=True,
        after=rp._open(current)[1],
        channels=channels(current, series, z),
        metrics=final["metrics"],
        issues=final["issues"],
        return_paths=final["return_paths"],
    )
    return current
