"""Shared-return discovery, joint verification, and adaptive search budgets."""

import copy
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from test_route_pairs import connect, corridor

from free_router import joint_fit
from free_router.bundle_job import tracks
from free_router.model import Via
from free_router.si import run_si


class TestJointFit(unittest.TestCase):
    def test_dependency_not_inferred_from_pair_names(self):
        b = corridor()
        connect(b, "b0", [(90, 30), (140, 30)])
        connect(b, "b1", [(90, 41), (140, 41)])
        b.diff_pairs.append({"name": "different", "p": "b1", "n": "b0"})
        b.vias = [Via("GND", -30, 0, 18, 8), Via("GND", 30, 0, 18, 8)]
        si = {
            "return_paths": [
                {"need": "via", "net": net, "at": at, "plane_nets": ["GND"]}
                for net, at in (("LANE+", (0, 0)), ("b1", (22, 20)))
            ]
        }
        self.assertEqual(joint_fit.neighbors(b, si, set()), {("HOST", "different"): [1]})
        self.assertFalse(joint_fit.neighbors(b, si, {"b0"}))
        b.diff_pairs[1]["p"] = "LANE+"
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            joint_fit.neighbors(b, si, set())

    def test_stepwise_and_reverse_regression(self):
        def profile(x, y):
            return {"steps": [{"forward_mm": x, "reverse_mm": y}]}

        start = profile(0.7, 0.4)
        self.assertTrue(joint_fit._progress(start, start))
        self.assertTrue(joint_fit._progress(start, profile(0.6, 0.38)))
        self.assertFalse(joint_fit._progress(start, profile(0.6, 0.41)))
        self.assertFalse(joint_fit._progress(start, {"steps": []}))

    def test_budget_shared_by_retries(self):
        def attempt(*args):
            return args[0], {"stats": {"pivots": 48}, "groups": [], "rejected": {}}

        with patch.object(joint_fit, "_attempt", side_effect=attempt) as step:
            _, plan = joint_fit.optimize(None, None, budget=100)
        self.assertEqual([c.args[-2:] for c in step.call_args_list], [(4.0, 100), (1.0, 52)])
        self.assertEqual(plan["budget"], 100)
        self.assertEqual(len(plan["attempts"]), 2)

    def test_cycle_stop_and_tampering(self):
        from bench.verify_transition_pipeline import _guards, _joint_selection

        selected = {
            "selected": "guarded",
            "sha256": "prior",
            "measured_mil": {"A": 23},
            "guard_limits_mil": {"A": 28},
        }
        results = {
            **selected,
            "selected": "coupled",
            "sha256": "new",
            "joint_cycles": 4,
            "coupled": {
                "accepted": True,
                "parent": "guarded",
                "parent_sha256": "prior",
                "updated_mil": {"A": 23},
            },
            "coupled-2": {"accepted": False},
        }
        self.assertEqual(_guards(results, joint=True), ["coupled", "coupled-2"])
        retried = {
            **results,
            "selected": "coupled-2",
            "sha256": "after",
            "coupled-2": {
                "accepted": True,
                "parent": "coupled",
                "parent_sha256": "new",
                "updated_mil": {"A": 23},
            },
            "coupled-3": {"accepted": False},
        }
        with patch("bench.verify_transition_pipeline.read", side_effect=[results, retried]):
            self.assertEqual(_joint_selection(Path("cold"), selected, retry=True), retried)
        retried["coupled"] = {**results["coupled"], "parent_sha256": "wrong"}
        with (
            patch("bench.verify_transition_pipeline.read", side_effect=[results, retried]),
            self.assertRaisesRegex(ValueError, "changed accepted history"),
        ):
            _joint_selection(Path("cold"), selected, retry=True)
        with patch("bench.verify_transition_pipeline.read", return_value=results):
            self.assertEqual(_joint_selection(Path("cold"), selected), results)
            results["guard_limits_mil"] = {"A": 35}
            with self.assertRaisesRegex(ValueError, "changed prior"):
                _joint_selection(Path("cold"), selected)
        results["coupled-3"] = {"accepted": True}
        with self.assertRaisesRegex(ValueError, "sequence"):
            _guards(results, joint=True)


ROOT = Path(__file__).resolve().parents[1] / "runs"
BEFORE = ROOT / "exchange-20261213/fresh/guarded-3"
JOB = ROOT / "coupled-20261213"
ZFILE = ROOT / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
SERIES = ROOT / "vl822-tool-limit-20261212/channels.json"


@unittest.skipUnless(
    all(p.is_file() for p in (BEFORE / "tracks.json", JOB / "first/report.json", ZFILE, SERIES)),
    "archived joint pair snapshots unavailable",
)
class TestJointExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from bench.audit_pair_trial import read
        from bench.refine_return_windows import load

        cls.a, cls.b = (load(p, 12.5) for p in (BEFORE, JOB / "first"))
        cls.report = read(JOB / "first/report.json")
        cls.plan = cls.report["plan"]
        cls.z = read(ZFILE)
        cls.series = read(SERIES)

    def test_board_replay(self):
        updated, plan = joint_fit.optimize(self.a, self.z, self.series)
        self.assertEqual(tracks(updated), tracks(self.b))
        self.assertEqual(plan, self.plan)
        audit = joint_fit.review(self.a, self.b, self.plan, self.z, self.series)
        self.assertEqual(json.loads(json.dumps(audit)), self.report["audit"])
        self.assertEqual(set(audit["return_gain_mil"]), {"DP17", "DP19"})
        self.assertTrue(all(v > 0 for v in audit["return_gain_mil"].values()))
        self.assertGreater(audit["parallel_gain_mm"], 0.095)
        self.assertEqual(audit["moved_ground"], 1)

    def test_changed_owner_or_guard_rejected(self):
        for field, value in [("common", []), ("pinned", self.plan["common"]), ("protect_launches", False)]:
            with self.assertRaises(ValueError):
                joint_fit.review(self.a, self.b, {**self.plan, field: value}, self.z, self.series)
        altered = copy.deepcopy(self.plan)
        altered["return_gain_mil"]["DP17"] += 0.01
        with self.assertRaisesRegex(ValueError, "Unverified return"):
            joint_fit.review(self.a, self.b, altered, self.z, self.series)

    def test_lock_and_no_budget_leave_copper_unchanged(self):
        for kwargs in ({"budget": 0}, {"locked": ["GND"]}, {"locked": ["SSRX0-"]}):
            t, p = joint_fit.optimize(self.a, self.z, self.series, **kwargs)
            self.assertIs(t, self.a)
            self.assertFalse(p["groups"])
        with self.assertRaisesRegex(ValueError, "bounds"):
            joint_fit.optimize(self.a, self.z, reach=25)

    def test_no_shared_user_in_four_layer_jobs(self):
        from bench.audit_pair_trial import read
        from free_router.io_easyeda import load_workdir

        for name in ("rc", "h"):
            base = ROOT / "feeds-20261213" / (name + "-pipeline")
            if not (base / "report.json").is_file():
                self.skipTest("link cases unavailable")
            b = load_workdir(base / read(base / "report.json")["candidate"])
            self.assertEqual(len(b.layers), 4)
            self.assertFalse(joint_fit.neighbors(b, run_si(b), set()))
