"""Paired continuous span optimization, including cases without differential vias."""

import unittest
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

from test_route_pairs import Z, corridor, pin

from bench import audit_parallel as audit
from bench.audit_pair_trial import read
from bench.refine_return_windows import load
from free_router import parallel_fit as fit
from free_router import parallel_job as job
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.model import Seg, Via


def sample():
    b = corridor()
    for n, sign in (("LANE+", 1), ("LANE-", -1)):
        points = [
            (x, y * sign) for x, y in ((-172, 10), (-90, 10), (-85.5, 5.5), (85.5, 5.5), (90, 10), (172, 10))
        ]
        b.segs.extend(Seg(n, "Top", *a, *q, 5) for a, q in pairwise(points))
    return b


class PairedSpans(unittest.TestCase):
    def test_continuous_joint_motion(self):
        b = sample()
        original = tracks(b)
        for reach in (1.125, 24.0):
            t, plan = fit.optimize(b, reach=reach)
            a = audit.verify(b, t, plan)
            self.assertAlmostEqual(a["gain_mm"], 2 * reach * 0.0254)
            self.assertAlmostEqual(a["max_axis_move_mil"], reach)
            self.assertEqual((a["max_span_change_mm"], a["spans"], a["contacts"]), (0, 2, 4))
            self.assertEqual(tracks(b), original)

    def test_passes_share_motion_box_and_budget(self):
        b = sample()
        expected, _ = fit.optimize(b, reach=6)
        for budget in (32, 41, 16000):
            t, p = fit.optimize(b, reach=6, passes=8, budget=budget)
            self.assertEqual(tracks(t), tracks(expected))
            self.assertLessEqual(p["stats"]["budget_used"], budget)
            self.assertLessEqual(audit.verify(b, t, p)["max_axis_move_mil"], 6.0)
        for invalid in (0, -2, 9, True, 1.5):
            with self.assertRaisesRegex(ValueError, "passes"):
                fit.optimize(b, passes=invalid)

    def test_undirected_input(self):
        b = sample()
        b.segs = [
            replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1) if i % 2 else s
            for i, s in enumerate(reversed(b.segs))
        ]
        t, plan = fit.optimize(b)
        self.assertAlmostEqual(audit.verify(b, t, plan)["gain_mm"], 48 * 0.0254)

    def test_union_direction_pitch_layer(self):
        a = Seg("A", "Top", 0, 0, 100, 0, 5)
        b = Seg("B", "Top", 35, 11, -5, 11, 5)
        c = Seg("B", "Top", 25, 11, 61, 11, 5)
        other = [b, c, replace(c, layer="Bottom", x2=100), replace(c, x2=100, y1=11.51, y2=11.51)]
        self.assertEqual(fit._parallel(a, 11, other), 61)
        self.assertEqual(fit._parallel(replace(a, x1=100, x2=0), 11, other[::-1]), 61)
        self.assertEqual(fit._parallel(a, 11, [replace(c, y1=11.5, y2=11.5)]), 36)

    def test_bounds_and_locks(self):
        b = sample()
        for opts in ({"budget": 0}, {"budget": 31}, {"locked": ["LANE-"]}):
            t, plan = fit.optimize(b, **opts)
            self.assertIs(t, b)
            self.assertFalse(plan["groups"])
        for opts in (
            {"reach": float("nan")},
            {"reach": float("inf")},
            {"reach": 0},
            {"reach": 65},
            {"budget": -1},
            {"budget": True},
        ):
            with self.assertRaises(ValueError):
                fit.optimize(b, **opts)
        b.source["spec"] = {"prewires": {"wires": [{"net": "LANE+"}]}}
        self.assertEqual(fit.optimize(b)[1]["stats"], {"locked": 1})

    def test_replay_rejects_false_evidence(self):
        b = sample()
        t, p = fit.optimize(b)
        with self.assertRaisesRegex(ValueError, "Movement"):
            audit.verify(b, t, dict(p, reach_mil=12))
        with self.assertRaisesRegex(ValueError, "scope"):
            audit.verify(b, t, p, locked=("LANE+",))
        with self.assertRaisesRegex(ValueError, "vias"):
            audit.verify(b, replace(t, vias=[Via("LANE+", 0, 5.5, 16, 8)]), p)
        with self.assertRaisesRegex(ValueError, "edits"):
            audit.verify(b, replace(t, segs=[b.segs[0], *t.segs[1:]]), p)
        p["groups"][0]["after"]["p"]["parallel_mm"] += 1
        with self.assertRaisesRegex(ValueError, "projection"):
            audit.verify(b, t, p)

    def test_dropped_mid_segment_pad_contact(self):
        b = sample()
        t, _ = fit.optimize(b)
        b.comps["J1"].pads.append(pin("J1", 3, "LANE+", "Top", -105, 12, 1))
        self.assertNotEqual(set(fit._landings(b, [0])), set(fit._landings(t, [0])))
        dp = b.diff_pairs[0]
        with self.assertRaisesRegex(ValueError, "Contact"):
            fit._check(b, t, dp, list(range(10)), fit.measure(b, dp))

    def test_pin_is_a_stop(self):
        b = sample()
        s = b.segs[2]
        v = Via(s.net, s.x1, s.y1, 16, 8)
        b.vias.append(v)
        stops, sections = fit._sections(b, b.diff_pairs[0], dict(enumerate(b.segs)))
        self.assertIn((s.net, (s.x1, s.y1)), stops)
        self.assertEqual(sorted(map(len, sections)), [2, 3, 5])
        t, _ = fit.optimize(sample())
        with self.assertRaisesRegex(ValueError, "junction"):
            fit._check_paths(b, t, b.diff_pairs[0])


class PublishedPaths(unittest.TestCase):
    def test_independent_review(self):
        b = sample()
        b.source["hole_gap_mil"] = 6
        t, plan = fit.optimize(b)
        report = job._review(b, t, plan, Z, [])
        self.assertAlmostEqual(report["gain_mm"], 1.2192)
        self.assertEqual(report["pairs"]["HOST"]["skew_mm"], 0)
        self.assertEqual(len(report["terminals"]), 2)
        for row in report["terminals"]:
            self.assertTrue(row["same_transitions"])
            self.assertAlmostEqual(row["delta_mm"], 0)
        with self.assertRaisesRegex(ValueError, "Unverified"):
            plan["groups"][0]["segments"].pop()
            job._review(b, t, plan, Z, [])

    def test_malformed_path_contracts(self):
        b = sample()
        with self.assertRaisesRegex(ValueError, "centre heights"):
            job._paths(b, b, dict(Z, Bottom=-1), [])
        with self.assertRaisesRegex(ValueError, "repeated channel"):
            job._paths(b, b, Z, [{"name": "broken", "positive_nets": ["LANE+", "LANE+"], "max_skew_mm": 1}])
        b.diff_pairs.append(dict(b.diff_pairs[0], name="SECOND"))
        with self.assertRaisesRegex(ValueError, "Repeated pair"):
            job._paths(b, b, Z, [])

    def test_wrong_manifest(self):
        from unittest.mock import patch

        files = {"raw": {"violations": [], "unconnectedItems": [{"items": []}]}}
        fake = Path("fake")
        with (
            patch.object(job.freeze, "checked_reports", return_value=files),
            patch.object(job, "_read", return_value={"inputs": {"other": "wrong"}}),
        ):
            with self.assertRaisesRegex(ValueError, "DRC engine"):
                job._frozen(fake, [__file__])
            with self.assertRaisesRegex(ValueError, "DRC findings"):
                job._frozen(fake, [])


class Archives(unittest.TestCase):
    def replay(self, key, gain, spans):
        out = Path("runs/parallel-20261213") / key
        if not (out / "report.json").is_file():
            self.skipTest("Optional local board archive missing")
        if key == "vl":
            b = load(Path("runs/weave-20261213/cold12.5/joint"), 12.5)
        else:
            root = Path("runs/feeds-20261213") / (key + "-pipeline")
            b = load_workdir(root / read(root / "report.json")["candidate"])
        report = read(out / "report.json")
        t, plan = fit.optimize(b, locked=report["locked"])
        self.assertEqual(tracks(t), read(out / "tracks.json"))
        self.assertEqual(plan, report["plan"])
        data = audit.verify(b, t, plan, report["locked"])
        self.assertAlmostEqual(data["gain_mm"], gain, places=5)
        self.assertEqual(data["spans"], spans)
        self.assertLess(data["max_span_change_mm"], 1e-7)
        if key == "vl":
            metrics = audit.check_hub(
                b,
                t,
                read(Path("runs/weave-20261213/cold12.5/routed/report.json")),
                read(Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json")),
            )
            self.assertGreaterEqual(metrics["reference_mil"], 12.5)
            self.assertEqual(len(metrics["skew_mm"]), 19)
        else:
            self.assertEqual(len(audit.check_link(b, t, 11.8)["centrelines"]), 2)

    def test_link(self):
        self.replay("h", 0.754713, 13)
        self.replay("rc", 1.093537, 13)

    def test_cumulative_six_layer(self):
        out = Path("runs/parallel-20261213/vl4")
        if not (out / "report.json").is_file():
            self.skipTest("Optional multi-pass archive missing")
        b = load(Path("runs/weave-20261213/cold12.5/joint"), 12.5)
        t, plan = fit.optimize(b, passes=4)
        r = read(out / "report.json")
        self.assertEqual(plan, r["plan"])
        self.assertEqual(tracks(t), read(out / "tracks.json"))
        proof = audit.verify(b, t, plan)
        self.assertAlmostEqual(proof["gain_mm"], 4.79207236)
        self.assertLessEqual(proof["max_axis_move_mil"], 24.000001)
        self.assertLessEqual(plan["stats"]["budget_used"], plan["budget"])
        self.assertEqual(sorted(len(g["history"]) for g in plan["groups"] if "history" in g), [2, 2, 3])

    def test_six_layer(self):
        self.replay("vl", 4.303413, 86)
