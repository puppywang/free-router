"""Replay a completed route-link job, reconstruct both insertion paths and optionally reopen frozen DSNs."""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from dataclasses import replace
from pathlib import Path

from free_router import crystal_route, flat_layout, pour_trim
from free_router import link_job as job
from free_router import mirrored_link as ml
from free_router.io_easyeda import load_workdir
from free_router.link_job import digest, read, require, save
from free_router.route_evidence import attach_route_evidence

from . import trial_view


def verify_files(report, folder, files):
    require(report["schema"] == "flat-link/v1" and report["accepted"] is True, "Unaccepted job")
    expected = {str(Path(p).resolve()): digest(p) for p in files}
    require(report["inputs"] == expected, "Changed source files or router")
    actual = {
        p.relative_to(folder).as_posix(): digest(p)
        for p in folder.rglob("*")
        if p.is_file() and p.suffix != ".log"
    }
    require(actual == report["outputs"], "Candidate files changed")


def verify(directory, recheck=None):
    report = read(directory / "report.json")
    opts = argparse.Namespace(**report["options"])
    folder = directory / report["candidate"]
    require(
        folder.resolve().parent == directory.resolve() and folder.name.startswith("attempt-"),
        "Invalid candidate",
    )
    files = job.raw_inputs(opts.work)
    verify_files(report, folder, [*files.values(), opts.router, opts.dsn_prep])

    def text(name):
        return (folder / name).read_text(encoding="utf-8")

    src = job.initial(files)
    link = ml.discover(src, opts.skew)
    plan = read(folder / "placement.json")
    moved = plan["plans"]
    scope = {link.clamp, *link.series}
    fixed = set(link.names)
    clock = plan.get("clock")
    require(bool(clock) == getattr(opts, "clock", False), "Missing or unrequested clock group")
    if clock:
        refs = crystal_route.group(src)
        y, caps, hosts = refs
        extra = set(clock["plans"])
        require(
            {y, *caps} <= extra
            and not extra.intersection(scope)
            and all(moved[k] == v for k, v in clock["plans"].items()),
            "Unexpected crystal scope",
        )
        scope.update(extra)
        fixed.update(src.pad(h).net for h in hosts)
    require(set(moved) == scope, "Unexpected placement scope")
    require(ml.within_limit(src, moved, getattr(opts, "max_move_mm", None)), "Exceeded component move limit")
    raw, dsn = flat_layout.snapshot(src, read(files["board"]), moved, opts.lock_ref)
    require(raw == read(folder / "board.json") and dsn == text("placement.dsn"), "Source placement differs")
    aligned = flat_layout.aligned(src, link.refs | set(moved))
    link = ml.discover(aligned, opts.skew)
    placed = flat_layout.validate(aligned, moved, opts.lock_ref)
    seed = job.load_board(
        str(folder / "board.json"),
        str(folder / "critical.json"),
        str(folder / "floorplan.json"),
        str(folder / "guard.dsn"),
    )
    job.check_rules(src, job.load_board(str(folder / "board.json"), None, None, str(folder / "guard.dsn")))
    require(not seed.vias and all(t.net in fixed for t in seed.segs), "Unexpected trace in seed")
    if clock:
        initial = flat_layout.aligned(src, link.refs | {y, *caps, src.pad(hosts[0]).comp})
        detail = crystal_route.relocation(initial, placed, clock["plans"], refs, opts.lock_ref)
        require(detail == clock["passive"], "Incorrect passive move")
        require(crystal_route.verify(seed, refs) == clock["lengths"], "Different oscillator tree")
    guard = text("guard.dsn")
    require(
        job.locked_dsn(guard, seed, set()).replace("(type protect)", "(type fix)") == text("seed.dsn"),
        "Seed does not match locked copper",
    )
    ml.verify(seed, link, job.levels(seed))
    proof = attach_route_evidence(
        read(folder / "solver.json"), str(folder / "seed.dsn"), str(folder / "rest.ses")
    )
    ev = proof["clearance_evidence"]
    require(
        ev["pass"]
        and ev["hashVerified"]
        and proof["incomplete"] == 0
        and not proof["timed_out"]
        and proof["exit"] == 0
        and not proof["killed"],
        "Lost router evidence",
    )
    whole = load_workdir(folder)
    job.check_rules(src, whole)
    require(
        whole.planes == src.planes
        and whole.outline == src.outline
        and not whole.source["pad_geometry"]["unmatched"]
        and not whole.source["pad_geometry"]["warnings"],
        "Changed plane, outline or missing terminal",
    )
    # Rebuild the final copper independently from the SES and both unshortened and shortened port ties.
    rest = job.load_board(
        str(folder / "board.json"),
        str(folder / "rest.ses"),
        str(folder / "floorplan.json"),
        str(folder / "guard.dsn"),
    )
    require(
        not any(s.net in fixed for s in rest.segs + rest.vias)
        and all(abs(v.drill - opts.drill) < 1e-7 for v in rest.vias),
        "Changed critical link or via size",
    )
    unchanged = list(seed.segs)
    initial_shortening = plan.get("seed_shortening_mil", 0)
    require(0 <= initial_shortening <= 8 and (initial_shortening * 2) % 1 == 0, "Invalid seed shortening")
    for s in ml.breakout(placed, link, initial_shortening):
        unchanged.remove(s)
    shorten = read(folder / "tie-fit.json")["shortened_mil"]
    require(0 <= shorten <= 8 and (shorten * 2) % 1 == 0, "Invalid tie shortening")
    replay = replace(seed, segs=unchanged + rest.segs + ml.breakout(placed, link, shorten), vias=rest.vias)
    require(job.tracks(whole) == job.tracks(replay), "Unexpected changes to routed copper")
    checks, results, planes, spacings, prior = frozen_review(folder, whole, link, opts, dsn, guard, ev, recheck)
    if clock:
        require(crystal_route.verify(whole, refs) == clock["lengths"], "Different final oscillator tree")
        checks["clock"] = clock
    return folder, describe(
        directory,
        folder,
        checks,
        results,
        planes,
        spacings,
        prior,
        recheck,
        report,
        src,
        moved,
        shorten,
        ev,
        link,
    )


def frozen_review(folder, whole, link, opts, dsn, guard, ev, recheck):
    def text(name):
        return (folder / name).read_text(encoding="utf-8")

    real, grown = job.physical_library(dsn, guard)
    windows = read(folder / "windows.json")
    require(text("pre-fill.dsn") == job.locked_dsn(real, whole, set()), "Fill input changed")
    final = pour_trim.apply_windows(real, windows)
    require(text("route.dsn") == final, "Physical dimensions or fill missing")
    frozen = dict(
        physical=job.locked_dsn(final, whole, set()),
        unrouted=guard,
        expanded=job.locked_dsn(pour_trim.apply_windows(guard, windows), whole, set()),
    )
    drc = {}
    if recheck:
        require(digest(recheck[0]) == digest(opts.router), "Different DRC engine")
        recheck[1].mkdir(parents=True, exist_ok=False)
    for mode, expected in frozen.items():
        require(text(mode + "/input.dsn") == expected, "Different frozen geometry")
        drc[mode] = (
            job._freeze(recheck[1] / mode, expected, recheck[0])
            if recheck
            else read(folder / mode / "physical.json")
        )
    job.check_final(drc["physical"], drc["expanded"], drc["unrouted"], grown, ev["baselineCount"])
    checks = job.electrical(whole, link, opts.hole_gap)
    planes = pour_trim.inner_access(whole)
    if recheck:
        observed = pour_trim.trims(whole, folder / "pre-fill.dsn", recheck[0], planes)
        pour_trim.confirm(whole, recheck[1] / "physical" / "input.dsn", recheck[0], observed)
        require(observed == windows, "Fill contours or areas changed")
    spacings = job.mechanical_spacing(whole, grown)
    prior = read(folder / "audit.json")
    require(
        checks["link"]["centrelines"] == prior["link"]["centrelines"]
        and planes == prior["planes"]
        and spacings == prior["mechanical_spacing"],
        "Geometry changed after reload",
    )

    def findings(items):
        return Counter((r["kind"], tuple(sorted(r["nets"]))) for r in items)

    require(findings(checks["issues"]) == findings(prior["issues"]), "Different SI findings on reload")
    results = {
        k: dict(unconnected=r["unconnectedItems"], violations=Counter(i["type"] for i in r["violations"]))
        for k, r in drc.items()
        if k != "unrouted"
    }
    return checks, results, planes, spacings, prior


def describe(
    directory, folder, checks, results, planes, spacings, prior, recheck, report, src, moved, shorten, ev, link
):
    distances = {k: math.dist((src.comps[k].x, src.comps[k].y), p[:2]) * 0.0254 for k, p in moved.items()}
    review = dict(
        checks,
        trial=directory.name,
        sha256=digest(folder / "tracks.json"),
        reopened=bool(recheck),
        source_count=len(report["inputs"]),
        output_count=len(report["outputs"]),
        moves_mm=distances,
        tie_shortening_mil=shorten,
        planes=planes,
        mechanical_spacing=spacings,
        trim=prior["trim"],
        freerouting=results,
        guard_baseline=ev["baselineCount"],
        new_violations=ev["newCount"],
        link_nets=sorted(link.names),
        positive=[link.inner["p"], link.outer["p"]],
        limit=link.outer["max_skew_mm"],
    )
    return review


def geometry(folder, review, title):
    info = dict(review, pairs={}, branches={}, channels=[])
    data = trial_view.geometry(folder, info)
    data["link"] = dict(
        title=title,
        issues=len(info["issues"]),
        moved=list(info["moves_mm"]),
        paths=info["link"]["centrelines"],
        nets=info["link_nets"],
        positive=info["positive"],
        clock=info.get("clock"),
        limit=info["limit"],
    )
    return data


def view(folder, review, title, out):
    trial_view.render(dict(after=geometry(folder, review, title)), out)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--routed", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument(
        "--recheck",
        nargs=2,
        type=Path,
        metavar=("ROUTER", "NEW_DIR"),
        help="rerun physical and expanded DRC plus island extraction with a trusted JAR",
    )
    p.add_argument("--view", type=Path)
    p.add_argument("--title")
    args = p.parse_args()
    folder, result = verify(args.routed, args.recheck)
    if args.view:
        view(folder, result, args.title or result["trial"], args.view)
    save(args.out, result)
    print(
        json.dumps(
            dict(
                trial=result["trial"],
                reopened=result["reopened"],
                checks=result["freerouting"],
                issues=len(result["issues"]),
                skews=[r["skew_mm"] for r in result["link"]["centrelines"]],
            )
        )
    )


if __name__ == "__main__":
    main()
