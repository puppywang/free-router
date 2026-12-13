"""Regression tests using unseeded EasyEDA exports, without Java or private input projects."""

import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_route_pairs import corridor

from free_router import crystal_route, flat_layout, link_paths, pour_trim
from free_router import link_job as job
from free_router import mirrored_link as ml
from free_router.model import Seg, Via


def fixture(case):
    files = job.raw_inputs(Path(__file__).resolve().parents[1] / "bench" / "fixtures" / case)
    return job.initial(files), job.read(files["board"])


class LinkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src, cls.raw = fixture("rc4")
        cls.board, cls.link, cls.plan = next(ml.candidates(cls.src, job.levels(cls.src), limit=2, budget=48000))

    def test_port_escape_directions(self):
        board = corridor()

        def solve(dirs):
            search = ml.PairMaze(board, board.diff_pairs[0], via_limit=0, budget=2100, escape_directions=dirs)
            return next(search.search(), None)

        self.assertTrue(solve({}))
        self.assertTrue(solve({"J1.1": (1, 0), "J2.1": (-1, 0)}))
        self.assertIsNone(solve({"J1.1": (0, 1)}))

    def test_zero_seed_both_orientations(self):
        self.assertFalse(self.src.segs or self.src.vias or self.board.vias)
        self.assertEqual({s.net for s in self.board.segs}, self.link.names)
        self.assertEqual({(s.layer, s.w) for s in self.board.segs}, {("Top", 5.0)})
        self.assertGreater(self.plan["states"], 0)
        self.assertLessEqual(self.plan["states"], 48000)
        paths = self.plan["result"]["centrelines"]
        self.assertEqual(
            {(r["p"]["terminal"], r["n"]["terminal"]) for r in paths}, {("J3.A6", "J3.A7"), ("J3.B6", "J3.B7")}
        )
        self.assertLess(max(r["skew_mm"] for r in paths), 0.061)
        self.assertGreater(abs(paths[0]["p"]["total_mm"] - paths[1]["p"]["total_mm"]), 2.0)

    def test_crystal_and_decoupling_on_link_layout(self):
        combined, plan = next(crystal_route.options(self.board, 18))
        self.assertEqual(set(plan["plans"]), {"C5", "C19", "C20", "Y1"})
        move = plan["passive"]
        self.assertEqual(move["target"], "U1.17")
        self.assertLess(move["after_mm"], move["before_mm"])
        self.assertEqual(link_paths.measure(combined, self.link), self.plan["result"]["centrelines"])
        self.assertEqual(set(plan["lengths"]), {"HSE_IN", "HSE_OUT"})
        self.assertTrue(all(r["host_mm"] <= 6.35 and r["load_mm"] <= 3 for r in plan["lengths"].values()))
        self.assertFalse(combined.vias)
        self.assertEqual([s for s in combined.segs if s.net in self.link.names], self.board.segs)
        all_plans = {**self.plan["plans"], **plan["plans"]}
        flat_layout.snapshot(self.src, self.raw, all_plans)
        with self.assertRaises(ValueError):
            crystal_route.verify(replace(combined, segs=combined.segs[:-1]), crystal_route.group(self.src))

    def test_clock_never_displaces_a_locked_cap(self):
        self.assertIsNone(next(crystal_route.options(self.src, 18, ["C5"]), None))
        with self.assertRaisesRegex(ValueError, "Fixed"):
            next(crystal_route.options(self.src, 18, ["Y1"]))

    def test_shunt_displacement_limited(self):
        b, editor = fixture("h723")
        combined, plan = next(crystal_route.options(b, 44))
        shift = plan["passive"]
        self.assertEqual((shift["ref"], shift["kind"]), ("R20", "shunt"))
        self.assertLessEqual(shift["after_mm"], 120 * 0.0254)
        self.assertEqual(set(plan["plans"]), {"C19", "C20", "R20", "Y1"})
        flat_layout.snapshot(b, editor, plan["plans"])
        self.assertIsNone(next(crystal_route.options(b, 44, ["R20"]), None))

    def test_cannot_move_an_unrelated_part_under_clock_policy(self):
        b = deepcopy(self.src)
        b.comps["C20"].pads[0].net = "OTHER"
        with self.assertRaisesRegex(ValueError, "grounded load"):
            crystal_route.group(b)
        y, caps, hosts = crystal_route.group(self.src)
        with self.assertRaises(ValueError):
            crystal_route.relocation(self.src, self.src, {"R12": (0, 0, 0)}, (y, caps, hosts))

    def test_second_export_and_move_limit(self):
        board, _ = fixture("h723")
        with self.assertRaisesRegex(ValueError, "No legal"):
            next(ml.candidates(board, job.levels(board), max_move_mm=2))
        route, link, plan = next(ml.candidates(board, job.levels(board), budget=48000, limit=2, max_move_mm=44))
        self.assertTrue(ml.within_limit(board, plan["plans"], 44))
        self.assertFalse(ml.within_limit(board, plan["plans"], 43))
        paths = link_paths.measure(route, link)
        self.assertLess(max(r["skew_mm"] for r in paths), 0.079)
        self.assertEqual(plan["plans"][link.series[0]][2], 0)
        self.assertEqual(board.comps[link.series[0]].rot, 180)

    def test_board_lock_and_group(self):
        for key in ("R12", "U9", "no-such-ref"):
            with self.assertRaisesRegex(ValueError, "locked"):
                next(ml.candidates(self.src, job.levels(self.src), locked=[key]))
        for flag in ("groupId", "locked"):
            editor = deepcopy(self.raw)
            next(t for t in editor["comps"] if t["des"] == "U9")[flag] = True
            with self.assertRaisesRegex(ValueError, "locked or grouped"):
                flat_layout.snapshot(self.src, editor, self.plan["plans"])

    def test_rotation_and_unrelated_pads(self):
        before = deepcopy(self.raw)
        raw, dsn = flat_layout.snapshot(self.src, self.raw, self.plan["plans"])
        self.assertEqual(self.raw, before)
        self.assertIn("(rotate 270)", dsn)
        self.assertEqual(
            {x["des"] for x, y in zip(before["comps"], raw["comps"]) if x != y}, {"R12", "R13", "U9"}
        )
        with self.assertRaisesRegex(ValueError, "without wiring"):
            flat_layout._atoms(
                dsn.replace("(wiring", "(wiring (wire (path Top 5 0 0 10 10))", 1)
                if "(wiring" in dsn
                else dsn.rstrip()[:-1] + "(wiring (wire)))"
            )

    def test_invalid_moves_and_rules(self):
        with self.assertRaisesRegex(ValueError, "attached copper"):
            flat_layout.validate(self.board, self.plan["plans"])
        with self.assertRaisesRegex(ValueError, "quarter turn"):
            flat_layout.validate(self.src, {"R12": (0, 0, 45)})
        with self.assertRaisesRegex(ValueError, "edge clearance"):
            flat_layout.validate(self.src, {"R12": (3000, 3000, 0)})
        with self.assertRaisesRegex(ValueError, "Prepared rules"):
            job.check_rules(self.src, replace(self.src, rules=replace(self.src.rules, width=10)))
        with self.assertRaisesRegex(ValueError, "nonnegative"):
            ml.within_limit(self.src, {}, float("nan"))

    def test_polarity_swap(self):
        b = deepcopy(self.src)
        for ref in self.link.series:
            for p in b.comps[ref].pads:
                p.net = {"USB_DP": "USB_DM", "USB_DM": "USB_DP"}.get(p.net, p.net)
        with self.assertRaisesRegex(ValueError, "unambiguous"):
            ml.discover(b)

    def test_bad_value_or_seed(self):
        b = deepcopy(self.src)
        b.comps["R13"].value = "33R"
        with self.assertRaisesRegex(ValueError, "unambiguous"):
            ml.discover(b)
        with self.assertRaisesRegex(ValueError, "blank"):
            next(ml.candidates(self.board, job.levels(self.board)))

    def test_matching_ties(self):
        shortened, detail = ml.fit_ties(self.board, self.board, self.link, job.levels(self.board))
        self.assertGreater(detail["shortened_mil"], 0)
        old = self.plan["result"]["centrelines"]
        new = link_paths.measure(shortened, self.link)
        for side in ("p", "n"):
            self.assertAlmostEqual(old[0][side]["total_mm"], new[0][side]["total_mm"])
            self.assertAlmostEqual(
                old[1][side]["total_mm"] - new[1][side]["total_mm"], 2 * 0.0254 * detail["shortened_mil"]
            )

    def test_retry_uses_only_the_open_connector_or_clamp(self):
        def try_again(pin, plan=self.plan):
            return job.port_retry(self.board, self.link, plan, [dict(pads_isolated=[pin])])

        self.assertIsNone(try_again("U1.103"))
        candidate, link, plan = try_again("U9.4")
        self.assertIsNone(try_again("U9.4", plan))
        self.assertGreater(plan["seed_shortening_mil"], 0)
        self.assertEqual(plan["isolated"], ["U9.4"])
        reread, detail = ml.fit_ties(
            candidate, candidate, link, job.levels(candidate), previous=plan["seed_shortening_mil"]
        )
        self.assertEqual(reread.segs, candidate.segs)

    def test_reject_ambiguous_tree_and_extra_copper(self):
        b = self.board
        for broken in (
            replace(b, segs=b.segs + [b.segs[0]]),
            replace(b, segs=b.segs[1:]),
            replace(b, vias=[Via("USB_DP", 1, 0)]),
            replace(b, segs=b.segs + [Seg("USB_DP_CON", "Top", 0, 0, 10, 0, 5)]),
        ):
            with self.assertRaises(ValueError):
                link_paths.measure(broken, self.link)

    def test_independent_centreline_gate(self):
        link = replace(self.link, inner=dict(self.link.inner, max_skew_mm=0.03))
        with self.assertRaisesRegex(ValueError, "centreline"):
            link_paths.measure(self.board, link)

    def test_mechanical_clearance(self):
        x, y = self.src.source["dsn_to_board_offset"]
        segment = self.board.segs[0]
        hole = dict(xy=[segment.x1 - x, segment.y1 - y], pin="npth", radius_mil=10.0, guard_mil=16.5)
        with self.assertRaisesRegex(ValueError, "hole to routing"):
            job.mechanical_spacing(self.board, [hole])

    def test_no_substituted_guard_violations(self):
        clean = dict(unconnectedItems=[], violations=[])

        def expanded(x):
            return dict(
                clean,
                violations=[
                    dict(
                        type="holeClearance",
                        severity="error",
                        description="npth",
                        items=[
                            dict(description="Pin", pos=dict(x=2.54, y=0)),
                            dict(description="Pin [GND]", pos=dict(x=x, y=0)),
                        ],
                    )
                ],
            )

        grown = [dict(xy=[100.0, 0])]
        job.check_final(clean, expanded(3), expanded(3), grown, 1)
        with self.assertRaisesRegex(ValueError, "Changed guard"):
            job.check_final(clean, expanded(4), expanded(3), grown, 1)
        with self.assertRaisesRegex(ValueError, "guard violation"):
            job.check_final(clean, expanded(3), expanded(3), [dict(xy=[0, 1])], 1)
        with self.assertRaisesRegex(ValueError, "physical DRC"):
            job.check_final(expanded(3), expanded(3), expanded(3), grown, 1)

    def test_main_fill_must_be_preserved(self):
        rec = dict(net="GND", layer="Bottom", main_mm2=120.0)
        with patch.object(pour_trim, "islands", return_value=[(115.0, "")]):
            with self.assertRaisesRegex(ValueError, "main region"):
                pour_trim.confirm(self.board, None, None, [rec])
        with patch.object(pour_trim, "islands", return_value=[(120.0, ""), (1.0, "coords")]):
            with self.assertRaisesRegex(ValueError, "residual"):
                pour_trim.confirm(self.board, None, None, [rec])


if __name__ == "__main__":
    unittest.main()
