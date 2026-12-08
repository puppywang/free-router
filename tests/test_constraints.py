"""Accepted constraints, tabu history, `rules accept/check`. Run: python -m unittest discover -s tests."""
import json
import math
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from free_router import constraints as cons  # noqa: E402
from free_router.model import Board, Comp, Pad  # noqa: E402
from free_router.placement import transformed, with_moves  # noqa: E402


def comp(ref, x, y, pins, fp="X", size=(40, 40), fixed=False, side="Top"):
    """pins: [(num, net, dx, dy)] relative to (x, y)."""
    pads = [Pad(ref, str(n), net, x + dx, y + dy, 16, 16) for n, net, dx, dy in pins]
    xs = [p.x for p in pads] + [x - size[0] / 2, x + size[0] / 2]
    ys = [p.y for p in pads] + [y - size[1] / 2, y + size[1] / 2]
    return Comp(ref, fp, x, y, 0.0, (min(xs) - 10, min(ys) - 10, max(xs) + 10, max(ys) + 10), pads, fixed, side)


def board(comps, outline=(-1000, -1000, 1000, 1000), spec=None):
    return Board(outline=outline, layers=["Top", "Bottom"], comps={c.ref: c for c in comps},
                 source={"spec": spec or {}})


def small():
    """U1 (fixed SOIC-8, W pins at x=-100), decap C1, crystal Y1 with load cap C2, unrelated R1, related R2."""
    pins = [(1, "+3V3", -100, 60), (2, "GND", -100, 20), (3, "OSC_IN", -100, -20), (4, "SIG", -100, -60),
            (5, "A", 100, 60), (6, "B", 100, 20), (7, "C", 100, -20), (8, "OSC_OUT", 100, -60)]
    u1 = comp("U1", 0, 0, pins, fp="SOIC", size=(160, 200), fixed=True)
    c1 = comp("C1", 600, 600, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
    y1 = comp("Y1", -400, -300, [(1, "OSC_IN", -40, 0), (2, "OSC_OUT", 40, 0)], fp="XTAL", size=(120, 60))
    c2 = comp("C2", -400, -500, [(1, "OSC_IN", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
    r1 = comp("R1", -170, 300, [(1, "X1", -30, 0), (2, "X2", 30, 0)], fp="R0603", size=(90, 50))
    r2 = comp("R2", -170, -60, [(1, "SIG", -30, 0), (2, "X3", 30, 0)], fp="R0603", size=(90, 50))
    return board([u1, c1, y1, c2, r1, r2])


CONS = [
    {"type": "near", "ref": "C1", "pin": "U1.1", "max_mil": 120.0, "why": "decap", "id": "K1"},
    {"type": "near", "ref": "C2", "pin": "Y1.*", "max_mil": 150.0, "id": "K2"},
    {"type": "orient", "ref": "R1", "allowed": [90], "id": "K3"},
    {"type": "keepout", "rect": [-260, -100, -110, 100], "except_nets_of": "U1:W", "anchor": [0, 0, 0], "id": "K4"},
    {"type": "reserve_channel", "region": [300, -400, 400, 400], "min_width_mil": 60.0, "nets": ["A", "B"],
     "id": "K5"},
    {"type": "diff_pair", "p": "A", "n": "B", "same_layer": True, "max_skew_mm": 1.0, "id": "K6"},
]


class Schema(unittest.TestCase):
    def test_load_normalises_and_warns(self):
        w = []
        spec = {"constraints": [
            {"type": "near", "ref": "C1", "pin": "U1.1", "max_mm": 2.0},
            {"type": "orient", "ref": "R1", "allowed": 450},
            {"type": "keepout", "rect": [10, 10, 0, 0]},
            {"type": "near", "ref": "C1"},                      # no pin -> dropped
            {"type": "order", "refs": ["J1", "U2"], "axis": "x"},  # unknown -> kept, ignored
            "junk"]}
        cs = cons.load(spec, w)
        self.assertEqual([c["type"] for c in cs], ["near", "orient", "keepout", "order"])
        self.assertAlmostEqual(cs[0]["max_mil"], 78.7, places=1)
        self.assertEqual(cs[1]["allowed"], [90.0])
        self.assertEqual(cs[2]["rect"], [0.0, 0.0, 10.0, 10.0])
        self.assertEqual([c["id"] for c in cs], ["c1", "c2", "c3", "c5"])
        self.assertEqual(len(w), 3)
        self.assertEqual({v["type"] for v in cons.check(small(), cs)}, {"near", "orient"})  # "order" is ignored
        b = small()
        b.source["spec"] = {"constraints": CONS}
        self.assertEqual(len(cons.load(b)), len(CONS))
        self.assertEqual([c["type"] for c in cons.routing_rules(cons.load(b))], ["diff_pair"])

    def test_duplicates(self):
        cs = cons.load(CONS)
        self.assertIs(cons.duplicate_of({"type": "near", "ref": "C1", "pin": "U1.1", "max_mil": 90}, cs), cs[0])
        self.assertIsNone(cons.duplicate_of({"type": "near", "ref": "C1", "pin": "U1.5", "max_mil": 90}, cs))
        self.assertIs(cons.duplicate_of({"type": "orient", "ref": "R1", "allowed": [0]}, cs), cs[2])
        self.assertIs(cons.duplicate_of({"type": "keepout", "rect": [0, 0, 1, 1], "except_nets_of": "U1:W"}, cs), cs[3])
        self.assertIs(cons.duplicate_of({"type": "reserve_channel", "region": [310, -380, 400, 420],
                                         "min_width_mil": 80}, cs), cs[4])
        self.assertIsNone(cons.duplicate_of({"type": "reserve_channel", "region": [500, -400, 600, 400],
                                             "min_width_mil": 80}, cs))
        self.assertIs(cons.duplicate_of({"type": "diff_pair", "p": "B", "n": "A"}, cs), cs[5])


class Checks(unittest.TestCase):
    def setUp(self):
        self.b = small()
        self.cs = cons.load(CONS)
        self.idx = cons.index(self.b, self.cs)

    def by_id(self, b=None):
        return {v["constraint"]["id"]: v for v in self.idx.check(b or self.b)}

    def test_near_measures_like_the_analyser(self):
        v = self.by_id()
        # decap: power pad (570, 600) -> U1.1 (-100, 60)
        d = ((570 + 100) ** 2 + (600 - 60) ** 2) ** 0.5
        self.assertAlmostEqual(v["K1"]["amount_mil"], round(d - 120, 1), places=1)
        self.assertEqual(v["K1"]["refs"], ["C1", "U1"])
        # load cap: C2.1 (-430, -500) to Y1.1 (-440, -300), same net OSC_IN (GND pads are not compared)
        self.assertAlmostEqual(v["K2"]["amount_mil"], round((10 ** 2 + 200 ** 2) ** 0.5 - 150, 1), places=1)
        ok = with_moves(self.b, [{"ref": "C1", "x": -160, "y": 100, "rot": 0}])
        self.assertNotIn("K1", self.by_id(ok))

    def test_orient(self):
        v = self.by_id()["K3"]
        self.assertEqual(v["refs"], ["R1"])
        self.assertAlmostEqual(v["amount_mil"], 2 * 30 * math.sin(math.radians(45)), delta=0.1)  # pads at ±30, 90° off
        rot = with_moves(self.b, [{"ref": "R1", "rot": 90}])
        self.assertNotIn("K3", self.by_id(rot))
        rot = with_moves(self.b, [{"ref": "R1", "rot": 90.3}])
        self.assertNotIn("K3", self.by_id(rot))

    def test_keepout_ignores_related_and_fixed_parts_and_follows_its_owner(self):
        # R2 (SIG, U1.4 is a W pin) sits in the band but serves U1: allowed. R1 moved in: violation.
        self.assertNotIn("K4", self.by_id())
        inside = with_moves(self.b, [{"ref": "R1", "x": -180, "y": 0}])
        v = self.by_id(inside)["K4"]
        self.assertEqual(v["refs"], ["R1"])
        self.assertAlmostEqual(v["amount_mil"], 70.0, places=1)  # bbox -235..-125 x -35..35: 70 deep in y
        self.assertEqual(v["parts"][0]["depth_mil"], 70.0)
        # a bottom-side part does not block a top-side escape band
        bot = with_moves(self.b, [{"ref": "R1", "x": -180, "y": 0}])
        bot.comps["R1"].side = "Bottom"  # sides are indexed once (moves keep them): build a fresh index
        self.assertNotIn("K4", {v["constraint"]["id"] for v in cons.check(bot, self.cs)})
        # move the (anchored) owner: the band moves with it
        idx = cons.index(self.b, self.cs)
        moved = with_moves(inside, [{"ref": "U1", "x": 500, "y": 0}])
        self.assertNotIn("K4", {v["constraint"]["id"] for v in idx.check(moved)})
        self.assertEqual(idx.check(moved)[0]["constraint"]["id"], "K1")
        r180 = with_moves(self.b, [{"ref": "U1", "rot": 180}, {"ref": "R1", "x": 180, "y": 0}])
        self.assertIn("K4", {v["constraint"]["id"] for v in idx.check(r180)})

    def test_reserve_channel_strip(self):
        self.assertEqual(cons.channel_strip(self.cs[4]), (320.0, -400.0, 380.0, 400.0))
        self.assertEqual(cons.channel_strip({"region": [0, 0, 50, 50], "min_width_mil": 100}), (-25, -25, 75, 75))
        self.assertNotIn("K5", self.by_id())
        mv = with_moves(self.b, [{"ref": "C1", "x": 300, "y": 0}])  # bbox x 245..355 -> 35 mil into 320..380
        v = self.by_id(mv)["K5"]
        self.assertEqual((v["refs"], v["amount_mil"]), (["C1"], 35.0))
        self.b.comps["C1"].fixed = True  # a fixed part cannot be helped: listed, not penalised
        mv = with_moves(self.b, [{"ref": "C1", "x": 300, "y": 0}])
        self.assertNotIn("K5", {v["constraint"]["id"] for v in cons.check(mv, self.cs)})

    def test_penalty_equals_sum_of_violations(self):
        mv = with_moves(self.b, [{"ref": "R1", "x": -180, "y": 0}, {"ref": "C1", "x": 300, "y": 0}])
        vs = self.idx.check(mv)
        self.assertEqual(len(vs), 5)
        self.assertAlmostEqual(cons.penalty(mv, self.idx), sum(v["amount_mil"] for v in vs), delta=0.3)
        self.assertAlmostEqual(cons.penalty(mv, self.cs), cons.penalty(mv, self.idx))
        ok = with_moves(self.b, [{"ref": "C1", "x": -160, "y": 100, "rot": 0}, {"ref": "R1", "rot": 90},
                                 {"ref": "C2", "x": -400, "y": -380}])
        self.assertEqual(cons.penalty(ok, self.idx), 0.0)
        w = cons.load([{**CONS[2], "weight": 3.0}])
        self.assertAlmostEqual(cons.penalty(self.b, w), 3 * cons.penalty(self.b, [CONS[2]]))

    def test_penalty_locality_incremental_equals_full(self):
        rnd = random.Random(7)
        cur = self.b
        full = self.idx.penalty(cur)
        movable = [r for r, c in cur.comps.items() if not c.fixed] + ["U1"]
        for _ in range(300):
            refs = rnd.sample(movable, rnd.choice((1, 1, 2)))
            mv = [{"ref": r, "x": rnd.uniform(-500, 500), "y": rnd.uniform(-500, 500), "rot": rnd.choice((0, 90, 180))}
                  for r in refs]
            new = with_moves(cur, mv)
            inc = full - self.idx.penalty(cur, refs) + self.idx.penalty(new, refs)
            self.assertAlmostEqual(inc, self.idx.penalty(new), places=6)
            self.assertAlmostEqual(self.idx.delta(cur, new, refs), self.idx.penalty(new) - full, places=6)
            if rnd.random() < 0.5:  # accept, like an annealer
                cur, full = new, inc
        # a part no constraint mentions only touches the spatial terms
        self.assertEqual(self.idx.penalty(self.b, ["NOPE"]), 0.0)

    def test_unknown_parts_are_skipped_with_a_warning(self):
        w = []
        idx = cons.index(self.b, cons.load([{"type": "near", "ref": "C9", "pin": "U1.1", "max_mil": 50},
                                            {"type": "near", "ref": "C1", "pin": "U1.99", "max_mil": 50}]), w)
        self.assertEqual(idx.check(self.b), [])
        self.assertEqual(len(w), 2)

    def test_worsened(self):
        mv = with_moves(self.b, [{"ref": "R1", "x": -180, "y": 0}])
        bad = self.idx.worsened(self.b, mv, ["R1"])
        self.assertEqual([c["id"] for c, _, _ in bad], ["K4"])
        self.assertEqual(self.idx.worsened(self.b, with_moves(self.b, [{"ref": "R1", "rot": 90}]), ["R1"]), [])


if __name__ == "__main__":
    unittest.main()
