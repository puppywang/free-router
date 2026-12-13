"""Verify regenerated DSN, pad copper and layer-aware paths after a native edit."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from pathlib import Path

from .bundle_job import tracks
from .copper import CopperGraph, connectivity_report
from .fanout_escape import _contact_keys, _si_ok, path_changes
from .gap_repair import load_diagnostics
from .io_easyeda import find_inputs, load_workdir
from .native_patch import _document, _match, source_tracks
from .pair_path import channels
from .plane_evidence import changed_references
from .refine import quality, reasons, splice
from .shunt import _envelopes, _pads
from .si import run_si
from .spacing import SpacingIndex, editor_gaps, separation
from .via_contacts import audit


def _bind(board, exported, source):
    _, components = _document(source)
    expected = {item["id"]: item for item in exported["comps"]}
    if expected.keys() != components.keys() or len(expected) != len(exported["comps"]):
        raise ValueError("Wrong readback component inventory")
    for uid, c in expected.items():
        actual = components[uid]
        if (
            actual["layerId"] != c["layer"]
            or abs((actual["angle"] - c["rot"] + 180) % 360 - 180) > 0.0001
            or math.hypot(actual["x"] - c["x"], actual["y"] - c["y"]) > 0.0001
        ):
            raise ValueError("Placement and native source disagree")
    supplied = tracks(board)
    for kind, rows in source_tracks(source).items():
        _match(
            [values for _, values, _ in rows],
            list(map(tuple, supplied[{"LINE": "lines", "VIA": "vias"}[kind]])),
        )


def _pin_order(p):
    return (p.key, p.net or "", p.x, p.y)


def _parts(planned, observed, moves):
    if (
        set(planned.comps) != set(observed.comps)
        or planned.layers != observed.layers
        or planned.outline != observed.outline
    ):
        raise ValueError("Readback structure changed")
    idx = SpacingIndex(observed)
    shapes = _envelopes(observed) if moves else {}
    moved = {m["ref"] for m in moves}
    proof = []
    for ref, c in observed.comps.items():
        old = planned.comps[ref]
        if (
            (old.fp, old.side) != (c.fp, c.side)
            or math.hypot(c.x - old.x, c.y - old.y) > 0.0001
            or abs((old.rot - c.rot + 180) % 360 - 180) > 0.0001
            or Counter((p.key, p.net) for p in c.pads) != Counter((p.key, p.net) for p in old.pads)
        ):
            raise ValueError("Readback placement or pin mapping changed at " + ref)
        if ref not in moved:
            # Duplicate pin numbers are common on connector shells. Compare all
            # unchanged DSN shapes, without looking up a single pad by key.
            if sorted(c.pads, key=_pin_order) != sorted(old.pads, key=_pin_order):
                raise ValueError("Unexpected DSN pad geometry at " + ref)
            continue
        margin = min(
            (
                separation(a, s)
                for k, rows in shapes.items()
                if k != ref
                for s in rows
                for a in shapes[ref]
                if a.layer == s.layer
            ),
            default=None,
        )
        if margin is not None and margin < observed.rules.clearance - 1e-7:
            raise ValueError("Readback package clearance at " + ref)
        for p in c.pads:
            q = planned.pad(p.key)
            if (
                math.hypot(p.x - q.x, p.y - q.y) > 0.15
                or len(p.geometry) != len(q.geometry)
                or any(
                    a.layer != b.layer or max(abs(x - y) for x, y in zip(a.bounds(), b.bounds())) > 0.05
                    for a, b in zip(p.geometry, q.geometry)
                )
            ):
                raise ValueError("Unexpected DSN pad geometry at " + p.key)
        if any(idx.blocker(p) for p in _pads(c)):
            raise ValueError("Readback pad spacing at " + ref)
        proof.append(dict(ref=ref, body_clearance_mil=margin))
    return proof


def _freeze(folder, paths, inputs):
    # Bind the independent physical report before interpreting its complete
    # violation list. The small-gap repair subset alone is insufficient.
    bound, _ = load_diagnostics(folder, paths)
    inputs.update(bound)
    raw = json.loads((Path(folder) / "raw" / "physical.json").read_text(encoding="utf-8-sig"))
    types = Counter(r["type"] for r in raw["violations"])
    if set(types) & {"clearance", "holeClearance"}:
        raise ValueError("Readback failed frozen clearance checks")
    return dict(violations=types, unconnected_groups=len(raw["unconnectedItems"]))


def readback_work(folder, freeze, source, before, planned, report, z, series, inputs):
    """Repeat checks against the editor's exported coordinates, including pad rounding."""
    files = find_inputs(folder)
    if not all(files[k] for k in ("tracks", "board", "dsn", "floorplan")):
        raise ValueError("Readback needs tracks, board, DSN and floorplan")
    for path in files.values():
        if path:
            inputs[str(Path(path).resolve())] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    actual = load_workdir(folder)
    if actual.source["spec"] != planned.source["spec"]:
        raise ValueError("Readback floorplan or constraints changed")
    rules = files.get("drc_rules")
    gaps = editor_gaps(json.loads(Path(rules).read_text(encoding="utf-8-sig"))) if rules else {}
    if gaps != planned.source.get("editor_gaps", {}):
        raise ValueError("Readback editor spacing matrix missing or changed")
    actual.source["editor_gaps"] = gaps
    exported = json.loads(Path(files["board"]).read_text(encoding="utf-8-sig"))
    _bind(actual, exported, source)
    parts = _parts(planned, actual, report["moves"])
    status = connectivity_report(actual, CopperGraph(actual))
    if any(status.values()):
        raise ValueError("Readback connectivity failed")
    contacts = audit(actual)
    if any(new - old for old, new in zip(_contact_keys(audit(planned)), _contact_keys(contacts))):
        raise ValueError("Readback introduced a new drill overlap or one-layer via")
    si = run_si(actual)
    if not _si_ok(run_si(planned), si):
        raise ValueError("Readback SI regression")
    controls = sorted({p["net"] for p in report.get("escape_paths", ())})
    paths = [p for n in controls for p in path_changes(before, actual, n, z, report["max_growth"])]
    channel_rows = channels(actual, series, z)
    if any(not row["accepted"] for row in channel_rows):
        raise ValueError("Readback series budgets failed")
    actions = report.get("joint_escape", {}).get("actions", ())
    paired = {}
    for row in actions:
        if not row["accepted"] or not row.get("paired"):
            continue
        name = row["paired"]["pair"]
        (pair,) = [d for d in actual.diff_pairs if d["name"] == name]
        _, resized = splice(actual, actual, pair)
        if resized:
            raise ValueError("Unexpected pair width on readback")
        old = quality(before, pair, z)
        now = quality(actual, pair, z)
        if set(reasons(old, now, 0)) - {"no_gain"} or any(
            abs(old["path"][k]["mm"] - now["path"][k]["mm"]) > 1e-7
            or old["path"][k]["transitions"] != now["path"][k]["transitions"]
            for k in ("p", "n")
        ):
            raise ValueError("Pair changed length or transitions on readback")
        paired[name] = now
    result = dict(
        placements=parts,
        paths=paths,
        pairs=paired,
        channels=channel_rows,
        metrics=si["metrics"],
        connectivity=status,
        overlap=contacts["smd_drill_overlap"],
        trace_references=changed_references(source, before, actual, si, actions),
    )
    if freeze:
        result["freeze"] = _freeze(freeze, files, inputs)
    return result
