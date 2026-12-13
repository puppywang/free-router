"""Automatic placement of generated plane stitches, with independent readback."""

import json
import math
import unittest
from copy import deepcopy
from unittest.mock import patch

import numpy as np
from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_route_pairs import corridor

from bench.audit_pair_trial import check_balance, verify
from bench.trial_view import compare, payload
from free_router import return_balance as rb
from free_router.branch_route import via_profile
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.model import Seg, Via
from free_router.si import run_si
from free_router.spacing import editor_gaps

BASE = RUNS / "vl822-align-20261212"
OUT = RUNS / "vl822-returns-20261212"


class TestAllocation(unittest.TestCase):
    def test_shared_stitch_can_improve_two_pairs_but_never_sacrifice_a_return(self):
        targets = [(0, 0), (10, 0), (50, 0)]
        sites = [(0, 5), (50, 35), (10, 10), (50, 10), (3, 4)]
        fixed = np.array([math.inf, math.inf, math.inf])
        old = np.array([5, math.hypot(10, 5), 35])
        chosen = rb._search(targets, fixed, sites, [0, 1], 12, old)
        self.assertEqual(set(chosen), {3, 4})
        # A shorter worst path cannot justify any regression of the first path.
        self.assertEqual(rb._search(targets, fixed, sites[:3], [0, 1], 12, old), [0, 1])

    def test_two_annuli_release_each_other_in_one_assignment(self):
        targets = [(6, 9), (6, -9)]
        sites = [(0, 0), (12, 0), (6, 8), (6, -8)]
        old = np.full(2, math.hypot(6, 9))
        pinned = np.full(2, math.inf)
        for one in sites[2:]:
            self.assertEqual(rb._search(targets, pinned, sites[:2] + [one], [0, 1], 11, old), [0, 1])
        chosen = rb._search(targets, pinned, sites, [0, 1], 11, old)
        self.assertEqual(set(chosen), {2, 3})
        # These two individually useful positions would collide with one another.
        self.assertEqual(rb._search(targets, pinned, sites[:2] + [(6, 4), (6, -4)], [0, 1], 11, old), [0, 1])

    def test_existing_plated_return_and_minimum_pitch_are_respected(self):
        targets = [(0, 0), (100, 0)]
        sites = [(4, 0), (92, 0), (102, 0), (96, 0)]
        chosen = rb._search(targets, np.array([1, math.inf]), sites, [0, 1], 15, np.array([1, 8]))
        self.assertEqual(set(chosen), {0, 2})

    def test_ignore_unowned_duplicate_and_attached_holes(self):
        board = corridor(120)
        board.vias = [Via("GND", x, 0, 18, 8) for x in (-120, -60, 0, 60, 120)]
        board.segs = [Seg("GND", "Top", 0, 0, 0, 52, 5)]
        moves = [dict(reason="stitch", net="GND", after=[x, 0]) for x in (-120, -60, -60, 0)]
        moves.append(dict(reason="reroute", net="GND", after=[60, 0]))
        self.assertEqual(rb._movable(board, [dict(moves=moves)], "GND"), [(0, 0, 0)])

    def test_protected_planes_and_absent_rule_never_enter_catalogue(self):
        b = corridor()
        b.source.update(dsn="not-used", hole_gap_mil=12)
        report = dict(ground_targets={"GND": {}})
        with patch.object(rb, "_propose", side_effect=AssertionError("locked plane")):
            self.assertIsNone(rb.optimize(b, report, ["GND"], 500))
            b.source["spec"] = {"prewires": {"vias": [dict(net="GND")]}}
            self.assertIsNone(rb.optimize(b, report, [], 500))
            del b.source["hole_gap_mil"]
            self.assertIsNone(rb.optimize(b, report, [], 500))


@unittest.skipUnless((OUT / "review-vl822.json").exists(), "Missing ground balance results")
class TestReturnReadback(unittest.TestCase):
    def test_full_replay_preserves_all_signals_and_reference_access(self):
        directory = OUT / "route-vl822"
        actual = verify(
            CASE / "junctionverified-audit",
            RUNS / "vl822-ground-20261212" / "input-104",
            directory,
            directory / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        base = read(BASE / "review-vl822.json")
        actual = json.loads(json.dumps(actual, allow_nan=False))
        self.assertEqual(actual["return_balance"]["before_sha256"], base["sha256"])
        for k in ("lines", "vias", "ordinary_paths", "branches", "pairs", "channels", "ground_fanout"):
            self.assertEqual(actual[k], base[k])
        self.assertTrue(all(item["model_connected"] for item in actual["plane_access"]["GND"]))
        measures = actual["return_balance"]["readings"]
        self.assertEqual(len(measures), 22)
        self.assertTrue(all(v["new_mil"] <= v["old_mil"] + 1e-7 for v in measures))
        self.assertGreaterEqual(sum(v["new_mil"] < v["old_mil"] - 1e-6 for v in measures), 20)
        self.assertLess(max(v["new_mil"] for v in measures), 70)
        self.assertEqual(len(actual["return_adjustments"]), 1)
        self.assertFalse(actual["issues"])
        original = payload(BASE / "route-vl822", base)
        final = payload(directory, actual)
        self.assertIn("DP17", compare(final, original))
        final["holes"][0][1] += 0.01
        with self.assertRaises(ValueError):
            compare(final, original)

    def test_reject_unearned_claims_or_changed_inputs(self):
        directory = OUT / "route-vl822"
        board = load_workdir(directory)
        board.source["editor_gaps"] = editor_gaps(read(directory / "drc_rules.json"))
        earlier = load_workdir(RUNS / "vl822-ground-20261212" / "input-104")
        r = read(directory / "report.json")
        si = run_si(board)
        for mutate in (
            lambda t: t["return_balance"]["planes"][0].update(after_max_mil=1),
            lambda t: t["return_balance"]["changes"][0].update(before=[5, 6]),
            lambda t: t["return_balance"]["changes"].pop(),
            lambda t: t["options"].update(locked=["GND"]),
            lambda t: t["options"].update(balance_returns=False),
        ):
            trial = deepcopy(r)
            mutate(trial)
            with self.assertRaises(ValueError):
                check_balance(board, trial, si, earlier)
        with self.assertRaisesRegex(ValueError, "full rebuild"):
            check_balance(board, r, si, board)

    def test_reproducible_placement_without_editing_the_incumbent(self):
        for name in ("vl822", "triple"):
            if not (OUT / f"review-{name}.json").exists():
                continue
            base = BASE / f"route-{name}"
            b = load_workdir(base)
            rules = read(base / "drc_rules.json")
            b.source.update(editor_gaps=editor_gaps(rules), pair_reference_gap=9.35, **via_profile(rules))
            report = read(base / "report.json")
            old, rows = tracks(b), deepcopy(report["pairs"])
            new, r = rb.optimize(b, report, (), 120000)
            self.assertEqual(old, tracks(b))
            self.assertEqual(rows, report["pairs"])
            self.assertEqual(r["placements"], report["placements"])
            self.assertEqual(tracks(new), read(OUT / f"route-{name}" / "tracks.json"))
            self.assertEqual(
                r["return_balance"]["changes"], read(OUT / f"review-{name}.json")["return_balance"]["changes"]
            )
