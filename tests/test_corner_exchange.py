"""Orthogonal crossover reversal, dependent ground owners and frozen readback."""

import copy
import json
import math
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_route_pairs import corridor

from free_router import corner_exchange as exchange
from free_router import shared_stitch, transition_check, turn_check
from free_router.bundle_job import tracks
from free_router.model import Seg, Via
from free_router.paired_bends import Run
from free_router.turn_transfer import _length


def run(points):
    return Run(
        tuple(range(len(points) - 1)),
        tuple(points),
        Seg("A", "Top", *points[0], *points[1], 5),
    )


class TestExchange(unittest.TestCase):
    def test_resume_cannot_weaken_guards(self):
        from bench.verify_transition_pipeline import _selection

        earlier = {"guard_limits_mil": {"A": 25}, "selected": "balanced", "sha256": "abc"}
        updated = {"A": 22}
        shared = {"accepted": True, "parent": "balanced", "parent_sha256": "abc", "updated_mil": updated}
        latest = dict(earlier, shared_returns=shared, selected="shared", measured_mil=updated, sha256="xyz")
        with patch("bench.verify_transition_pipeline.read", side_effect=[earlier, latest]):
            self.assertEqual(_selection(Path("board"), True), latest)
        for change in ({"guard_limits_mil": {"A": 26}}, {"measured_mil": {"A": 20}}):
            with (
                patch("bench.verify_transition_pipeline.read", side_effect=[earlier, {**latest, **change}]),
                self.assertRaisesRegex(ValueError, "Resume changed"),
            ):
                _selection(Path("board"), True)

    def test_guard_cycle_stop(self):
        from bench.verify_transition_pipeline import _guards

        plan = {"guard_cycles": 3, "guarded": {"accepted": True}, "guarded-2": {"accepted": False}}
        self.assertEqual(_guards(plan), ["guarded", "guarded-2"])
        with self.assertRaisesRegex(ValueError, "sequence"):
            _guards({**plan, "guarded-3": {"accepted": True}})
        with self.assertRaisesRegex(ValueError, "sequence"):
            _guards({"guard_cycles": 3, "guarded": {"accepted": True}})

    def test_distance_bisection(self):
        from bench.audit_launch import entry

        a, b = (0, 0), (40, 0)
        self.assertAlmostEqual(entry(a, b, (25, 3), (25, 9), 5), 21)
        self.assertAlmostEqual(entry(b, a, (25, 9), (25, 3), 5), 11)
        self.assertAlmostEqual(entry(a, b, (25, -20), (25, 10), 5), 20)
        self.assertEqual(entry(a, b, (25, 5), (26, 9), 5), math.inf)

    def test_closed_form_translation_and_split(self):
        start, stop = (8.5, 10), (119, 350)
        expected = None
        for via in ((93, 117), (98, 126), (101, 112)):
            head, tail = exchange.shape(start, stop, via, 35, 12, 24, 28, 62)
            self.assertEqual(head[-1], tail[0])
            self.assertAlmostEqual(exchange.allowance(run(head), run(tail)), 35)
            length = _length(head) + _length(tail)
            if expected is not None:
                self.assertAlmostEqual(length, expected)
            expected = length
            # Three projected diagonals replace the single ramp.
            span = (head[3][0] - head[2][0]) / 3
            split = exchange._split(head, 20, span)
            self.assertAlmostEqual(_length(split), _length(head))
            self.assertNotIn(None, run(split).directions)
            self.assertEqual((split[0], split[-1]), (start, via))

    def test_frame_is_a_rigid_transform(self):
        for x in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            for y in ((x[1], -x[0]), (-x[1], x[0])):
                a, b = [exchange.world((x, y), p) for p in ((110, 10), (98, 13))]
                self.assertEqual(math.dist(a, b), math.hypot(12, 3))

    def test_plane_preflight_uses_moving_holes(self):
        b = corridor()
        v = Via("SIG", 0, 0, 18, 8)
        g = Via("GND", -80, 0, 18, 8)
        cfg = {"si_cell_mil": 2, "si_plane_clear_mil": 5}
        self.assertTrue(exchange._shadow(b, [v, v], g, [(10, 2), (40, 0), (0, 0)], cfg))
        self.assertFalse(
            exchange._shadow(b, [v, v], g, [(30, 2), (-40, 0), (0, 0)], cfg)
        )

    def test_shared_stitch_binds_every_user_and_locks(self):
        b = corridor()
        b.vias = [Via("GND", 0, 0, 18, 8), Via("GND", 80, 0, 18, 8)]
        si = {
            "return_paths": [
                {"need": "via", "net": net, "at": pt, "plane_nets": ["GND"]}
                for net, pt in (("A", (-25, 0)), ("B", (25, 0)))
            ]
        }
        targets = {("A", (-25, 0)): (0, 0)}
        choices = {0: (None, None, {})}
        active = shared_stitch.shared(b, si, choices, targets, set(), set())
        self.assertEqual(active[0][1], [("B", (25, 0))])
        self.assertFalse(shared_stitch.shared(b, si, choices, targets, set(), {"B"}))
        self.assertFalse(shared_stitch.shared(b, si, choices, targets, {0}, set()))
        moved = replace(b, vias=[replace(b.vias[0], x=-0.001), b.vias[1]])
        with self.assertRaisesRegex(ValueError, "Longer reference"):
            shared_stitch.evidence(b, moved, si, si, set())

    def test_tied_site_still_belongs_to_other_net(self):
        b = corridor()
        b.vias = [Via("GND", x, 0, 18, 8) for x in (-30, 30)]
        si = {
            "return_paths": [
                {"need": "via", "net": "S", "at": (0, 0), "plane_nets": ["GND"]}
            ]
        }
        self.assertEqual(next(shared_stitch._owners(b, si))[-1], {0, 1})
        moved = replace(b, vias=[replace(b.vias[0], x=-31), b.vias[1]])
        with self.assertRaisesRegex(ValueError, "Released return"):
            shared_stitch.evidence(b, moved, si, si, set())


ROOT = Path(__file__).resolve().parents[1] / "runs"
FIRST = ROOT / "exchange-20261213/first"
START = ROOT / "turn-20261213/fresh/balanced"
ZFILE = ROOT / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
SERIES = ROOT / "vl822-tool-limit-20261212/channels.json"


def read(path):
    return json.loads(path.read_bytes())


@unittest.skipUnless(
    all(
        f.is_file()
        for f in (START / "tracks.json", FIRST / "report.json", ZFILE, SERIES)
    ),
    "archived VL822 unavailable",
)
class TestArchivedExchange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from bench.refine_return_windows import load

        cls.before, cls.after = (load(folder, 12.5) for folder in (START, FIRST))
        cls.z = read(ZFILE)
        cls.series = read(SERIES)
        cls.report = read(FIRST / "report.json")
        cls.plan = cls.report["plan"]

    def test_crossover_replay_and_old_guard(self):
        t, plan = exchange.optimize(self.before, self.z, self.series)
        self.assertEqual(tracks(t), tracks(self.after))
        self.assertEqual(json.loads(json.dumps(plan)), self.plan)
        audit = exchange.review(self.before, self.after, self.plan, self.z, self.series)
        self.assertEqual(json.loads(json.dumps(audit)), self.report["audit"])
        self.assertLess(audit["max_motion_mil"], 64)
        self.assertEqual((audit["moved_ground"], audit["moved_signal"]), (1, 2))
        with self.assertRaisesRegex(ValueError, "Changed holes"):
            turn_check.review(self.before, self.after, self.plan, self.z, self.series)

    def test_locked_and_budget(self):
        for kwargs in (
            {"locked": ["GND"]},
            {"locked": ["HSD3+"]},
            {"budget": 0},
            {"reach": 8},
        ):
            t, plan = exchange.optimize(self.before, self.z, self.series, **kwargs)
            self.assertIs(t, self.before)
            self.assertFalse(plan["groups"])
        for kwargs in ({"reach": float("nan")}, {"reach": 65}, {"budget": True}):
            with self.assertRaisesRegex(ValueError, "budget"):
                exchange.optimize(self.before, self.z, **kwargs)

    def test_owner_tampering_and_reach(self):
        for mutate in ("signal_vias", "stitches"):
            plan = copy.deepcopy(self.plan)
            plan["groups"][0][mutate].pop()
            with self.assertRaisesRegex(ValueError, "Untracked"):
                exchange.review(self.before, self.after, plan, self.z, self.series)
        with self.assertRaisesRegex(ValueError, "Via movement"):
            exchange.review(
                self.before,
                self.after,
                {**self.plan, "reach_mil": 20},
                self.z,
                self.series,
            )

    def test_declared_orientation_and_motion(self):
        plan = copy.deepcopy(self.plan)
        plan["groups"][0]["proposal"]["step_mil"] += 0.01
        with self.assertRaisesRegex(ValueError, "landing mismatch"):
            exchange.review(self.before, self.after, plan, self.z, self.series)
        plan["move_stitches"] = False
        with self.assertRaisesRegex(ValueError, "Stitch motion"):
            exchange.review(self.before, self.after, plan, self.z, self.series)

    def test_split_replay(self):
        from bench.refine_return_windows import load

        folder = "matrix-joint12.4"
        start = ROOT / "turn-20261213" / folder
        dest = FIRST.parent / folder
        if not (dest / "report.json").exists() or not (start / "tracks.json").exists():
            self.skipTest("matrix input unavailable")
        a, b = load(start, 12.4), load(dest, 12.4)
        plan = read(dest / "report.json")["plan"]
        self.assertGreater(plan["groups"][0]["proposal"]["split_mil"], 0)
        self.assertGreater(
            exchange.review(a, b, plan, self.z, self.series)["gain_mm"], 0.3
        )

    def test_terminal_constraints_replayed_after_export(self):
        from bench.audit_launch import review
        from bench.refine_return_windows import load
        from free_router.launch_fit import check

        start, unguarded, dest = (FIRST.parent / k for k in ("second", "shared", "guarded"))
        if not all((p / "report.json").exists() for p in (start, unguarded, dest)):
            self.skipTest("terminal fixtures unavailable")
        a, b, c = (load(p, 12.5) for p in (start, unguarded, dest))
        d = next(x for x in a.diff_pairs if x["name"] == "DP6")
        with self.assertRaisesRegex(ValueError, "Longer uncoupled breakout"):
            check(a, b, d)
        check(a, c, d)
        report = read(dest / "report.json")
        self.assertEqual(len(review(start, dest, report)), 12)
        self.assertLess(report["plan"]["groups"][-1]["after"]["peak_mm"], 0.411)

    def test_shared_readback(self):
        from bench.refine_return_windows import load

        start = FIRST.parent / "second"
        dest = FIRST.parent / "shared"
        if not (dest / "report.json").exists() or not (start / "tracks.json").exists():
            self.skipTest("shared return input unavailable")
        a, b = load(start, 12.5), load(dest, 12.5)
        plan = read(dest / "report.json")["plan"]
        self.assertGreater(
            transition_check.review(a, b, plan, self.z, self.series)["gain_mm"], 0.005
        )
        with self.assertRaisesRegex(ValueError, "Undeclared shared return"):
            transition_check.review(
                a,
                b,
                {
                    k: v
                    for k, v in plan.items()
                    if k not in ("owners", "shared_returns")
                },
                self.z,
                self.series,
            )
        plan["owners"].pop()
        with self.assertRaisesRegex(ValueError, "Stale reference owners"):
            transition_check.review(a, b, plan, self.z, self.series)
