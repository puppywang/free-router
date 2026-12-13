"""Verify stage identity, frozen clearance and reproducibility of an automatic cold run."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from free_router.freeze import checked_reports

from . import audit_launch
from .audit_pair_trial import digest, read, require, verify_files
from .audit_transition_balance import verify
from .route_with_returns import guard_stages


def checkpoint(folder):
    r = read(folder / "report.json")
    require(r["accepted"], "Unaccepted stage")
    outputs = r["outputs"]
    require(
        set(outputs)
        >= {
            "tracks.json",
            "board.json",
            "floorplan.json",
            "drc_rules.json",
            "route.dsn",
        },
        "Incomplete stage",
    )
    for path in (folder, folder / "trial"):
        verify_files(outputs, path)
    verify_files(r.get("inputs", {}))
    modes = checked_reports(folder / "physical", folder / "trial")
    require(
        all(not m["violations"] and not m["unconnectedItems"] for m in modes.values()),
        "Frozen DRC",
    )
    return {"files": outputs, "clean": sorted(modes)}


def stages(work, root):
    """Check the exact chain, including optional layout and joint repairs."""
    source = work.resolve()
    records = {}
    for key in ("routed", "layout", "joint", "parallel"):
        path = (root / key).resolve()
        if key in ("layout", "joint") and not (path / "report.json").exists():
            continue
        r = read(path / "report.json")
        if "parent" in r:
            require(
                r["parent"] == digest(source / "tracks.json"), "Wrong parent for " + key
            )
        else:
            require(
                r["inputs"].get(str(source / "tracks.json"))
                == digest(source / "tracks.json"),
                "Wrong input for " + key,
            )
        records[key] = checkpoint(path)
        source = path
    return records


def _guards(chosen, *, joint=False):
    key = "joint_cycles" if joint else "guard_cycles"
    if key not in chosen:
        return []
    stages = guard_stages(chosen[key], joint=joint)
    tried = [n for n in stages if n in chosen]
    require(
        tried
        and tried == stages[: len(tried)]
        and all(chosen[n]["accepted"] for n in tried[:-1])
        and (tried == stages or not chosen[tried[-1]]["accepted"])
        and (joint or "shared_returns" not in chosen),
        "Invalid sequence of guard cycles",
    )
    return tried


def _selection(cold, resumed, guarded=False):
    prior = read(cold / "selection.json")
    if not resumed:
        return prior
    if guarded:
        chosen = read(cold / "guarded-selection.json")
        names = _guards(chosen)
        require(
            names
            and "guard_cycles" not in prior
            and not set(names).intersection(prior),
            "Expected new guard cycles",
        )
        step = chosen[names[0]]
        last = chosen["selected"]
        require(
            step["accepted"]
            and step["parent"] == prior["selected"]
            and step["parent_sha256"] == prior["sha256"]
            and last in names
            and chosen[last]["accepted"]
            and chosen
            == dict(
                prior,
                selected=last,
                sha256=chosen["sha256"],
                measured_mil=chosen[last]["updated_mil"],
                guard_cycles=chosen["guard_cycles"],
                **{n: chosen[n] for n in names},
            ),
            "Guard cycle changed prior selection",
        )
        return chosen
    chosen = read(cold / "shared-selection.json")
    step = chosen["shared_returns"]
    require(
        "shared_returns" not in prior
        and step["accepted"]
        and step["parent"] == prior["selected"]
        and step["parent_sha256"] == prior["sha256"]
        and chosen["selected"] == "shared"
        and chosen
        == dict(
            prior,
            selected="shared",
            sha256=chosen["sha256"],
            measured_mil=step["updated_mil"],
            shared_returns=step,
        ),
        "Resume changed prior selection",
    )
    return chosen


def _joint_selection(cold, prior, *, retry=False):
    if retry:
        stopped = _joint_selection(cold, prior)
        tried = _guards(stopped, joint=True)
        require(not stopped[tried[-1]]["accepted"], "Unexpected joint retry")
        chosen = read(cold / f"{tried[-1]}-selection.json")
        require(
            chosen["joint_cycles"] == stopped["joint_cycles"]
            and all(chosen[n] == stopped[n] for n in tried[:-1])
            and chosen[tried[-1]]["accepted"],
            "Joint retry changed accepted history",
        )
    else:
        chosen = read(cold / "coupled-selection.json")
    stages = _guards(chosen, joint=True)
    require(
        stages and "joint_cycles" not in prior and not set(stages).intersection(prior),
        "Missing fresh joint passes",
    )
    first, last = chosen[stages[0]], chosen["selected"]
    require(
        first["accepted"]
        and first["parent"] == prior["selected"]
        and first["parent_sha256"] == prior["sha256"]
        and last in stages
        and chosen[last]["accepted"]
        and chosen
        == dict(
            prior,
            selected=last,
            sha256=chosen["sha256"],
            measured_mil=chosen[last]["updated_mil"],
            joint_cycles=chosen["joint_cycles"],
            **{n: chosen[n] for n in stages},
        ),
        "Joint pass changed prior selection",
    )
    return chosen


def _refit_selection(cold, prior):
    chosen = read(cold / "refitted-selection.json")
    step = chosen["refitted"]
    require(
        "refitted" not in prior
        and step["accepted"]
        and step["parent"] == prior["selected"]
        and step["parent_sha256"] == prior["sha256"]
        and chosen
        == dict(
            prior,
            selected="refitted",
            sha256=chosen["sha256"],
            measured_mil=step["updated_mil"],
            refitted=step,
        ),
        "Refit changed accepted history",
    )
    return chosen


def compare(
    work,
    reference,
    standalone,
    cold,
    z,
    channels,
    *,
    exchange=None,
    reconstructed=None,
    resumed=False,
    guard_reference=None,
    joint_reference=(),
    resume_joint=False,
    retry_joint=False,
    resume_refit=False,
):
    tracks = read(work / "tracks.json")
    require(
        not any(tracks.get(k) for k in ("arcs", "lines", "vias")),
        "Expected blank copper",
    )
    earlier = stages(work, reference)
    results = stages(work, cold)
    require(earlier == results, "Cold stage failed to reproduce")
    chosen = _selection(cold, resumed, guard_reference is not None)
    if resume_joint or retry_joint:
        chosen = _joint_selection(cold, chosen, retry=retry_joint)
    if resume_refit:
        chosen = _refit_selection(cold, chosen)
    names = _guards(chosen)
    coupled = _guards(chosen, joint=True)
    selected = chosen["selected"]
    stages_by_name = {
        "balanced": "transition_balance",
        "exchanged": "exchange",
        "reconstructed": "reconstruction",
        "shared": "shared_returns",
        **{n: n for n in (*names, *coupled)},
        "refitted": "refitted",
    }
    accepted = [
        name
        for name, key in stages_by_name.items()
        if chosen.get(key, {}).get("accepted")
    ]
    require(
        not chosen["unresolved"] and accepted and selected == accepted[-1],
        "Unverified stage",
    )
    require(
        exchange is None or "exchanged" in accepted,
        "Missing expected crossover exchange",
    )

    require(
        reconstructed is None or "reconstructed" in accepted[:-1],
        "Missing expected reconstruction",
    )
    independent = {"exchanged": exchange, "reconstructed": reconstructed}

    if guard_reference is not None:
        require(any(n in accepted for n in names), "Missing expected guarded export")
        independent.update({n: guard_reference / n for n in names})

    intermediate = [n for n in coupled if n in accepted[:-1]]
    require(
        len(intermediate) == len(joint_reference), "Missing independent joint stage"
    )
    independent.update(zip(intermediate, joint_reference, strict=True))
    launches = {}

    def review(stage, parent, key):
        step = chosen[key]
        require(
            step["accepted"]
            and step["parent"] == parent
            and step["parent_sha256"] == results[parent]["files"]["tracks.json"],
            "Stale parent for " + stage,
        )
        if stage == "refitted":
            export = read(cold / stage / "report.json")
            require(
                export["schema"] == "rebuild-transitions/v1"
                and export["plan"].get("refit"),
                "Wrong refit stage",
            )
            launches[stage] = audit_launch.review(cold / parent, cold / stage, export)
        elif stage in names or stage in coupled:
            export = read(cold / stage / "report.json")
            require(
                export["schema"]
                == ("joint-fit/v1" if stage in coupled else "fit-transitions/v1"),
                "Wrong stage kind",
            )
            plan = export["plan"]
            require(
                plan.get("protect_launches") and plan.get("shared_returns"),
                "Unguarded export",
            )
            launches[stage] = audit_launch.review(cold / parent, cold / stage, export)
        check = verify(cold / parent, cold / stage, cold / "routed", z, channels)
        require(
            check["before"] == step["parent_sha256"]
            and check["sha256"] == results[stage]["files"]["tracks.json"]
            and check["peak_mm"] == step["peak_mm"]
            and check["return_peak_mil"] == step["updated_mil"]
            and all(
                check["return_peak_mil"][n] <= cap + 1e-7
                for n, cap in chosen["guard_limits_mil"].items()
            )
            and json.loads(json.dumps(check)) == read(cold / f"{stage}-audit.json"),
            "Stale independent review for " + stage,
        )
        return check

    prior = "parallel"
    for name in accepted[:-1]:
        ref = independent.get(name) or reference / name
        results[name] = checkpoint(cold / name)
        require(
            results[name] == checkpoint(ref), "Different intermediate stage " + name
        )
        source = read(ref / "report.json")
        current = read(cold / name / "report.json")
        require(
            all(
                current[k] == source[k]
                for k in ("schema", "plan", "audit", "reference_gap", "locked")
            ),
            "Different intermediate evidence " + name,
        )
        review(name, prior, stages_by_name[name])
        prior = name
    folder = cold / selected
    results[selected] = checkpoint(folder)
    require(checkpoint(standalone) == results[selected], "Standalone mismatch")
    report = read(folder / "report.json")
    expected = read(standalone / "report.json")
    require(
        all(
            report[k] == expected[k]
            for k in ("schema", "plan", "audit", "reference_gap", "locked")
        ),
        "Different solver evidence",
    )
    check = review(selected, prior, stages_by_name[selected])
    require(chosen["sha256"] == check["sha256"], "Stale selection")
    require(
        chosen["measured_mil"] == check["return_peak_mil"]
        and all(
            chosen["measured_mil"][n] <= cap + 1e-7
            for n, cap in chosen["guard_limits_mil"].items()
        ),
        "Stale guard",
    )
    return {
        "input_sha256": digest(work / "tracks.json"),
        **({"first_contact": launches} if launches else {}),
        "blank": True,
        "checkpoints": results,
        "matches_standalone": True,
        "sha256": check["sha256"],
        "peak_mm": check["peak_mm"],
        "return_peak_mil": check["return_peak_mil"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in (
        "work",
        "reference",
        "standalone",
        "cold",
        "layer-z",
        "channels",
        "out",
    ):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument(
        "--exchange", type=Path, help="independent exchange checkpoint, if enabled"
    )
    parser.add_argument(
        "--reconstructed", type=Path, help="independent intermediate reconstruction"
    )
    parser.add_argument(
        "--resumed",
        action="store_true",
        help="verify a saved shared-return continuation",
    )
    parser.add_argument(
        "--guard-reference", type=Path, help="independent guarded exports"
    )
    parser.add_argument(
        "--joint-reference",
        action="append",
        type=Path,
        default=[],
        help="independent intermediate joint export, in accepted order",
    )
    parser.add_argument(
        "--resume-joint", action="store_true", help="include a saved joint continuation"
    )
    parser.add_argument(
        "--retry-joint", action="store_true", help="verify a retried joint continuation"
    )
    parser.add_argument(
        "--resume-refit", action="store_true", help="include a saved fanout refit"
    )
    a = parser.parse_args()
    result = compare(
        a.work,
        a.reference,
        a.standalone,
        a.cold,
        a.layer_z,
        a.channels,
        exchange=a.exchange,
        reconstructed=a.reconstructed,
        resumed=a.resumed,
        guard_reference=a.guard_reference,
        joint_reference=a.joint_reference,
        resume_joint=a.resume_joint,
        retry_joint=a.retry_joint,
        resume_refit=a.resume_refit,
    )
    if a.resume_refit:
        result["resume_refit"] = True
    result["resumed"] = a.resumed
    result["sources"] = {
        k: str(p.resolve())
        for k, p in vars(a).items()
        if k != "out" and isinstance(p, Path)
    }
    if a.resume_joint or a.retry_joint or a.joint_reference:
        result["joint_reference"] = [str(p.resolve()) for p in a.joint_reference]
        result["resume_joint"] = a.resume_joint
        result["retry_joint"] = a.retry_joint
    with a.out.open("x", encoding="utf8") as f:
        json.dump(result, f, indent=2, allow_nan=False)
    print(list(result["checkpoints"]), result["sha256"])


if __name__ == "__main__":
    main()
