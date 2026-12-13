"""Independent geometric fixtures for via rebalancing and terminal-free spurs."""
from dataclasses import replace
import math
import unittest

from free_router.loop_prune import prune
from free_router.branch_pair import branch_reasons, editor_skew_limit, _inset, _turns, trunk_bound
from free_router.gap_repair import findings, repair
from free_router.pad_contact import register_bodies
from free_router.via_contacts import audit, complete_feeds
from free_router.model import Board, Comp, Pad, PadShape, Rules, Seg, Via
from free_router.phase import clean_corners, elbow_options
from free_router.si import run_si
from free_router.spacing import SpacingIndex, trace, separation

Z = {"Top": 0., "Inner1": .1, "Inner2": 1.4, "Bottom": 1.5}


def sample():
    return Board((-250, -250, 250, 250), list(Z), {}, routed=True,
                 rules=Rules(width=5, clearance=5), planes={"GND": ["Inner1", "Inner2"]})


class TestPhase(unittest.TestCase):
    def test_translation_with_reversed_segments_and_rotation(self):
        for tr in (lambda x, y: (x, y), lambda x, y: (-y, x), lambda x, y: (x, -y)):
            b = sample()
            b.vias = [Via("P", 0, 0, 18, 8)]
            b.segs = [Seg("P", "Top", *tr(-24, 0), 0, 0, 5), Seg("P", "Bottom", *tr(6, 6), 0, 0, 5),
                      Seg("P", "Bottom", *tr(31, 6), *tr(6, 6), 5)]
            trials = list(elbow_options(b, 0, 10))
            self.assertEqual(len(trials), 20)
            for distance, via, edits in trials:
                self.assertAlmostEqual(distance, math.hypot(via.x, via.y))
                self.assertAlmostEqual(sum(s.length for s in b.segs), sum(s.length for s in edits.values()))
                self.assertEqual(edits[1].length, b.segs[1].length)
                self.assertEqual((edits[1].x2, edits[1].y2), (edits[2].x1, edits[2].y1))
            b.segs.append(Seg("P", "Bottom", *tr(6, 6), *tr(6, 28), 5))
            self.assertFalse(list(elbow_options(b, 0, 10)))

    def test_sub_grid_deficit_and_immovable_pad_end(self):
        b = sample()
        b.segs = [Seg("P", "Top", -20, -20, -20, 0, 5), Seg("P", "Top", -20, 0, 20, 0, 5),
                  Seg("P", "Top", 20, 0, 20, -20, 5), Seg("N", "Top", -5, 9.96, 5, 9.96, 5)]
        fixed = SpacingIndex(b, ("P", "N"))
        rebuilt, actions = clean_corners(b, fixed, 5)
        self.assertEqual(len(actions), 1)
        self.assertGreaterEqual(separation(trace(rebuilt.segs[1]), trace(rebuilt.segs[3])), 5)
        self.assertEqual(b.segs[1].y1, 0)
        self.assertFalse(clean_corners(replace(b, segs=b.segs[1:]), fixed, 5)[1])
        b.vias = [Via("P", 20, 0, 15, 6)]
        self.assertFalse(clean_corners(b, fixed, 5)[1])


def loop():
    b = sample()
    for ref, x in [("J1", -130), ("J2", 130)]:
        geo = PadShape("circle", "Top", ((x, 0),), 6)
        pad = Pad(ref, "1", "LED1", x, 0, layers=frozenset({"Top"}), geometry=(geo,))
        b.comps[ref] = Comp(ref, "", x, 0, 0, (x-7, -7, x+7, 7), [pad])
    for vertices in [[(-130, 0), (0, 0), (130, 0)], [(0, 0), (0, 40), (40, 80), (0, 120), (-40, 80), (0, 40)]]:
        b.segs.extend(Seg("LED1", "Top", *a, *c, 5) for a, c in zip(vertices, vertices[1:]))
    return b


class TestPrune(unittest.TestCase):
    def test_only_dead_cycle_changes(self):
        b = loop()
        new, si, actions = prune(b, Z, run_si(b))
        self.assertEqual(actions[0]["removed"], 5)
        self.assertEqual(actions[0]["paths"][0]["delta_mm"], 0)
        self.assertEqual(new.segs, b.segs[:2])
        self.assertEqual(len(b.segs), 7)
        self.assertFalse(prune(new, Z, si)[2])

    def test_preserve_locks_vias_parallel_routes_and_interior_contacts(self):
        b = loop()
        self.assertFalse(prune(b, Z, run_si(b), ["LED1"])[2])
        for cand in (replace(b, vias=[Via("LED1", 20, 100, 18, 8)]),
                     replace(b, segs=b.segs+[Seg("LED1", "Top", 0, 120, 130, 0, 5)]),
                     replace(b, segs=b.segs+[Seg("LED1", "Top", 20, 100, 130, 0, 5)])):
            self.assertFalse(prune(cand, Z, run_si(cand))[2])


class TestBranch(unittest.TestCase):
    def test_continuous_limit_depends_on_equal_signed_shifts(self):
        def row(shift, limit=.25):
            def leg(a, b):
                return {k: dict(mm=v, endpoints=["Top", "Top"], transitions=[])
                        for k, v in [("surface", a), ("plated", b), ("tie", 2.)]}
            return dict(paths=dict(p=leg(35.2+shift, 32.+shift), n=leg(35., 33.)),
                        signed_planar_mm=.2+shift, planar_limit_mm=limit, worst_mm=1.-shift)
        bound = trunk_bound(row(0), row(.04))
        self.assertAlmostEqual(bound["lower_bound_mm"], .95)
        self.assertAlmostEqual(bound["remaining_mm"], .01)
        self.assertAlmostEqual(trunk_bound(row(0, 1.), row(.04, 1.))["lower_bound_mm"], .6)
        self.assertIsNone(trunk_bound(row(0), dict(row(.04), signed_planar_mm=.21)))

    def test_editor_budget_is_distinct_from_endpoint_budget(self):
        form = dict(differentailPairLenTolerMax=10, toleranceUnit="mil")
        conf = {"Physics": {"Differential Pair": {"pair": dict(isSetDefault=True, form=form)}}}
        limit = editor_skew_limit(dict(config=conf))
        self.assertAlmostEqual(limit, .254)
        path = dict(mm=4., endpoints=["Top", "Top"], transitions=[])
        paths = {leg: dict(surface=path, plated=path, tie=path) for leg in ["p", "n"]}
        old = dict(paths=paths, planar_limit_mm=limit, planar_total_skew_mm=.2, max_skew_mm=1.27,
                   worst_mm=.999, layer_mismatch_mm=.96, uncoupled_mid_mm=0., unpaired_vias=1)
        self.assertEqual(branch_reasons(old, dict(old, planar_total_skew_mm=.558, worst_mm=.642)),
                         ["editor_planar_skew"])
        grown = dict(paths, n=dict(paths["n"], tie=dict(path, mm=4.05)))
        self.assertEqual(branch_reasons(old, dict(old, paths=grown)), ["connector_tie_growth"])
        self.assertFalse(branch_reasons(old, dict(old, worst_mm=.947, planar_total_skew_mm=.253)))
        with self.assertRaises(ValueError):
            editor_skew_limit({})

    def test_contraction_preserves_external_anchors_on_mirrors_and_rotations(self):
        vertices = [(0, 0), (40, 40), (40, 140), (20, 160), (-80, 160), (-120, 120)]
        for tr in (lambda x, y: (x, y), lambda x, y: (-y, x), lambda x, y: (x, -y)):
            b = sample()
            b.segs = [Seg("D", "Top", *tr(*a), *tr(*c), 5) for a, c in zip(vertices, vertices[1:])]
            (_, turn), = _turns(b, 10)
            edits = _inset(b, turn, 4, SpacingIndex(b, ["D"]))
            self.assertEqual(len(edits), 5)
            self.assertLess(sum(s.length for s in edits.values()), sum(s.length for s in b.segs))
            for anchor in [vertices[0], vertices[-1]]:
                self.assertTrue(any(tr(*anchor) in trace(s).points for s in edits.values()))


class TestGapRepair(unittest.TestCase):
    def test_declared_width_and_locks(self):
        b = sample()
        dp = dict(name="PAIR", p="D+", n="D-", width_mil=5., gap_mil=5., max_skew_mm=.127)
        b.diff_pairs = [dp]
        for ref, x in [("J1", -150), ("J2", 150)]:
            pads = []
            for n, y in [("D+", 10), ("D-", 0)]:
                geom = PadShape("circle", "Top", ((x, y),), 2)
                pads.append(Pad(ref, n, n, x, y, layers=frozenset({"Top"}), geometry=(geom,)))
            b.comps[ref] = Comp(ref, "", x, 0, 0, (x-5, -5, x+5, 15), pads)
        b.segs = [Seg(p.net, "Top", -150, p.y, 150, p.y, 5.05) for p in b.comps["J1"].pads]
        row = dict(type="clearance", description="expected: 0.1270 mm, actual: 0.1257 mm",
                   items=[dict(description="Trace [D+]"), dict(description="Trace [D-]")])
        tasks = findings([row])
        self.assertEqual(len(tasks), 1)
        self.assertFalse(findings([dict(row, description="expected: 0.1270 mm, actual: 0.0100 mm")]))
        self.assertFalse(findings([dict(row, type="track_dangling")]))
        si = run_si(b)
        self.assertFalse(repair(b, Z, [], si, tasks, .05, locked=["D+"])[2][0]["accepted"])
        candidate, after, log = repair(b, Z, [], si, tasks, .05)
        self.assertTrue(log[0]["accepted"], log)
        self.assertEqual([s.w for s in candidate.segs], [5., 5.])
        self.assertEqual([s.w for s in b.segs], [5.05, 5.05])
        self.assertFalse(repair(candidate, Z, [], after, tasks, .05)[2][0]["accepted"])

    def test_body_registration_keeps_drills_and_stays_inside_pad(self):
        pin = dict(net="D", xy=(.03, 0), radius={"Top": 7.}, key="U.1")
        vias = [dict(net="D", x=0., y=0.), dict(net="D", x=.5, y=0.), dict(net="O", x=.03, y=.01)]
        log = []
        result = register_bodies([], vias, [pin], log)
        self.assertEqual(len(log), 1)
        self.assertEqual(result[0]["pts"], [(.03, 0), (0., 0.)])
        self.assertGreater(log[0]["radial_margin_mil"], 0)
        self.assertFalse(register_bodies([], vias, [dict(pin, radius={"Top": .2})], []))


class TestSupply(unittest.TestCase):
    def feed(self):
        b = sample()
        net = "VBUS_5V"
        b.source["spec"] = dict(net_rules={net: {"width": 10.}}, prewires={"vias": [
            dict(net=net, at=[x, 0], diameter=12, tag="input") for x in (0, 25)]})
        for ref, layer, x in [("J1", "Top", -50), ("J2", "Bottom", 80)]:
            geom = PadShape("circle", layer, ((x, 0),), 8)
            pad = Pad(ref, "1", net, x, 0, layers=frozenset({layer}), geometry=(geom,))
            b.comps[ref] = Comp(ref, "", x, 0, 0, (x-9, -9, x+9, 9), [pad])
        b.vias = [Via(net, x, 0, 12, 6) for x in (0, 25)]
        b.segs = [Seg(net, "Top", -50, 0, 25, 0, 10), Seg(net, "Bottom", 25, 0, 80, 0, 10)]
        return b

    def test_only_tagged_adjacent_holes_are_completed(self):
        b = self.feed()
        self.assertEqual(audit(b)["single_layer_nonplane"], [0])
        trial, si, log = complete_feeds(b, run_si(b))
        self.assertEqual(len(log), 1)
        self.assertEqual(trial.segs[-1], Seg("VBUS_5V", "Bottom", 0, 0, 25, 0, 10))
        self.assertFalse(audit(trial)["single_layer_nonplane"])
        self.assertFalse(complete_feeds(trial, si)[2])
        self.assertFalse(complete_feeds(b, run_si(b), ["VBUS_5V"])[2])
        b.source["spec"]["prewires"]["vias"][0]["tag"] = "other"
        self.assertFalse(complete_feeds(b, run_si(b))[2])

    def test_obstacle_and_drill_overlap(self):
        b = self.feed()
        b.segs.append(Seg("control", "Bottom", 12, -50, 12, 50, 5))
        self.assertFalse(complete_feeds(b, run_si(b))[2])
        b.vias.append(Via("VBUS_5V", 80, 0, 12, 6))
        self.assertEqual(audit(b)["smd_drill_overlap"], 1)


if __name__ == "__main__":
    unittest.main()
