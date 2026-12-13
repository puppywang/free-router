"""Re-open a withhold_pairs trial and cross-check its routing and frozen DSN."""

import argparse
import json
import math
import re
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from free_router import critical, explicit_graph, ground_review, plane_access
from free_router.branch_pair import branch_quality, branch_reasons
from free_router.branch_route import editor_profile, safe_drills, via_profile
from free_router.bundle_job import tracks
from free_router.control_maze import protected
from free_router.copper import CopperGraph, connectivity_report
from free_router.dsn import read_dsn
from free_router.freeze import checked_reports, landing_review
from free_router.io_easyeda import _dsn_layer, find_inputs, load_workdir
from free_router.model import is_gnd
from free_router.pair_path import _path, channels, endpoint_changes
from free_router.refine import quality, reasons
from free_router.si import run_si
from free_router.spacing import (
    SpacingIndex,
    editor_gaps,
    octagonal_track_gap,
    separation,
    trace,
)
from free_router.via_contacts import audit
from free_router.via_relief import hole


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def read(path):
    return json.loads(Path(path).read_bytes())


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def verify_files(table, root=Path()):
    for key, expected in table.items():
        require(digest(root / key) == expected, "Changed file " + str(key))


def reference_choice(report, groups):
    """Check the retry record separately from the final all-copper spacing scan."""
    options = report["options"]
    decision = report.get("reference_search")
    if not options.get("adaptive_reference"):
        require(decision is None, "Unexpected reference retry")
        return
    gap = options["reference_gap"]
    require(
        options.get("octagonal_reference") and 0 < gap <= 100 and isinstance(decision, dict),
        "Missing adaptive envelope check",
    )
    if decision.get("mode") == "strict" and decision.get("attempts") == 3:
        alternative = decision.get("alternative") or {}
        require(
            options.get("reference_fit_enabled")
            and decision.get("reason")
            and decision.get("conflict") is None
            and not report.get("reference_fit")
            and alternative.get("construction_gap_mil") == math.ceil(gap) - 1 > 0
            and alternative.get("blockers")
            and alternative.get("reason"),
            "Missing rejected construction attempt",
        )
        return decision
    if decision.get("mode") == "compared":
        conflicts = (report.get("reference_fit") or {}).get("conflicts")
        require(
            options.get("reference_fit_enabled")
            and decision.get("attempts") == 3
            and decision.get("construction_gap_mil") == math.ceil(gap) - 1 > 0
            and decision.get("reason")
            and decision.get("blockers")
            and decision.get("comparison")
            and report.get("strict_copper")
            and (
                (conflicts and decision.get("conflict") == conflicts[0])
                or (not report.get("reference_fit") and decision.get("conflict") is None)
            ),
            "Incomplete comparison record",
        )
        return decision
    if decision.get("mode") == "recovered":
        failures = decision.get("failures") or []
        require(
            options.get("reference_fit_enabled")
            and decision.get("attempts") == 3
            and decision.get("construction_gap_mil") == math.ceil(gap) - 1 > 0
            and len(failures) == 2
            and [f["strict"] for f in failures] == [False, True]
            and all(f["reason"] and f["signals"] for f in failures)
            and decision.get("blockers")
            and sorted(set(failures[0]["signals"]) & set(failures[1]["signals"])) == decision["blockers"],
            "Unjustified reference recovery",
        )
        conflicts = (report.get("reference_fit") or {}).get("conflicts")
        require(
            (conflicts and decision.get("conflict") == conflicts[0])
            or (not report.get("reference_fit") and decision.get("conflict") is None),
            "Missing recovered fit",
        )
        return decision
    if decision.get("mode") == "local" or report.get("reference_fit"):
        plan = report.get("reference_fit") or {}
        require(
            options.get("reference_fit_enabled") and plan.get("conflicts")
            and decision == dict(attempts=1, mode="local", conflict=plan["conflicts"][0]),
            "Unexpected reference fit",
        )
        return decision
    if decision == {"attempts": 1, "mode": "verified"}:
        return decision
    require(
        decision.get("attempts") == 2 and decision.get("mode") == "strict",
        "Unexpected reference search count",
    )
    conflict = decision.get("conflict")
    if conflict is None:
        require(bool(decision.get("reason")), "No reason for reference retry")
        return decision
    wire, via = conflict["track"], conflict["via"]
    require(
        wire in groups
        and groups[wire] != groups.get(via)
        and not is_gnd(via)
        and 0 <= conflict["gap_mil"] < gap - 1e-7
        and len(conflict["xy"]) == 2
        and all(math.isfinite(v) for v in conflict["xy"]),
        "Invalid reference conflict",
    )
    return decision


def placement(original, new, moves):
    refs = {m["ref"] for m in moves}
    require(len(refs) == len(moves), "Repeated placement")
    require(original.comps.keys() == new.comps.keys(), "Changed component set")
    require({k for k in new.comps if original.comps[k] != new.comps[k]} == refs, "Unexpected component changes")
    if not refs:
        return
    dsn = read_dsn(Path(new.source["dsn"]).read_text(encoding="utf-8-sig"))
    ox, oy = new.source["dsn_to_board_offset"]
    for m in moves:
        ref = m["ref"]
        a, b = original.comps[ref], new.comps[ref]
        require(
            a.fp == b.fp
            and a.value == b.value
            and a.fixed == b.fixed
            and {p.key for p in a.pads} == {p.key for p in b.pads},
            "Changed component identity",
        )
        delta = (b.x - a.x, b.y - a.y)
        require(
            math.dist(tuple(x + d for x, d in zip(a.bbox, delta * 2, strict=True)), b.bbox) < 1e-6,
            "Changed body",
        )
        require(not a.fixed and a.rot == b.rot and a.side == b.side, "Unexpected placement or rotation")
        for obj, field in ((a, "before"), (b, "move")):
            require(all(getattr(obj, k) == m[field][k] for k in ("x", "y", "rot")), "Move mismatch")
        for p in b.pads:
            old = original.pad(p.key)
            rows = [r for r in dsn["pins"] if r["ref"] == ref and r["pin"] == p.num]
            require(len(rows) == 1 and p.net == old.net == rows[0]["net"], "Changed pin " + p.key)
            require(
                abs(p.x - old.x - b.x + a.x) < 1e-6 and abs(p.y - old.y - b.y + a.y) < 1e-6, "Nonrigid move"
            )
            require(
                abs(rows[0]["x"] + ox - p.x) <= 0.1 and abs(rows[0]["y"] + oy - p.y) <= 0.1,
                "DSN anchor mismatch",
            )


def _verify_backoff(report, edits):
    """Check that shrinking a failed move did not reset the placement budget."""
    comparison = report.get("layout_comparison", {})
    discarded = comparison.get("discarded", [])
    if not discarded:
        return
    opts = report["options"]
    final = comparison["placement"]
    used = len(edits) + len(discarded) + int(comparison["chosen"] == "original")
    require(
        comparison.get("stage") == "final"
        and comparison["chosen"] in ("centred", "original")
        and final["strategy"] == "centre"
        and used <= opts["placement_limit"]
        and len(discarded) <= 2,
        "Exceeded placement retry budget",
    )
    shift = complex(*final["delta_mil"])
    offsets = {
        m["ref"]: complex(m["move"]["x"] - m["before"]["x"], m["move"]["y"] - m["before"]["y"])
        for m in report.get("placements", ())
    }
    parent = [
        offsets.get(ref, 0j) - (shift if comparison["chosen"] == "centred" else 0j)
        for ref in final["refs"]
    ]
    prev = None
    for record in discarded:
        step = record["placement"]
        trials = record["ordering_trials"]
        require(
            0 < len(trials) <= opts["relief_limit"] + 1
            and all(not t["accepted"] for t in trials)
            and trials[-1]["rejected"] == record["rejected"]
            and dict(step, delta_mil=final["delta_mil"]) == final,
            "Invalid failed placement retry",
        )
        current = complex(*step["delta_mil"])
        require(
            abs(current) > 0 and all(abs(p + current) <= opts["move_radius"] + 1e-6 for p in parent),
            "Invalid translation step",
        )
        if prev is not None:
            require(abs(current - prev / 1.5) < 1e-6, "Invalid intermediate displacement")
        prev = current
    ratios = (0.5,) if len(discarded) == 2 else (1 / 3, 0.5, 2 / 3)
    require(
        any(abs(shift - prev * r) < 1e-6 for r in ratios)
        and all(abs(p + shift) <= opts["move_radius"] + 1e-6 for p in parent),
        "Wrong placement backoff",
    )


def verify_layout(before, after, report):
    """Measure displacement and both pad rows directly from reloaded boards."""
    moves = report.get("placements", [])
    trials = report.get("attempts", [])
    edits = [t for t in trials if "placement" in t]
    _verify_backoff(report, edits)
    if not moves:
        require(not any(t["accepted"] for t in edits), "Missing accepted move")
        return []
    opts = report["options"]
    require(0 < len(edits) <= opts["placement_limit"] and edits[-1]["accepted"], "Placement budget mismatch")
    compared = report.get("layout_comparison", {})
    previous = [i for i, t in enumerate(trials[:-1]) if t["accepted"]]
    require(trials[-1] is edits[-1], "Invalid winning trial")
    if compared.get("chosen") == "centred":
        old, new = compared["original"], compared["alternative"]
        if len(trials) >= 2 and (pressure := trials[-2].get("channel_pressure")):
            require(
                abs(pressure["channel"]["skew_mm"] - old["series_mm"]) < 1e-6,
                "Different series channel selected",
            )
        require(
            previous == [len(trials) - 2]
            and compared["placement"] == edits[-1]["placement"]
            and compared["placement"]["source_trial"] == previous[0]
            and compared["signal"] == compared["placement"]["signal"]
            and new["series_mm"] < old["series_mm"] - 1e-6
            and new["point_mm"] <= old["point_mm"] + 1e-6
            and new.get("branch_mm", 0) <= old.get("branch_mm", 0) + 1e-6
            and new["issues"] <= old["issues"]
            and new["vias"] <= old["vias"],
            "Invalid incumbent comparison",
        )
    else:
        require(not previous, "Invalid winning trial")
    locked = set(opts["locked_refs"]) | set(before.source.get("spec", {}).get("fixed", {}))
    forbidden = set(opts["locked"]) | protected(before)
    targets = {d[k] for d in before.diff_pairs if d["name"] in report["targets"] for k in ("p", "n")}
    actual = {}
    for m in moves:
        ref = m["ref"]
        a, b = before.comps[ref], after.comps[ref]
        require(ref not in actual and m["accepted"] and m["move"]["ref"] == ref, "Invalid move entry")
        require(not a.fixed and ref not in locked, "Moved locked component")
        require(all(p.net in targets - forbidden for p in a.pads), "Disturbed locked or retained net")
        actual[ref] = (b.x - a.x, b.y - a.y)
        require(0 < math.hypot(*actual[ref]) <= opts["move_radius"] + 1e-7, "Move outside radius")
    return _verify_steps(
        before, after, trials, actual, targets - forbidden, opts, set(report.get("signal_targets", ())), True
    )


def _verify_steps(before, after, trials, actual, allowed, opts, signals, winning):
    edits = [t for t in trials if "placement" in t]
    meta = edits[-1]["placement"]
    if meta.get("strategy") in {"batch", "centre"}:
        index = meta["source_trial"]
        require(
            opts.get("bridge_recovery_enabled", True)
            and type(index) is int
            and 0 <= index < len(trials) - 1
            and (
                not trials[index]["accepted"]
                or (
                    meta["strategy"] == "centre"
                    and (trials[index].get("recovered_signal") or trials[index].get("channel_pressure"))
                )
            ),
            "Invalid source of bridge recovery",
        )
        order = edits[-1]["ordering_trials"]
        require(
            0 < len(order) <= 1 + opts["relief_limit"]
            and not any(s["accepted"] for s in order[:-1])
            and order[-1]["accepted"] == winning
            and all(edits[-1][k] == v for k, v in order[-1].items()),
            "Invalid bridge routing retries",
        )
        if meta["strategy"] == "batch":
            require("placement" not in trials[index], "Expected fixed starting layout")
            return check_batch(before, after, trials[index], meta, actual, allowed, opts)
        require(winning and meta["signal"] in signals, "Unresolved signal not rerouted")
        if "placement" not in trials[index]:
            return [check_centre(before, after, trials[index], meta, actual, allowed, opts)]
        # Reconstruct the intermediate pad coordinates from the final export.
        # The earlier axial plan and the later common translation must explain
        # every component, including the full vector from its original position.
        require(
            trials[index]["placement"].get("strategy") in {"batch", "align"}
            and set(meta["refs"]) <= actual.keys(),
            "Invalid parent of transverse move",
        )
        dx, dy = meta["delta_mil"]
        comps, previous = dict(after.comps), dict(actual)
        for ref in meta["refs"]:
            c = after.comps[ref]
            comps[ref] = replace(
                c, x=c.x - dx, y=c.y - dy, pads=[replace(p, x=p.x - dx, y=p.y - dy) for p in c.pads]
            )
            x, y = actual[ref]
            initial = (x - dx, y - dy)
            require(math.hypot(*initial) <= opts["move_radius"] + 1e-7, "Intermediate move outside radius")
            if math.hypot(*initial) > 1e-7:
                previous[ref] = initial
            else:
                del previous[ref]
        parent = replace(after, comps=comps)
        rows = _verify_steps(
            before, parent, trials[: index + 1], previous, allowed, opts, signals, trials[index]["accepted"]
        )
        extra = check_centre(
            parent, after, trials[index], meta, dict.fromkeys(meta["refs"], (dx, dy)), allowed, opts
        )
        for row in rows:
            if set(row["refs"]) == set(meta["refs"]):
                row.update(centring=extra, offsets_mil={ref: actual[ref] for ref in row["refs"]})
                return rows
            require(not set(row["refs"]).intersection(meta["refs"]), "Partially overlapping bridges")
        return [*rows, extra]
    if meta.get("strategy") != "align":
        require(
            not meta.get("strategy")
            and set(meta["refs"]) == actual.keys()
            and all(math.dist(v, meta["delta_mil"]) < 1e-6 for v in actual.values()),
            "Wrong rigid translation",
        )
        return []
    stages = [*meta.get("prior", ()), {k: v for k, v in meta.items() if k != "prior"}]
    audits = []
    reserved = set()
    targets_seen = set()
    moved = set()
    source = [t for t in trials if "placement" not in t]
    remaining = list(edits)
    for i, step in enumerate(stages):
        require(step["strategy"] == "align" and step["failed"] not in targets_seen, "Repeated pair recovery")
        refs = set(step["refs"])
        plan = step["offsets_mil"]
        require(
            len(refs) == len(step["refs"]) == 2 and not reserved & refs and plan and plan.keys() <= refs,
            "Unexpected moved components",
        )
        require(
            plan.keys() <= actual.keys() and all(math.dist(actual[r], plan[r]) < 1e-6 for r in plan),
            "Displacement differs from plan",
        )
        require(
            any(
                not t["signal_failures"]
                and t["searches"]
                and t["searches"][-1]["name"] == step["failed"]
                and t["searches"][-1]["proposals"] == 0
                and targets_seen <= {s["name"] for s in t["searches"][:-1] if s["proposals"] > 0}
                for t in source
            ),
            "No blocked pair before alignment",
        )
        # Follow the actual parent attempt. A dead sibling cannot establish
        # that all previous channels routed on this placement.
        index = next(
            (
                j
                for j, t in enumerate(remaining)
                if {k: v for k, v in t["placement"].items() if k != "prior"} == step
                and list(t["placement"].get("prior", ())) == stages[:i]
            ),
            None,
        )
        require(index is not None, "Missing parent placement")
        source = remaining[index]["ordering_trials"]
        require(
            0 < len(source) <= 1 + opts["relief_limit"]
            and source[-1]["accepted"] == (winning and i == len(stages) - 1)
            and not any(s["accepted"] for s in source[:-1])
            and all(remaining[index][k] == v for k, v in source[-1].items()),
            "Inconsistent routing retries",
        )
        remaining = remaining[index + 1 :]
        reserved.update(refs)
        targets_seen.add(step["failed"])
        moved.update(plan)
        audits.append(check_alignment(before, after, step, {r: actual[r] for r in plan}, allowed, opts))
    require(moved == actual.keys() and not remaining, "Incomplete placement history")
    return audits


def check_batch(before, after, source, meta, actual, allowed, opts):
    require(not source["signal_failures"] and source["searches"], "Expected failed pair search")
    failure = source["searches"][-1]
    groups = meta["groups"]
    require(
        len(groups) >= 2 and failure["proposals"] == 0 and failure["name"] == groups[0]["failed"],
        "No initial batch obstruction",
    )
    probes = failure.get("bridge_probes", ())
    require(
        len(probes) <= 16 and sum(p["checks"] for p in probes) <= min(48000, opts["budget"]),
        "Batch search exceeds budget",
    )
    observed = {}
    remaining = min(48000, opts["budget"])
    for p in probes:
        require(
            p["name"] not in observed
            and 0 < p["limit"] == min(6000, remaining)
            and 0 <= p["checks"] <= p["limit"]
            and p["status"] in {"empty", "limit", "path"}
            and (p["status"] == "path" or (p["status"] == "limit") == (p["checks"] == p["limit"])),
            "Invalid bridge probe",
        )
        remaining -= p["checks"]
        observed[p["name"]] = p
    moved, used, pairs = set(), set(), set()
    result = []
    for i, step in enumerate(groups):
        name, refs, plan = step["failed"], set(step["refs"]), step["offsets_mil"]
        require(
            step["strategy"] == "align"
            and len(refs) == len(step["refs"]) == 2
            and not used.intersection(refs)
            and plan
            and plan.keys() <= refs & actual.keys()
            and all(math.dist(actual[r], plan[r]) < 1e-6 for r in plan),
            "Unexpected batch motion",
        )
        if i:
            probe = observed.get(name)
            require(
                probe
                and probe["status"] == "empty"
                and probe["checks"] < probe["limit"]
                and set(probe["refs"]) == refs
                and not any(s["name"] == name and s["proposals"] for s in source["searches"]),
                "Missing exhausted paired search",
            )
        row = check_alignment(before, after, step, {r: actual[r] for r in plan}, allowed, opts)
        require(not pairs.intersection(row["pairs"]), "Shared pair in independent batch")
        pairs.update(row["pairs"])
        used.update(refs)
        moved.update(plan)
        result.append(dict(row, strategy="batch", probe_checks=observed[name]["checks"] if i else None))
    require(moved == actual.keys(), "Missing batch motion")
    return result


def check_centre(before, after, source, meta, actual, allowed, opts):
    refs, failed = meta["refs"], meta["failed"]
    require(
        len(refs) == 2
        and set(refs) == actual.keys()
        and all(math.dist(v, meta["delta_mil"]) < 1e-6 for v in actual.values()),
        "Wrong bridge translation",
    )
    pairs, keys = bridge_rows(before, meta, allowed)
    require(any(s["name"] == failed and s["proposals"] for s in source["searches"]), "Missing signal failure")
    if source.get("recovered_signal"):
        last = source["recovered_signal"]
        event = last["stitch_exchange"]
        require(
            source["accepted"]
            and event["signal"] == meta["signal"]
            and event["released"]
            and event["reason"]
            and opts.get("stitch_exchange_enabled"),
            "Missing recovered signal",
        )
    elif source.get("channel_pressure"):
        trigger = source["channel_pressure"]
        channel, last = trigger["channel"], trigger["search"]
        positive = set(channel["positive_nets"])
        require(
            source["accepted"]
            and channel["accepted"]
            and channel["name"] == meta["channel"]
            and all(len(positive.intersection(nets)) == 1 for nets in pairs.values())
            and 0 < 0.75 * channel["max_skew_mm"] <= channel["skew_mm"] <= channel["max_skew_mm"] + 1e-6
            and abs(abs(channel["lengths_mm"][0] - channel["lengths_mm"][1]) - channel["skew_mm"]) < 1e-6
            and "reason" not in last
            and "round" in last
            and "reserved" in last,
            "Missing channel pressure",
        )
    else:
        require(
            source["signal_failures"]
            and source["rejected"].get("Failed to connect ordinary signal " + meta["signal"]),
            "Missing signal failure",
        )
        last = source["signal_failures"][-1]
    hits = sum(last["routing_obstacles"].get(k, 0) for k in pairs[failed])
    require(last["name"] == meta["signal"] and hits == meta["hits"] and hits > 0, "Wrong signal obstruction")
    row = meta["row"]
    require(row in pairs, "Unknown terminal pair")
    near, far = keys if before.pad(keys[0][0]).net in pairs[row] else reversed(keys)
    nets = before.nets()
    ends = []
    for key in near:
        pads = nets[before.pad(key).net]
        require(len(pads) == 2, "Expected point-to-point endpoint")
        end = next(p for p in pads if p.key != key)
        require(end.comp == meta["endpoint"] and end.comp not in refs, "Wrong endpoint")
        ends.append(end.key)

    def pos(b, k):
        p = b.pad(k)
        return complex(p.x, p.y)

    vectors = [pos(before, k) - pos(before, t) for k, t in zip(near, far, strict=True)]
    require(abs(vectors[0]) > 0 and abs(vectors[1] - vectors[0]) <= 0.2, "Wrong bridge axes")
    axis = vectors[0] / abs(vectors[0])

    def measure(board):
        a, b = ([pos(board, k) / axis for k in group] for group in (near, ends))
        require(
            max(abs((v[0] - v[1]).real) for v in (a, b)) <= 0.2
            and max(v.real for v in a) < min(v.real for v in b)
            and (a[1] - a[0]).imag * (b[1] - b[0]).imag > 0,
            "Bridge not facing endpoint",
        )
        return (sum(b) - sum(a)).imag / 2

    prev, now = measure(before), measure(after)
    shift = complex(*actual[refs[0]]) / axis
    require(
        abs(shift.real) < 1e-6
        and abs(prev) > 0.2
        and abs(abs(prev) - meta["offset_mil"]) < 1e-6
        and abs(now) < abs(prev)
        and prev * now >= -1e-6,
        "Wrong bridge centring",
    )
    return dict(
        strategy="centre",
        pairs=list(pairs),
        refs=refs,
        failed=failed,
        signal=meta["signal"],
        **({"pressure": source["channel_pressure"]["channel"]} if "channel_pressure" in source else {}),
        hits=hits,
        endpoint=meta["endpoint"],
        before_mil=[abs(prev)],
        after_mil=[abs(now)],
        offsets_mil=actual,
        radius_mil=opts["move_radius"],
    )


def bridge_rows(before, meta, allowed):
    refs = meta["refs"]
    parts = [before.comps[r] for r in refs]
    require(
        parts[0].side == parts[1].side
        and all(
            re.fullmatch(r"[CR][A-Za-z0-9_]+", c.ref, re.I)
            and len(c.pads) == 2
            and all(not p.through and p.geometry_exact_on(c.side) for p in c.pads)
            for c in parts
        ),
        "Unexpected bridge package",
    )
    nets = {p.net for c in parts for p in c.pads}
    pairs = {d["name"]: {d["p"], d["n"]} for d in before.diff_pairs if {d["p"], d["n"]} & nets}
    require(
        len(nets) == 4
        and len(pairs) == 2
        and set.union(*pairs.values()) == nets
        and nets <= allowed
        and meta["failed"] in pairs,
        "Unexpected bridge nets",
    )
    row_keys = []
    for pair in pairs.values():
        row = [p.key for c in parts for p in c.pads if p.net in pair]
        require(len(row) == 2 and len({before.pad(k).comp for k in row}) == 2, "Broken series pairing")
        row_keys.append(row)
    return pairs, row_keys


def check_alignment(before, after, meta, actual, allowed, opts):
    refs = meta["refs"]
    pairs, row_keys = bridge_rows(before, meta, allowed)

    def coords(board, key):
        p = board.pad(key)
        return complex(p.x, p.y)

    def offsets(board):
        return [(coords(board, a) - coords(board, b)) / axis for a, b in row_keys]

    pitch = [coords(before, b) - coords(before, a) for a, b in zip(*row_keys, strict=True)]
    require(abs(pitch[0]) > 0 and abs(pitch[1] - pitch[0]) <= 0.2, "Bridge pitch mismatch")
    axis = pitch[0] / abs(pitch[0])
    prev, now = offsets(before), offsets(after)
    require(all(abs((complex(*v) / axis).imag) <= 1e-6 for v in actual.values()), "Off-axis motion")
    require(
        all(abs(v.real) <= 0.2 and abs(v.imag - u.imag) < 1e-6 for u, v in zip(prev, now, strict=True)),
        "Bridge pads out of alignment",
    )
    start = sum(v.real for v in prev) / 2
    direction = complex(*meta["axis"]) / axis
    require(
        abs(start) > 0.2
        and abs(direction.imag) < 1e-6
        and abs(abs(direction) - 1) < 1e-6
        and abs(start - meta["longitudinal_mil"] * direction.real) < 1e-6,
        "Wrong initial stagger",
    )
    return dict(
        pairs=list(pairs),
        refs=refs,
        failed=meta["failed"],
        before_mil=[abs(v.real) for v in prev],
        after_mil=[abs(v.real) for v in now],
        transverse_mil=[abs(v.imag) for v in now],
        offsets_mil=actual,
        radius_mil=opts["move_radius"],
    )


def check_branch(board, d, z, opts):
    """Trace the three terminal combinations without invoking the search acceptance function."""
    q = branch_quality(board, d, z)
    require(q["planar_total_skew_mm"] <= q["planar_limit_mm"] + 1e-8, "Branch planar skew")
    require(
        q["worst_mm"] <= d["max_skew_mm"] + 1e-8 and not q["uncoupled_mid_mm"] and not q["unpaired_vias"],
        "Branch endpoints or coupling",
    )
    spans = {}
    allowed = [tuple(opts["via_size"])] if opts.get("via_size") else board.source.get("branch_vias", ())
    for leg in ("p", "n"):
        net = d[leg]
        holes = [v for v in board.vias if v.net == net]
        require(len(holes) == 2 and len(holes) <= opts["via_limit"], "Unexpected branch via count")
        require(all((v.d, v.drill) in allowed for v in holes), "Unknown branch via size")
        paths = q["paths"][leg]
        surface, plated, tie = [paths[k]["transitions"] for k in ("surface", "plated", "tie")]
        require(
            [t["kind"] for t in surface] == ["via", "via"]
            and [t["kind"] for t in plated] == ["via", "pin"]
            and [t["kind"] for t in tie] == ["via", "pin"],
            "Asymmetric via or plated contact",
        )
        require(
            {tuple(t["xy"]) for t in surface} == {(v.x, v.y) for v in holes}
            and plated[0]["xy"] == surface[0]["xy"]
            and tie[0]["xy"] == surface[1]["xy"]
            and plated[1] == tie[1],
            "Unexpected branch topology",
        )
        for path in paths.values():
            require(
                [s["layers"] for s in path["transitions"]] == [["Top", "Bottom"], ["Bottom", "Top"]]
                and abs(path["barrel_mm"] - 2 * abs(z["Top"] - z["Bottom"])) < 1e-7,
                "Incorrect branch layer span",
            )
    for key in ("surface", "plated", "tie"):
        steps = [q["paths"][leg][key]["transitions"] for leg in ("p", "n")]
        spans[key] = [math.dist(a["xy"], b["xy"]) for a, b in zip(*steps) if a["kind"] == "via"]
        require(max(spans[key]) <= max(60.0, 4 * board.rules.pitch_of(d["p"])), "Branch via separation")
    return dict(q, via_separations_mil=spans)


def check_pin_widths(board, name, lines, vias, spec):
    """Every neck must start at the declared pin and stop at the first via."""
    pending = {i for i, s in enumerate(lines) if s.w < spec["width"] - 1e-7}
    holes = {(v.x, v.y) for v in vias}
    result = {}
    for key, width in spec.get("pin_escape_widths", {}).items():
        if width >= spec["width"]:
            continue
        p = board.pad(key)
        require(p.net == name and not p.through, "Wrong neck origin")
        xy = p.x, p.y
        chain = []
        while xy not in holes:
            candidates = []
            for i in pending:
                s = lines[i]
                if not p.on(s.layer) or abs(s.w - width) > 1e-7:
                    continue
                a, b = (s.x1, s.y1), (s.x2, s.y2)
                for start, end in ((a, b), (b, a)):
                    if math.dist(start, xy) <= (0.101 if not chain else 1e-7):
                        candidates.append((i, end))
            require(len(candidates) == 1, "Missing or branched pin escape at " + key)
            i, xy = candidates[0]
            pending.remove(i)
            chain.append(i)
        require(chain, "Pin starts on via")
        result[key] = dict(width_mil=width, length_mm=sum(lines[i].length for i in chain) * 0.0254, via=xy)
    require(not pending, "Undeclared supply neck on " + name)
    return result


def check_connector_widths(board, name, lines, spec):
    """A thin trace must be a direct bridge to the nearest barrel, or a single short exit to the bus."""
    pending = {i for i, s in enumerate(lines) if s.w < spec["width"] - 1e-7}
    widths = spec.get("connector_escape_widths", {})
    pins = {p.key: p for p in board.nets()[name] if board.comps[p.comp].is_connector}
    require(set(widths) == set(pins) and len(pins) == 4, "Missing connector rules")
    barrels = [p for p in pins.values() if p.through]
    require(len(barrels) == 2, "Input barrel count")
    bridges = set()
    results = {}
    for key, p in pins.items():
        xy = (p.x, p.y)
        width = widths[key]
        branch = []
        for _ in range(1 if p.through else 2):
            options = []
            for i in pending:
                s = lines[i]
                if (
                    abs(s.w - width) > 1e-7
                    or not p.on(s.layer)
                    or (branch and lines[branch[0]].layer != s.layer)
                ):
                    continue
                a, b = (s.x1, s.y1), (s.x2, s.y2)
                for start, end in ((a, b), (b, a)):
                    if math.dist(start, xy) <= (1e-7 if branch else 0.101):
                        options.append((i, end))
            require(len(options) == 1, "Ambiguous or missing input escape at " + key)
            i, xy = options[0]
            pending.remove(i)
            branch.append(i)
            if p.through:
                require(
                    lines[i].layer not in ("Top", "Bottom")
                    and lines[i].length <= math.ceil(max(p.w, p.h)) + 1e-7
                    and any(
                        s.layer == lines[i].layer
                        and s.w >= spec["width"]
                        and xy in ((s.x1, s.y1), (s.x2, s.y2))
                        for s in lines
                    ),
                    "Input neck exceeds launch or does not expand",
                )
                break
            q = min(barrels, key=lambda t: math.dist((p.x, p.y), (t.x, t.y)))
            if math.dist(xy, (q.x, q.y)) <= 0.101:
                bridges.add(q.key)
                break
        else:
            raise ValueError("Input bridge misses barrel")
        length = sum(lines[i].length for i in branch)
        if not p.through:
            require(length <= math.dist((p.x, p.y), (q.x, q.y)) * 1.09 + 0.21, "Detour on connector bridge")
        results[key] = dict(length_mm=length * 0.0254, width_mil=width, layer=lines[i].layer)
    require(not pending and len(bridges) == 2, "Undeclared neck or unpaired input terminals")
    return results


def check_parallel(lines, vias, description, limit):
    """Every parallel via land must sit on both unsplit end disks."""
    sites = {tuple(pt) for pt in description["holes"]}
    center = tuple(description["center"])
    r = description["pitch_mil"] / 2
    expected = {(center[0] + i * r, center[1] + j * r) for i in (-1, 1) for j in (-1, 1)}
    require(sites == expected and len(sites) == 4 and limit >= 4 and r > 0, "Wrong source hole group")
    holes = [v for v in vias if (v.x, v.y) in sites]
    require(len(holes) == 4 and {(h.x, h.y) for h in holes} == sites, "Missing parallel via")
    at_center = [s for s in lines if center in ((s.x1, s.y1), (s.x2, s.y2))]
    ends = [s for s in at_center if s.w >= math.sqrt(2) * r * 2 + max(v.d for v in holes) - 1e-7]
    require(
        len(ends) == 2
        and len({s.layer for s in ends}) == 2
        and set(description["layers"]) == {s.layer for s in ends},
        "Wrong parallel layers",
    )
    margin = min(s.w / 2 - math.dist(center, (v.x, v.y)) - v.d / 2 for s in ends for v in holes)
    require(margin >= -1e-7, "Parallel via land outside end disk")
    return dict(holes=len(holes), min_land_margin_mil=margin, width_mil=min(s.w for s in ends))


def check_nets(before, after, report, z):
    """Recompute width, layer and endpoint constraints on non-paired routed networks."""
    nets = set(report["signal_targets"])
    rules = before.source.get("spec", {}).get("net_rules", {})
    plane_layers = {layer for layers in before.planes.values() for layer in layers}
    planar = report.get("planar_targets", {})
    feeds = report.get("feed_targets", {})
    rails = report.get("rail_targets", {})
    distribution = report.get("distribution_targets", {})
    classes = set(planar) | set(feeds) | set(rails) | set(distribution)
    require(
        len(classes) == len(planar) + len(feeds) + len(rails) + len(distribution) and classes <= nets,
        "Inconsistent signal classes",
    )
    require(Counter(s["net"] for s in report["signals"]) == Counter(sorted(nets)), "Incomplete signal results")
    result = {}
    for n in sorted(nets):
        lines = [s for s in after.segs if s.net == n]
        vias = [v for v in after.vias if v.net == n]
        spec = {**rules.get("default", {}), **rules.get(n, {})}
        layers = {_dsn_layer(k) for k in spec.get("layers", after.layers)} - plane_layers
        width = spec.get("width", before.rules.width_of(n))
        require(
            lines
            and all(
                s.layer in layers and (n in rails or n in distribution or s.w >= width - 1e-7) for s in lines
            ),
            "Signal rule on " + n,
        )
        if n not in classes:
            continue
        item = dict(
            width_mil=min(s.w for s in lines),
            vias=len(vias),
            length_mm=sum(s.length for s in lines) * 0.0254,
            layers=sorted({s.layer for s in lines}),
        )
        if n in rails:
            top = rails[n]
            item["pin_escapes"] = check_pin_widths(after, n, lines, vias, spec)
            log = next(r for r in reversed(report["signal_searches"]) if r["name"] == n and r.get("rail"))
            item["source_width_mil"] = log.get("source_width_mil")
            if log.get("parallel"):
                item["parallel"] = check_parallel(
                    lines, vias, log["parallel"], report["options"].get("supply_array", 1)
                )
            item["kind"] = "supply_tree"
            item["widths_mil"] = sorted({s.w for s in lines})
            item["bypasses"] = {}
            owners = before.source["spec"]["analysis"]["decap_owner"]
            for key, owner in top["bypasses"].items():
                a, b = after.pad(key), after.pad(owner)
                require(a.net == b.net == n and owners[a.comp] == owner, "Changed bypass assignment")
                path = _path(after, [b, a], z, branched=True)
                require(len(path["transitions"]) == 1, "Bypass needs one local via")
                item["bypasses"][key] = path
            require(
                set(top["bypasses"]) == {p.key for p in after.nets()[n] if p.comp in owners}, "Missing bypass"
            )
            item["bank"] = {
                k: _path(after, [after.pad(top["source"]), after.pad(k)], z, branched=True) for k in top["bank"]
            }
            require(not any(p["transitions"] for p in item["bank"].values()), "Reservoir layer change")
            ends = None
        elif n in distribution:
            item["kind"] = "input_distribution"
            links = next(
                s for s in reversed(report["signal_searches"]) if s["name"] == n and s.get("distribution")
            ).get("links", [])
            item["links"] = links
            item["widths_mil"] = sorted({s.w for s in lines})
            item["pin_escapes"] = check_connector_widths(after, n, lines, spec)
            for link in links:
                path = _path(after, [after.pad(k) for k in link["pins"]], z, branched=True)
                require(
                    path["mm"] <= link["after_mm"] + 1e-6
                    and link["before_mm"] - link["after_mm"] > link["added_mm"] > 0,
                    "Invalid additional supply link",
                )
            require(
                11 * sum(v["added_mm"] for v in links) <= item["length_mm"] + 1e-6,
                "Supply link length allowance",
            )
            owners = before.source["spec"]["analysis"]["decap_owner"]
            bypasses = {p.key: owners[p.comp] for p in after.nets()[n] if p.comp in owners}
            require(distribution[n]["bypasses"] == bypasses, "Changed input bypass assignment")
            item["bypasses"] = {
                k: _path(after, [after.pad(owner), after.pad(k)], z, branched=True)
                for k, owner in bypasses.items()
            }
            ends = None
        elif n in planar:
            item["kind"] = planar[n]["kind"]
            require(not vias and item["layers"] == [planar[n]["layer"]], "Layer change on " + n)
            ends = planar[n]["trunk"]
        else:
            item["kind"] = "power_feed"
            require(len(vias) <= report["options"]["via_limit"], "Feed via count")
            ends = [feeds[n][k] for k in ("driver", "load")]
        if ends:
            pads = [after.pad(k) for k in ends]
            require(len(set(ends)) == 2 and all(p.net == n for p in pads), "Misidentified trunk")
            item["trunk"] = _path(after, pads, z, branched=True)
        if n in feeds:
            row = next(r for r in report["signals"] if r["net"] == n)
            caps = feeds[n]["caps"]
            require(
                len(caps) == 2
                and len(set(ends + caps)) == 4
                and set(ends + caps) == {p.key for p in after.nets()[n]},
                "Missing supply terminal",
            )
            item["cap_to_load_mm"] = {
                k: _path(after, [after.pad(k), pads[1]], z, branched=True)["mm"] for k in caps
            }
            require(abs(row["trunk_mm"] - item["trunk"]["mm"]) < 1e-6, "Feed length mismatch")
            if "cap_to_load_mm" in row:
                require(
                    set(row["cap_to_load_mm"]) == set(caps)
                    and all(abs(row["cap_to_load_mm"][k] - item["cap_to_load_mm"][k]) < 1e-6 for k in caps),
                    "Bypass length mismatch",
                )
        result[n] = item
    return result


def check_signal_paths(signals, actual):
    """Cover each unordered terminal pair once, using independent readback lengths."""
    listed = [(s["net"], frozenset(p["terminals"]), p["mm"]) for s in signals for p in s["paths"]]
    paths = {(net, pins): length for net, pins, length in listed}
    require(len(paths) == len(listed) == len(actual), "Duplicate or missing signal path")
    for row in actual:
        key = row["net"], frozenset(row["terminals"])
        require(key in paths and abs(paths[key] - row["after_mm"]) < 1e-6, "Signal path mismatch on " + key[0])


def check_slide(plan):
    """Recover the translation from the moved vertices, without using the span search."""
    delta = plan["shift_mil"]
    require(
        delta > 0 and abs(2 * delta * (math.sqrt(2) - 1) * 0.0254 - plan["saved_per_leg_mm"]) < 1e-6,
        "Slide length disagrees with the diagonal turns",
    )
    vertices = {}
    for edit in plan["edits"]:
        a, b = edit["before"], edit["after"]
        for offset in (2, 4):
            key = (*a[:2], *a[offset : offset + 2])
            diff = tuple(round((b[k] - a[k]) / delta) for k in (offset, offset + 1))
            require(
                all(
                    abs(d) <= 1 and abs(b[k] - a[k] - d * delta) < 1e-6
                    for k, d in zip((offset, offset + 1), diff, strict=True)
                ),
                "Unexpected turn displacement",
            )
            vertices.setdefault(key, []).append(diff)
    by_leg = {}
    for (n, layer, *_), diffs in vertices.items():
        expected = 1 if diffs[0] == (0, 0) else 2
        require(len(diffs) == expected and len(set(diffs)) == 1, "Split or unanchored turn")
        by_leg.setdefault((n, layer), Counter())[diffs[0]] += 1
    movements = list(by_leg.values())
    require(
        len(movements) == 2
        and len({layer for _, layer in by_leg}) == 1
        and movements[0] == movements[1]
        and movements[0][(0, 0)] == 2
        and sum(movements[0].values()) in (4, 6, 8),
        "Unequal paired displacement",
    )


def restore_pair_edits(board, plan, raw):
    """Recover the exact previous copper, preserving JSON numeric representations."""
    require(raw == tracks(board), "Unexpected paired copper")
    old_vias = list(board.vias)
    old_segs = list(board.segs)
    seen = {}
    for kind in ("vias", "lines"):
        ids = set()
        for e in plan[kind]:
            i, a, b = e["index"], e["before"], e["after"]
            require(
                0 <= i < len(raw[kind]) and i not in ids and raw[kind][i] == b and a != b,
                "Undeclared paired copper change",
            )
            ids.add(i)
            raw[kind][i] = list(a)
            if kind == "vias":
                require(a[0] == b[0] and a[3:] == b[3:], "Changed paired drill")
                old_vias[i] = replace(old_vias[i], x=a[1], y=a[2])
            else:
                require(a[:2] == b[:2] and a[6:] == b[6:], "Changed paired width or layer")
                old_segs[i] = replace(old_segs[i], x1=a[2], y1=a[3], x2=a[4], y2=a[5])
        seen[kind] = ids
    prev = replace(board, segs=old_segs, vias=old_vias)
    previous = sha256(json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")).hexdigest()
    require(tracks(prev) == raw and previous == plan["before_sha256"], "Wrong paired copper baseline")
    return prev, seen


def reference_maps(prev, si):
    first = run_si(prev)

    def refs(data):
        return {(r["net"], tuple(r["at"])): r for r in data["return_paths"]}

    initial, final = refs(first), refs(si)
    require(
        len(initial) == len(final) == len(first["return_paths"]) == len(si["return_paths"]),
        "Changed number of transitions",
    )
    return first, initial, final


def check_distances(prev, board, initial, final, moves, expected):
    def nearest(b, ground, point):
        sites = [(p.x, p.y) for p in b.nets().get(ground, ()) if p.through] + [
            (h.x, h.y) for h in b.vias if h.net == ground
        ]
        return min((math.dist(point, xy), xy) for xy in sites)

    readings = []
    for key, u in initial.items():
        k = moves.get(key, key)
        v = final.pop(k, None)
        require(
            v
            and not v["missing"]
            and all(v[f] == u[f] for f in ("plane_nets", "need", "refs", "layers"))
            and (
                u["nearest_mil"] is None
                or (v["nearest_mil"] is not None and v["nearest_mil"] <= u["nearest_mil"])
            ),
            "Slide reference mismatch",
        )
        if u["need"] != "via" or len(u["plane_nets"]) != 1 or not is_gnd(u["plane_nets"][0]):
            continue
        ground = u["plane_nets"][0]
        a, source = nearest(prev, ground, key[1])
        b, target = nearest(board, ground, k[1])
        require(
            b <= a + 1e-7 and (k not in expected or math.dist(expected[k], (a, b)) < 1e-6),
            "Wrong paired return distance",
        )
        readings.append(
            dict(
                net=k[0],
                before_at=key[1],
                at=k[1],
                reference=ground,
                before=source,
                after=target,
                old_mil=a,
                new_mil=b,
            )
        )
    require(not final, "Extra signal transition")
    return readings


def check_corner(board, report, si, missing, z, series, raw=None):
    """Check the actual vertex translations and physical paths independently of the search."""
    plan = report.get("return_corner")
    if not plan:
        return board, report, si, raw, None
    opts = report["options"]
    require(
        not missing.segs
        and not missing.vias
        and all(opts[k] for k in ("balance_returns", "return_corridors", "slide_pair_vias", "return_corners")),
        "Unexpected corner mode",
    )
    if raw is None:
        raw = read(board.source["tracks"])
    prev, seen = restore_pair_edits(board, plan, raw)
    rows = {r["name"]: dict(r, moves=list(r["moves"])) for r in report["pairs"]}
    pairs = {d["name"]: d for d in board.diff_pairs}
    name, owner = plan["pair"], plan["source_pair"]
    require({name, owner} <= set(report["targets"]) & rows.keys() & pairs.keys(), "Unexpected corner pair")
    d = pairs[name]
    nets = {d["p"], d["n"]}
    k = plan["ground_index"]
    ids = plan["via_indices"]
    require(
        0 <= k < len(board.vias)
        and len(ids) == len(set(ids)) == 2
        and set(ids) <= seen["vias"] <= set(ids) | {k},
        "Wrong corner via edits",
    )
    ground = board.vias[k].net
    require(
        ground in report["ground_targets"]
        and is_gnd(ground)
        and not (nets | {ground, pairs[owner]["p"], pairs[owner]["n"]})
        & (set(opts["locked"]) | protected(missing)),
        "Protected corner",
    )
    old_ground, new_ground = ([b.vias[k].x, b.vias[k].y] for b in (prev, board))
    j = plan["move_index"]
    require(0 <= j < len(rows[owner]["moves"]), "Missing corner ground owner")
    move = rows[owner]["moves"][j]
    require(
        move["reason"] == "stitch" and move["net"] == ground and move["after"] == new_ground,
        "Unowned corner stitch",
    )
    rows[owner]["moves"][j] = dict(move, after=old_ground)
    for b in (prev, board):
        index = SpacingIndex(b)
        site = hole(b.vias[k])
        same = [
            s for s in index.blockers(replace(site, net=""), b.rules.clearance_of(ground)) if s.net == ground
        ]
        require(
            len(same) == 1 and same[0].kind == "Via" and index.blocker(site) is None, "Attached corner return"
        )
    x, y = plan["axes"]
    require(
        len(x) == len(y) == 2
        and all(sum(map(abs, v)) == 1 and all(i in (-1, 0, 1) for i in v) for v in (x, y))
        and x[0] * y[0] + x[1] * y[1] == 0,
        "Invalid corner frame",
    )
    params = plan["parameters_mil"]
    u, h, w, m = [params[key] for key in ("pull", "advance", "contraction", "extension")]
    require(0 < math.hypot(u, h) <= 24 + 1e-7 and w >= 0 and m >= 0, "Invalid corner dimensions")

    def delta(p, q):
        dx, dy = q[0] - p[0], q[1] - p[1]
        return tuple(round(dx * v[0] + dy * v[1], 5) for v in (x, y))

    shift = tuple(round(v, 5) for v in (-u, h))
    allowed = {
        tuple(round(v, 5) for v in pt)
        for pt in ((0, 0), (-u, h), (-u, u - w), (-w, 0), (-w, -w), (-m, h), (0, h + m))
    }
    vertices = {}
    savings = {n: Counter() for n in nets}
    for i in seen["lines"]:
        a, b = prev.segs[i], board.segs[i]
        require(a.net in nets and b.length >= min(a.length, a.w) - 1e-6, "Unexpected corner line")
        ax, ay = a.x2 - a.x1, a.y2 - a.y1
        bx, by = b.x2 - b.x1, b.y2 - b.y1
        require(
            ax * bx + ay * by > 0 and abs(ax * by - ay * bx) <= 1e-6 * (a.length + b.length),
            "Changed corner direction",
        )
        savings[a.net][a.layer] += a.length - b.length
        for p, q in (((a.x1, a.y1), (b.x1, b.y1)), ((a.x2, a.y2), (b.x2, b.y2))):
            key = (a.net, a.layer, p)
            off = delta(p, q)
            require(off in allowed and vertices.setdefault(key, off) == off, "Wrong corner vertex displacement")
    a, b = [savings[d[l]] for l in ("p", "n")]
    saved = plan["saved_per_leg_mm"]
    analytic = (2 * (math.sqrt(2) - 1) * w + (2 - math.sqrt(2)) * m - math.sqrt(2) * u) * 0.0254
    require(
        a.keys() == b.keys()
        and len(a) == 2
        and all(abs(a[p] - b[p]) < 1e-5 for p in a)
        and saved > 1e-6
        and abs(analytic - saved) < 1e-6
        and abs(sum(a.values()) * 0.0254 - saved) < 1e-6,
        "Wrong per-layer corner compensation",
    )
    old, new = [quality(b, d, z) for b in (prev, board)]
    require(
        not (set(reasons(old, new, 0)) - {"no_gain"})
        and new["path"]["skew_mm"] <= old["path"]["skew_mm"] + 1e-7,
        "Corner quality regression",
    )
    first, initial, final = reference_maps(prev, si)
    moves = {}
    expected = {}
    order = []
    require(
        len(plan["old_mil"]) == len(plan["new_mil"]) == 2
        and max(plan["old_mil"]) - max(plan["new_mil"]) >= 0.1 - 1e-7,
        "Insufficient return improvement",
    )
    for j, (l, i) in enumerate(zip(("p", "n"), ids, strict=True)):
        va, vb = prev.vias[i], board.vias[i]
        p, q = (va.x, va.y), (vb.x, vb.y)
        require(va.net == d[l] and delta(p, q) == shift, "Mismatched corner via displacement")
        start, end = (va.net, p), (vb.net, q)
        moves[start] = end
        expected[end] = plan["old_mil"][j], plan["new_mil"][j]
        a, b = old["path"][l], new["path"][l]
        require(
            abs(a["mm"] - b["mm"] - saved) < 1e-6 and len(a["transitions"]) == len(b["transitions"]),
            "Wrong corner endpoint shortening",
        )
        for n, (s, t) in enumerate(zip(a["transitions"], b["transitions"], strict=True)):
            if s["kind"] == "via" and tuple(s["xy"]) == p:
                order.append(n)
                require(dict(s, xy=t["xy"]) == t and tuple(t["xy"]) == q, "Changed corner layer order")
            else:
                require(s == t, "Changed unrelated transition")
    require(len(order) == 2 and order[0] == order[1], "Mismatched corner via order")
    readings = check_distances(prev, board, initial, final, moves, expected)
    old_refs = [t for t in readings if list(t["before"]) == old_ground and t["reference"] == ground]
    require(
        len(old_refs) == 2
        and {(r["net"], tuple(r["at"])) for r in old_refs} == set(expected)
        and all(list(t["after"]) == new_ground for t in old_refs),
        "Incorrect corner reference ownership",
    )
    lengths = {r["name"]: r for r in channels(prev, series, z)}
    require(
        all(c["skew_mm"] <= lengths[c["name"]]["skew_mm"] + 1e-7 for c in channels(board, series, z)),
        "Corner increased channel skew",
    )
    return prev, dict(report, pairs=list(rows.values())), first, raw, dict(plan, readings=readings)


def check_pair_slides(board, report, si, missing, z, series, raw=None):
    """Reverse only collinear two-layer translations with matched physical endpoints."""
    plan = report.get("pair_via_slides")
    if not plan:
        return board, report, si, raw, None
    opts = report["options"]
    require(
        not missing.segs
        and not missing.vias
        and opts["balance_returns"]
        and opts["return_corridors"]
        and opts["slide_pair_vias"],
        "Unexpected paired via mode",
    )
    if raw is None:
        raw = read(board.source["tracks"])
    pairs = {d["name"]: d for d in board.diff_pairs}
    fixed = set(opts["locked"]) | protected(missing)
    prev, seen = restore_pair_edits(board, plan, raw)
    old_vias, old_segs = prev.vias, prev.segs
    first, initial, final = reference_maps(prev, si)
    moves = {}
    expected = {}
    checked = {}
    for g in plan["groups"]:
        name, ground = g["pair"], g["ground"]
        require(
            name in report["targets"] and ground in report["ground_targets"] and is_gnd(ground),
            "Unexpected paired slide participant",
        )
        d = pairs[name]
        require(not {d["p"], d["n"], ground} & fixed, "Locked paired slide")
        if name not in checked:
            if len(board.nets()[d["p"]]) == 3:
                a, b = [check_branch(c, d, z, opts) for c in (prev, board)]
                require(not branch_reasons(a, b, 0), "Branch regression after slide")
                paths = [
                    (a["paths"][l][k], b["paths"][l][k])
                    for l in ("p", "n")
                    for k in ("surface", "plated", "tie")
                ]
            else:
                a, b = [quality(c, d, z) for c in (prev, board)]
                require(not (set(reasons(a, b, 0)) - {"no_gain"}), "Pair regression after slide")
                paths = [(a["path"][l], b["path"][l]) for l in ("p", "n")]

            def signature(row):
                return [(t["kind"], t["layers"], t["mm"]) for t in row["transitions"]]

            require(
                all(abs(u["mm"] - v["mm"]) < 1e-7 and signature(u) == signature(v) for u, v in paths),
                "Slide changed path length or transition order",
            )
            checked[name] = a
        original = checked[name]
        require(
            len(g["via_indices"]) == 2
            and len(g["line_indices"]) == 4
            and 0 < math.hypot(*g["delta_mil"]) <= 24 + 1e-7,
            "Invalid paired displacement",
        )
        require(
            len(g["old_mil"]) == len(g["new_mil"]) == 2 and max(g["old_mil"]) - max(g["new_mil"]) >= 0.1 - 1e-7,
            "Unimproved paired displacement",
        )
        order = []
        for leg_index, (leg, i) in enumerate(zip(("p", "n"), g["via_indices"], strict=True)):
            require(i in seen["vias"], "Unrecorded or repeated signal via")
            seen["vias"].remove(i)
            old, new = old_vias[i], board.vias[i]
            start, end = (old.x, old.y), (new.x, new.y)
            require(
                old.net == d[leg] and math.dist((new.x - old.x, new.y - old.y), g["delta_mil"]) < 1e-6,
                "Unequal signal via displacement",
            )
            path = original["path"][leg] if "path" in original else original["paths"][leg]["surface"]
            steps = [tuple(t["xy"]) for t in path["transitions"] if t["kind"] == "via"]
            require(steps.count(start) == 1, "Unexpected paired landing")
            order.append(steps.index(start))
            first_key, last_key = (old.net, start), (new.net, end)
            require(
                first_key in initial
                and last_key in final
                and initial[first_key]["need"] == "via"
                and initial[first_key]["plane_nets"] == [ground],
                "Unknown slide reference",
            )
            moves[first_key] = last_key
            expected[last_key] = (g["old_mil"][leg_index], g["new_mil"][leg_index])

            def arms(lines, point):
                return {
                    j for j, s in enumerate(lines) if s.net == old.net and point in ((s.x1, s.y1), (s.x2, s.y2))
                }

            ids = arms(old_segs, start)
            require(
                len(ids) == 2
                and ids == arms(board.segs, end)
                and ids <= seen["lines"]
                and ids <= set(g["line_indices"])
                and len({old_segs[j].layer for j in ids}) == 2,
                "Unexpected signal via arms",
            )
            seen["lines"] -= ids

            def ends(s):
                return {(s.x1, s.y1), (s.x2, s.y2)}

            changes = []
            for j in ids:
                u, v = old_segs[j], board.segs[j]
                require(
                    ends(u) - {start} == ends(v) - {end}
                    and v.length >= v.w - 1e-7
                    and abs(abs(v.length - u.length) - math.dist(start, end)) < 1e-6,
                    "Non-collinear signal arm",
                )
                changes.append(v.length - u.length)
            require(abs(sum(changes)) < 1e-7, "Slide changed straight arm length")
        require(order[0] == order[1], "Mismatched differential transitions")
    require(checked and not seen["vias"] and not seen["lines"], "Unaccounted paired via edits")
    old_channels = {c["name"]: c for c in channels(prev, series, z)}
    require(
        all(abs(c["skew_mm"] - old_channels[c["name"]]["skew_mm"]) < 1e-7 for c in channels(board, series, z)),
        "Series skew changed in slide",
    )
    readings = check_distances(prev, board, initial, final, moves, expected)
    return prev, report, first, raw, dict(plan, readings=readings)


def check_corridor(board, report, si, missing, z, series, raw=None):
    """Undo the paired local reroute and its stitch, then remeasure both copper states."""
    plan = report.get("return_corridor")
    if not plan:
        return board, report, si, raw, None
    options = report["options"]
    require(
        options["balance_returns"] and options["return_corridors"] and not missing.segs and not missing.vias,
        "Unexpected return corridor mode",
    )
    target, blocker = plan["target"], plan["blocker"]
    dp = {d["name"]: d for d in board.diff_pairs}
    rows = {r["name"]: dict(r, moves=list(r["moves"])) for r in report["pairs"]}
    owner = plan["source_pair"]
    require(
        target != blocker and {target, blocker, owner} <= set(report["targets"]) & rows.keys(),
        "Unexpected corridor participants",
    )

    def nets(name):
        return {dp[name]["p"], dp[name]["n"]}

    affected = nets(blocker)
    via_id = plan["via_index"]
    if raw is None:
        raw = read(board.source["tracks"])
    require(
        raw == tracks(board) and 0 <= via_id < len(board.vias) and raw["vias"][via_id] == plan["after"],
        "Unexpected final corridor copper",
    )
    ground = board.vias[via_id].net
    forbidden = set(options["locked"]) | protected(missing)
    require(
        ground in report["ground_targets"]
        and is_gnd(ground)
        and not (affected | nets(target) | nets(owner) | {ground}) & forbidden,
        "Protected return corridor",
    )
    earlier, final = plan["before"], plan["after"]
    require(
        earlier[0] == ground and earlier[3:] == final[3:] and earlier[1:3] != final[1:3], "Changed return drill"
    )
    j = plan["move_index"]
    require(0 <= j < len(rows[owner]["moves"]), "Missing stitch owner")
    move = rows[owner]["moves"][j]
    require(
        move["reason"] == "stitch" and move["net"] == ground and move["after"] == final[1:3], "Unowned return"
    )
    rows[owner]["moves"][j] = dict(move, after=earlier[1:3])
    vias = list(board.vias)
    vias[via_id] = replace(vias[via_id], x=earlier[1], y=earlier[2])
    # Earlier stages will edit their own snapshot in place.
    raw["vias"][via_id] = list(earlier)
    lines = list(board.segs)
    touched = set()
    legs = Counter()
    for edit in plan["edits"]:
        i, a, b = edit["index"], edit["before"], edit["after"]
        require(
            0 <= i < len(lines)
            and i not in touched
            and raw["lines"][i] == b
            and a != b
            and a[:2] == b[:2]
            and a[6:] == b[6:]
            and a[0] in affected,
            "Unaccounted trace edit",
        )
        touched.add(i)
        legs[a[0]] += 1
        lines[i] = replace(lines[i], x1=a[2], y1=a[3], x2=a[4], y2=a[5])
        raw["lines"][i] = list(a)
    require(set(legs) == affected and len(set(legs.values())) == 1, "Unmatched trace edit")
    check_slide(plan)
    previous = replace(board, segs=lines, vias=vias)
    digest_old = sha256(
        json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")
    ).hexdigest()
    require(digest_old == plan["before_sha256"] and tracks(previous) == raw, "Different corridor baseline")
    for b in (previous, board):
        idx = SpacingIndex(b)
        site = hole(b.vias[via_id])
        same = [o for o in idx.blockers(replace(site, net=""), b.rules.clearance_of(ground)) if o.net == ground]
        require(len(same) == 1 and same[0].kind == "Via" and idx.blocker(site) is None, "Attached return")
    prior = replace(previous, vias=[v for i, v in enumerate(previous.vias) if i != via_id])
    idx = SpacingIndex(prior, octagonal_vias=True, via_track_margin=0.25)
    obstacles = list(
        idx.blockers(
            hole(board.vias[via_id]), max(board.rules.clearance_of(ground), idx.gaps.get(("Via", "Via"), 0))
        )
    )
    require(
        obstacles and all(o.kind == "Track" and o.net in affected for o in obstacles),
        "No matching corridor obstruction",
    )
    d = dp[blocker]
    if len(board.nets()[d["p"]]) == 3:
        old, new = [check_branch(b, d, z, options) for b in (previous, board)]
        require(
            not branch_reasons(old, new, 0)
            and new["planar_total_skew_mm"] <= old["planar_total_skew_mm"] + 1e-7
            and all(new["skew_mm"][k] <= v + 1e-7 for k, v in old["skew_mm"].items()),
            "Branch quality regression",
        )
        for leg in ("p", "n"):
            require(old["paths"][leg]["tie"] == new["paths"][leg]["tie"], "Changed contact tie")
        paths = [
            (old["paths"][leg][k], new["paths"][leg][k]) for leg in ("p", "n") for k in ("surface", "plated")
        ]
    else:
        old, new = [quality(b, d, z) for b in (previous, board)]
        require(
            not (set(reasons(old, new, 0)) - {"no_gain"})
            and new["path"]["skew_mm"] <= old["path"]["skew_mm"] + 1e-7,
            "Pair quality regression",
        )
        paths = [(old["path"][leg], new["path"][leg]) for leg in ("p", "n")]
    require(
        plan["saved_per_leg_mm"] > 1e-6
        and all(
            a["transitions"] == b["transitions"] and abs(a["mm"] - b["mm"] - plan["saved_per_leg_mm"]) < 1e-6
            for a, b in paths
        ),
        "Incorrect paired shortening",
    )
    previous_channels = {r["name"]: r for r in channels(previous, series, z)}
    require(
        all(r["skew_mm"] <= previous_channels[r["name"]]["skew_mm"] + 1e-7 for r in channels(board, series, z)),
        "Increased series skew",
    )
    before = run_si(previous)

    def points(data):
        return {(r["net"], tuple(r["at"])): r for r in data["return_paths"]}

    first, last = points(before), points(si)
    require(first.keys() == last.keys() and len(first) == len(si["return_paths"]), "Changed transition set")

    def nearest(b, pt):
        sites = [(v.x, v.y) for v in b.vias if v.net == ground] + [
            (p.x, p.y) for p in b.nets()[ground] if p.through
        ]
        return min((math.dist(xy, pt), xy) for xy in sites)

    readings = []
    for key, r in last.items():
        n, pt = key
        require(
            r["refs"] == first[key]["refs"]
            and r["plane_nets"] == first[key]["plane_nets"]
            and not r["missing"]
            and r["nearest_mil"] <= first[key]["nearest_mil"],
            "Corridor reference changed",
        )
        if r["plane_nets"] != [ground] or r["need"] != "via":
            continue
        a, start = nearest(previous, pt)
        b, end = nearest(board, pt)
        require(b <= a + 1e-7, "Return distance increased")
        readings.append(dict(net=n, at=pt, reference=ground, before=start, after=end, old_mil=a, new_mil=b))
    keys = [(n, tuple(p)) for n, p in plan["transitions"]]
    require(
        len(keys) == 2 and {n for n, _ in keys} == nets(target) and all(k in last for k in keys),
        "Incorrect target transitions",
    )
    for index, (n, pt) in enumerate(keys):
        t = next(v for v in readings if (v["net"], v["at"]) == (n, pt))
        require(
            list(t["before"]) == earlier[1:3]
            and list(t["after"]) == final[1:3]
            and abs(t["old_mil"] - plan["old_mil"][index]) < 1e-6
            and abs(t["new_mil"] - plan["new_mil"][index]) < 1e-6,
            "Incorrect shared return distance",
        )
    require(max(plan["old_mil"]) - max(plan["new_mil"]) >= 0.1 - 1e-7, "No corridor gain")
    return previous, dict(report, pairs=list(rows.values())), before, raw, dict(plan, readings=readings)


def check_balance(board, report, si, missing, raw=None):
    """Undo the combined assignment, then measure each nearest return from physical coordinates."""
    plan = report.get("return_balance")
    if not plan:
        return board, report, si, None
    require(
        report["options"]["balance_returns"] and not missing.vias and not missing.segs,
        "Return balance needs a full rebuild",
    )
    allowed = set(report["ground_targets"]) - set(report["options"]["locked"]) - protected(board)
    planes = {p["net"]: p for p in plan["planes"]}
    require(
        len(planes) == len(plan["planes"]) and set(planes) <= allowed and all(map(is_gnd, planes)),
        "Unexpected return plane",
    )
    rows = {r["name"]: dict(r, moves=list(r["moves"])) for r in report["pairs"]}
    if raw is None:
        raw = read(board.source["tracks"])
    require(tracks(board) == raw, "Unverified return copper")
    prior = list(board.vias)
    touched = set()
    for m in plan["changes"]:
        i, j, n = m["via_index"], m["move_index"], m["net"]
        require(
            n in planes and i not in touched and 0 <= i < len(prior) and m["before"] != m["after"],
            "Unexpected return location",
        )
        owner = rows[m["source_pair"]]
        require(0 <= j < len(owner["moves"]), "Wrong stitch owner")
        old = owner["moves"][j]
        require(
            old["reason"] == "stitch"
            and n == old["net"] == prior[i].net
            and old["after"] == m["after"] == [prior[i].x, prior[i].y],
            "Unrecorded return move",
        )
        owner["moves"][j] = dict(old, after=m["before"])
        prior[i] = replace(prior[i], x=m["before"][0], y=m["before"][1])
        raw["vias"][i][1:3] = m["before"]
        touched.add(i)
    require(touched and {prior[i].net for i in touched} == set(planes), "Missing return changes")
    basis = sha256(json.dumps(raw, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")).hexdigest()
    require(basis == plan["before_sha256"], "Different pre-balance copper")
    earlier = replace(board, vias=prior)
    for b in (earlier, board):
        index = SpacingIndex(b)
        for i in touched:
            v = b.vias[i]
            contacts = [
                o
                for o in index.blockers(replace(hole(v), net=""), b.rules.clearance_of(v.net))
                if o.net == v.net
            ]
            require(
                index.blocker(hole(v)) is None
                and len(contacts) == 1
                and contacts[0].kind == "Via"
                and contacts[0].points == ((v.x, v.y),),
                "Return move not isolated",
            )
    initial = run_si(earlier)

    def readings(data):
        return {(r["net"], tuple(r["at"])): r for r in data["return_paths"]}

    previous, current = readings(initial), readings(si)
    require(
        previous.keys() == current.keys()
        and len(current) == len(si["return_paths"])
        and all(
            not r["missing"]
            and r["nearest_mil"] <= previous[k]["nearest_mil"]
            and r["refs"] == previous[k]["refs"]
            and r["plane_nets"] == previous[k]["plane_nets"]
            for k, r in current.items()
        ),
        "Return changed or distance increased",
    )
    measurements = []
    for n, meta in planes.items():

        def nearest(b, pt):
            sites = [(v.x, v.y) for v in b.vias if v.net == n] + [(p.x, p.y) for p in b.nets()[n] if p.through]
            return min((math.dist(xy, pt), xy) for xy in sites)

        rows_for_net = []
        for (name, pt), record in current.items():
            if record["need"] != "via" or record["plane_nets"] != [n]:
                continue
            a, start = nearest(earlier, pt)
            b, end = nearest(board, pt)
            require(
                b <= a + 1e-7
                and abs(record["nearest_mil"] - b) <= 0.050001
                and abs(previous[name, pt]["nearest_mil"] - a) <= 0.050001,
                "Incorrect return geometry",
            )
            rows_for_net.append(
                dict(net=name, at=pt, reference=n, before=start, after=end, old_mil=a, new_mil=b)
            )
        require(any(t["old_mil"] - t["new_mil"] >= 0.1 for t in rows_for_net), "No return gain")
        for field, prefix in (("old_mil", "before"), ("new_mil", "after")):
            values = [t[field] for t in rows_for_net]
            require(
                abs(meta[prefix + "_max_mil"] - max(values)) < 1e-6
                and abs(meta[prefix + "_sum_mil"] - sum(values)) < 1e-6,
                "Return summary mismatch",
            )
        measurements.extend(rows_for_net)
    return earlier, dict(report, pairs=list(rows.values())), initial, dict(plan, readings=measurements)


def check_returns(board, report, si):
    """Undo the recorded ground moves in reverse order and remeasure each transition."""
    changes = report.get("return_adjustments", [])
    if not changes:
        return []
    fixed = set(report["options"]["locked"]) | protected(board)
    allowed = set(report.get("ground_targets", {})) - fixed
    rows = {r["name"]: r for r in report["pairs"]}

    def distances(si):
        return {(r["net"], tuple(r["at"])): r["nearest_mil"] for r in si["return_paths"]}

    for change in reversed(changes):
        n = change["net"]
        row = rows[change["pair"]]
        matches = [
            m
            for m in row["moves"]
            if m["reason"] == "stitch" and m["net"] == n and m["after"] == change["after"]
        ]
        require(is_gnd(n) and n in allowed and len(matches) == 1, "Unexpected return edit")
        found = [v for v in board.vias if v.net == n and [v.x, v.y] == change["after"]]
        require(len(found) == 1, "Missing or duplicate return hole")
        landed = found[0]
        earlier = replace(landed, x=change["before"][0], y=change["before"][1])
        other = replace(board, vias=[v for v in board.vias if v is not landed])
        index = SpacingIndex(other)
        for site in (landed, earlier):
            require(
                not any(o.net == n for o in index.blockers(replace(hole(site), net=""))),
                "Return move touches existing ground copper",
            )
        board = replace(board, vias=[earlier if v is landed else v for v in board.vias])
        new = distances(si)
        si = run_si(board)
        old = distances(si)
        require(
            old.keys() == new.keys()
            and all(new[k] is not None and (d is None or new[k] <= d) for k, d in old.items()),
            "Return distance regression",
        )
        keys = [(net, tuple(at)) for net, at in change["transitions"]]
        require(
            Counter(k[0] for k in keys) == Counter(row["nets"]) and all(k in old for k in keys),
            "Incorrect return transitions",
        )
        require(
            change["old_mil"] == [old[k] for k in keys]
            and change["new_mil"] == [new[k] for k in keys]
            and max(change["new_mil"]) < max(change["old_mil"]),
            "Incorrect return improvement",
        )
    return changes


def verify_plane_feedback(report, before, after, raw):
    """Remeasure from hashed editor data before trusting the routed workdir."""
    from free_router import plane_feedback

    feedback = report.get("plane_feedback")
    inherited = before.source.get("plane_feedback")
    saved = after.source.get("plane_feedback")
    if not feedback:
        require(
            not inherited and not saved and "plane_review" not in report,
            "Missing plane feedback",
        )
        return
    if "source" in feedback:
        path = feedback["source"]
        require(report["inputs"].get(path) == digest(path), "Unbound calibration input")
        measured = plane_feedback.calibrate(
            before,
            read(raw["board"]),
            Path(path).read_text(encoding="utf-8-sig"),
            report["options"]["via_size"],
            full_width=feedback.get("full_width", False),
        )
        measured.update(source=path, source_sha256=digest(path))
        require(
            json.loads(json.dumps(measured)) == feedback, "Altered calibration evidence"
        )
    else:
        require(inherited == feedback, "Missing inherited calibration")
    require(
        saved == plane_feedback.profile(feedback),
        "Saved profile differs from measured clearance",
    )
    require(
        after.source["spec"] == dict(before.source["spec"], plane_feedback=saved),
        "Unexpected changes to calibrated routing constraints",
    )
    result = plane_feedback.review(after, saved)
    require(
        result["passed"] and result == report.get("plane_review"),
        "Plane clearance readback mismatch",
    )
    return dict(profile=saved, **result)


def verify(source, fixture, routed, physical, z, series, plane_cells=()):
    report = read(routed / "report.json")
    require(report["accepted"], "No accepted trial")
    shorten = report["options"].get("shorten", False)
    exchanging = report.get("exchange_only", False)
    primary = set()
    if exchanging:
        require(not shorten and report["options"].get("pair_exchanges"), "Expected an explicit exchange")
        groups = [g for g in report["pair_exchanges"] if g["accepted"]]
        primary = {g["primary"] for g in groups}
        members = [k for g in groups for k in (g["primary"], *g["blockers"])]
        require(
            len(primary) == len(groups) > 0
            and Counter(members) == Counter(report["targets"])
            and len(set(members)) == len(members),
            "Inconsistent pair exchange membership",
        )
    if shorten or exchanging:
        require(fixture is None, "Post-routing review needs only the connected source")
        fixture = source
        evidence = dict(nets=[], removed=dict(lines=0, vias=0))
        require(
            not report["placements"]
            and not report["signals"]
            and not report["signal_targets"]
            and not any(p["moves"] for p in report["pairs"]),
            "Unexpected external edit",
        )
    else:
        require(fixture is not None, "Missing withheld-net fixture")
        evidence = read(fixture / "withheld.json")
        require(digest(fixture / "tracks.json") == evidence["tracks_sha256"], "Changed missing nets")
        verify_files(evidence["parent"])
        require(
            {str(Path(p).resolve()) for p in find_inputs(str(source)).values() if p} == set(evidence["parent"]),
            "Wrong parent snapshot",
        )
    verify_files(report["inputs"])
    verify_files(report["outputs"], routed)
    raw = find_inputs(str(fixture))
    require(all(str(Path(p).resolve()) in report["inputs"] for p in raw.values() if p), "Wrong routed input")
    b, missing, q = [load_workdir(str(p)) for p in (source, fixture, routed)]
    calibrated = verify_plane_feedback(report, missing, q, raw)
    placement(b, missing, evidence.get("fixture_offsets", []))
    placement(missing, q, report.get("placements", []))
    alignments = verify_layout(missing, q, report)
    require(tracks(q) == read(routed / "tracks.json"), "Copper serialization mismatch")
    omitted = set(evidence["nets"])
    if "withheld_hints" in evidence:
        original = find_inputs(str(source))
        floor = read(original["floorplan"])
        if "preserved_ground_rules" in evidence:
            from .withhold_pairs import ground_rules

            floor = ground_rules(b, floor)
            require(
                evidence["preserved_ground_rules"]
                == {n: r["ground_fanout"] for n, r in floor["net_rules"].items() if "ground_fanout" in r},
                "Changed ground fanout constraints",
            )
        if "preserved_connector_widths" in evidence:
            from .withhold_pairs import connector_rules

            floor = connector_rules(b, floor)
            require(
                evidence["preserved_connector_widths"]
                == {
                    n: r["connector_escape_widths"]
                    for n, r in floor["net_rules"].items()
                    if r.get("connector_escape_widths")
                },
                "Changed input widths",
            )
        if "preserved_pin_widths" in evidence:
            from .withhold_pairs import terminal_rules

            floor = terminal_rules(b, floor)
            require(
                evidence["preserved_pin_widths"]
                == {
                    n: r["pin_escape_widths"]
                    for n, r in floor["net_rules"].items()
                    if r.get("pin_escape_widths")
                },
                "Changed launch widths",
            )
        require(digest(raw["drc_rules"]) == digest(original["drc_rules"]), "Changed editor rules")
        require(
            set(evidence["withheld_hints"]) == set(floor.get("prewires") or {}) & {"wires", "vias"},
            "Missing hint counts",
        )
        for kind, count in evidence["withheld_hints"].items():
            rows = floor["prewires"][kind]
            floor["prewires"][kind] = [r for r in rows if r["net"] not in omitted]
            require(len(rows) - len(floor["prewires"][kind]) == count, "Incorrect withheld hint count")
        require(floor == read(raw["floorplan"]), "Unexpected changes to routing rules or retained prewires")
        if "dsn_wiring_removed" in evidence:
            for path in (raw["dsn"], find_inputs(str(routed))["dsn"]):
                tree = critical._pcb(critical._tree(Path(path).read_text(encoding="utf-8-sig")))
                require(not tree.kids("wiring"), "DSN wiring survived withholding")
            root = critical._pcb(critical._tree(Path(original["dsn"]).read_text(encoding="utf-8-sig")))
            require(
                sum(len(n.kids()) for n in root.kids("wiring")) == evidence["dsn_wiring_removed"],
                "Wrong wiring count",
            )
    require(not omitted.intersection(s.net for s in missing.segs + missing.vias), "Retained route hints")
    before = connectivity_report(missing, CopperGraph(missing))
    if shorten or exchanging:
        require(
            not any(before.values()) and report["targets"], "Expected a connected source and selected pairs"
        )
    require({i["net"] for i in before["unrouted"]} == omitted, "Missing-net mask mismatch")
    status = connectivity_report(q, CopperGraph(q))
    require(not any(status.values()), "Open circuit or dangling copper")
    group = {d[k]: d["name"] for d in q.diff_pairs for k in ("p", "n")}
    targets = set(report["targets"])
    sig = set(report["signal_targets"])
    grounds = set(report.get("ground_targets", {}))
    require(grounds <= set(q.planes) & omitted and all(map(is_gnd, grounds)), "Invalid plane targets")
    for name in grounds:
        require(
            report["ground_targets"][name] == missing.source["spec"]["net_rules"][name]["ground_fanout"],
            "Ground rules differ from the input",
        )
    special = check_nets(missing, q, report, z)
    pair_nets = {n for n in group if group[n] in targets}
    contacts = explicit_graph.review(q, pair_nets | sig)
    if "explicit_contacts" in report:
        require(contacts == report["explicit_contacts"], "Changed explicit copper contacts")
    require(omitted <= pair_nets | sig | grounds, "Unaccounted missing nets")
    changes = sig | pair_nets | grounds | {m["net"] for row in report["pairs"] for m in row["moves"]}
    neighbours = (changes & group.keys()) - pair_nets
    paths = endpoint_changes(b, q, neighbours, z)
    require(
        all(t["same_transitions"] and abs(t["delta_mm"]) <= 0.001 for t in paths),
        "Disturbed adjacent differential paths",
    )
    for kind in ("lines", "vias"):
        old, seed, new = [tracks(board)[kind] for board in (b, missing, q)]
        require([r for r in old if r[0] not in omitted] == seed, "Unexpected input copper")

        def stable(rows):
            return Counter(tuple(r) for r in rows if r[0] not in changes)

        require(stable(old) == stable(new), "Unreported edits")
    pairs, branches = {}, {}
    net_pads = q.nets()
    for d in q.diff_pairs:
        if d["name"] not in targets:
            continue
        if all(len(net_pads[n]) == 3 for n in (d["p"], d["n"])):
            require({d["p"], d["n"]} <= omitted, "Unexpected replacement of a routed branch")
            profile = editor_profile(read(raw["drc_rules"]))
            q.source.update(profile)
            b.source.update(profile)
            old = branch_quality(b, d, z)
            new = check_branch(q, d, z, report["options"])
            deltas = {
                k: [new["paths"][leg][k]["mm"] - old["paths"][leg][k]["mm"] for leg in ("p", "n")]
                for k in ("surface", "plated", "tie")
            }
            branches[d["name"]] = dict(
                new, original=old, delta_mm=deltas, retrofit_rejections=branch_reasons(old, new)
            )
            continue
        old, new = quality(b, d, z), quality(q, d, z)
        path = new["path"]
        if shorten:
            require(not (set(reasons(old, new, 0)) - {"no_gain"}), "Degraded pair during shortening")
            require(
                all(
                    path[k]["mm"] < old["path"][k]["mm"] - 1e-6 and path[k]["vias"] <= old["path"][k]["vias"]
                    for k in ("p", "n")
                ),
                "No gain on both legs",
            )
        require(
            path["symmetric"]
            and not new["unpaired_vias"]
            and all(t <= new["via_limit_mil"] for t in path["via_separations_mil"]),
            "Asymmetric vias",
        )
        require(path["skew_mm"] <= new["max_skew_mm"] + 1e-9 and new["uncoupled_mid_mm"] <= 2, "Pair quality")
        pairs[d["name"]] = dict(
            new,
            original_mm=[old["path"][n]["mm"] for n in ("p", "n")],
            delta_mm=[path[n]["mm"] - old["path"][n]["mm"] for n in ("p", "n")],
        )
    require(set(pairs) | set(branches) == targets, "Missing target")
    if exchanging:
        require(not branches and len(q.vias) < len(b.vias), "Expected a point-to-point via reduction")
        require(not (pair_nets & (set(report["options"]["locked"]) | protected(b))), "Locked net in exchange")
        require(sum(g["saved_vias"] for g in groups) == len(b.vias) - len(q.vias), "Incorrect via count")
        prior = {k: quality(b, d, z) for d in b.diff_pairs if (k := d["name"]) in targets}
        for g in groups:
            keys = [g["primary"], *g["blockers"]]
            require(
                g["before"] == json.loads(json.dumps({k: prior[k] for k in keys})), "Stale exchange baseline"
            )

            def saved(field):
                return sum(
                    prior[k]["path"][leg][field] - pairs[k]["path"][leg][field]
                    for k in keys
                    for leg in ("p", "n")
                )

            require(
                g["saved_vias"] == saved("vias") > 0 and abs(g["saved_mm"] - saved("mm")) < 1e-6,
                "Incorrect exchange saving",
            )
        for d in b.diff_pairs:
            key = d["name"]
            if key not in targets:
                continue
            old = prior[key]
            new = pairs[key]
            require(not (set(reasons(old, new, 0)) - {"no_gain"}), "Exchange degraded coupling or length")
            require(new["path"]["skew_mm"] <= old["path"]["skew_mm"] + 1e-6, "Exchange increased skew")
            if key in primary:
                require(
                    all(
                        new["path"][k]["vias"] == 0
                        and old["path"][k]["vias"] >= 2
                        and new["path"][k]["mm"] < old["path"][k]["mm"] - 1e-6
                        for k in ("p", "n")
                    ),
                    "Missing planar shortcut",
                )
    supply = report.get("feed_targets") or report.get("rail_targets") or report.get("distribution_targets")
    if (supply or grounds or exchanging) and not branches:
        q.source.update(via_profile(read(raw["drc_rules"])))
    drills = (
        safe_drills(q, [v for v in q.vias if v not in missing.vias])
        if branches or supply or grounds or exchanging
        else None
    )
    tx = channels(q, series, z)
    if exchanging:
        old_channels = {row["name"]: row for row in channels(b, series, z)}
        require(
            all(c["skew_mm"] <= old_channels[c["name"]]["skew_mm"] + 1e-6 for c in tx),
            "Exchange increased channel skew",
        )
    require(all(row["accepted"] for row in tx), "Series-channel skew")
    si = run_si(q)
    q.source.update(
        editor_gaps=editor_gaps(read(raw["drc_rules"])), pair_reference_gap=report["options"]["reference_gap"]
    )
    from . import (
        audit_layer_fit,
        audit_prefix_fit,
        audit_return_exchange,
        audit_transition_fit,
    )

    decision = reference_choice(report, group)
    from . import audit_reference_choice, audit_return_guard

    strict = audit_reference_choice.review(q, report, z, series)
    guarded, guarded_log, guarded_si, guarded_raw, guard = audit_return_guard.review(
        q, report, si, missing, z, series, strict
    )
    base, base_log, base_si, base_raw, local_fit = audit_prefix_fit.review(
        guarded, guarded_log, guarded_si, missing, z, series, raw=guarded_raw, reference=True
    )
    if decision and decision["mode"] in ("recovered", "compared"):
        # Replay earlier stages with their construction margin only. All
        # final spacing checks below still use the requested reference_gap.
        base = replace(base, source=dict(base.source, pair_reference_gap=decision["construction_gap_mil"]))
    pre, pre_log, pre_si, pre_raw, prefix = audit_prefix_fit.review(
        base, base_log, base_si, missing, z, series, raw=base_raw
    )
    prior, prior_log, prior_si, trace_raw, transition = audit_transition_fit.review(
        pre, pre_log, pre_si, missing, z, series, raw=pre_raw
    )
    fitted, prior_report, fit_si, fit_raw, fit = audit_layer_fit.review(
        prior, prior_log, prior_si, missing, z, series, raw=trace_raw
    )
    earlier, earlier_si, earlier_raw, exchange = audit_return_exchange.review(
        fitted, prior_report, fit_si, missing, z, raw=fit_raw
    )
    corner = check_corner(earlier, prior_report, earlier_si, missing, z, series, raw=earlier_raw)
    slid = check_pair_slides(*corner[:3], missing, z, series, raw=corner[3])
    undo = check_corridor(*slid[:3], missing, z, series, raw=slid[3])
    prior_board, prior_report, prior_si, balance = check_balance(*undo[:3], missing, raw=undo[3])
    adjusted = check_returns(prior_board, prior_report, prior_si)
    from . import audit_stitches

    negotiation = audit_stitches.review(prior_board, prior_report, prior_si, missing, z=z, final=q)
    comparison = report.get("layout_comparison")
    if comparison and comparison.get("stage") == "final":
        key = "alternative" if comparison["chosen"] == "centred" else "original"
        values = comparison[key]
        require(
            values["vias"] == len(q.vias)
            and values["issues"] == len(si["issues"])
            and abs(values["point_mm"] - max((r["path"]["skew_mm"] for r in pairs.values()), default=0)) < 1e-6
            and abs(values["series_mm"] - max((r["skew_mm"] for r in tx), default=0)) < 1e-6
            and (
                "branch_mm" not in values
                or abs(values["branch_mm"] - max((v["worst_mm"] for v in branches.values()), default=0)) < 1e-6
            ),
            "Layout selection score differs from final copper",
        )
    prior = {(v["kind"], tuple(sorted(v["nets"]))): v["severity"] for v in run_si(b)["issues"]}
    require(
        all(v["severity"] <= prior.get((v["kind"], tuple(sorted(v["nets"]))), -1) + 1e-8 for v in si["issues"]),
        "New or worse SI issue",
    )
    require(not any(r["missing"] for r in si["return_paths"]), "Missing return")
    require(not any(set(r["nets"]) & (pair_nets | sig) for r in si["issues"]), "New SI finding on target")
    gap = report["options"]["reference_gap"]
    idx = SpacingIndex(q)
    checks = 0
    for shape in [trace(s) for s in q.segs] + [hole(v) for v in q.vias]:
        if shape.net in sig | pair_nets | grounds:
            require(idx.blocker(shape) is None, "Clearance at " + shape.net)
            checks += 1
    holes = audit(q)
    reviewed_grounds = ground_review.declared(missing) if exchanging else grounds
    ground_checks = {name: ground_review.launches(q, name, holes["contacts"]) for name in reviewed_grounds}
    for name, row in ground_checks.items():
        if exchanging and "ground_review" not in report:
            continue  # Older connected trials did not persist read-only ground checks.
        require(
            all(report["ground_review"][name].get(k) == v for k, v in row.items()), "Ground readback mismatch"
        )
    require(not any(v["pads"] for v in holes["contacts"] if v["net"] in sig | pair_nets), "Via in pad")
    gaps = [
        (separation(trace(s), hole(v)), s.net, v.net)
        for s in q.segs
        if s.net in group
        for v in q.vias
        if not is_gnd(v.net)
        and group[s.net] != group.get(v.net)
        and (s.net in pair_nets or v.net in pair_nets | sig)
    ]
    require(not gaps or min(gaps)[0] >= gap - 1e-6, "Reference gap")
    envelope = None
    if report["options"].get("octagonal_reference"):
        require(gap > 0, "Missing octagonal reference gap")
        vias = [hole(v) for v in q.vias if not is_gnd(v.net)]
        lines = [trace(s) for s in q.segs if s.net in group]
        envelope = min(
            (
                (octagonal_track_gap(s, v), s.net, v.net, v.points[0], s.layer)
                for s in lines
                for v in vias
                if group[s.net] != group.get(v.net)
            ),
            default=None,
        )
        require(envelope is None or envelope[0] >= gap - 1e-7, "Octagonal reference gap")
    snapshot = routed
    if "clearance_review" in report:
        review = report["clearance_review"]
        if review.get("folder"):
            require(
                (review["folder"] == "recovery" and "exchange_rejected" in report)
                or (review["folder"] == "strict-retry" and "reference_fit_rejected" in report)
                or (review["folder"] == "strict-backup" and "reference_choice_rejected" in report)
                or (review["folder"] == "before-prefix-fit" and "prefix_fit_rejected" in report)
                or (review["folder"] == "before-transition-fit" and "transition_fit_rejected" in report)
                or (review["folder"] == "before-layer-fit" and "layer_fit_rejected" in report)
                or (review["folder"] == "before-return-exchange" and "return_exchange_rejected" in report)
                or (review["folder"] == "before-balance" and "return_balance_rejected" in report)
                or (review["folder"] == "before-corridor" and "return_corridor_rejected" in report)
                or (review["folder"] == "before-slides" and "pair_via_slides_rejected" in report)
                or (review["folder"] == "before-corner" and "return_corner_rejected" in report)
                or (review["folder"] == "before-translation" and "layout_comparison_rejected" in report),
                "Unexpected review folder",
            )
            snapshot = routed / review["folder"]
            if physical.resolve() == (routed / "physical").resolve():
                physical = snapshot / "physical"
        require(
            review["passed"] and digest(physical / "report.json") == review["manifest_sha256"],
            "Wrong physical review",
        )
        snapshot = snapshot / "trial"
        verify_files({k: v for k, v in report["outputs"].items() if k != "patch.json"}, snapshot)
    modes = {}
    landings = None
    for mode, drc in checked_reports(physical, snapshot).items():
        counts = Counter(v["type"] for v in drc["violations"])
        require(not counts.keys() & {"clearance", "holeClearance"}, "Frozen clearance violation")
        if exchanging or (grounds and not missing.segs and not missing.vias):
            require(not counts and not drc["unconnectedItems"], "Frozen finding on fully rebuilt board")
        if mode == "bodies":
            landings = landing_review(drc, missing, q)
        modes[mode] = dict(violations=counts, unconnected=[v["description"] for v in drc["unconnectedItems"]])
    signal_paths = endpoint_changes(b, q, sig, z)
    check_signal_paths(report["signals"], signal_paths)
    if reviewed_grounds:
        plane_cells = sorted(set(plane_cells) | {1.0, 2.0}, reverse=True)
    planes = {
        name: [plane_access.assess(q, name, cell) for cell in plane_cells] for name in q.planes if plane_cells
    }
    for name in reviewed_grounds | (set(planes) if exchanging else set()):
        require(all(grid["model_connected"] for grid in planes[name]), "Unreachable plane contact")
    return dict(
        trial=routed.name,
        ground_fanout=ground_checks,
        sha256=digest(routed / "tracks.json"),
        omitted=len(omitted),
        removed=evidence["removed"],
        input_groups=len(before["unrouted"]),
        signal_nets=len(sig),
        ordinary_net_count=len(sig) - len(special),
        constrained_nets=special,
        pair_count=len(pairs) + len(branches),
        point_to_point_count=len(pairs),
        endpoint_groups=len(pairs) + 2 * len(branches),
        branches=branches,
        drill_check=drills,
        branch_max_skew_mm=max((v["worst_mm"] for v in branches.values()), default=None),
        dsn_wiring_removed=evidence.get("dsn_wiring_removed"),
        withheld_hints=evidence.get("withheld_hints"),
        placements=report.get("placements", []),
        alignments=alignments,
        lines=len(q.segs),
        vias=len(q.vias),
        connectivity=status,
        explicit_contacts=contacts,
        plane_access=planes,
        **({"plane_feedback": calibrated} if calibrated else {}),
        signal_shapes=checks,
        via_pairs_checked=len(gaps),
        minimum_track_to_unrelated_non_ground_via_mil=min(gaps, default=None),
        octagonal_reference_minimum_mil=envelope,
        reference_search=decision,
        smd_drill_overlap=holes["smd_drill_overlap"],
        max_skew_mm=max((p["path"]["skew_mm"] for p in pairs.values()), default=None),
        max_length_increase_mm=max((max(p["delta_mm"]) for p in pairs.values()), default=None),
        uncoupled_mid_mm=sum(p["uncoupled_mid_mm"] for p in pairs.values()),
        board_uncoupled_mid_mm=si["metrics"]["si_diff_uncoupled_mid_mm"],
        pairs=pairs,
        channels=tx,
        returns=si["return_paths"],
        return_adjustments=adjusted,
        **({"negotiation": negotiation} if negotiation is not None else {}),
        **({"layout_comparison": comparison} if comparison and comparison.get("stage") == "final" else {}),
        **({"return_exchange": exchange} if exchange else {}),
        **({"return_guard": guard} if guard else {}),
        **({"reference_fit": local_fit} if local_fit else {}),
        **({"prefix_fit": prefix} if prefix else {}),
        **({"transition_fit": transition} if transition else {}),
        **({"layer_fit": fit} if fit else {}),
        return_balance=balance,
        return_corridor=undo[4],
        pair_via_slides=slid[4],
        return_corner=corner[4],
        issues=si["issues"],
        freerouting=modes,
        landing_review=landings,
        ordinary_paths=signal_paths,
        adjacent_pair_paths=paths,
        scope="Offline trial. Editor DRC and plane rebuild pending.",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plane-cells",
        nargs="+",
        type=float,
        default=(),
        help="diagnose dedicated DSN planes at these grid pitches in mil, separately from frozen DRC",
    )
    parser.add_argument("--fixture", type=Path, help="Withheld-net input for open routing only")
    for flag in ("source", "routed", "physical", "layer-z", "channels", "out"):
        parser.add_argument("--" + flag, required=True, type=Path)
    args = parser.parse_args()
    result = verify(
        args.source,
        args.fixture,
        args.routed,
        args.physical,
        read(args.layer_z),
        read(args.channels),
        args.plane_cells,
    )
    with args.out.open("x", encoding="utf8") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
    print(
        json.dumps(
            {
                key: result[key]
                for key in (
                    "trial",
                    "omitted",
                    "pair_count",
                    "point_to_point_count",
                    "endpoint_groups",
                    "branch_max_skew_mm",
                    "signal_nets",
                    "max_skew_mm",
                    "max_length_increase_mm",
                )
            }
        )
    )


if __name__ == "__main__":
    main()
