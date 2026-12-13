"""Conflict-directed translation of paired two-terminal series components."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import replace
from itertools import chain, pairwise
from pathlib import Path

from . import critical
from .control_maze import protected
from .coupled_maze import DIRS, terminals
from .dsn import _unit_scale, parse_sexpr, read_dsn
from .elbow_channel import elbow_frame
from .placement import transformed
from .refine import pair_nets
from .shunt import _envelopes, _moved, _pads
from .spacing import Shape, SpacingIndex
from .via_relief import inside


def translate_dsn(text, deltas):
    """Splice only numeric placement atoms. Keep library geometry and pin names intact."""
    if not deltas:
        return text
    root = critical._pcb(critical._tree(text))
    unit = root.kids("resolution") or root.kids("unit")
    if unit and unit[0].atoms()[1][0].lower() not in ("mil", "inch", "mm", "um", "cm"):
        raise ValueError("Unknown DSN placement units")
    scale = _unit_scale(parse_sexpr(text))
    changed = set()
    edits = []
    for placement in root.kids("placement"):
        for component in placement.kids("component"):
            for place in component.kids("place"):
                fields = place.atoms()
                ref = fields[1][0]
                if ref not in deltas:
                    continue
                if ref in changed or len(fields) < 6 or place.kids("lock_type") or place.kids("fixed"):
                    raise ValueError("Ambiguous or locked DSN placement " + ref)
                changed.add(ref)
                for (value, start, end), delta in zip(fields[2:4], deltas[ref]):
                    if delta:
                        edits.append(
                            (start, end, format(float(value) + delta / scale, ".12f").rstrip("0").rstrip("."))
                        )
    if changed != set(deltas):
        raise ValueError("Missing DSN component placement")
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def source_text(board):
    text = Path(board.source["dsn"]).read_text(encoding="utf-8-sig")
    return translate_dsn(text, board.source.get("layout_delta", {}))


def snapshot(board, raw):
    """Export moved components, their pins and boxes in the editor coordinate frame."""
    raw = deepcopy(raw)
    moved = board.source["layout_delta"]
    dsn = source_text(board)
    parsed = read_dsn(dsn)
    dx, dy = board.source["dsn_to_board_offset"]
    for ref, (sx, sy) in moved.items():
        part = board.comps[ref]
        entries = [c for c in raw["comps"] if c["des"] == ref]
        if len(entries) != 1 or entries[0].get("locked") or entries[0].get("groupId"):
            raise ValueError("Invalid editor component " + ref)
        c = entries[0]
        if math.dist((part.x, part.y), (c["x"] + sx, c["y"] + sy)) > 1e-6 or c["rot"] != part.rot:
            raise ValueError("Unexpected placement change")
        c.update(x=part.x, y=part.y)
        c["bbox"].update(zip(("minX", "minY", "maxX", "maxY"), part.bbox))
        for pin in c["pins"]:
            key = ref + "." + str(pin["n"])
            p = board.pad(key)
            records = [r for r in parsed["pins"] if r["ref"] + "." + r["pin"] == key]
            if len(records) != 1 or records[0]["net"] != p.net or pin["net"] != p.net:
                raise ValueError("DSN pin identity mismatch at " + key)
            row = records[0]
            if math.dist((row["x"] + dx, row["y"] + dy), (p.x, p.y)) > 0.1:
                raise ValueError("DSN position mismatch at " + key)
            pin.update(x=p.x, y=p.y)
    return raw, dsn


def infer_channels(board):
    """Follow two independent rails across matched R/C bridges, even if net names swap signs."""
    pairs = {d["name"]: d for d in board.diff_pairs}
    nets = board.nets()
    owner = {n: name for name, d in pairs.items() for n in pair_nets(d)}
    if len(owner) != 2 * len(board.diff_pairs):
        return []
    bridges = defaultdict(list)
    for c in board.comps.values():
        if len(c.pads) != 2 or not re.fullmatch(r"[CR][A-Za-z0-9_]+", c.ref, re.I):
            continue
        a, b = (p.net for p in c.pads)
        if a not in owner or b not in owner or owner[a] == owner[b]:
            continue
        if owner[a] > owner[b]:
            a, b = b, a
        bridges[owner[a], owner[b]].append((a, b))
    adj = defaultdict(dict)
    for (a, b), arms in bridges.items():
        if len(arms) != 2 or len({x for edge in arms for x in edge}) != 4:
            continue
        if any(len(nets[n]) != 2 for edge in arms for n in edge):
            continue
        adj[a][b] = dict(arms)
        adj[b][a] = {y: x for x, y in arms}
    seen = set()
    results = []
    for name in sorted(adj):
        if name in seen or len(adj[name]) != 1:
            continue
        path = []
        rail = []
        p, n = pair_nets(pairs[name])
        prev, node, net = None, name, n if n.endswith("+") and p.endswith("-") else p
        while node not in seen:
            seen.add(node)
            path.append(node)
            rail.append(net)
            others = set(adj[node]) - {prev}
            if len(others) != 1:
                break
            nxt = next(iter(others))
            net = adj[node][nxt][net]
            prev, node = node, nxt
        limits = [pairs[k].get("max_skew_mm") for k in path]
        if (
            len(path) > 1
            and len(adj[path[-1]]) == 1
            and all(type(v) in (float, int) and math.isfinite(v) and v >= 0 for v in limits)
        ):
            results.append(dict(name="/".join(path), positive_nets=rail, max_skew_mm=min(limits)))
    return results


def _groups(board, series, locked, locked_refs, *, allow_anchor=False):
    pairs = {n: d for d in board.diff_pairs for n in pair_nets(d)}
    fixed = set(locked) | protected(board)
    specs = board.source.get("spec", {})
    frozen = set(locked_refs) | set(specs.get("fixed", {}))
    nets = board.nets()
    for channel in series:
        for a, b in pairwise(channel["positive_nets"]):
            if a not in pairs or b not in pairs or pairs[a] == pairs[b]:
                continue
            left, right = pairs[a], pairs[b]
            if (set(pair_nets(left)) | set(pair_nets(right))) & fixed:
                continue
            try:
                terminals(board, left)
                terminals(board, right)
            except ValueError:
                continue
            refs = []
            for n, m in (
                (a, b),
                (next(k for k in pair_nets(left) if k != a), next(k for k in pair_nets(right) if k != b)),
            ):
                common = {p.comp for p in nets[n]} & {p.comp for p in nets[m]}
                if len(common) != 1:
                    break
                ref = next(iter(common))
                c = board.comps[ref]
                if (
                    (not allow_anchor and (ref in frozen or c.fixed))
                    or not re.fullmatch(r"[RC][A-Za-z0-9_]+", ref, re.I)
                    or len(c.pads) != 2
                    or {p.net for p in c.pads} != {n, m}
                    or any(p.through or not p.geometry_exact_on(c.side) for p in c.pads)
                ):
                    break
                refs.append(ref)
            if len(set(refs)) == 2 and board.comps[refs[0]].side == board.comps[refs[1]].side:
                yield channel["name"], tuple(sorted(refs)), (left, right)


def _box(part):
    x, y, u, v = part.bbox
    return [Shape(part.ref, part.side, ((x, y), (u, y), (u, v), (x, v)), 0, part.ref)]


def indices(board, refs, names):
    envelopes = _envelopes(board) if board.source.get("dsn") else {r: _box(c) for r, c in board.comps.items()}
    other = {r: c for r, c in board.comps.items() if r not in refs}
    copper = SpacingIndex(replace(board, comps=other), names)
    bodies = SpacingIndex(replace(board, comps={}, segs=[], vias=[]))
    for r in other:
        for obj in envelopes[r]:
            bodies.add(obj)
    return envelopes, copper, bodies


def translated(board, refs, delta, space):
    """Translate the entire group rigidly. Both sides of each part are rerouted."""
    envelopes, copper, bodies = space
    dx, dy = delta
    changes = []
    comps = board.comps.copy()
    for r in refs:
        c = board.comps[r]
        if c.fixed:
            raise ValueError("Fixed component")
        for obj in envelopes[r]:
            moved = _moved(obj, c, dx, dy, 0)
            if not inside(board, moved) or bodies.blocker(moved, 8.0):
                raise ValueError("Package clearance")
        part = transformed(c, x=c.x + dx, y=c.y + dy)
        for pad in _pads(part):
            # Same-net pads and drills still need physical separation here.
            if not inside(board, pad) or copper.blocker(
                replace(pad, net=""), board.rules.clearance_of(pad.net)
            ):
                raise ValueError("Pad clearance")
        comps[r] = part
        changes.append(
            dict(
                ref=r, before=dict(x=c.x, y=c.y, rot=c.rot), move=dict(ref=r, x=part.x, y=part.y, rot=part.rot)
            )
        )
    return replace(
        board, comps=comps, source=dict(board.source, layout_delta=dict.fromkeys(refs, delta))
    ), changes


def _directions(board, duo, failed):
    for d in duo:
        if d["name"] != failed:
            continue
        try:
            f = elbow_frame(board, d)
        except ValueError:
            continue
        yield f.forward
        yield f.side
        yield tuple(-x for x in f.side)
        yield tuple(-x for x in f.forward)
    yield from DIRS


def relocate(board, offsets, names):
    """Apply separate rigid translations simultaneously in the original coordinate frame.

    All old bodies of moved components are absent from the index. Add each
    new body and its actual copper before checking the next one.
    """
    if not offsets or board.source.get("layout_delta"):
        raise ValueError("Expected one transaction on the source placement")
    space = indices(board, offsets, names)
    envelopes, copper, bodies = space
    changes = []
    comps = dict(board.comps)
    for ref, delta in offsets.items():
        if ref not in board.comps or any(
            p.through or not p.geometry_exact_on(board.comps[ref].side) for p in board.comps[ref].pads
        ):
            raise ValueError("Expected exact surface pads for " + ref)
        if not math.isfinite(math.hypot(*delta)) or not any(delta):
            raise ValueError("Expected finite, nonzero displacement")
        relocated, step = translated(board, (ref,), delta, space)
        comps[ref] = relocated.comps[ref]
        changes.extend(step)
        for obj in envelopes[ref]:
            bodies.add(_moved(obj, board.comps[ref], *delta, 0))
        for pad in _pads(comps[ref]):
            copper.add(pad)
    return replace(board, comps=comps, source=dict(board.source, layout_delta=dict(offsets))), changes


def _blocked_channels(attempts, by_name):
    """Trace a later failure back through a route that exhausted its preferred exit.

    Count only observed copper from a previously routed pair. A pad, a static
    plane or another unattempted pair cannot authorize a bridge translation.
    """
    owners = {n: name for name, d in by_name.items() for n in pair_nets(d)}
    candidates = []
    for trial in attempts:
        if trial["signal_failures"] or len(trial["searches"]) < 2:
            continue
        *prefix, failed = trial["searches"]
        blockers = Counter(failed.get("routing_obstacles", {}))
        for field in ("reverse_routing_obstacles", "crossover_obstacles"):
            blockers.update(failed.get(field, {}))
        earlier = set()
        for route in prefix:
            name = route["name"]
            direct = sum(blockers[n] for n in pair_nets(by_name[name]))
            tried_exit = route.get("channel_stats", {}).get("exit_sites")
            # A successful crossover may also have displaced another channel.
            # Count only upstream nets seen by both the exit and the crossing search.
            crossed = route.get("proposals") and route.get("crossover_stats", {}).get("exchanges")
            if direct and (tried_exit or crossed):
                counts = Counter()
                for net, count in route.get("channel_obstacles", ()):
                    if owners.get(net) in earlier and (
                        tried_exit or route.get("crossover_obstacles", {}).get(net)
                    ):
                        counts[owners[net]] += count
                # A crossing search may go straight to the reversed row
                # without trying a paired channel. Require the failed route
                # to have also hit that same upstream copper in this case.
                if crossed and not route.get("channel_obstacles"):
                    for net, count in route.get("crossover_obstacles", {}).items():
                        if owners.get(net) in earlier and blockers[net]:
                            counts[owners[net]] += min(count, blockers[net])
                if counts:
                    blocker, hits = counts.most_common(1)[0]
                    info = dict(blocker=blocker, via_pair=name, upstream_hits=hits, downstream_hits=direct)
                    candidates.append((hits * direct, trial, info))
            earlier.add(name)
    for _, trial, info in sorted(candidates, key=lambda row: -row[0]):
        yield trial, info


def alternatives(board, series, attempts, locked, locked_refs, radius, log):
    """Use failed searches to choose a bridge and the neighbouring nets to release."""
    groups = list(_groups(board, series, locked, locked_refs))
    if not groups:
        return
    by_name = {d["name"]: d for d in board.diff_pairs}
    seen = set()
    proposals = {}
    # Repeated backtracks do not indicate progress. Preserve the largest
    # number of complete pairs and prefer the deepest distinct prefix.
    ranked = sorted(attempts, key=lambda a: (len(a["released"]), -len({s["name"] for s in a["searches"]})))
    for trial, conflict in chain(((a, None) for a in ranked), _blocked_channels(ranked, by_name)):
        if not trial["searches"] or trial["signal_failures"]:
            continue
        failure = trial["searches"][-1]
        failed = failure["name"]
        hits = Counter(dict(failure.get("obstacles", ())))
        hits.update(dict(failure.get("channel_obstacles", ())))
        for name, refs, duo in groups:
            adjacent = {d["name"] for d in duo}
            evidence = sum(hits[p.key] for r in refs for p in board.comps[r].pads)
            target = conflict["blocker"] if conflict else failed
            if target not in adjacent and (conflict or not evidence):
                continue
            release = sorted(set(trial["released"]) | adjacent)
            freeing = set(release) | {s["name"] for s in trial["searches"]}
            names = {n for code in freeing for n in pair_nets(by_name[code])}
            # Rank observed conflicts ahead of an unsupported guess that the
            # failing pair's own bridge should move. Try one displacement per
            # distinct bridge before spending the entire budget on a single one.
            priority = 0 if evidence else 1 if conflict else 2
            channel_key = refs, tuple(release)
            if channel_key in proposals and proposals[channel_key][0] <= priority:
                continue
            proposals[channel_key] = (
                priority,
                name,
                refs,
                release,
                failed,
                evidence,
                conflict,
                names,
                duo,
                target,
            )

    def variants(entry):
        _, name, refs, release, failed, evidence, conflict, names, duo, target = entry
        space = indices(board, refs, names)
        directions = list(dict.fromkeys(_directions(board, duo, target)))
        for direction in directions:
            for fraction in (1 / 3, 2 / 3, 1):
                shift = tuple(math.trunc(x * radius * fraction / math.hypot(*direction)) for x in direction)
                key = refs, shift, tuple(release)
                if not any(shift) or key in seen:
                    continue
                seen.add(key)
                try:
                    variant, changes = translated(board, refs, shift, space)
                except ValueError as e:
                    log[str(e)] += 1
                    continue
                yield (
                    variant,
                    changes,
                    release,
                    dict(
                        channel=name,
                        failed=failed,
                        pad_conflicts=evidence,
                        refs=refs,
                        delta_mil=shift,
                        conflict_chain=conflict,
                    ),
                )

    pending = [variants(item) for item in sorted(proposals.values(), key=lambda item: item[0])]
    while pending:
        for stream in pending.copy():
            item = next(stream, None)
            if item is None:
                pending.remove(stream)
            else:
                yield item
