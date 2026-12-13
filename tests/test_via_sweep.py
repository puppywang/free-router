"""Local geometry, signed restoration and regression of the two optional searches."""

import json
import math
import unittest
from collections import Counter
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

import numpy as np
from test_prefix_fit import Z, simple
from test_route_pairs import corridor

from bench.audit_pair_trial import read
from bench.refine_return_windows import load
from free_router import (
    bend_refit,
    linear_move,
    transition_check,
    turn_check,
    turn_transfer,
    via_sweep,
)
from free_router import transition_balance as balance
from free_router.bundle_job import tracks
from free_router.model import Seg, Via
from free_router.spacing import SpacingIndex, trace
from free_router.via_relief import hole


def angled(mirror=False):
    """A four-layer channel with 0.02 mil of spare clearance on its first via pair."""
    board = corridor(96)
    height, offset = 10.3, 5.5
    gap = math.hypot(2 * offset, 2 * height) - 18 - 0.02
    board.source.update(
        tracks="unit",
        hole_gap_mil=8,
        editor_gaps={("Track", "Via"): 5, ("Via", "Via"): gap},
    )

    def path(net, side, layer, points):
        for (x, y), (u, v) in pairwise(points):
            board.segs.append(Seg(net, layer, x, side * y, u, side * v, 5))

    for net, side in (("LANE+", 1), ("LANE-", -1)):
        shift = side * offset * (-1 if mirror else 1)
        x1, x2 = -54 + shift, 54 + shift
        path(
            net,
            side,
            "Top",
            [
                (-172, 10),
                (-155, 10),
                (-150.5, 5.5),
                (-76.8, 5.5),
                (-72, height),
                (x1, height),
            ],
        )
        path(
            net,
            side,
            "Bottom",
            [
                (x1, height),
                (-36, height),
                (-31.2, 5.5),
                (31.5, 5.5),
                (36, 10),
                (x2, 10),
            ],
        )
        path(
            net,
            side,
            "Top",
            [(x2, 10), (72, 10), (76.5, 5.5), (150.5, 5.5), (155, 10), (172, 10)],
        )
        board.vias.extend(
            [Via(net, x1, side * height, 18, 8), Via(net, x2, side * 10, 14, 7)]
        )
    board.vias.extend(Via("GND", x, y, 15, 7) for x in (-54, 54) for y in (-44, 44))
    return board


class AngularSearch(unittest.TestCase):
    def test_four_layer_tight_elbow_with_reflection(self):
        for mirror in (False, True):
            b = angled(mirror)
            index = SpacingIndex(
                b, octagonal_tracks=True, octagonal_vias=True, via_track_margin=0.25
            )
            self.assertFalse(any(index.blocker(trace(s), 6) for s in b.segs))
            self.assertFalse(any(index.blocker(hole(v)) for v in b.vias))
            base, _ = balance.optimize(b, Z, protect_launches=True)
            self.assertIs(base, b)
            t, plan = balance.optimize(b, Z, sweep_vias=True)
            self.assertEqual(plan["groups"][0]["sweep"]["degrees"], -6 if mirror else 6)
            audit = transition_check.review(b, t, plan, Z, [])
            self.assertAlmostEqual(audit["gain_mm"], 0.046083235, places=6)
            self.assertGreater(plan["stats"]["coverage_cuts"], 0)
            self.assertEqual(len(t.vias), len(b.vias))

    def test_support_rejects_origin_but_can_slide_around_the_circle(self):
        board, _ = simple()
        a, b = board.vias[0], board.vias[2]
        radius = math.hypot(12, 20)
        board.source["editor_gaps"]["Via", "Via"] = radius - a.d
        p, n = ((a.net, (a.x, a.y)), (b.net, (b.x, b.y)))
        free = dict(zip((p, n), np.eye(4).reshape(2, 2, 4), strict=True))
        model = (None, None, [], free, {}, {})
        sources = {7: ("clearance", hole(b), hole(a))}
        variants = list(via_sweep._planes(board, model, sources, [(p, n)]))
        self.assertEqual([r[1] for r in variants], list(via_sweep.ANGLES))
        delta = np.subtract(n[1], p[1])
        for step, angle, index, (row, rhs) in variants:
            self.assertEqual((step, index), (0, 7))
            self.assertLess(rhs, 0)
            axis = math.atan2(delta[1], delta[0]) + math.radians(angle)
            point = (radius + 0.002) * np.array([math.cos(axis), math.sin(axis)])
            x = np.r_[0, 0, point - delta]
            self.assertAlmostEqual(row @ x, rhs)
            self.assertLess(delta @ point, radius**2)
            self.assertGreater(np.linalg.norm(point), radius)
            self.assertGreater(row @ np.r_[0, 0, point * 0.999 - delta], rhs)
        board.source["editor_gaps"]["Via", "Via"] = 5
        self.assertFalse(list(via_sweep._planes(board, model, sources, [(p, n)])))

    def test_restore_signed_limits_rejects_partial_or_overspent(self):
        x, y = np.eye(2)
        bounds = [(-x, -2), (x + y, 5)]
        counts = Counter()
        trial = via_sweep._solve(y, [], bounds, counts, 80)
        np.testing.assert_allclose(trial, [2, 3])
        self.assertLessEqual(counts["pivots"], 80)
        with patch.object(linear_move, "maximize") as solve:
            self.assertIsNone(via_sweep._solve(y, [], bounds, counts, 31))
            solve.assert_not_called()
            for point in ([2, 3, 0.9], [1, 4, 1], [2, 4, 1], [2, 3, 1]):
                solve.return_value = (np.array(point), 0)
                self.assertIsNone(via_sweep._solve(y, [x - y], bounds, counts, 80))
            solve.return_value = None
            self.assertIsNone(via_sweep._solve(y, [], bounds, counts, 80))
            self.assertEqual(counts["pivots"], 80)

    def test_tight_four_layer_no_fabricated_gain_or_lock_bypass(self):
        b, _ = simple()
        for i in (0, 2):
            b.vias[i] = replace(b.vias[i], d=18)
        b.source["editor_gaps"]["Via", "Via"] = 5.2
        before = tracks(b)
        t, plan = balance.optimize(b, Z, sweep_vias=True)
        self.assertEqual(tracks(b), before)
        self.assertTrue(plan["protect_launches"])
        self.assertEqual(plan["stats"]["angles"], 4)
        self.assertNotIn("sweep", plan["groups"][0])
        audit = transition_check.review(b, t, plan, Z, [])
        self.assertGreater(audit["gain_mm"], 0.005)
        with self.assertRaisesRegex(ValueError, "launch protection"):
            transition_check.review(b, t, dict(plan, protect_launches=False), Z, [])
        for options in ({"locked": ["LANE+"]}, {"budget": 0}):
            t, plan = balance.optimize(b, Z, sweep_vias=True, **options)
            self.assertIs(t, b)
            self.assertFalse(plan["groups"])
        b.source["editor_gaps"]["Via", "Via"] = 5.32
        t, plan = balance.optimize(b, Z, sweep_vias=True)
        self.assertIs(t, b)
        self.assertFalse(plan["groups"])

    def test_only_original_short_segments_can_be_held(self):
        board, _ = simple()
        dp = board.diff_pairs[0]
        a = Seg(dp["p"], "Bottom", 2, 2, 4, 4, 5)
        b = replace(a, x1=4, y1=4, x2=6, y2=4)
        board.segs.append(a)
        free = {
            (a.net, (x, y)): m
            for (x, y), m in zip(
                ((2, 2), (4, 4), (6, 4)), np.eye(6).reshape(3, 2, 6), strict=True
            )
        }
        model = np.zeros(6), [], [], free, {0: a, 1: b}, {}
        existing = {}
        bend_refit._lengths(board, dp, model, existing)
        self.assertEqual(existing, {0: a})
        bend_refit._hold_existing(model, existing)
        np.testing.assert_array_equal(model[1], np.eye(6)[:4])
        self.assertEqual(model[2][0][1], 0)
        self.assertLess(model[2][1][1], 0)

    def test_branch_metrics_do_not_hide_a_local_loss(self):
        from bench.audit_transition_balance import pair
        from bench.transition_comparison import compare

        board = angled()
        first = pair(board, board.diff_pairs[0], Z)
        review = {
            "before": "left",
            "sha256": "right",
            "readings": [],
            "pairs": {"HOST": [first, first]},
            "peak_mm": [first["peak_mm"]] * 2,
        }
        sides = board, board
        self.assertEqual(compare(sides, review)["status"], "equivalent")
        row = {"net": "LANE+", "at": (0, 0), "old_mil": 15, "new_mil": 14}
        review["readings"].append(row)
        self.assertEqual(compare(sides, review)["status"], "better")
        review["readings"].append(dict(row, net="LANE-", new_mil=15.1))
        self.assertEqual(compare(sides, review)["status"], "tradeoff")
        review["pairs"]["HOST"][1] = dict(first, p_mm=100)
        with self.assertRaisesRegex(ValueError, "endpoint budget"):
            compare(sides, review)
        review["pairs"].clear()
        with self.assertRaisesRegex(ValueError, "Missing differential evidence"):
            compare(sides, review)

    def test_interrupted_prefix_keeps_original_guard_limits(self):
        from argparse import Namespace

        from bench import finish_shared

        args = Namespace(out=Path("run"), guard_cycles=2)
        audit = {
            "return_guard": {"groups": [{"pair": "X", "strict_mil": 32}]},
            "sha256": "start",
        }
        chosen = {
            "baseline": "start",
            "guard_limits_mil": {"X": 32},
            "measured_mil": {"X": 31},
        }

        def read_prefix(path):
            return audit if path.name == "review.json" else chosen

        with (
            patch.object(Path, "exists", return_value=False) as exists,
            patch.object(finish_shared, "read", side_effect=read_prefix),
            patch.object(
                finish_shared,
                "checkpoint",
                return_value={"files": {"tracks.json": "start"}},
            ),
        ):
            self.assertEqual(finish_shared._prefix(args), chosen)
            chosen["guard_limits_mil"]["X"] = 33
            with self.assertRaisesRegex(ValueError, "guard limits"):
                finish_shared._prefix(args)
            chosen["guard_limits_mil"]["X"] = 32
            chosen["baseline"] = "changed"
            with self.assertRaisesRegex(ValueError, "Stale baseline"):
                finish_shared._prefix(args)
            exists.return_value = True
            with self.assertRaisesRegex(ValueError, "interrupted"):
                finish_shared._prefix(args)

    def test_invalid_provenance(self):
        record = {"step": 0, "degrees": -6, "pinned": [2]}
        via_sweep.check_sweep(record, 1, {2: None})
        for invalid in (
            {"step": -1},
            {"step": 1},
            {"degrees": 90},
            {"pinned": [2, 2]},
            {"pinned": [1]},
        ):
            with self.assertRaisesRegex(ValueError, "sweep evidence"):
                via_sweep.check_sweep(dict(record, **invalid), 1, {2: None})


RUNS = Path(__file__).resolve().parents[1] / "runs"
OUT = RUNS / "sweep-20261213"
PARENT = RUNS / "exchange-20261213/fresh/reconstructed"
HEIGHTS = RUNS / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
SERIES = RUNS / "vl822-tool-limit-20261212/channels.json"


@unittest.skipUnless(
    all(
        f.is_file()
        for f in (
            PARENT / "tracks.json",
            OUT / "guarded/report.json",
            OUT / "coupled/report.json",
            OUT / "refitted/report.json",
            HEIGHTS,
            SERIES,
        )
    ),
    "six-layer archive unavailable",
)
class SweepReplay(unittest.TestCase):
    def replay(self, a, b, solver, review, **options):
        parent = load(a, 12.5)
        exported = load(b, 12.5)
        report = read(b / "report.json")
        z, tx = read(HEIGHTS), read(SERIES)
        result, plan = solver(parent, z, tx, **options)
        self.assertEqual(tracks(result), tracks(exported))
        self.assertEqual(json.loads(json.dumps(plan)), report["plan"])
        audit = review(parent, exported, plan, z, tx)
        self.assertEqual(json.loads(json.dumps(audit)), report["audit"])
        return plan, audit

    def test_angle_choice_after_plane_failure(self):
        plan, audit = self.replay(
            PARENT,
            OUT / "guarded",
            balance.optimize,
            transition_check.review,
            sweep_vias=True,
            shared_returns=True,
        )
        self.assertGreater(plan["stats"]["plane_rejects"], 0)
        self.assertLessEqual(plan["stats"]["pivots"], plan["budget"])
        self.assertTrue(any(g.get("sweep", {}).get("pinned") for g in plan["groups"]))
        self.assertLess(audit["pairs"]["DP17"]["peak_mm"], 0.641)

    def test_refit_keeps_short_parent_geometry(self):
        plan, audit = self.replay(
            OUT / "coupled",
            OUT / "refitted",
            turn_transfer.optimize,
            turn_check.review,
            refit=True,
        )
        self.assertGreater(plan["stats"]["held_retries"], 0)
        self.assertLess(audit["pairs"]["DP19"]["peak_mm"], 0.543)
        self.assertEqual(len(plan["groups"][0]["proposal"]["held_segments"]), 1)
        self.assertGreater(audit["parallel_gain_mm"], 0.10)
        plan["groups"][0]["proposal"]["held_segments"] = [["bogus"]]
        with self.assertRaisesRegex(ValueError, "Stale held segment"):
            turn_check.review(
                load(OUT / "coupled", 12.5),
                load(OUT / "refitted", 12.5),
                plan,
                read(HEIGHTS),
                read(SERIES),
            )
