"""Ground breakout, provisional returns, off-grid escape and readback regressions."""

import math
import unittest
from dataclasses import replace
from unittest.mock import patch

from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_signal_maze import add, blank

from bench.audit_pair_trial import verify
from free_router import ground_review
from free_router import ground_routes as gr
from free_router import signal_maze as sm
from free_router.io_easyeda import load_workdir
from free_router.model import Via
from free_router.pad_contact import register
from free_router.route_pairs import _access_pads, _defer_returns
from free_router.spacing import SpacingIndex
from free_router.via_contacts import audit

OUT = RUNS / "vl822-ground-20261212"
NAME = "GND"


def fixture():
    b = blank()
    add(b, NAME, [("Top", -50, 0), ("Bottom", 50, 0)])
    b.source.update(
        hole_gap_mil=11.8,
        spec=dict(
            net_rules={
                NAME: dict(
                    width=10, clearance=6, ground_fanout=dict(terminal_widths={"R0.1": 18}, thermal_counts={})
                )
            }
        ),
    )
    return b


class GroundTests(unittest.TestCase):
    def test_pin_on_import_grid_does_not_acquire_an_extra_bend(self):
        pin = dict(net="P", key="R1.1", xy=(4.00046, -7.00046), radius={"Top": 8})
        wire = dict(net="P", layer="Top", width=5, pts=[(4, -7), (24, -7)])
        log = []
        self.assertEqual(register([wire], [], [pin], log, grid_mil=0.001), [wire])
        self.assertEqual(log, [])
        outside = dict(wire, pts=[(4.001, -7), (24, -7)])
        self.assertNotEqual(register([outside], [], [pin], log, grid_mil=0.001), [outside])
        self.assertEqual(len(log), 1)

    def test_bare_board_needs_explicit_rules_and_dedicated_planes(self):
        b = fixture()
        self.assertIn(NAME, gr.infer(b, {NAME}, ()))
        for change in [
            dict(source={}),
            dict(planes={NAME: ["Inner1"]}),
            dict(planes={**b.planes, "PWR": ["Inner1"]}),
            dict(vias=[Via(NAME, 12, 20, 18, 8)]),
        ]:
            self.assertFalse(gr.infer(replace(b, **change), {NAME}, ()))
        self.assertFalse(gr.infer(b, {NAME}, {NAME}))
        rules = b.source["spec"]["net_rules"][NAME]["ground_fanout"]
        rules["thermal_counts"] = {"R0.1": 4}
        self.assertFalse(gr.infer(b, {NAME}, ()))
        rules.update(thermal_counts={}, terminal_widths={"R0.1": 9})
        self.assertFalse(gr.infer(b, {NAME}, ()))

    def test_no_vias_on_ordinary_smd_and_preserve_gauges(self):
        b = fixture()
        plan = gr.infer(b, {NAME}, ())
        opts = (b.comps, (18, 8), 12000)
        report = {}
        q, groups = gr.prepare(b, plan, *opts, report)
        self.assertEqual({s.w for s in q.segs}, {18})
        q, state = gr.reserve(q, plan, groups, *opts)
        final = gr.complete(q, plan, state, *opts)
        self.assertEqual({s.w for s in final.segs}, {10, 18})
        self.assertEqual(len(final.vias), 2)
        self.assertFalse(any(v["pads"] for v in audit(final)["contacts"]))
        self.assertFalse(b.vias or b.segs)
        with self.assertRaisesRegex(ValueError, "drill rule"):
            gr.prepare(replace(b, source={}), plan, *opts, {})

    def test_dense_ring_search_uses_an_off_grid_hole(self):
        b = blank()
        add(b, "RESET", [("Bottom", 43.7, 78.33), ("Top", 115, 0), ("Bottom", 95, 40)])
        b.vias = [Via(NAME, 15.73, 5.13, 18, 8)]
        tree = sm.SignalTree(b, "RESET", SpacingIndex(b), (18, 8), 2, sm._record("RESET"), 12000)
        candidates = list(sm._tangent_launches(tree, b.nets()["RESET"]))
        self.assertTrue(candidates)
        for (start, _), (pt, lines, via) in candidates:
            self.assertEqual(sm._ends(lines[0])[0], sm._xy(start))
            self.assertEqual(sm._ends(lines[-1])[1], pt)
            self.assertGreaterEqual(math.dist(pt, (15.73, 5.13)), 23)
            self.assertTrue(tree.via(pt, ()))
            self.assertEqual(sm._xy(via), pt)

    def test_release_only_this_proposals_stitches(self):
        b = fixture()
        one, two = Via(NAME, 0, 0, 18, 8), Via(NAME, 0, 40, 18, 8)
        b.vias = [one, two]
        log = dict(moves=[dict(net=NAME, reason="stitch", after=[0, 40]), dict(net="EN", reason="reroute")])
        result, details = _defer_returns(b, log, {NAME})
        self.assertEqual(result.vias, [one])
        self.assertEqual(details["moves"], log["moves"][1:])
        self.assertEqual(len(b.vias), 2)
        self.assertEqual(len(log["moves"]), 2)
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            _defer_returns(replace(b, vias=[one]), log, {NAME})

    def test_duplicate_shell_number_must_not_erase_second_obstacle(self):
        b = fixture()
        c = b.comps["R0"]
        c.pads.append(replace(c.pads[0], x=80))
        b.source.update(dsn="unused", dsn_to_board_offset=(0, 0))
        info = [dict(key="R0.1", net=NAME, radius={"Top": 10}, xy=(-50, 0))]
        with (
            patch("free_router.route_pairs.layout_relief.source_text", return_value=""),
            patch("free_router.route_pairs.read_dsn", return_value={}),
            patch("free_router.route_pairs.contacts", return_value=info),
        ):
            anchors, count = _access_pads(b, [], {NAME})
        self.assertEqual(count, 0)
        self.assertEqual([p.x for p in anchors["R0"].pads], [-50, 80])

    @unittest.skipUnless((OUT / "input-104").is_dir(), "Missing local plane fixture")
    def test_snapshot_reject_missing_or_narrowed_ground_launch(self):
        b = load_workdir(OUT / "input-104")
        self.assertFalse(b.segs or b.vias)
        self.assertEqual(len(read(OUT / "input-104" / "withheld.json")["nets"]), 104)
        b.source["hole_gap_mil"] = 11.8
        plan = gr.infer(b, {NAME}, ())
        a = _access_pads(b, [], {NAME})[0]
        args = (a, (18, 8), 120000)
        q, g = gr.prepare(b, plan, *args, {})
        t = gr.complete(q, plan, g, *args)
        rows = audit(t)["contacts"]
        self.assertEqual(ground_review.launches(t, NAME, rows)["thermal_counts"], {"U1.77": 9})
        with self.assertRaisesRegex(ValueError, "ground path"):
            ground_review.launches(replace(t, segs=[replace(s, w=10) for s in t.segs]), NAME, rows)
        with self.assertRaisesRegex(ValueError, "thermal via counts"):
            ground_review.launches(t, NAME, [])


class FullBoardReadback(unittest.TestCase):
    def check(self, tag, src):
        out = OUT / ("route-" + tag)
        report = read(out / "report.json")
        result = verify(
            CASE / "junctionverified-audit",
            OUT / ("input-" + src),
            out,
            out / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertEqual(result["omitted"], 104)
        self.assertEqual(result["input_groups"], 286)
        self.assertEqual(result["explicit_contacts"]["non_plane_nets"], 103)
        self.assertEqual(len(result["ordinary_paths"]), 1137)
        self.assertEqual(result["pair_count"], 20)
        self.assertEqual(result["smd_drill_overlap"], 9)
        self.assertEqual(result["ground_fanout"][NAME]["thermal_counts"], {"U1.77": 9})
        self.assertEqual(result["ground_fanout"][NAME]["surface_pads"], 79)
        self.assertEqual(result["ground_fanout"][NAME]["through_pads"], 22)
        self.assertFalse(result["issues"])
        self.assertTrue(all(grid["model_connected"] for grid in result["plane_access"][NAME]))
        for mode in result["freerouting"].values():
            self.assertFalse(mode["violations"] or mode["unconnected"])
        path = result["pairs"]["DP17"]["path"]
        self.assertLess(path["skew_mm"], 0.001)
        self.assertEqual(path["p"]["vias"], path["n"]["vias"])
        self.assertTrue(any(p.get("provisional_returns") for p in report["pairs"]))
        return report

    @unittest.skipUnless((OUT / "review-clean.json").is_file(), "Missing local complete replay")
    def test_whole_blank_board(self):
        log = self.check("clean", "104")
        self.assertTrue(any(s.get("tangent_launch") for s in log["signal_searches"]))

    @unittest.skipUnless((OUT / "review-clean-shift.json").is_file(), "Missing shifted complete replay")
    def test_shifted_blank_board(self):
        self.check("clean-shift", "shift")

    @unittest.skipUnless((OUT / "review-array.json").is_file(), "Missing shifted supply group replay")
    def test_source_array_preserves_pairs_and_signal_lengths(self):
        run = self.check("array", "104")
        log = next(s for s in run["signal_searches"] if s.get("parallel"))
        self.assertTrue(log["widen"]["accepted"])
        self.assertGreater(log["widen"]["shift_mil"], 0)
        current = read(OUT / "review-array.json")
        self.assertEqual(current["constrained_nets"]["VCC_1V"]["parallel"]["holes"], 4)
        old = read(OUT / "review-clean.json")
        self.assertEqual(current["pairs"], old["pairs"])
        self.assertEqual(current["branches"], old["branches"])
        self.assertEqual(current["channels"], old["channels"])

        def lengths(review):
            return {frozenset(s["terminals"]): s["after_mm"] for s in review["ordinary_paths"]}

        a, b = lengths(old), lengths(current)
        self.assertEqual(a.keys(), b.keys())
        for key in a:
            self.assertLessEqual(b[key], a[key] + 1e-6)


if __name__ == "__main__":
    unittest.main()
