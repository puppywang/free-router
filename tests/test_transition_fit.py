"""Transition transfer on an independent lane and an optional six-layer replay."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_route_pairs import Z, corridor

from bench import audit_layer_fit
from bench import audit_transition_fit as audit
from free_router import layer_fit as lf
from free_router import transition_fit as tf
from free_router.branch_route import editor_profile
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.link_job import read
from free_router.model import Seg, Via
from free_router.si import run_si
from free_router.spacing import editor_gaps


def sample():
    b = corridor(94, True)
    b.source.update(tracks="unit", hole_gap_mil=8, editor_gaps={("Track", "Via"): 5})
    for n, x, y in (("LANE+", -6, 10), ("LANE-", 6, -10)):
        p = [(-172, y), (x - 10, y), (x, y + 10), (68, y + 10), (78, y), (172, y)]
        b.segs.extend(Seg(n, "Top" if i < 2 else "Bottom", *s, *t, 5) for i, (s, t) in enumerate(zip(p, p[1:])))
        b.vias.append(Via(n, x, y + 10, 12, 6))
    b.vias.extend(Via("GND", 25, y, 15, 7) for y in (-25, 45))
    dp = b.diff_pairs[0]
    report = dict(
        ground_targets={"GND": {}},
        targets=["HOST"],
        pairs=[dict(name="HOST", after=lf.quality(b, dp, Z), moves=[])],
        options=dict(transition_fit_enabled=True, locked=[]),
    )
    return b, report


def review(b, c, report, z, series):
    with patch.object(audit, "read", return_value=tracks(c)):
        return audit.review(
            c, json.loads(json.dumps(report)), run_si(c), replace(b, segs=[], vias=[]), z, series
        )


class TransitionTests(unittest.TestCase):
    def test_split_and_restore(self):
        b, report = sample()
        initial = tracks(b)
        c, r = tf.optimize(b, report, Z, [], [], 1600)
        group = r["transition_fit"]["groups"][0]
        self.assertEqual(group["mode"], "split")
        self.assertEqual(group["stitches"], [])
        self.assertEqual(len(c.segs), len(b.segs) + 1)
        self.assertEqual(group["before"]["layer_mismatch_mm"], 0.30)
        self.assertEqual(group["after"]["layer_mismatch_mm"], 0)
        self.assertAlmostEqual(group["old_profile"]["peak_mm"], 0.3048)
        self.assertAlmostEqual(group["new_profile"]["peak_mm"], 0.0)
        self.assertEqual(c.vias[2:], b.vias[2:])
        self.assertEqual(tracks(b), initial)
        self.assertNotIn("transition_fit", report)
        self.assertIsNone(tf.optimize(c, r, Z, [], [], 1600))
        prev, prior, _, raw, _ = review(b, c, r, Z, [])
        self.assertEqual(raw, initial)
        self.assertEqual(tracks(prev), initial)
        self.assertNotIn("transition_fit", report)

    def test_reverse_polarity_and_coordinate_order(self):
        b, r = sample()
        p = b.diff_pairs[0]
        p["p"], p["n"] = p["n"], p["p"]
        b.segs = [replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1) for s in reversed(b.segs)]
        r["pairs"][0]["after"] = lf.quality(b, p, Z)
        c, report = tf.optimize(b, r, Z, [], [], 1600)
        self.assertAlmostEqual(report["transition_fit"]["groups"][0]["new_profile"]["peak_mm"], 0.0)
        review(b, c, report, Z, [])

    def test_locked_budget_unsafe_reference_and_obstacle(self):
        b, report = sample()
        for names, limit in [(["LANE+"], 1600), (["LANE-"], 1600), ([], 511)]:
            self.assertIsNone(tf.optimize(b, report, Z, [], names, limit))
        self.assertIsNone(tf.optimize(replace(b, vias=b.vias[:2]), report, Z, [], [], 1600))
        self.assertIsNone(
            tf.optimize(replace(b, vias=b.vias + [Via("BUS", 11, 30, 12, 6)]), report, Z, [], [], 1600)
        )

    def test_reject_extra_copper_and_forged_records(self):
        b, r = sample()
        c, report = tf.optimize(b, r, Z, [], [], 1600)
        for k in ("proof", "angle", "profile", "permission", "added", "existing"):
            change = deepcopy(report)
            proof = change["transition_fit"]
            trial = c
            if k == "proof":
                proof["before_sha256"] = "wrong"
            elif k == "angle":
                proof["groups"][0]["mode"] = "two-splits"
            elif k == "profile":
                proof["groups"][0]["new_profile"]["peak_mm"] += 1
            elif k == "permission":
                change["options"]["transition_fit_enabled"] = False
            elif k == "added":
                proof["added"][0][-1] += 1
            else:
                trial = replace(c, segs=c.segs + [c.segs[-1]])
            with self.subTest(k=k), self.assertRaises(ValueError):
                review(b, trial, change, Z, [])


BASE = Path("runs/stitch-fit-20261213/auto12")
HEIGHTS = Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json")
SERIES = Path("runs/vl822-tool-limit-20261212/channels.json")


@unittest.skipUnless(
    all(p.is_file() for p in (BASE / "report.json", HEIGHTS, SERIES)), "Optional six-layer benchmark missing"
)
class TransferReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        b = load_workdir(BASE)
        source = read(BASE / "tracks.json")
        # Keep JSON integer types when replaying earlier stages' byte digests.
        b.segs = [Seg(s.net, s.layer, *t[2:]) for s, t in zip(b.segs, source["lines"], strict=True)]
        b.vias = [Via(*t) for t in source["vias"]]
        cfg = read(BASE / "drc_rules.json")
        b.source.update(editor_gaps=editor_gaps(cfg), pair_reference_gap=12, **editor_profile(cfg))
        cls.b = b
        cls.old = read(BASE / "report.json")
        cls.z = read(HEIGHTS)
        cls.series = read(SERIES)
        cls.c, cls.r = tf.optimize(b, cls.old, cls.z, cls.series, [], 120000)
        cls.r["options"]["transition_fit_enabled"] = True

    def test_both_ends_and_shared_stitches(self):
        prev, report, si, raw, evidence = review(self.b, self.c, self.r, self.z, self.series)
        self.assertEqual(raw, read(BASE / "tracks.json"))
        self.assertEqual(report["pairs"], self.old["pairs"])
        group = next(g for g in evidence["groups"] if g["pair"] == "DP17")
        self.assertEqual(group["mode"], "split-bevel")
        self.assertEqual(len(group["stitches"]), 2)
        self.assertEqual({s["owner"] is None for s in group["stitches"]}, {False, True})
        self.assertEqual(group["after"]["layer_mismatch_mm"], 0)
        self.assertLess(group["new_profile"]["peak_mm"], 0.8)
        self.assertEqual(len(self.b.vias), len(self.c.vias))
        self.assertTrue(all(t["new_mil"] <= t["old_mil"] + 1e-7 for t in evidence["readings"]))
        self.assertEqual(len(evidence["readings"]), 22)
        self.assertTrue(all(t["parallel"]["max_pitch_change_mil"] < 1e-6 for t in evidence["lengths"]))
        audit_layer_fit.review(prev, report, si, replace(prev, segs=[], vias=[]), self.z, self.series, raw=raw)

    def test_ground_cannot_be_taken_from_other_jobs(self):
        for kind in ("locked", "exchange", "owner", "forged"):
            r = deepcopy(self.r)
            group = r["transition_fit"]["groups"][0]
            if kind == "locked":
                r["options"]["locked"] = ["GND"]
            elif kind == "exchange":
                e = next(e for e in group["stitches"] if e["owner"] is None)
                e["move_index"] = -1
            elif kind == "owner":
                e = next(e for e in group["stitches"] if e["owner"] is not None)
                e["owner"] = "absent"
            else:
                group["stitches"] = []
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                review(self.b, self.c, r, self.z, self.series)
