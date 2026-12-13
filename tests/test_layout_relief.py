"""Reproducible placement and polarity regression without a board-specific fixture."""

import unittest

from test_fanout_escape import pin
from test_route_pairs import Z
from test_signal_maze import areas

from free_router.bundle_job import tracks
from free_router.copper import CopperGraph, connectivity_report
from free_router.dsn import read_dsn
from free_router.layout_relief import translate_dsn
from free_router.model import Board, Comp, Rules
from free_router.route_pairs import route_pairs


def series_fixture():
    b = Board(
        (-180, -620, 420, 230),
        list(Z),
        {},
        routed=True,
        rules=Rules(width=5, clearance=6),
        planes={"GND": ["Inner1", "Inner2"]},
    )
    d = dict(name="FEED", p="LEFT", n="RIGHT", width_mil=5, gap_mil=6, speed="hs", max_skew_mm=0.127)
    b.diff_pairs = [d, dict(d, name="END", p="OUT-", n="OUT+")]
    for ref, points in {
        "U3": [("LEFT", 219, -490), ("RIGHT", 208, -501)],
        "C7": [("LEFT", -27, 0), ("OUT+", -27, 43)],
        "C8": [("RIGHT", 27, 0), ("OUT-", 27, 43)],
        "J1": [("OUT+", -11, 146), ("OUT-", 11, 146)],
    }.items():
        radius = 12 if ref.startswith("C") else 4
        x = sum(p[1] for p in points) / 2
        y = sum(p[2] for p in points) / 2
        pads = [pin(ref, k, n, "Top", u, v, radius) for k, (n, u, v) in enumerate(points, 1)]
        b.comps[ref] = Comp(ref, "", x, y, 0, (x - 13, y - 34, x + 13, y + 34), pads)
    b.source["keepouts"] = areas("(keepout cut (rect TopLayer -172 -176 375 -24))")
    return b, [dict(name="TX", positive_nets=["LEFT", "OUT+"], max_skew_mm=0.127)]


class TestLayout(unittest.TestCase):
    def test_indirect_channel_blocker_must_have_routed_copper_and_a_failed_exit(self):
        from collections import Counter

        from free_router.layout_relief import alternatives

        board, series = series_fixture()
        for name in ("LINK", "VICTIM"):
            board.diff_pairs.append(dict(board.diff_pairs[0], name=name, p=name + "+", n=name + "-"))
        route = dict(
            name="LINK",
            channel_stats={"exit_sites": 12},
            channel_obstacles=[("GND", 5000), ("LEFT", 50), ("RIGHT", 20), ("OUT+", 400)],
        )
        failed = dict(name="VICTIM", routing_obstacles={"LINK-": 10})
        trial = dict(signal_failures=[], released=[], searches=[{"name": "FEED"}, route, failed])

        def proposals(frozen=()):
            return alternatives(board, series, [trial], (), frozen, 24, Counter())

        _, changes, released, meta = next(proposals())
        self.assertEqual({c["ref"] for c in changes}, {"C7", "C8"})
        self.assertEqual(set(released), {"FEED", "END"})
        self.assertEqual(
            meta["conflict_chain"], dict(blocker="FEED", via_pair="LINK", upstream_hits=70, downstream_hits=10)
        )
        self.assertFalse(list(proposals(["C8"])))
        route["channel_stats"]["exit_sites"] = 0
        self.assertFalse(list(proposals()))
        route.update(proposals=1, crossover_stats={"exchanges": 3}, crossover_obstacles={"GND": 500})
        self.assertFalse(list(proposals()))
        route["crossover_obstacles"]["LEFT"] = 2
        self.assertEqual(next(proposals())[-1]["conflict_chain"]["upstream_hits"], 50)
        saved = route.pop("channel_obstacles")
        self.assertFalse(list(proposals()))
        failed["routing_obstacles"]["LEFT"] = 8
        self.assertEqual(next(proposals())[-1]["conflict_chain"]["upstream_hits"], 2)
        del failed["routing_obstacles"]["LEFT"]
        route["channel_obstacles"] = saved
        route["channel_stats"]["exit_sites"] = 12
        failed["routing_obstacles"] = {"GND": 10}
        self.assertFalse(list(proposals()))

    def test_corner_near_return_via_uses_editor_margin_in_both_orders(self):
        from test_route_pairs import corridor

        from free_router.coupled_maze import PairMaze
        from free_router.model import Seg, Via
        from free_router.spacing import SpacingIndex, trace
        from free_router.via_relief import hole

        board = corridor(120)
        board.source["editor_gaps"] = {("Via", "Track"): 6.0, ("Track", "Via"): 6.0}
        board.vias = [Via("GND", 0, 0, 18, 8)]
        segment = Seg("LANE+", "Top", 4.11206, -17.356, 84, -17.356, 5.45)
        self.assertIsNone(SpacingIndex(board).blocker(trace(segment)))
        maze = PairMaze(board, board.diff_pairs[0], compact_vias=True)
        self.assertEqual(maze.index.blocker(trace(segment)).kind, "Via")
        board.source["pair_reference_gap"] = 9.35
        self.assertEqual(PairMaze(board, board.diff_pairs[0]).index.blocker(trace(segment)).kind, "Via")
        board.segs = [segment]
        self.assertEqual(SpacingIndex(board, via_track_margin=0.25).blocker(hole(board.vias[0])).kind, "Track")
        farther = Seg("LANE+", "Top", 16.11206, -17.356, 84, -17.356, 5.45)
        self.assertIsNone(maze.index.blocker(trace(farther)))
        self.assertEqual(board.source["editor_gaps"][("Via", "Track")], 6.0)

    def test_via_lead_length_is_independent_of_drill_spacing(self):
        import math

        from test_route_pairs import corridor

        from free_router.coupled_maze import PairMaze, State

        board = corridor(120)
        pair = board.diff_pairs[0]
        for direction in (0, 1):
            state = State(10, 0, direction, 1, "Top")
            results = []
            for compact in (False, True):
                maze = PairMaze(board, pair, step=12, via_size=(18, 8), compact_vias=compact)
                end, route = maze._cross(state, "Bottom")
                self.assertIsNotNone(maze._check(route, internal=True))
                self.assertEqual(end.side, state.side)
                self.assertEqual(end.layer, "Bottom")
                a, b = route.vias
                self.assertEqual([(v.d, v.drill) for v in route.vias], [(18, 8), (18, 8)])
                results.append((end.x, math.hypot(a.x - b.x, a.y - b.y)))
            self.assertLess(results[1][0], results[0][0])
            self.assertAlmostEqual(results[0][1], results[1][1], delta=1e-4)

    def test_distribute_delay_when_no_single_straight_is_long_enough(self):
        from test_route_pairs import corridor

        from free_router.joint import balance
        from free_router.model import Seg
        from free_router.refine import quality, splice

        board = corridor(160)
        pair = board.diff_pairs[0]
        for n, points in (
            ("LANE+", [(-172, 10), (-112, 70), (112, 70), (172, 10)]),
            ("LANE-", [(-172, -10), (-55, -10), (55, -10), (172, -10)]),
        ):
            board.segs.extend(Seg(n, "Top", *a, *b, 5) for a, b in zip(points, points[1:]))
        saved = tracks(board)
        result, tune = next(balance(board, pair, Z))
        self.assertEqual(sum(tune["split"]), tune["excursions"])
        self.assertEqual(len(tune["split"]), 3)
        self.assertEqual(tracks(board), saved)
        candidate, _ = splice(board, result, pair)
        self.assertLess(quality(candidate, pair, Z)["path"]["skew_mm"], 1e-5)

    def test_reverse_launch_keeps_the_ic_grid_and_respects_polarity(self):
        from test_route_pairs import corridor

        from free_router.coupled_maze import PairMaze, far_side_entry
        from free_router.model import ALL_LAYERS

        board = corridor(140)
        board.comps["J1"].x -= 15
        board.outline = (-210, -140, 340, 140)
        pair = board.diff_pairs[0]
        dst = board.comps["J2"]
        self.assertFalse(far_side_entry(board, pair))
        dst.pads = [pin(dst.ref, i, p.net, ALL_LAYERS, 172, p.y * 2, 5) for i, p in enumerate(dst.pads, 1)]
        self.assertFalse(far_side_entry(board, pair))
        dst.pads = [pin(dst.ref, i, p.net, ALL_LAYERS, 172, -p.y, 5) for i, p in enumerate(dst.pads, 1)]
        self.assertTrue(far_side_entry(board, pair))
        maze = PairMaze(board, pair, step=10, via_limit=0, budget=35000)
        original = maze.start, maze.end, maze.origin
        path, hits = next(maze.search(reverse=True, weight=1.35))
        self.assertFalse(hits)
        self.assertEqual((maze.start, maze.end, maze.origin), original)
        self.assertEqual(maze.origin, (-172, 0))
        for pad in dst.pads:
            leg = [s for s in path.segs if s.net == pad.net]
            self.assertEqual((leg[0].x1, leg[0].y1), (pad.x, pad.y))
            self.assertEqual(leg[-1].x2, -172)
        board.segs = path.segs
        self.assertFalse(any(connectivity_report(board, CopperGraph(board)).values()))

    def test_staggered_turn_releases_a_blocked_series_termination(self):
        board, series = series_fixture()
        options = dict(via_size=(18, 8), budget=4600, backtracks=0, relief_limit=0)
        base = tracks(board)
        failed, log = route_pairs(board, Z, series, placement_limit=0, **options)
        self.assertIsNone(failed)
        self.assertFalse(log["placements"])
        q, r = route_pairs(board, Z, series, **options)
        self.assertTrue(
            r["accepted"],
            [
                (
                    a.get("placement"),
                    [(j["name"], j["checks"], j["proposals"], j["rejected"]) for j in a["searches"]],
                )
                for a in r["attempts"]
            ],
        )
        self.assertEqual({m["ref"] for m in r["placements"]}, {"C7", "C8"})
        self.assertEqual(q.comps["C7"].y, q.comps["C8"].y)
        self.assertGreater(q.comps["C7"].y, board.comps["C7"].y)
        self.assertEqual(tracks(board), base)
        self.assertEqual(board.comps["C7"].y, 21.5)
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))
        self.assertTrue(r["channels"][0]["accepted"])
        self.assertEqual(r["pairs"][0]["strategy"], "elbow")
        self.assertEqual(r["metrics"]["si_return_missing"], 0)
        self.assertTrue(all(p["after"]["path"]["symmetric"] for p in r["pairs"]))

    def test_recover_other_half_of_channel_when_only_feed_is_missing(self):
        from free_router.model import Seg

        board, _ = series_fixture()
        for p in (board.pad("C7.2"), board.pad("C8.2")):
            target = next(q for q in board.nets()[p.net] if q.comp == "J1")
            bend = target.x, p.y + abs(target.x - p.x)
            board.segs.extend(
                [Seg(p.net, "Top", p.x, p.y, *bend, 5), Seg(p.net, "Top", *bend, target.x, target.y, 5)]
            )
        saved = tracks(board)
        q, r = route_pairs(board, Z, via_size=(18, 8), budget=4600, backtracks=0, relief_limit=0)
        self.assertTrue(r["accepted"], r.get("reason"))
        self.assertEqual(tracks(board), saved)
        self.assertEqual(r["inferred_channels"][0]["positive_nets"], ["OUT+", "LEFT"])
        self.assertEqual(list(r["displaced_pairs"]), ["END"])
        self.assertEqual(len(r["before"]["unrouted"]), 2)
        self.assertEqual(len(r["placements"]), 2)
        self.assertTrue(r["channels"][0]["accepted"])
        prior = r["displaced_pairs"]["END"]["path"]
        now = next(p["after"]["path"] for p in r["pairs"] if p["name"] == "END")
        self.assertTrue(all(now[k]["mm"] <= prior[k]["mm"] for k in ("p", "n")))
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))

    def test_lock_and_impossible_shift_leave_entire_group_unchanged(self):
        board, series = series_fixture()
        for opts in (dict(locked_refs=["C7"]), dict(move_radius=2), dict(move_radius=0)):
            q, r = route_pairs(board, Z, series, via_size=(18, 8), budget=1200, backtracks=0, **opts)
            self.assertIsNone(q)
            self.assertFalse(r["placements"])
            self.assertFalse(r["pairs"])
            self.assertFalse(board.segs or board.vias)
            self.assertEqual(board.pad("C7.1").y, 0)
        board.comps["C8"].fixed = True
        q, r = route_pairs(board, Z, series, via_size=(18, 8), budget=1200)
        self.assertIsNone(q)
        self.assertFalse(any("placement" in a for a in r["attempts"]))
        for opts in (dict(move_radius=float("nan")), dict(placement_limit=-1)):
            with self.assertRaisesRegex(ValueError, "placement"):
                route_pairs(board, Z, **opts)

    def test_translation_rejects_body_and_pad_collisions(self):
        from free_router.layout_relief import indices, translated

        board, _ = series_fixture()
        refs = ("C7", "C8")
        space = indices(board, refs, ())
        with self.assertRaisesRegex(ValueError, "Package"):
            translated(board, refs, (0, 100), space)
        # Another layer may contain copper without a same-side body.
        board.comps["J1"].side = "Bottom"
        space = indices(board, refs, ())
        with self.assertRaisesRegex(ValueError, "Pad"):
            translated(board, refs, (0, 100), space)

    def test_no_inference_for_incomplete_or_branched_channel(self):
        from free_router.layout_relief import infer_channels

        board, _ = series_fixture()
        board.diff_pairs[1]["max_skew_mm"] = 0.09
        self.assertEqual(infer_channels(board)[0]["max_skew_mm"], 0.09)
        c = board.comps.pop("C8")
        self.assertFalse(infer_channels(board))
        board.comps["C8"] = c
        board.comps["J1"].pads.append(pin("J1", 3, "LEFT", "Top", 50, 150, 5))
        self.assertFalse(infer_channels(board))

    def test_dsn_rewrite_uses_placement_scope_and_unit_scale(self):
        raw = '(pcb (resolution mm 1000) (placement (component CAP (place "C 1" 4.0 2.54 back 90))) (library (image CAP (pin S 1 4.0 2.54))))'
        shifted = translate_dsn(raw, {"C 1": (10, -20)})
        self.assertEqual(shifted, raw.replace("4.0 2.54 back", "4.254 2.032 back"))
        self.assertAlmostEqual(read_dsn(shifted)["pins"][0]["y"], 80 - 4 / 0.0254)
        with self.assertRaisesRegex(ValueError, "Missing DSN"):
            translate_dsn(raw, {"OTHER": (1, 2)})
        locked = raw.replace("back 90", "back 90 (lock_type position)")
        self.assertEqual(read_dsn(locked)["locked_placements"], ["C 1"])
        with self.assertRaisesRegex(ValueError, "locked"):
            translate_dsn(locked, {"C 1": (1, 2)})
