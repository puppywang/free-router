"""Return geometry and paired-via fitting at actual editor precision."""

import json
import unittest
from dataclasses import replace
from pathlib import Path

from bench.fit_editor_planes import _fingerprint, analyze
from free_router import fill_fit as fit
from free_router.bundle_job import tracks
from free_router.model import Board, Seg, Via
from free_router.parallel_job import _load
from free_router.si import run_si


def example():
    return Board(
        (-100, -100, 100, 100),
        ["Top", "Inner1", "Inner2", "Bottom"],
        {},
        routed=True,
        diff_pairs=[{"name": "DP", "p": "A", "n": "B"}],
        segs=[Seg("A", "Top", -25, 18, 30, 18, 5)],
        vias=[Via("B", 0, 0, 18, 8)],
    )


class Geometry(unittest.TestCase):
    def test_calibrated_gap_and_tangent(self):
        b = example()
        self.assertFalse(fit.crossings(b, "GND", 6.05))
        self.assertFalse(fit.crossings(b, "GND", 9))
        result = fit.crossings(b, "GND", 9.1)
        self.assertAlmostEqual(result[0]["depth_mil"], 0.1)
        self.assertEqual(result[0]["at"], [0, 18])
        b.vias = [replace(b.vias[0], net="A"), replace(b.vias[0], net="GND")]
        self.assertFalse(fit.crossings(b, "GND", 9.1))

    def test_tail_stays_octilinear_and_anchored(self):
        arm = Seg("GND", "Top", 40, 40, 10, 10, 10)
        via = Via("GND", 34, 44, 18, 8)
        paths = list(fit._extend(arm, via))
        self.assertEqual(len(paths), 2)
        for a, b in paths:
            self.assertEqual((a.x1, a.y1), (34, 44))
            self.assertEqual((b.x2, b.y2), (10, 10))
            self.assertEqual((a.x2, a.y2), (b.x1, b.y1))
            for s in (a, b):
                self.assertTrue(
                    s.x1 == s.x2 or s.y1 == s.y2 or abs(s.x1 - s.x2) == abs(s.y1 - s.y2)
                )

    def test_warning_match_checks_severity_position_and_type(self):
        row = {
            "description": "contact",
            "type": "via_dangling",
            "severity": "warning",
            "items": [{"description": "via", "pos": {"x": 1, "y": 2}}],
        }
        for bad in (dict(row, type="clearance"), dict(row, severity="error")):
            with self.assertRaises(ValueError):
                _fingerprint([bad])
        other = dict(row, items=[dict(row["items"][0], pos={"x": 2, "y": 1})])
        self.assertNotEqual(_fingerprint([row]), _fingerprint([other]))


ROOT = Path(__file__).resolve().parents[1] / "runs"
LIVE = ROOT / "live-20261214"
SEED = ROOT / "exchange-20261213/fresh/refitted-selection.json"
Z = ROOT / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
CHANNELS = ROOT / "vl822-tool-limit-20261212/channels.json"


def read(p):
    return json.loads(p.read_bytes())


@unittest.skipUnless(
    all(
        p.is_file()
        for p in (LIVE / "saved.source", LIVE / "small/report.json", SEED, Z, CHANNELS)
    ),
    "Saved editor fixture unavailable",
)
class SavedBoard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.board = _load(LIVE / "saved", 12.5)
        cls.source = (LIVE / "saved.source").read_text(encoding="utf8")
        cls.limits = read(SEED)["guard_limits_mil"]

    def test_locked_return_and_missing_contours(self):
        with self.assertRaisesRegex(ValueError, "unlocked"):
            fit.optimize(self.board, self.source, locked=("GND",))
        with self.assertRaises(ValueError):
            fit.optimize(self.board, self.source.replace('"POURED"', '"IGNORED"'))
        with self.assertRaisesRegex(ValueError, "reach"):
            fit.optimize(self.board, self.source, reach=float("nan"))

    def test_locked_pair_cannot_be_resized(self):
        before = self.board
        smaller, meta = fit.resize_pairs(before, "GND", 9.1, ["SSRX0+"])
        self.assertTrue(meta["after"])
        self.assertEqual(
            [v for v in before.vias if v.net.startswith("SSRX0")],
            [v for v in smaller.vias if v.net.startswith("SSRX0")],
        )

    def test_fixed_diameter_never_publishes_partial_solution(self):
        same, result = fit.optimize(self.board, self.source, limits=self.limits)
        self.assertIs(same, self.board)
        self.assertFalse(result["accepted"])
        self.assertTrue(result["unresolved"])

    def test_full_plane_candidate_replays_with_unchanged_lengths(self):
        board = self.board
        before = tracks(board)
        candidate, patch, evidence = analyze(
            board,
            self.source,
            read(Z),
            read(CHANNELS),
            limits=self.limits,
            net="GND",
            allow_minimum=True,
            reach=24,
            locked=[],
        )
        self.assertEqual(before, tracks(board))
        self.assertEqual(tracks(candidate), read(LIVE / "small/tracks.json"))
        self.assertEqual(json.loads(json.dumps(patch)), read(LIVE / "small/patch.json"))
        self.assertEqual(len(evidence["ground"]["moves"]), 12)
        self.assertEqual(len(evidence["paired"]["before"]), 13)
        self.assertFalse(evidence["paired"]["after"])
        self.assertEqual(sum(v.drill == 7 for v in candidate.vias), 13)
        self.assertTrue(all(t["accepted"] for t in evidence["paths"]["channels"]))
        for cell in (2.5, 1.25, 1.0):
            self.assertFalse(
                run_si(candidate, {"si_plane_clear_mil": 9.1, "si_cell_mil": cell})[
                    "issues"
                ]
            )
        self.assertEqual(
            [s for s in board.segs if s.net != "GND"],
            [s for s in candidate.segs if s.net != "GND"],
        )
