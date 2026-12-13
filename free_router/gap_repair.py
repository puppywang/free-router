"""Drive small, rule-preserving corrections from a frozen physical DRC report."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import hashlib
import json
import math
from pathlib import Path
import re

from .copper import CopperGraph, connectivity_report
from .pair_path import endpoint_changes
from .phase import _edit, _links, _offset, _self_clear, _violations, clean_corners
from .refine import assess, pair_nets, quality, reasons
from .si import classify_nets, run_si
from .spacing import SpacingIndex, separation, trace
from .via_relief import inside


def _hash(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def load_diagnostics(folder, paths):
    """Bind both router artifacts and the immutable snapshot before using even one issue."""
    root = Path(folder).resolve()
    manifest, dsn, physical = root/"report.json", root/"raw/input.dsn", root/"raw/physical.json"
    files = {str(p): _hash(p) for p in (manifest, dsn, physical)}
    report = json.loads(manifest.read_text(encoding="utf-8-sig"))
    raw = report["outputs"]["raw"]
    if (raw.get("physical_sha256") != files[str(physical)] or raw.get("dsn_sha256") != files[str(dsn)]
            or any(report["inputs"].get(str(Path(paths[k]).resolve())) != _hash(Path(paths[k]))
                   for k in ("board", "tracks", "floorplan", "dsn", "sch") if paths.get(k))):
        raise ValueError("Physical DRC does not match input snapshot")
    drc = json.loads(physical.read_text(encoding="utf-8-sig"))
    if drc["source"] != "input.dsn" or drc["coordinateUnits"] != "mm":
        raise ValueError("Unexpected physical DRC units or source")
    return files, findings(drc["violations"])


def findings(rows):
    tasks = defaultdict(list)
    for row in rows:
        if row["type"] not in ("clearance", "holeClearance") or len(row["items"]) != 2:
            continue
        names = [re.fullmatch(r"(Trace|Via) \[(.+)\]", obj["description"]) for obj in row["items"]]
        distances = re.search(r"expected: ([0-9.]+) mm, actual: ([0-9.]+) mm", row["description"])
        if not all(names) or not distances or names[0][2] == names[1][2]:
            continue
        want, actual = (float(x)/.0254 for x in distances.groups())
        if not (0 < actual < want and want-actual <= .2 and math.isfinite(want)):
            continue
        nets = tuple(sorted(t[2] for t in names))
        tasks[nets].append(dict(expected=want, actual=actual, kinds={m[2]: m[1] for m in names}))
    return tasks


def _paired(board, dp, z, series, si, growth, findings):
    nets = pair_nets(dp)
    width, gap = dp.get("width_mil"), dp.get("gap_mil")
    if not width or not gap or any(abs(f["expected"]-gap)*.0254 > .00005001 for f in findings):
        raise ValueError("Diagnostic gap differs from declared pair rule")
    before = quality(board, dp, z)
    seed = replace(board, segs=[s for s in board.segs if s.net in nets],
                   vias=[v for v in board.vias if v.net in nets])
    if any(abs(s.w-width) > .1+1e-8 for s in seed.segs) or not list(_violations(seed, gap)):
        raise ValueError("No matching pair violation or width change exceeds 0.1 mil")
    fixed = SpacingIndex(board, nets)
    seed = replace(seed, segs=[replace(s, w=width) for s in seed.segs])
    seed, corners = clean_corners(seed, fixed, gap)
    if list(_violations(seed, gap)):
        raise ValueError("Remaining corner errors")
    if "coupling_regression" in reasons(before, quality(seed, dp, z), growth):
        # A clearance correction can extend an uncoupled tail. Search one neighbouring
        # bend on either leg, accepting only a non-regressing combination.
        links = _links(seed)
        alternatives = []
        for i, s in enumerate(seed.segs):
            for distance in (.08, -.08, .16, -.16):
                change = _offset(seed, links, i, distance)
                if not change or any(fixed.blocker(trace(t)) for t in change.values()):
                    continue
                trial = _edit(seed, change)
                if list(_violations(trial, gap)) or not _self_clear(seed, trial, change):
                    continue
                q = quality(trial, dp, z)
                if not set(reasons(before, q, growth))-{"no_gain"}:
                    score = abs(distance), q["uncoupled_mid_mm"], q["path"]["skew_mm"]
                    alternatives.append((score, trial, dict(net=s.net, segment=i, offset_mil=distance)))
        if alternatives:
            _, seed, move = min(alternatives, key=lambda r: r[0])
            corners.append(move)
    trial, info = assess(board, seed, dp, z, before, si, growth, series, repair_gap=True)
    if trial is None:
        raise ValueError(", ".join(info["rejected"]))
    return trial, dict(pair=dp["name"], nets=nets, before=before, after=info["after"],
                       corners=corners, width_mil=width, gap_mil=gap)


def _control(board, net, other, z, si, growth, items):
    """Move a straight bounded by two bends. Never alter power or via geometry."""
    if not all(row["kinds"][net] == "Trace" for row in items):
        return
    required = max(row["expected"] for row in items)
    seed = replace(board, segs=[s for s in board.segs if s.net == net], vias=[v for v in board.vias if v.net == net])
    links = _links(seed)
    index = SpacingIndex(board)
    def contacts(s):
        return [c for c in index.blockers(trace(s), required)
                if c.net == other and c.kind in ("Track", "Via") and separation(c, trace(s)) < required]
    for i, s in enumerate(seed.segs):
        hits = contacts(s)
        if not hits or any(required-separation(c, trace(s)) > .2 for c in hits):
            continue
        for d in (.08, -.08, .16, -.16, .25, -.25):
            change = _offset(seed, links, i, d)
            if not change or any(not inside(seed, trace(t)) or index.blocker(trace(t)) or contacts(t)
                                 for t in change.values()):
                continue
            trial = _edit(seed, change)
            if not _self_clear(seed, trial, change) or any(contacts(t) for t in trial.segs):
                continue
            result = replace(board, segs=[s for s in board.segs if s.net != net]+trial.segs)
            paths = endpoint_changes(board, result, [net], z)
            if not paths or any(not r["same_transitions"] or abs(r["delta_mm"]) > .01
                                or r["delta_mm"] > growth*r["before_mm"] + 1e-9 for r in paths):
                continue
            if any(connectivity_report(result, CopperGraph(result)).values()):
                continue
            after = run_si(result)
            if any(after["metrics"][k] > si["metrics"][k] for k in (
                    "issues", "si_return_missing", "si_stubs", "si_stub_mm", "si_via_stubs",
                    "si_split_crit", "si_slot_crit", "si_noref_crit_mm")):
                continue
            return result, dict(nets=[net], offset_mil=d, paths=paths, required_mil=required)


def repair(board, z, series, si, tasks, growth, *, locked=(), selected=()):
    declared = {tuple(sorted(pair_nets(dp))): dp for dp in board.diff_pairs}
    classes = classify_nets(board, si["config"])
    log = []
    for nets, items in sorted(tasks.items()):
        pair = declared.get(nets)
        record = dict(conflict=nets, reports=len(items), accepted=False)
        log.append(record)
        if selected and (not pair or pair["name"] not in selected):
            record["reason"] = "Outside selected pairs"
            continue
        try:
            if pair:
                if set(nets).intersection(locked):
                    raise ValueError("Locked pair")
                updated, info = _paired(board, pair, z, series, si, growth, items)
            else:
                for net, other in (nets, nets[::-1]):
                    if (net in locked or classes.get(net, {}).get("class") != "normal"
                            or any(net in group for group in declared) or len(board.nets().get(net, [])) < 2):
                        continue
                    result = _control(board, net, other, z, si, growth, items)
                    if result:
                        updated, info = result
                        break
                else:
                    raise ValueError("No eligible control bend")
            board, si = updated, run_si(updated)
            record.update(accepted=True, **info)
        except ValueError as exc:
            record["reason"] = str(exc)
    return board, si, log
