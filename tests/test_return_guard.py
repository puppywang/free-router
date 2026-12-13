"""Regression tests for recovering shorter returns after full route selection."""

import json
import math
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from test_prefix_fit import simple
from test_route_pairs import Z

from bench import audit_return_guard
from bench.audit_pair_trial import read
from free_router import return_guard
from free_router.branch_route import editor_profile
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.refine import quality
from free_router.si import run_si
from free_router.spacing import editor_gaps


def example(through=False):
    b, log = simple()
    b.source.update(pair_reference_gap=6)
    if through:
        jack = b.comps["J2"]
        jack.pads = [
            replace(
                p,
                x=p.x + 0.04,
                layers=frozenset({"*"}),
                geometry=tuple(replace(p.geometry[0], layer=k) for k in Z),
            )
            for p in jack.pads
        ]
        b.vias = [b.vias[i] for i in (0, 2)] + [replace(v, x=-40) for v in b.vias[4:6]]
        b.segs = [replace(s, x2=172) if s.layer == "Bottom" else s for s in b.segs if s.x1 < 0]
        log["pairs"][0]["after"] = quality(b, b.diff_pairs[0], Z)
    log.update(return_paths=run_si(b)["return_paths"], reference_search={"mode": "compared"})
    log["options"].update(
        adaptive_reference=True, reference_fit_enabled=True, octagonal_reference=True, budget=4096
    )
    strict = replace(b, vias=[replace(v, y=v.y * 0.8) if v.net == "GND" else v for v in b.vias])
    return b, log, strict, run_si(strict)


def solve(args, z=Z, tx=(), locked=(), budget=4096):
    return return_guard.optimize(*args, z, tx, locked, budget)


def undo(t, new, strict, z=Z, tx=()):
    return audit_return_guard.review(
        t, json.loads(json.dumps(new)), run_si(t), replace(t, segs=[], vias=[]), z, tx, strict, raw=tracks(t)
    )


class ReturnGuard(unittest.TestCase):
    def test_partial_gain_keeps_each_transition_and_restores_exactly(self):
        args = example()
        board, log, strict, _ = args
        original = tracks(board), deepcopy(log)
        trial, report = solve(args)
        self.assertEqual(original, (tracks(board), log))
        prev, _, _, raw, proof = undo(trial, report, strict)
        self.assertEqual(tracks(prev), tracks(board))
        self.assertEqual(raw, tracks(board))
        self.assertEqual(len(proof["readings"]), 4)
        self.assertTrue(all(r["new_mil"] <= r["old_mil"] + 1e-7 for r in proof["readings"]))
        group = proof["groups"][0]
        self.assertAlmostEqual(group["before_mil"], math.hypot(6, 30))
        self.assertAlmostEqual(group["after_mil"], 30, places=3)
        self.assertGreater(group["after_mil"], group["strict_mil"])
        self.assertEqual(group["stitches"], [])
        self.assertEqual(trial.vias[4:], board.vias[4:])

    def test_terminal_pin_rounding_keeps_both_barrels_and_frozen_tips(self):
        args = example(True)
        t, r = solve(args)
        proof = undo(t, r, args[2])[-1]
        g = proof["groups"][0]
        self.assertGreater(g["before_mil"] - g["after_mil"], 5)
        for leg in ("p", "n"):
            a, b = (g[key]["path"][leg] for key in ("before", "after"))
            self.assertEqual([x["kind"] for x in b["transitions"]], ["via", "pin"])
            self.assertEqual(a["transitions"][1], b["transitions"][1])
            self.assertAlmostEqual(b["barrel_mm"], 3.0)
            self.assertAlmostEqual(b["mm"], a["mm"])
        self.assertEqual([s.x2 for s in t.segs if s.layer == "Bottom"], [172, 172])

    def test_skip_locked_unchanged_ineligible_and_low_budget(self):
        args = example()
        for net in ("LANE+", "LANE-"):
            self.assertIsNone(solve(args, locked=[net]))
        self.assertIsNone(solve(args, budget=511))
        b, log, strict, _ = args
        self.assertIsNone(solve((b, log, b, log)))
        self.assertIsNone(solve((b, log, replace(strict, comps={}), args[-1])))
        t, r = solve(args)
        self.assertIsNone(solve((t, r, *args[2:])))

    def test_audit_refuses_modified_evidence_or_missing_strict(self):
        args = example()
        t, r = solve(args)
        for key in ("strict_mil", "before_mil", "after_mil", "reach_mil"):
            bad = deepcopy(r)
            bad["return_guard"]["groups"][0][key] += 0.1
            with self.subTest(key=key), self.assertRaises(ValueError):
                undo(t, bad, args[2])
        for strict in (None, args[0]):
            with self.assertRaises(ValueError):
                undo(t, r, strict)
        for key in ("budget", "locked", "reference_fit_enabled"):
            bad = deepcopy(r)
            bad["options"][key] = ["LANE+"] if key == "locked" else 0
            with self.subTest(key=key), self.assertRaises(ValueError):
                undo(t, bad, args[2])


ARCHIVE = Path("runs/regions-20261213/compact12.5")
STRICT = Path("runs/gap-sweep-20261213/adaptfixed12p5")


@unittest.skipUnless(all((p / "report.json").is_file() for p in (ARCHIVE, STRICT)), "no live fixture")
class GuardArchive(unittest.TestCase):
    def test_two_distinct_topologies_and_three_stitches_in_one_batch(self):
        b, strict = load_workdir(ARCHIVE), load_workdir(STRICT)
        cfg = read(ARCHIVE / "drc_rules.json")
        b.source.update(pair_reference_gap=12.5, editor_gaps=editor_gaps(cfg), **editor_profile(cfg))
        report = read(ARCHIVE / "report.json")
        z = read(Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"))
        tx = read(Path("runs/vl822-tool-limit-20261212/channels.json"))
        t, r = solve((b, report, strict, read(STRICT / "report.json")), z, tx)
        prev, old, _, _, proof = undo(t, r, strict, z, tx)
        self.assertEqual(tracks(prev), tracks(b))
        self.assertEqual(old["pairs"], report["pairs"])
        self.assertEqual(len(proof["readings"]), 22)
        self.assertEqual({g["pair"] for g in proof["groups"]}, {"DP12", "DP17"})
        self.assertTrue(all(g["before_mil"] - g["after_mil"] > 6 for g in proof["groups"]))
        self.assertEqual(sum(len(g["stitches"]) for g in proof["groups"]), 3)
        bad = deepcopy(r)
        bad["return_guard"]["groups"][0]["stitches"][0]["owner"] = "DP17"
        with self.assertRaises(ValueError):
            undo(t, bad, strict, z, tx)
