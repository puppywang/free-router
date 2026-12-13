"""Supply routing with a separate local fanout, a merged tree and a final source pass."""

import unittest
from dataclasses import replace
from itertools import combinations

from test_fanout_escape import pin
from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_outer_routes import part
from test_route_pairs import Z
from test_signal_maze import blank

from bench.audit_pair_trial import check_parallel, check_pin_widths, verify
from bench.withhold_pairs import select_routable, terminal_rules
from free_router import rail_routes, signal_maze
from free_router.io_easyeda import load_workdir
from free_router.model import Comp, Seg, Via
from free_router.pair_path import _path
from free_router.route_pairs import _check_copper
from free_router.spacing import SpacingIndex

OUT = RUNS / "vl822-rails-20261212"


def supply_fixture():
    b = replace(blank(), planes={"GND": ["Inner1"]}, outline=(-350, -220, 350, 220))
    name = "VDD_AUX"
    part(b, "L5", -195, 0, [name, "SW"])
    part(b, "C1", -230, 28, [name, "GND"])
    part(b, "C2", 48, -90, [name, "GND"], "Bottom")
    part(b, "C3", 48, 90, [name, "GND"], "Bottom")
    part(b, "R9", 255, 75, [name, "EN"])
    pads = [
        pin("U5", i, n, "Top", 150, y)
        for i, (n, y) in enumerate([(name, -90), (name, 90), ("X", 0), ("Y", 35), ("Z", -35)], 1)
    ]
    b.comps["U5"] = Comp("U5", "QFN", 150, 0, 0, (140, -105, 180, 105), pads)
    b.source["spec"] = {
        "min_width": 5,
        "net_rules": {name: {"width": 8, "clearance": 6}},
        "analysis": {"decap_owner": {"C2": "U5.1", "C3": "U5.2"}},
    }
    b.source["hole_gap_mil"] = 11.8
    return b, name


class TestPowerTree(unittest.TestCase):
    def test_slide_keeps_the_narrow_trunk_beyond_an_obstacle(self):
        b = replace(blank(), planes={"GND": ["Inner1"]})
        name = "VDD_AUX"
        b.source.update(hole_gap_mil=11.8, supply_array=4)
        land = pin("L3", 1, name, "Top", -40, 0, 24)
        b.comps["L3"] = Comp("L3", "L", -40, 0, 0, (-64, -24, -16, 24), [land])
        b.vias = [Via("EN", 110, 32, 18, 8)]
        original = Via(name, 0, 0, 18, 8)
        entry = Seg(name, "Top", -40, 0, 0, 0, 20)
        trunk = Seg(name, "Inner2", 0, 0, 155, 0, 20)
        tree = signal_maze.SignalTree(b, name, SpacingIndex(b), (18, 8), 1, signal_maze._record(name), 5000)
        tree.width = 60
        for details in rail_routes._slide_source(tree, land, [entry, trunk], original, [], []):
            rail_routes._parallel(tree, tree.vias[-1])
            if tree.log.get("parallel"):
                break
        else:
            self.fail("Expected a shifted parallel group")
        self.assertGreater(details["shift_mil"], 0)
        self.assertEqual(len(tree.vias), 4)
        self.assertEqual(check_parallel(tree.lines, tree.vias, tree.log["parallel"], 4)["width_mil"], 60)
        self.assertTrue(any(s.x2 == 155 and s.w == 20 for s in tree.lines))
        self.assertEqual(len(b.vias), 1)
        b.source["supply_array"] = 1
        self.assertFalse(list(rail_routes._slide_source(tree, land, [entry, trunk], original, [], [])))
        b.source["supply_array"] = 4
        curved = replace(trunk, y2=155)
        self.assertFalse(list(rail_routes._slide_source(tree, land, [entry, curved], original, [], [])))

    def test_real_topology_without_any_board_specific_names(self):
        b, n = supply_fixture()
        plan = rail_routes.infer(b, [n], ())
        self.assertEqual(plan[n]["source"], "L5.1")
        report = {"signal_searches": []}
        prepared, g = rail_routes.prepare(b, plan, b.comps, Z, (18, 8), 2, 40000, report)
        out, rows = rail_routes.complete(prepared, plan, g, Z, (18, 8), 2, 40000, _check_copper)
        self.assertFalse(b.segs or b.vias)
        self.assertTrue(all(s.w >= 8 and s.layer != "Inner1" for s in out.segs))
        self.assertEqual(len(rows[0]["paths"]), 21)
        for c, k in plan[n]["bypasses"].items():
            p = _path(out, [out.pad(k), out.pad(c)], Z, branched=True)
            self.assertEqual(len(p["transitions"]), 1)
        independent = [_path(out, pair, Z, branched=True) for pair in combinations(out.nets()[n], 2)]
        self.assertEqual(independent, rows[0]["paths"])
        self.assertLessEqual(g[n]["log"]["checks"], 40000)

    def test_needs_clearance_ownership_and_eligible_copper(self):
        b, n = supply_fixture()
        self.assertFalse(rail_routes.infer(b, [n], [n]))
        self.assertFalse(rail_routes.infer(replace(b, segs=[Seg(n, "Top", 0, 0, 30, 0, 8)]), [n], ()))
        self.assertFalse(rail_routes.infer(replace(b, planes={n: ["Inner2"]}), [n], ()))
        spec = b.source["spec"]
        spec["prewires"] = {"vias": [{"net": n}]}
        self.assertFalse(rail_routes.infer(b, [n], ()))
        del spec["prewires"]
        spec["net_rules"][n]["pin_escape_widths"] = {"U5.1": 3}
        self.assertFalse(rail_routes.infer(b, [n], ()))
        del spec["net_rules"][n]["pin_escape_widths"]
        spec["analysis"]["decap_owner"]["C2"] = "U5.3"
        self.assertFalse(rail_routes.infer(b, [n], ()))

    def test_preserve_declared_terminal_width_only(self):
        b, n = supply_fixture()
        floor = b.source["spec"]
        floor["prewires"] = {
            "wires": [dict(net=n, width=6, points=[[150, -90], [125, -90]])],
            "vias": [dict(net=n, at=[125, -90])],
        }
        copy = terminal_rules(b, floor)
        self.assertNotIn("pin_escape_widths", floor["net_rules"][n])
        self.assertEqual(copy["net_rules"][n]["pin_escape_widths"], {"U5.1": 6})
        floor["prewires"]["vias"][0]["at"] = [125, -80]
        self.assertEqual(terminal_rules(b, floor), floor)
        floor["prewires"]["vias"][0]["at"] = [150, -90]
        self.assertEqual(terminal_rules(b, floor), floor)
        neck = Seg(n, "Top", 150, -90, 125, -90, 6)
        via = Via(n, 125, -90, 18, 8)
        rule = copy["net_rules"][n]
        check_pin_widths(b, n, [neck], [via], rule)
        for lines, holes in (
            ([neck], []),
            ([neck, Seg(n, "Top", 125, -90, 100, -90, 6)], [via]),
            ([replace(neck, w=5)], [via]),
        ):
            with self.assertRaises(ValueError):
                check_pin_widths(b, n, lines, holes, rule)

    def test_square_array_requires_two_wide_lands_and_a_clear_drill_field(self):
        b, n = supply_fixture()
        b.source["supply_array"] = 4
        single = Via(n, -100, 0, 18, 8)
        lines = [Seg(n, "Top", -195, 0, -100, 0, 60), Seg(n, "Inner2", -100, 0, 0, 0, 60)]

        def expand(board, segments):
            tree = signal_maze.SignalTree(
                board, n, SpacingIndex(board), (18, 8), 1, signal_maze._record(n), 2000, Z
            )
            tree.lines = segments.copy()
            tree.vias = [single]
            rail_routes._parallel(tree, single)
            return tree

        tree = expand(b, lines)
        self.assertEqual(len(tree.vias), 4)
        summary = check_parallel(tree.lines, tree.vias, tree.log["parallel"], 4)
        self.assertGreater(summary["min_land_margin_mil"], 0.0)
        for via in tree.vias:
            self.assertEqual(
                {s.layer for s in tree.lines if (via.x, via.y) in signal_maze._ends(s)}, {"Top", "Inner2"}
            )
        with self.assertRaises(ValueError):
            check_parallel(lines, tree.vias[:-1], tree.log["parallel"], 4)
        narrow = [lines[0], replace(lines[1], w=40)]
        self.assertEqual(expand(b, narrow).vias, [single])
        blocked = replace(b, vias=[Via("OTHER", -112.5, 12.5, 18, 8)])
        self.assertEqual(expand(blocked, lines).vias, [single])
        self.assertEqual(expand(replace(b, source=dict(b.source, supply_array=1)), lines).vias, [single])


@unittest.skipUnless((OUT / "input-102" / "withheld.json").exists(), "Local 55 mm fixtures not installed")
class TestSupplyBoard(unittest.TestCase):
    def test_selection_and_protection(self):
        b = load_workdir(CASE / "junctionverified-audit")
        self.assertNotIn("VCC_1V", select_routable(b, True))
        spec = terminal_rules(b, b.source["spec"])
        b = replace(b, source=dict(b.source, spec=spec))
        self.assertEqual(select_routable(b, True), set(read(OUT / "input-102" / "withheld.json")["nets"]))
        self.assertFalse({"GND", "VCC_1V", "VCC_3V3", "VBUS_5V"} & select_routable(b))

    def check_board(self, tag, fixture):
        path = OUT / ("route-" + tag)
        item = verify(
            CASE / "junctionverified-audit",
            OUT / ("input-" + fixture),
            path,
            path / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertEqual(item["pair_count"], 20)
        self.assertEqual(item["omitted"], 102)
        self.assertEqual(item["input_groups"], 179)
        self.assertEqual(len(item["ordinary_paths"]), 731)
        self.assertEqual(item["removed"], dict(lines=1263, vias=102))
        self.assertFalse(any(item["connectivity"].values()) or item["issues"] or item["board_uncoupled_mid_mm"])
        self.assertFalse(item["explicit_contacts"]["non_plane_splits"])
        self.assertLess(item["max_skew_mm"], 0.025)
        self.assertLess(item["branch_max_skew_mm"], 1.27)
        self.assertFalse(item["pairs"]["DP17"]["unpaired_vias"])
        self.assertGreaterEqual(item["drill_check"]["drill_to_drill_mil"], 11.8)
        core = item["constrained_nets"]["VCC_1V"]
        aux = item["constrained_nets"]["VCC_3V3"]
        self.assertEqual(len(core["pin_escapes"]), 12)
        self.assertTrue(all(p["width_mil"] == 7 for p in core["pin_escapes"].values()))
        self.assertEqual([len(s["bypasses"]) for s in (core, aux)], [12, 5])
        self.assertLess(max(p["mm"] for s in (core, aux) for p in s["bypasses"].values()), 6.0)
        self.assertEqual(len(item["freerouting"]["bodies"]["unconnected"]), 1)
        self.assertIn("[GND]", item["freerouting"]["bodies"]["unconnected"][0])
        return item

    @unittest.skipUnless((OUT / "audit-bus.json").exists(), "Two-rail trial missing")
    def test_nominal_trunk(self):
        self.check_board("bus", "102")

    def check_linked(self, tag, src):
        result = self.check_board(tag, src)
        core = result["constrained_nets"]["VCC_1V"]
        self.assertEqual((core["parallel"]["holes"], core["parallel"]["width_mil"]), (4, 60))
        path = OUT / ("route-" + tag)
        board = load_workdir(path)
        log = next(s for s in read(path / "report.json")["signal_searches"] if s["name"] == "VCC_1V")
        for pt in log["parallel"]["holes"]:
            layers = {s.layer for s in board.segs if s.net == "VCC_1V" and tuple(pt) in signal_maze._ends(s)}
            self.assertEqual(layers, set(log["parallel"]["layers"]))
        for mode in result["freerouting"].values():
            self.assertTrue(
                all("[VCC_1V]" not in issue and "[VCC_3V3]" not in issue for issue in mode["unconnected"])
            )
        paths = {frozenset(p["terminals"]): p["after_mm"] for p in result["ordinary_paths"]}
        self.assertLess(paths[frozenset(("U1.54", "U1.67"))], 7.3)
        self.assertLess(paths[frozenset(("U1.67", "L2.2"))], 24.2)
        self.assertEqual(result["smd_drill_overlap"], 26)
        return result

    @unittest.skipUnless((OUT / "audit-linked.json").exists(), "Linked trial missing")
    def test_explicit_lands_and_shorter_power_loop(self):
        self.assertFalse(self.check_linked("linked", "102")["placements"])

    @unittest.skipUnless((OUT / "audit-linked-shift.json").exists(), "Linked shift missing")
    def test_explicit_lands_after_relocation(self):
        result = self.check_linked("linked-shift", "shift")
        self.assertEqual({m["ref"] for m in result["placements"]}, {"CTX9", "CTX10"})

    @unittest.skipUnless((OUT / "audit-post.json").exists(), "Widened trial missing")
    def test_power_source_and_fanout(self):
        result = self.check_board("post", "102")
        core = result["constrained_nets"]["VCC_1V"]
        self.assertEqual(core["parallel"]["width_mil"], 60.0)
        self.assertGreater(core["parallel"]["min_land_margin_mil"], 3.0)

    @unittest.skipUnless((OUT / "audit-post-shift.json").exists(), "Widened shift missing")
    def test_crossover_can_implicate_a_distant_channel(self):
        result = self.check_board("post-shift", "shift")
        self.assertEqual({p["ref"] for p in result["placements"]}, {"CTX9", "CTX10"})
        attempts = read(OUT / "route-post-shift" / "report.json")["attempts"]
        self.assertEqual(attempts[-1]["deferred"], ["DP8"])
        self.assertEqual(attempts[-1]["placement"]["conflict_chain"]["via_pair"], "DP17")
        self.assertEqual(attempts[-1]["placement"]["failed"], "DP14")

    def test_clearance_failure_does_not_export_partial_tracks(self):
        path = OUT / "route-via"
        if not (path / "report.json").exists():
            self.skipTest("Failed clearance run not installed")
        report = read(path / "report.json")
        self.assertFalse(report["accepted"])
        self.assertEqual(report["clearance_review"]["modes"]["bodies"]["violations"]["holeClearance"], 4)
        self.assertFalse((path / "tracks.json").exists())


if __name__ == "__main__":
    unittest.main()
