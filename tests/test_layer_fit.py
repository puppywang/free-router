"""Joint differential transition fit and reverse geometry checks."""

import itertools
import json
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from test_route_pairs import Z as FOUR
from test_route_pairs import corridor

from bench import audit_layer_fit
from free_router import fit_stitch, layer_fit, linear_move
from free_router.branch_route import editor_profile
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.link_job import read
from free_router.model import Seg, Via
from free_router.si import run_si
from free_router.spacing import editor_gaps


class LinearMoveTests(unittest.TestCase):
    def test_signed_coordinates_and_redundant_equalities(self):
        x, y = np.eye(2)
        constraints = [(x, 4), (-x, 6), (y, 5), (-y, 4)]
        result, pivots = linear_move.maximize(y - x, [x + y, 2 * (x + y)], constraints, 10)
        np.testing.assert_allclose(result, [-5, 5])
        self.assertGreater(pivots, 0)
        self.assertIsNone(linear_move.maximize(y - x, [x, y], constraints, 10))
        self.assertIsNone(linear_move.maximize(y - x, [], constraints, 1))
        self.assertIsNone(linear_move.maximize(y, [], [(x, 2)], 10))
        self.assertIsNone(linear_move.maximize(x, [], [(x, -1)], 10))

    def test_stationary_optimum_can_return_its_work_count_but_not_a_partial_solve(self):
        x = np.ones(1)
        rows = [(x, 0.0), (-x, 1.0)]
        self.assertIsNone(linear_move.maximize(x, [], rows, 8))
        vector, count = linear_move.maximize(x, [], rows, 8, allow_stationary=True)
        np.testing.assert_allclose(vector, [0.0])
        self.assertLess(count, 8)
        self.assertIsNone(linear_move.maximize(x, [], rows, 1, allow_stationary=True))

    def test_against_intersections_of_all_boundary_lines(self):
        rng = np.random.default_rng(42)
        for _ in range(40):
            ax = np.vstack([np.eye(2), -np.eye(2), rng.normal(size=(6, 2))])
            b = rng.uniform(0.01, 5, len(ax))
            cost = rng.normal(size=2)
            corners = []
            for i, j in itertools.combinations(range(len(ax)), 2):
                A = ax[[i, j]]
                if abs(np.linalg.det(A)) > 1e-10:
                    corner = np.linalg.solve(A, b[[i, j]])
                    if np.all(ax @ corner <= b + 1e-8):
                        corners.append(cost @ corner)
            x, _ = linear_move.maximize(cost, [], list(zip(ax, b)), 40)
            self.assertAlmostEqual(max(corners), cost @ x, places=7)

    def test_circular_constraint_keeps_the_original_site(self):
        offset = np.array([-3.0, 4.0])
        rows = list(layer_fit._disk(np.eye(2), offset, 5))
        for angle in np.linspace(0, 6, 17):
            result = linear_move.maximize(np.array([np.cos(angle), np.sin(angle)]), [], rows, 50)
            if result:
                self.assertLessEqual(np.linalg.norm(offset + result[0]), 5 + 1e-8)

    def test_windows_project_to_separate_half_planes(self):
        def rect(a, b, c, d):
            return (a, b, c, d), [(a, b), (c, b), (c, d), (a, d)]

        outer = rect(-100, -100, 100, 100)
        fills = {"A": [(outer, [rect(12, -20, 16, 20)])], "B": [(outer, [rect(-20, 14, 20, 18)])]}
        x, y = np.eye(2)
        v = Via("GND", 0, 0, 18, 8)
        limits = list(fit_stitch.support(v, ["A", "B"], fills, np.eye(2), 16))
        answer, _ = linear_move.maximize(x + y, [], limits, 32)
        np.testing.assert_allclose(answer, [2.998, 4.998], atol=1e-8)
        with self.assertRaises(ValueError):
            list(fit_stitch.support(replace(v, x=3.1), ["A"], fills, np.eye(2), 16))

    def test_shared_and_already_moved_returns_are_fixed(self):
        b = corridor(95, True)
        b.vias = [Via("GND", 0, 0, 18, 8)]
        options = {0: ("host", 0, {"A": []})}
        grounds = {("P", (20, 0)): (0, 0)}
        r = {"return_paths": [dict(net="Q", at=(0, 30), plane_nets=["GND"], nearest_mil=30)]}
        self.assertEqual(fit_stitch.select(b, options, r, grounds, set()), {})
        r["return_paths"].clear()
        self.assertIn(0, fit_stitch.select(b, options, r, grounds, set()))
        self.assertEqual(fit_stitch.select(b, options, r, grounds, {0}), {})


class PlatedOnlyTests(unittest.TestCase):
    def test_staggered_vias_without_ground_pins_or_project_files(self):
        b = corridor(95, True)
        dp = b.diff_pairs[0]
        b.source.update(tracks="in-memory", hole_gap_mil=8, editor_gaps={("Track", "Via"): 5})
        for sign, net in ((1, dp["p"]), (-1, dp["n"])):
            x, y = 6 * sign, 10 * sign
            b.segs.extend((Seg(net, "Top", -172, y, x, y, 5), Seg(net, "Bottom", x, y, 172, y, 5)))
            b.vias.append(Via(net, x, y, 12, 6))
        b.vias.extend([Via("GND", 0, 40 * t, 15, 7) for t in (1, -1)])
        old = layer_fit.quality(b, dp, FOUR)
        self.assertEqual(old["layer_mismatch_mm"], 0.3)
        report = dict(
            ground_targets={"GND": {}},
            pairs=[dict(name="HOST", after=old)],
            targets=["HOST"],
            options={"layer_fit_enabled": True, "locked": []},
        )
        result, new = layer_fit.optimize(b, report, FOUR, [], [], 1600)
        pair = new["pairs"][0]["after"]
        self.assertEqual(pair["layer_mismatch_mm"], 0)
        self.assertAlmostEqual(pair["path"]["skew_mm"], 0)
        self.assertEqual(result.vias[2:], b.vias[2:])
        with patch.object(audit_layer_fit, "read", return_value=tracks(result)):
            restored, _, _, _, _ = audit_layer_fit.review(
                result, json.loads(json.dumps(new)), run_si(result), replace(b, segs=[], vias=[]), FOUR, []
            )
        self.assertEqual(tracks(restored), tracks(b))
        self.assertIsNone(layer_fit.optimize(replace(b, vias=b.vias[:2]), report, FOUR, [], [], 1600))


BASE = Path("runs/reuse-20261212/auto12")
Z = Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json")
SERIES = Path("runs/vl822-tool-limit-20261212/channels.json")


@unittest.skipUnless(
    all(p.is_file() for p in (BASE / "report.json", Z, SERIES)), "Optional six-layer benchmark missing"
)
class FitReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = load_workdir(BASE)
        cfg = read(BASE / "drc_rules.json")
        cls.b.source.update(editor_gaps=editor_gaps(cfg), pair_reference_gap=12, **editor_profile(cfg))
        cls.r = read(BASE / "report.json")
        cls.z = read(Z)
        cls.series = read(SERIES)
        cls.original = tracks(cls.b)
        cls.v, report = layer_fit.optimize(cls.b, cls.r, cls.z, cls.series, [], 120000)
        cls.report = json.loads(json.dumps(report))
        cls.report["options"]["layer_fit_enabled"] = True
        cls.status = run_si(cls.v)

    def replay(self, report):
        with patch.object(audit_layer_fit, "read", return_value=tracks(self.v)):
            return audit_layer_fit.review(
                self.v, report, self.status, replace(self.b, segs=[], vias=[]), self.z, self.series
            )

    def test_reverse_proof_and_guardrails(self):
        prev, _, _, raw, proof = self.replay(self.report)
        self.assertEqual(raw, self.original)
        self.assertEqual(tracks(prev), self.original)
        self.assertEqual(tracks(self.b), self.original)
        self.assertNotIn("layer_fit", self.r)
        groups = {g["pair"]: g for g in proof["groups"]}
        self.assertIn("DP17", groups)
        self.assertLess(groups["DP17"]["after"]["layer_mismatch_mm"], 0.75)
        self.assertTrue(all(r["new_mil"] <= r["old_mil"] + 1e-7 for r in proof["readings"]))
        self.assertEqual(len(self.b.vias), len(self.v.vias))
        for row in proof["groups"]:
            self.assertFalse(row["after"]["uncoupled_mid_mm"])
            self.assertTrue(row["after"]["path"]["symmetric"])

    def test_locked_legs_and_low_budget(self):
        pins = [d["p"] for d in self.b.diff_pairs]
        for locked, budget in [(pins, 120000), ([], 511)]:
            self.assertIsNone(layer_fit.optimize(self.b, self.r, self.z, self.series, locked, budget))
        self.assertIsNone(layer_fit.optimize(self.v, self.report, self.z, self.series, [], 120000))

    def test_stitch_ownership_and_parallel_pitch(self):
        prev, prior, _, _, evidence = self.replay(self.report)
        self.assertEqual(prior["pairs"], self.r["pairs"])
        self.assertEqual(tracks(prev), self.original)
        self.assertEqual(fit_stitch.available(self.b, self.r, {"GND"}), {})
        row = next(g for g in evidence["groups"] if g["pair"] == "DP17")
        self.assertEqual(len(row["stitches"]), 1)
        self.assertLess(row["after"]["path"]["p"]["mm"], 34.8)
        info = next(x["parallel"] for x in evidence["lengths"] if x["pair"] == "DP17")
        self.assertGreaterEqual(info["count"], 10)
        self.assertLess(info["max_pitch_change_mil"], 1e-6)
        self.assertEqual(info["lost"], 0)
        for key in ("permission", "index", "move", "owner", "omitted"):
            r = deepcopy(self.report)
            group = next(g for g in r["layer_fit"]["groups"] if g["pair"] == "DP17")
            stitch = group["stitches"][0]
            if key == "permission":
                r["options"]["locked"] = ["GND"]
            elif key == "index":
                stitch["index"] = -1
            elif key == "move":
                stitch["move_index"] = -1
            elif key == "owner":
                stitch["owner"] = "DP19"
            else:
                group["stitches"] = []
            with self.assertRaises(ValueError):
                self.replay(r)

    def test_tampering_rejected(self):
        for key in ("width", "prior", "distance", "permission"):
            report = deepcopy(self.report)
            proof = report["layer_fit"]
            if key == "width":
                proof["lines"][0]["before"][-1] += 1
            elif key == "prior":
                proof["vias"][0]["before"][1] += 1
            elif key == "distance":
                proof["groups"][0]["after"]["layer_mismatch_mm"] = 0
            else:
                report["options"]["locked"] = ["SSRX0+"]
            with self.assertRaises(ValueError):
                self.replay(report)
