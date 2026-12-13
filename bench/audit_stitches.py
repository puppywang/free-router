"""Replay signal rollbacks and trace ground ownership backwards across exchanges."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import replace

from free_router.control_maze import protected
from free_router.model import Seg, Via, is_gnd
from free_router.signal_maze import rules
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def path_digest(proof):
    return hashlib.sha256(json.dumps(proof, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _path_cut(board, s, candidates):
    """Check each temporarily removed tree separately against the chosen path."""
    proof = s["path_cut"]
    n = s["name"]
    lines = [Seg(**v) for v in proof["lines"]]
    vias = [Via(**v) for v in proof["vias"]]
    old = [Seg(**v) for v in proof["old_lines"]]
    drills = [Via(**v) for v in proof["old_vias"]]
    _require(
        candidates == proof["candidates"]
        and set(candidates) == {v.net for v in old + drills}
        and lines
        and all(v.net == n for v in lines + vias),
        "Different speculative signal geometry",
    )
    gap = rules(board, n)[1]
    witnesses = []
    for name in candidates:
        other = replace(
            board, comps={}, segs=[v for v in old if v.net == name], vias=[v for v in drills if v.net == name]
        )
        index = SpacingIndex(other, octagonal_tracks=True, octagonal_vias=True)
        for shape in [*map(trace, lines), *map(hole, vias)]:
            hit = next((v for v in index.blockers(shape, gap) if v.net == name), None)
            if hit:
                witnesses.append(
                    dict(
                        net=name,
                        layer=hit.layer if shape.layer == "*" else shape.layer,
                        path=shape.points,
                        obstacle=hit.points,
                    )
                )
                break
        else:
            for a in vias:
                for b in other.vias:
                    dist = math.dist((a.x, a.y), (b.x, b.y)) - (a.drill + b.drill) / 2
                    if dist < board.source.get("hole_gap_mil", 0) - 1e-7:
                        witnesses.append(dict(net=name, layer="*", path=[[a.x, a.y]], obstacle=[[b.x, b.y]]))
                        break
                else:
                    continue
                break
    victims = [w["net"] for w in witnesses]
    _require(victims == s["rollback"] and 0 < len(victims) < len(candidates), "Different path blockers")

    def signature(copper, name):
        return Counter(tuple(vars(v).items()) for v in copper if v.net == name)

    unchanged = [
        key
        for key in candidates
        if key not in victims and signature(old + drills, key) == signature(board.segs + board.vias, key)
    ]
    return dict(
        candidates=candidates,
        proof_sha256=path_digest(proof),
        witnesses=witnesses,
        unchanged=unchanged,
        same_path=signature(lines + vias, n) == signature(board.segs + board.vias, n),
    )


def _prefix(report, board=None):
    """Follow only ordinary signal retries, including rollbacks across a prior exchange."""
    other = {"planar", "distribution", "feed", "rail"}
    logs = [
        s for s in report["signal_searches"] if "round" in s and "reserved" in s and not other.intersection(s)
    ]
    done = []
    cuts = []
    spent = 0
    opts = report["options"]
    for s in logs:
        name = s["name"]
        if name in [r["name"] for r in done] and s["round"] == 0:
            # A new pair solution can restart the complete signal stage.
            done = []
            cuts = []
            spent = 0
        if "stitch_attempts" in s or ("stitch_limit" in opts and "stitch_exchange" in s):
            trials = s.get("stitch_attempts", [])
            _require(
                trials
                and all(0 <= a["checks"] <= 16000 for a in trials)
                and ("stitch_exchange" not in s or trials == s["stitch_exchange"]["attempts"]),
                "Missing exchange work",
            )
            spent += sum(a["checks"] for a in trials)
            _require(spent <= min(48000, opts["budget"]), "Exchange search over budget")
        if "reason" not in s:
            done.append(s)
            continue
        if "rollback" not in s:
            done = []
            cuts = []
            spent = 0
            continue
        before = [r["name"] for r in done]
        removed = s["rollback"]
        if "path_cut" in s:
            _require("retained" in s, "Missing path restoration")
        if "retained" in s:
            blockers = s["routing_obstacles"]
            expected = [n for n in before if blockers.get(n, 0)]
            extra = {}
            if "path_cut" in s:
                _require(opts.get("path_retry") and board is not None, "Unexpected path retry")
                extra = _path_cut(board, s, expected)
            _require(
                opts.get("selective_retry")
                and removed
                and (extra or expected == removed)
                and not any("stitch_exchange" in r and r["name"] in expected for r in done),
                "Different selective rollback",
            )
            kept = [n for n in before[before.index(expected[0]) :] if n not in removed]
            _require(kept and kept == s["retained"], "Unverified preserved signals")
            cuts.append(dict(failed=name, released=removed, retained=kept, round=s["round"], **extra))
        else:
            _require(not removed or removed == before[-len(removed) :], "Non-prefix signal retry")
        done = [r for r in done if r["name"] not in removed]
    return done, cuts


def review(board, report, si, initial, *, z=None, final=None):
    from . import audit_access

    rows = [r for r in report.get("signals", ()) if r.get("stitch_exchange")]
    logs = report.get("signal_searches", ())
    repairs = report.get("ground_repairs", [])
    if (
        not rows
        and not repairs
        and not report.get("pocket_refit")
        and not any(
            {"stitch_exchange", "stitch_attempts", "retained", "path_cut", "track_pocket"}.intersection(s)
            for s in logs
        )
    ):
        return None
    opts = report["options"]
    done, cuts = _prefix(report, board)
    names = [s["name"] for s in done]
    _require(
        len(names) == len(set(names)) and names == [r["net"] for r in report["signals"] if r["net"] in names],
        "Different surviving signal order",
    )
    exchanges = [s["stitch_exchange"] for s in done if "stitch_exchange" in s]
    limit = opts.get("stitch_limit", 1)
    _require(
        type(limit) == int
        and 1 <= limit <= 8
        and len(rows) <= limit
        and exchanges == [r["stitch_exchange"] for r in rows],
        "Unverified stitch exchange",
    )
    result = dict(selective=cuts)
    construction = board if (report.get("reference_search") or {}).get("mode") in ("recovered", "compared") else None
    pockets = [
        audit_access.pocket(final or board, s, opts, construction=construction)
        for s in done if "track_pocket" in s
    ]
    if pockets:
        result["pockets"] = pockets
    if report.get("pocket_refit"):
        result["refit"] = audit_access.refit(board, report, pockets, initial, z)
    if repairs:
        allowed = {s["name"] for s in done if "stitch_exchange" not in s}
        result["ground_repairs"] = []
        for proof in repairs:
            event = audit_access.plane_repair(final or board, report, proof, initial, allowed, z)
            result["ground_repairs"].append(event)
            allowed.difference_update(event["order"])
    if not rows:
        return result
    owners = {r["name"]: [(m, j) for j, m in enumerate(r["moves"])] for r in report["pairs"]}
    holes = {(v.net, v.x, v.y) for v in board.vias}
    events = [_undo(board, report, si, initial, row, owners, holes) for row in reversed(rows)]
    if len(events) == 1:
        result.update(exchange=events[0]["exchange"], witnesses=events[0]["witnesses"])
    else:
        result["exchanges"] = events[::-1]
    return result


def _undo(board, report, si, initial, row, owners, holes):
    opts = report["options"]
    event = row["stitch_exchange"]
    n = row["net"]
    removed, added = event["released"], event["installed"]
    _require(
        opts.get("stitch_exchange_enabled")
        and n == event["signal"]
        and 1 <= len(removed) <= 2
        and len(added) <= 2 * len(removed)
        and not any(v.net == n for v in initial.segs + initial.vias),
        "Invalid stitch exchange scope",
    )
    allowed = set(report["ground_targets"]) - set(opts["locked"]) - protected(board)
    original = {(v.net, v.x, v.y) for v in initial.vias}
    locations = {(r["ground"], *r["at"]) for r in removed + added}
    _require(
        len(locations) == len(removed) + len(added)
        and not locations & original
        and all(g in allowed and is_gnd(g) for g, x, y in locations),
        "Protected or repeated ground site",
    )
    attempts = event["attempts"]
    _require(
        attempts
        and "reason" not in attempts[-1]
        and all("reason" in a for a in attempts[:-1])
        and sorted(attempts[-1]["sites"]) == sorted(r["at"] for r in removed)
        and all(0 < a["checks"] <= 16000 for a in attempts)
        and sum(a["checks"] for a in attempts) <= min(48000, opts["budget"]),
        "Different exchange search",
    )
    idx = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
    witnesses = []
    for record in removed:
        g = record["ground"]
        key = (g, *record["at"])
        _require(
            record["owner"] in owners and record["hits"] > 0 and key not in holes, "Unverified original stitch"
        )
        via = Via(*key, *opts["via_size"]) if opts["via_size"] else Via(*key, *board.source["branch_vias"][0])
        blockers = [s for s in idx.blockers(hole(via), rules(board, n)[1]) if s.net == n]
        _require(blockers, "Delivered signal does not require the released stitch")
        witnesses.append(
            dict(at=record["at"], conflicts=[dict(kind=s.kind, points=s.points) for s in blockers])
        )
    final = []
    for record in added:
        g = record["ground"]
        i = record["move"]
        key = (g, *record["at"])
        _require(record["owner"] in owners and key in holes, "Missing replacement stitch")
        moves = owners[record["owner"]]
        _require(
            0 <= i < len(moves)
            and moves[i][0]["reason"] == "stitch"
            and moves[i][0]["net"] == g
            and moves[i][0]["after"] == record["at"],
            "Different replacement owner",
        )
        final.append(moves[i][1])
    for r in sorted(added, key=lambda r: -r["move"]):
        moves = owners[r["owner"]]
        _require(r["move"] == len(moves) - 1, "Unexpected replacement index")
        moves.pop()
        holes.remove((r["ground"], *r["at"]))
    _require(len({(r["owner"], r["move"]) for r in removed}) == len(removed), "Repeated release index")
    for r in sorted(removed, key=lambda r: r["move"]):
        moves = owners[r["owner"]]
        _require(0 <= r["move"] <= len(moves), "Unexpected release index")
        moves.insert(r["move"], (dict(net=r["ground"], after=r["at"], reason="stitch"), None))
        holes.add((r["ground"], *r["at"]))
    transitions = {(s["net"], tuple(s["at"])): s for s in si["return_paths"]}
    covered = []
    for p in event["uncovered"]:
        key = (p["net"], tuple(p["at"]))
        _require(key in transitions and key not in covered, "Missing return transition")
        covered.append(key)
        d = transitions[key]
        for group in (removed, added):
            _require(
                not d["missing"]
                and any(
                    r["ground"] in d["plane_nets"] and math.dist(r["at"], d["at"]) <= d["limit_mil"] + 1e-6
                    for r in group
                ),
                "Uncovered replacement return",
            )
    return dict(exchange=event, witnesses=witnesses, final_moves=final)
