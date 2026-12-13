"""Single-face circuits, plated supply branches and mixed-board recovery."""

import unittest
from dataclasses import replace

from test_fanout_escape import pin
from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_route_pairs import Z
from test_signal_maze import add, blank

from bench.audit_pair_trial import check_signal_paths
from bench.audit_pair_trial import verify as audit_trial
from bench.withhold_pairs import select_routable
from free_router import explicit_graph, feed_routes, planar_routes, tree_exchange
from free_router.copper import CopperGraph, connectivity_report
from free_router.io_easyeda import load_workdir
from free_router.model import Comp, Seg, Via
from free_router.route_pairs import route_pairs
from free_router.spacing import Shape, SpacingIndex, trace

OUT = RUNS / "vl822-outer-20261212"


def part(board, ref, x, y, nets, side="Top", fp=""):
    pads = [pin(ref, i, n, side, x, y + 30 * (i - 1), 8) for i, n in enumerate(nets, 1)]
    board.comps[ref] = Comp(ref, fp, x, y, 0, (x - 9, y - 9, x + 9, pads[-1].y + 9), pads, side=side)


def supply():
    b = blank()
    n = "VBUS_LOAD"
    part(b, "U2", -150, 0, [n, "IN", "PG"])
    part(b, "J3", 150, 0, [n], "*")
    part(b, "C3", -60, 35, [n, "GND"])
    part(b, "C4", 80, 35, [n, "GND"])
    b.segs = [Seg("GND", "Top", -60, 65, 80, 65, 5)]
    b.source["spec"] = {"net_rules": {n: {"width": 10, "clearance": 6}}}
    return b, n


class TestLocalTrees(unittest.TestCase):
    def test_two_pads_with_same_number_are_distinct_copper(self):
        b = blank()
        part(b, "J1", -90, 0, ["MOUNT"], "*")
        b.comps["J1"].pads.append(pin("J1", 1, "MOUNT", "*", 90, 0))
        self.assertEqual(len(CopperGraph(b).islands("MOUNT")), 1)
        with self.assertRaisesRegex(ValueError, "MOUNT"):
            explicit_graph.review(b, {"MOUNT"})
        b.segs.append(Seg("MOUNT", "Top", -90, 0, 90, 0, 5))
        self.assertFalse(explicit_graph.review(b, {"MOUNT"})["non_plane_splits"])

    def test_unsupported_ideal_plane_shortcut_is_visible(self):
        b = blank()
        part(b, "C1", -90, 0, ["GND"])
        part(b, "C2", 90, 0, ["GND"])
        b.vias.append(Via("GND", -65, 0, 18, 8))
        b.segs.append(Seg("GND", "Top", -90, 0, -65, 0, 5))
        groups = explicit_graph.review(b, set())["planes"]["GND"]
        self.assertEqual(groups["groups"], 2)
        self.assertEqual(groups["without_plated_access"][0]["pads"], ["C2.1"])

    def test_layer_crossing_needs_a_local_plated_object(self):
        b = blank()
        b.segs = [Seg("BUS", "Top", -80, 0, 80, 0, 5), Seg("BUS", "Bottom", 0, -80, 0, 80, 5)]
        self.assertEqual(len(explicit_graph.contact_groups(b)["BUS"]), 2)
        b.vias.append(Via("BUS", 0, 0, 18, 8))
        self.assertEqual(len(explicit_graph.contact_groups(b)["BUS"]), 1)
        b.vias.clear()
        part(b, "J4", 0, 0, ["BUS"], "*")
        pad = b.comps["J4"].pads[0]
        pad.geometry = tuple(replace(pad.geometry[0], layer=layer) for layer in ("Top", "Bottom"))
        self.assertEqual(len(explicit_graph.contact_groups(b)["BUS"]), 1)

    def test_independent_path_coverage_and_length(self):
        path = dict(terminals=["U1.1", "R2.2"], mm=2.15)
        actual = [dict(net="A", terminals=path["terminals"][::-1], after_mm=2.15)]
        check_signal_paths([dict(net="A", paths=[path])], actual)
        for paths in ([], [path, path], [dict(path, mm=1.0)], [dict(path, terminals=["U1.1", "R2.1"])]):
            with self.assertRaises(ValueError):
                check_signal_paths([dict(net="A", paths=paths)], actual)

    def test_joint_exchange_requires_a_unique_editable_blocker_and_rolls_back(self):
        b = blank()
        part(b, "U1", -145, -40, ["A", "ONE", "TWO"])
        part(b, "R1", -40, 0, ["A"], "Bottom")
        part(b, "R2", 40, 0, ["A"], "Bottom")
        add(b, "B", [("Bottom", 0, 75), ("Bottom", 0, -75), ("Top", 165, -65)])
        b.segs = [Seg("B", "Bottom", 0, 75, 0, -75, 5)]
        pins = b.nets()
        row = dict(net="A", paths=[dict(terminals=["R1.1", "R2.1"], mm=9.0)])
        block = dict(net="B")
        via = Via("A", -120, -40, 18, 8)
        launch = {"A": ((-120, -40), [Seg("A", "Top", -145, -40, -120, -40, 5)], via)}
        self.assertFalse(tree_exchange._targets(b, {"A": row}, pins, launch))
        targets = tree_exchange._targets(b, {"A": row, "B": block}, pins, launch)
        self.assertEqual(targets[0][1:3], ("A", "B"))
        events = []
        old = [row, block]
        candidate, results = tree_exchange.improve(
            b, b, old, pins, launch, Z, (18, 8), 2, 1, 0.05, None, events
        )
        self.assertIs(candidate, b)
        self.assertEqual(results, old)
        self.assertFalse(events[0]["accepted"])
        self.assertLessEqual(sum(e["checks"] for e in events), 1)
        b.segs.append(Seg("FIXED", "Bottom", 15, 75, 15, -75, 5))
        self.assertFalse(tree_exchange._targets(b, {"A": row, "B": block}, pins, launch))

    def test_clock_requires_two_controller_legs_and_grounded_load(self):
        b = blank()
        part(b, "U2", -125, -50, ["XA", "XB", "RST"])
        part(b, "Y3", 85, -50, ["XA", "XB"])
        part(b, "C1", 30, 25, ["XB", "GND"])
        plan = planar_routes.infer(b, ["XA", "XB"], ())
        self.assertEqual(plan["XB"]["trunk"], ("U2.2", "Y3.2"))
        self.assertEqual(plan["XA"]["kind"], "crystal")
        # A non-grounded second terminal is not a recognised load capacitor.
        part(b, "C1", 30, 25, ["XB", "OTHER"])
        self.assertNotIn("XB", planar_routes.infer(b, ["XB"], ()))
        part(b, "Y3", 85, -50, ["XA", "OTHER"])
        self.assertFalse(planar_routes.infer(b, ["XA"], ()))

    def test_single_face_width_no_via_and_protected_inputs(self):
        b = blank()
        n = "PWR_FB_A"
        add(b, n, [("Top", -120, 0), ("Top", 125, 0), ("Top", 0, 55)])
        b.source["spec"] = {"net_rules": {n: {"width": 7, "clearance": 6, "layers": ["TopLayer"]}}}
        q, r = route_pairs(b, Z, via_size=(18, 8))
        self.assertTrue(r["accepted"], r)
        self.assertEqual(r["planar_targets"][n]["kind"], "single_face")
        self.assertFalse(q.vias or b.segs)
        self.assertTrue(all(s.w == 7 and s.layer == "Top" for s in q.segs))
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))
        self.assertFalse(planar_routes.infer(b, [n], [n]))
        self.assertFalse(planar_routes.infer(q, [n], []))
        b.source["spec"]["prewires"] = {"wires": [{"net": n}]}
        self.assertIsNone(route_pairs(b, Z)[0])
        q.source["spec"]["prewires"] = {"wires": [{"net": n}]}
        self.assertFalse(select_routable(q))
        self.assertEqual(select_routable(q, True), {n})
        self.assertIn("prewires", q.source["spec"])

    def test_identify_wide_tree_and_preserve_driver_and_both_cap_paths(self):
        b, n = supply()
        q, r = route_pairs(b, Z, via_size=(18, 8), budget=12000)
        self.assertTrue(r["accepted"], r)
        self.assertEqual(r["feed_targets"][n]["driver"], "U2.1")
        row = r["signals"][0]
        self.assertEqual(set(row["cap_to_load_mm"]), {"C3.1", "C4.1"})
        self.assertEqual(len(row["paths"]), 6)
        self.assertTrue(all(s.w == 10 for s in q.segs if s.net == n))
        self.assertLessEqual(r["signal_searches"][0]["checks"], 12000)
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))
        self.assertEqual(select_routable(q), {n})
        self.assertFalse(feed_routes.infer(q, [n], ()))
        self.assertFalse(feed_routes.infer(b, [n], [n]))

    def test_unknown_or_protected_power_topologies_are_not_admitted(self):
        b, n = supply()
        b.source["spec"]["analysis"] = {"si_critical": ["^VBUS"]}
        self.assertFalse(feed_routes.infer(b, [n], ()))
        del b.source["spec"]["analysis"]
        b.source["spec"]["prewires"] = {"vias": [{"net": n}]}
        self.assertFalse(feed_routes.infer(b, [n], ()))
        del b.source["spec"]["prewires"]
        part(b, "C4", 80, 35, [n, "OTHER"])
        self.assertFalse(feed_routes.infer(b, [n], ()))
        b, n = supply()
        del b.source["spec"]["net_rules"][n]["width"]
        self.assertFalse(feed_routes.infer(b, [n], ()))

    def test_outer_tree_failure_cancels_earlier_copper(self):
        b, n = supply()
        q, r = route_pairs(b, Z, budget=1, via_size=(18, 8))
        self.assertIsNone(q)
        self.assertFalse(r["signals"] or b.vias)
        self.assertEqual([s.net for s in b.segs], ["GND"])
        self.assertLessEqual(r["signal_searches"][0]["checks"], 1)

    def test_octagonal_corner_of_large_plated_pad(self):
        plated = Shape("GND", "*", ((0, 0),), 50, "J1.9", "TH Pad")
        wire = trace(Seg("AUX", "Top", 54, 22.37, 85, 22.37, 5))
        for a, b in ((plated, wire), (wire, plated)):
            normal = SpacingIndex(blank())
            normal.add(a)
            self.assertIsNone(normal.blocker(b))
            conservative = SpacingIndex(blank(), octagonal_tracks=True)
            conservative.add(a)
            self.assertEqual(conservative.blocker(b), a)


@unittest.skipUnless((OUT / "input-auto" / "withheld.json").exists(), "55 mm routing trials not installed")
class TestOuterBoard(unittest.TestCase):
    def test_automatic_selection_matches_fixture_without_exceptions_by_name(self):
        source = load_workdir(CASE / "junctionverified-audit")
        selection = select_routable(source, True)
        previous = set(read(OUT / "input-auto" / "withheld.json")["nets"])
        self.assertEqual(selection, previous | {"VCC_3V3"})
        self.assertEqual({s.net for s in source.segs} - selection, {"VBUS_5V", "VCC_1V", "GND"})
        self.assertLess(len(select_routable(source)), len(selection))

    def check_output(self, tag, exchange=False):
        routed = OUT / ("route-" + ("exchange-" if exchange else "") + tag)
        result = audit_trial(
            CASE / "junctionverified-audit",
            OUT / ("input-" + tag),
            routed,
            routed / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertEqual(result["removed"], dict(lines=1089, vias=78))
        self.assertEqual((result["omitted"], result["input_groups"]), (100, 131))
        self.assertEqual((result["pair_count"], result["ordinary_net_count"]), (20, 44))
        contacts = result["explicit_contacts"]
        self.assertEqual((contacts["targets"], contacts["non_plane_nets"]), (100, 103))
        self.assertFalse(contacts["non_plane_splits"] or contacts["planes"]["GND"]["without_plated_access"])
        self.assertEqual(contacts["planes"]["GND"]["pad_groups"], 85)
        self.assertFalse(
            any(result["connectivity"].values()) or result["issues"] or result["board_uncoupled_mid_mm"]
        )
        self.assertLess(result["max_skew_mm"], 0.025)
        self.assertLess(result["branch_max_skew_mm"], 1.27)
        self.assertLess(max(c["skew_mm"] for c in result["channels"]), 0.002)
        self.assertFalse(result["pairs"]["DP17"]["unpaired_vias"])
        self.assertGreater(result["drill_check"]["drill_to_drill_mil"], 11.8)
        self.assertEqual(set(result["freerouting"]), {"raw", "registered", "bodies"})
        special = result["constrained_nets"]
        self.assertEqual(len(special), 16)
        self.assertEqual(sum(v["kind"] == "crystal" for v in special.values()), 2)
        self.assertEqual(sum(v["kind"] == "inductor" for v in special.values()), 2)
        for row in special.values():
            if row["kind"] == "power_feed":
                self.assertEqual(row["width_mil"], 30)
                self.assertEqual(len(row["cap_to_load_mm"]), 2)
            else:
                self.assertEqual(row["vias"], 0)
        self.assertLess(special["VBUS_P4"]["trunk"]["mm"], 30.68)
        self.assertLess(special["VBUS_P4"]["cap_to_load_mm"]["C7.1"], 40.79)
        report = read(routed / "report.json")
        if exchange:
            event = next(e for e in report["tree_exchanges"] if e["accepted"])
            self.assertEqual(event["nets"], ["USBPE1", "USBOC1"])
            self.assertEqual(event["removed_vias"], 2)
            self.assertGreater(event["saved_mm"], 4.0)
            local = next(p for p in result["ordinary_paths"] if set(p["terminals"]) == {"QPE1.1", "RGPE1.1"})
            self.assertLess(local["after_mm"], 3.2)
            self.assertLess(local["after_mm"], local["before_mm"])
        return report

    @unittest.skipUnless((OUT / "audit-exchange-auto.json").exists(), "Exchange trial not installed")
    def test_joint_refinement(self):
        self.check_output("auto", True)

    @unittest.skipUnless((OUT / "audit-exchange-moved.json").exists(), "Moved exchange trial not installed")
    def test_joint_refinement_after_move(self):
        self.assertEqual(len(self.check_output("moved", True)["placements"]), 2)

    @unittest.skipUnless((OUT / "audit-auto.json").exists(), "Automatic trial not installed")
    def test_full_automatic(self):
        r = self.check_output("auto")
        self.assertFalse(r["placements"])
        self.assertEqual(set(r["exit_reservations"][0]["nets"]), {"USBOC1", "USBPE1"})
        move = next(p for p in r["pairs"] if p["name"] == "DP17")["moves"][0]
        self.assertEqual(move["net"], "GND")

    @unittest.skipUnless((OUT / "audit-moved.json").exists(), "Offset trial not installed")
    def test_offset_recovers_with_one_observed_bridge(self):
        r = self.check_output("moved")
        moves = [a["placement"] for a in r["attempts"] if a.get("placement")]
        self.assertEqual(len(moves), 1)
        self.assertEqual(set(moves[0]["refs"]), {"CTX9", "CTX10"})
        self.assertEqual(moves[0]["conflict_chain"]["via_pair"], "DP17")
        self.assertEqual(moves[0]["delta_mil"], [0, 8])

    def test_refused_candidates_do_not_publish_copper(self):
        for tag in ("ports", "cascade", "offset"):
            path = OUT / ("route-" + tag)
            if (path / "report.json").exists():
                self.assertFalse(read(path / "report.json")["accepted"])
                self.assertFalse((path / "tracks.json").exists())


if __name__ == "__main__":
    unittest.main()
