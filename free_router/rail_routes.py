"""Build local bypass connections and merge their via sites into a supply tree."""

from __future__ import annotations

import math
import re
from dataclasses import replace
from itertools import combinations

from . import signal_maze as sm
from .branch_route import safe_drills
from .control_maze import protected
from .model import Seg
from .semantic import _is_cap, gnd_nets, power_nets
from .spacing import SpacingIndex, separation, trace
from .via_relief import hole, inside


def infer(board, names, locked):
    """A discrete inductor output with local bulk capacitors and assigned opposite-face bypasses."""
    if not names:
        return {}
    spec = board.source.get("spec", {})
    analysis = spec.get("analysis") or {}
    owners = analysis.get("decap_owner", {})
    rules = spec.get("net_rules", {})
    fixed = set(locked) | protected(board) | set(board.planes)
    fixed.update(s.net for s in board.segs + board.vias)
    fixed.update(d[k] for d in board.diff_pairs for k in ("p", "n"))
    pins = board.nets()
    ground = gnd_nets(board)
    plan = {}
    for name in sorted((set(names) & power_nets(board)) - fixed):
        pads = pins.get(name, ())
        cfg = rules.get(name, {})
        if (
            not cfg.get("width")
            or not cfg.get("clearance")
            or any(re.search(rx, name, re.I) for rx in analysis.get("si_critical") or ())
        ):
            continue
        if len(pads) < 7 or len({p.key for p in pads}) != len(pads) or any(p.through for p in pads):
            continue
        width, gap, layers = sm.rules(board, name)
        if not {"Top", "Bottom"} < set(layers) or any(sum(p.on(k) for k in layers) != 1 for p in pads):
            continue
        inds = [p for p in pads if p.comp.upper().startswith("L") and board.comps[p.comp].is_two_pin]
        if len(inds) != 1:
            continue
        root = inds[0]
        grounded = [
            p
            for p in pads
            if _is_cap(board.comps[p.comp]) and any(q.net in ground for q in board.comps[p.comp].pads)
        ]
        mapping = {p.key: owners.get(p.comp) for p in grounded if p.comp in owners}
        by_key = {p.key: p for p in pads}
        if len(mapping) < 2:
            continue
        if any(
            k not in by_key or not board.comps[by_key[k].comp].is_ic or by_key[k].layers == by_key[c].layers
            for c, k in mapping.items()
        ):
            continue
        bank = [
            p.key
            for p in grounded
            if p.key not in mapping
            and p.layers == root.layers
            and math.dist(sm._xy(p), sm._xy(root)) <= 3 * max(root.w, root.h)
        ]
        if not bank or len(grounded) != len(bank) + len(mapping):
            continue
        widths = cfg.get("pin_escape_widths", {})
        if any(
            k not in by_key
            or not board.comps[by_key[k].comp].is_ic
            or type(w) not in (float, int)
            or not 0 < w <= width
            or w < spec.get("min_width", 0)
            for k, w in widths.items()
        ):
            continue
        if any(
            p.key not in mapping.values()
            and p.key not in widths
            and p not in grounded
            and p != root
            and not board.comps[p.comp].is_two_pin
            for p in pads
        ):
            continue
        plan[name] = dict(source=root.key, bank=bank, bypasses=mapping, pin_escape_widths=widths)
    return plan


def _tails(start, end, name, layer, width):
    for points in (sm.dogleg(start, end), sm.dogleg(end, start)[::-1]):
        yield sm._lines(name, layer, width, points)


def _bank(tree, root, caps):
    face = next(k for k in tree.layers if root.on(k))
    wide = max(tree.width, 10 * int(min(root.w, root.h) / 10))
    for width in dict.fromkeys((wide, tree.width)):
        group = []
        for cap in caps:
            for lines in _tails(sm._xy(root), sm._xy(cap), tree.name, face, width):
                if all(tree.clear(trace(s)) for s in lines):
                    group.extend(lines)
                    break
            else:
                break
        else:
            return group
    raise ValueError("No clear inductor to reservoir connection")


def _local(tree, launch, caps, limit, branch_width):
    name = tree.name
    options = []
    for pt, first, v in sm._escapes(tree, launch, limit, tree.width / 2):
        lines = list(first)
        penalty = 0.0
        for cap in caps:
            face = next(k for k in tree.layers if cap.on(k))
            width = max(branch_width, 5 * int(min(cap.w, cap.h) / 10))
            tails = []
            for w in dict.fromkeys((width, branch_width)):
                for last in _tails(pt, sm._xy(cap), name, face, w):
                    if tree.log["checks"] + len(last) > tree.budget:
                        break
                    if all(tree.clear(trace(s)) for s in last):
                        tails.append((5 * len(last) + (0 if w == width else 12), last))
            if not tails:
                break
            cost, tail = min(tails, key=lambda item: item[0])
            lines.extend(tail)
            penalty += cost
        else:
            length = sum(s.length for s in lines)
            comp = tree.board.comps[launch.comp]
            inward = (launch.x - comp.x) * (pt[0] - launch.x) + (launch.y - comp.y) * (pt[1] - launch.y) < 0
            # Unassigned power pins on a fine pitch package should leave the
            # outer channel for signals when a legal escape under the IC exists.
            if not caps and not inward:
                penalty += max(tree.size[0] * 3, branch_width * 2)
            options.append((length + 5 * len(first) + penalty, lines, v))
    if not options:
        raise ValueError("No legal bypass launch at " + launch.key)
    return min(options, key=lambda option: option[0])[1:]


def reserve(board, plan, anchors, size):
    """Protect the exit from a supply pad squeezed between two pair legs."""
    if not plan or not size:
        return board
    pairs = {d[leg] for d in board.diff_pairs for leg in ("p", "n")}
    areas = list(board.source.get("keepouts", ()))
    for name, top in plan.items():
        width, gap, layers = sm.rules(board, name)
        for pin in dict.fromkeys(list(top["bypasses"].values()) + list(top["pin_escape_widths"])):
            ref = board.pad(pin).comp
            p = next(p for p in anchors[ref].pads if p.key == pin)
            near = sorted(
                ((math.dist(sm._xy(q), sm._xy(p)), q.key, q) for q in anchors[ref].pads if q.key != pin),
                key=lambda row: row[:2],
            )
            if len(near) < 2 or not all(row[2].net in pairs for row in near[:2]):
                continue
            (pitch, _, a), (next_pitch, _, b) = near[:2]
            if pitch <= 0 or next_pitch > pitch * 1.1 or math.dist(sm._xy(a), sm._xy(b)) < 1.98 * pitch:
                continue
            dx, dy = b.y - a.y, a.x - b.x
            scale = 3.6 * pitch / math.hypot(dx, dy)
            if dx * (p.x - anchors[ref].x) + dy * (p.y - anchors[ref].y) < 0:
                scale = -scale
            point = sm._round((p.x + dx * scale, p.y + dy * scale))
            areas.append(
                dict(
                    owner=pin,
                    layer=next(k for k in layers if p.on(k)),
                    points=(sm._xy(p), point),
                    radius=top["pin_escape_widths"].get(pin, width) / 2,
                    kind="Track",
                    exact=True,
                )
            )
            areas.append(
                dict(owner=pin, layer="*", points=(point,), radius=size[0] / 2, kind="Via", exact=True)
            )
    return replace(board, source=dict(board.source, keepouts=areas))


def prepare(board, plan, anchors, z, size, via_limit, budget, report):
    if not plan:
        return board, {}
    if not size or not via_limit:
        raise ValueError("Supply tree needs legal through vias")
    nets = replace(board, comps=anchors).nets()
    groups = {}
    for name, top in plan.items():
        log = sm._record(name)
        log.update(rail=top, round=0, reserved=True, sites={}, joins=[])
        report["signal_searches"].append(log)
        index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
        tree = sm.SignalTree(board, name, index, size, 1, log, budget, z)
        by_key = {p.key: p for p in nets[name]}
        tree.lines = _bank(tree, by_key[top["source"]], [by_key[k] for k in top["bank"]])
        trunk_width = tree.width
        loads = dict.fromkeys(list(top["bypasses"].values()) + list(top["pin_escape_widths"]))
        for owner in loads:
            caps = [by_key[c] for c, k in top["bypasses"].items() if k == owner]
            tree.width = top["pin_escape_widths"].get(owner, trunk_width)
            lines, v = _local(tree, by_key[owner], caps, min(budget, log["checks"] + 2600), trunk_width)
            tree.lines.extend(lines)
            tree.vias.append(v)
            log["sites"][owner] = (v.x, v.y)
        board = replace(board, segs=board.segs + tree.lines, vias=board.vias + tree.vias)
        if board.source.get("hole_gap_mil"):
            safe_drills(board, tree.vias)
        groups[name] = dict(log=log, pins=by_key, prepared_checks=log["checks"])
    return board, groups


def _join(tree, start, goals, limit):
    previous = tree.budget
    tree.budget = limit
    try:
        step = max(tree.width, tree.gap)
        remaining = limit - tree.log["checks"]
        return tree.connect(start, goals, step, tree.log["checks"] + remaining // 2) or tree.connect(
            start, goals, round(step * 0.7, 5), limit
        )
    except ValueError as error:
        if "budget" not in str(error):
            raise
        return False
    finally:
        tree.budget = previous


def _merge(tree, top, pins):
    log = tree.log
    anchors = log["sites"]
    inner = [k for k in tree.layers if k not in ("Top", "Bottom")]
    # Use the inner-layer annuli as terminals. The outer pad-to-capacitor links stay intact.
    root = pins[top["source"]]
    first = min(anchors, key=lambda n: sm._distance(anchors[n], sm._xy(root)))
    connected = {first}
    while len(connected) < len(anchors):
        todo = sorted(
            set(anchors) - connected,
            key=lambda n: (min(sm._distance(anchors[n], anchors[k]) for k in connected), n),
        )
        goals = {k: sorted(anchors[pin] for pin in connected) for k in inner}
        for n in todo:
            x, y = anchors[n]
            start = replace(pins[n], x=x, y=y, layers=frozenset(inner))
            tree.via_limit = 0
            if _join(tree, start, goals, min(tree.budget, log["checks"] + 12000)):
                connected.add(n)
                log["joins"].append(n)
                break
        else:
            raise ValueError("Disconnected internal supply tree " + str(todo))
    return connected


def _parallel(tree, center):
    """Four lands must fit completely inside both of the existing copper end disks."""
    b = tree.board
    if b.source.get("supply_array") != 4 or not b.source.get("hole_gap_mil"):
        return
    pt = center.x, center.y
    ends = [s for s in tree.lines if pt in sm._ends(s)]
    if len(ends) != 2 or ends[0].layer == ends[1].layer:
        return
    pitch = math.ceil(
        max(
            center.d + max(tree.gap, tree.index.gaps.get(("Via", "Via"), 0)),
            center.drill + b.source["hole_gap_mil"],
        )
    )
    if min(s.w for s in ends) < math.sqrt(2) * pitch + center.d + 1e-6:
        return
    others = [v for v in tree.vias if v != center]
    group = [
        replace(center, x=center.x + dx * pitch / 2, y=center.y + dy * pitch / 2)
        for dx in (-1, 1)
        for dy in (-1, 1)
    ]
    for v in group:
        obj = hole(v)
        if not inside(b, obj) or tree.index.blocker(obj, tree.gap):
            return
        if any(separation(p, obj) <= 1e-7 for p in tree.pads):
            return
        if any(math.dist((v.x, v.y), (w.x, w.y)) < pitch for w in others):
            return
        if any(separation(obj, trace(s)) <= 1e-7 for s in tree.lines if s not in ends):
            return
    try:
        safe_drills(replace(b, vias=b.vias + others + group), group)
    except ValueError:
        return
    # Terminate both layers explicitly at every barrel for importers that
    # need centreline contacts. Nothing may protrude from the original land.
    width = sm.rules(b, tree.name)[0]
    if min(s.w for s in ends) < math.sqrt(2) * pitch + width + 1e-6:
        return
    for s in ends:
        far = next(p for p in sm._ends(s) if p != pt)
        for v in group:
            dest = v.x, v.y
            if abs(math.dist(far, dest) + math.dist(dest, pt) - s.length) < 1e-7:
                # Split a collinear run instead of duplicating it.
                i = tree.lines.index(s)
                tree.lines[i : i + 1] = [replace(s, x2=v.x, y2=v.y), replace(s, x1=v.x, y1=v.y)]
            else:
                tree.lines.append(Seg(tree.name, s.layer, *pt, *dest, width))
    tree.vias = others + group
    tree.log["parallel"] = dict(
        center=pt, pitch_mil=pitch, layers=[s.layer for s in ends], holes=[(v.x, v.y) for v in group]
    )


def complete(board, plan, groups, z, size, via_limit, budget, verify):
    results = []
    for name, top in plan.items():
        log = groups[name]["log"]
        pins = groups[name]["pins"]
        # A different differential route can revisit the same prepared fan.
        # Never carry the previous candidate's taps or array into this one.
        log.update(checks=groups[name]["prepared_checks"], joins=[])
        for field in ("source_width_mil", "parallel", "widen", "links", "promotions"):
            log.pop(field, None)
        base = replace(
            board, segs=[s for s in board.segs if s.net != name], vias=[v for v in board.vias if v.net != name]
        )
        index = SpacingIndex(base, octagonal_tracks=True, octagonal_vias=True)
        tree = sm.SignalTree(base, name, index, size, via_limit, log, budget, z)
        tree.lines = [s for s in board.segs if s.net == name]
        tree.vias = [v for v in board.vias if v.net == name]
        connected = _merge(tree, top, pins)
        tree.via_limit = via_limit
        connected.update(top["bypasses"])
        bank = {top["source"], *top["bank"]}
        # Do not let the source branch stop on the not-yet-connected reservoir.
        source_face = next(k for k in tree.layers if pins[top["source"]].on(k))
        reserve = [
            s
            for s in tree.lines
            if s.layer == source_face and any(pt in sm._ends(s) for q in bank for pt in (sm._xy(pins[q]),))
        ]
        tree.lines = [s for s in tree.lines if s not in reserve]
        goals = tree.targets([pins[k] for k in sorted(connected)])
        # A source must reach the load bus. Surface pads in a crowded fanout
        # make tempting but expensive goals when an inner annulus is clear.
        core = {k: sorted(log["sites"].values()) for k in tree.layers if k not in ("Top", "Bottom")}
        prior = len(tree.vias)
        first_line = len(tree.lines)
        for destinations in (core, goals):
            for k in sorted(
                bank, key=lambda k: (min(sm._distance(sm._xy(pins[k]), p) for p in log["sites"].values()), k)
            ):
                if _join(tree, pins[k], destinations, min(tree.budget, log["checks"] + 18000)):
                    log["source_width_mil"] = tree.width
                    log["joins"].append(k)
                    break
            else:
                continue
            break
        else:
            raise ValueError("Disconnected supply source")
        source_holes = tree.vias[prior:]
        groups[name]["source_route"] = (pins[k], tree.lines[first_line:], source_holes)
        tree.lines.extend(reserve)
        connected.update(bank)
        while len(connected) < len(pins):
            todo = sorted(
                set(pins) - connected,
                key=lambda n: (min(sm._distance(sm._xy(pins[n]), sm._xy(pins[k])) for k in connected), n),
            )
            goals = tree.targets([pins[k] for k in sorted(connected)])
            for k in todo:
                snapshot = list(tree.lines), list(tree.vias)
                if _join(tree, pins[k], goals, min(tree.budget, log["checks"] + 12000)):
                    # A bend beside a pending pad can leave no room for a
                    # legal T. Roll back just this branch and route the pad
                    # first. Keep the original if that alternative fails.
                    bends = [
                        (s.layer, pt, s.w) for s in tree.lines if s not in snapshot[0] for pt in sm._ends(s)
                    ]
                    for other in todo:
                        if k == other or not any(
                            pins[other].on(face) and math.dist(sm._xy(pins[other]), pt) < width
                            for face, pt, width in bends
                        ):
                            continue
                        chosen = tree.lines, tree.vias
                        tree.lines, tree.vias = snapshot
                        if _join(tree, pins[other], goals, min(tree.budget, log["checks"] + 12000)):
                            log.setdefault("promotions", []).append(dict(first=other, deferred=k))
                            k = other
                            break
                        tree.lines, tree.vias = chosen
                    connected.add(k)
                    log["joins"].append(k)
                    break
            else:
                raise ValueError("Disconnected supply leaves " + str(todo))
        lines, vias = tree.lines, tree.vias
        verify(replace(base, segs=lines, vias=vias), {name}, branched=True)
        if any(
            index.blocker(obj, tree.gap) or not inside(base, obj)
            for obj in [*map(trace, lines), *map(hole, vias)]
        ):
            raise ValueError("Supply clearance")
        board = replace(base, segs=base.segs + lines, vias=base.vias + vias)
        paths = sm._paths(base, board, name, z, 0.0)
        results.append(
            dict(
                net=name,
                rail=top,
                paths=paths,
                width_mil=tree.width,
                lines=len(lines),
                vias=len(vias),
                length_mm=sum(s.length for s in lines) * 0.0254,
            )
        )
    return board, results


def _slide_source(tree, pin, prior, via, keep, retained):
    """Move a layer transition along a straight feed, leaving the trunk in place."""
    if tree.board.source.get("supply_array") != 4:
        return
    center = sm._xy(via)
    # A collinear shift preserves the two-dimensional length and barrel count.
    # Only the source-side segment may grow. Stop the wide inner run before
    # the next bend or foreign copper. Never reduce an existing width.
    near = [s for s in prior if center in sm._ends(s)]
    if len(near) != 2:
        return
    a, b = near
    if (
        a.layer == b.layer
        or not pin.on(a.layer)
        or sm._ends(a) != (sm._xy(pin), center)
        or sm._ends(b)[0] != center
    ):
        return
    if tree.width <= max(a.w, b.w) or a.length <= 0 or b.length <= 0:
        return
    ux, uy = (b.x2 - b.x1) / b.length, (b.y2 - b.y1) / b.length
    if abs(ux * (a.x2 - a.x1) + uy * (a.y2 - a.y1) - a.length) > 1e-6:
        return

    def along(distance):
        return sm._round((via.x + ux * distance, via.y + uy * distance))

    # A split must remain on the original line, including after rounding.
    residue = [s for s in prior if s not in near]
    for delta in range(0, math.ceil(min(2 * via.d, b.length - tree.width / 2))):
        x, y = along(delta)
        front = replace(a, x2=x, y2=y, w=tree.width)
        if tree.log["checks"] + 2 >= tree.budget or not tree.clear(trace(front)):
            break
        high = math.floor(b.length - b.w - delta)
        low = math.ceil(tree.width / 2)
        best = None
        while low <= high and tree.log["checks"] < tree.budget:
            length = (low + high) // 2
            u, v = along(delta + length)
            wide = replace(b, x1=x, y1=y, x2=u, y2=v, w=tree.width)
            if tree.clear(trace(wide)):
                best = wide
                low = length + 1
            else:
                high = length - 1
        if best is None:
            continue
        tail = replace(b, x1=best.x2, y1=best.y2)
        if abs(front.length + best.length + tail.length - a.length - b.length) > 1e-7:
            continue
        tree.lines = keep + [front, best, tail] + residue
        tree.vias = retained + [replace(via, x=x, y=y)]
        tree.log.pop("parallel", None)
        yield dict(
            shift_mil=math.hypot(x - via.x, y - via.y),
            wide_length_mm=(front.length + best.length) * 0.0254,
            trunk_mil=b.w,
        )


def _wider_sources(base, name, index, size, budget, z, factor, group, keep, retained):
    pin, prior, holes = group["source_route"]
    log = group["log"]
    # Ignore the existing surface fan at the origin for the first step.
    # The complete candidate is rechecked with that fan restored.
    endpoint = sm._xy(pin)
    active = [s for s in keep if endpoint not in sm._ends(s)]
    for scale in range(factor, 1, -1):
        search = sm._record(name)
        tree = sm.SignalTree(base, name, index, size, 1, search, min(budget - log["checks"], 16000), z)
        if tree.budget <= 0:
            return
        tree.width *= scale
        tree.lines = active.copy()
        tree.vias = retained.copy()
        goals = {k: sorted(log["sites"].values()) for k in tree.layers if k not in ("Top", "Bottom")}
        ok = _join(tree, pin, goals, tree.budget)
        log["checks"] += search["checks"]
        if ok and len(tree.vias) == len(retained) + 1:
            tree.lines = keep + tree.lines[len(active) :]
            yield tree, {}
    tree = sm.SignalTree(base, name, index, size, 1, sm._record(name), min(budget - log["checks"], 16000), z)
    tree.width *= factor
    before = 0
    for details in _slide_source(tree, pin, prior, holes[0], keep, retained):
        log["checks"] += tree.log["checks"] - before
        before = tree.log["checks"]
        yield tree, details
    log["checks"] += tree.log["checks"] - before


def widen(board, results, groups, z, size, via_limit, budget, growth, verify):
    """Reroute only a supply source after all other nets have found their corridors."""
    for i, row in enumerate(results):
        name = row["net"]
        top = row["rail"]
        factor = min(3, math.isqrt(len(top["pin_escape_widths"])))
        if factor < 2 or not size or not via_limit:
            continue
        group = groups[name]
        pin, prior, holes = group["source_route"]
        if len(holes) != 1:
            continue
        log = group["log"]
        base = replace(
            board, segs=[s for s in board.segs if s.net != name], vias=[v for v in board.vias if v.net != name]
        )
        index = SpacingIndex(base, octagonal_tracks=True, octagonal_vias=True)
        keep = [s for s in board.segs if s.net == name and s not in prior]
        retained = [v for v in board.vias if v.net == name and v not in holes]
        event = dict(accepted=False)
        log["widen"] = event
        for tree, details in _wider_sources(base, name, index, size, budget, z, factor, group, keep, retained):
            lines, search = tree.lines, tree.log
            try:
                verify(replace(base, segs=lines, vias=tree.vias), {name}, branched=True)
                _parallel(tree, tree.vias[-1])
                if details and not search.get("parallel"):
                    continue
                vias = tree.vias
                if any(
                    index.blocker(obj, tree.gap) or not inside(base, obj)
                    for obj in [*map(trace, lines), *map(hole, vias)]
                ):
                    raise ValueError("Wider source clearance")
                trial = replace(base, segs=base.segs + lines, vias=base.vias + vias)
                if base.source.get("hole_gap_mil"):
                    safe_drills(trial, vias)
                paths = sm._paths(base, trial, name, z, 0.0)
                length = sum(s.length for s in lines) * 0.0254
                if length > row["length_mm"] * (1 + growth) + 1e-7 or any(
                    p["mm"] > q["mm"] + min(1.0, growth * q["mm"]) + 1e-7 for p, q in zip(paths, row["paths"])
                ):
                    raise ValueError("Wider source detour")
            except ValueError as exc:
                event.setdefault("rejected", []).append(str(exc))
                continue
            if search.get("parallel"):
                log["parallel"] = search["parallel"]
            log["source_width_mil"] = tree.width
            event.update(
                accepted=True,
                pin=pin.key,
                from_mil=row["width_mil"],
                to_mil=tree.width,
                extra_mm=length - row["length_mm"],
                **details,
            )
            results[i] = dict(row, paths=paths, lines=len(lines), vias=len(vias), length_mm=length)
            board = trial
            break
    return board, results


def _touches_only_ends(board, name, lines):
    """An extra supply link may join its two existing via nodes, nowhere else."""
    for s in lines:
        for old in board.segs:
            if old.layer != s.layer or old.net != name or separation(trace(s), trace(old)) > 1e-7:
                continue
            common = set(sm._ends(s)) & set(sm._ends(old))
            if len(common) != 1:
                return False
            pt = next(iter(common))
            a, b = [next(p for p in sm._ends(t) if p != pt) for t in (s, old)]
            if (a[0] - pt[0]) * (b[0] - pt[0]) + (a[1] - pt[1]) * (b[1] - pt[1]) > 1e-6:
                return False
        for via in board.vias:
            if (
                via.net == name
                and (via.x, via.y) not in sm._ends(s)
                and separation(trace(s), hole(via)) <= 1e-7
            ):
                return False
    return True


def reinforce(board, results, groups, z, budget):
    """Close high-detour loops on a power bus, without drilling or changing pad launches."""
    for i, row in enumerate(results):
        name = row["net"]
        log = groups[name]["log"]
        sites = log["sites"]
        if len(sites) < 3:
            continue
        width, gap, layers = sm.rules(board, name)
        index = SpacingIndex(board, octagonal_tracks=True, octagonal_vias=True)
        # Limit added copper to a tenth of the existing tree. No signal nets
        # are eligible and no earlier routed obstacle is moved.
        remaining = 0.1 * row["length_mm"]
        log["links"] = []
        for _ in range(2):
            lengths = {frozenset(p["terminals"]): p["mm"] for p in row["paths"]}
            ranking = []
            for a, b in combinations(sites, 2):
                added = sm._distance(sites[a], sites[b]) * 0.0254
                old = lengths[frozenset((a, b))]
                if added > 0 and added <= remaining and old > 2.5 * added:
                    ranking.append((old / added, a, b, old, added))
            choice = None
            for _, a, b, old, added in sorted(ranking, reverse=True):
                for layer in layers:
                    if layer in ("Top", "Bottom"):
                        continue
                    for lines in _tails(sites[a], sites[b], name, layer, width):
                        if log["checks"] + len(lines) > budget:
                            break
                        log["checks"] += len(lines)
                        if any(index.blocker(trace(s), gap) or not inside(board, trace(s)) for s in lines):
                            continue
                        if not _touches_only_ends(board, name, lines):
                            continue
                        trial = replace(board, segs=board.segs + lines)
                        base = replace(
                            board,
                            segs=[s for s in board.segs if s.net != name],
                            vias=[v for v in board.vias if v.net != name],
                        )
                        paths = sm._paths(base, trial, name, z, 0.0)
                        new = next(p["mm"] for p in paths if set(p["terminals"]) == {a, b})
                        if old - new <= added or any(
                            p["mm"] > lengths[frozenset(p["terminals"])] + 1e-7 for p in paths
                        ):
                            continue
                        choice = trial, paths, lines, new
                        break
                    if choice:
                        break
                if choice:
                    break
            if not choice:
                break
            board, paths, lines, new = choice
            log["links"].append(dict(pins=[a, b], layer=layer, before_mm=old, after_mm=new, added_mm=added))
            remaining -= added
            results[i] = row = dict(
                row, paths=paths, lines=row["lines"] + len(lines), length_mm=row["length_mm"] + added
            )
    return board, results
