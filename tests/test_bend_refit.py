"""Connectivity, affine length restoration and topology replay on independent boards."""

import copy
import itertools
import json
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from test_route_pairs import Z, corridor

from free_router import bend_refit as br
from free_router import turn_check as tc
from free_router import turn_transfer as tt
from free_router.bundle_job import tracks
from free_router.model import Seg, Via
from free_router.refine import quality


def sample():
    """Equal total lengths, with eight mil of unmatched tuning on each face."""
    c = corridor(100)
    c.source["hole_gap_mil"] = 11.8

    def line(net, layer, points):
        for a, p in itertools.pairwise(points):
            c.segs.append(Seg(net, layer, *a, *p, 5))

    for net, sign in [("LANE+", 1), ("LANE-", -1)]:

        def pts(points, sign=sign):
            return [(x, y * sign) for x, y in points]

        a, b = pts([(-38, 12.5), (74, 12.5)])
        h = 16 if sign > 0 else 8
        line(
            net,
            "Top",
            pts(
                [
                    (-172, 10),
                    (-158, 10),
                    (-153.5, 5.5),
                    (-112 - h, 5.5),
                    (-112, 5.5 + h),
                    (-104, 5.5 + h),
                    (-104 + h, 5.5),
                    (-65, 5.5),
                    (-58, 12.5),
                    (-38, 12.5),
                ]
            ),
        )
        extra = [] if sign > 0 else [(6, 5.5), (14, 13.5), (22, 13.5), (30, 5.5)]
        line(
            net,
            "Bottom",
            pts(
                [
                    (-38, 12.5),
                    (-20, 12.5),
                    (-13, 5.5),
                    *extra,
                    (49, 5.5),
                    (56, 12.5),
                    (74, 12.5),
                ]
            ),
        )
        line(
            net,
            "Top",
            pts(
                [(74, 12.5), (90, 12.5), (97, 5.5), (151.5, 5.5), (156, 10), (172, 10)]
            ),
        )
        c.vias.extend([Via(net, *a, 18, 8), Via(net, *b, 18, 8)])
    c.vias.extend([Via("GND", x, y, 18, 8) for x in (-38, 74) for y in (-40, 40)])
    return c


class TestRepair(unittest.TestCase):
    def test_affine_repair_with_clearance_deficit(self):
        a, b = np.eye(2)
        stats = Counter()
        x = br.solve(a, [], [(a + b, 8)], [(a, 4), (-b, -5)], stats)
        np.testing.assert_allclose(x, [3, 5])
        self.assertEqual(stats["solves"], 1)
        self.assertIsNone(
            br.solve(a, [], [(a + b, 8)], [(a, 4), (-b, -5), (-a, -4)], stats)
        )

    def test_fractional_or_false_completion_is_not_copper(self):
        a, b = np.eye(2)
        for point in ([1, 2, 0.75], [1.5, 2, 1], [3, 0, 1]):
            with patch.object(
                br.linear_move, "maximize", return_value=(np.array(point), 4)
            ):
                self.assertIsNone(br.solve(a, [], [(a + b, 3)], [(a, 2)], Counter()))

    def test_four_layer_path_budgets(self):
        c = sample()
        d = c.diff_pairs[0]
        before = copy.deepcopy(tracks(c))
        trial, plan = tt.optimize(c, Z, refit=True)
        self.assertEqual(tracks(c), before)
        self.assertEqual(c.vias, trial.vias)
        self.assertTrue(plan["refit"] and plan["protect_launches"])
        result = tc.review(c, trial, plan, Z, [])
        self.assertGreater(result["gain_mm"], 0.09)
        self.assertGreater(result["parallel_gain_mm"], 0.45)
        for k in "pn":
            self.assertAlmostEqual(
                quality(c, d, Z)["path"][k]["mm"], quality(trial, d, Z)["path"][k]["mm"]
            )
        with self.assertRaisesRegex(ValueError, "Unprotected"):
            tc.review(c, trial, dict(plan, protect_launches=False), Z, [])

    def test_reversal_and_reflection(self):
        board = sample()

        def options():
            return sorted(
                (info["net"], info["edges"], info["side"], round(info["saved_mil"], 5))
                for _, _, info in br.shortcuts(board, board.diff_pairs[0])
            )

        before = options()
        self.assertGreater(len(before), 4)
        board.segs = [
            replace(s, x1=-s.x2, x2=-s.x1, y1=s.y2, y2=s.y1)
            for s in reversed(board.segs)
        ]
        board.vias = [replace(v, x=-v.x) for v in reversed(board.vias)]
        self.assertEqual(before, options())

    def test_locks_and_global_candidate_limit(self):
        c = sample()
        for params in ({"locked": ["LANE-"]}, {"budget": 0}):
            board, plan = tt.optimize(c, Z, refit=True, **params)
            self.assertIs(board, c)
            self.assertFalse(plan["groups"])
            self.assertFalse(plan["stats"].get("seeds"))
        _, plan = tt.optimize(c, Z, refit=True, budget=1)
        self.assertEqual(plan["stats"]["seeds"], 1)

    def test_stale_refit_parent_or_limits(self):
        from bench.verify_transition_pipeline import _refit_selection

        prior = {"selected": "x", "sha256": "start", "guard_limits_mil": {"A": 12}}
        step = {
            "parent": "x",
            "parent_sha256": "start",
            "accepted": True,
            "updated_mil": {"A": 11},
        }
        choice = dict(
            prior,
            selected="refitted",
            sha256="end",
            refitted=step,
            measured_mil={"A": 11},
        )
        with patch("bench.verify_transition_pipeline.read", return_value=choice):
            self.assertEqual(_refit_selection(Path("cold"), prior), choice)
            choice["guard_limits_mil"] = {"A": 13}
            with self.assertRaisesRegex(ValueError, "changed accepted"):
                _refit_selection(Path("cold"), prior)
            choice["guard_limits_mil"] = {"A": 12}
            step["parent_sha256"] = "stale"
            with self.assertRaisesRegex(ValueError, "changed accepted"):
                _refit_selection(Path("cold"), prior)


ROOT = Path(__file__).resolve().parents[1] / "runs"
PARENT = ROOT / "exchange-20261213/fresh/coupled-4"
OUT = ROOT / "refit-20261213/main"
ZFILE = ROOT / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
SERIES = ROOT / "vl822-tool-limit-20261212/channels.json"


@unittest.skipUnless(
    all(
        p.is_file()
        for p in (PARENT / "tracks.json", OUT / "report.json", ZFILE, SERIES)
    ),
    "six-layer archive unavailable",
)
class TestRefitReplay(unittest.TestCase):
    def test_automatic_rebuild(self):
        from bench.audit_pair_trial import read
        from bench.refine_return_windows import load

        before, after = (load(p, 12.5) for p in (PARENT, OUT))
        z, channels = read(ZFILE), read(SERIES)
        trial, plan = tt.optimize(before, z, channels, refit=True, keep_short=False)
        self.assertEqual(tracks(trial), tracks(after))
        report = read(OUT / "report.json")
        self.assertEqual(json.loads(json.dumps(plan)), report["plan"])
        audit = tc.review(before, after, plan, z, channels)
        self.assertEqual(json.loads(json.dumps(audit)), report["audit"])
        self.assertGreater(audit["gain_mm"], 0.075)
        self.assertGreater(audit["parallel_gain_mm"], 0.12)
        self.assertLess(len(after.segs), len(before.segs))
        self.assertEqual([g["pair"] for g in plan["groups"]], ["DP19"])
        self.assertEqual(before.vias, after.vias)
