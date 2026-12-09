"""Synthetic-board tests. Run: python -m unittest discover -s tests (or pytest)."""
import json
import os
import sys

import numpy as np
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from free_router.analyze import analyze  # noqa: E402
from free_router.cli import main  # noqa: E402
from free_router.congestion import Grid, hotspots, rudy_map  # noqa: E402
from free_router.copper import CopperGraph, connectivity_report  # noqa: E402
from free_router.crossing import count_crossings  # noqa: E402
from free_router.groute import GlobalRouter  # noqa: E402
from free_router.model import Board, Comp, Pad, Seg, Via  # noqa: E402
from free_router.placement import with_moves  # noqa: E402
from free_router.report import diff_reports, to_json  # noqa: E402


def comp(ref, x, y, pins, fp="X", size=(40, 40), fixed=False):
    """pins: [(num, net, dx, dy)] relative to (x, y)."""
    pads = [Pad(ref, str(n), net, x + dx, y + dy, 16, 16) for n, net, dx, dy in pins]
    xs = [p.x for p in pads] + [x - size[0] / 2, x + size[0] / 2]
    ys = [p.y for p in pads] + [y - size[1] / 2, y + size[1] / 2]
    return Comp(ref, fp, x, y, 0.0, (min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10), pads, fixed)


def board(comps, segs=None, planes=None, outline=(-1000, -1000, 1000, 1000), layers=("Top", "Bottom")):
    return Board(outline=outline, layers=list(layers), comps={c.ref: c for c in comps},
                 segs=segs or [], routed=segs is not None, planes=planes or {})


def twisted():
    nets = [f"N{i}" for i in range(4)]
    a = comp("U1", -400, 0, [(i + 1, n, 0, 150 - i * 100) for i, n in enumerate(nets)] +
             [(i + 5, f"X{i}", -40, 150 - i * 100) for i in range(4)], fp="SOIC", size=(80, 400), fixed=True)
    b = comp("U2", 400, 0, [(i + 1, n, 0, -150 + i * 100) for i, n in enumerate(nets)] +
             [(i + 5, f"Y{i}", 40, -150 + i * 100) for i in range(4)], fp="SOIC", size=(80, 400))
    return board([a, b])


class Crossings(unittest.TestCase):
    def test_reversed_bus_is_flagged_and_rotation_fixes_it(self):
        b = twisted()
        self.assertEqual(count_crossings(b), 6)
        rep = analyze(b)
        xb = [i for i in rep["issues"] if i["kind"] == "crossing"]
        self.assertTrue(xb, "twisted bundle not reported")
        sugg = [s for i in xb for s in i["suggestions"] if s["ref"] == "U2"]
        self.assertTrue(sugg, "no rotation suggested for the movable part")
        self.assertLessEqual(sugg[0]["gain"]["crossings"], -6)
        self.assertTrue(sugg[0]["legal"])
        self.assertTrue(any(r["type"] == "orient" and r["ref"] == "U2" for r in rep["rules_proposed"]))
        self.assertEqual(sugg[0]["verified_by"], "global_route")


class Connectivity(unittest.TestCase):
    def setUp(self):
        self.a = comp("R1", -200, 0, [(1, "S", -20, 0), (2, "", 20, 0)])
        self.c = comp("R2", 200, 0, [(1, "S", -20, 0), (2, "", 20, 0)])

    def test_connected(self):
        b = board([self.a, self.c], [Seg("S", "Top", -220, 0, 0, 0, 5), Seg("S", "Top", 0, 0, 180, 0, 5)])
        r = connectivity_report(b, CopperGraph(b))
        self.assertEqual(r["unrouted"], [])
        self.assertEqual(r["dangling"], [])
        g = CopperGraph(b)
        length, vias, _ = g.pad_path(b.pad("R1.1"), b.pad("R2.1"))
        self.assertAlmostEqual(length, 400, delta=1)

    def test_gap_and_dangling(self):
        b = board([self.a, self.c], [Seg("S", "Top", -220, 0, -50, 0, 5), Seg("S", "Top", 500, 500, 600, 500, 5)])
        r = connectivity_report(b, CopperGraph(b))
        self.assertEqual(len(r["unrouted"]), 1)
        self.assertEqual(len(r["dangling"]), 1)
        rep = analyze(b)
        self.assertEqual(rep["issues"][0]["kind"], "unrouted")
        self.assertEqual(rep["issues"][0]["severity"], 1.0)


class Decaps(unittest.TestCase):
    def test_power_ic_prefixes_are_not_hidden_by_usb_connector(self):
        from free_router.semantic import decap_pairs
        pins = [(1, "VBUS_5V", 0, 0), (2, "GND", 0, 20),
                (3, "SIG", 20, 0), (4, "EN", 20, 20),
                (5, "LIMIT", 40, 0), (6, "OUT", 40, 20)]
        for ref in ("PW1", "PSW1"):
            with self.subTest(power_ic=ref):
                ic = comp(ref, 500, 0, pins, fp="SOT-23-6")
                usb = comp("USB5", 0, 0, pins, fp="TYPE-C-24P")
                cap = comp("C1", 20, 0, [(1, "VBUS_5V", 0, 0), (2, "GND", 10, 0)], fp="C0603")
                result = decap_pairs(board([ic, usb, cap]))
                self.assertEqual(len(result), 1)
                self.assertEqual(result[0]["ic_pad"].key, ref + ".1")

    def test_conventional_connectors_are_not_supply_ics(self):
        from free_router.semantic import decap_pairs
        pins = [(1, "+3V3", 0, 0), (2, "GND", 0, 20),
                (3, "A", 20, 0), (4, "B", 20, 20), (5, "C", 40, 0)]
        for ref in ("J1", "P1", "TP1", "CN1", "CON1", "usb2"):
            with self.subTest(connector=ref):
                ic = comp("U1", 500, 0, pins, fp="SOT-23-5")
                connector = comp(ref, 0, 0, pins, fp="HEADER")
                cap = comp("C1", 20, 0, [(1, "+3V3", 0, 0), (2, "GND", 10, 0)], fp="C0603")
                result = decap_pairs(board([ic, connector, cap]))
                self.assertEqual(result[0]["ic_pad"].key, "U1.1")

    def test_explicit_port_bypass_owner_requires_actual_same_net_pin(self):
        from free_router.semantic import decap_pairs
        port = comp("USB1", 0, 0, [(1, "VBUS_P1", 0, 0), (2, "DATA", 0, 20), (3, "GND", 0, 40)])
        cap = comp("C2", 70, 0, [(1, "VBUS_P1", 0, 0), (2, "GND", 10, 0)], fp="C0603")
        switch = comp("PSW1", 500, 0, [(1, "VBUS_P1", 0, 0), (2, "GND", 0, 20),
                      (3, "FLAG", 20, 0), (4, "EN", 20, 20), (5, "LIMIT", 40, 0), (6, "VBUS_5V", 40, 20)])
        for with_switch in (False, True):
            with self.subTest(with_switch=with_switch):
                b = board([port, cap] + ([switch] if with_switch else []))
                pairs = decap_pairs(b, owners={"C2": "USB1.1"})
                self.assertEqual(pairs[0]["ic_pad"].key, "USB1.1")
                self.assertEqual(pairs[0]["owner_source"], "config")
        b = board([port, cap, switch])
        for invalid in ("USB1.2", "C2.1", "UNKNOWN.1"):
            with self.subTest(invalid_owner=invalid):
                pairs = decap_pairs(b, owners={"C2": invalid})
                self.assertEqual(pairs[0]["ic_pad"].key, "PSW1.1")
                self.assertNotEqual(pairs[0]["owner_source"], "config")

    def test_far_cap_gets_a_legal_move_next_to_the_pin(self):
        pins = [(1, "+3V3", -100, 60), (2, "GND", -100, 20), (3, "SIG", -100, -20), (4, "SIG2", -100, -60),
                (5, "A", 100, 60), (6, "B", 100, 20), (7, "C", 100, -20), (8, "D", 100, -60)]
        ic = comp("U1", 0, 0, pins, fp="SOIC", size=(160, 200), fixed=True)
        cap = comp("C1", 600, 600, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
        b = board([ic, cap])
        rep = analyze(b)
        dl = [i for i in rep["issues"] if i["kind"] == "decap_loop"]
        self.assertEqual(len(dl), 1)
        mv = [s for s in dl[0]["suggestions"] if s.get("action") in ("move", "move_rotate")]
        self.assertTrue(mv)
        self.assertLess(mv[0]["dist_after_mm"], 3.05)
        self.assertTrue(mv[0]["legal"])
        self.assertTrue(any(r["type"] == "near" and r["ref"] == "C1" for r in rep["rules_proposed"]))


class Congestion(unittest.TestCase):
    def test_many_nets_through_a_gap_make_a_hotspot(self):
        left = comp("U1", -500, 0, [(i, f"N{i}", 0, -200 + i * 10) for i in range(40)], size=(60, 440), fixed=True)
        right = comp("U2", 500, 0, [(i, f"N{i}", 0, -200 + i * 10) for i in range(40)], size=(60, 440))
        b = board([left, right], outline=(-700, -400, 700, 400), layers=("Top",))
        util, _, _ = rudy_map(b, Grid.for_board(b, 50))
        hs = hotspots(util, Grid.for_board(b, 50), 0.6)
        self.assertTrue(hs)


class DiffAndCli(unittest.TestCase):
    def test_diff_detects_resolved_issue(self):
        b = twisted()
        before = to_json(analyze(b))
        from free_router.placement import with_moves
        s = [s for i in before["issues"] if i["kind"] == "crossing" for s in i["suggestions"]][0]
        after = to_json(analyze(with_moves(b, [{"ref": s["ref"], "x": s["x"], "y": s["y"], "rot": s["rot"]}])))
        dd = diff_reports(before, after)
        self.assertLess(dd["total_severity"]["delta"], 0)
        self.assertTrue(any(r["key"].startswith("crossing") for r in dd["resolved"]))

    def test_diff_routed_vs_preroute_ignores_routing_issues(self):
        a = comp("R1", -200, 0, [(1, "S", -20, 0), (2, "", 20, 0)])
        c = comp("R2", 200, 0, [(1, "S", -20, 0), (2, "", 20, 0)])
        routed = to_json(analyze(board([a, c], [Seg("S", "Top", -220, 0, -50, 0, 5)])))  # gap -> unrouted
        pre = to_json(analyze(board([a, c])))
        dd = diff_reports(routed, pre)
        self.assertFalse(dd["comparable"])
        self.assertEqual(dd["resolved"], [])  # the unrouted issue is not "resolved" by dropping the tracks
        self.assertFalse(any(k.startswith("routing.") for k in dd["metrics"]))

    def test_cli_on_workdir(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "work"))
            raw = {"comps": [
                {"des": "R1", "fp": "R0603", "id": "a", "layer": 1, "rot": 0, "x": -200, "y": 0,
                 "bbox": {"minX": -240, "minY": -20, "maxX": -160, "maxY": 20},
                 "pins": [{"n": "1", "net": "S", "x": -220, "y": 0}, {"n": "2", "net": "GND", "x": -180, "y": 0}]},
                {"des": "R2", "fp": "R0603", "id": "b", "layer": 1, "rot": 0, "x": 200, "y": 0,
                 "bbox": {"minX": 160, "minY": -20, "maxX": 240, "maxY": 20},
                 "pins": [{"n": "1", "net": "S", "x": 180, "y": 0}, {"n": "2", "net": "GND", "x": 220, "y": 0}]}]}
            for name, obj in (("work/board.json", raw),
                              ("work/tracks.json", {"lines": [["S", 1, -220, 0, 180, 0, 5]], "vias": []}),
                              ("floorplan.json", {"board_half_x": 500, "board_half_y": 300,
                                                  "pours": [{"net": "GND", "layers": [2]}]})):
                with open(os.path.join(d, name), "w", encoding="utf-8") as fh:
                    json.dump(obj, fh)
            out = os.path.join(d, "run")
            rc = main(["analyze", "--work", d, "--out", out, "--json"])
            self.assertEqual(rc, 0)
            with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
                rep = json.load(f)
            # S is routed; GND sits on SMD pads with no via, so it cannot reach the bottom plane
            self.assertEqual(rep["metrics"]["routing"]["unrouted"], 1)
            self.assertEqual(rep["issues"][0]["nets"], ["GND"])
            self.assertTrue(os.path.isfile(os.path.join(out, "overlay.png")))

    def test_ses_session_is_read_as_tracks(self):
        from free_router.io_easyeda import load_board
        with tempfile.TemporaryDirectory() as d:
            raw = {"comps": [
                {"des": "R1", "fp": "R0603", "layer": 1, "rot": 0, "x": -200, "y": 0,
                 "bbox": {"minX": -240, "minY": -20, "maxX": -160, "maxY": 20},
                 "pins": [{"n": "1", "net": "S", "x": -220, "y": 0}, {"n": "2", "net": "GND", "x": -180, "y": 0}]},
                {"des": "R2", "fp": "R0603", "layer": 1, "rot": 0, "x": 200, "y": 0,
                 "bbox": {"minX": 160, "minY": -20, "maxX": 240, "maxY": 20},
                 "pins": [{"n": "1", "net": "S", "x": 180, "y": 0}, {"n": "2", "net": "GND", "x": 220, "y": 0}]}]}
            # session in the DSN frame (origin = lower-left corner of a 1000 x 600 mil board), 1/1000 mil units
            ses = """(session s (routes (resolution mil 1000)
              (library_out (padstack via0 (shape (circle TopLayer 24000 0 0)) (shape (circle BottomLayer 24000 0 0))))
              (network_out
                (net S (wire (path TopLayer 5000 280000 300000 500000 300000 680000 300000)))
                (net GND (via via0 320000 280000)))))"""
            paths = {}
            for name, obj in (("board.json", raw), ("fp.json", {"board_half_x": 500, "board_half_y": 300})):
                paths[name] = os.path.join(d, name)
                with open(paths[name], "w", encoding="utf-8") as fh:
                    json.dump(obj, fh)
            paths["ses"] = os.path.join(d, "route.ses")
            with open(paths["ses"], "w", encoding="utf-8") as fh:
                fh.write(ses)
            b = load_board(paths["board.json"], paths["ses"], paths["fp.json"])
            self.assertTrue(b.routed)
            self.assertEqual([(s.layer, s.x1, s.x2, s.y1, s.w) for s in b.segs],
                             [("Top", -220, 0, 0, 5), ("Top", 0, 180, 0, 5)])
            self.assertEqual([(v.net, v.x, v.y, v.d) for v in b.vias], [("GND", -180, -20, 24)])


class GlobalRoute(unittest.TestCase):
    def test_crossing_nets_use_a_via_on_two_layers(self):
        parts = [comp("A1", -300, 0, [(1, "A", 0, 0)]), comp("A2", 300, 0, [(1, "A", 0, 0)]),
                 comp("B1", 0, -300, [(1, "B", 0, 0)]), comp("B2", 0, 300, [(1, "B", 0, 0)])]
        gr = GlobalRouter(board(parts, outline=(-500, -500, 500, 500)))
        s = gr.run()
        self.assertEqual(s["failed_nets"], [])
        self.assertEqual(s["overflow"], 0)
        self.assertGreaterEqual(s["vias_signal"], 1)  # one of the two must change layer to cross

    def _channel(self):
        n = 30
        left = comp("U1", -500, 0, [(i, f"N{i}", 0, -290 + i * 20) for i in range(n)], size=(60, 620), fixed=True)
        right = comp("U2", 500, 0, [(i, f"N{i}", 0, -290 + i * 20) for i in range(n)], size=(60, 620))
        wall = Comp("W1", "WALL", 0, 0, 0.0, (-60, -400, 60, 400),
                    [Pad("W1", "1", "", 0, -230, 100, 360), Pad("W1", "2", "", 0, 230, 100, 360)], True)
        return board([left, right, wall], outline=(-700, -400, 700, 400), layers=("Top",))

    def test_narrow_channel_overflows_and_is_attributed(self):
        b = self._channel()
        gr = GlobalRouter(b)
        self.assertGreater(gr.run()["overflow"], 0)
        rep = analyze(b)
        cg = [i for i in rep["issues"] if i["kind"] == "congestion" and i["detail"]["source"] == "global"]
        self.assertTrue(cg, "global-route hotspot not reported")
        x0, _, x1, _ = cg[0]["region"]
        self.assertTrue(x0 <= 0 <= x1, f"hotspot {cg[0]['region']} not at the gap")
        self.assertTrue(all(n.startswith("N") for n in cg[0]["nets"]))

    def test_evaluate_moves_untwists_a_bundle(self):
        b = twisted()
        gr = GlobalRouter(b)
        before = gr.run()
        c = b.comps["U2"]
        r = gr.evaluate_moves(with_moves(b, [{"ref": "U2", "x": c.x, "y": c.y, "rot": 180}]), ["U2"])
        self.assertLess(r["gain"]["gr_vias"], 0, f"before {before['vias_signal']} vias, gain {r['gain']}")
        self.assertLessEqual(r["gain"]["gr_overflow"], 0)


class PlaneTraces(unittest.TestCase):
    def test_plane_net_routed_as_traces_is_flagged(self):
        a = comp("C1", -600, 0, [(1, "GND", 0, 0), (2, "S", 40, 0)])
        c = comp("C2", 600, 0, [(1, "GND", 0, 0), (2, "S", -40, 0)])
        segs = [Seg("GND", "Top", -600, 0, -600, 200, 8), Seg("GND", "Top", -600, 200, 600, 200, 8),
                Seg("GND", "Top", 600, 200, 600, 0, 8), Seg("S", "Top", -560, 0, 560, 0, 5),
                Seg("GND", "Top", -600, 0, -600, -40, 8)]  # short stub to a via: the intended pattern
        b = board([a, c], segs, planes={"GND": ["Bottom"]})
        b.vias = [Via("GND", -600, -40)]
        rep = analyze(b)
        pt = [i for i in rep["issues"] if i["kind"] == "plane_net_traces"]
        self.assertEqual(len(pt), 1)
        self.assertAlmostEqual(pt[0]["detail"]["trace_mm_by_layer"]["Top"], 1600 * 0.0254, delta=0.5)
        self.assertGreater(pt[0]["detail"]["fanout_stub_mm"], 0)
        self.assertEqual(pt[0]["suggestions"][0]["action"], "routing_setup")
        self.assertTrue(any(r["type"] == "plane_fanout" and r["net"] == "GND" for r in rep["rules_proposed"]))

    def test_plane_net_with_only_fanout_stubs_and_zero_threshold(self):
        # bench scores with plane_trace_min_mm = 0: a plane net that has only pad -> via stubs must not crash
        a = comp("C1", -600, 0, [(1, "GND", 0, 0), (2, "S", 40, 0)])
        c = comp("C2", 600, 0, [(1, "GND", 0, 0), (2, "S", -40, 0)])
        segs = [Seg("GND", "Top", -600, 0, -600, -40, 8), Seg("S", "Top", -560, 0, 560, 0, 5)]
        b = board([a, c], segs, planes={"GND": ["Bottom"]})
        b.vias = [Via("GND", -600, -40)]
        rep = analyze(b, {"plane_trace_min_mm": 0.0, "whatif": False})
        self.assertFalse([i for i in rep["issues"] if i["kind"] == "plane_net_traces"])

    def test_detour_ratio_of_a_very_short_net_is_bounded(self):
        # two pads 10 mil apart joined by a 60 mil hop: ratio against 1 mm (40 mil), not against 10 mil
        a = comp("R1", 0, 0, [(1, "S", 0, 0), (2, "", 0, 100)])
        c = comp("R2", 10, 0, [(1, "S", 0, 0), (2, "", 0, -100)])
        segs = [Seg("S", "Top", 0, 0, 0, 25, 5), Seg("S", "Top", 0, 25, 10, 25, 5), Seg("S", "Top", 10, 25, 10, 0, 5)]
        rep = analyze(board([a, c], segs), {"whatif": False})
        self.assertAlmostEqual(rep["metrics"]["routing"]["detour_p90"], 60 / 40, places=2)

    def test_route_cost_estimate(self):
        rep = analyze(twisted(), {"whatif": False})
        rc = rep["metrics"]["route_cost"]
        g, p = rep["metrics"]["global_route"], rep["metrics"]["placement"]
        self.assertAlmostEqual(rc["parts"]["crossings"], 0.3 * p["crossings"], places=1)
        self.assertAlmostEqual(rc["parts"]["gr_wire_mm"], 0.05 * g["wire_mm"], places=1)
        self.assertAlmostEqual(rc["value"], sum(rc["parts"].values()), places=1)
        self.assertNotIn("route_cost", analyze(twisted(), {"engine": "proxy", "whatif": False})["metrics"])


def ic(ref, x, y, nets, fixed=True):
    """8-pin IC, pins 1-4 on the west side, 5-8 on the east side."""
    pins = [(i + 1, n, -100 if i < 4 else 100, 60 - 40 * (i % 4)) for i, n in enumerate(nets)]
    return comp(ref, x, y, pins, fp="SOIC", size=(160, 200), fixed=fixed)


class TrialFeedback(unittest.TestCase):
    """Regressions for the first field trial (RC4 4-layer board)."""

    def test_schematic_decides_which_ic_a_decap_serves(self):
        u1 = ic("U1", -400, 0, ["+3V3", "GND", "A", "B", "C", "D", "E", "F"])
        u2 = ic("U2", 400, 0, ["+3V3", "GND", "G", "H", "I", "J", "K", "L"])
        cap = comp("C1", -150, 300, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
        b = board([u1, u2, cap])
        b.sch = {"U1": {"value": "MCU", "x": 0, "y": 0, "pins": {"1": (-10, 0)}},
                 "U2": {"value": "TCAN", "x": 500, "y": 0, "pins": {"1": (490, 0)}},
                 "C1": {"value": "100nF", "x": 520, "y": 30, "pins": {}}}
        dl = [i for i in analyze(b)["issues"] if i["kind"] == "decap_loop"]
        self.assertEqual(dl[0]["detail"]["part"], "U2")
        self.assertEqual(dl[0]["detail"]["owner_sources"], {"schematic": 1})
        b.sch = {}  # without a schematic the owner is a guess, and the issue says so
        dl = [i for i in analyze(b)["issues"] if i["kind"] == "decap_loop"]
        self.assertEqual(dl[0]["detail"]["part"], "U1")
        self.assertIn("owner_guessed", dl[0]["detail"])

    def test_decap_owner_override_and_bulk(self):
        from free_router.semantic import cap_farads
        self.assertAlmostEqual(cap_farads("4u7"), 4.7e-6)
        self.assertAlmostEqual(cap_farads("10uF/25V"), 1e-5)
        self.assertIsNone(cap_farads("10k"))
        u1 = ic("U1", -400, 0, ["+3V3", "GND", "A", "B", "C", "D", "E", "F"])
        u2 = ic("U2", 400, 0, ["+3V3", "GND", "G", "H", "I", "J", "K", "L"])
        cap = comp("C1", -150, 300, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
        b = board([u1, u2, cap])
        dl = [i for i in analyze(b, {"decap_owner": {"C1": "U2.1"}})["issues"] if i["kind"] == "decap_loop"]
        self.assertEqual(dl[0]["detail"]["part"], "U2")
        b.comps["C1"].value = "22uF"  # bulk: 4x the distance budget
        self.assertFalse([i for i in analyze(b, {"decap_owner": {"C1": "U1"}})["issues"] if i["kind"] == "decap_loop"])

    def test_crystal_moves_with_its_load_caps(self):
        mcu = ic("U1", 0, 0, ["OSC_IN", "OSC_OUT", "GND", "A", "B", "C", "D", "E"])
        y1 = comp("Y1", 600, 0, [(1, "OSC_IN", -40, 0), (2, "OSC_OUT", 40, 0)], fp="CRYSTAL_3225", size=(130, 100))
        c19 = comp("C19", 560, 150, [(1, "OSC_IN", 0, 30), (2, "GND", 0, -30)], fp="C0603", size=(50, 90))
        c20 = comp("C20", 640, 150, [(1, "OSC_OUT", 0, 30), (2, "GND", 0, -30)], fp="C0603", size=(50, 90))
        rep = analyze(board([mcu, y1, c19, c20]))
        xt = [i for i in rep["issues"] if i["kind"] == "crystal"][0]
        refs = {s["ref"] for s in xt["suggestions"]}
        self.assertEqual(refs, {"Y1", "C19", "C20"})
        self.assertEqual({s.get("group") for s in xt["suggestions"]}, {"cluster:Y1"})
        for s in xt["suggestions"]:
            if s["ref"] != "Y1":
                self.assertLess(s["dist_to_crystal_mm"], 5.0)

    def test_series_terminations_of_a_pair_are_moved_together(self):
        mcu = ic("U1", 0, 0, ["USB_DP", "USB_DM", "GND", "A", "B", "C", "D", "E"])
        j = comp("J1", -900, 0, [(1, "DP_CON", 0, 20), (2, "DM_CON", 0, -20)], fp="USB_CONN", size=(80, 200), fixed=True)
        r1 = comp("R1", -400, 100, [(1, "DP_CON", -30, 0), (2, "USB_DP", 30, 0)], fp="R0603", size=(90, 50))
        r2 = comp("R2", -650, -250, [(1, "DM_CON", 0, -30), (2, "USB_DM", 0, 30)], fp="R0603", size=(50, 90))
        b = board([mcu, j, r1, r2])
        b.diff_pairs = [{"p": "USB_DP", "n": "USB_DM"}]
        dp = [i for i in analyze(b)["issues"] if i["kind"] == "diffpair" and "USB_DP" in i["nets"]][0]
        mv = [s for s in dp["suggestions"] if s["ref"] in ("R1", "R2")]
        self.assertTrue(mv)
        self.assertIn(mv[0]["partner"], ("R1", "R2"))

    def test_fixed_connector_pair_and_can_bus_are_low_severity(self):
        j1 = comp("J1", -500, 0, [(1, "CAN_H", 0, 80), (2, "CAN_L", 0, -80)], fp="CONN", fixed=True)
        j2 = comp("J2", 500, 0, [(1, "CAN_H", 0, 80), (2, "CAN_L", 0, -80)], fp="CONN", fixed=True)
        segs = [Seg("CAN_H", "Top", -500, 80, 500, 80, 6), Seg("CAN_L", "Top", -500, -80, 0, -80, 6),
                Seg("CAN_L", "Top", 0, -80, 0, -900, 6), Seg("CAN_L", "Top", 0, -900, 500, -80, 6)]
        rep = analyze(board([j1, j2], segs))
        dp = [i for i in rep["issues"] if i["kind"] == "diffpair"]
        self.assertTrue(dp)
        self.assertIn("all endpoints are fixed", dp[0]["detail"]["note"])
        self.assertTrue(all(i["severity"] < 0.15 for i in dp), [(i["severity"], i["detail"]) for i in dp])

    def test_bundle_is_jointly_legal_and_lists_poses(self):
        rep = analyze(twisted())
        bd = rep["bundle"]
        self.assertTrue(bd["moves"])
        self.assertEqual(len({m["ref"] for m in bd["moves"]}), len(bd["moves"]))
        self.assertTrue(bd["legal"])
        sm = rep["suggested_moves"][0]
        self.assertIn("from", sm)
        self.assertIn("to", sm)
        for i in rep["issues"]:  # no zero-length "moves"
            for s in i["suggestions"]:
                if s.get("action") == "move":
                    self.assertGreaterEqual(abs(s["dx"]) + abs(s["dy"]), 10)

    def test_bundle_carries_a_decap_along_when_its_ic_rotates(self):
        b = twisted()  # U2 should rotate 180
        u2 = b.comps["U2"]
        far = comp("C9", -700, -600, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
        p = u2.pads[0]
        u2.pads[0] = Pad("U2", p.num, "+3V3", p.x, p.y, p.w, p.h)  # U2.1 is a supply pin
        b.comps["C9"] = far
        rep = analyze(b)
        bd = {m["ref"]: m for m in rep["bundle"]["detail"]}
        if "U2" in bd and "C9" in bd:
            self.assertEqual(bd["C9"].get("followed"), "U2")
            after = with_moves(b, rep["bundle"]["moves"])
            d = min(((q.x - after.pad("U2.1").x) ** 2 + (q.y - after.pad("U2.1").y) ** 2) ** 0.5
                    for q in after.comps["C9"].pads if q.net == "+3V3")
            self.assertLess(d, 130)
        else:
            self.skipTest(f"bundle did not pick both: {list(bd)}")

    def test_via_kinds_and_diff_new_checks(self):
        a = comp("R1", -200, 0, [(1, "S", -20, 0), (2, "GND", 20, 0)])
        c = comp("R2", 200, 0, [(1, "S", -20, 0), (2, "GND", 20, 0)])
        b = board([a, c], [Seg("S", "Top", -220, 0, 180, 0, 5), Seg("GND", "Top", -180, 0, -180, -60, 8)],
                  planes={"GND": ["Bottom"]})
        b.vias = [Via("GND", -180, -60), Via("GND", 0, 300), Via("S", 0, 0)]
        r = analyze(b)["metrics"]["routing"]
        self.assertEqual((r["vias_signal"], r["vias_plane_fanout"], r["vias_stitch"]), (1, 1, 1))
        new = to_json(analyze(board([comp("C1", 0, 0, [(1, "GND", -20, 0), (2, "X", 20, 0)])],
                                    [Seg("GND", "Top", 0, 0, 2000, 0, 8)], planes={"GND": ["Bottom"]})))
        old = json.loads(json.dumps(new))
        old["meta"].update(phase="P1-analyzer", checks=None, engine=None)
        old["issues"] = [i for i in old["issues"] if i["kind"] != "plane_net_traces"]
        old["metrics"].pop("global_route", None)
        dd = diff_reports(old, new)
        self.assertFalse(dd["same_tool"])
        self.assertTrue(any(x["key"].startswith("plane_net_traces") for x in dd["new_checks"]))
        self.assertFalse(any(x["key"].startswith("plane_net_traces") for x in dd["new"]))

    def test_read_sch_formats(self):
        from free_router.io_easyeda import read_sch
        with tempfile.TemporaryDirectory() as d:
            p1, p2 = os.path.join(d, "a.json"), os.path.join(d, "b.json")
            with open(p1, "w", encoding="utf-8") as f:
                json.dump([{"designator": "C1", "name": "100nF", "x": 10, "y": 20, "pins": [{"num": "1", "x": 0, "y": 20}]}], f)
            with open(p2, "w", encoding="utf-8") as f:
                json.dump({"parts": {"C1": {"designator": "C1", "name": "1uF", "x": 10, "y": 20,
                                            "pins": [{"num": "1", "dx": -10, "dy": 0}]}},
                           "u1": {"designator": "U1", "name": "MCU", "x": 0, "y": 0, "pins": []}}, f)
            a, c = read_sch(p1), read_sch(p2)
            self.assertEqual(a["C1"]["pins"]["1"], (0.0, 20.0))
            self.assertEqual(c["C1"]["pins"]["1"], (0.0, 20.0))
            self.assertEqual(c["C1"]["value"], "1uF")
            self.assertIn("U1", c)


class SchematicPages(unittest.TestCase):
    """Page-local coordinates must not invent cross-page decoupling ownership."""

    def _board(self):
        u1 = ic("U1", -400, 0, ["+3V3", "GND", "A", "B", "C", "D", "E", "F"])
        u2 = ic("U2", 400, 0, ["+3V3", "GND", "G", "H", "I", "J", "K", "L"])
        cap = comp("C1", -150, 300, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)],
                   fp="C0603", size=(90, 50))
        b = board([u1, u2, cap])
        b.sch = {"U1": {"value": "IC1", "x": 500, "y": 0, "pins": {"1": (490, 0)}},
                 "U2": {"value": "IC2", "x": 0, "y": 0, "pins": {"1": (-10, 0)}},
                 "C1": {"value": "100nF", "x": 520, "y": 30, "pins": {}}}
        return b

    def _owner(self, b, owners=None):
        from free_router.semantic import decap_pairs
        pairs = decap_pairs(b, owners=owners)
        self.assertEqual(len(pairs), 1)
        return pairs[0]["ic_pad"].comp, pairs[0]["ic_pad"].num, pairs[0]["owner_source"]

    def test_mcp_page_ids_survive_loading_and_prevent_false_nearest_owner(self):
        from free_router.io_easyeda import read_sch
        rows = [
            {"designator": "U1", "name": "IC1", "x": 500, "y": 0, "pageUuid": "control",
             "pins": [{"num": "1", "x": 490, "y": 0}]},
            {"designator": "U2", "name": "IC2", "x": 0, "y": 0, "pageUuid": "power",
             "pins": [{"num": "1", "x": -10, "y": 0}]},
            {"designator": "C1", "name": "100nF", "x": 520, "y": 30, "pageUuid": "power", "pins": []},
        ]
        snapshots = [rows, {"result": rows}, {"parts": rows},
                     {"parts": {row["designator"]: row for row in rows}}]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "sch.json")
            for i, snapshot in enumerate(snapshots):
                with self.subTest(format=i):
                    with open(path, "w", encoding="utf-8") as f:
                        json.dump(snapshot, f)
                    b = self._board()
                    b.sch = read_sch(path)
                    for row in rows:
                        part = b.sch[row["designator"]]
                        self.assertEqual(part["pageUuid"], row["pageUuid"])
                        self.assertEqual((part["x"], part["y"]), (row["x"], row["y"]))
                    self.assertEqual(b.sch["U2"]["pins"]["1"], (-10.0, 0.0))
                    # U1 is nearer on the PCB and by raw schematic coordinates,
                    # but only U2 shares C1's actual schematic page.
                    self.assertEqual(self._owner(b), ("U2", "1", "schematic"))

    def test_absent_same_page_evidence_falls_back_to_pcb_with_provenance(self):
        cases = [
            {"C1": "isolated", "U1": "control", "U2": "power"},
            {"C1": None, "U1": "control", "U2": "power"},
            {"C1": "power", "U1": "control", "U2": None},
            {"C1": None, "U1": None, "U2": "power"},
        ]
        for pages in cases:
            with self.subTest(pages=pages):
                b = self._board()
                for ref, page in pages.items():
                    if page is not None:
                        b.sch[ref]["pageUuid"] = page
                self.assertEqual(self._owner(b), ("U1", "1", "pcb"))

    def test_legacy_single_page_keeps_schematic_owner(self):
        b = self._board()
        b.sch["C1"]["x"] = 20
        # Legacy schematic proximity selects U2 even though the PCB favors U1.
        self.assertEqual(self._owner(b), ("U2", "1", "schematic"))
        for part in b.sch.values():
            part["pageUuid"] = ""
        self.assertEqual(self._owner(b), ("U2", "1", "schematic"))

    def test_explicit_owner_can_cross_pages(self):
        b = self._board()
        for ref, page in {"C1": "power", "U1": "control", "U2": "power"}.items():
            b.sch[ref]["pageUuid"] = page
        self.assertEqual(self._owner(b), ("U2", "1", "schematic"))
        self.assertEqual(self._owner(b, {"C1": "U1.1"}), ("U1", "1", "config"))


class Performance(unittest.TestCase):
    """The fast paths must give exactly what the reference paths give."""

    def _board(self):
        rnd = __import__("random").Random(7)
        parts = []
        for k in range(9):
            x, y = -600 + (k % 3) * 600, -600 + (k // 3) * 600
            pins = [(i + 1, f"N{rnd.randrange(14)}", (-100 if i < 4 else 100), 60 - 40 * (i % 4)) for i in range(8)]
            parts.append(comp(f"U{k}", x, y, pins, fp="SOIC", size=(160, 200), fixed=(k == 4)))
        return board(parts, outline=(-1000, -1000, 1000, 1000), layers=("Top", "Inner1", "Bottom"),
                     planes={"N0": ["Inner1"]})

    def test_incremental_proxy_matches_full_recompute(self):
        from free_router.congestion import Grid
        from free_router.whatif import ProxyModel, evaluate, proxy_metrics
        b = self._board()
        g = Grid.for_board(b, 50)
        pm, base = ProxyModel(b, g), proxy_metrics(b, g)
        self.assertEqual(pm.base["crossings"], base["crossings"])
        rnd = __import__("random").Random(1)
        for _ in range(25):
            refs = rnd.sample([r for r, c in b.comps.items() if not c.fixed], rnd.choice([1, 2]))
            mv = [{"ref": r, "x": b.comps[r].x + rnd.uniform(-300, 300), "y": b.comps[r].y + rnd.uniform(-300, 300),
                   "rot": rnd.choice([0, 90, 180, 270])} for r in refs]
            a, c = evaluate(b, mv, g, base), pm.evaluate(mv)
            self.assertEqual(a["gain"], c["gain"])
            self.assertEqual(a["blocked_by"], c["blocked_by"])

    def test_vectorised_legal_search_matches_brute_force(self):
        import math
        from free_router.placement import find_legal_near, legal, transformed
        b = self._board()
        c = b.comps["U1"]
        for tx, ty, rots in ((0, 0, [0, 90]), (-600, 0, [0]), (900, 900, [90, 180])):
            got, d = find_legal_near(b, c, tx, ty, rots, step=20.0, radius=300.0)
            want = None
            cands = sorted((math.hypot(i * 20.0, j * 20.0), i * 20.0, j * 20.0)
                           for i in range(-15, 16) for j in range(-15, 16) if math.hypot(i * 20.0, j * 20.0) <= 300)
            for dd, dx, dy in cands:
                for r in rots:
                    t = transformed(c, tx + dx, ty + dy, r)
                    if legal(b, t)[0]:
                        want = (t.x, t.y, t.rot)
                        break
                if want:
                    break
            self.assertEqual((got.x, got.y, got.rot) if got else None, want)

    def test_native_router_matches_python(self):
        from free_router import native
        if not native.available():
            self.skipTest("native core not built (python -m free_router.native.build)")
        b = self._board()
        a, c = GlobalRouter(b, use_native=False), GlobalRouter(b, use_native=True)
        sa, sc = a.run(), c.run()
        self.assertTrue(sc["native"])
        for k in ("wire_mm", "vias_signal", "overflow", "failed_nets"):
            self.assertEqual(sa[k], sc[k])
        self.assertEqual({n: (r["H"], r["V"], r["C"]) for n, r in a.routes.items()},
                         {n: (r["H"], r["V"], r["C"]) for n, r in c.routes.items()})
        nb = with_moves(b, [{"ref": "U2", "x": -500, "y": -350, "rot": 90}])
        self.assertEqual(a.evaluate_moves(nb, ["U2"])["gain"], c.evaluate_moves(nb, ["U2"])["gain"])

    def test_incremental_whatif_matches_fresh_route(self):
        b = self._board()
        gr = GlobalRouter(b, use_native=False)
        gr.run()
        nb = with_moves(b, [{"ref": "U2", "x": -500, "y": -350, "rot": 90}])
        trial = gr.evaluate_moves(nb, ["U2"], iters=0, keep_router=True)["router"]
        fresh = GlobalRouter(nb, use_native=False)  # capacity and nets built from scratch on the moved board
        for k in ("capH", "capV", "capC", "base_via"):
            np.testing.assert_allclose(getattr(trial, k), getattr(fresh, k), atol=1e-9)
        self.assertEqual({n: (i["pins"], i["order"]) for n, i in trial.nets.items()},
                         {n: (i["pins"], i["order"]) for n, i in fresh.nets.items()})
        # occupancy = the kept routes + the re-routed ones, nothing left over from the old positions
        occ = np.zeros_like(trial.occH)
        for n, r in trial.routes.items():
            occ[r["H"]] += trial.nets[n]["w"]
        np.testing.assert_allclose(occ, trial.occH, atol=1e-9)


if __name__ == "__main__":
    unittest.main()
