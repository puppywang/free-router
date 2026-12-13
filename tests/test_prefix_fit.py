"""Check local skew separately from total and layer mismatch."""

import json
import math
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import numpy as np
from test_route_pairs import Z, corridor

from bench import audit_prefix_fit as af
from bench import audit_transition_fit as at
from free_router import layer_fit as lf
from free_router import prefix_fit as pf
from free_router.branch_route import editor_profile
from free_router.bundle_job import tracks
from free_router.copper import _pt_seg_dist
from free_router.io_easyeda import load_workdir
from free_router.link_job import read
from free_router.model import Seg, Via
from free_router.si import run_si
from free_router.spacing import editor_gaps


def simple():
    b = corridor(96)
    b.source.update(tracks="unit", hole_gap_mil=8, editor_gaps={("Track", "Via"): 5})
    d = b.diff_pairs[0]
    for net, sign in ((d["p"], 1), (d["n"], -1)):
        y = 10 * sign
        x1, x2 = -54 + 6 * sign, 54 + 6 * sign
        b.segs.extend(
            [
                Seg(net, "Top", -172, y, x1, y, 5),
                Seg(net, "Bottom", x1, y, x2, y, 5),
                Seg(net, "Top", x2, y, 172, y, 5),
            ]
        )
        b.vias.extend([Via(net, x, y, 12, 6) for x in (x1, x2)])
    b.vias.extend(Via("GND", x, y, 15, 7) for x in (-54, 54) for y in (-40, 40))
    q = lf.quality(b, d, Z)
    report = dict(
        ground_targets={"GND": {}},
        targets=["HOST"],
        pairs=[dict(name="HOST", after=q, moves=[])],
        options=dict(prefix_fit_enabled=True, locked=[]),
    )
    return b, report


def replay(b, t, r, z=Z, series=()):
    with patch.object(af, "read", return_value=tracks(t)):
        return af.review(t, json.loads(json.dumps(r)), run_si(t), replace(b, segs=[], vias=[]), z, series)


class LocalBalanceTests(unittest.TestCase):
    def test_equal_layer_copper_and_path_can_hide_two_offsets(self):
        b, r = simple()
        initial = tracks(b)
        q = r["pairs"][0]["after"]
        self.assertEqual(q["layer_mismatch_mm"], 0)
        self.assertAlmostEqual(q["path"]["skew_mm"], 0)
        t, new = pf.optimize(b, r, Z, [], [], 1600)
        g = new["prefix_fit"]["groups"][0]
        self.assertAlmostEqual(g["old_profile"]["peak_mm"], 0.3048)
        self.assertAlmostEqual(g["new_profile"]["peak_mm"], 0.0)
        self.assertEqual(len(g["new_profile"]["steps"]), 2)
        self.assertEqual(t.vias[4:], b.vias[4:])
        self.assertEqual(tracks(b), initial)
        self.assertNotIn("prefix_fit", r)
        self.assertIsNone(pf.optimize(t, new, Z, [], [], 1600))
        prev, _, _, raw, proof = replay(b, t, new)
        self.assertEqual(tracks(prev), initial)
        self.assertEqual(raw, initial)
        self.assertEqual(len(proof["readings"]), 4)

    def test_no_assumption_on_segment_orientation_or_polarity(self):
        b, r = simple()
        b.segs = [replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1) for s in reversed(b.segs)]
        b.vias.reverse()
        d = b.diff_pairs[0]
        d["p"], d["n"] = d["n"], d["p"]
        r["pairs"][0]["after"] = lf.quality(b, d, Z)
        t, new = pf.optimize(b, r, Z, [], [], 1600)
        self.assertAlmostEqual(new["prefix_fit"]["groups"][0]["new_profile"]["peak_mm"], 0.0)
        replay(b, t, new)

    def test_budget_locks_and_missing_ground(self):
        b, r = simple()
        for budget, locked in [(511, []), (1600, ["LANE+"]), (1600, ["LANE-"])]:
            self.assertIsNone(pf.optimize(b, r, Z, [], locked, budget))
        self.assertIsNone(pf.optimize(replace(b, vias=b.vias[:4]), r, Z, [], [], 1600))

    def test_lower_peak_does_not_excuse_other_end_regression(self):
        old = dict(
            peak_mm=0.7, steps=[dict(forward_mm=0.7, reverse_mm=0.65), dict(forward_mm=0.12, reverse_mm=0.07)]
        )
        proposed = dict(
            peak_mm=0.4, steps=[dict(forward_mm=0.4, reverse_mm=0.35), dict(forward_mm=0.02, reverse_mm=0.071)]
        )
        self.assertFalse(pf.improved(old, proposed))
        proposed["steps"][1]["reverse_mm"] = 0.07
        self.assertTrue(pf.improved(old, proposed))

    def test_swept_octagon_bounds_a_moving_line(self):
        # Both endpoints slide by different amounts. Include vertical,
        # diagonal and nearly horizontal segment orientations.
        rng = np.random.default_rng(38)
        for angle in (0.0, math.pi / 4, math.pi / 2, 1e-7):
            d = np.array([math.cos(angle), math.sin(angle)])
            norm = np.array([-d[1], d[0]])
            a, b = -3 * d, 4 * d
            m = np.eye(6)
            u, v = np.outer(d, m[2]) + np.outer(norm, m[4]), np.outer(d, m[3]) + np.outer(norm, m[4])
            for p in (b + 1.5 * d, 1.8 * norm, a - 1.25 * norm - 0.5 * d):
                dist, t = _pt_seg_dist(*p, *a, *b)
                rows = list(pf._capsule(p, m[:2], a, b, u, v, p - a - t * (b - a), 2))
                self.assertTrue(all(s >= 0 for row, s in rows))
                tested = 0
                for x in rng.uniform(-2, 2, (150, 6)):
                    if all(row @ x <= rhs + 1e-8 for row, rhs in rows):
                        new, _ = _pt_seg_dist(*(p + m[:2] @ x), *(a + u @ x), *(b + v @ x))
                        self.assertLessEqual(new, 2 + 1e-7)
                        tested += 1
                self.assertGreater(tested, 0)

    def test_refuse_stale_proof(self):
        b, r = simple()
        t, new = pf.optimize(b, r, Z, [], [], 1600)
        for item in ("profile", "locked", "track", "via", "disabled"):
            log = deepcopy(new)
            proof = log["prefix_fit"]
            if item == "profile":
                proof["groups"][0]["new_profile"]["steps"][0]["reverse_mm"] = 1.0
            elif item == "locked":
                log["options"]["locked"] = ["LANE-"]
            elif item == "track":
                proof["lines"][0]["before"][2] += 1
            elif item == "via":
                proof["vias"][0]["after"][3] += 1
            else:
                log["options"]["prefix_fit_enabled"] = False
            with self.subTest(item=item), self.assertRaises(ValueError):
                replay(b, t, log)


BASE = Path("runs/transition-fit-20261213/auto12")
HEIGHTS = Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json")
SERIES = Path("runs/vl822-tool-limit-20261212/channels.json")


@unittest.skipUnless(
    all(p.is_file() for p in (BASE / "report.json", HEIGHTS, SERIES)), "Optional six-layer benchmark missing"
)
class ReplayTests(unittest.TestCase):
    def test_recover_topology_pass_and_preserve_all_parallel_spans(self):
        b = load_workdir(BASE)
        raw = read(BASE / "tracks.json")
        b.segs = [Seg(s.net, s.layer, *t[2:]) for s, t in zip(b.segs, raw["lines"], strict=True)]
        b.vias = [Via(*v) for v in raw["vias"]]
        cfg = read(BASE / "drc_rules.json")
        b.source.update(editor_gaps=editor_gaps(cfg), pair_reference_gap=12, **editor_profile(cfg))
        z, series = read(HEIGHTS), read(SERIES)
        r = read(BASE / "report.json")
        t, new = pf.optimize(b, r, z, series, [], 120000)
        new["options"]["prefix_fit_enabled"] = True
        prev, pre, si, source, summary = replay(b, t, new, z, series)
        self.assertEqual(source, raw)
        self.assertEqual(pre["pairs"], r["pairs"])
        at.review(prev, pre, si, replace(b, segs=[], vias=[]), z, series, raw=source)
        groups = {g["pair"]: g for g in summary["groups"]}
        self.assertLess(groups["DP6"]["new_profile"]["peak_mm"], 1.14)
        self.assertLess(groups["DP17"]["new_profile"]["peak_mm"], 0.7)
        self.assertLess(groups["DP8"]["new_profile"]["peak_mm"], 0.42)
        self.assertEqual(groups["DP17"]["after"]["layer_mismatch_mm"], 0)
        self.assertGreater(summary["checks"]["cuts"], 0)
        for step in summary["lengths"]:
            p = step["parallel"]
            self.assertEqual(p["lost"], 0)
            self.assertLess(p["max_pitch_change_mil"], 1e-6)
            self.assertGreaterEqual(p["after_projected_mm"] + 1e-7, p["before_projected_mm"])
