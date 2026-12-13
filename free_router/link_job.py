"""Critical-link placement, constrained escape, residual routing and independent copper readback."""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from . import (
    bench,
    critical,
    crystal_route,
    explicit_graph,
    flat_layout,
    freeze,
    mirrored_link,
    pour_trim,
    via_contacts,
)
from .branch_route import safe_drills
from .bundle_job import tracks
from .copper import CopperGraph, connectivity_report
from .dsn import read_dsn
from .io_easyeda import find_inputs, load_board
from .refine_search import locked_dsn
from .si import run_si
from .spacing import Shape, explicit_copper, separation


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write(data if isinstance(data, str) else json.dumps(data, allow_nan=False, indent=2))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def raw_inputs(work):
    files = find_inputs(str(work))
    require(files["board"] and files["floorplan"], "Missing board or floorplan")
    raw = Path(files["board"]).with_name("route_raw.dsn")
    require(raw.is_file(), "An unprepared route_raw.dsn is required")
    return {
        k: Path(v).resolve()
        for k, v in dict(board=files["board"], floorplan=files["floorplan"], dsn=raw, sch=files["sch"]).items()
        if v
    }


def initial(files):
    b = load_board(
        str(files["board"]),
        None,
        str(files["floorplan"]),
        str(files["dsn"]),
        str(files["sch"]) if "sch" in files else None,
    )
    spec = b.source["spec"]
    # dsn_prep rewrites the editor's raw classes from the floorplan.
    # Use the same complete rule table when searching the critical link.
    rules = spec.get("net_rules", {})
    require(all(k in rules.get("default", {}) for k in ("width", "clearance")), "Missing default route rules")
    b.rules.per_net = {n: r for n, r in b.rules.per_net.items() if n in rules}
    require(
        not spec.get("prewires") and not spec.get("barrier"),
        "This pass needs an unseeded layout without barriers",
    )
    require(
        len(b.layers) >= 4
        and b.planes
        and not b.source["pad_geometry"]["unmatched"]
        and not b.source["pad_geometry"]["warnings"],
        "Need a multilayer design with bound pin shapes",
    )
    require(not b.segs and not b.vias and not b.arcs, "Unexpected initial copper")
    return b


def physical_library(raw, prepared):
    """Restore original mechanical hole diameters only. The inflated DSN is checked separately."""
    before, after = map(read_dsn, (raw, prepared))
    require(
        before["nets"] == after["nets"]
        and before["layers"] == after["layers"]
        and len(before["pins"]) == len(after["pins"]),
        "Netlist or layers changed during preparation",
    )
    grown = []
    for a, b in zip(before["pins"], after["pins"]):
        if a == b:
            continue
        require(
            not a["net"]
            and len(a["geometry"]) == len(before["layers"])
            and dict(a, geometry=b["geometry"]) == b
            and len(a["geometry"]) == len(b["geometry"]),
            "Unexpected prepared pin change",
        )
        for p, q in zip(a["geometry"], b["geometry"]):
            require(
                p.kind == "circle"
                and replace(p, radius=q.radius) == q
                and math.isclose(q.radius - p.radius, 6.5, abs_tol=1e-7),
                "Unsupported mechanical hole expansion",
            )
        grown.append(
            dict(
                pin=a["pin"],
                xy=[a["x"], a["y"]],
                radius_mil=a["geometry"][0].radius,
                guard_mil=b["geometry"][0].radius,
            )
        )

    def library(text):
        (lib,) = critical._pcb(critical._tree(text)).kids("library")
        return lib

    a, b = library(raw), library(prepared)
    real = prepared[: b.s] + raw[a.s : a.e] + prepared[b.e :]
    require(read_dsn(real)["pins"] == before["pins"], "Failed to restore physical pad dimensions")
    return real, grown


def check_rules(board, prepared):
    require(
        set(board.nets()) == set(prepared.nets())
        and board.layers == prepared.layers
        and all(
            getattr(board.rules, attr)(n) == getattr(prepared.rules, attr)(n)
            for n in board.nets()
            for attr in ("width_of", "clearance_of")
        ),
        "Prepared rules differ from the search model",
    )


def _prepare(directory, files, board, placed, link, plan, args, *, warm=None):
    raw, dsn = flat_layout.snapshot(board, read(files["board"]), plan["plans"], args.lock_ref)
    save(directory / "board.json", raw)
    save(directory / "placement.dsn", dsn)
    spec = dict(board.source["spec"], diff_pairs=placed.diff_pairs)
    save(directory / "floorplan.json", spec)
    save(directory / "critical.json", tracks(placed))
    save(directory / "placement.json", plan)
    with (directory / "prep.log").open("xb") as f:
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(args.dsn_prep),
                str(directory / "placement.dsn"),
                str(directory / "guard.dsn"),
                str(directory / "floorplan.json"),
            ],
            timeout=60,
            stdout=f,
            stderr=subprocess.STDOUT,
            check=True,
        )
    guard = (directory / "guard.dsn").read_text(encoding="utf8")
    real, grown = physical_library(dsn, guard)
    # Read DSN classes without a floorplan overlay, so a stale prepared class cannot be masked.
    check_rules(board, load_board(str(directory / "board.json"), None, None, str(directory / "guard.dsn")))
    # Fix input items permanently. Only the new, noncritical wiring is returned in SES.
    if warm is None:
        seed = locked_dsn(guard, placed, set()).replace("(type protect)", "(type fix)")
    else:
        from .reseed import seed as seed_dsn

        seed = seed_dsn(guard, placed, warm)
    save(directory / "seed.dsn", seed)
    return guard, real, grown


def _solve(directory, args):
    dsn, ses = directory / "seed.dsn", directory / "rest.ses"
    cmd = bench.router_args(
        str(args.router),
        str(dsn),
        str(ses),
        args.passes,
        args.timeout,
        params={
            "exact_copper": "true",
            "autorouter.via_in_pad": "false",
            "autorouter.via_touching_pad": "false",
        },
    )
    report = bench.run_router(cmd, str(directory / "solver.log"), args.timeout)
    save(directory / "solver.json", report)
    require(
        report["exit"] == 0 and not report["killed"] and not report["timed_out"] and report["incomplete"] == 0,
        "Residual routing incomplete",
    )
    require(
        report["clearance_evidence"]["pass"] and report["clearance_evidence"]["hashVerified"],
        "Residual router returned unverified clearance evidence",
    )
    return report


def _residual(directory, placed, *, plane_feeds=False):
    rest = load_board(
        str(directory / "board.json"),
        str(directory / "rest.ses"),
        str(directory / "floorplan.json"),
        str(directory / "guard.dsn"),
    )
    fixed = {s.net for s in placed.segs}
    if plane_feeds:
        # The frozen pad-to-plane feeds are only a subset of each rail.
        # All signal nets still have a single owner and must stay out of SES.
        fixed.difference_update(placed.planes)
    require(not any(s.net in fixed for s in rest.segs + rest.vias), "Unexpected changes to fixed signals")
    return replace(rest, segs=placed.segs + rest.segs, vias=placed.vias + rest.vias)


def _merge(directory, placed, link, args, previous=0):
    merged = _residual(directory, placed)
    require(
        all(abs(v.drill - args.drill) < 1e-7 and v.d > args.drill for v in merged.vias),
        "Unverified drill diameter",
    )
    merged.source["hole_gap_mil"] = args.hole_gap
    return mirrored_link.fit_ties(placed, merged, link, levels(merged), previous=previous)


def levels(board):
    # The link is strictly planar. No barrel length may enter this calculation.
    return {k: i for i, k in enumerate(board.layers)}


def electrical(board, link, hole_gap):
    require(not any(connectivity_report(board, CopperGraph(board)).values()), "Open pads or dangling copper")
    actual = explicit_graph.review(board, link.names)
    require(not actual["non_plane_splits"], "Non-plane net has disconnected copper")
    board.source["hole_gap_mil"] = hole_gap
    holes = via_contacts.audit(board)
    require(not holes["smd_drill_overlap"] and not holes["single_layer_nonplane"], "Via landing fault")
    geometry = safe_drills(board, board.vias)
    link_result = mirrored_link.verify(board, link, levels(board))
    status = run_si(board)
    return dict(
        networks=len(board.nets()),
        segments=len(board.segs),
        vias=len(board.vias),
        contacts=actual,
        drills=geometry,
        link=link_result,
        issues=status["issues"],
        returns=status["return_paths"],
    )


def _freeze(folder, dsn, router):
    folder.mkdir()
    save(folder / "input.dsn", dsn)
    return freeze._inspect(str(router), folder)


def mechanical_spacing(board, grown):
    """Measure from the original drill edges to every routed track and annular ring."""
    dx, dy = board.source["dsn_to_board_offset"]
    copper = [s for s in explicit_copper(board) if s.kind in {"Track", "Via"}]
    results = []
    for g in grown:
        x, y = g["xy"]
        hole = Shape("", "*", ((x + dx, y + dy),), g["radius_mil"], g["pin"])
        extra = g["guard_mil"] - hole.radius
        worst = min((separation(hole, s) - board.rules.clearance_of(s.net) - extra, s.net) for s in copper)
        require(worst[0] >= -1e-6, "Mechanical hole to routing clearance")
        results.append(
            dict(
                pin=g["pin"],
                min_mil=min(separation(hole, s) for s in copper),
                margin_mil=worst[0],
                net=worst[1],
            )
        )
    return results


def check_final(drc, expanded, baseline, grown, extra):
    require(not drc["unconnectedItems"] and not drc["violations"], "Final physical DRC is not clean")
    require(not expanded["unconnectedItems"], "Expanded DSN disconnected")
    require(freeze._clearances(expanded) == freeze._clearances(baseline), "Changed guard pin pairs")
    require(
        len(expanded["violations"]) == extra
        and all(
            r["type"] == "holeClearance"
            and len(r["items"]) == 2
            and any(
                i["description"] == "Pin"
                and math.dist((i["pos"]["x"], i["pos"]["y"]), [x * 0.0254 for x in g["xy"]]) < 0.008
                for i in r["items"]
                for g in grown
            )
            and all(i["description"].startswith("Pin") for i in r["items"])
            for r in expanded["violations"]
        ),
        "Unexpected routing guard violation",
    )


def finish(directory, whole, link, guard, real, grown, solver, args):
    checks = electrical(whole, link, args.hole_gap)
    margins = mechanical_spacing(whole, grown)
    planes = pour_trim.inner_access(whole)
    untrimmed = locked_dsn(real, whole, set())
    save(directory / "pre-fill.dsn", untrimmed)
    windows = pour_trim.trims(whole, directory / "pre-fill.dsn", args.router, planes)
    physical = pour_trim.apply_windows(real, windows)
    expanded = pour_trim.apply_windows(guard, windows)
    final = _freeze(directory / "physical", locked_dsn(physical, whole, set()), args.router)
    clearance = _freeze(directory / "expanded", locked_dsn(expanded, whole, set()), args.router)
    baseline = _freeze(directory / "unrouted", guard, args.router)
    check_final(final, clearance, baseline, grown, solver["pre_existing_violations"])
    pour_trim.confirm(whole, directory / "physical" / "input.dsn", args.router, windows)
    save(directory / "windows.json", windows)
    save(directory / "route.dsn", physical)
    save(directory / "tracks.json", tracks(whole))
    return dict(
        checks,
        planes=planes,
        mechanical=grown,
        mechanical_spacing=margins,
        guard_pin_pairs=len(clearance["violations"]),
        trim=[{k: v for k, v in w.items() if k != "contours"} for w in windows],
        physical=dict(unconnected=0, violations=0),
    )


def clock_candidates(candidates, args):
    for placed, link, plan in candidates:
        for combined, clock in crystal_route.options(placed, args.max_move_mm, args.lock_ref):
            require(not set(clock["plans"]).intersection(plan["plans"]), "Conflicting move groups")
            mirrored_link.verify(combined, link, levels(combined))
            yield combined, link, dict(plan, clock=clock, plans={**plan["plans"], **clock["plans"]})


def port_retry(placed, link, plan, opens):
    """If the connector or clamp lost access, release the space behind both contact ties before rip-up."""
    if plan.get("seed_shortening_mil"):
        return None
    ref = {link.connector, link.clamp}
    isolated = sorted({k for row in opens for k in row["pads_isolated"] if k.split(".")[0] in ref})
    if not isolated:
        return None
    try:
        updated, detail = mirrored_link.fit_ties(placed, placed, link, levels(placed))
    except ValueError:
        return None
    if not detail["shortened_mil"]:
        return None
    return (
        updated,
        link,
        dict(plan, seed_shortening_mil=detail["shortened_mil"], isolated=isolated, result=detail["readback"]),
    )


def run(args):
    source = raw_inputs(args.work)
    original = initial(source)
    require(
        1 <= args.attempts <= 12 and 1 <= args.passes <= 150 and 15 <= args.timeout <= 1200, "Invalid limits"
    )
    require(
        args.drill == 12.0 and math.isfinite(args.hole_gap) and args.hole_gap > 0,
        "Expected 12 mil drills and positive gap",
    )
    base = Path(args.out).resolve()
    inputs = {
        str(p): digest(p)
        for p in (*source.values(), Path(args.router).resolve(), Path(args.dsn_prep).resolve())
    }
    base.mkdir(parents=True, exist_ok=False)
    log = dict(schema="flat-link/v1", accepted=False, inputs=inputs, options=vars(args).copy(), attempts=[])
    log["options"].pop("fn", None)
    choices = mirrored_link.candidates(
        original,
        levels(original),
        budget=args.budget,
        limit=args.layouts,
        skew=args.skew,
        locked=args.lock_ref,
        max_move_mm=args.max_move_mm,
    )
    if args.clock:
        choices = clock_candidates(choices, args)
    retry = None
    for attempt in range(1, args.attempts + 1):
        try:
            placed, link, plan = retry or next(choices)
            retry = None
        except StopIteration:
            log["reason"] = "No further verified link within search limits"
            break
        except ValueError as exc:
            log["reason"] = str(exc)
            break
        directory = base / f"attempt-{attempt:02d}"
        directory.mkdir()
        row = dict(dir=directory.name, placement=plan["plans"])
        if plan.get("isolated"):
            row.update(isolated=plan["isolated"], seed_shortening_mil=plan["seed_shortening_mil"])
        log["attempts"].append(row)
        try:
            guard, real, grown = _prepare(directory, source, original, placed, link, plan, args)
            solver = _solve(directory, args)
            whole, ties = _merge(directory, placed, link, args, plan.get("seed_shortening_mil", 0))
            if args.clock:
                clock = crystal_route.verify(whole, crystal_route.group(original))
                require(clock == plan["clock"]["lengths"], "Clock copper changed")
            save(directory / "tie-fit.json", ties)
            audit = finish(directory, whole, link, guard, real, grown, solver, args)
            if args.clock:
                audit["clock"] = plan["clock"]
        except ValueError as exc:
            row["reason"] = str(exc)
            if (directory / "rest.ses").is_file() and (directory / "solver.json").is_file():
                failure = read(directory / "solver.json")
                if failure["incomplete"] and failure.get("clearance_evidence", {}).get("hashVerified"):
                    try:
                        partial = _residual(directory, placed)
                        row["remaining"] = connectivity_report(partial, CopperGraph(partial))["unrouted"]
                        if attempt < args.attempts:
                            retry = port_retry(placed, link, plan, row["remaining"])
                    except ValueError as partial_error:
                        row["diagnostic"] = str(partial_error)
            print(json.dumps(row), flush=True)
            continue
        require(all(digest(p) == h for p, h in inputs.items()), "Source or checker changed during routing")
        save(directory / "audit.json", audit)
        outputs = {
            str(p.relative_to(directory).as_posix()): digest(p)
            for p in directory.rglob("*")
            if p.is_file() and p.suffix != ".log"
        }
        log.update(accepted=True, candidate=directory.name, outputs=outputs)
        break
    save(base / "report.json", log)
    print(
        json.dumps(
            dict(
                accepted=log["accepted"],
                out=str(base),
                candidate=log.get("candidate"),
                reason=log.get("reason"),
            )
        )
    )
    return 0 if log["accepted"] else 1
