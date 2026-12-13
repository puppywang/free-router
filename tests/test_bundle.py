"""Crossing seed routes with legal escapes and a jointly solvable channel."""
from dataclasses import replace
import unittest

from free_router.bundle import Search, reroute
from free_router.bundle_job import layout_variant, portfolios, tracks
from free_router.copper import CopperGraph, connectivity_report
from free_router.model import Board, Comp, Pad, PadShape, Rules, Seg, Via
from free_router.spacing import Shape, SpacingIndex, segment_distance, separation, trace

PAIRS = [("D+", "D-"), ("Q+", "Q-")]


def fixture(rotate=False):
    def point(x, y):
        return (-y, x) if rotate else (x, y)

    comps = {ref: Comp(ref, "", x, 80, 0, (x - 4, 50, x + 4, 110))
             for x, ref in ((20, "A"), (420, "B"))}
    routes = []
    for i, net in enumerate(n for pair in PAIRS for n in pair):
        y = 100 - 12 * i
        # The two pairs occupy exactly the same middle section in the seeds.
        h = 160 - 12 * (i % 2)
        path = [point(x, z) for x, z in [(20, y), (80, y), (80 + h - y, h),
                                          (360 - h + y, h), (360, y), (420, y)]]
        for ref, p in zip(("A", "B"), (path[0], path[-1])):
            geometry = (PadShape("circle", "Top", (p,), 2.5),)
            comps[ref].pads.append(Pad(ref, str(i), net, *p, 5, 5, geometry=geometry))
        routes.extend(Seg(net, "Top", *b, *a, 5) for a, b in zip(path, path[1:]))
    return Board((-500, -500, 500, 500), ["Top", "Bottom"], comps,
                 segs=routes[::-1], rules=Rules(width=5, clearance=6.8), routed=True,
                 diff_pairs=[dict(p=p, n=n, width_mil=5, max_skew_mm=0.1) for p, n in PAIRS])


def solve(board, config=Search(), seed=None):
    return reroute(board, {pair: seed or board for pair in PAIRS}, "A", config)


class TestBundle(unittest.TestCase):
    def test_portfolio_reuses_only_complete_pairs_from_incomplete_sessions(self):
        b = fixture()
        first, second = [replace(b, segs=[s for s in b.segs if s.net in pair]) for pair in PAIRS]
        options, rejected = portfolios(b, PAIRS, "A", {"two": second, "one": first, "copy": first})
        self.assertEqual(options, [("one", "two")])
        self.assertEqual(len(rejected), 3)
        result, info = reroute(b, dict(zip(PAIRS, [first, second])), "A")
        self.assertIsNotNone(result)
        self.assertEqual(len(info["pairs"]), 2)

    def test_plated_pin_transition_and_tight_length_budget(self):
        b = fixture()
        b.comps["B"].pads[0].layers = frozenset({"*"})
        with self.assertRaisesRegex(ValueError, "plated-pin"):
            solve(b)
        b = fixture()
        b.diff_pairs[0]["max_skew_mm"] = 0.0
        # New pitch differs from the seeded pitch and changes the fanout lengths.
        self.assertIsNone(solve(b, Search(margin=0.8))[0])

    def test_joint_repair_is_deterministic_and_rigid_rotation_invariant(self):
        for rotate in (False, True):
            board = fixture(rotate)
            seed = replace(board, segs=board.segs[:])
            keep = Seg("OTHER", "Bottom", 220, -300, 220, 300, 8)
            board.segs = [keep]
            board.vias = [Via("D+", 110, 90), Via("VCC", 400, 300)]
            before = tracks(board)
            result, info = solve(board, seed=seed)
            self.assertEqual(info["status"], "candidate")
            self.assertEqual(tracks(board), before)
            self.assertIs(result.segs[0], keep)
            self.assertEqual(result.vias, board.vias[1:])
            self.assertEqual(tracks(result), tracks(solve(board, seed=seed)[0]))
            self.assertFalse(any(connectivity_report(result, CopperGraph(result)).values()))
            self.assertTrue(all(c["skew_mm"] <= 0.1 for c in info["pairs"]))
            check = SpacingIndex(result)
            for segment in result.segs:
                self.assertIsNone(check.blocker(trace(segment)))

    def test_no_route_through_wall_or_through_via(self):
        b = fixture()
        b.segs.append(Seg("FENCE", "Top", 220, -500, 220, 500, 10))
        out, info = solve(b)
        self.assertIsNone(out)
        self.assertIn("FENCE", info["blocked"])
        b.segs.pop()
        b.vias = [Via("FENCE", 220, 145, d=230)]
        self.assertIsNone(solve(b)[0])

    def test_budget_stops_without_partial_copper(self):
        b = fixture()
        result, info = solve(b, Search(budget=1))
        self.assertIsNone(result)
        self.assertEqual(info["status"], "budget")
        self.assertEqual(info["states"], 1)

    def test_refuses_inexact_pads_vias_and_branched_seeds(self):
        b = fixture()
        b.comps["A"].pads[-1].geometry = ()
        with self.assertRaises(ValueError):
            solve(b)
        b = fixture()
        b.vias.append(Via("Q-", 80, 64))
        with self.assertRaisesRegex(ValueError, "single-layer"):
            solve(b)
        b.vias.clear()
        b.segs.append(Seg("D+", "Top", 80, 100, 80, 120, 5))
        with self.assertRaisesRegex(ValueError, "Branched"):
            solve(b)

    def test_rejects_wrong_width_layer_and_missing_budget(self):
        b = fixture()
        b.diff_pairs[0]["width_mil"] = 6
        with self.assertRaisesRegex(ValueError, "width"):
            solve(b)
        b = fixture()
        b.source = {"spec": {"net_rules": {"Q+": {"layers": ["BottomLayer"]}}}}
        with self.assertRaisesRegex(ValueError, "scope"):
            solve(b)
        b = fixture()
        del b.diff_pairs[1]["max_skew_mm"]
        with self.assertRaisesRegex(ValueError, "budget"):
            solve(b)

    def test_variant_requires_unlocked_non_endpoint_component_and_exact_via(self):
        board = fixture()
        with self.assertRaisesRegex(ValueError, "endpoint"):
            layout_variant(board, {"components": {"A": [0, 10]}}, {"D+"})
        with self.assertRaisesRegex(ValueError, "via"):
            layout_variant(board, {"vias": {"v": ["GND", 120, 30, 135, 40]}}, set())
        board.vias = [Via("GND", 120, 30, 16, 8)]
        ok = layout_variant(board, {"vias": {"v": ["GND", 120, 30, 135, 40]}}, set())
        self.assertEqual(ok.vias[0], Via("GND", 135, 40, 16, 8))
        self.assertEqual(board.vias[0].x, 120)
        self.assertIsNone(layout_variant(board, {"vias": {"v": ["GND", 120, 30, 20, 100]}}, set()))

    def test_intersecting_capsules_and_enclosed_segment(self):
        self.assertEqual(segment_distance((-2, -2), (2, 2), (-2, 2), (2, -2)), 0)
        poly = Shape("N", "Top", ((0, 0), (30, 0), (30, 30), (0, 30)), 0, "C.1")
        self.assertEqual(separation(poly, Shape("A", "Top", ((5, 5), (20, 20)), 1, "A")), 0)
        circle = Shape("A", "Top", ((-3, -4),), 2, "V")
        self.assertAlmostEqual(separation(circle, poly), 3)
