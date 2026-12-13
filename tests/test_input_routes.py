"""Power distribution on mixed-contact inputs and coexistence with differential launches."""

import unittest
from dataclasses import replace

import numpy as np
from test_fanout_escape import pin
from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_outer_routes import part
from test_route_pairs import Z
from test_signal_maze import blank

from bench.audit_pair_trial import check_connector_widths, verify
from bench.withhold_pairs import connector_rules, select_routable, terminal_rules
from free_router import feed_routes, input_routes, plane_access, signal_maze
from free_router.io_easyeda import load_workdir
from free_router.model import Comp, Seg
from free_router.route_pairs import _check_copper

OUT = RUNS / "vl822-input-20261212"


def power():
    b = replace(blank(), outline=(-280, -220, 280, 220), planes={"GND": ["Inner1"]})
    name = "VBUS_BOARD"
    pads = [
        pin("J7", i + 1, name, side, x, y, 8)
        for i, (x, y, side) in enumerate([(-33, 120, "Top"), (33, 120, "Top"), (33, 149, "*"), (-33, 149, "*")])
    ]
    b.comps["J7"] = Comp("J7", "CONN", 0, 130, 0, (-45, 110, 45, 159), pads)
    for i, x, side in ((1, -130, "Top"), (2, 130, "Bottom")):
        part(b, f"U{i}", x, -90, [name, "A", "B", "C", "D"], side)
        part(b, f"C{i}", 0.65 * x, -90, [name, "GND"], side)
    b.source["spec"] = {
        "min_width": 5,
        "net_rules": {
            name: dict(
                width=16, clearance=6, connector_escape_widths={"J7.1": 7, "J7.2": 7, "J7.3": 10, "J7.4": 10}
            )
        },
        "analysis": {"decap_owner": {"C1": "U1.1", "C2": "U2.1"}},
    }
    return b, name


class TestInputRouting(unittest.TestCase):
    def test_plane_does_not_connect_diagonal_or_isolated_pixels(self):
        mask = np.array([[1, 1, 0, 0], [1, 0, 0, 1], [0, 1, 1, 0]], dtype=bool)
        region, stats = plane_access._largest(mask)
        self.assertEqual(stats, dict(regions=3, main_cells=3, other_cells=3))
        self.assertFalse(region[-1].any())
        mask[1, 1] = True
        self.assertEqual(plane_access._largest(mask)[1]["main_cells"], 6)
        with self.assertRaises(ValueError):
            plane_access._largest(np.zeros_like(mask))

    def test_plane_window_splits_contact_sites(self):
        from free_router.model import Via

        b = blank()
        b.vias = [Via("GND", x, 0, 18, 8) for x in (-90, 90)]

        def box(a, b):
            return ((a, -100, b, 100), [(a, -100), (b, -100), (b, 100), (a, 100)])

        def check(windows):
            return plane_access._layer(b, "GND", "Inner1", box(-200, 200), windows, 2, 6)

        self.assertFalse(check([])["unreached"])
        self.assertEqual(len(check([box(0, 10)])["unreached"]), 1)

    def test_design_rules_without_directions(self):
        b, n = power()
        floor = {
            "net_rules": {n: {"width": 16}},
            "prewires": {
                "wires": [
                    dict(net=n, points=[[-33, 120], [-33, 149]], width=7),
                    dict(net=n, points=[[33, 149], [33, 128]], width=10),
                    dict(net=n, points=[[-130, -90], [-84.5, -90]], width=8),
                ]
            },
        }
        self.assertEqual(
            connector_rules(b, floor)["net_rules"][n],
            {"width": 16, "connector_escape_widths": {"J7.1": 7, "J7.3": 10}},
        )
        self.assertNotIn("connector_escape_widths", floor["net_rules"][n])
        floor["prewires"]["wires"].append(dict(net=n, points=[[-33, 149], [-33, 120]], width=9))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            connector_rules(b, floor)

    def test_full_input_no_existing_tracks(self):
        b, n = power()
        plan = input_routes.infer(b, {n}, ())
        self.assertEqual(plan[n]["contacts"], {"J7.1": "J7.4", "J7.2": "J7.3"})
        report = dict(signal_searches=[])
        a, g = input_routes.prepare(b, plan, b.comps, Z, (18, 8), 2, 20000, report)
        local = input_routes.reserve(a, plan, g, Z, (18, 8), 20000)
        y, rows = input_routes.complete(local, plan, g, Z, (18, 8), 2, 20000, _check_copper)
        self.assertFalse(b.segs or b.vias)
        self.assertEqual(len(rows[0]["paths"]), 28)
        self.assertTrue(all(s.layer != "Inner1" for s in y.segs))
        spec = b.source["spec"]["net_rules"][n]
        self.assertEqual(len(check_connector_widths(y, n, y.segs, spec)), 4)
        for lines in (
            [s for s in y.segs if s.w != 7],
            y.segs + [Seg(n, "Top", 100, 110, 120, 110, 10)],
            [replace(s, y2=s.y2 - 3) if s.w == 10 else s for s in y.segs],
        ):
            with self.assertRaises(ValueError):
                check_connector_widths(y, n, lines, spec)
        again, _ = input_routes.complete(local, plan, g, Z, (18, 8), 2, 20000, _check_copper)
        self.assertEqual(y.segs, again.segs)
        self.assertEqual(y.vias, again.vias)

    def test_reject_locked_ambiguous_or_unassigned(self):
        b, n = power()
        self.assertFalse(input_routes.infer(b, {n}, {n}))
        self.assertFalse(input_routes.infer(replace(b, segs=[Seg(n, "Top", -5, 0, 5, 0, 16)]), {n}, ()))
        with self.assertRaisesRegex(ValueError, "requires vias"):
            input_routes.prepare(b, input_routes.infer(b, {n}, ()), b.comps, Z, None, 0, 20000, {})
        spec = b.source["spec"]
        spec["prewires"] = {"wires": [{"net": n}]}
        self.assertFalse(input_routes.infer(b, {n}, ()))
        del spec["prewires"]
        widths = spec["net_rules"][n]["connector_escape_widths"]
        for width in [4, 17, True, float("nan")]:
            widths["J7.1"] = width
            self.assertFalse(input_routes.infer(b, {n}, ()))
        widths["J7.1"] = 7
        spec["analysis"]["decap_owner"]["C1"] = "U2.1"
        self.assertFalse(input_routes.infer(b, {n}, ()))

    def test_bias_path_is_a_temporary_obstacle(self):
        b = blank()
        part(b, "U6", -90, -50, ["ID", "A", "B", "C", "D"])
        part(b, "R8", 90, -50, ["ID", "VCC"])
        for rails, count in [({"OTHER"}, 0), ({"VCC"}, 1)]:
            rows = []
            reserved = signal_maze.reserve_bias_paths(b, b.comps, {"ID"}, rails, 400, rows)
            self.assertEqual(len(rows), count)
            self.assertEqual(len(reserved.source["keepouts"]), count)
            self.assertFalse(reserved.segs or b.source.get("keepouts"))

    def test_switched_supply_protects_only_the_same_face(self):
        b = blank()
        part(b, "U4", -110, -40, ["VBUS_LOAD", "IN", "PG"], "Bottom")
        part(b, "C7", 80, -40, ["VBUS_LOAD", "GND"], "Bottom")
        part(b, "C8", 100, 40, ["VBUS_LOAD", "GND"])
        top = {"VBUS_LOAD": dict(driver="U4.1", caps=["C7.1", "C8.1"])}
        logs = []
        reserved = feed_routes.reserve_bridges(b, top, b.comps, logs)
        self.assertEqual(len(logs), 1)
        self.assertEqual({a["layer"] for a in reserved.source["keepouts"]}, {"Bottom"})
        self.assertFalse(b.source.get("keepouts") or b.segs)


@unittest.skipUnless((OUT / "input-103" / "withheld.json").exists(), "Local input fixture not installed")
class TestInputBoard(unittest.TestCase):
    def test_no_implicit_neckdowns(self):
        original = load_workdir(CASE / "junctionverified-audit")
        spec = terminal_rules(original, original.source["spec"])

        def choose(floor):
            return select_routable(replace(original, source=dict(original.source, spec=floor)), True)

        before = choose(spec)
        after = choose(connector_rules(original, spec))
        self.assertEqual(after - before, {"VBUS_5V"})
        self.assertEqual(after, set(read(OUT / "input-103" / "withheld.json")["nets"]))
        self.assertEqual(set(original.nets()) - after, {"GND"})

    def check(self, tag, source):
        path = OUT / ("route-" + tag)
        result = verify(
            CASE / "junctionverified-audit",
            OUT / ("input-" + source),
            path,
            path / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
            plane_cells=(2, 1),
        )
        self.assertEqual((result["omitted"], result["input_groups"]), (103, 207))
        self.assertEqual(len(result["ordinary_paths"]), 1137)
        self.assertFalse(result["explicit_contacts"]["non_plane_splits"])
        self.assertFalse(
            result["issues"] or result["board_uncoupled_mid_mm"] or any(result["connectivity"].values())
        )
        self.assertLess(result["branch_max_skew_mm"], 1)
        self.assertLess(result["max_skew_mm"], 0.025)
        self.assertEqual({(v.d, v.drill) for v in load_workdir(path).vias}, {(18, 8)})
        inlet = result["constrained_nets"]["VBUS_5V"]
        self.assertEqual(len(inlet["bypasses"]), 12)
        self.assertEqual(inlet["widths_mil"], [10, 20, 30])
        self.assertEqual(len(inlet["pin_escapes"]), 4)
        self.assertTrue(read(path / "report.json")["bias_reservations"])
        self.assertTrue(all(layer["model_connected"] for layer in result["plane_access"]["GND"]))
        self.assertFalse(result["freerouting"]["bodies"]["violations"])
        for mode in result["freerouting"].values():
            self.assertEqual(len(mode["unconnected"]), 1)
            self.assertIn("[GND]", mode["unconnected"][0])
        return result

    @unittest.skipUnless((OUT / "audit-bias.json").exists(), "Missing original replay")
    def test_original(self):
        self.assertFalse(self.check("bias", "103")["placements"])

    @unittest.skipUnless((OUT / "audit-linked.json").exists(), "Missing linked replay")
    def test_link_shortens_the_tree(self):
        out = self.check("linked", "103")
        (link,) = out["constrained_nets"]["VBUS_5V"]["links"]
        self.assertGreater(link["before_mm"] - link["after_mm"], 100)
        initial = read(OUT / "audit-bias.json")

        def lengths(result):
            return {
                frozenset(p["terminals"]): p["after_mm"]
                for p in result["ordinary_paths"]
                if p["net"] == "VBUS_5V"
            }

        old, new = map(lengths, (initial, out))
        self.assertEqual(old.keys(), new.keys())
        self.assertEqual(len(new), 406)
        self.assertTrue(all(new[k] <= d + 1e-6 for k, d in old.items()))
        self.assertGreaterEqual(sum(new[k] < d - 1e-6 for k, d in old.items()), 80)

    @unittest.skipUnless((OUT / "audit-linked-shift.json").exists(), "Missing shifted replay")
    def test_offset(self):
        self.assertEqual(
            {m["ref"] for m in self.check("linked-shift", "shift")["placements"]}, {"CTX9", "CTX10"}
        )
        trial = read(OUT / "route-linked-shift" / "report.json")["attempts"][-1]
        self.assertEqual(trial["placement"]["conflict_chain"]["via_pair"], "DP16")
        self.assertEqual(trial["deferred"], ["DP8"])


if __name__ == "__main__":
    unittest.main()
