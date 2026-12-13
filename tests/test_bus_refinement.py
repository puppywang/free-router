"""Topology, negotiation and return-path regressions without Java or private routed copper."""

import math
import unittest
from argparse import Namespace
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_mirrored_link import fixture
from test_route_pairs import connect, corridor

from bench import audit_bus
from free_router import bus_job, link_job, reseed, si, tap_bank, transit
from free_router import clock_access as ca
from free_router import clock_escape as ce
from free_router.model import Seg, Via


class RankedReplay(unittest.TestCase):
    def test_both_policies_verified_and_no_further_layout_after_success(self):
        base = Path("runs/in-memory-bus")
        options = Namespace()
        rows = [
            dict(candidate="layout-00-" + m, mode=m, rank=[i], score=dict(vias=i))
            for i, m in enumerate(("paired", "whole"))
        ]
        winner = base / rows[0]["candidate"]

        def assess(src, board, opts):
            return dict(rank=(board,), after=dict(vias=board))

        def read(path):
            if path.name == "solver.json":
                return dict(pre_existing_violations=0)
            if path.name == "audit.json":
                score = assess(None, int(path.parent != winner), None)
                return dict(improvement=dict(score, rank=list(score["rank"])), mechanical=[])
            return {}

        def attempts(*_):
            yield winner.name, "paired", 0, {}
            yield "layout-00-whole", "whole", 1, {}
            self.fail("Solver would stop after this layout")

        def verify():
            return audit_bus.replay_ranked(winner, None, options, rows)

        with (
            patch.object(bus_job, "attempts", side_effect=attempts),
            patch.object(audit_bus, "restore", side_effect=lambda *args: (args[4],)),
            patch.object(bus_job, "assess", side_effect=assess),
            patch.object(audit_bus, "read", side_effect=read),
            patch.object(link_job, "check_final") as check,
        ):
            self.assertEqual(verify()[0], (0,))
            self.assertEqual(check.call_count, 2)
            rows[1]["score"]["vias"] = 99
            with self.assertRaisesRegex(ValueError, "candidate comparison"):
                verify()
            rows[1]["score"]["vias"] = 1
            rows.append(dict(rows[1]))
            with self.assertRaisesRegex(ValueError, "sequence"):
                verify()
            del rows[1:]
            with self.assertRaisesRegex(ValueError, "Missing bus attempt"):
                verify()


class TransitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.b = replace(fixture("rc4")[0], routed=True)
        cls.buses = transit.discover(cls.b)
        cls.routed, cls.result = transit.synthesize(cls.b, cls.buses)

    def test_intermediate_skew_on_two_exports(self):
        h = replace(fixture("h723")[0], routed=True)
        for b, report in [(self.routed, self.result), transit.synthesize(h, transit.discover(h))]:
            self.assertFalse(b.vias)
            self.assertEqual(set(report["paths"]), {"CAN1_H", "PT_FCAND_H"})
            self.assertLessEqual(sum(r["states"] for r in report["search"]), 140000)
            self.assertEqual(report["paths"]["PT_FCAND_H"]["layer"], "Bottom")
            path = report["paths"]["CAN1_H"]
            self.assertEqual(path["chain"], ("U4", "D10", "J2", "J1"))
            self.assertEqual(path["layer"], "Top")
            self.assertEqual(path["uncoupled_mid_mm"], 0)
            self.assertLess(max(path["skews_mm"]), 0.018)
            self.assertLess(path["skews_mm"][-1], 1e-6)
            # End-to-end only would pass a 1 micrometre limit.
            with self.assertRaisesRegex(ValueError, "tap skew"):
                transit.inspect(b, transit.discover(b), 0.001)

    def test_parallel_resistor_placement_is_topological_and_bounded(self):
        for b, limit in [(self.b, 18), (fixture("h723")[0], 44)]:
            targets = {"CAN0_L", "CAN0_H", "CAN2_H", "CAN2_L"}
            (group,) = tap_bank.groups(b, targets, set())
            net, refs, host = group
            self.assertEqual((net, refs, host.key), ("CAN2_L", ("R17", "R18"), "U5.8"))
            self.assertFalse(list(tap_bank.groups(b, targets, {"R18"})))
            changed, move, stats = next(tap_bank.options(b, *group, set(), limit))
            self.assertTrue(all(u < v for u, v in zip(stats["after_mil"], stats["before_mil"])))
            self.assertEqual(set(move), set(refs))
            self.assertTrue(tap_bank.within_limit(b, move, limit))
            self.assertEqual(set(changed.nets()), set(b.nets()))
            self.assertFalse(list(tap_bank.options(b, *group, set(), 0)))

    def test_missing_switch_endpoint_and_side_net_ambiguity(self):
        board = fixture("rc4")[0]
        board.pad("U5.8").net = "NC"
        self.assertFalse(list(tap_bank.groups(board, {"CAN2_L"}, set())))

    def test_layout_limit_and_lock_retain_the_parent_plan(self):
        src = Namespace(
            prior=self.b,
            options=dict(lock_ref=[], drill=12, hole_gap=11.8, max_move_mm=18),
            before=dict(issues=[dict(nets=["CAN2_L"])]),
            plan=dict(plans={"C5": [1, 2, 90]}),
        )
        base = dict(src.plan, extra_moves={})
        opts = Namespace(lock_ref=["C5", "R17"], skew=0.127, max_move_mm=18, passes=5, timeout=30, bank_limit=2)
        bus_job.configure(src, opts)
        with patch.object(bus_job, "propose", return_value=(self.b, base)):
            self.assertEqual(len(list(bus_job.attempts(src, opts))), 2)
            opts.lock_ref = []
            opts.bank_limit = 1
            layouts = list(bus_job.layouts(src, opts))
            self.assertEqual(len(layouts), 2)
            self.assertIn("bank", layouts[0][1])
            self.assertEqual(layouts[-1][1], base)
            self.assertEqual(layouts[0][1]["plans"]["C5"], [1, 2, 90])
            opts.bank_limit = 0
            self.assertEqual(len(list(bus_job.attempts(src, opts))), 2)

    def test_rejects_wrong_tap_order_and_wrong_layer(self):
        branch = self.buses[1]
        wrong = replace(branch, connectors=branch.connectors[::-1])
        with self.assertRaisesRegex(ValueError, "tap order"):
            transit.inspect(self.routed, [wrong])
        with self.assertRaises(ValueError):
            transit.inspect(self.routed, [replace(branch, layer="Bottom")])
        for b in [
            replace(self.routed, segs=self.routed.segs[1:]),
            replace(self.routed, vias=[Via("CAN1_H", -100.0, 40.0)]),
        ]:
            with self.assertRaises(ValueError):
                transit.inspect(b, self.buses)

    def test_disallow_layer_and_misaligned_row(self):
        b = fixture("rc4")[0]
        first = self.buses[0]
        b.source["spec"]["net_rules"][first.pair["p"]] = {"layers": ["Top"]}
        self.assertEqual(transit.discover(b), self.buses[1:])
        p = next(p for p in b.comps[first.connectors[0]].pads if p.net == first.pair["p"])
        p.x += 1
        with self.assertRaisesRegex(ValueError, "axial"):
            transit.corridor(b, first)

    def test_no_overwrite_and_budget(self):
        self.assertFalse(self.b.vias or self.b.segs)
        with self.assertRaisesRegex(ValueError, "distinct open"):
            transit.synthesize(self.routed, self.buses)
        with self.assertRaisesRegex(ValueError, "bounded"):
            transit.synthesize(self.b, self.buses, budget=0)
        with self.assertRaisesRegex(ValueError, "No coupled path"):
            transit.synthesize(self.b, self.buses, budget=1000)

    def test_clock_access_needs_real_copper(self):
        route, _, _ = ce.route(self.b, self.b, self.b, "SWCLK", 18, [])
        status = si.run_si(route)
        clock = ce.inspect(route, ["SWCLK"], status)["SWCLK"]
        self.assertEqual(clock["vias"], 1)
        self.assertFalse(clock["returns"][0]["missing"])
        with self.assertRaisesRegex(ValueError, "No explicit plane"):
            ca.measure(route, ["SWCLK"])
        with self.assertRaises(ValueError):
            ce._sides(replace(self.b, planes={"GND": ["Inner1"], "+3V3": ["Inner1"]}))

    def test_only_movable_capacitor_of_nearby_host_pin(self):
        def moves(limit, locked):
            return next(ce._moves(self.b, self.b, self.b.pad("U1.107"), limit, locked), None)

        changed, plan, row = moves(18, [])
        self.assertEqual(set(plan), {"C10"})
        self.assertEqual(row["target"], "U1.106")
        self.assertLess(row["after_mil"], row["before_mil"])
        self.assertIsNone(moves(1, []))
        self.assertIsNone(moves(18, ["C10"]))
        self.assertNotEqual(changed.comps["C10"], self.b.comps["C10"])

    def test_moves_only_private_capacitor_feed(self):
        b, _, _ = next(ce._moves(self.b, self.b, self.b.pad("U1.107"), 18, []))
        p = next(p for p in b.comps["C10"].pads if p.net == "GND")
        end = (p.x + 32, p.y + 20)
        b = replace(
            b,
            source=dict(b.source, hole_gap_mil=11.8),
            segs=ce._lines(p.net, "Top", 6, ce.dogleg(ce.xy(p), end)),
            vias=[Via(p.net, *end)],
        )
        clk = dict(at=(p.x - 10, p.y - 130), limit_mil=150)
        feed = dict(
            pad=p.key, entry="via:0", plane=p.net, lead_mil=sum(s.length for s in b.segs), radius_mil=156
        )
        revised = ca._shorten(b, clk, feed)
        self.assertIsNotNone(revised)
        self.assertLess(sum(s.length for s in revised.segs), feed["lead_mil"])
        self.assertEqual(len(revised.vias), 1)
        self.assertLessEqual(math.dist(clk["at"], ce.xy(revised.vias[0])), 150)
        shared = replace(
            b,
            vias=b.vias + [Via(p.net, p.x + 32, p.y + 55)],
            segs=b.segs + [Seg(p.net, "Top", *end, p.x + 32, p.y + 55, 6)],
        )
        self.assertIsNone(ca._shorten(shared, clk, feed))


class PolicyTests(unittest.TestCase):
    def test_distinguishes_intact_and_displaced_bus(self):
        b = corridor()
        for n, y in [("LANE+", 10), ("LANE-", -10)]:
            b.segs.append(Seg(n, "Top", -172, y, 172, y, 5))
        connect(b, "KEEP", [(-80, -50), (-40, -50)])
        placed = replace(b, segs=[Seg("NEW", "Top", 0, 8, 0, 40, 5)])
        for mode, expected in (("paired", {"KEEP"}), ("whole", {"KEEP", "LANE-"})):
            warm, row = reseed.retain(b, placed, {}, set(), mode)
            self.assertEqual(row["obstructed"], ["LANE+"])
            self.assertEqual({s.net for s in warm.segs}, expected)
        with self.assertRaises(ValueError):
            reseed.retain(b, placed, {}, {"USB"}, "paired")
        with self.assertRaises(ValueError):
            reseed.seed("", placed, placed)

    def test_exact_duplicate_only(self):
        seg = Seg("BUS", "Top", 1, 2, 3, 4, 5)
        rev = replace(seg, x1=3, y1=4, x2=1, y2=2)
        b = replace(
            corridor(),
            segs=[seg, rev, replace(seg, x1=1.00001), replace(seg, layer="Bottom"), replace(seg, w=6)],
        )
        unique, duplicates = reseed.unique_segments(b, set())
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(len(unique.segs), 4)
        with self.assertRaises(ValueError):
            reseed.unique_segments(b, {"BUS"})
        with self.assertRaises(ValueError):
            reseed.unique_segments(replace(b, segs=[replace(seg, arc=1), rev]), set())

    def test_seed_via_survives_residual_and_no_pad_override(self):
        critical = replace(corridor(), vias=[Via("CLK", 10, 10)], segs=[Seg("CLK", "Top", 0, 0, 10, 10, 5)])
        rest = replace(corridor(), vias=[Via("A", 35, 10)])
        with patch.object(link_job, "load_board", return_value=rest):
            self.assertEqual(link_job._residual(Path(), critical).vias, critical.vias + rest.vias)
            rest.vias[0].net = "CLK"
            with self.assertRaises(ValueError):
                link_job._residual(Path(), critical)
        args = Namespace(router="jar", passes=1, timeout=30)
        done = dict(
            exit=0,
            killed=False,
            timed_out=False,
            incomplete=0,
            clearance_evidence=dict(hashVerified=True, **{"pass": True}),
        )
        with (
            patch.object(link_job.bench, "router_args") as cmd,
            patch.object(link_job.bench, "run_router", return_value=done),
            patch.object(link_job, "save"),
        ):
            link_job._solve(Path(), args)
            for key in ("via_in_pad", "via_touching_pad"):
                self.assertEqual(cmd.call_args.kwargs["params"]["autorouter." + key], "false")

    def test_fewer_findings_cannot_hide_regressions(self):
        metrics = dict(
            issues=2,
            severity=0.5,
            missing_returns=3,
            unpaired=1,
            layer_mismatch_mm=1.0,
            mid_mm=2.0,
            vias=40,
            wire_mm=100.0,
        )
        before = dict(metrics=metrics, issues=[dict(kind="pair", nets=[n]) for n in ("A", "B")])
        after = dict(metrics=dict(metrics, issues=1), issues=before["issues"][:1])
        self.assertEqual(bus_job.quality(before, after)[0], 1)
        for field in ("layer_mm", "unpaired", "missing_p", "missing_n", "uncoupled_mm"):
            with self.assertRaisesRegex(ValueError, "Pair regression"):
                bus_job.quality(dict(before, pairs={"A": {field: 1}}), dict(after, pairs={"A": {field: 2}}))
        with self.assertRaisesRegex(ValueError, "No signal"):
            bus_job.quality(before, before)
        with self.assertRaisesRegex(ValueError, "New signal"):
            bus_job.quality(before, dict(after, issues=[dict(kind="pair", nets=["C"])]))
        for field in ["layer_mismatch_mm", "unpaired", "severity", "missing_returns", "mid_mm"]:
            with self.assertRaisesRegex(ValueError, field):
                bus_job.quality(before, dict(after, metrics={**after["metrics"], field: metrics[field] + 0.1}))


if __name__ == "__main__":
    unittest.main()
