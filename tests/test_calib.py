"""Calibration: moved fixtures stay consistent between board.json and the DSN; rank statistics."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from free_router import calib  # noqa: E402
from free_router.io_easyeda import load_board  # noqa: E402
from free_router.placement import rect_overlap, transformed  # noqa: E402

# two parts on a 1000 x 600 mil board; DSN frame = lower-left origin (board centre at 500, 300)
BOARD = {"comps": [
    {"des": "R1", "fp": "R0603", "layer": 1, "rot": 0, "x": -200, "y": 0,
     "bbox": {"minX": -240, "minY": -20, "maxX": -160, "maxY": 20},
     "pins": [{"n": "1", "net": "S", "x": -220, "y": 0}, {"n": "2", "net": "GND", "x": -180, "y": 0}]},
    {"des": "R2", "fp": "R0603", "layer": 1, "rot": 0, "x": 200, "y": 0,
     "bbox": {"minX": 160, "minY": -20, "maxX": 240, "maxY": 20},
     "pins": [{"n": "1", "net": "S", "x": 180, "y": 0}, {"n": "2", "net": "GND", "x": 220, "y": 0}]}]}
DSN = """(PCB "x"
  (resolution mil 1000)
  (structure
    (boundary(path signal 0 0 0 1000 0 1000 600 0 600 0 0 )
    )
    (layer TopLayer (type signal))
  )
  (placement
    (component u1 (place u1 0 0 front 0))
  )
  (library
    (image u1
      (pin pR a1 280 300)
      (pin pR a2 320 300)
      (pin pR b1 680 300)
      (pin pR b2 720 300)
    )
    (padstack pR (shape(rect TopLayer -10 -5 10 5)) (attach off))
  )
  (network
    (net S (pins u1-a1 u1-b1))
    (net GND (pins u1-a2 u1-b2))
  )
  (wiring
  )
)
"""


def _fixture(d):
    fx = os.path.join(d, "fx")
    os.makedirs(fx)
    with open(os.path.join(fx, "board.json"), "w", encoding="utf-8") as f:
        json.dump(BOARD, f)
    with open(os.path.join(fx, "route_raw.dsn"), "w", encoding="utf-8") as f:
        f.write(DSN)
    with open(os.path.join(fx, "floorplan.json"), "w", encoding="utf-8") as f:
        json.dump({"board_half_x": 500, "board_half_y": 300, "edge_margin": 10}, f)
    return fx


class Calib(unittest.TestCase):
    def test_pins_tied_to_components(self):
        with tempfile.TemporaryDirectory() as d:
            geo = calib.FixtureGeometry(_fixture(d))
            self.assertEqual(geo.pin_ref, ["R1", "R1", "R2", "R2"])
            self.assertEqual((geo.ox, geo.oy), (500.0, 300.0))

    def test_moved_fixture_moves_board_and_dsn_together(self):
        with tempfile.TemporaryDirectory() as d:
            fx = _fixture(d)
            geo = calib.FixtureGeometry(fx)
            b = load_board(os.path.join(fx, "board.json"), None, os.path.join(fx, "floorplan.json"),
                           os.path.join(fx, "route_raw.dsn"))
            old = b.comps["R1"]
            new = transformed(old, -100, 100, 90)
            b.comps["R1"] = new
            out = os.path.join(d, "v")
            geo.write(out, {"R1": (90.0, old, new)}, b)
            with open(os.path.join(out, "route_raw.dsn"), encoding="utf-8") as f:
                txt = f.read()
            # pin 1 was 20 mil left of the origin; after +90 deg it is 20 mil below (-100, 100) -> DSN (400, 380)
            self.assertIn("(pin pR (rotate 90) a1 400.00 380.00)", txt)
            self.assertIn("(pin pR (rotate 90) a2 400.00 420.00)", txt)
            self.assertIn("(pin pR b1 680 300)", txt)  # untouched part keeps its text
            with open(os.path.join(out, "board.json"), encoding="utf-8") as f:
                raw = json.load(f)
            r1 = raw["comps"][0]
            self.assertEqual((r1["x"], r1["y"], r1["rot"]), (-100, 100, 90))
            self.assertEqual([(p["x"], p["y"]) for p in r1["pins"]], [(-100, 80), (-100, 120)])
            # the moved fixture loads with every pad matched to its rotated DSN pin (10 x 20 after rotation)
            nb = load_board(os.path.join(out, "board.json"), None, os.path.join(out, "floorplan.json"),
                            os.path.join(out, "route_raw.dsn"))
            self.assertEqual([(p.w, p.h) for p in nb.comps["R1"].pads], [(10.0, 20.0), (10.0, 20.0)])

    def test_variants_written_and_estimated(self):
        with tempfile.TemporaryDirectory() as d:
            vs = calib.make_variants("t", _fixture(d), d, seed=1)
            self.assertEqual(vs[0]["kind"], "base")
            self.assertEqual(vs[0]["moved"], [])
            with open(os.path.join(vs[0]["dir"], "route_raw.dsn"), encoding="utf-8") as f:
                self.assertEqual(f.read(), DSN)
            self.assertTrue(any(v["kind"] == "swap" and v["moved"] for v in vs))
            e = calib.estimate(vs[0]["dir"])
            self.assertIn("est_score", e)
            self.assertGreater(e["gr_wire_mm"], 0)

    def _board(self, d):
        fx = _fixture(d)
        return fx, load_board(os.path.join(fx, "board.json"), None, os.path.join(fx, "floorplan.json"),
                              os.path.join(fx, "route_raw.dsn"))

    def test_squeeze_pulls_parts_to_the_centroid(self):
        with tempfile.TemporaryDirectory() as d:
            _, b = self._board(d)
            moved = {}
            stuck = calib._squeeze(b, 0.5, moved)
            self.assertEqual(stuck, [])
            self.assertEqual(sorted(moved), ["R1", "R2"])
            self.assertEqual((b.comps["R1"].x, b.comps["R1"].y), (-100.0, 0.0))
            self.assertEqual((b.comps["R2"].x, b.comps["R2"].y), (100.0, 0.0))
            self.assertEqual(moved["R1"].x, -200.0)  # original pose kept for the fixture writer

    def test_squeeze_keeps_parts_apart_and_fixed_parts_put(self):
        with tempfile.TemporaryDirectory() as d:
            _, b = self._board(d)
            moved = {}
            calib._squeeze(b, 0.0, moved)  # both targets are the centre: R1 (first by name) takes it, R2 moves aside
            r1, r2 = b.comps["R1"], b.comps["R2"]
            self.assertEqual((r1.x, r1.y), (0.0, 0.0))
            self.assertEqual(rect_overlap(r1.bbox, r2.bbox, 8.0), 0.0)
            self.assertLess(abs(r2.x) + abs(r2.y), 100.0)
            _, b = self._board(d + "/again")
            b.comps["R2"].fixed = True
            moved = {}
            calib._squeeze(b, 0.5, moved, centre=(0.0, 0.0))
            self.assertEqual(sorted(moved), ["R1"])
            self.assertEqual(b.comps["R1"].x, -100.0)

    def test_dense_squeeze_overlaps_bodies_but_keeps_pads_apart(self):
        with tempfile.TemporaryDirectory() as d:
            _, b = self._board(d)
            calib._squeeze(b, 0.0, {}, margin=-30.0)
            r1, r2 = b.comps["R1"], b.comps["R2"]
            self.assertEqual((r1.x, r1.y), (0.0, 0.0))
            self.assertGreater(rect_overlap(r1.bbox, r2.bbox), 0.0)  # bodies overlap ...
            gap = min(max(abs(p.x - q.x) - (p.w + q.w) / 2, abs(p.y - q.y) - (p.h + q.h) / 2)
                      for p in r1.pads for q in r2.pads)
            self.assertGreaterEqual(gap, calib._pad_gap(b))  # ... pads do not
            self.assertLess(gap, 30.0)

    def test_squeeze_plan(self):
        with tempfile.TemporaryDirectory() as d:
            vs = calib.make_variants("t", _fixture(d), d, plan="squeeze")
            self.assertEqual([v["kind"] for v in vs], ["base"] + ["squeeze"] * len(calib.SQUEEZE_PLAN))
            self.assertEqual([v["strength"] for v in vs[1:]], [s for _, s, _ in calib.SQUEEZE_PLAN])
            self.assertTrue(all(v["moved"] == ["R1", "R2"] and v["stuck"] == [] for v in vs[1:]))
            nb = load_board(os.path.join(vs[1]["dir"], "board.json"), None,
                            os.path.join(vs[1]["dir"], "floorplan.json"), os.path.join(vs[1]["dir"], "route_raw.dsn"))
            self.assertEqual(nb.comps["R1"].x, -200.0 * calib.SQUEEZE_PLAN[0][1][0])

    def test_rank_statistics(self):
        x = [1, 2, 3, 4, 5]
        self.assertEqual(calib.spearman(x, [2, 4, 6, 8, 10]), 1.0)
        self.assertEqual(calib.spearman(x, [5, 4, 3, 2, 1]), -1.0)
        self.assertEqual(calib.kendall(x, [5, 4, 3, 2, 1]), -1.0)
        self.assertEqual(calib.kendall([1, 2, 3], [1, 3, 2]), round(1 / 3, 3))
        self.assertIsNone(calib.spearman([1, 1, 1], [1, 2, 3]))
        self.assertEqual(list(calib._rank([10, 20, 20, 30])), [0.0, 1.5, 1.5, 3.0])

    def test_unrouted_auc(self):
        self.assertEqual(calib.auc([1, 2, 3, 4], [False, False, True, True]), 1.0)
        self.assertEqual(calib.auc([1, 2, 2, 4], [True, False, True, False]), 0.125)
        self.assertIsNone(calib.auc([1, 2], [False, False]))
        rows = [{"estimate": {"est_score": e}, "actual": {"score_route": 1, "unrouted": u}}
                for e, u in [(1, 0), (2, 0), (3, 1.5), (4, 0.25)]]
        ua = calib.unrouted_auc(rows)
        self.assertEqual(ua["est_score"], 1.0)
        self.assertEqual(ua["gr_overflow"], 0.5)  # missing -> 0 everywhere: no information

    def test_top_k_overlap(self):
        rows = [{"id": i, "estimate": {"e": e}, "actual": {"score_route": a}}
                for i, (e, a) in enumerate([(1, 3), (2, 1), (3, 2), (4, 5), (5, 4)])]
        t = calib.top_k_overlap(rows, "e", 3)
        self.assertEqual(t, {"overlap": 3, "k": 3, "pick_routed_rank": 3, "n": 5})


if __name__ == "__main__":
    unittest.main()
