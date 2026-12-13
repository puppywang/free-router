"""Geometry and acceptance tests independent of any captured board."""

import unittest
from dataclasses import replace
from itertools import product

from test_fanout_escape import pin
from test_route_pairs import Z, connect, corridor

from free_router.coupled_maze import State, far_side_entry
from free_router.crossover import CrossoverMaze
from free_router.model import ALL_LAYERS, Seg, Via
from free_router.refine import quality
from free_router.route_pairs import route_pairs
from free_router.spacing import SpacingIndex, octagonal_track_gap, separation, trace


def opposite_row():
    board = corridor(140)
    board.comps["J1"].x -= 15
    part = board.comps["J2"]
    part.pads = [pin("J2", i + 1, p.net, ALL_LAYERS, p.x, -2 * p.y) for i, p in enumerate(part.pads)]
    return board


def detour():
    w, _ = route_pairs(opposite_row(), Z, budget=40000, via_size=(18, 8), via_limit=1)
    segs = []
    for s in w.segs:
        if s.layer == "Bottom" and s.x2 == 172:
            delta = 20 if s.y1 > 0 else -20
            points = [(s.x1, s.y1), (s.x1 + 20, s.y1 + delta), (s.x2 - 20, s.y2 + delta), (s.x2, s.y2)]
            segs.extend(Seg(s.net, s.layer, *a, *b, s.w) for a, b in zip(points, points[1:]))
        else:
            segs.append(s)
    return replace(w, segs=segs)


class TestExchange(unittest.TestCase):
    def test_release_two_control_chains_and_shift_one_ground_via(self):
        board = opposite_row()
        for i, name in enumerate(("ENABLE", "MODE")):
            x = -148 + 36 * i
            bottom, top = -28 - 12 * i, 55 + 30 * i
            connect(
                board,
                name,
                [
                    (x - 5, top + 5),
                    (x, top),
                    (x, bottom),
                    (x + 15, bottom),
                    (x + 15, top - 7),
                    (x + 20, top - 2),
                ],
            )
        original = Via("GND", -55, 4, 18, 8)
        board.vias.append(original)
        index = SpacingIndex(board)
        self.assertFalse(any(index.blocker(trace(s)) for s in board.segs))
        lines = list(board.segs)
        out, report = route_pairs(board, Z, budget=14000, via_limit=1, backtracks=0)
        self.assertTrue(report["accepted"], report)
        row = report["pairs"][0]
        self.assertEqual(row["strategy"], "crossover_retry")
        self.assertLessEqual(sum(row["checks"].values()), 14000)
        self.assertEqual(
            {(m["net"], m["reason"]) for m in row["moves"]},
            {("GND", "blocker"), ("MODE", "reroute"), ("ENABLE", "reroute")},
        )
        self.assertTrue(all(p["delta_mm"] < 0 for p in report["control_paths"]))
        self.assertNotIn(original, out.vias)
        self.assertEqual(report["metrics"]["si_return_missing"], 0)
        self.assertTrue(row["after"]["path"]["symmetric"])
        self.assertIsNone(route_pairs(board, Z, budget=14000, via_limit=1, locked=["MODE"], backtracks=0)[0])
        self.assertEqual(board.segs, lines)
        self.assertEqual(board.vias, [original])

    def test_eight_headings_both_orders_and_offsets(self):
        board = opposite_row()
        maze = CrossoverMaze(board, board.diff_pairs[0], budget=2000, via_size=(18, 8), via_limit=2)
        for angle, side, sign, layer in product(range(8), (-1, 1), (-1, 1), ("Top", "Bottom")):
            start = State(21, 0, angle, side, layer)
            other = "Bottom" if layer == "Top" else "Top"
            end, route = maze._exchange(start, other, sign)
            self.assertEqual((end.direction, end.side, end.layer), (angle, -side, other))
            self.assertEqual(maze._check(route, internal=True), frozenset())
            lengths = []
            self.assertEqual([v.net for v in route.vias], list(maze.nets))
            for i, via in enumerate(route.vias):
                lines = [s for s in route.segs if s.net == via.net]
                for u, v in zip(lines, lines[1:]):
                    self.assertEqual((u.x2, u.y2), (v.x1, v.y1))
                    if u.layer != v.layer:
                        self.assertEqual((u.x2, u.y2), (via.x, via.y))
                for point, location in [
                    (maze._tip(start, i), (lines[0].x1, lines[0].y1)),
                    (maze._tip(end, i), (lines[-1].x2, lines[-1].y2)),
                ]:
                    for a, b in zip(point, location):
                        self.assertAlmostEqual(a, b, places=4)
                lengths.append(sum(s.length for s in lines))
            self.assertAlmostEqual(*lengths, places=4)

    def test_plated_row_uses_both_barrels_and_keeps_pin_order(self):
        b = opposite_row()
        self.assertTrue(far_side_entry(b, b.diff_pairs[0]))
        out, report = route_pairs(b, Z, budget=40000, via_size=(18, 8), via_limit=1)
        self.assertTrue(report["accepted"], report)
        self.assertEqual(report["pairs"][0]["strategy"], "crossover")
        path = quality(out, b.diff_pairs[0], Z)["path"]
        self.assertTrue(path["symmetric"])
        self.assertLess(path["skew_mm"], 0.00001)
        for k, pin_id in [("p", "1"), ("n", "2")]:
            self.assertEqual(path[k]["terminals"], ["J1." + pin_id, "J2." + pin_id])
            self.assertEqual([v["kind"] for v in path[k]["transitions"]], ["via", "pin"])
            self.assertEqual(path[k]["barrel_mm"], 3)
        self.assertFalse(b.segs or b.vias)

    def test_restricted_layer_and_budget(self):
        board = opposite_row()
        maze = CrossoverMaze(board, board.diff_pairs[0], budget=30, via_size=(18, 8), via_limit=1)
        self.assertFalse(list(maze.ranked()))
        self.assertLessEqual(maze.states, 30)
        board.source["spec"] = {"net_rules": {"LANE-": {"layers": ["TopLayer"]}}}
        with self.assertRaisesRegex(ValueError, "permitted outer layers"):
            CrossoverMaze(board, board.diff_pairs[0], budget=50, via_size=(18, 8), via_limit=1)

    def test_shorten_closed_pair_only(self):
        board = detour()
        old = quality(board, board.diff_pairs[0], Z)
        preserved = list(board.segs)
        other, log = route_pairs(board, Z, shorten=True, budget=2000)
        self.assertTrue(log["accepted"], log)
        self.assertEqual(log["targets"], ["HOST"])
        self.assertEqual(board.segs, preserved)
        self.assertEqual([v for v in other.vias if v.net == "GND"], [v for v in board.vias if v.net == "GND"])
        new = quality(other, board.diff_pairs[0], Z)
        for k in ("p", "n"):
            self.assertLess(new["path"][k]["mm"], old["path"][k]["mm"])
        self.assertLessEqual(new["layer_mismatch_mm"], old["layer_mismatch_mm"])
        self.assertIsNone(route_pairs(other, Z, shorten=True, budget=2000)[0])

    def test_no_implicit_release_and_no_partial_results(self):
        with self.assertRaisesRegex(ValueError, "connected"):
            route_pairs(opposite_row(), Z, shorten=True)
        board = detour()
        for options in [dict(locked=["LANE+"]), dict(via_limit=0), dict(budget=3)]:
            self.assertIsNone(route_pairs(board, Z, shorten=True, **options)[0])
        self.assertIsNone(route_pairs(board, Z)[0])
        board.source["spec"] = {"prewires": {"vias": [{"net": "LANE-"}]}}
        self.assertIsNone(route_pairs(board, Z, shorten=True)[0])


class TestOctagonalGap(unittest.TestCase):
    def test_wide_corner_in_both_insertion_orders(self):
        wide = trace(Seg("PWR", "Bottom", 1319.9, 1196.6, 1302.7, 1217.9, 20))
        thin = trace(Seg("IO", "Bottom", 1314.361, 1178.77, 1302.261, 1178.77, 5))
        for a, b in ((wide, thin), (thin, wide)):
            self.assertGreater(separation(a, b), 6.05)
            self.assertAlmostEqual(octagonal_track_gap(a, b), 5.33)
            index = SpacingIndex(corridor(), octagonal_tracks=True)
            index.add(a)
            self.assertIs(index.blocker(b, 6.05), a)
            self.assertIsNone(index.blocker(b, 5.33))
            self.assertIsNone(index.blocker(replace(b, layer="Top"), 6.05))

    def test_parallel_off_grid_and_diagonal(self):
        for dy in (0, 50, 100):
            a = trace(Seg("A", "Top", 0, 0, 100, dy, 5))
            b = trace(Seg("B", "Top", 0, 20, 100, dy + 20, 5))
            gap = octagonal_track_gap(a, b)
            self.assertGreater(gap, 9)
            self.assertLessEqual(gap, separation(a, b) + 1e-7)
            if dy != 50:
                self.assertAlmostEqual(gap, separation(a, b))
