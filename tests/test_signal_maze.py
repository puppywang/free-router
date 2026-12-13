"""Mixed ordinary and paired multilayer routing from open copper."""

import unittest
from dataclasses import replace

from test_fanout_escape import pin
from test_route_pairs import Z, corridor

from free_router.bundle_job import tracks
from free_router.copper import CopperGraph, connectivity_report
from free_router.dsn import read_dsn
from free_router.io_easyeda import _keepouts
from free_router.model import Comp, Seg, Via
from free_router.route_pairs import route_pairs
from free_router.signal_maze import _assign
from free_router.spacing import SpacingIndex, trace
from free_router.via_contacts import audit
from free_router.via_relief import hole


def add(board, net, points):
    for side, x, y in points:
        ref = "R" + str(len(board.comps))
        board.comps[ref] = Comp(
            ref, "", x, y, 0, (x - 5, y - 5, x + 5, y + 5), [pin(ref, 1, net, side, x, y, 5)], side=side
        )


def blank():
    return replace(corridor(110), comps={}, diff_pairs=[])


def areas(text, x=0, y=0):
    return _keepouts(read_dsn("(pcb (resolution mil 1000) (structure " + text + "))"), x, y)


class TestSignals(unittest.TestCase):
    def test_native_allowlist_only_extends_to_accepted_signal_targets(self):
        from free_router.native_patch import from_report

        source = '{"type":"DOCHEAD"}||{"docType":"PCB","uuid":"demo"}|'
        candidate = dict(lines=[["MODE", 1, 0, 0, 20, 0, 5]], vias=[])
        report = dict(accepted=True, signals=[dict(net="MODE")], pairs=[], shunts=[])
        args = source, dict(comps=[]), dict(lines=[], vias=[]), candidate
        self.assertEqual(from_report(*args, report)["nets"], ["MODE"])
        with self.assertRaisesRegex(ValueError, "unexpected change"):
            from_report(*args, dict(report, accepted=False))
        candidate["lines"].append(["GND", 1, 10, 10, 20, 10, 5])
        with self.assertRaisesRegex(ValueError, "unexpected change"):
            from_report(*args, report)

    def test_blocked_tree_reorders_and_rolls_back_in_one_transaction(self):
        b = replace(blank(), outline=(-110, -65, 110, 65))
        add(b, "WEST", [("Top", -101, 0), ("Top", 101, 0)])
        add(b, "NORTH", [("Top", 0, -24), ("Top", 0, 24)])
        original = tracks(b)
        refused, log = route_pairs(b, Z, via_limit=0, budget=5200, signal_retries=0)
        self.assertIsNone(refused)
        self.assertEqual(log["signals"], [])
        q, r = route_pairs(b, Z, via_limit=0, budget=5200, signal_retries=1)
        self.assertTrue(r["accepted"], r)
        self.assertEqual(r["signal_searches"][1]["rollback"], ["WEST"])
        self.assertEqual([s["net"] for s in r["signals"]], ["NORTH", "WEST"])
        self.assertEqual(tracks(b), original)
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))

    def test_partial_branch_preserves_previous_path_and_explicit_width(self):
        b = blank()
        add(b, "AUX", [("Top", -110, 0), ("Top", 110, 0), ("Top", 0, 65)])
        b.segs = [Seg("AUX", "Top", -110, 0, 110, 0, 7)]
        b.source["spec"] = {"net_rules": {"default": {"width": 6}, "AUX": {"width": 7, "layers": ["TopLayer"]}}}
        snapshot = tracks(b)
        q, r = route_pairs(b, Z)
        self.assertTrue(r["accepted"], r)
        self.assertEqual(r["ripped_up"], {"lines": 1, "vias": 0})
        self.assertEqual(tracks(b), snapshot)
        self.assertTrue(all(s.w == 7 and s.layer == "Top" for s in q.segs))
        self.assertEqual(len(r["signals"][0]["paths"]), 3)
        p = r["signals"][0]["paths"][0]
        self.assertAlmostEqual(p["mm"], p["before_mm"])
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))

    def test_cross_layer_signal_requires_size_allowed_layers_and_budget(self):
        b = blank()
        add(b, "MODE", [("Top", -50, 40), ("Bottom", 60, -40)])
        for options in ({}, dict(via_limit=0, via_size=(18, 8)), dict(budget=1, via_size=(18, 8))):
            q, r = route_pairs(b, Z, **options)
            self.assertIsNone(q)
            self.assertFalse(r["signals"])
            self.assertLessEqual(r["signal_searches"][0]["checks"], options.get("budget", 40000))
        q, r = route_pairs(b, Z, via_size=(18, 8), via_limit=1)
        self.assertTrue(r["accepted"], r)
        self.assertEqual(len(q.vias), 1)
        self.assertFalse(audit(q)["contacts"][0]["pads"])
        self.assertEqual(r["signals"][0]["paths"][0]["barrel_mm"], 1.5)
        b.source["spec"] = {"net_rules": {"MODE": {"layers": ["Top", "Inner1"]}}}
        self.assertIsNone(route_pairs(b, Z, via_size=(18, 8))[0])

    def test_power_critical_and_fixed_traces_refused(self):
        for name, spec in (
            ("VBUS", {}),
            ("MODE", {"analysis": {"si_critical": ["^MODE$"]}}),
            ("ENABLE", {"prewires": {"wires": [{"net": "ENABLE"}]}}),
        ):
            b = blank()
            add(b, name, [("Top", 0, 0), ("Top", 120, 40)])
            b.source["spec"] = spec
            q, r = route_pairs(b, Z)
            self.assertIsNone(q)
            self.assertEqual(r["unhandled"], [name])

    def test_failed_signal_cancels_completed_pair(self):
        b = corridor(95)
        add(b, "ENABLE", [("Top", 0, -65), ("Bottom", 0, 65)])
        q, r = route_pairs(b, Z, via_limit=0, backtracks=1)
        self.assertIsNone(q)
        self.assertTrue(r["searches"][0]["proposals"])
        self.assertTrue(r["signal_searches"])
        self.assertFalse(r["signals"] or r["pairs"] or b.segs or b.vias)
        q, r = route_pairs(b, Z, via_size=(18, 8))
        self.assertTrue(r["accepted"], r)
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))

    def test_forward_checking_backtracks_over_clashing_vias(self):
        # A's cheapest choice would rule out both launches from B.
        domains = {
            n: [((x, 0), [], Via(n, x, 0, 18, 8)) for x in xs] for n, xs in {"A": [0, 50], "B": [-5, 5]}.items()
        }
        stats = {"nodes": 0, "comparisons": 0}
        solution = next(_assign(domains, dict(A=6, B=6), stats, 20))
        self.assertEqual(solution, dict(A=1, B=0))
        self.assertGreater(stats["nodes"], 2)
        with self.assertRaisesRegex(ValueError, "budget"):
            next(_assign(domains, dict(A=6, B=6), {"nodes": 0, "comparisons": 0}, 1))

    def test_offset_layer_and_kind_specific_dsn_keepouts(self):
        b = blank()
        b.source["keepouts"] = areas(
            """
        (keepout slot (polygon BottomLayer 0 10 10 30 10 30 30 10 30))
        (wire_keepout antenna (rect TopLayer 90 10 110 30))
        (via_keepout drill (circle signal 15 170 20))
        """,
            -20,
            -20,
        )
        index = SpacingIndex(b)

        def line(x, side="Top"):
            return trace(Seg("MODE", side, x - 1, 0, x + 1, 0, 5))

        self.assertIsNone(index.blocker(line(0)))
        self.assertEqual(index.blocker(line(0, "Bottom")).owner, "slot")
        self.assertEqual(index.blocker(hole(Via("MODE", 0, 0, 18, 8))).owner, "slot")
        self.assertEqual(index.blocker(line(80)).owner, "antenna")
        self.assertIsNone(index.blocker(hole(Via("MODE", 80, 0, 18, 8))))
        self.assertEqual(index.blocker(hole(Via("MODE", 150, 0, 18, 8))).owner, "drill")
        self.assertIsNone(index.blocker(line(150)))
        b.source["keepouts"] = areas("(keepout mystery (curve TopLayer 1 2))")
        with self.assertRaisesRegex(ValueError, "keepout"):
            SpacingIndex(b)

    def test_ordinary_tree_routes_around_board_slot(self):
        b = blank()
        b.source["keepouts"] = areas("(keepout slot (rect signal -12 -42 12 42))")
        add(b, "ENABLE", [("Top", -106, 0), ("Top", 101, 0)])
        q, r = route_pairs(b, Z)
        self.assertTrue(r["accepted"], r)
        index = SpacingIndex(b)
        self.assertTrue(all(index.blocker(trace(s)) is None for s in q.segs))
        self.assertGreater(max(abs(s.y1) for s in q.segs), 42)
        self.assertTrue(r["signal_searches"][0]["obstacles"]["slot"])
