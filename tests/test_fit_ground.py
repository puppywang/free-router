"""Multi-objective ground stitch fitting on a calibrated reference plane."""

import json
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from test_route_pairs import corridor

from free_router import fit_ground
from free_router.model import Via


class TestRules(unittest.TestCase):
    def test_returns_may_grow_only_to_target_and_never_raise_the_worst(self):
        old = {("A", (0, 0)): 30.0, ("B", (9, 9)): 70.0}
        self.assertTrue(fit_ground.returns_ok(old, {("A", (0, 0)): 50.0, ("B", (9, 9)): 70.0}, 60))
        self.assertFalse(fit_ground.returns_ok(old, {("A", (0, 0)): 61.0, ("B", (9, 9)): 70.0}, 60))
        self.assertFalse(fit_ground.returns_ok(old, {("A", (0, 0)): 30.0, ("B", (9, 9)): 70.5}, 80))
        self.assertFalse(fit_ground.returns_ok(old, {("A", (0, 0)): 30.0}, 60))

    def test_improvement_needs_one_gain_and_no_loss(self):
        base = dict(vias=10, minimum_margin_mil=0.1, below_goal=3, worst_return_mil=80.0)
        self.assertFalse(fit_ground._improved(base, base))
        self.assertTrue(fit_ground._improved(base, {**base, "minimum_margin_mil": 1.0}))
        self.assertTrue(fit_ground._improved(base, {**base, "vias": 9}))
        self.assertTrue(fit_ground._improved(base, {**base, "worst_return_mil": 70.0, "vias": 12}))
        self.assertFalse(fit_ground._improved(base, {**base, "vias": 9, "minimum_margin_mil": 0.0}))
        self.assertFalse(fit_ground._improved(base, {**base, "worst_return_mil": 70.0, "below_goal": 4}))

    def test_replay_rejects_a_stale_step(self):
        b = corridor()
        v = Via("GND", 0, 0, 18, 8)
        b.vias = [v]
        moved = replace(v, x=2)
        plan = {"groups": [{"op": "move", "index": 0, "before": asdict(v), "after": asdict(moved)}]}
        self.assertEqual(fit_ground.replay(b, plan).vias, [moved])
        self.assertEqual(b.vias, [v])
        plan["groups"][0]["before"] = asdict(moved)
        with self.assertRaisesRegex(ValueError, "Replay"):
            fit_ground.replay(b, plan)
        with self.assertRaisesRegex(ValueError, "Unknown"):
            fit_ground.replay(b, {"groups": [{"op": "shift"}]})


ROOT = Path(__file__).resolve().parents[1] / "runs"
WORK = ROOT / "feedback-20261214/return80"
Z = ROOT / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
CHANNELS = ROOT / "vl822-tool-limit-20261212/channels.json"


@unittest.skipUnless((WORK / "tracks.json").is_file() and Z.is_file() and CHANNELS.is_file(), "No VL822 fixture")
class TestHub(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from free_router.parallel_job import _load

        cls.board = _load(WORK, 12.5)
        cls.after, cls.plan = fit_ground.optimize(cls.board, goal=3.0)

    def test_margin_only_moves_ground_and_keeps_signal_copper(self):
        b, a, plan = self.board, self.after, self.plan
        cfg = b.source["plane_feedback"]
        self.assertEqual(len(a.vias), len(b.vias))
        self.assertEqual([s for s in b.segs if s.net != "GND"], [s for s in a.segs if s.net != "GND"])
        self.assertEqual([v for v in b.vias if v.net != "GND"], [v for v in a.vias if v.net != "GND"])
        before, after = plan["stats"]["before"], plan["stats"]["after"]
        self.assertLess(before["minimum_margin_mil"], 0.2)
        self.assertGreater(after["minimum_margin_mil"], 1.5)
        self.assertLess(after["below_goal"], before["below_goal"])
        self.assertLessEqual(after["worst_return_mil"], before["worst_return_mil"])
        self.assertTrue({g["op"] for g in plan["groups"]} <= {"move", "slide"})
        self.assertAlmostEqual(min(fit_ground.margins(a, cfg).values()), after["minimum_margin_mil"])

    def test_independent_review_accepts_replay_and_rejects_tampering(self):
        z = json.loads(Z.read_bytes())
        series = json.loads(CHANNELS.read_bytes())
        audit = fit_ground.review(self.board, self.after, self.plan, z, series)
        self.assertGreater(audit["margin_gain_mil"], 1.5)
        self.assertTrue(audit["geometry"]["passed"])
        bad = json.loads(json.dumps(self.plan))
        bad["groups"][0]["after"]["x"] += 1
        with self.assertRaisesRegex(ValueError, "steps"):
            fit_ground.review(self.board, self.after, bad, z, series)

    def test_slides_keep_far_end_and_direction(self):
        slides = [g for g in self.plan["groups"] if g["op"] == "slide"]
        self.assertTrue(slides)
        for g in slides:
            s, t = g["segment_before"], g["segment_after"]
            ends = {(s["x1"], s["y1"]), (s["x2"], s["y2"])}
            kept = ends & {(t["x1"], t["y1"]), (t["x2"], t["y2"])}
            self.assertEqual(len(kept), 1)
            self.assertNotIn((g["before"]["x"], g["before"]["y"]), kept)

    def test_locked_ground_is_refused(self):
        with self.assertRaisesRegex(ValueError, "Locked"):
            fit_ground.optimize(self.board, goal=3.0, locked={"GND"})


if __name__ == "__main__":
    unittest.main()
