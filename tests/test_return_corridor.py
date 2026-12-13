"""Paired trace compaction and a shared return have to be legal together."""

import json
import math
import unittest
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from itertools import pairwise, product

from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_route_pairs import corridor

from bench.audit_pair_trial import check_corridor, check_slide, verify
from bench.trial_view import compare, payload
from free_router import return_corridor as rc
from free_router.branch_route import editor_profile
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.layout_relief import infer_channels
from free_router.model import Seg, Via
from free_router.si import run_si
from free_router.spacing import editor_gaps

BASE = RUNS / "vl822-returns-20261212"
OUT = RUNS / "vl822-corridor-20261212"
BLANK = RUNS / "vl822-ground-20261212"


def sample(turn=0, mirror=False, reverse=False):
    b = corridor(165)

    def rotate(x, y):
        if mirror:
            x = -x
        for _ in range(turn):
            x, y = -y, x
        return x, y

    for j, n in enumerate(("LANE+", "LANE-")):
        points = [rotate(x + 16 * j, y) for x, y in ((45, -20), (25, 0), (25, 55), (80, 110))]
        for i, (a, c) in enumerate(pairwise(points)):
            if reverse and (i + j) % 2:
                a, c = c, a
            b.segs.append(Seg(n, "Top", *a, *c, 5))
    v = Via("GND", *rotate(-66, 33), 18, 8)
    b.vias = [v]
    mid = b.segs[1]
    hits = {(mid.net, mid.layer, rc._ends(mid))}
    return b, [(rotate(19, 28), [24.0, 24.0], hits)]


class TestSlide(unittest.TestCase):
    def test_rotations_mirrors_and_reversed_segments(self):
        for turn, mirror, reverse in product(range(4), (False, True), (False, True)):
            with self.subTest(turn=turn, mirror=mirror, reverse=reverse):
                b, sites = sample(turn, mirror, reverse)
                prev = tracks(b)
                new, edits, _, shift = next(rc._routes(b, b.diff_pairs[0], b.vias[0], sites, 100, Counter()))
                self.assertEqual(shift, 15)
                self.assertEqual(tracks(b), prev)
                self.assertEqual(len(edits), 6)
                self.assertEqual((new.vias[0].x, new.vias[0].y), sites[0][0])
                self.assertEqual(sum(s.length for s in b.segs[:3]), sum(s.length for s in b.segs[3:]))
                saving = 2 * shift * (math.sqrt(2) - 1)
                for i in (0, 3):
                    self.assertAlmostEqual(
                        sum(s.length for s in b.segs[i : i + 3]) - sum(s.length for s in new.segs[i : i + 3]),
                        saving,
                    )
                end = tracks(new)
                check_slide(
                    dict(
                        saved_per_leg_mm=saving * 0.0254,
                        shift_mil=shift,
                        edits=[dict(before=prev["lines"][i], after=end["lines"][i]) for i in edits],
                    )
                )

    def test_never_slide_through_a_branch_landing_width_break_or_layer_change(self):
        for kind in ("via", "junction", "width", "layer", "arc"):
            b, sites = sample()
            if kind == "via":
                b.vias.append(Via("LANE+", 25, 0, 16, 8))
            elif kind == "junction":
                b.segs.append(Seg("LANE+", "Top", 25, 0, -5, 0, 5))
            else:
                b.segs[1] = replace(
                    b.segs[1], **{"layer": {"layer": "Bottom"}, "width": {"w": 7}, "arc": {"arc": 0}}[kind]
                )
            self.assertEqual(list(rc._matches(b, b.diff_pairs[0])), [], kind)

    def test_reject_unreleased_obstacle_and_full_blockage_of_the_mate(self):
        b, sites = sample()
        sites[0][2].add(("LANE+", "Top", ((10, 10), (0, 0))))
        self.assertFalse(list(rc._routes(b, b.diff_pairs[0], b.vias[0], sites, 80, Counter())))
        b, sites = sample()
        b.segs.append(Seg("BUS", "Top", 53, -10, 53, 40, 5))
        self.assertFalse(list(rc._routes(b, b.diff_pairs[0], b.vias[0], sites, 80, Counter())))

    def test_skip_locked_or_retained_ground_and_previously_accepted_solution(self):
        b, _ = sample()
        b.source.update(dsn="unused", hole_gap_mil=12)
        r = dict(ground_targets={"GND": {}})
        self.assertIsNone(rc.optimize(b, r, None, None, {"GND"}, 500))
        self.assertIsNone(rc.optimize(b, r, None, None, (), 0))
        self.assertIsNone(rc.optimize(b, dict(r, return_corridor={"target": "A"}), None, None, (), 500))
        b.source["spec"] = {"prewires": {"vias": [dict(net="GND")]}}
        self.assertIsNone(rc.optimize(b, r, None, None, (), 500))


def loaded(directory):
    b = load_workdir(directory)
    rules = read(directory / "drc_rules.json")
    b.source.update(editor_gaps=editor_gaps(rules), pair_reference_gap=9.35, **editor_profile(rules))
    return b


@unittest.skipUnless((OUT / "verified-vl822.json").exists(), "Missing paired return runs")
class TestJointReadback(unittest.TestCase):
    def test_full_replay_matches_both_earlier_stages(self):
        directory = OUT / "route-vl822"
        baseline = read(BASE / "review-vl822.json")
        actual = verify(
            CASE / "junctionverified-audit",
            BLANK / "input-104",
            directory,
            directory / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
            (2, 1),
        )
        actual = json.loads(json.dumps(actual, allow_nan=False))
        event = actual["return_corridor"]
        self.assertEqual(event["before_sha256"], baseline["sha256"])
        for k in (
            "return_balance",
            "ordinary_paths",
            "pairs",
            "channels",
            "placements",
            "lines",
            "vias",
            "ground_fanout",
        ):
            self.assertEqual(actual[k], baseline[k], k)
        self.assertEqual((event["blocker"], event["target"]), ("DP20", "DP19"))
        self.assertGreater(event["saved_per_leg_mm"], 0.44)
        measures = event["readings"]
        self.assertEqual(len(measures), 22)
        self.assertTrue(all(t["new_mil"] <= t["old_mil"] + 1e-7 for t in measures))
        self.assertLess(max(t["new_mil"] for t in measures), 54)
        self.assertAlmostEqual(*event["new_mil"])
        self.assertFalse(actual["issues"])
        old = payload(BASE / "route-vl822", baseline)
        result = payload(directory, actual)
        self.assertEqual(compare(result, old), ["DP19", "DP20"])
        result["wires"][0][2] += 1
        with self.assertRaises(ValueError):
            compare(result, old)
        event["before"][1] += 1
        with self.assertRaises(ValueError):
            payload(directory, actual)

    def test_deterministic_without_edits_to_input(self):
        b = loaded(BASE / "route-vl822")
        r = read(BASE / "route-vl822" / "report.json")
        saved = deepcopy(r)
        prev = tracks(b)
        new, report = rc.optimize(b, r, read(Z_FILE), infer_channels(b), (), 120000)
        self.assertEqual(tracks(b), prev)
        self.assertEqual(r, saved)
        self.assertEqual(tracks(new), read(OUT / "route-vl822" / "tracks.json"))
        self.assertEqual(
            report["return_corridor"]["edits"], read(OUT / "verified-vl822.json")["return_corridor"]["edits"]
        )

    def test_reject_inconsistent_physical_evidence(self):
        d = OUT / "route-vl822"
        b = loaded(d)
        before = load_workdir(BLANK / "input-104")
        r = read(d / "report.json")
        si = run_si(b)
        z = read(Z_FILE)
        series = read(CHANNEL_FILE)
        for mutate in (
            lambda t: t["return_corridor"].update(shift_mil=1),
            lambda t: t["return_corridor"].update(before_sha256="0" * 64),
            lambda t: t["return_corridor"]["edits"].pop(),
            lambda t: t["return_corridor"].update(new_mil=[1, 1]),
            lambda t: t["options"].update(locked=["HSD0-"]),
            lambda t: t["options"].update(locked=["GND"]),
            lambda t: t["options"].update(return_corridors=False),
        ):
            altered = deepcopy(r)
            mutate(altered)
            with self.assertRaises(ValueError):
                check_corridor(b, altered, si, before, z, series)
