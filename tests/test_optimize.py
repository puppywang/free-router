"""Placement optimiser: search keeps parts legal and inside the guards, pruning, verdicts, candidate files."""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from free_router import calib, optimize  # noqa: E402
from free_router.placement import legal, transformed  # noqa: E402

# two vertical resistors whose air-wires cross: R1 A top / B bottom, R2 the other way round
BOARD = {"comps": [
    {"des": "R1", "fp": "R0603", "layer": 1, "rot": 90, "x": -200, "y": 0,
     "bbox": {"minX": -220, "minY": -40, "maxX": -180, "maxY": 40},
     "pins": [{"n": "1", "net": "A", "x": -200, "y": 20}, {"n": "2", "net": "B", "x": -200, "y": -20}]},
    {"des": "R2", "fp": "R0603", "layer": 1, "rot": 90, "x": 200, "y": 0,
     "bbox": {"minX": 180, "minY": -40, "maxX": 220, "maxY": 40},
     "pins": [{"n": "1", "net": "B", "x": 200, "y": 20}, {"n": "2", "net": "A", "x": 200, "y": -20}]},
    {"des": "R3", "fp": "R0805", "layer": 1, "rot": 0, "x": 0, "y": 200,
     "bbox": {"minX": -40, "minY": 180, "maxX": 40, "maxY": 220},
     "pins": [{"n": "1", "net": "C", "x": -20, "y": 200}, {"n": "2", "net": "D", "x": 20, "y": 200}]}]}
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
      (pin pR a1 300 320)
      (pin pR a2 300 280)
      (pin pR b1 700 320)
      (pin pR b2 700 280)
      (pin pR c1 480 500)
      (pin pR c2 520 500)
    )
    (padstack pR (shape(rect TopLayer -10 -5 10 5)) (attach off))
  )
  (network
    (net A (pins u1-a1 u1-b2))
    (net B (pins u1-a2 u1-b1))
    (net C (pins u1-c1))
    (net D (pins u1-c2))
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
        json.dump({"board_half_x": 500, "board_half_y": 300, "edge_margin": 10, "clearance": 10}, f)
    return fx


class Optimize(unittest.TestCase):
    def test_search_untwists_and_stays_legal(self):
        with tempfile.TemporaryDirectory() as d:
            b = optimize.load_fixture(_fixture(d))
            s = optimize.Search(b, {"iters": 300}, seed=3, gs=[])
            self.assertEqual(s.pm.base["crossings"], 1)
            s.run()
            self.assertEqual(s.pm.base["crossings"], 0)
            for c in s.b.comps.values():
                self.assertTrue(legal(s.b, c, s.margin)[0], c.ref)

    def test_guard_rejects_a_move_that_loosens_it(self):
        with tempfile.TemporaryDirectory() as d:
            b = optimize.load_fixture(_fixture(d))
            g = [{"a": ("R1", "1"), "b": ("R2", "2"), "max": 410.0, "why": "test"}]
            s = optimize.Search(b, {}, seed=0, gs=g)
            far = transformed(b.comps["R1"], -300, 0, 90)   # 500 mil from R2.2
            near = transformed(b.comps["R1"], -150, 0, 90)  # closer
            self.assertFalse(s.check([far])[0])
            self.assertTrue(s.check([near])[0])

    def test_prune_returns_parts_that_do_not_help(self):
        with tempfile.TemporaryDirectory() as d:
            b = optimize.load_fixture(_fixture(d))
            s = optimize.Search(b, {}, seed=0, gs=[])
            # R2 rotated (fixes the crossing) and R3 shifted (does nothing)
            comps = [transformed(b.comps["R2"], 200, 0, 270), transformed(b.comps["R3"], 100, 200, 0)]
            ok, nb = s.check(comps)
            self.assertTrue(ok)
            s.accept(nb, None)
            left = optimize.prune(s, 0.01)
            self.assertEqual(sorted(left), ["R2"])
            self.assertEqual(s.pm.base["crossings"], 0)

    def test_candidate_files_follow_the_moves(self):
        with tempfile.TemporaryDirectory() as d:
            fx = _fixture(d)
            b = optimize.load_fixture(fx)
            out = os.path.join(d, "c")
            optimize.write_candidate(calib.FixtureGeometry(fx), b, [{"ref": "R2", "x": 200, "y": 0, "rot": 270}], out)
            b2 = optimize.load_fixture(out)
            pads = {p.num: (round(p.x), round(p.y)) for p in b2.comps["R2"].pads}
            self.assertEqual(pads, {"1": (200, -20), "2": (200, 20)})
            with open(os.path.join(out, "route_raw.dsn"), encoding="utf-8") as f:
                self.assertIn("(pin pR (rotate 180) b1 700.00 280.00)", f.read())

    def test_move_limit_holds(self):
        with tempfile.TemporaryDirectory() as d:
            b = optimize.load_fixture(_fixture(d))
            s = optimize.Search(b, {"iters": 300, "max_moved": 1}, seed=5, gs=[])
            s.run()
            self.assertLessEqual(len(optimize.poses(s.b, b)), 1)
            self.assertEqual(s.pm.base["crossings"], 0)  # one part is enough to untwist
            two = [transformed(b.comps["R2"], 200, 0, 270), transformed(b.comps["R3"], 100, 200, 0)]
            s2 = optimize.Search(b, {"max_moved": 1}, seed=0, gs=[])
            self.assertFalse(s2.check(two)[0])

    def test_locks(self):
        with tempfile.TemporaryDirectory() as d:
            b = optimize.load_fixture(_fixture(d))
            b.comps["R3"].fp = "LED-SMD_0603"
            self.assertEqual(optimize.locked_parts(b, {}), ["R3"])
            self.assertEqual(optimize.locked_parts(b, {"move_ui": True}), [])
            b.source["spec"]["optimize"] = {"lock": ["R1"], "free": ["R3"]}
            self.assertEqual(optimize.locked_parts(b, {}), ["R1"])
            self.assertNotIn("R1", optimize.Search(b, {}, seed=0, gs=[]).movable)

    def test_accepted_constraint_blocks_and_pays(self):
        with tempfile.TemporaryDirectory() as d:
            b = optimize.load_fixture(_fixture(d))
            # R2 may only sit at 90 deg: the untwisting rotation is not allowed any more
            b.source["spec"]["constraints"] = [{"type": "orient", "ref": "R2", "allowed": [90]}]
            s = optimize.Search(b, {}, seed=0, gs=[])
            self.assertFalse(s.check([transformed(b.comps["R2"], 200, 0, 270)])[0])
            # a near rule R3 -> R1.1 that is violated now: moving R3 closer pays beyond the proxy
            b.source["spec"]["constraints"] = [{"type": "near", "ref": "R3", "pin": "R1.1", "max_mil": 100}]
            s = optimize.Search(b, {}, seed=0, gs=[])
            self.assertGreater(s.pen, 0)
            closer = transformed(b.comps["R3"], -150, 120, 0)
            ok, nb = s.check([closer])
            self.assertTrue(ok)
            d, _ = s.delta([closer], nb)
            self.assertLess(d, 0)
            farther = transformed(b.comps["R3"], 300, 200, 0)
            self.assertFalse(s.check([farther])[0])  # the violation may not grow

    def test_decide_with_constraints(self):
        def a(route, con):
            return {"actual": {"score_route": route, "score": route, "gate_rate": 1.0, "pre_existing": 0},
                    "constraint_mil": con}
        base = a(100.0, 1000.0)
        cands = [{"id": "fixes", **a(102.0, 200.0)}, {"id": "routes", **a(92.0, 1000.0)},
                 {"id": "breaks", **a(80.0, 1200.0)}, {"id": "same", **a(99.0, 990.0)}]
        dec = optimize.decide(base, cands, 5.0, w_con=0.01)
        v = {r["id"]: r["verdict"] for r in dec["rows"]}
        self.assertEqual(v, {"fixes": "better", "routes": "better", "breaks": "rejected", "same": "tie"})
        self.assertEqual(dec["winner"], "routes")  # -8 beats +2 - 8 = -6

    def test_history_records_small_sets_only(self):
        from free_router import history as hist
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "h.json")
            mv = lambda n: [{"ref": f"R{i}", "x": i, "y": 0, "rot": 0} for i in range(n)]  # noqa: E731
            cands = [{"id": "a", "moves": mv(2)}, {"id": "b", "moves": mv(20)}, {"id": "c", "moves": mv(1)}]
            dec = {"rows": [{"id": "a", "verdict": "worse", "d_score_route": 9.0, "d_score": 9.0},
                            {"id": "b", "verdict": "better", "d_score_route": -30.0, "d_score": -30.0},
                            {"id": "c", "verdict": "rejected", "d_score_route": -9.0, "d_score": 20.0,
                             "reasons": ["diff"]}]}
            self.assertEqual(optimize.record_history(path, cands, dec), 2)
            h = hist.load(path)
            self.assertEqual([e["verdict"] for e in h["entries"]], ["worse", "worse"])
            self.assertIsNotNone(hist.match(h, {"ref": "R1", "x": 1, "y": 0, "rot": 0}))

    def test_decide(self):
        def a(route, full=None, gate=1.0, pre=0):
            return {"actual": {"score_route": route, "score": full if full is not None else route, "gate_rate": gate,
                               "pre_existing": pre}}
        base = a(100.0)
        cands = [{"id": "tie", **a(97.0)}, {"id": "good", **a(90.0)}, {"id": "best", **a(85.0, gate=0.75)},
                 {"id": "worse", **a(110.0)}, {"id": "diff", **a(88.0, full=120.0)},
                 {"id": "overlap", **a(80.0), "illegal": {"R1": ["R2"]}}]
        dec = optimize.decide(base, cands, 5.0)
        v = {r["id"]: r["verdict"] for r in dec["rows"]}
        self.assertEqual(v, {"tie": "tie", "good": "better", "best": "rejected", "worse": "worse", "diff": "rejected",
                             "overlap": "rejected"})
        self.assertEqual(dec["winner"], "good")


if __name__ == "__main__":
    unittest.main()
