"""Plan a minimal straight-track patch against exact EasyEDA Pro source records.

This module never opens an editor. A client must recheck the document fingerprint,
primitive locks, routing result and native design rules before committing.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import hashlib
import json
import math


FIELDS = {"LINE": ("netName", "layerId", "startX", "startY", "endX", "endY", "width"),
          "VIA": ("netName", "centerX", "centerY", "viaDiameter", "holeDiameter")}


def source_tracks(source):
    records = {"LINE": [], "VIA": []}
    for line in source.splitlines():
        if "||" not in line:
            continue
        header, data = line.split("||", 1)
        meta = json.loads(header)
        kind = meta.get("type")
        if kind == "ARC":
            raise ValueError("Cannot patch a board with arc tracks")
        if kind not in FIELDS:
            continue
        info = json.loads(data.removesuffix("|"))
        records[kind].append((meta["id"], tuple(info[k] for k in FIELDS[kind]), info))
    return records


def coalesce(lines, vias, kept=()):
    """Eliminate intermediate vertices before editor auto-merge can change command ownership."""
    rows = [tuple(line) for line in lines]
    edited = [True]*len(rows)
    rows.extend(kept)
    edited.extend([False]*len(kept))
    protected = {(row[0], row[1], row[2]) for row in vias}
    while True:
        ends = defaultdict(list)
        for i, (net, layer, x, y, u, v, w) in enumerate(rows):
            ends[net, layer, x, y].append((i, u, v, w))
            ends[net, layer, u, v].append((i, x, y, w))
        for (net, layer, x, y), arms in ends.items():
            if len(arms) != 2 or (net, x, y) in protected:
                continue
            (i, ax, ay, w), (j, bx, by, w2) = arms
            if not (edited[i] or edited[j]):
                continue
            if w != w2 or (ax-x)*(bx-x) + (ay-y)*(by-y) >= 0:
                continue
            if abs((ax-x)*(by-y) - (ay-y)*(bx-x)) > 1e-8:
                continue
            rows[i] = (net, layer, ax, ay, bx, by, w)
            edited[i] = True
            rows.pop(j)
            edited.pop(j)
            break
        else:
            return rows


def fingerprint(source):
    return hashlib.sha256("\n".join(s for s in source.splitlines()[1:] if s).encode()).hexdigest()


def plan(source, base, candidate, allowed):
    """Bind a patch to every source primitive, not only the edited copper."""
    if base.get("arcs") or candidate.get("arcs"):
        raise ValueError("Unsupported arc tracks")
    patch = {"before": fingerprint(source), "nets": []}
    changed = set()
    for kind, items in source_tracks(source).items():
        field = "lines" if kind == "LINE" else "vias"
        old = Counter(row for _, row, _ in items)
        if old != Counter(map(tuple, base[field])):
            raise ValueError(f"Baseline {field} differ from live source")
        new = Counter(map(tuple, candidate[field]))
        if kind == "LINE":
            shared = list((old & new).elements())
            new = Counter(coalesce((new-old).elements(), candidate["vias"], shared))
        remove = old - new
        ids = []
        for key, row, info in items:
            if remove[row]:
                if info.get("locked") or info.get("groupId") or info.get("viaType", "NORMAL") != "NORMAL":
                    raise ValueError(f"Protected primitive {key}")
                ids.append(key)
                remove[row] -= 1
                changed.add(row[0])
        additions = list((new - old).elements())
        for row in additions:
            if (len(row) != len(FIELDS[kind]) or not row[0] or not all(math.isfinite(n) for n in row[1:])
                    or row[-1] <= 0 or (kind == "VIA" and row[-1] >= row[-2])
                    or (kind == "LINE" and row[2:4] == row[4:6])):
                raise ValueError(f"Invalid {kind} geometry")
            changed.add(row[0])
        patch[field] = dict(delete=ids, create=additions, count=len(items) - len(ids) + len(additions))
    if not changed or not changed <= set(allowed):
        raise ValueError(f"Empty or unexpected change set {changed - set(allowed)}")
    patch["nets"] = sorted(changed)
    return patch

def _document(source):
    """Extract the immutable document ID and component state for placement checks."""
    components, doc = {}, None
    for line in source.splitlines():
        header, sep, data = line.partition("||")
        if not sep:
            continue
        meta = json.loads(header)
        kind = meta.get("type")
        if kind == "DOCHEAD":
            info = json.loads(data.removesuffix("|"))
            if doc or info.get("docType") != "PCB":
                raise ValueError("Expected one PCB document")
            doc = info["uuid"]
        elif kind == "COMPONENT":
            if meta["id"] in components:
                raise ValueError("Duplicate component ID")
            components[meta["id"]] = json.loads(data.removesuffix("|"))
    if not doc:
        raise ValueError("Missing PCB document ID")
    return doc, components


def from_report(source, board_export, base, candidate, report):
    """Derive the net allowlist from accepted actions, never from the proposed tracks."""
    allowed = set()
    if report.get("accepted"):
        allowed.update(item["net"] for item in report.get("signals", ()))
    allowed.update(item["net"] for item in report.get("pruned", ()) if item.get("accepted"))
    allowed.update(item["net"] for item in report.get("feeds", ()) if item.get("accepted"))
    allowed.update(item["net"] for item in report.get("grounds", {}).get("actions", ()) if item.get("accepted"))
    for row in report.get("joint_escape", {}).get("actions", ()):
        if row.get("accepted"):
            allowed.update((row.get("paired") or {}).get("nets", ()))
    for item in report.get("fanouts", {}).get("actions", ()):
        if item.get("accepted"):
            allowed.add(item["net"])
            if item.get("neighbour"):
                allowed.add(item["neighbour"])
    for item in report.get("gap_repairs", ()):
        if item.get("accepted"):
            allowed.update(item["nets"])
    for row in report["pairs"]:
        if not row.get("selected"):
            continue
        allowed.update(row["nets"])
        if row["selected"] in ("joint", "controls", "route"):
            allowed.update(move["net"] for move in row[row["selected"]].get("moves", ()))
    doc, parts = _document(source)
    by_ref = {c["des"]: c for c in board_export["comps"]}
    if len(by_ref) != len(parts) or {c["id"] for c in by_ref.values()} != set(parts):
        raise ValueError("Component inventory differs from live source")
    for c in by_ref.values():
        info = parts[c["id"]]
        if (info["layerId"] != c["layer"] or abs((info["angle"]-c["rot"]+180) % 360-180) > .0001
                or math.hypot(info["x"]-c["x"], info["y"]-c["y"]) > .0001):
            raise ValueError(f"Source placement mismatch at {c['des']}")
    moves = []
    for row in [*report["shunts"], *report.get("passives", {}).get("actions", ()),
                *report.get("joint_escape", {}).get("actions", ())]:
        if not row.get("accepted"):
            continue
        c = by_ref[row["ref"]]
        info = parts[c["id"]]
        if info.get("locked") or info.get("groupId") or row["move"]["ref"] != c["des"]:
            raise ValueError(f"Protected or unexpected component {c['des']}")
        allowed.update(p["net"] for p in c["pins"])
        moves.append(dict(**row["move"], id=c["id"], before=row["before"]))
    return dict(plan(source, base, candidate, allowed), document=doc, moves=moves)


def _canonical(row):
    if len(row) == len(FIELDS["LINE"]):
        a, b = sorted((row[2:4], row[4:6]))
        return (row[0], row[1], *a, *b, row[6])
    return row


def _readback_delta(row, other):
    """Endpoint order can flip when the editor rounds an almost vertical trace."""
    def delta(candidate):
        return max(abs(a - b) for a, b in zip(row[1:], candidate[1:], strict=True))

    direct = delta(other)
    if len(row) != len(FIELDS["LINE"]) or direct <= .000050001:
        return direct
    reverse = (other[0], other[1], *other[4:6], *other[2:4], other[6])
    return min(direct, delta(reverse))


def _match(expected, observed):
    # Exact multiset subtraction avoids rounding ties at half a 0.0001 mil unit.
    # Ambiguous matches fail closed. Never reuse an observed primitive.
    left, right = Counter(map(_canonical, expected)), Counter(map(_canonical, observed))
    extra, worst = right-left, 0.
    for row in (left-right).elements():
        distances = [(_readback_delta(row, other), other)
                     for other, count in extra.items() if count and row[0] == other[0]]
        matches = [(d, other) for d, other in distances if d <= .000050001]
        if len(matches) != 1:
            raise ValueError(f"Missing or ambiguous readback for {row}")
        (delta, match), = matches
        extra[match] -= 1
        worst = max(worst, delta)
    if sum(extra.values()):
        raise ValueError("Extra copper in readback")
    return worst


def verify(source, patch, readback):
    """Verify actual component records and copper. DRC and pours require the native tool."""
    doc, parts = _document(source)
    other, observed = _document(readback)
    if doc != other or doc != patch["document"]:
        raise ValueError("Wrong readback PCB")
    if patch["before"] != fingerprint(source):
        raise ValueError("Source changed since patch creation")
    for m in patch["moves"]:
        parts[m["id"]].update(x=m["x"], y=m["y"], angle=m["rot"])
    if parts != observed:
        raise ValueError("Component readback differs from requested placement")
    result = dict(document=doc, components=len(parts), after=fingerprint(readback))
    actual = source_tracks(readback)
    for kind, items in source_tracks(source).items():
        field = "lines" if kind == "LINE" else "vias"
        removed = set(patch[field]["delete"])
        unchanged = [r for key, r, _ in items if key not in removed]
        expected = unchanged + list(map(tuple, patch[field]["create"]))
        delta = _match(expected, [r for _, r, _ in actual[kind]])
        result[field] = dict(count=len(expected), max_error_mil=delta)
    return result
