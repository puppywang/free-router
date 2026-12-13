"""Numerics, hard constraints and integration of the two-ended transition fit."""

import math
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import numpy as np
from test_prefix_fit import Z, simple

from bench.audit_pair_trial import read
from bench.audit_transition_balance import compare
from bench.refine_return_windows import load
from free_router import transition_balance as tb
from free_router import transition_check as tc
from free_router import transition_limits as limits
from free_router.bundle_job import tracks
from free_router.model import Seg, Via
from free_router.phase import _masked
from free_router.si import _uncoupled
from free_router.spacing import trace
from free_router.via_relief import hole


class SpanDerivatives(unittest.TestCase):
    def test_end_disc_motion(self):
        s = Seg("P", "Top", 0, 0, 24, 0, 5)
        t = Seg("N", "Top", 7, 10, 15, 10, 5)
        zero = np.zeros((2, 2))
        free = {("N", p): np.eye(2) for p in ((7, 10), (15, 10))}
        derivative = tb._span(s, [t], 12, free, zero)
        np.testing.assert_allclose(derivative, [0, -20 / math.sqrt(44)], atol=1e-8)
        for sign in (-1, 1):
            h = sign * 1e-5
            moved = replace(t, y1=10 + h, y2=10 + h)
            a, b = (_uncoupled(s, [q], [], 12, 0)[0] for q in (t, moved))
            self.assertAlmostEqual((a - b) / h, derivative[1], places=4)

    def test_feedback_is_in_the_original_coordinate_system(self):
        b, _ = simple()
        dp = b.diff_pairs[0]
        pitch = dp["width_mil"] + dp["gap_mil"]
        p, n = dp["p"], dp["n"]
        s = Seg(p, "Top", 0, 0, 5 * pitch, 0, 5)
        arm = Seg(n, "Top", pitch, pitch / 2, 2 * pitch, pitch / 2, 5)
        b.segs = [s, arm]
        free = {(n, xy): np.eye(2) for xy in [(arm.x1, arm.y1), (arm.x2, arm.y2)]}
        m = (np.zeros(2), [], [], free, {0: s, 1: arm}, {})
        x = np.array([0.0, pitch / 3])
        t = replace(b, segs=[s, replace(arm, y1=arm.y1 + x[1], y2=arm.y2 + x[1])])
        cuts = tb._feedback(dp, m, t, x, tb.parallel_fit.measure(b, dp))
        self.assertTrue(cuts)
        self.assertTrue(all(0 <= rhs < row @ x for row, rhs in cuts))
        self.assertEqual(tb._feedback(dp, m, b, np.zeros(2), tb.parallel_fit.measure(b, dp)), [])

    def test_later_round_cannot_consume_a_covered_lead(self):
        from free_router.prefix_fit import _via_clearance

        # An annulus intersects the outgoing cap, but that overlap is
        # contained in the incoming straight. A second round must keep it so.
        via = Via("P", 0, 0, 18, 8)
        lead = Seg("P", "Top", 10.5, 0, 0, 0, 5.45)
        arm = Seg("P", "Top", 10.5, 0, 20.5, 10, 5.45)
        for relaxed in (True, False):
            limits = []
            free = {("P", q): np.eye(2) for q in ((10.5, 0), (20.5, 10))}
            model = (np.zeros(2), [], limits, free, {0: lead, 1: arm}, {0: via})
            _via_clearance(model, 6, masked_caps=relaxed)
            self.assertTrue(any(a @ [-1, 0] > h for a, h in limits))
            self.assertTrue(all(a @ [-0.1, 0] < h for a, h in limits))

    def test_union_clipping_and_layers(self):
        s = Seg("P", "Top", 0, 0, 30, 0, 5)
        parts = [
            Seg("N", "Top", -5, 3, 5, 3, 5),
            Seg("N", "Top", 6, 3, 10, 3, 5),
            Seg("N", "Top", 28, 4, 27, 4, 5),
            Seg("N", "Bottom", 0, 0, 30, 0, 5),
        ]
        for line in (s, replace(s, x1=30, x2=0)):
            intervals = list(tb._windows(line, parts, 5))
            self.assertEqual(len(intervals), 2)
            self.assertAlmostEqual(
                sum(y - x for x, _, y, _ in intervals), 30 - _uncoupled(line, parts, [], 5, 0)[0]
            )

    def test_round_caps_are_covered_only_on_a_direct_outgoing_elbow(self):
        v = hole(Via("P", 0, 0, 18, 8))
        for x, y, expected in ((10.5, 10, True), (9.9, 10, False), (10.5, 0, False), (10.5, -10, False)):
            lead = Seg("P", "Top", x, 0, 0, 0, 5.45)
            arm = Seg("P", "Top", x, 0, x + y, 10, 5.45)
            self.assertEqual(_masked(v, trace(arm), [lead]), expected)
            self.assertFalse(_masked(v, trace(arm), [replace(lead, layer="Bottom")]))
            self.assertFalse(_masked(v, trace(arm), [replace(lead, w=4)]))
        self.assertFalse(_masked(v, trace(arm), []))


class Bounds(unittest.TestCase):
    def test_equality_and_sparse_dual(self):
        x, y = np.eye(2)
        rows = [(x, 10), (-x, 10), (y, 10), (-y, 10), (2 * x, 3)]
        answer = limits.bound(x + y, [x - y], rows, 10)
        self.assertAlmostEqual(answer["primal_mil"], 3)
        self.assertAlmostEqual(answer["upper_mil"], 3)
        self.assertAlmostEqual(answer["weights"][4], 1)
        self.assertLess(answer["residual_mil"], 1e-8)

    def test_stationary_and_unknown(self):
        x, y = np.eye(2)
        rows = [(x, 10), (-x, 10), (y, 10), (-y, 10), (x, 0)]
        self.assertAlmostEqual(limits.bound(x, [], rows, 10)["upper_mil"], 0)
        self.assertIsNone(limits.bound(x, [], rows, 10, budget=0))
        with self.assertRaisesRegex(ValueError, "bounds"):
            limits.bound(x, [], rows[:3], 10)
        with self.assertRaisesRegex(ValueError, "bound"):
            limits.bound(x, [], rows, 3)

    def test_known_reachable_upper_bound(self):
        b, _ = simple()
        result = limits.explain(b, Z)
        self.assertEqual(result["HOST"]["status"], "needs_replay")
        self.assertAlmostEqual(result["HOST"]["max_gain_mm"], 0.3048)
        self.assertEqual(limits.explain(b, Z, locked=["LANE-"]), {})


class Balance(unittest.TestCase):
    def test_walk_both_directions_and_polarities(self):
        for flip in [False, True]:
            b, _ = simple()
            if flip:
                b.segs = [replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1) for s in b.segs[::-1]]
                b.vias.reverse()
                d = b.diff_pairs[0]
                d["p"], d["n"] = d["n"], d["p"]
            old = tracks(b)
            t, p = tb.optimize(b, Z)
            self.assertEqual(tracks(b), old)
            self.assertAlmostEqual(tc.review(b, t, p, Z, [])["gain_mm"], 0.3048)
            groups = {a["pair"]: a for a in p["groups"]}
            pairs, _ = compare(b, t, Z, groups)
            self.assertAlmostEqual(pairs["HOST"][1]["peak_mm"], 0.0)
            self.assertEqual(tb.optimize(t, Z)[1]["groups"], [])

    def test_locks_budget_and_reach(self):
        b, _ = simple()
        for opts in ({"locked": ["LANE+"]}, {"budget": 0}, {"budget": 31}):
            t, p = tb.optimize(b, Z, **opts)
            self.assertIs(t, b)
            self.assertFalse(p["groups"])
        for opts in ({"budget": False}, {"reach": float("nan")}, {"budget": -5}, {"reach": 65}):
            with self.assertRaises(ValueError):
                tb.optimize(b, Z, **opts)
        b.source.update(spec={"prewires": {"vias": [{"net": "LANE-"}]}})
        self.assertIs(tb.optimize(b, Z)[0], b)

    def test_rounds_share_original_bounds(self):
        b, _ = simple()
        for invalid in (0, True, 9, 1.2):
            with self.assertRaisesRegex(ValueError, "passes"):
                tb.optimize(b, Z, passes=invalid)
        for reach in (2, 5, 12):
            t, p = tb.optimize(b, Z, passes=8, reach=reach)
            self.assertLessEqual(p["stats"]["pivots"], p["budget"])
            self.assertEqual(len(p["groups"]), 1)
            proof = tc.review(b, t, p, Z, [])
            self.assertLessEqual(proof["max_axis_move_mil"], reach + 1e-6)
            self.assertAlmostEqual(tb._travel(b, t, p["groups"][0]), proof["max_axis_move_mil"])
            self.assertAlmostEqual(proof["gain_mm"], min(12, reach * 2) * 0.0254, places=5)

    def test_report_rejects_partial_proof(self):
        b, _ = simple()
        t, p = tb.optimize(b, Z)
        for key, value in (("reach_mil", 0), ("locked", ["LANE-"])):
            with self.assertRaises(ValueError):
                tc.review(b, t, dict(p, **{key: value}), Z, [])
        bad = deepcopy(p)
        bad["groups"][0]["after"]["peak_mm"] = 1.0
        with self.assertRaisesRegex(ValueError, "prefix"):
            tc.review(b, t, bad, Z, [])
        bad = deepcopy(p)
        bad["groups"][0]["signal_vias"].pop()
        with self.assertRaisesRegex(ValueError, "via"):
            tc.review(b, t, bad, Z, [])
        bad = deepcopy(p)
        bad["groups"][0]["coverage"]["p"]["parallel_mm"] += 2.0
        with self.assertRaisesRegex(ValueError, "Coverage"):
            tc.review(b, t, bad, Z, [])

    def test_rejects_changed_drill(self):
        b, _ = simple()
        t, p = tb.optimize(b, Z)
        t.vias[0] = replace(t.vias[0], drill=5.0)
        with self.assertRaisesRegex(ValueError, "geometry"):
            tc.review(b, t, p, Z, [])


@unittest.skipUnless(Path("runs/phase-20261213/final/report.json").is_file(), "Optional six-layer snapshot")
class Archive(unittest.TestCase):
    @unittest.skipUnless(
        Path("runs/phase-20261213/feedback/report.json").is_file(), "Optional four-pass snapshot"
    )
    def test_refined_routing(self):
        root = Path("runs/phase-20261213/feedback")
        t = load(root, 12.5)
        b = load(Path("runs/parallel-20261213/rebuilt"), 12.5)
        z = read(Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"))
        series = read(Path("runs/vl822-tool-limit-20261212/channels.json"))
        p = read(root / "report.json")["plan"]
        proof = tc.review(b, t, p, z, series)
        self.assertLess(proof["pairs"]["DP6"]["peak_mm"], 0.867)
        self.assertLessEqual(proof["max_axis_move_mil"], p["reach_mil"] + 1e-6)
        self.assertLessEqual(p["stats"]["pivots"], p["budget"])
        group = next(g for g in p["groups"] if g["pair"] == "DP6")
        self.assertGreater(group["feedback_round"], 0)
        self.assertGreater(p["stats"]["coverage_cuts"], 0)
        single = read(Path("runs/phase-20261213/final/report.json"))["audit"]
        self.assertLess(proof["pairs"]["DP6"]["peak_mm"], single["pairs"]["DP6"]["peak_mm"])
        self.assertGreater(proof["parallel_gain_mm"], 0.46)

    @unittest.skipUnless(
        Path("runs/phase-20261213/refined/trial/tracks.json").is_file(),
        "Optional rejected candidate",
    )
    def test_reject_late_loss_of_annulus_cover(self):
        original = load(Path("runs/parallel-20261213/rebuilt"), 12.5)
        rejected = load(Path("runs/phase-20261213/refined/trial"), 12.5)
        nets = {s.net for s, t in zip(original.segs, rejected.segs, strict=True) if s != t}
        self.assertNotEqual(tc._signatures(original, nets, nets), tc._signatures(rejected, nets, nets))
        z = read(Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"))
        plan = read(Path("runs/phase-20261213/final/report.json"))["plan"]
        with self.assertRaisesRegex(ValueError, "Changed contact"):
            tc.review(original, rejected, plan, z, [])

    def test_actual_routing(self):
        b = load(Path("runs/parallel-20261213/rebuilt"), 12.5)
        z = read(Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"))
        series = read(Path("runs/vl822-tool-limit-20261212/channels.json"))
        t, p = tb.optimize(b, z, series)
        root = Path("runs/phase-20261213/final")
        self.assertEqual(tracks(t), read(root / "tracks.json"))
        self.assertEqual(p, read(root / "report.json")["plan"])
        proof = tc.review(b, t, p, z, series)
        self.assertEqual((proof["moved_signal"], proof["moved_ground"]), (8, 3))
        self.assertAlmostEqual(proof["pairs"]["DP6"]["peak_mm"], 0.870091, places=5)
        self.assertLess(proof["pairs"]["DP17"]["peak_mm"], 0.654)
        self.assertGreater(proof["parallel_gain_mm"], 0.46)
        r = limits.explain(b, z)
        self.assertLess(r["DP12"]["max_gain_mm"], 1e-6)
        self.assertLess(r["DP8"]["max_gain_mm"], 0.005)
        for g in p["groups"]:
            self.assertGreaterEqual(
                r[g["pair"]]["max_gain_mm"] + 1e-6, g["before"]["peak_mm"] - g["after"]["peak_mm"]
            )
