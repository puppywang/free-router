"""Regressions for calibrated ground clearance in cold pair routing."""

import json
import unittest
from dataclasses import replace
from itertools import product
from pathlib import Path

from test_branch_route import fixture
from test_crossover import opposite_row
from test_route_pairs import corridor

from bench.compare_plane_feedback import distances, rounding_sensitivity
from bench.trial_view import calibrated_sites
from free_router import branch_route, plane_feedback
from free_router.coupled_maze import State
from free_router.crossover import CrossoverMaze
from free_router.fill_fit import crossings
from free_router.io_easyeda import load_workdir
from free_router.model import Seg, Via
from free_router.paired_channel import Channel
from free_router.si import PlaneMap, run_si
from free_router.signal_maze import SignalTree, _record, _reserve
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole


def profile():
    return {
        "net": "GND",
        "via_size_mil": [18, 8],
        "guard_mil": 9.2,
        "clearance_mil": 9.1,
        "measured_mil": {"Inner1": 9.1, "Inner2": 8.9},
        "document": "pcb",
        "source_sha256": "a" * 64,
    }


class TestFeedback(unittest.TestCase):
    def test_same_pair_and_ground_in_both_orders(self):
        board = corridor()
        reference = hole(Via("GND", 26, 0, 18, 8))
        signal = hole(Via("LANE-", 0, 0, 18, 8))
        line = trace(Seg("LANE+", "Top", -12, 18, 13, 18, 5))
        board.source["pair_reference_gap"] = 12.5
        old = SpacingIndex(board)
        old.add(signal)
        self.assertIsNone(old.blocker(line))
        self.assertIsNone(old.blocker(reference))
        board.source["plane_feedback"] = profile()
        for other in (line, reference):
            for a, b in ((signal, other), (other, signal)):
                index = SpacingIndex(board)
                index.add(a)
                self.assertEqual(index.blocker(b), a)
        self.assertAlmostEqual(index.required(line, signal), 6.7)
        self.assertEqual(index.required(line, replace(signal, net="DATA")), 12.5)
        self.assertEqual(index.required(line, reference), 5)
        self.assertEqual(index.required(reference, replace(reference, net="S")), 9.2)
        self.assertEqual(index.required(reference, reference), 5)
        self.assertIsNone(index.blocker(reference))
        self.assertEqual(index.blocker(reference, include_same=True), reference)

    def test_both_polarities_all_crossover_directions(self):
        b = opposite_row()
        b.source["plane_feedback"] = profile()
        maze = CrossoverMaze(
            b, b.diff_pairs[0], budget=2000, via_size=(18, 8), via_limit=2
        )
        for angle, side, sign in product(range(8), (-1, 1), (-1, 1)):
            _, path = maze._exchange(State(21, 0, angle, side, "Top"), "Bottom", sign)
            trial = replace(b, segs=path.segs, vias=path.vias)
            self.assertFalse(crossings(trial, "GND", 9.2), (angle, side, sign))

    def test_edge_mode_adds_half_width_at_generation_and_acceptance(self):
        b = opposite_row()
        feedback = {**profile(), "full_width": True}
        b.source["plane_feedback"] = feedback
        self.assertEqual(plane_feedback.profile(feedback), feedback)
        maze = CrossoverMaze(
            b, b.diff_pairs[0], budget=2000, via_size=(18, 8), via_limit=2
        )
        for direction in range(8):
            _, path = maze._exchange(State(21, 0, direction, 1, "Top"), "Bottom", 1)
            trial = replace(
                b, segs=path.segs, vias=path.vias + [Via("GND", -500, -500, 18, 8)]
            )
            self.assertTrue(plane_feedback.review(trial, feedback)["passed"])
        b.segs = [Seg("LANE+", "Top", -20, 19, 20, 19, 5)]
        b.vias = [Via("LANE-", 0, 0, 18, 8), Via("GND", 50, 0, 18, 8)]
        self.assertTrue(plane_feedback.review(b, profile())["passed"])
        review = plane_feedback.review(b, feedback)
        self.assertFalse(review["passed"])
        self.assertAlmostEqual(review["edge_conflicts"][0]["depth_mil"], 1.7)
        self.assertIsNotNone(SpacingIndex(b).blocker(trace(b.segs[0])))

    def test_whole_candidate_checks_and_mixed_holes(self):
        board = corridor()
        board.vias = [Via("GND", 27.2, 0, 18, 8), Via("LANE-", 0, 0, 18, 8)]
        board.segs = [Seg("LANE+", "Top", -15, 18.2, 15, 18.2, 5)]
        self.assertTrue(plane_feedback.review(board, profile())["passed"])
        board.vias[0] = replace(board.vias[0], x=27.15)
        board.segs[0] = replace(board.segs[0], y1=18, y2=18)
        row = plane_feedback.review(board, profile())
        self.assertFalse(row["passed"])
        self.assertEqual(row["ground_conflicts"], 1)
        self.assertEqual(len(row["centerline_conflicts"]), 1)
        board.vias[0] = replace(board.vias[0], d=15, drill=7)
        with self.assertRaisesRegex(ValueError, "uniform"):
            plane_feedback.review(board, profile())

    def test_reload_and_raster_cannot_weaken_measurement(self):
        b = corridor()
        b.source["plane_feedback"] = plane_feedback.validate(profile(), b.planes)
        b.segs = [Seg("LANE+", "Top", -25, 20, 25, 20, 5)]
        self.assertEqual(PlaneMap(b, {"si_cell_mil": 1}).clear, 9.1)
        for cfg, expected in (
            ({}, 9.1),
            ({"si_plane_clear_mil": 6}, 9.1),
            ({"si_plane_clear_mil": 10}, 10),
        ):
            self.assertEqual(run_si(b, cfg)["config"]["si_plane_clear_mil"], expected)
        for bad in (
            {"net": "GND2"},
            {"guard_mil": 8},
            {"measured_mil": {"Inner1": 9.1}},
            {"via_size_mil": [8, 18]},
        ):
            with self.assertRaises(ValueError):
                plane_feedback.validate({**profile(), **bad}, b.planes)

    def test_mirrored_diagonal_expands_with_measured_wrap(self):
        board = fixture()
        _, surface, plated = branch_route.rows(board, board.diff_pairs[0])
        x, y = branch_route._axes(surface, plated)
        path = next(
            branch_route._fanout(
                surface,
                plated,
                x,
                y,
                5,
                6,
                (18, 8),
                backside=True,
                balance=True,
                compact=True,
                fanout_distance=20.701,
            )
        )
        board.segs, board.vias = path.segs, path.vias
        self.assertEqual(crossings(board, "GND", 9.2, full_width=True), [])

    def test_view_and_independent_projection_expose_edge_overlap(self):
        board = corridor()
        cfg = profile()
        board.source["plane_feedback"] = cfg
        board.segs = [Seg("LANE+", "Top", -15, 19, 15, 19, 5)]
        board.vias = [Via("GND", 28, 0, 18, 8), Via("LANE-", 0, 0, 18, 8)]
        proof = plane_feedback.review(board, cfg)
        review = {"plane_feedback": {"profile": cfg, **proof}}
        data = calibrated_sites(board, review)
        self.assertAlmostEqual(data["ground_margin"], 0.9)
        self.assertAlmostEqual(data["sites"][0]["margin"], -1.6)
        summary = distances(board, cfg)
        self.assertFalse(summary["centerline_conflicts"])
        self.assertEqual(summary["edge_conflicts"], {"HOST": 1})
        self.assertAlmostEqual(summary["edge_margin_mil"], data["sites"][0]["margin"])
        sensitivity = rounding_sensitivity(board, cfg)
        self.assertEqual([r["decimal_places_mil"] for r in sensitivity], [4, 3, 2])
        self.assertFalse(any(r["full_width_guard_met"] for r in sensitivity))
        review["plane_feedback"]["ground_vias"] = 7
        with self.assertRaisesRegex(ValueError, "profile"):
            calibrated_sites(board, review)

    def test_cluster_retries_when_half_width_lattice_misses_via_row(self):
        board = corridor(38, opposite=True)
        board.diff_pairs = []
        # Two bottom tracks leave a 0.2 mil legal strip centred at x=-150.
        # The top pins sit 22 mil away, between sites on a 2.5 mil grid.
        board.segs = [
            Seg("BUS", "Bottom", x, -34, x, 34, 5)
            for x in (-194, -166.6, -133.4, -104, -76, -50)
        ]
        board.source["plane_feedback"] = profile()
        pins = board.nets()
        logs = {n: _record(n) for n in pins}
        records = []
        launches = _reserve(board, pins, sorted(pins), (18, 8), 1, logs, 48000, records)
        self.assertFalse(records[0]["sites"])
        self.assertEqual(set(launches), set(pins))
        self.assertTrue(all(pt[0] == -150 for pt, _, _ in launches.values()))
        self.assertTrue(all(row["checks"] <= 24000 for row in logs.values()))
        self.assertFalse(board.vias)

    def test_supply_branch_cannot_graze_old_via(self):
        board = corridor()
        tree = SignalTree(
            board, "LANE+", SpacingIndex(board), (18, 8), 1, _record("LANE+"), 900
        )
        tree.vias = [Via("LANE+", 0, 0, 18, 8)]
        line = Seg("LANE+", "Top", -16, 12, 8, 12, 8)
        self.assertTrue(tree._cuts_via([line], []))
        self.assertFalse(tree._cuts_via([replace(line, x2=0, y2=0)], []))
        self.assertFalse(tree._cuts_via([replace(line, y1=14, y2=14)], []))


ROOT = Path(__file__).resolve().parents[1] / "runs"
SOURCE = ROOT / "live-20261214/saved.source"
COLD = ROOT / "vl822-batch-20261212/input-lateral"


@unittest.skipUnless(
    SOURCE.is_file() and (COLD / "board.json").is_file(),
    "No editor calibration fixture",
)
class TestMeasuredSource(unittest.TestCase):
    @unittest.skipUnless(
        (ROOT / "feedback-20261214/wrap-review.json").is_file(), "No cold proof"
    )
    def test_round_trip_editor_measurement_and_no_hint_leak(self):
        from bench.audit_pair_trial import verify_plane_feedback
        from free_router.io_easyeda import find_inputs

        job = ROOT / "feedback-20261214/wrap"
        log = json.loads((job / "report.json").read_bytes())
        before = load_workdir(COLD)
        after = load_workdir(job)
        raw = find_inputs(COLD)
        self.assertFalse(before.segs or before.vias)
        profile = after.source["plane_feedback"]
        self.assertNotIn("contacts", profile)
        self.assertNotIn("source", profile)
        proof = verify_plane_feedback(log, before, after, raw)
        self.assertTrue(proof["passed"])
        self.assertEqual(proof["ground_conflicts"], 0)
        self.assertFalse(proof["centerline_conflicts"])
        bad = {**log, "plane_review": {**log["plane_review"], "ground_vias": 1}}
        with self.assertRaisesRegex(ValueError, "readback"):
            verify_plane_feedback(bad, before, after, raw)
        bad = {**log, "plane_feedback": {**log["plane_feedback"], "guard_mil": 6.0}}
        with self.assertRaisesRegex(ValueError, "evidence"):
            verify_plane_feedback(bad, before, after, raw)

    @unittest.skipUnless(
        (ROOT / "feedback-20261214/fixed/tracks.json").is_file(), "No fixed layout run"
    )
    def test_one_new_return_is_sufficient_and_locks_are_respected(self):
        from free_router.parallel_job import _load
        from free_router.reinforce_returns import optimize

        board = _load(ROOT / "feedback-20261214/fixed", 12.5)
        after, plan = optimize(board, target=80)
        self.assertEqual(len(after.vias), len(board.vias) + 1)
        self.assertEqual(after.vias[:-1], board.vias)
        self.assertEqual(after.segs, board.segs)
        self.assertLessEqual(plan["groups"][0]["after_mil"], 80)
        same, empty = optimize(after, target=80)
        self.assertIs(same, after)
        self.assertFalse(empty["groups"])
        with self.assertRaisesRegex(ValueError, "Locked"):
            optimize(board, target=80, locked={"GND"})

    def test_stagger_expands_symmetrically_across_channel(self):
        b = load_workdir(COLD)
        dp = next(d for d in b.diff_pairs if d["name"] == "DP17")

        def sites(full):
            b.source["plane_feedback"] = {**profile(), "full_width": full}
            return next(Channel(b, dp, via=(18, 8)).exits(-450))

        regular = sites(False)
        wide = sites(True)
        for (a, b), (x, y) in zip(zip(*regular), zip(*wide), strict=True):
            self.assertAlmostEqual(a + b, x + y)
            self.assertAlmostEqual(abs(x - y) - abs(a - b), dp["width_mil"] / 2)

    def test_actual_copper_and_net_binding(self):
        b = load_workdir(COLD)
        raw = json.loads((COLD / "board.json").read_bytes())
        source = SOURCE.read_text(encoding="utf-8")
        model = plane_feedback.calibrate(b, raw, source, [18, 8])
        self.assertAlmostEqual(model["clearance_mil"], 9.1)
        self.assertEqual(set(model["measured_mil"]), {"Inner1", "Inner4"})
        for layer in model["contacts"].values():
            self.assertEqual(len(layer["partial_annuli"]), 12)
            self.assertEqual(layer["other_net_antipads"], 105)
        with self.assertRaisesRegex(ValueError, "size"):
            plane_feedback.calibrate(b, raw, source, [15, 7])
        with self.assertRaisesRegex(ValueError, "rebuilt"):
            plane_feedback.calibrate(
                b, raw, source.replace('"type":"POURED"', '"type":"UNKNOWN"'), [18, 8]
            )
        raw["comps"][0]["pins"][0]["net"] = "bad"
        with self.assertRaisesRegex(ValueError, "pad nets"):
            plane_feedback.calibrate(b, raw, source, [18, 8])
