"""The trial comparison distinguishes search work from delivered copper."""

import unittest
from dataclasses import replace

from test_signal_maze import blank

from bench.compare_signal_trials import _copper, _octagonal, _work
from bench.trial_view import layer_lengths
from free_router.model import Seg, Via


class TrialDiff(unittest.TestCase):
    def test_layer_imbalance_survives_equal_total_length(self):
        b = blank()
        b.segs = [
            Seg("P", "Top", 0, 0, 20, 0, 5),
            Seg("P", "Bottom", 20, 0, 60, 0, 5),
            Seg("N", "Top", 0, 15, 40, 15, 5),
            Seg("N", "Bottom", 40, 15, 60, 15, 5),
        ]
        pair = dict(path=dict(p=dict(net="P"), n=dict(net="N")), layer_mismatch_mm=0.51)
        stats = layer_lengths(b, {"DP": pair})["DP"]
        self.assertAlmostEqual(stats["mismatch_mm"], 0.508)
        self.assertEqual(stats["by_layer_mm"]["Top"], stats["by_layer_mm"]["Bottom"][::-1])
        with self.assertRaisesRegex(ValueError, "layer lengths"):
            layer_lengths(b, {"DP": dict(pair, layer_mismatch_mm=0)})

    def test_geometry_ignores_order_but_counts_duplicates_width_and_drill(self):
        a = Seg("EVENT", "Top", -60, 0, 0, 0, 5)
        b = Seg("EVENT", "Bottom", 0, 0, 0, 60, 5)
        v = Via("EVENT", 0, 0, 18, 8)
        q = replace(blank(), segs=[a, b], vias=[v])
        self.assertEqual(_copper(q), _copper(replace(q, segs=[b, a])))
        for changed in (
            replace(q, segs=[a, b, a]),
            replace(q, segs=[replace(a, w=6), b]),
            replace(q, vias=[replace(v, drill=7)]),
        ):
            self.assertNotEqual(_copper(q), _copper(changed))

    def test_corner_screen_ignores_ground_and_same_pair_and_reports_one_per_net(self):
        b = blank()
        b.diff_pairs = [dict(name="TX", p="A", n="B")]
        b.segs = [Seg("A", "Top", 0, 0, 0, 10, 5), Seg("A", "Top", 0, 10, 0, 25, 5)]
        b.vias = [Via("GND", 0, 0, 18, 8), Via("B", 1, 1, 18, 8), Via("C", -23, -6, 18, 8)]
        result = _octagonal(b, 12)
        self.assertEqual(result["minimum_mil"], (11.5, "A", "C", (-23, -6), "Top"))
        self.assertEqual(len(result["below_reference"]), 1)
        self.assertFalse(_octagonal(b, 11)["below_reference"])

    def test_retry_accounting_includes_discarded_exchanges_once(self):
        attempts = [dict(checks=5), dict(checks=11)]
        first = dict(
            name="A",
            round=0,
            reserved=False,
            checks=40,
            stitch_attempts=attempts,
            stitch_exchange=dict(attempts=attempts),
        )
        fail = dict(
            name="B", round=0, reserved=True, checks=50, rollback=["A"], stitch_attempts=[dict(checks=17)]
        )
        logs = [
            first,
            fail,
            dict(name="B", reserved=True, round=1, checks=30),
            dict(name="A", reserved=False, round=1, checks=12),
            dict(name="V", reserved=True, round=1, checks=55, rail=True),
        ]
        work = _work(dict(signal_searches=logs))
        self.assertEqual(work["initial_checks"], 90)
        self.assertEqual(work["retry_checks"], 42)
        self.assertEqual(work["exchange_checks"], 33)
        self.assertEqual(work["retries"][0]["released"], ["A"])
