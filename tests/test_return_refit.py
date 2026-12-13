"""A local return adjustment must leave every other reference path intact."""

import unittest
from collections import Counter
from copy import deepcopy
from unittest.mock import patch

from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_route_pairs import corridor

from bench.audit_pair_trial import check_returns, verify
from bench.trial_view import compare, payload
from free_router import return_refit as rr
from free_router.branch_route import editor_profile
from free_router.io_easyeda import load_workdir
from free_router.si import run_si
from free_router.spacing import editor_gaps

OUT = RUNS / "vl822-portfolio-20261212"
BASE = RUNS / "vl822-ground-20261212"


class ReturnRefit(unittest.TestCase):
    def test_no_omission_and_no_cross_pair_tradeoff(self):
        def make(*d):
            return dict(return_paths=[dict(net=str(k), at=[1, k], nearest_mil=t) for k, t in enumerate(d)])

        self.assertTrue(rr.no_regression(make(45, 25, 60), make(42, 25, 30)))
        for b in (make(40, 26, 50), make(40, 25), make(40, 25, None), make(20, 20, 20, 30)):
            self.assertFalse(rr.no_regression(make(45, 25, 60), b))

    def test_only_corresponding_moved_vias_are_considered(self):
        def path(x, y):
            return dict(
                path={
                    k: dict(net=k, transitions=[dict(kind="via", xy=[0, y]), dict(kind="via", xy=[x, i])])
                    for i, k in enumerate(("p", "n"))
                }
            )

        s = dict(
            return_paths=[dict(net=k, at=[12, i], need="via", missing=False) for i, k in enumerate(("p", "n"))]
        )
        a, b = path(10, 0), path(12, 0)
        changed = list(rr._moved(a, b, s))
        self.assertEqual(len(changed), 1)
        self.assertEqual(changed[0][0], ((10, 0), (10, 1)))
        self.assertFalse(list(rr._moved(a, a, s)))
        s["return_paths"][0]["need"] = "cap"
        self.assertFalse(list(rr._moved(a, b, s)))

    def test_empty_authorization_leaves_source_ground_fixed(self):
        b = corridor()
        with patch.object(rr, "_sites", side_effect=AssertionError("should never enter site search")):
            self.assertEqual(rr.retarget(b, {}, {}, {}, {}, []), (b, {}, {}, []))


@unittest.skipUnless((OUT / "review-final.json").is_file(), "Missing completed local layouts")
class ReturnReadback(unittest.TestCase):
    def test_refit_replay_preserves_costs_and_obeys_locks(self):
        b = load_workdir(OUT / "route-final")
        r = read(OUT / "route-final" / "report.json")
        rules = read(OUT / "route-final" / "drc_rules.json")
        b.source.update(editor_gaps=editor_gaps(rules), pair_reference_gap=9.35, **editor_profile(rules))
        row = next(r for r in r["pairs"] if r["name"] == "DP17")
        old = r["pair_exchanges"][0]["before"]["DP17"]
        si = run_si(b)
        original = deepcopy(row)
        args = (b, si, row, old, r["ground_targets"])
        with patch.object(rr, "_sites", side_effect=AssertionError("locked via")):
            self.assertFalse(rr.retarget(*args, ["GND"])[3])
        q, after, updated, events = rr.retarget(*args, [])
        (event,) = events
        self.assertEqual(event["old_mil"], [83.7, 75.9])
        self.assertLess(max(event["new_mil"]), 50.0)
        self.assertEqual(row, original)
        self.assertNotEqual(row, updated)
        self.assertEqual(len(b.vias), len(q.vias))
        self.assertEqual(b.segs, q.segs)
        self.assertEqual(sum(a != c for a, c in zip(b.vias, q.vias)), 1)
        self.assertTrue(rr.no_regression(si, after))

    @unittest.skipUnless((OUT / "review-refit.json").is_file(), "Missing return refit trials")
    def test_verified_refit_and_tampered_distances(self):
        out = OUT / "route-refit"
        r = verify(
            CASE / "junctionverified-audit",
            BASE / "input-104",
            out,
            out / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertEqual(r["vias"], 191)
        self.assertFalse(r["issues"])
        board = load_workdir(out)
        report = read(out / "report.json")
        si = run_si(board)
        report["return_adjustments"][0]["old_mil"][0] += 1
        with self.assertRaisesRegex(ValueError, "Incorrect return improvement"):
            check_returns(board, report, si)
        report["options"]["locked"] = ["GND"]
        with self.assertRaisesRegex(ValueError, "Unexpected return edit"):
            check_returns(board, report, si)

    @unittest.skipUnless((OUT / "review-refit-tight.json").is_file(), "Missing paired via trials")
    def test_only_one_isolated_ground_via_changes(self):
        for suffix in ("", "-shift", "-tight"):
            before = read(OUT / ("review-final" + suffix + ".json"))
            review = read(OUT / ("review-refit" + suffix + ".json"))
            old = read(OUT / ("route-final" + suffix) / "tracks.json")
            new = read(OUT / ("route-refit" + suffix) / "tracks.json")
            self.assertEqual(old["lines"], new["lines"])
            self.assertEqual(before["ordinary_paths"], review["ordinary_paths"])
            self.assertEqual(before["pairs"], review["pairs"])
            self.assertEqual(before["channels"], review["channels"])
            (change,) = review["return_adjustments"]
            self.assertLess(max(change["new_mil"]), max(change["old_mil"]))
            for left, right, key in ((old, new, "before"), (new, old, "after")):
                diff = Counter(map(tuple, left["vias"])) - Counter(map(tuple, right["vias"]))
                self.assertEqual(diff, Counter({("GND", *change[key], 18, 8): 1}))
        full = payload(OUT / "route-refit", read(OUT / "review-refit.json"))
        original = payload(BASE / "route-array", read(BASE / "review-array.json"))
        self.assertEqual(compare(full, original), ["DP14", "DP17"])
        full["adjustments"] = []
        with self.assertRaisesRegex(ValueError, "Copper outside"):
            compare(full, original)
