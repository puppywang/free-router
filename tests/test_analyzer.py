"""Synthetic-board tests. Run: python -m unittest discover -s tests (or pytest)."""
import json
import os
import sys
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


if __name__ == "__main__":
    unittest.main()
