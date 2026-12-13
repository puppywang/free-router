"""Export only when the physical reports and their exact inputs agree."""

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_crossover import opposite_row
from test_route_pairs import Z

from free_router import freeze, pair_job
from free_router.cli import main
from free_router.io_easyeda import find_inputs


class TestClearanceReview(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.out = self.root / "result"
        for name in (
            "board.json",
            "route.dsn",
            "floorplan.json",
            "drc_rules.json",
            "source",
            "router",
            "prepare",
        ):
            (self.root / name).write_bytes(b'{"comps":[]}')
        (self.root / "z.json").write_text(json.dumps(Z), encoding="utf8")

    def run_job(self, review, *options):
        gaps = {(a, b): 5 for a in ("Via", "Track") for b in ("Via", "Track", "SMD Pad", "TH Pad")}
        with (
            patch.object(pair_job, "load_workdir", return_value=opposite_row()),
            patch.object(pair_job, "editor_gaps", return_value=gaps),
            patch.object(pair_job, "_document", return_value=(None, {})),
            patch.object(pair_job, "from_report", return_value={"patch": "generated"}),
            patch.object(freeze, "run", side_effect=review),
            redirect_stdout(io.StringIO()),
        ):
            status = main(
                [
                    "route-pairs",
                    *options,
                    "--work",
                    str(self.root),
                    "--layer-z",
                    str(self.root / "z.json"),
                    "--via-limit",
                    "1",
                    "--via-size",
                    "18",
                    "8",
                    "--native-source",
                    str(self.root / "source"),
                    "--check-clearance",
                    str(self.root / "router"),
                    str(self.root / "prepare"),
                    "--out",
                    str(self.out),
                ]
            )
        return status, json.loads((self.out / "report.json").read_bytes())

    def review(self, args, emit, *, bad=None, changed=None, dangling=None):
        root = Path(args.out)
        self.assertFalse(emit)
        self.assertFalse((Path(args.work) / "patch.json").exists())
        inputs = {str(Path(p).resolve()): freeze._sha(p) for p in find_inputs(args.work).values() if p}
        outputs = {}
        for mode in ("raw", "registered", "bodies"):
            folder = root / mode
            folder.mkdir(parents=True)
            dsn = folder / "input.dsn"
            dsn.write_bytes(b"input")
            drc = folder / "physical.json"
            rows = [{"type": "holeClearance"}] if mode == bad else []
            if dangling and mode == "bodies":
                rows.append(
                    {"type": "track_dangling", "items": [{"description": f"Track [{dangling}] on TopLayer"}]}
                )
            drc.write_text(
                json.dumps(dict(source="input.dsn", coordinateUnits="mm", violations=rows, unconnectedItems=[]))
            )
            outputs[mode] = dict(dsn_sha256=freeze._sha(dsn), physical_sha256=freeze._sha(drc))
            if mode == changed:
                drc.write_bytes(b"{}")
        (root / "report.json").write_text(json.dumps(dict(inputs=inputs, outputs=outputs)))
        return 0

    def local_review(self, review):
        def proposed(*args, **options):
            options.pop("reference_fit_enabled")
            b, r = pair_job.route_pairs(*args, **options)
            self.assertIsNotNone(b)
            return b, dict(r, reference_search=dict(attempts=1, mode="local"), reference_fit=dict(groups=[]))

        with patch.object(pair_job, "route_adaptive", side_effect=proposed):
            return self.run_job(review, "--adaptive-reference", "--reference-gap", "6")

    def test_rejected_local_repair_falls_back_to_strict_solve(self):
        def review(args, emit):
            return self.review(args, emit, bad="registered" if Path(args.out).parent == self.out else None)

        status, report = self.local_review(review)
        self.assertEqual(status, 0)
        self.assertEqual(report["reference_search"]["mode"], "strict")
        self.assertEqual(report["reference_search"]["attempts"], 2)
        self.assertFalse(report["reference_fit_rejected"]["checks"]["passed"])
        self.assertEqual(report["clearance_review"]["folder"], "strict-retry")
        self.assertEqual(
            (self.out / "tracks.json").read_bytes(),
            (self.out / "strict-retry" / "trial" / "tracks.json").read_bytes(),
        )

    def compared_review(self, *, damaged=False, mismatch=False, twice=False):
        import hashlib
        from dataclasses import replace

        def proposed(*args, **options):
            options.pop("reference_fit_enabled")
            save = options.pop("save_incumbent")
            b, r = pair_job.route_pairs(*args, **options)
            strict = replace(b, segs=list(reversed(b.segs)))
            self.assertNotEqual(pair_job.tracks(b), pair_job.tracks(strict))
            raw = pair_job.tracks(strict)
            sha = hashlib.sha256(pair_job._encode(raw)).hexdigest()
            backup = dict(r, reference_search=dict(attempts=2, mode="strict", reason="first failed"))
            save(b if mismatch else strict, backup)
            decision = dict(mode="compared", attempts=3, comparison=dict(strict_sha256=sha))
            return b, dict(r, reference_search=decision, strict_copper=raw, reference_fit=dict(groups=[]))

        def check(args, emit):
            first = Path(args.out).parent == self.out
            return self.review(args, emit, bad="raw" if first or twice else None, changed="bodies" if damaged else None)

        with patch.object(pair_job, "route_adaptive", side_effect=proposed):
            return self.run_job(check, "--adaptive-reference", "--reference-gap", "6")

    def test_compared_route_rolls_back_to_its_exact_retained_alternative(self):
        status, r = self.compared_review()
        self.assertEqual(status, 0)
        self.assertEqual(r["reference_search"]["mode"], "strict")
        self.assertFalse(r["reference_choice_rejected"]["checks"]["passed"])
        self.assertEqual(r["clearance_review"]["folder"], "strict-backup")
        self.assertNotIn("reference_fit", r)
        self.assertNotIn("strict_copper", r)
        delivered = (self.out / "tracks.json").read_bytes()
        self.assertEqual(delivered, (self.out / "strict-backup/trial/tracks.json").read_bytes())
        self.assertNotEqual(delivered, (self.out / "trial/tracks.json").read_bytes())

    def test_compared_route_no_export_after_two_rejections(self):
        status, r = self.compared_review(twice=True)
        self.assertEqual(status, 1)
        self.assertFalse(r["clearance_review"]["passed"])
        self.assertFalse((self.out / "tracks.json").exists())
        self.assertFalse((self.out / "patch.json").exists())

    def test_compared_route_no_fallback_on_corrupt_review(self):
        status, _ = self.compared_review(damaged=True)
        self.assertEqual(status, 1)
        self.assertFalse((self.out / "strict-backup").exists())
        self.assertFalse((self.out / "tracks.json").exists())

    def test_compared_route_no_fallback_on_wrong_strict_copper(self):
        status, r = self.compared_review(mismatch=True)
        self.assertEqual(status, 1)
        self.assertIn("strict copper", r["reason"])
        self.assertFalse((self.out / "strict-backup").exists())
        self.assertFalse((self.out / "tracks.json").exists())

    def test_damaged_manifest_cannot_start_strict_retry(self):
        status, report = self.local_review(lambda *a, **kw: self.review(*a, **kw, changed="bodies"))
        self.assertEqual(status, 1)
        self.assertFalse(report["accepted"])
        for f in ("strict-retry", "tracks.json", "patch.json"):
            self.assertFalse((self.out / f).exists())

    def test_positive_review_publishes_same_bytes(self):
        status, report = self.run_job(self.review)
        self.assertEqual(status, 0)
        self.assertTrue(report["accepted"] and report["clearance_review"]["passed"])
        self.assertTrue((self.out / "patch.json").is_file())
        self.assertEqual(
            (self.out / "tracks.json").read_bytes(), (self.out / "trial" / "tracks.json").read_bytes()
        )

    def expect_rejection(self, check):
        status, report = self.run_job(check)
        self.assertEqual(status, 1)
        self.assertFalse(report["accepted"])
        self.assertFalse(report["clearance_review"]["passed"])
        self.assertNotIn("outputs", report)
        self.assertFalse((self.out / "tracks.json").exists())
        self.assertFalse((self.out / "patch.json").exists())
        return report

    def test_one_bad_representation_blocks_export(self):
        report = self.expect_rejection(lambda *a, **kw: self.review(*a, **kw, bad="bodies"))
        self.assertIn("holeClearance", report["clearance_review"]["modes"]["bodies"]["violations"])

    def test_dangling_target_blocks_export_without_spacing_violation(self):
        report = self.expect_rejection(lambda *a, **kw: self.review(*a, **kw, dangling="LANE+"))
        self.assertIn("dangling copper", report["reason"])

    def test_existing_unrelated_track_warning_is_preserved(self):
        status, report = self.run_job(lambda *a, **kw: self.review(*a, **kw, dangling="LANE+1"))
        self.assertEqual(status, 0)
        self.assertEqual(report["clearance_review"]["modes"]["bodies"]["violations"], {"track_dangling": 1})
        self.assertEqual(report["clearance_review"]["landings"]["changed_track_nets"], ["LANE+", "LANE-"])

    def test_return_via_position_uses_dsn_offset_and_rounding(self):
        from free_router.model import Via

        a, b = opposite_row(), opposite_row()
        b.source["dsn_to_board_offset"] = (10, -20)
        b.vias.append(Via("GND", 614.9, 1705.55, 18, 8))
        item = dict(description="Via [GND]", pos={"x": 15.36, "y": 43.83})
        drc = dict(
            coordinateUnits="mm", violations=[dict(type="via_dangling", items=[item])], unconnectedItems=[]
        )
        with self.assertRaisesRegex(ValueError, "via is dangling"):
            freeze.landing_review(drc, a, b)
        a.vias.extend(b.vias)
        self.assertEqual(freeze.landing_review(drc, a, b)["new_or_moved_vias"], 0)

    def test_modified_nonraw_report_blocks_export(self):
        report = self.expect_rejection(lambda *a, **kw: self.review(*a, **kw, changed="registered"))
        self.assertIn("Changed frozen DRC", report["reason"])

    def test_failed_checker_blocks_export(self):
        self.expect_rejection(TimeoutError("interrupted"))

    def job_with_fallback(self, review):
        solve = pair_job.route_pairs

        def optional(*args, **kw):
            candidate, report = solve(*args, **kw)
            kw["save_incumbent"](candidate, report)
            # A different serialization allows us to identify each reviewed
            # snapshot while preserving all explicit junctions.
            from dataclasses import replace

            proposal = replace(candidate, segs=list(reversed(candidate.segs)))
            return proposal, dict(report, pair_exchanges=[dict(accepted=True)])

        with patch.object(pair_job, "route_pairs", side_effect=optional):
            return self.run_job(review)

    def test_recheck_incumbent_on_verified_exchange_failure(self):
        def check(args, emit):
            return self.review(args, emit, bad="registered" if Path(args.out).parent == self.out else None)

        status, r = self.job_with_fallback(check)
        self.assertEqual(status, 0)
        self.assertTrue(r["accepted"])
        self.assertFalse(r["exchange_rejected"]["checks"]["passed"])
        self.assertEqual(r["clearance_review"]["folder"], "recovery")
        saved = (self.out / "tracks.json").read_bytes()
        self.assertEqual(saved, (self.out / "recovery" / "trial" / "tracks.json").read_bytes())
        self.assertNotEqual(saved, (self.out / "trial" / "tracks.json").read_bytes())
        self.assertTrue((self.out / "patch.json").exists())

    def test_unverified_failure_cannot_trigger_recovery(self):
        status, r = self.job_with_fallback(lambda *a, **kw: self.review(*a, **kw, changed="bodies"))
        self.assertEqual(status, 1)
        self.assertFalse(r["accepted"])
        self.assertIn("Changed frozen DRC", r["reason"])
        for name in ("tracks.json", "patch.json", "recovery"):
            self.assertFalse((self.out / name).exists())

    def test_both_rejected_no_export(self):
        status, r = self.job_with_fallback(lambda *a, **kw: self.review(*a, **kw, bad="bodies"))
        self.assertEqual(status, 1)
        self.assertIn("exchange_rejected", r)
        self.assertFalse(r["clearance_review"]["passed"])
        self.assertFalse((self.out / "tracks.json").exists())
        self.assertFalse((self.out / "patch.json").exists())

    def test_corridor_balancing_and_exchange_each_recover_their_own_snapshot(self):
        solve = pair_job.route_pairs
        stages = []

        def trial(*args, **kw):
            board, first = solve(*args, **kw)
            kw["save_incumbent"](board, first)
            exchanged = dict(first, pair_exchanges=[dict(accepted=True)])
            kw["save_incumbent"](board, exchanged)
            balanced = dict(exchanged, return_balance=dict(changes=[]))
            kw["save_incumbent"](board, balanced)
            joint = dict(balanced, return_corridor=dict(edits=[]))
            kw["save_incumbent"](board, joint)
            slides = dict(joint, pair_via_slides=dict(groups=[]))
            kw["save_incumbent"](board, slides)
            return board, dict(slides, return_corner=dict(lines=[]))

        def check(args, emit):
            stages.append(Path(args.out).parent.name)
            return self.review(args, emit, bad=None if stages[-1] == "recovery" else "registered")

        with patch.object(pair_job, "route_pairs", side_effect=trial):
            status, report = self.run_job(check)
        self.assertEqual(status, 0)
        self.assertEqual(
            stages,
            ["result", "before-corner", "before-slides", "before-corridor", "before-balance", "recovery"],
        )
        self.assertFalse(report["return_corner_rejected"]["checks"]["passed"])
        self.assertNotIn("return_corner", report)
        self.assertFalse(report["pair_via_slides_rejected"]["checks"]["passed"])
        self.assertNotIn("pair_via_slides", report)
        self.assertFalse(report["return_corridor_rejected"]["checks"]["passed"])
        self.assertNotIn("return_corridor", report)
        self.assertFalse(report["return_balance_rejected"]["checks"]["passed"])
        self.assertFalse(report["exchange_rejected"]["checks"]["passed"])
        self.assertNotIn("return_balance", report)
        self.assertEqual(report["clearance_review"]["folder"], "recovery")
