"""Symmetric straight-arm return optimization, with geometric readback."""

import json
import math
import unittest
from copy import deepcopy
from dataclasses import replace
from itertools import product

from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_return_corridor import BLANK, loaded
from test_return_corridor import OUT as BASE
from test_route_pairs import corridor

from bench.audit_pair_trial import check_pair_slides, verify
from bench.return_window import explain, grid
from bench.trial_view import compare, payload, sequence
from free_router import return_slide as rs
from free_router.bundle_job import tracks
from free_router.layout_relief import infer_channels
from free_router.model import Seg, Via
from free_router.si import run_si

OUT = RUNS / "vl822-slides-20261212"


def example(direction=(1, 0), reverse=False):
    d = corridor(160)
    x, y = direction
    for i, n in enumerate(("LANE+", "LANE-")):
        u, v = 30 * y * i, -30 * x * i
        d.vias.append(Via(n, u, v, 18, 8))
        for sign, layer in ((1, "Top"), (-1, "Bottom")):
            a, b = (u, v), (u + sign * 21 * x, v + sign * 21 * y)
            if reverse == (sign == 1):
                a, b = b, a
            d.segs.append(Seg(n, layer, *a, *b, 5))
    return d


class TestOptions(unittest.TestCase):
    def test_intersect_disks_with_fractional_and_negative_centres(self):
        points = [(-0.75, -1.5), (2, 0)]
        radii = [2.5, 3]
        expected = {
            (x, y)
            for x in range(-5, 6)
            for y in range(-5, 6)
            if all(math.dist(p, (x, y)) <= r for p, r in zip(points, radii, strict=True))
        }
        self.assertEqual(set(grid(points, radii)), expected)
        self.assertFalse(list(grid(points, [0.1, 0.1])))

    def test_axis_and_diagonal_displacements_preserve_orientation_and_pitch(self):
        for (x, y), flip in product(((1, 0), (0, -1), (1, -1), (-1, -1)), (True, False)):
            d = example((x, y), flip)
            choices = rs._rank(
                d, (0, 1), [(50 * x + 15 * y, 50 * y - 15 * x)], [math.hypot(50, 15) * math.hypot(x, y)] * 2
            )
            rank, legs, dist = choices[0]
            self.assertAlmostEqual(*dist)
            self.assertLessEqual(rank[2], 24)
            for i, (v, edits) in enumerate(legs):
                self.assertEqual((v.x - d.vias[i].x, v.y - d.vias[i].y), rank[-1])
                for j, new in edits.items():
                    old = d.segs[j]
                    self.assertTrue(
                        (new.x1, new.y1) == (old.x1, old.y1) or (new.x2, new.y2) == (old.x2, old.y2)
                    )
                self.assertAlmostEqual(sum(s.length - d.segs[j].length for j, s in edits.items()), 0)

    def test_inexact_arm_or_non_collinear_landing_rejected(self):
        for change in (dict(layer="Top"), dict(x1=4, y1=1), dict(arc=0), dict(y1=0.001)):
            d = example()
            d.segs[1] = replace(d.segs[1], **change)
            self.assertFalse(rs._options(d, 0, 24), change)

    def test_partner_regression_excludes_best_single_leg(self):
        b = example()
        self.assertFalse(rs._rank(b, (0, 1), [(28, 0), (-26, -30)], [28, 26]))

    def test_no_swapping_or_dropping_reference_layers(self):
        a = dict(
            net="LANE+",
            at=[0, 0],
            layers=["Top", "Bottom"],
            refs=["Inner1/GND", "Inner2/GND"],
            need="via",
            plane_nets=["GND"],
            missing=False,
            nearest_mil=30,
        )
        b = dict(a, at=[1, 0], nearest_mil=29)
        mapping = {("LANE+", (0, 0)): ("LANE+", (1, 0))}

        def allowed(change):
            return rs._valid_returns({"return_paths": [a]}, {"return_paths": [dict(b, **change)]}, mapping)

        self.assertTrue(allowed({}))
        for change in (
            dict(nearest_mil=31),
            dict(missing=True),
            dict(refs=[]),
            dict(at=[0, 0]),
            dict(net="LANE-"),
        ):
            self.assertFalse(allowed(change))


@unittest.skipUnless((OUT / "review-vl822.json").exists(), "Missing paired slide runs")
class TestSlides(unittest.TestCase):
    def test_shared_return_requires_plane_coverage_on_both_layers(self):
        result = explain(OUT / "route-vl822", read(OUT / "review-vl822.json"), 45)
        group = next(g for g in result["constraints"] if g["pair"] == "DP17")
        self.assertGreater(group["counts"]["clear_of_pair"], 0)
        self.assertEqual(group["counts"]["full_land"], 0)
        self.assertEqual(
            group["missing_by_layer"], dict.fromkeys(("Inner1", "Inner4"), group["counts"]["clear_of_pair"])
        )
        with self.assertRaises(ValueError):
            explain(OUT / "route-vl822", read(OUT / "review-vl822.json"), float("inf"))

    def test_aggregate_replays_each_intermediate_copper_and_return(self):
        stages = [
            payload(folder / "route-vl822", read(folder / f"{prefix}-vl822.json"))
            for folder, prefix in (
                (RUNS / "vl822-align-20261212", "review"),
                (RUNS / "vl822-returns-20261212", "review"),
                (BASE, "verified"),
                (OUT, "review"),
            )
        ]
        total = sequence(stages)["total"]
        self.assertEqual(total["count"], 3)
        self.assertEqual(len(total["readings"]), 22)
        self.assertEqual(sum(m["before_at"] != m["at"] for m in total["readings"]), 6)
        self.assertTrue(all(m["new_mil"] < m["old_mil"] for m in total["readings"]))
        with self.assertRaises(ValueError):
            sequence(stages[:1] + stages[2:])
        stages[1]["balance"]["readings"][0]["new_mil"] += 1
        with self.assertRaisesRegex(ValueError, "measurements disagree"):
            sequence(stages)

    def test_all_moves_undo_to_exact_previous_sha(self):
        dest = OUT / "route-vl822"
        old = read(BASE / "verified-vl822.json")
        r = verify(
            CASE / "junctionverified-audit",
            BLANK / "input-104",
            dest,
            dest / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
            (2, 1),
        )
        r = json.loads(json.dumps(r, allow_nan=False))
        event = r["pair_via_slides"]
        self.assertEqual(old["sha256"], event["before_sha256"])
        for key in (
            "ordinary_paths",
            "ground_fanout",
            "return_balance",
            "return_corridor",
            "lines",
            "vias",
            "placements",
        ):
            self.assertEqual(r[key], old[key], key)
        self.assertLess(max(m["new_mil"] for m in event["readings"]), 50)
        self.assertGreaterEqual(len(event["vias"]), 6)
        self.assertFalse(r["issues"])
        first = payload(BASE / "route-vl822", old)
        last = payload(dest, r)
        self.assertEqual(compare(last, first), sorted({g["pair"] for g in event["groups"]}))
        last["holes"][-1][1] += 1
        with self.assertRaises(ValueError):
            compare(last, first)

    def test_no_edit_to_original_or_locked_pair(self):
        d = loaded(BASE / "route-vl822")
        r = read(BASE / "route-vl822" / "report.json")
        before = tracks(d), deepcopy(r)
        new, report = rs.optimize(d, r, read(Z_FILE), infer_channels(d), (), 120000)
        self.assertEqual((tracks(d), r), before)
        self.assertEqual(tracks(new), read(OUT / "route-vl822" / "tracks.json"))
        self.assertTrue(any(g["pair"] == "DP20" for g in report["pair_via_slides"]["groups"]))
        rows = {p["name"]: p for p in r["pairs"]}
        groups = rs._pairs(d, rows, r["targets"], run_si(d), {"HSD0+"})
        self.assertFalse(any(g[0]["name"] == "DP20" for g in groups))
        self.assertFalse(rs._pairs(d, rows, r["targets"], run_si(d), {"GND"}))

    def test_reject_misreported_geometry_and_unknown_edits(self):
        d = loaded(OUT / "route-vl822")
        b = loaded(BLANK / "input-104")
        r = read(OUT / "route-vl822" / "report.json")
        t = run_si(d)
        for change in (
            lambda p: p["groups"][0].update(delta_mil=[0, -2]),
            lambda p: p["groups"][0].update(new_mil=[1, 1]),
            lambda p: p["vias"][0]["before"].__setitem__(1, 1),
            lambda p: p["lines"].pop(),
            lambda p: p["groups"].pop(),
        ):
            altered = deepcopy(r)
            change(altered["pair_via_slides"])
            with self.assertRaises(ValueError):
                check_pair_slides(d, altered, t, b, read(Z_FILE), read(CHANNEL_FILE))
