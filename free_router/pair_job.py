"""Run open-pair completion and persist only an accepted full copper snapshot."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from . import branch_route, explicit_graph, freeze, ground_review, plane_feedback
from .bundle_job import tracks
from .io_easyeda import find_inputs, load_workdir
from .layout_relief import snapshot
from .native_patch import _document, from_report
from .route_pairs import route_adaptive, route_pairs
from .spacing import editor_gaps


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _encode(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False).encode("utf8")


def _review(out, exports, router, prep, before, after, *, require_clean=False):
    """Stage only the copper inputs. Never expose a patch on a failed check."""
    trial, physical = out / "trial", out / "physical"
    trial.mkdir()
    files = {name: payload for name, payload in exports.items() if name != "patch.json"}
    for name, payload in files.items():
        (trial / name).write_bytes(payload)
    args = SimpleNamespace(work=str(trial), out=str(physical), body_contacts=True, router=router, dsn_prep=prep)
    if freeze.run(args, emit=False):
        raise ValueError("Frozen clearance checks failed to execute")
    checked = freeze.checked_reports(physical, trial)
    if any((trial / name).read_bytes() != payload for name, payload in files.items()):
        raise ValueError("Copper snapshot changed during physical review")
    modes = {}
    for name, data in checked.items():
        counts = Counter(row["type"] for row in data["violations"])
        modes[name] = dict(violations=counts, unconnected_groups=len(data["unconnectedItems"]))
    passed = not any({"clearance", "holeClearance"}.intersection(m["violations"]) for m in modes.values())
    review = dict(passed=passed, modes=modes, manifest_sha256=_sha(physical / "report.json"))
    if passed:
        try:
            review["landings"] = freeze.landing_review(checked["bodies"], before, after)
            if require_clean and any(
                mode["unconnected_groups"] or mode["violations"] for mode in modes.values()
            ):
                raise ValueError("Frozen finding on fully rebuilt board")
        except ValueError as exc:
            review.update(passed=False, error=str(exc))
    return review


def run(args):
    files = find_inputs(args.work)
    if not all(files[k] for k in ("board", "dsn", "floorplan", "drc_rules")):
        raise ValueError("Need board, floorplan, DSN and DRC rules")
    inputs = {
        str(Path(p).resolve()): _sha(p)
        for p in (
            *files.values(),
            args.layer_z,
            args.channels,
            args.native_source,
            getattr(args, "plane_source", None),
            *(args.check_clearance or ()),
        )
        if p
    }
    b = load_workdir(args.work)
    rules = _read(files["drc_rules"])
    gaps = editor_gaps(rules)
    if not all(
        gaps.get((a, k), 0) > 0 for a in ("Via", "Track") for k in ("Via", "Track", "SMD Pad", "TH Pad")
    ):
        raise ValueError("Incomplete editor clearance matrix")
    b.source["editor_gaps"] = gaps
    b.source.update(branch_route.via_profile(rules))
    nets = b.nets()
    if any(len(nets.get(d["p"], ())) == 3 and len(nets.get(d["n"], ())) == 3 for d in b.diff_pairs):
        try:
            b.source["editor_skew_mm"] = branch_route.editor_skew_limit(rules)
        except ValueError:
            # A point-to-point job can keep a complete branch unchanged.
            pass
    feedback = b.source.get("plane_feedback")
    if getattr(args, "plane_source", None):
        feedback = plane_feedback.calibrate(
            b, _read(files["board"]), Path(args.plane_source).read_text(encoding="utf-8-sig"), args.via_size,
            full_width=getattr(args, "plane_full_width", False),
        )
        feedback["source_sha256"] = inputs[str(Path(args.plane_source).resolve())]
        b.source["plane_feedback"] = plane_feedback.profile(feedback)
    if getattr(args, "plane_full_width", False) and not (feedback and feedback.get("full_width")):
        raise ValueError("Full-width clearance needs a calibrated plane source")
    frozen = set(args.lock_ref)
    if args.native_source:
        source = Path(args.native_source).read_text(encoding="utf-8-sig")
        doc, parts = _document(source)
        if feedback and feedback["document"] != doc:
            raise ValueError("Plane source and patch target differ")
        for c in _read(files["board"])["comps"]:
            record = parts.get(c["id"], {})
            if record.get("locked") or record.get("groupId"):
                frozen.add(c["des"])
    out = Path(args.out).resolve()
    if out.exists():
        raise ValueError("Output directory already exists")
    options = dict(
        budget=args.budget,
        via_limit=args.via_limit,
        supply_array=getattr(args, "supply_array", 1),
        via_size=args.via_size,
        growth=args.growth,
        backtracks=args.backtracks,
        locked=args.lock_net,
        allow_controls=not args.no_controls,
        signal_retries=args.signal_retries,
        stitch_exchange_enabled=getattr(args, "stitch_exchange_enabled", True),
        stitch_limit=getattr(args, "stitch_limit", 3),
        path_retry=getattr(args, "path_retry", True),
        compact_ties=getattr(args, "compact_ties", True),
        track_pockets=getattr(args, "track_pockets", True),
        selective_retry=getattr(args, "selective_retry", True),
        placement_limit=args.placement_limit,
        bridge_recovery_enabled=getattr(args, "bridge_recovery_enabled", True),
        move_radius=args.move_radius,
        locked_refs=sorted(frozen),
        relief_limit=args.relief_limit,
        shorten=args.shorten,
        pair_exchanges=getattr(args, "pair_exchanges", None),
        balance_returns=getattr(args, "balance_returns", True),
        return_exchange_enabled=getattr(args, "return_exchange_enabled", True),
        layer_fit_enabled=getattr(args, "layer_fit_enabled", True),
        transition_fit_enabled=getattr(args, "transition_fit_enabled", True),
        prefix_fit_enabled=getattr(args, "prefix_fit_enabled", True),
        return_corridors=getattr(args, "return_corridors", True),
        slide_pair_vias=getattr(args, "slide_pair_vias", True),
        return_corners=getattr(args, "return_corners", True),
        reference_gap=args.reference_gap,
        octagonal_reference=getattr(args, "octagonal_reference", False),
    )
    fallback = []

    def save(winner, report):
        fallback.append((winner, report))

    z = _read(args.layer_z)
    series = _read(args.channels) if args.channels else []
    if getattr(args, "adaptive_reference", False):
        options.pop("octagonal_reference")
        options["reference_fit_enabled"] = getattr(args, "reference_fit_enabled", True)
        winner, report = route_adaptive(b, z, series, save_incumbent=save, **options)
        options.update(octagonal_reference=True, adaptive_reference=True)
    else:
        winner, report = route_pairs(b, z, series, save_incumbent=save, **options)
    out.mkdir(parents=True)
    stage = out
    rejected_stages = {}
    while True:
        report.update(
            inputs=inputs,
            options=options,
            scope="Offline copper candidate. Rebuild fills and verify editor DRC before using.",
        )
        if feedback:
            report["plane_feedback"] = dict(feedback)
            if getattr(args, "plane_source", None):
                report["plane_feedback"]["source"] = str(Path(args.plane_source).resolve())
        exports = {}
        if winner is not None:
            names = set(report["signal_targets"])
            names.update(
                d[leg] for d in winner.diff_pairs if d["name"] in report["targets"] for leg in ("p", "n")
            )
            try:
                if feedback:
                    report["plane_review"] = plane_feedback.review(winner, feedback)
                    if not report["plane_review"]["passed"]:
                        raise ValueError("Measured plane clearance violated")
                report["explicit_contacts"] = explicit_graph.review(winner, names)
                grounds = (
                    ground_review.declared(winner)
                    if report.get("exchange_only")
                    else report.get("ground_targets")
                )
                if grounds:
                    report["ground_review"] = ground_review.review(winner, grounds)
            except ValueError as exc:
                report.update(accepted=False, reason=str(exc))
                winner = None
        if winner is not None:
            data = tracks(winner)
            if args.native_source:
                selected = [dict(nets=r["nets"], selected="route", route=r) for r in report["pairs"]]
                exports["patch.json"] = _encode(
                    from_report(
                        source,
                        _read(files["board"]),
                        tracks(b),
                        data,
                        dict(
                            pairs=selected,
                            shunts=report["placements"],
                            signals=report["signals"],
                            grounds=dict(
                                actions=[dict(net=n, accepted=True) for n in report.get("ground_targets", {})]
                            ),
                            accepted=report["accepted"],
                        ),
                    )
                )
            exports["tracks.json"] = _encode(data)
            exports.update(
                {Path(p).name: Path(p).read_bytes() for k, p in files.items() if p and k != "tracks"}
            )
            if feedback:
                floorplan = dict(_read(files["floorplan"]), plane_feedback=plane_feedback.profile(feedback))
                exports[Path(files["floorplan"]).name] = _encode(floorplan)
            if report["placements"]:
                raw, dsn = snapshot(winner, _read(files["board"]))
                exports[Path(files["board"]).name] = _encode(raw)
                exports[Path(files["dsn"]).name] = dsn.encode("utf8")
        if any(_sha(p) != h for p, h in inputs.items()):
            raise ValueError("Snapshot changed during routing")
        if winner is not None and args.check_clearance:
            try:
                review = _review(
                    stage,
                    exports,
                    *args.check_clearance,
                    b,
                    winner,
                    require_clean=bool(report.get("exchange_only"))
                    or (bool(report.get("ground_targets")) and not b.segs and not b.vias),
                )
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                review = dict(passed=False, error=str(exc))
            if stage != out:
                review["folder"] = stage.name
            report["clearance_review"] = review
            if not review["passed"]:
                report.update(
                    accepted=False, reason=review.get("error", "Frozen trace or hole clearance violation")
                )
                exports.clear()
                winner = None
            if any(_sha(p) != h for p, h in inputs.items()):
                raise ValueError("Snapshot changed during physical review")
        if winner is not None:
            break
        failed = report.get("clearance_review")
        if failed is not None and not failed.get("manifest_sha256"):
            # A missing/tampered review is not evidence about route quality.
            break
        if report.get("reference_fit") and report["reference_search"]["attempts"] == 1:
            # The input to a local repair violated the envelope, so never
            # export it as a fallback. Reconstruct from the original snapshot.
            decision = dict(report["reference_search"], mode="strict", attempts=2, reason=report["reason"])
            rejected = dict(reason=report["reason"], checks=failed, plan=report["reference_fit"])
            strict = {k: v for k, v in options.items() if k not in ("adaptive_reference", "reference_fit_enabled")}
            fallback.clear()

            def save_strict(candidate, status):
                save(candidate, dict(status, reference_search=decision, reference_fit_rejected=rejected))

            winner, report = route_pairs(b, z, series, save_incumbent=save_strict, **strict)
            report.update(reference_search=decision, reference_fit_rejected=rejected)
            stage = out / "strict-retry"
            stage.mkdir()
            continue
        if not fallback:
            break
        if (report.get("reference_search") or {}).get("mode") == "compared":
            retained, status = fallback[-1]
            raw = tracks(retained)
            expected = report["reference_search"]["comparison"]["strict_sha256"]
            if (
                status.get("reference_search", {}).get("mode") != "strict"
                or raw != report.get("strict_copper")
                or hashlib.sha256(_encode(raw)).hexdigest() != expected
            ):
                report["reason"] = "Missing or changed strict copper during rollback"
                break
            rejected_stages["reference_choice_rejected"] = dict(
                reason=report["reason"], checks=failed, plan=report["reference_search"]
            )
            winner, report = fallback.pop()
            report.update(rejected_stages)
            stage = out / "strict-backup"
            stage.mkdir()
            continue
        for event, folder in (
            ("prefix_fit", "before-prefix-fit"),
            ("transition_fit", "before-transition-fit"),
            ("layer_fit", "before-layer-fit"),
            ("return_exchange", "before-return-exchange"),
            ("layout_comparison", "before-translation"),
            ("return_corner", "before-corner"),
            ("pair_via_slides", "before-slides"),
            ("return_corridor", "before-corridor"),
            ("return_balance", "before-balance"),
        ):
            if event not in report or (event == "layout_comparison" and report[event]["chosen"] != "centred"):
                continue
            rejected_stages[event + "_rejected"] = dict(
                reason=report["reason"], checks=failed, plan=report[event]
            )
            winner, report = fallback.pop()
            stage = out / folder
            break
        else:
            rejected = dict(reason=report["reason"], checks=failed, groups=report["pair_exchanges"])
            winner, report = fallback.pop()
            report["exchange_rejected"] = rejected
            stage = out / "recovery"
        report.update(rejected_stages)
        stage.mkdir()
    if winner is not None:
        report["outputs"] = {k: hashlib.sha256(v).hexdigest() for k, v in exports.items()}
    exports["report.json"] = _encode(report)
    for name, payload in exports.items():
        (out / name).write_bytes(payload)
    print(
        json.dumps(
            dict(
                out=str(out),
                accepted=report["accepted"],
                reason=report.get("reason"),
                targets=report.get("targets"),
                signals=len(report["signals"]),
                moved=[r["ref"] for r in report["placements"]],
                backtracks=report["backtracks"],
            )
        )
    )
    return 0 if winner is not None else 1
