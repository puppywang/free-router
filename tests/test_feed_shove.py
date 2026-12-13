"""Generated plane entries, shared capacitor fan-in, and optional validation fallback."""

import unittest
from argparse import Namespace
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_route_pairs import connect, corridor

from bench import audit_feeds
from free_router import bus_job, clock_access, feed_shove
from free_router.io_easyeda import load_workdir
from free_router.link_job import read, tracks
from free_router.model import Seg, Via
from free_router.spacing import SpacingIndex, trace

BASE = Path("runs/tree-neck-20261212")


class FeedShoveTests(unittest.TestCase):
    def setUp(self):
        b = corridor()
        connect(b, "+5V", [(-85, -30), (-55, 0), (55, 0), (85, 30)])
        self.b = b

    def offers(self, board):
        return list(feed_shove._positions(board, SpacingIndex(board), 1))

    def test_preserve_endpoints_direction_width_and_total_length(self):
        b = self.b
        original = tracks(b)
        alternatives = self.offers(b)
        self.assertTrue(alternatives)
        for v, _ in alternatives:
            self.assertEqual(trace(b.segs[0]).points[0], trace(v.segs[0]).points[0])
            self.assertEqual(trace(b.segs[2]).points[1], trace(v.segs[2]).points[1])
            self.assertAlmostEqual(sum(s.length for s in b.segs), sum(s.length for s in v.segs))
            self.assertEqual([s.w for s in b.segs], [s.w for s in v.segs])
            self.assertEqual(original, tracks(b))

    def test_tee_inside_track_or_at_bend_stays_put(self):
        for x in (0, -55):
            b = replace(self.b, segs=self.b.segs + [Seg("+5V", "Top", x, 0, x, 30, 5)])
            self.assertFalse(self.offers(b))
        b = replace(self.b, vias=[Via("+5V", 5, 0)])
        self.assertFalse(self.offers(b))

    def test_only_power_obstructions_outside_protected_routes(self):
        b = self.b
        bare = replace(b, segs=[])
        obstruct = {trace(b.segs[1])}
        with patch.object(feed_shove.semantic, "power_nets", return_value={"+5V"}):
            self.assertTrue(list(feed_shove.alternatives(b, bare, obstruct)))
            self.assertFalse(list(feed_shove.alternatives(b, b, obstruct)))
            self.assertFalse(list(feed_shove.alternatives(b, bare, set())))
            b.source["spec"] = {"prewires": {"wires": [{"net": "+5V"}]}}
            self.assertFalse(list(feed_shove.alternatives(b, bare, obstruct)))

    def test_symmetric_competitors_can_prevent_single_ended_shortcut(self):
        b = corridor(100)
        connect(b, "GND", [(0, 0), (40, 0)])
        b.comps.pop("R3")
        b.vias = [Via("GND", 40, 0)]
        b.source.update(hole_gap_mil=11.8, dsn_pad_origins={"R2.1": (0.04, 0)})
        feed = dict(plane="GND", pad="R2.1", entry="via:0", lead_mil=40, radius_mil=60)
        row = dict(at=(-20, 0), limit_mil=150)
        other = dict(at=(100, 0), limit_mil=150)
        trial = clock_access._shorten(b, row, feed, snap=True)
        self.assertIsNotNone(trial)
        self.assertTrue(any((0.04, 0) in trace(s).points for s in trial.segs))
        self.assertIsNone(clock_access._shorten(b, row, feed, [(other, feed)], snap=True))
        b.source["dsn_pad_origins"]["R2.1"] = None
        self.assertIsNone(clock_access._shorten(b, row, feed, snap=True))

    def test_failed_optional_change_rechecks_original_and_propagates_second_failure(self):
        for recover in (True, False):
            calls = []
            raw = object()
            first = dict(contacts=[dict(pad="C.1")])

            def check(folder, board):
                calls.append(board)
                if board == "baseline" and recover:
                    return "accepted"
                raise ValueError("frozen DRC")

            with (
                patch.object(bus_job, "refine_access", side_effect=[("new", first), ("baseline", {})]),
                patch.object(Path, "mkdir"),
                patch.object(bus_job, "save") as save,
            ):
                args = (Path("runs/in-memory-feeds"), raw, None, {}, Namespace(), check)
                if recover:
                    self.assertEqual(bus_job.validated_route(*args), "accepted")
                else:
                    with self.assertRaisesRegex(ValueError, "frozen DRC"):
                        bus_job.validated_route(*args)
                self.assertEqual(calls, ["new", "baseline"])
                self.assertEqual(save.call_args.args[1]["rejected_contacts"], "frozen DRC")


@unittest.skipUnless((BASE / "h-pipeline" / "report.json").exists(), "Optional link trials missing")
class FeedBoardTests(unittest.TestCase):
    def load(self, key):
        base = BASE / (key + "-pipeline")
        folder = base / read(base / "report.json")["candidate"]
        board = load_workdir(folder)
        board.source["hole_gap_mil"] = 11.8
        fixed = replace(board, segs=[s for s in board.segs if s.net.startswith("CAN")], vias=[])
        return board, fixed, read(folder / "placement.json")

    def test_four_way_capacitor_and_lock(self):
        b, f, plan = self.load("rc")
        before = tracks(b)
        v, rows = clock_access.optimize(b, f, plan, [], shove=True)
        self.assertEqual(before, tracks(b))
        self.assertEqual([m["pad"] for m in rows], ["C10.1"])
        self.assertLess(rows[0]["after"][0]["lead_mil"], 32)
        self.assertEqual(len(v.vias), len(b.vias))
        self.assertFalse(clock_access.optimize(b, f, plan, ["C10", "C25"], shove=True)[1])

    def test_private_feeds_only_and_hard_case(self):
        b, f, plan = self.load("h")
        before = tracks(b)
        v, rows = clock_access.optimize(b, f, plan, [], shove=True)
        self.assertEqual(before, tracks(b))
        self.assertEqual({m["pad"] for m in rows}, {"C25.1", "C25.2", "C16.1", "C1.2"})
        self.assertEqual([m["shove"]["net"] for m in rows if "shove" in m], ["+5V_SYS"])
        self.assertEqual(len(v.vias), len(b.vias))
        self.assertTrue(any((-677.96, 517.2) in trace(s).points for s in v.segs if s.net == "GND"))
        for m in rows:
            for a, c in zip(m["before"], m["after"]):
                self.assertLess(c["radius_mil"], 139)
                self.assertLessEqual(c["radius_mil"], a["radius_mil"])
                self.assertLess(c["lead_mil"], a["lead_mil"])
        keep = lambda board: [s for s in board.segs if s.net not in set(board.planes) | {"+5V_SYS"}]
        self.assertEqual(keep(b), keep(v))
        proof = audit_feeds.verify(b, v, rows)
        self.assertEqual((proof["improved"], proof["arrivals"]), (7, 10))
        with self.assertRaisesRegex(ValueError, "Shared arrival"):
            incomplete = deepcopy(rows)
            incomplete[0]["before"].pop()
            audit_feeds.verify(b, v, incomplete)
        with self.assertRaisesRegex(ValueError, "Unaccounted copper"):
            edit = replace(v, segs=v.segs + [Seg("EXTRA", "Top", 0, 0, 10, 0, 5)])
            audit_feeds.verify(b, edit, rows)
        with self.assertRaisesRegex(ValueError, "displacement"):
            changed = deepcopy(rows)
            next(r["shove"] for r in changed if "shove" in r)["delta_mil"] = [3, 5]
            audit_feeds.verify(b, v, changed)
