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
from free_router.model import Board, Comp, Pad, Seg  # noqa: E402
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
            json.dump(raw, open(os.path.join(d, "work", "board.json"), "w"))
            json.dump({"lines": [["S", 1, -220, 0, 180, 0, 5]], "vias": []},
                      open(os.path.join(d, "work", "tracks.json"), "w"))
            json.dump({"board_half_x": 500, "board_half_y": 300, "pours": [{"net": "GND", "layers": [2]}]},
                      open(os.path.join(d, "floorplan.json"), "w"))
            out = os.path.join(d, "run")
            rc = main(["analyze", "--work", d, "--out", out, "--json"])
            self.assertEqual(rc, 0)
            with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
                rep = json.load(f)
            # S is routed; GND sits on SMD pads with no via, so it cannot reach the bottom plane
            self.assertEqual(rep["metrics"]["routing"]["unrouted"], 1)
            self.assertEqual(rep["issues"][0]["nets"], ["GND"])
            self.assertTrue(os.path.isfile(os.path.join(out, "overlay.png")))


if __name__ == "__main__":
    unittest.main()
