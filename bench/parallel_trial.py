"""Run and re-open a bounded paired bend optimization with the original board-specific DRC."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

from free_router import freeze, link_job, mirrored_link, pair_job, parallel_fit
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.link_job import digest, read, require, save

from . import audit_parallel, audit_pipeline, joint_return
from .audit_pair_trial import verify_files
from .refine_return_windows import load


def baseline(root, router, prep, zfile):
    """Bind a run to the verified source and to the clearance engine used to route it."""
    if (root / "selection.json").exists():
        chosen = read(root / "selection.json")
        require(
            chosen["selected"] == "joint" and not chosen["unresolved"] and zfile and prep,
            "Requires an accepted joint return pass, stack and DSN preparation tool",
        )
        path = root / "joint"
        view = joint_return.inspect(root / "routed", root / "review.json", root / "layout", zfile, path)
        log = read(root / "routed/report.json")
        require(
            all(str(Path(f).resolve()) in log["inputs"] for f in (router, prep, zfile))
            and view["after"]["sha"] == chosen["sha256"],
            "Wrong hub or engine",
        )
        gap = log["options"]["reference_gap"]
        b = load(path, gap)
        return SimpleNamespace(
            kind="joint",
            folder=path,
            board=b,
            log=log,
            z=read(zfile),
            gap=gap,
            locked=log["options"]["locked"],
            outputs=read(path / "report.json")["outputs"],
        )
    folder, review, _ = audit_pipeline.verify(root)
    require(not review["issues"], "Baseline SI findings")
    log = read(folder.parent / "report.json")
    opts = log["options"]
    require(digest(opts["router"]) == digest(router), "Checker changed")
    files = {
        name: digest(folder / name) for name in ("board.json", "floorplan.json", "route.dsn", "tracks.json")
    }
    b = load_workdir(folder)
    require(tracks(b) == read(folder / "tracks.json"), "Changed baseline copper")
    return SimpleNamespace(
        kind="link", folder=folder, board=b, log=log, opts=SimpleNamespace(**opts), locked=(), outputs=files
    )


def _layers(src, folder):
    b = load(folder, src.gap) if src.kind == "joint" else load_workdir(folder)
    require(tracks(b) == read(folder / "tracks.json"), "Copper readback")
    return b


def _metrics(src, board, plan, locked):
    verified = audit_parallel.verify(src.board, board, plan, locked)
    if src.kind == "link":
        verified.update(audit_parallel.check_link(src.board, board, src.opts.hole_gap))
    else:
        verified.update(audit_parallel.check_hub(src.board, board, src.log, src.z))
    return verified


def _library(src):
    guard = (src.folder / "guard.dsn").read_text(encoding="utf8")
    dsn = (src.folder / "placement.dsn").read_text(encoding="utf8")
    real, grown = link_job.physical_library(dsn, guard)
    return guard, real, grown, read(src.folder / "solver.json")


def _flat(src, t, out, router):
    stage = out / "trial"
    stage.mkdir()
    for name in ("board.json", "floorplan.json"):
        (stage / name).write_bytes((src.folder / name).read_bytes())
    guard, real, grown, solver = _library(src)
    opts = SimpleNamespace(hole_gap=src.opts.hole_gap, router=str(router))
    status = link_job.finish(stage, t, mirrored_link.discover(src.board), guard, real, grown, solver, opts)
    require(not status["issues"], "Link SI findings")
    return {
        "physical": status["physical"],
        "guard_pin_pairs": status["guard_pin_pairs"],
        "planes": status["planes"],
        "mechanical_spacing": status["mechanical_spacing"],
    }


def _frozen(src, t, out, router, prep):
    if src.kind == "link":
        return _flat(src, t, out, router)
    files = {name: (src.folder / name).read_bytes() for name in src.outputs}
    files["tracks.json"] = pair_job._encode(tracks(t))
    result = pair_job._review(out, files, str(router), str(prep), src.board, t, require_clean=True)
    require(result["passed"], "Frozen DRC findings")
    return result


def _verify_frozen(src, t, out, physical):
    stage = out / "trial"
    if src.kind == "joint":
        audits = freeze.checked_reports(out / "physical", stage)
        require(
            set(audits) == {"raw", "registered", "bodies"}
            and all(not a["unconnectedItems"] and not a["violations"] for a in audits.values())
            and physical["manifest_sha256"] == digest(out / "physical" / "report.json"),
            "Hub DRC failed",
        )
        return
    guard, real, grown, solver = _library(src)
    from free_router import pour_trim

    windows = read(stage / "windows.json")
    final = pour_trim.apply_windows(real, windows)
    expanded = pour_trim.apply_windows(guard, windows)
    require(
        (stage / "route.dsn").read_text(encoding="utf8") == final
        and (stage / "pre-fill.dsn").read_text(encoding="utf8") == link_job.locked_dsn(real, t, set()),
        "Fill input changed",
    )
    checks = []
    for mode, expected in (
        ("physical", link_job.locked_dsn(final, t, set())),
        ("expanded", link_job.locked_dsn(expanded, t, set())),
        ("unrouted", guard),
    ):
        require((stage / mode / "input.dsn").read_text(encoding="utf8") == expected, "Changed DRC input")
        checks.append(read(stage / mode / "physical.json"))
    link_job.check_final(*checks, grown, solver["pre_existing_violations"])
    require(
        physical["guard_pin_pairs"] == len(checks[1]["violations"])
        and physical["physical"] == {"unconnected": 0, "violations": 0}
        and physical["mechanical_spacing"] == link_job.mechanical_spacing(t, grown)
        and physical["planes"] == json.loads(json.dumps(pour_trim.inner_access(t))),
        "Changed mechanical or plane evidence",
    )


def run(src, out, router, prep, reach=24, budget=16000, locked=(), passes=1):
    require(not out.exists(), "Use a fresh output directory")
    locked = sorted(set(src.locked) | set(locked))
    t, plan = parallel_fit.optimize(src.board, reach=reach, budget=budget, locked=locked, passes=passes)
    require(plan["groups"], "No acceptable improvement " + str(plan["stats"]))
    print(json.dumps({"kind": src.kind, "changed": [g["pair"] for g in plan["groups"]]}), flush=True)
    out.mkdir(parents=True)
    physical = _frozen(src, t, out, router, prep)
    stage = out / "trial"
    b = _layers(src, stage)
    require(tracks(b) == tracks(t), "Solver and export differ")
    _verify_frozen(src, b, out, physical)
    proof = _metrics(src, b, plan, locked)
    verify_files(src.outputs, src.folder)
    for name in src.outputs:
        if name not in {"tracks.json", "route.dsn"} or (name == "route.dsn" and src.kind == "joint"):
            require(digest(stage / name) == src.outputs[name], "Changed layout")
    evidence = {f.relative_to(stage).as_posix(): digest(f) for f in stage.rglob("*") if f.is_file()}
    outputs = {name: evidence[name] for name in src.outputs}
    for name in outputs:
        (out / name).write_bytes((stage / name).read_bytes())
    result = {
        "accepted": True,
        "schema": "parallel-fit/v1",
        "kind": src.kind,
        "locked": locked,
        "plan": plan,
        "parent": src.outputs,
        "physical": physical,
        "audit": proof,
        "staged": evidence,
        "outputs": outputs,
    }
    save(out / "report.json", result)
    return result


def inspect(src, out):
    report = read(out / "report.json")
    require(
        report["schema"] == "parallel-fit/v1"
        and report["accepted"]
        and report["kind"] == src.kind
        and report["parent"] == src.outputs
        and set(src.locked) <= set(report["locked"]),
        "Wrong source",
    )
    stage = out / "trial"
    verify_files(report["staged"], stage)
    require(
        set(report["outputs"]) == set(src.outputs)
        and all(report["staged"][k] == v for k, v in report["outputs"].items()),
        "Changed publication",
    )
    verify_files(report["outputs"], out)
    for k, v in src.outputs.items():
        if k != "tracks.json" and (k != "route.dsn" or src.kind == "joint"):
            require(v == report["outputs"][k], "Changed fixed file")
    b = _layers(src, out)
    _verify_frozen(src, b, out, report["physical"])
    actual = _metrics(src, b, report["plan"], report["locked"])
    require(json.loads(json.dumps(actual)) == report["audit"], "Stale geometry proof")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("input", "out", "router"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument("--prep", type=Path)
    parser.add_argument("--layer-z", type=Path)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--passes", type=int, default=1)
    parser.add_argument("--reach", type=float, default=24.0)
    parser.add_argument("--budget", type=int, default=16000)
    parser.add_argument("--lock-net", action="append", default=[])
    args = parser.parse_args()
    src = baseline(args.input, args.router, args.prep, args.layer_z)
    if args.verify:
        report = inspect(src, args.out)
    else:
        report = run(
            src, args.out, args.router, args.prep, args.reach, args.budget, args.lock_net, args.passes
        )
    print(
        json.dumps(
            {k: report["audit"][k] for k in ("nets", "vias", "gain_mm", "spans", "max_span_change_mm")}
        )
    )


if __name__ == "__main__":
    main()
