"""Accepted constraints, tabu history, `rules accept/check`. Run: python -m unittest discover -s tests."""
import contextlib
import io
import json
import math
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from free_router import constraints as cons  # noqa: E402
from free_router import history as hist  # noqa: E402
from free_router.analyze import Analyzer, analyze  # noqa: E402
from free_router.cli import main  # noqa: E402
from free_router.report import summary_md, to_json  # noqa: E402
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


def twisted():
    """U1 (fixed) and U2 with a reversed 4-net bus: rotating U2 by 180° untwists it."""
    nets = [f"N{i}" for i in range(4)]
    a = comp("U1", -400, 0, [(i + 1, n, 0, 150 - i * 100) for i, n in enumerate(nets)] +
             [(i + 5, f"X{i}", -40, 150 - i * 100) for i in range(4)], fp="SOIC", size=(80, 400), fixed=True)
    b = comp("U2", 400, 0, [(i + 1, n, 0, -150 + i * 100) for i, n in enumerate(nets)] +
             [(i + 5, f"Y{i}", 40, -150 + i * 100) for i in range(4)], fp="SOIC", size=(80, 400))
    return board([a, b])


def run(b, constraints=None, **cfg):
    if constraints is not None:
        b.source["spec"] = {**b.source.get("spec", {}), "constraints": constraints}
    return to_json(analyze(b, cfg or None))


class AnalyzerConstraints(unittest.TestCase):
    def test_rules_get_ids_and_accepted_ones_are_not_proposed_again(self):
        rep = run(twisted())
        self.assertEqual([(r["id"], r["type"], r["ref"]) for r in rep["rules_proposed"]], [("R1", "orient", "U2")])
        rule = {k: v for k, v in rep["rules_proposed"][0].items() if k not in ("id", "issue")}
        rep2 = run(twisted(), [rule])
        self.assertEqual(rep2["rules_proposed"], [])
        self.assertEqual(rep2["rules_already_accepted"], [{"type": "orient", "issue": "XB1", "constraint": "c1"}])
        # the accepted rule is violated until U2 is rotated: a constraint issue that points at the crossing fix
        cn = [i for i in rep2["issues"] if i["kind"] == "constraint"]
        self.assertEqual(len(cn), 1)
        self.assertEqual((cn[0]["id"], cn[0]["key"], cn[0]["detail"]["see_issue"]), ("CN1", "constraint:c1", "XB1"))
        self.assertIn("Accepted constraints (1): 1 violated", summary_md(rep2))

    def test_suggestion_that_would_violate_a_constraint_is_rejected(self):
        rep = run(twisted(), [{"type": "orient", "ref": "U2", "allowed": [0], "id": "K1"}])
        xb = [i for i in rep["issues"] if i["kind"] == "crossing"][0]
        self.assertEqual(xb["suggestions"], [])
        self.assertEqual(rep["bundle"]["moves"], [])
        rj = rep["rejected_by_constraint"]
        self.assertEqual([(x["issue"], x["ref"], x["to"]["rot"]) for x in rj], [("XB1", "U2", 180.0)])
        self.assertEqual(rj[0]["violates"][0]["constraint"], "K1")
        self.assertEqual(rep["constraints"]["violations"], 0)

    def test_decap_move_into_a_keepout_is_rejected(self):
        pins = [(1, "+3V3", -100, 60), (2, "GND", -100, 20), (3, "SIG", -100, -20), (4, "SIG2", -100, -60),
                (5, "A", 100, 60), (6, "B", 100, 20), (7, "C", 100, -20), (8, "D", 100, -60)]
        ic = comp("U1", 0, 0, pins, fp="SOIC", size=(160, 200), fixed=True)
        cap = comp("C1", 600, 600, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
        free = run(board([ic, cap]))
        mv = [s for i in free["issues"] if i["kind"] == "decap_loop" for s in i["suggestions"]]
        self.assertEqual(len(mv), 1)
        ko = {"type": "keepout", "rect": [-400, -300, -105, 300], "id": "K1"}
        to = {"ref": "C1", "x": mv[0]["x"], "y": mv[0]["y"], "rot": mv[0]["rot"]}
        self.assertTrue(cons.check(with_moves(board([ic, cap]), [to]), cons.load([ko])))  # the target is inside
        rep = run(board([ic, cap]), [ko])
        dl = [i for i in rep["issues"] if i["kind"] == "decap_loop"][0]
        self.assertFalse([s for s in dl["suggestions"] if s.get("action") in ("move", "move_rotate")])
        self.assertEqual([(x["ref"], x["violates"][0]["constraint"]) for x in rep["rejected_by_constraint"]],
                         [("C1", "K1")])

    def test_constraint_issues_offer_fixes(self):
        b = small()
        rep = run(b, [{"type": "orient", "ref": "R1", "allowed": [90], "id": "K3"},
                      {"type": "near", "ref": "R2", "pin": "U1.4", "max_mil": 60.0, "id": "K7"},
                      {"type": "keepout", "rect": [-300, 200, -50, 400], "id": "K8"}])
        cn = {i["detail"]["constraint"]: i for i in rep["issues"] if i["kind"] == "constraint"}
        self.assertEqual(sorted(cn), ["K3", "K7", "K8"])
        s = cn["K3"]["suggestions"][0]
        self.assertEqual((s["action"], s["ref"], s["rot"], s["constraint"]), ("move_rotate", "R1", 90.0, "K3"))
        s = cn["K7"]["suggestions"][0]
        self.assertEqual((s["ref"], s["near_pin"]), ("R2", "U1.4"))
        self.assertLess(s["dist_after_mm"], s["dist_before_mm"])
        s = cn["K8"]["suggestions"][0]
        out = with_moves(b, [{"ref": "R1", "x": s["x"], "y": s["y"], "rot": s["rot"]}])
        self.assertNotIn("K8", {v["constraint"]["id"] for v in cons.check(out, cons.load(b))})
        self.assertGreater(rep["constraints"]["penalty_mil"], 0)

    def test_bundle_veto_checks_moves_together(self):
        b = small()
        b.source["spec"] = {"constraints": [{"type": "near", "ref": "R1", "pin": "R2.*", "max_mil": 400, "id": "K9"}]}
        an = Analyzer(b)
        wm = with_moves
        pose = {"R1": {"x": -170, "y": 500, "rot": 0}, "R2": {"x": -170, "y": -300, "rot": 0}}
        unit = [{"issue": "XX1", "ref": "R2", "to": pose["R2"], "why": "test"}]
        trial = wm(b, [{"ref": r, **t} for r, t in pose.items()])
        self.assertIn("K9", an._bundle_veto(unit, trial, pose))
        self.assertEqual(an.rejected[0]["ref"], "R2")
        self.assertIsNone(an._bundle_veto(unit, wm(b, [{"ref": "R2", "x": -170, "y": 0}]), {"R2": {}}))


def decap_board():
    pins = [(1, "+3V3", -100, 60), (2, "GND", -100, 20), (3, "SIG", -100, -20), (4, "SIG2", -100, -60),
            (5, "A", 100, 60), (6, "B", 100, 20), (7, "C", 100, -20), (8, "D", 100, -60)]
    ic = comp("U1", 0, 0, pins, fp="SOIC", size=(160, 200), fixed=True)
    cap = comp("C1", 600, 600, [(1, "+3V3", -30, 0), (2, "GND", 30, 0)], fp="C0603", size=(90, 50))
    return board([ic, cap])


class History(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "sub", "history.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_record_and_load(self):
        self.assertEqual(hist.load(self.path), {"version": 1, "entries": []})
        e = hist.record(self.path, [{"ref": "U2", "x": 400, "y": 0, "rot": 180}], "worse", "verify",
                        score_route=3.5, note="vias +4")
        hist.record(self.path, {"moves": [{"ref": "C1", "x": -150, "y": 60}]}, "better", "diff")
        h = hist.load(self.path)
        self.assertEqual(len(h["entries"]), 2)
        self.assertEqual(h["entries"][0], e)
        self.assertEqual(e["delta"], {"score_route": 3.5, "note": "vias +4"})
        self.assertEqual(os.listdir(os.path.dirname(self.path)), ["history.json"])  # no temp file left behind
        with self.assertRaises(ValueError):
            hist.record(self.path, [{"ref": "U2", "x": 0, "y": 0}], "meh", "verify")
        with self.assertRaises(ValueError):
            hist.record(self.path, [], "worse", "verify")
        self.assertEqual(len(hist.load(self.path)["entries"]), 2)

    def test_match(self):
        h = {"version": 1, "entries": [
            {"moves": [{"ref": "U2", "x": 400, "y": 0, "rot": 180}], "verdict": "worse"},
            {"moves": [{"ref": "C1", "x": 100, "y": 0}, {"ref": "C2", "x": 0, "y": 0, "rot": 90}], "verdict": "tie"},
            {"moves": [{"ref": "U2", "x": 405, "y": 5, "rot": 180}], "verdict": "better"}]}
        self.assertEqual(hist.match(h, {"ref": "U2", "x": 410, "y": 10, "rot": 180})["verdict"], "better")  # newest
        self.assertIsNone(hist.match(h, {"ref": "U2", "x": 400, "y": 0, "rot": 0}))
        self.assertIsNone(hist.match(h, {"ref": "U2", "x": 440, "y": 0, "rot": 180}))
        self.assertEqual(hist.match(h, {"ref": "U2", "x": 430, "y": 0, "rot": 180}, pos_tol_mil=30)["verdict"], "better")
        self.assertEqual(hist.match(h, {"ref": "C1", "x": 110, "y": 0, "rot": 270})["verdict"], "tie")  # rot not given
        self.assertEqual(hist.match(h, {"ref": "C2", "x": 0, "y": 0, "rot": 450})["verdict"], "tie")
        self.assertIsNone(hist.match(h, {"ref": "R1", "x": 0, "y": 0}))
        self.assertIsNone(hist.match(hist.empty(), {"ref": "U2", "x": 400, "y": 0}))

    def test_gain_driven_suggestion_is_dropped(self):
        rep = run(twisted())
        s = [s for i in rep["issues"] for s in i["suggestions"]][0]
        hist.record(self.path, [{"ref": s["ref"], "x": s["x"], "y": s["y"], "rot": s["rot"]}], "worse", "verify",
                    score_route=2.0)
        rep2 = run(twisted(), history=self.path)
        self.assertEqual([s for i in rep2["issues"] for s in i["suggestions"]], [])
        self.assertEqual([(t["issue"], t["ref"], t["action"], t["verdict"]) for t in rep2["tabu"]],
                         [("XB1", "U2", "dropped", "worse")])
        self.assertEqual(rep2["meta"]["history"]["entries"], 1)
        hist.record(self.path, [{"ref": s["ref"], "x": s["x"], "y": s["y"], "rot": s["rot"]}], "better", "diff")
        self.assertEqual(run(twisted(), history=self.path)["tabu"], [])  # the newest verdict counts

    def test_rule_driven_suggestion_is_demoted_and_left_out_of_the_bundle(self):
        rep = run(decap_board())
        s = [s for i in rep["issues"] for s in i["suggestions"] if s.get("action") in ("move", "move_rotate")][0]
        self.assertEqual(rep["bundle"]["moves"][0]["ref"], "C1")
        h = {"version": 1, "entries": [{"moves": [{"ref": "C1", "x": s["x"] + 5, "y": s["y"], "rot": s["rot"]}],
                                        "verdict": "tie", "source": "manual", "time": "t"}]}
        rep2 = run(decap_board(), history=h)
        dl = [i for i in rep2["issues"] if i["kind"] == "decap_loop"][0]
        self.assertEqual(dl["suggestions"][-1]["tabu"]["verdict"], "tie")
        self.assertEqual(rep2["tabu"][0]["action"], "demoted")
        self.assertEqual(rep2["bundle"]["moves"], [])
        self.assertIn("tried before", rep2["bundle"]["skipped"][0]["reason"])
        self.assertIn("TRIED BEFORE: tie", summary_md(rep2))


def raw_comp(ref, x, y, pins, w, h):
    return {"des": ref, "fp": "SOIC", "layer": 1, "rot": 0, "x": x, "y": y,
            "bbox": {"minX": x - w / 2, "minY": y - h / 2, "maxX": x + w / 2, "maxY": y + h / 2},
            "pins": [{"n": str(n), "net": net, "x": x + dx, "y": y + dy} for n, net, dx, dy in pins]}


class Cli(unittest.TestCase):
    """analyze -> rules accept -> rules check -> analyze again; history record -> analyze --history."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        os.makedirs(os.path.join(d, "work"))
        nets = [f"N{i}" for i in range(4)]
        raw = {"comps": [
            raw_comp("U1", -400, 0, [(i + 1, n, 0, 150 - i * 100) for i, n in enumerate(nets)]
                     + [(i + 5, f"X{i}", -40, 150 - i * 100) for i in range(4)], 100, 420),
            raw_comp("U2", 400, 0, [(i + 1, n, 0, -150 + i * 100) for i, n in enumerate(nets)]
                     + [(i + 5, f"Y{i}", 40, -150 + i * 100) for i in range(4)], 100, 420)]}
        with open(os.path.join(d, "work", "board.json"), "w", encoding="utf-8") as f:
            json.dump(raw, f)
        self.fp = os.path.join(d, "floorplan.json")
        self.fp_text = ('{\n  "board_half_x": 1000,\n  "board_half_y": 1000,\n  "fixed": {"U1": {"x": -400, "y": 0}},\n'
                        '  "net_rules": {"default": {"width": 5, "clearance": 6}},\n  "edge_margin": 40\n}\n')
        with open(self.fp, "w", encoding="utf-8", newline="") as f:
            f.write(self.fp_text)

    def tearDown(self):
        self.tmp.cleanup()

    def cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            try:
                rc = main(list(args))
            except SystemExit as e:  # argparse errors
                rc = e.code
        return rc, buf.getvalue()

    def analyze(self, name, *extra):
        out = os.path.join(self.d, name)
        rc, _ = self.cli("analyze", "--work", self.d, "--out", out, "--json", "--no-render", *extra)
        self.assertEqual(rc, 0)
        with open(os.path.join(out, "report.json"), encoding="utf-8") as f:
            return out, json.load(f)

    def test_rules_accept_round_trip(self):
        out, rep = self.analyze("r1")
        self.assertEqual([(r["id"], r["type"], r["ref"]) for r in rep["rules_proposed"]], [("R1", "orient", "U2")])
        self.assertEqual(self.cli("rules", "accept", "--report", out, "--ids", "R9", "--floorplan", self.fp)[0], 2)
        self.assertEqual(self.cli("rules", "accept", "--report", out, "--floorplan", self.fp)[0], 2)
        rc, txt = self.cli("rules", "accept", "--report", out, "--ids", "R1", "--floorplan", self.fp)
        self.assertEqual(rc, 0)
        self.assertIn("added   K1", txt)
        with open(self.fp + ".bak", encoding="utf-8", newline="") as f:
            self.assertEqual(f.read(), self.fp_text)
        with open(self.fp, encoding="utf-8") as f:
            text = f.read()
        spec = json.loads(text)
        self.assertEqual(list(spec), ["board_half_x", "board_half_y", "fixed", "net_rules", "edge_margin", "constraints"])
        self.assertEqual(spec["fixed"], {"U1": {"x": -400, "y": 0}})
        self.assertTrue(text.startswith('{\n  "board_half_x"'))  # same indent
        c = spec["constraints"][0]
        self.assertEqual((c["id"], c["type"], c["ref"], c["allowed"], c["source"]["rule"], c["source"]["issue"]),
                         ("K1", "orient", "U2", [180.0], "R1", "XB1"))
        # again: a duplicate, nothing written
        rc, txt = self.cli("rules", "accept", "--report", out, "--type", "orient", "--json", "--floorplan", self.fp)
        res = json.loads(txt)
        self.assertEqual((res["added"], res["skipped"][0]["reason"]), ([], "duplicate of K1"))
        with open(self.fp, encoding="utf-8") as f:
            self.assertEqual(f.read(), text)
        # check: violated until U2 is rotated
        rc, txt = self.cli("rules", "check", "--work", self.d, "--json")
        res = json.loads(txt)
        self.assertEqual((res["constraints"], [v["id"] for v in res["violations"]]), (1, ["K1"]))
        mv = os.path.join(self.d, "moves.json")
        with open(mv, "w", encoding="utf-8") as f:
            json.dump(rep["bundle"]["moves"], f)
        rc, txt = self.cli("rules", "check", "--work", self.d, "--moves", mv, "--json")
        self.assertEqual((json.loads(txt)["violations"], json.loads(txt)["penalty_mil"]), ([], 0.0))
        _, rep2 = self.analyze("r2")
        self.assertEqual(rep2["rules_proposed"], [])
        self.assertEqual([i["id"] for i in rep2["issues"] if i["kind"] == "constraint"], ["CN1"])

    def test_history_record_then_analyze(self):
        out, rep = self.analyze("r1")
        mv = os.path.join(self.d, "bundle.json")
        with open(mv, "w", encoding="utf-8") as f:
            json.dump(rep["bundle"], f)  # {"moves": [...], ...} is accepted as well
        h = os.path.join(self.d, "history.json")
        rc, txt = self.cli("history", "record", "--history", h, "--moves", mv, "--verdict", "worse", "--source",
                           "diff", "--delta", "score_route=+2.5", "--delta", "note=vias up", "--json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(txt)["delta"], {"score_route": 2.5, "note": "vias up"})
        self.assertEqual(self.cli("history", "record", "--history", h, "--moves", mv, "--verdict", "bad")[0], 2)
        _, rep2 = self.analyze("r2", "--history", h)
        self.assertEqual([t["action"] for t in rep2["tabu"]], ["dropped"])
        self.assertEqual(rep2["bundle"]["moves"], [])


if __name__ == "__main__":
    unittest.main()
