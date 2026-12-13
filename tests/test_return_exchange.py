"""A shorter single-transition signal can fund one isolated ground return."""

import unittest
from copy import deepcopy
from dataclasses import replace

from test_joint_board import RUNS, Z_FILE, read
from test_signal_maze import add, blank

from bench import audit_return_exchange as audit
from free_router import return_exchange as re
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.model import Via
from free_router.si import run_si
from free_router.spacing import editor_gaps

BASE = RUNS / "access-20261212"
AFTER = RUNS / "reuse-20261212"


class ReturnExchangeTests(unittest.TestCase):
    def test_references_with_different_nets_require_a_capacitor(self):
        b = blank()
        p = dict(need="via", missing=False, plane_nets=["GND"], refs=["Inner1/GND", "Inner2/GND"])
        report = dict(ground_targets={"GND": {}}, return_paths=[p])
        self.assertEqual(re._available(b, report, []), {"GND": [p]})
        self.assertFalse(re._available(b, report, ["GND"]))
        for detail in [
            dict(need="cap"),
            dict(plane_nets=["+3V3", "GND"]),
            dict(missing=True),
            dict(refs=["Inner1/GND", "Other/GND"]),
        ]:
            self.assertFalse(re._available(b, dict(report, return_paths=[p | detail]), []))

    def test_never_release_a_protected_or_paired_via(self):
        b = blank()
        add(b, "ACT", [("Top", -100, 0), ("Bottom", 100, 0)])
        b.vias = [Via("ACT", -40, 0, 18, 8), Via("ACT", 40, 0, 18, 8)]
        row = dict(net="ACT", vias=2)
        data = dict(signals=[row])
        self.assertEqual(list(re._donors(b, data, [])), [("ACT", (18, 8))])
        for extra in [
            dict(signals=[dict(row, stitch_exchange={"id": 1})]),
            dict(rail_targets={"ACT": 1}),
            dict(return_paths=[dict(net="ACT")]),
        ]:
            self.assertFalse(list(re._donors(b, data | extra, [])))
        self.assertFalse(list(re._donors(b, data, ["ACT"])))
        self.assertFalse(list(re._donors(replace(b, diff_pairs=[dict(p="ACT", n="B")]), data, [])))
        self.assertFalse(list(re._donors(replace(b, vias=[b.vias[0], replace(b.vias[1], drill=7)]), data, [])))

    @unittest.skipUnless((BASE / "joint12" / "report.json").exists(), "Optional six-layer design missing")
    def test_two_returns_without_adding_holes_or_altering_the_pairs(self):
        from free_router.branch_route import editor_profile

        folder = BASE / "joint12"
        b = load_workdir(folder)
        cfg = read(folder / "drc_rules.json")
        report = read(folder / "report.json")
        z = read(Z_FILE)
        b.source.update(editor_gaps=editor_gaps(cfg), pair_reference_gap=12, **editor_profile(cfg))
        initial = tracks(b)
        self.assertIsNone(re.optimize(b, report, ["GND"], z, 120000))
        self.assertIsNone(re.optimize(b, report, [], z, 3))
        q, trial = re.optimize(b, report, [], z, 120000)
        self.assertEqual(initial, tracks(b))
        self.assertNotIn("return_exchange", report)
        self.assertEqual(trial["pairs"], report["pairs"])
        self.assertEqual(len(q.vias), len(b.vias))
        self.assertEqual(len(trial["return_exchange"]["events"]), 2)
        self.assertLessEqual(trial["return_exchange"]["checks"], 64000)
        self.assertLess(max(x["nearest_mil"] for x in trial["return_paths"]), 67)
        restored, _ = audit.restore(q, trial["return_exchange"], tracks(q))
        self.assertEqual(tracks(restored), initial)
        self.assertIsNone(re.optimize(q, trial, [], z, 120000))

    @unittest.skipUnless((AFTER / "fixed12" / "report.json").exists(), "Optional fixed-layout trial missing")
    def test_verified_geometry_and_edited_proof(self):
        from free_router.branch_route import editor_profile

        folder = AFTER / "fixed12"
        b = load_workdir(folder)
        cfg = read(folder / "drc_rules.json")
        b.source.update(editor_gaps=editor_gaps(cfg), pair_reference_gap=12, **editor_profile(cfg))
        report = read(folder / "report.json")
        z = read(Z_FILE)
        si = run_si(b)

        def verify(item):
            return audit.review(b, item, si, replace(b, segs=[], vias=[]), z)

        prev, _, _, facts = verify(report)
        self.assertTrue(facts["events"])
        self.assertEqual(tracks(prev), read(BASE / "refit12" / "tracks.json"))
        for key, arg in [("new_max_mil", 0), ("signal", "GND"), ("site", [0, 0])]:
            wrong = deepcopy(report)
            wrong["return_exchange"]["events"][0][key] = arg
            with self.assertRaises(ValueError):
                verify(wrong)
        wrong = deepcopy(report)
        wrong["return_exchange"]["old"]["lines"][0][1][2] += 1
        with self.assertRaisesRegex(ValueError, "baseline"):
            verify(wrong)
        with self.assertRaisesRegex(ValueError, "mode|Unexpected"):
            verify(dict(report, options=dict(report["options"], return_exchange_enabled=False)))

    def test_cross_plane_link_designs_do_not_add_ineffective_ground_stitches(self):
        for key in ("rc", "h"):
            root = RUNS / "tree-neck-20261212" / (key + "-pipeline")
            if not (root / "report.json").exists():
                self.skipTest("Optional link designs missing")
            board = load_workdir(root / read(root / "report.json")["candidate"])
            si = run_si(board)
            self.assertGreater(len(si["return_paths"]), 0)
            self.assertTrue(all(p["need"] == "cap" for p in si["return_paths"]))
            self.assertFalse(
                re._available(board, dict(ground_targets=board.planes, return_paths=si["return_paths"]), [])
            )
