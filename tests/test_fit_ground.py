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
        base = dict(vias=10, minimum_margin_mil=0.1, below_goal=3, worst_return_mil=80.0, margin_deficit_mil=7.0)
        self.assertFalse(fit_ground._improved(base, base))
        self.assertTrue(fit_ground._improved(base, {**base, "minimum_margin_mil": 1.0}))
        self.assertTrue(fit_ground._improved(base, {**base, "vias": 9}))
        self.assertTrue(fit_ground._improved(base, {**base, "worst_return_mil": 70.0, "vias": 12}))
        self.assertFalse(fit_ground._improved(base, {**base, "vias": 9, "minimum_margin_mil": 0.0}))
        self.assertFalse(fit_ground._improved(base, {**base, "worst_return_mil": 70.0, "below_goal": 4}))
        self.assertTrue(fit_ground._improved(base, {**base, "margin_deficit_mil": 6.0}))
        self.assertFalse(fit_ground._improved(base, {**base, "vias": 9, "margin_deficit_mil": 7.5}))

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


class TestParetoFloor(unittest.TestCase):
    def test_ground_margin_floor_is_per_via_and_capped_by_goal(self):
        from free_router.pareto_fit import margin_failures

        b = corridor()
        b.source["plane_feedback"] = {"net": "GND", "clearance_mil": 9.1, "full_width": True}
        b.vias = [Via("LANE+", 0, 0, 18, 8), Via("GND", 30, 0, 18, 8), Via("GND", 0, 60, 18, 8)]
        # Margins: 30 - 18 - 9.1 = 2.9 and 60 - 18 - 9.1 = 32.9.
        closer = replace(b, vias=[b.vias[0], replace(b.vias[1], x=29.5), b.vias[2]])
        self.assertEqual(margin_failures(b, closer, 3.0), {1})
        wider = replace(b, vias=[b.vias[0], b.vias[1], replace(b.vias[2], y=40)])
        self.assertEqual(margin_failures(b, wider, 3.0), set())  # 12.9 still above the goal
        squeezed = replace(b, vias=[b.vias[0], b.vias[1], replace(b.vias[2], y=29)])
        self.assertEqual(margin_failures(b, squeezed, 3.0), {2})
        signal = replace(b, vias=[replace(b.vias[0], x=1), b.vias[1], b.vias[2]])
        self.assertEqual(margin_failures(b, signal, 3.0), {1})
        self.assertEqual(margin_failures(b, closer, None), set())
        self.assertEqual(margin_failures(b, replace(b, vias=b.vias[:2]), 3.0), {1})


class TestTightenCopy(unittest.TestCase):
    def test_only_return_limit_and_ground_fanout_may_differ(self):
        import tempfile

        from bench.tighten_returns import _read, _write, accept_copy

        floor = {
            "notes": ["50 × 50 mm"],
            "analysis": {"decap_owner": {}},
            "net_rules": {"GND": {"width": 10, "ground_fanout": {"terminal_widths": {"C1.1": 20}}}, "S": {"width": 5}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src, routed = root / "src", root / "routed"
            src.mkdir(), routed.mkdir()
            _write(src / "floorplan.json", floor)
            ok = json.loads(json.dumps(floor))
            ok["analysis"]["si_return_via_mil"] = 60.0
            ok["net_rules"]["GND"]["ground_fanout"] = {"terminal_widths": {}}
            _write(routed / "floorplan.json", ok)
            (routed / "tracks.json").write_text("{}", encoding="utf-8")
            (routed / "report.json").write_text("{}", encoding="utf-8")
            out = accept_copy(src, routed, root / "a")
            self.assertEqual(_read(out / "floorplan.json"), floor)
            self.assertTrue((out / "tracks.json").is_file())
            self.assertFalse((out / "report.json").exists())
            for key, value in (("net_rules", {**ok["net_rules"], "S": {"width": 6}}), ("diff_pairs", [])):
                bad = {**ok, key: value}
                _write(routed / "floorplan.json", bad)
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    accept_copy(src, routed, root / f"b-{key}")


class TestTightenRelease(unittest.TestCase):
    """Release plans come from the owner's own failed searches; only allowed nets move."""

    def setUp(self):
        from types import SimpleNamespace

        pairs = [("A", "a+", "a-"), ("B", "b+", "b-"), ("C", "c+", "c-"), ("D", "d+", "d-")]
        self.board = SimpleNamespace(diff_pairs=[{"name": n, "p": p, "n": m} for n, p, m in pairs])
        owner = {
            "name": "A",
            "obstacles": [["b-", 300], ["X1.1", 500], ["clk", 280]],
            "channel_obstacles": [["pe@1,2", 7], ["c+@3,4", 40]],
            "routing_obstacles": {"b+": 90, "c-": 400, "pe": 150, "GND": 700, "a+": 9},
        }
        other = {"name": "B", "obstacles": [["d+", 5000], ["pe", 9000]]}
        self.report = {"attempts": [{"searches": [owner, other]}, {"searches": [dict(owner, obstacles=[])]}]}

    def test_ranks_neighbours_and_allowed_nets(self):
        from bench.tighten_returns import blockers

        pairs, nets = blockers(self.report, self.board, "A", {"pe"})
        # B: 300 + 90 + 90, C: 40 + 400 + 40 + 400; D only blocked B's search.
        self.assertEqual(pairs, ["C", "B"])
        self.assertEqual(nets, ["pe"])
        self.assertEqual(blockers(self.report, self.board, "A")[1], [])

    def test_plans_try_nets_then_each_neighbour(self):
        from bench.tighten_returns import attempts_after

        self.assertEqual(
            attempts_after(self.report, self.board, "A", 1, {"pe"}), [(["A"], ["pe"]), (["A", "C"], ["pe"])]
        )
        self.assertEqual(attempts_after(self.report, self.board, "A", 3, set()), [(["A", "C"], []), (["A", "B"], [])])
        self.assertEqual(attempts_after({}, self.board, "A", 3, {"pe"}), [])


class TestTransplant(unittest.TestCase):
    """Donor pairs replace ours; stitches drop by centre; vias take the calibrated size."""

    def test_merge(self):
        from bench.transplant_pairs import merge

        ours = {
            "lines": [["A", 1, 0, 0, 10, 0, 5], ["P", 2, 0, 0, 0, 10, 5]],
            "vias": [["P", 0, 10, 18.0, 8.0], ["GND", 5.0, 5.0, 18.0, 8.0], ["GND", 9.0, 9.0, 18.0, 8.0]],
            "arcs": [],
        }
        donor = {"lines": [["P", 1, 0, 0, 20, 0, 5], ["A", 1, 1, 1, 2, 2, 5]],
                 "vias": [["P", 20, 0, 15.0, 7.0]], "arcs": []}
        out = merge(ours, donor, {"P"}, [(5.02, 4.98)], [18.0, 8.0])
        self.assertEqual(out["lines"], [["A", 1, 0, 0, 10, 0, 5], ["P", 1, 0, 0, 20, 0, 5]])
        self.assertEqual(out["vias"], [["GND", 9.0, 9.0, 18.0, 8.0], ["P", 20, 0, 18.0, 8.0]])
        with self.assertRaisesRegex(ValueError, "stitches to drop"):
            merge(ours, donor, {"P"}, [(7.0, 7.0)], [18.0, 8.0])

    def test_pad_offsets(self):
        from types import SimpleNamespace as N

        from bench.transplant_pairs import pad_offsets

        pad = lambda c, n, net, x, y: N(comp=c, num=n, net=net, x=x, y=y)
        ours = N(pads=[pad("U1", "1", "P", 0, 0), pad("C1", "1", "P", 10, 0), pad("R1", "1", "Q", 0, 0)])
        donor = N(pads=[pad("U1", "1", "P", 0.1, 0), pad("C1", "1", "P", 10, -0.05), pad("R1", "1", "Q", 50, 0)])
        self.assertAlmostEqual(pad_offsets(ours, donor, {"P"}), 0.1)
        donor.pads.append(pad("C2", "1", "P", 0, 0))
        with self.assertRaisesRegex(ValueError, "Donor pads differ"):
            pad_offsets(ours, donor, {"P"})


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
