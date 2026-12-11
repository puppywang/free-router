import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from free_router.analyze import analyze  # noqa: E402
from free_router.copper import CopperGraph, connectivity_report  # noqa: E402
from free_router.io_easyeda import load_board  # noqa: E402
from free_router.model import ARC_CHORD_TOL, Arc, check_arc  # noqa: E402
from free_router.placement import with_moves  # noqa: E402


def _r(ref, x, net):
    return {"des": ref, "fp": "R0603", "layer": 1, "rot": 0, "x": x, "y": 0,
            "bbox": {"minX": x - 40, "minY": -20, "maxX": x + 40, "maxY": 20},
            "pins": [{"n": "1", "net": net, "x": x - 20, "y": 0}, {"n": "2", "net": "", "x": x + 20, "y": 0}]}


class ArcGeometry(unittest.TestCase):
    def test_sweep_sign_matches_editor(self):
        # +90 from (100, 0) to (0, 100) turns counter-clockwise about the origin (y up)
        cx, cy, r = Arc("S", "Top", 100, 0, 0, 100, 90, 5).center_radius()
        self.assertAlmostEqual(cx, 0, places=9)
        self.assertAlmostEqual(cy, 0, places=9)
        self.assertAlmostEqual(r, 100, places=9)
        # -90 between the same ends bulges the other way: centre (100, 100)
        cx, cy, _ = Arc("S", "Top", 100, 0, 0, 100, -90, 5).center_radius()
        self.assertAlmostEqual(cx, 100, places=9)
        self.assertAlmostEqual(cy, 100, places=9)

    def test_chords_stay_within_tolerance(self):
        a = Arc("S", "Top", 100, 0, 0, 100, 90, 5)
        pts = a.points()
        self.assertEqual(pts[0], (100, 0))
        self.assertEqual(pts[-1], (0, 100))
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            mx, my = (x1 + x2) / 2, (y1 + y2) / 2
            self.assertLessEqual(100 - math.hypot(mx, my), ARC_CHORD_TOL + 1e-9)
            self.assertAlmostEqual(math.hypot(x2, y2), 100, places=6)

    def test_concentric_arcs_keep_their_gap(self):
        # the two legs of a filleted pair: same centre and sweep, radii 100 and 110
        from free_router.si import _seg_dist
        import numpy as np
        inner, outer = Arc("P", "Top", 100, 0, 0, 100, 90, 5), Arc("N", "Top", 110, 0, 0, 110, 90, 5)
        pi, po = inner.points(), outer.points()
        xs, ys = np.array([p[0] for p in po]), np.array([p[1] for p in po])
        d = np.min(np.stack([_seg_dist(xs, ys, *p, *q) for p, q in zip(pi, pi[1:])]), axis=0)
        self.assertTrue(np.all(np.abs(d - 10) <= ARC_CHORD_TOL + 1e-9))

    def test_bad_arcs_are_errors(self):
        with self.assertRaises(ValueError):
            check_arc("S", "Top", 0, 0, 0, 0, 90, 5)
        with self.assertRaises(ValueError):
            check_arc("S", "Top", 0, 0, 10, 0, 0, 5)
        with self.assertRaises(ValueError):
            check_arc("S", "Top", 0, 0, 10, 0, 360, 5)
        with self.assertRaises(ValueError):
            check_arc("S", "Top", 0, 0, 10, 0, float("nan"), 5)


class ArcTracks(unittest.TestCase):
    def _load(self, tracks):
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        paths = {}
        raw = {"comps": [_r("R1", -200, "S"), _r("R2", 200, "S")]}
        for name, obj in (("board.json", raw), ("tracks.json", tracks),
                          ("fp.json", {"board_half_x": 500, "board_half_y": 300})):
            paths[name] = os.path.join(d, name)
            with open(paths[name], "w", encoding="utf-8") as fh:
                json.dump(obj, fh)
        return load_board(paths["board.json"], paths["tracks.json"], paths["fp.json"])

    def test_arc_route_connects_and_measures(self):
        # R1.1 (-220, 0) -> up -> 180 deg arc of radius 200 over the top -> down -> R2.1 (180, 0)
        b = self._load({"lines": [["S", 1, -220, 0, -220, 100, 5], ["S", 1, 180, 100, 180, 0, 5]],
                        "arcs": [["S", 1, 180, 100, -220, 100, 180, 5]], "vias": []})
        self.assertEqual(len(b.arcs), 1)
        self.assertGreater(len(b.segs), 3)
        self.assertEqual(b.track_count(), 3)
        r = connectivity_report(b, CopperGraph(b))
        self.assertEqual(r["unrouted"], [])
        self.assertEqual(r["dangling"], [])
        arc_len = sum(s.length for s in b.segs if s.arc == 0)
        self.assertAlmostEqual(arc_len, math.pi * 200, places=6)  # exact, not the shorter chord sum
        length, _, _ = CopperGraph(b).pad_path(b.pad("R1.1"), b.pad("R2.1"))
        self.assertAlmostEqual(length, 100 + math.pi * 200 + 100, delta=1)
        rep = analyze(b)
        self.assertEqual(rep["metrics"]["routing"]["segments"], 3)
        self.assertEqual(rep["metrics"]["routing"]["arcs"], 1)
        self.assertEqual(rep["metrics"]["routing"]["unrouted"], 0)

    def test_sweep_sign_picks_the_bulge_side(self):
        # same ends, opposite sign: the arc dips below the ends instead of arching over them
        b = self._load({"lines": [["S", 1, -220, 0, -220, 100, 5], ["S", 1, 180, 100, 180, 0, 5]],
                        "arcs": [["S", 1, 180, 100, -220, 100, -180, 5]], "vias": []})
        ys = [s.y1 for s in b.segs if s.arc == 0]
        self.assertLess(min(ys), 0)

    def test_malformed_arc_record_is_rejected(self):
        with self.assertRaises(ValueError):
            self._load({"lines": [], "arcs": [["S", 1, 0, 0, 10, 0]], "vias": []})

    def test_moves_drop_arcs_with_the_copper(self):
        b = self._load({"lines": [], "arcs": [["S", 1, 180, 100, -220, 100, 180, 5]], "vias": []})
        nb = with_moves(b, [{"ref": "R1", "x": -250}])
        self.assertEqual((nb.segs, nb.arcs, nb.routed), ([], [], False))


if __name__ == "__main__":
    unittest.main()
