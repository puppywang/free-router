"""Read and move top-side parts in EasyEDA DSN exports with one board-wide image."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from . import critical
from .control_maze import protected
from .dsn import read_dsn
from .placement import rect_overlap, transformed


def _atoms(text):
    pcb = critical._pcb(critical._tree(text))
    images = [i for n in pcb.kids("library") for i in n.kids("image")]
    parts = [p for n in pcb.kids("placement") for p in n.kids("component")]
    places = [pl for p in parts for pl in p.kids("place")]
    if (
        len(places) != 1
        or len(parts) != 1
        or len(images) != 1
        or any(n.kids() or len(n.atoms()) != 1 for n in pcb.kids("wiring"))
    ):
        raise ValueError("Expected one flat DSN image without wiring")
    image, place = images[0], places[0]
    fields = [f[0] for f in place.atoms()]
    if len(fields) != 6 or fields[4] != "front" or any(float(fields[i]) for i in (2, 3, 5)) or place.kids():
        raise ValueError("Unsupported or locked DSN origin")
    if image.atoms()[1][0] != parts[0].atoms()[1][0] or any(n.head != "pin" for n in image.kids()):
        raise ValueError("Expected a pin-only image")
    atoms = {}
    for n in image.kids("pin"):
        a = n.atoms()
        if len(a) != 5 or a[2][0] in atoms or n.kids():
            raise ValueError("Ambiguous or transformed pin in flat export")
        atoms[a[2][0]] = n
    return atoms, critical._dsn_unit_mil(pcb)


def _pin(parsed, pad, offset):
    x, y = pad.x - offset[0], pad.y - offset[1]
    matches = [r for r in parsed["pins"] if r["net"] == pad.net and math.hypot(r["x"] - x, r["y"] - y) <= 0.101]
    if len(matches) != 1:
        raise ValueError("Cannot bind flat DSN pin " + pad.key)
    return matches[0]


def aligned(board, refs):
    """Carry exact pin origins through search and the serialized rotation."""
    text = Path(board.source["dsn"]).read_text(encoding="utf-8-sig")
    _atoms(text)
    d = read_dsn(text)
    offset = board.source["dsn_to_board_offset"]
    comps = dict(board.comps)
    for ref in refs:
        part = comps[ref]
        pads = []
        for p in part.pads:
            if not p.net or p.through:
                pads.append(p)
                continue
            r = _pin(d, p, offset)
            pads.append(replace(p, x=round(r["x"] + offset[0], 6), y=round(r["y"] + offset[1], 6)))
        comps[ref] = replace(part, pads=pads)
    return replace(board, comps=comps)


def validate(board, plans, locked=()):
    """Only move unlocked, unconnected top-side parts without any hidden copper."""
    fixed = set(locked) | set(board.source["spec"].get("fixed", {}))
    nets = protected(board) | {v.net for v in board.vias + board.segs}
    margin = board.source["spec"].get("clearance", 0)
    if board.arcs:
        raise ValueError("Cannot change a board with arcs")
    comps = dict(board.comps)
    for ref, (x, y, angle) in plans.items():
        part = comps[ref]
        if (
            part.fixed
            or ref in fixed
            or part.side != "Top"
            or any(p.through or p.net in nets for p in part.pads)
        ):
            raise ValueError("Fixed component or attached copper " + ref)
        if not all(math.isfinite(c) for c in (x, y, angle)) or (angle - part.rot) % 90:
            raise ValueError("Expected a finite quarter turn")
        comps[ref] = transformed(part, x, y, angle)
    left, bottom, right, top = board.outline
    gap = board.source["spec"].get("edge_margin", 0)
    for ref in plans:
        box = comps[ref].bbox
        if box[0] < left + gap or box[1] < bottom + gap or box[2] > right - gap or box[3] > top - gap:
            raise ValueError("Moved part inside edge clearance")
        if any(
            c.side == "Top" and k != ref and rect_overlap(box, c.bbox, margin) > 1e-7 for k, c in comps.items()
        ):
            raise ValueError("Component clearance at " + ref)
    return replace(board, comps=comps)


def snapshot(start, raw, plans, locked=()):
    """Rebuild pin placements and preserve all pin identities, nets, padstacks and rules."""
    text = Path(start.source["dsn"]).read_text(encoding="utf-8-sig")
    atoms, unit = _atoms(text)
    parsed = read_dsn(text)
    board = validate(aligned(start, plans), plans, locked)
    raw = deepcopy(raw)
    offset = start.source["dsn_to_board_offset"]
    edits = []
    changed = {}
    for ref in plans:
        part = board.comps[ref]
        entries = [c for c in raw["comps"] if c["des"] == ref]
        if len(entries) != 1 or entries[0].get("locked") or entries[0].get("groupId"):
            raise ValueError("Unknown, locked or grouped component " + ref)
        item = entries[0]
        delta = (part.rot - start.comps[ref].rot) % 360
        item.update(x=part.x, y=part.y, rot=part.rot)
        item["bbox"].update(zip(("minX", "minY", "maxX", "maxY"), part.bbox))
        if len(item["pins"]) != len(part.pads):
            raise ValueError("Incomplete editor pin list")
        for pin in item["pins"]:
            key = ref + "." + str(pin["n"])
            original = start.pad(key)
            dest = board.pad(key)
            saved = _pin(parsed, original, offset)
            pid = saved["pin"]
            if pid in changed or pin["net"] != original.net or not original.geometry_exact_on("Top"):
                raise ValueError("Ambiguous or unknown copper at " + key)
            changed[pid] = dest
            node = atoms[pid]
            for (_, a, b), val, off in zip(node.atoms()[3:], (dest.x, dest.y), offset):
                edits.append((a, b, f"{(val - off) / unit:.8f}"))
            if delta:
                edits.append((node.e - 1, node.e - 1, f" (rotate {delta:g})"))
            pin.update(x=dest.x, y=dest.y)
    result = critical._splice(text, edits)
    updated = read_dsn(result)
    if parsed["nets"] != updated["nets"] or len(parsed["pins"]) != len(updated["pins"]):
        raise ValueError("Changed DSN connectivity")
    for before, after in zip(parsed["pins"], updated["pins"]):
        if before["pin"] not in changed:
            if before != after:
                raise ValueError("Unrequested pin edit")
            continue
        pad = changed[before["pin"]]
        if _pin(updated, pad, offset)["pin"] != before["pin"] or after["padstack"] != before["padstack"]:
            raise ValueError("Pin or padstack changed")
        expected = pad.geometry
        if len(expected) != len(after["geometry"]):
            raise ValueError("Missing transformed geometry")
        for a, b in zip(expected, after["geometry"]):
            if (
                a.kind != b.kind
                or a.radius != b.radius
                or len(a.points) != len(b.points)
                or any(
                    math.dist(p, (q[0] + offset[0], q[1] + offset[1])) > 1e-5
                    for p, q in zip(a.points, b.points)
                )
            ):
                raise ValueError("Pin geometry mismatch at " + pad.key)
    return raw, result
