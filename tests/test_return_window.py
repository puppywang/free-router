"""Continuous exclusion, grouped blockers and bounded bypass release."""

import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from test_route_pairs import corridor

from bench.audit_pair_trial import read
from bench.bypass_view import inspect
from bench.refine_return_windows import load, verify_edit
from bench.return_windows import diagnose
from free_router.bundle_job import tracks
from free_router.model import Seg, Via
from free_router.return_bypass import optimize
from free_router.return_window import ReturnWindow


class WindowTests(unittest.TestCase):
    def test_continuous_exclusion_requires_both_independent_blockers(self):
        b = corridor()
        b.segs = [Seg("A", "Top", -30, 0, 30, 0, 5), Seg("B", "Bottom", 0, -30, 0, 30, 5)]
        w = ReturnWindow(b, "GND", 18, {})
        result = w.blockers("HOST", (0, 0), 13)
        self.assertEqual(result["all"]["status"], "excluded")
        self.assertEqual(result["necessary"], ["net/A", "net/B"])
        self.assertEqual(w.search((0, 0), 13, budget=2)["status"], "unknown")
        self.assertEqual(w.search((0, 0), 30)["status"], "candidate")

    def test_ground_copper_and_plane_void_are_not_free_sites(self):
        b = corridor()
        b.vias = [Via("GND", 0, 0, 18, 8)]
        self.assertEqual(ReturnWindow(b, "GND", 18, {}).search((0, 0), 15)["status"], "excluded")
        shell = (b.outline, [(-210, -62), (210, -62), (210, 62), (-210, 62)])
        void = ((-3, -3, 3, 3), [(-3, -3), (3, -3), (3, 3), (-3, 3)])
        fills = {k: [(shell, [void])] for k in b.planes["GND"]}
        index = ReturnWindow(replace(b, vias=[]), "GND", 18, fills)
        self.assertEqual(index.search((0, 0), 8)["status"], "excluded")
        self.assertEqual(index.search((0, 0), 31)["status"], "candidate")
        with self.assertRaises(ValueError):
            index.search((0, 0), float("nan"))

    def test_single_pair_blocks_without_any_external_copper(self):
        b = corridor()
        b.segs = [Seg("LANE+", "Top", -40, 0, 40, 0, 5)]
        c = ReturnWindow(b, "GND", 18, {}).blockers("HOST", (0, 0), 12)
        self.assertEqual(c["pair_only"]["status"], "excluded")
        self.assertNotIn("necessary", c)


ROOT = Path("runs/guard-20261213")
BASE = ROOT / "fixed12.5"
FINAL = ROOT / "refined12.5"
PROOF = ROOT / "checked-fixed12.5.json"
ZFILE = Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json")


@unittest.skipUnless(PROOF.exists() and (FINAL / "report.json").exists(), "no live fixture")
class BypassReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.z = read(ZFILE)
        cls.audit = read(PROOF)
        cls.log = read(BASE / "report.json")
        cls.windows = diagnose(BASE, cls.audit)["windows"]
        cls.board = load(BASE, 12.5)

    def test_discovers_opposite_layer_obstacles_and_reproduces_copper(self):
        blockers = {r["signal"]: r["necessary"] for r in self.windows}
        self.assertEqual(blockers["SSRX0-"], ["pair/DP14", "pair/DP19"])
        self.assertEqual(blockers["HSD3+"], ["component/CV14"])
        self.assertEqual(blockers["HSD3-"], ["component/CV14"])
        raw = tracks(self.board)
        trial, plan = optimize(self.board, self.log, self.windows, self.z)
        self.assertEqual(raw, tracks(self.board))
        self.assertEqual(tracks(trial), read(FINAL / "tracks.json"))
        self.assertEqual(plan, read(FINAL / "report.json")["plan"])
        self.assertEqual(plan["placement"]["ref"], "CV14")
        self.assertEqual(len(trial.vias), len(self.board.vias))

    def test_disabled_placement_locked_and_unassigned(self):
        self.assertIsNone(optimize(self.board, self.log, self.windows, self.z, radius=0))
        for k, v in (
            ("locked", ["HSD3+"]),
            ("locked_refs", ["CV14"]),
            ("locked", ["GND"]),
            ("locked", ["VCC_3V3"]),
        ):
            log = deepcopy(self.log)
            log["options"][k] = v
            self.assertIsNone(optimize(self.board, log, self.windows, self.z))
        self.assertIsNone(optimize(self.board, dict(self.log, rail_targets={}), self.windows, self.z))

    def test_audit_rejects_stale_proof_or_unrelated_edits(self):
        q = load(FINAL, 12.5)
        proof = read(FINAL / "report.json")["plan"]
        for field, value in (("stitch", 149), ("segments", [1, 2]), ("feeds", [659, 709])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                verify_edit(self.board, q, dict(proof, **{field: value}), self.log, self.audit, self.z)
        t = replace(q, segs=q.segs.copy())
        t.segs[0] = replace(t.segs[0], w=t.segs[0].w + 1)
        with self.assertRaises(ValueError):
            verify_edit(self.board, t, proof, self.log, self.audit, self.z)

    def test_independent_physical_and_electrical_replay(self):
        view = inspect(BASE, PROOF, FINAL, ZFILE)
        self.assertLess(view["bypass"]["peak"], view["bypass"]["strict"])
        self.assertGreater(view["bypass"]["saved"], 0.25)
        self.assertEqual(view["before"]["pairs"], view["after"]["pairs"])
        self.assertEqual(len(view["bypass"]["readings"]), 22)
