"""Chain flat-link placement and increasingly constrained signal routing without manual handoff."""

from __future__ import annotations

import json
from argparse import Namespace
from pathlib import Path

from . import bus_job, link_job, tree_job
from .link_job import digest, read, require, save


def _stages(args, root):
    opts = {k: v for k, v in vars(args).items() if k not in {"fn", "auto_refine"}}
    feed_shove = opts.pop("feed_shove", True)
    refine_feeds = opts.pop("refine_feeds", True)
    port_exchange = opts.pop("port_exchange", True)
    opts["out"] = str(root / "link")
    yield "flat-link/v1", link_job.run, Namespace(**opts)
    common = {
        k: opts[k] for k in ("router", "dsn_prep", "max_move_mm", "lock_ref", "skew", "passes", "timeout")
    }
    yield (
        "bus-refit/v2",
        bus_job.run,
        Namespace(
            cmd="refine-bus", routed=opts["out"], out=str(root / "buses"), bank_limit=3, budget=140000, **common
        ),
    )
    yield (
        "switched-trees/v1",
        tree_job.run,
        Namespace(
            cmd="refine-trees",
            routed=str(root / "buses"),
            out=str(root / "trees"),
            layout_limit=3,
            port_exchange=port_exchange,
            refine_feeds=refine_feeds,
            feed_shove=feed_shove,
            budget=32000,
            **common,
        ),
    )


def run(args):
    if not args.auto_refine:
        return link_job.run(Namespace(**{k: v for k, v in vars(args).items() if k != "auto_refine"}))
    root = Path(args.out).resolve()
    root.mkdir(parents=True, exist_ok=False)
    result = dict(schema="flat-pipeline/v1", accepted=False, stages=[])
    anchors = {}
    best = None
    try:
        for schema, fn, options in _stages(args, root):
            base = Path(options.out)
            status = fn(options)
            manifest = base / "report.json"
            report = read(manifest)
            require(
                report.get("schema") == schema and report.get("accepted") is (status == 0),
                "Inconsistent stage result",
            )
            anchors[str(manifest)] = digest(manifest)
            row = dict(stage=base.name, accepted=report["accepted"], sha256=anchors[str(manifest)])
            result["stages"].append(row)
            if status:
                row["reason"] = report.get("reason") or "No legal route accepted"
                break
            folder = (base / report["candidate"]).resolve()
            require(
                folder.parent == base and bus_job.outputs(folder) == report["outputs"], "Stage output changed"
            )
            for path, sha in report["inputs"].items():
                require(anchors.setdefault(path, sha) == sha, "Input changed between stages")
            anchors.update({str(folder / p): sha for p, sha in report["outputs"].items()})
            audit = read(folder / "audit.json")
            issues = audit["issues"]
            row.update(candidate=folder.name, issues=len(issues), nets=audit["networks"])
            require(audit["physical"] == dict(unconnected=0, violations=0), "Unverified physical board")
            if best is not None:
                require(
                    len(issues) < best["issues"] and audit["networks"] == best["nets"],
                    "Refinement did not improve the same board",
                )
            best = row
            if not issues:
                break
        require(
            all(Path(p).is_file() and digest(p) == h for p, h in anchors.items()),
            "Artifact changed while routing",
        )
        if best is not None:
            result.update(
                candidate=best["stage"] + "/" + best["candidate"],
                stage=best["stage"],
                accepted=True,
                issues=best["issues"],
                nets=best["nets"],
                si_clear=not best["issues"],
            )
    except ValueError as exc:
        result["reason"] = str(exc)
    save(root / "report.json", result)
    print(json.dumps(result), flush=True)
    if not result["accepted"]:
        return 1
    return 0 if result["si_clear"] else 2
