"""Open routing from pad geometry, without a seed route."""

import unittest
from dataclasses import replace

from test_fanout_escape import pin

from free_router.bundle_job import tracks
from free_router.copper import CopperGraph, connectivity_report
from free_router.model import Board, Comp, Rules, Seg, Via
from free_router.pair_path import measure
from free_router.refine import quality
from free_router.route_pairs import route_pairs

Z = {"Top": 0.0, "Inner1": 0.13, "Inner2": 1.37, "Bottom": 1.5}


def corridor(width=62, opposite=False):
    b = Board(
        (-210, -width, 210, width),
        list(Z),
        {},
        routed=True,
        rules=Rules(width=5, clearance=5),
        planes={"GND": ["Inner1", "Inner2"]},
        diff_pairs=[
            dict(name="HOST", p="LANE+", n="LANE-", width_mil=5, gap_mil=6, speed="hs", max_skew_mm=0.127)
        ],
    )
    for i, x in enumerate((-172, 172)):
        ref = f"J{i + 1}"
        side = "Bottom" if opposite and i else "Top"
        b.comps[ref] = Comp(
            ref,
            "",
            x,
            0,
            0,
            (x - 6, -16, x + 6, 16),
            [pin(ref, j + 1, n, side, x, y, 5) for j, (n, y) in enumerate((("LANE+", 10), ("LANE-", -10)))],
            side=side,
        )
    return b


def connect(b, name, points):
    for i, (x, y) in enumerate([points[0], points[-1]]):
        ref = "R" + str(len(b.comps))
        b.comps[ref] = Comp(ref, "", x, y, 0, (x - 5, y - 5, x + 5, y + 5), [pin(ref, 1, name, "Top", x, y, 5)])
    b.segs.extend(Seg(name, "Top", *a, *q, 5) for a, q in zip(points, points[1:]))


def blocked():
    b = corridor(45)
    for n, t in [("ENABLE", 1), ("MODE", -1)]:
        connect(
            b,
            n,
            [(t * u, t * v) for u, v in [(-136, 32), (-119, 32), (-65, -22), (-56, -22), (-2, 32), (7, 32)]],
        )
    return b


def barrier():
    b = corridor(100)
    connect(b, "VBUS", [(0, -94), (0, 94)])
    b.vias = [Via("GND", x, 48, 18, 8) for x in (-66, 66)]
    return b


class TestOpenPairs(unittest.TestCase):
    def test_two_unrelated_controls_must_both_move(self):
        b = blocked()
        original = tracks(b)
        for settings in (dict(locked=["MODE"]), dict(locked=["ENABLE"]), dict(allow_controls=False)):
            out, log = route_pairs(b, Z, via_limit=0, budget=7200, **settings)
            self.assertIsNone(out)
            self.assertFalse(log["accepted"])
            self.assertEqual(tracks(b), original)
        out, log = route_pairs(b, Z, via_limit=0, budget=7200)
        self.assertTrue(log["accepted"], log)
        self.assertEqual(set(p["net"] for p in log["control_paths"]), {"ENABLE", "MODE"})
        self.assertTrue(all(p["delta_mm"] < 0 for p in log["control_paths"]))
        self.assertEqual(tracks(b), original)
        self.assertEqual(len(log["before"]["unrouted"]), 2)
        self.assertFalse(any(connectivity_report(out, CopperGraph(out)).values()))
        self.assertEqual(quality(out, out.diff_pairs[0], Z)["uncoupled_mid_mm"], 0)

    def test_keep_preplaced_pins_and_critical_net_frozen(self):
        from free_router.control_maze import eligible

        b = blocked()
        b.source["spec"] = {"analysis": {"si_critical": ["^ENABLE$"]}, "prewires": {"wires": [{"net": "MODE"}]}}
        self.assertFalse(eligible(b, ()))
        q, _ = route_pairs(b, Z, budget=2000)
        self.assertIsNone(q)
        b.source["spec"] = {"prewires": {"vias": [{"net": "LANE+"}]}}
        with self.assertRaisesRegex(ValueError, "protected target"):
            route_pairs(b, Z)

    def test_layer_crossing_is_coupled_and_uses_real_returns(self):
        b = barrier()
        both, log = route_pairs(b, Z, budget=7600)
        self.assertIsNotNone(both, log)
        p = measure(both, both.diff_pairs[0], Z)
        self.assertEqual(p["p"]["vias"], 2)
        self.assertTrue(p["symmetric"])
        self.assertAlmostEqual(p["skew_mm"], 0, places=5)
        self.assertEqual(log["metrics"]["si_return_checked"], 4)
        self.assertEqual(log["metrics"]["si_return_missing"], 0)
        self.assertEqual([v for v in both.vias if v.net == "GND"], b.vias)
        self.assertEqual([s for s in both.segs if s.net == "VBUS"], b.segs)
        self.assertIsNone(route_pairs(b, Z, via_limit=0, budget=1500)[0])
        b.source["spec"] = {"net_rules": {"LANE-": {"layers": ["TopLayer"]}}}
        self.assertIsNone(route_pairs(b, Z, budget=1500)[0])

    def test_ground_stitches_only_when_needed_permitted_and_supported(self):
        b = corridor(opposite=True)
        new, r = route_pairs(b, Z, budget=1000, via_size=(18, 8))
        self.assertTrue(r["accepted"], r)
        self.assertEqual(len(new.vias), 4)
        self.assertTrue(all(m["reason"] == "stitch" and m["net"] == "GND" for m in r["pairs"][0]["moves"]))
        self.assertEqual(len(r["return_paths"]), 2)
        self.assertTrue(all(not t["missing"] for t in r["return_paths"]))
        for kwargs in [dict(locked=["GND"]), dict(via_limit=0)]:
            refused, log = route_pairs(b, Z, budget=340, via_size=(18, 8), **kwargs)
            self.assertIsNone(refused)
            self.assertFalse(log["pairs"])
        self.assertFalse(b.vias)
        self.assertIsNone(route_pairs(b, Z, budget=500)[0])

    def test_partial_leg_is_removed_as_a_unit_without_disturbing_original(self):
        b = corridor()
        b.segs = [Seg("LANE+", "Top", -172, 10, -30, 10, 5), Seg("LANE-", "Top", -172, -10, 172, -10, 5)]
        out, r = route_pairs(b, Z)
        self.assertTrue(r["accepted"])
        self.assertEqual(r["ripped_up"], dict(lines=2, vias=0))
        self.assertEqual(len(r["before"]["unrouted"]), 1)
        self.assertNotIn(b.segs[0], out.segs)
        self.assertEqual(len(b.segs), 2)
        self.assertTrue(measure(out, b.diff_pairs[0], Z)["symmetric"])
        self.assertIsNone(route_pairs(out, Z)[0])

    def test_limit_and_unrelated_disconnect_do_not_commit(self):
        b = corridor()
        for budget in (1, 10, 50):
            q, log = route_pairs(b, Z, budget=budget)
            self.assertIsNone(q)
            self.assertLessEqual(sum(log["searches"][0]["checks"].values()), budget)
        with self.assertRaisesRegex(ValueError, "Locked"):
            route_pairs(b, Z, locked=["LANE-"])
        connect(b, "AUX", [(-80, -40), (90, -40)])
        b.segs.clear()
        for config in (dict(locked=["AUX"]), dict(allow_controls=False)):
            q, r = route_pairs(b, Z, **config)
            self.assertIsNone(q)
            self.assertEqual(r["unhandled"], ["AUX"])
        q, r = route_pairs(b, Z)
        self.assertTrue(r["accepted"], r)
        self.assertEqual(r["signal_targets"], ["AUX"])
        self.assertEqual(len(r["pairs"]), 1)
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))

    def test_reflection_and_rotation_compensate_grid_phase(self):
        b = corridor()
        for part in b.comps.values():
            for p in part.pads:
                p.x, p.y = p.y - 121.43, p.x + 33.625
                p.geometry = (replace(p.geometry[0], points=((p.x, p.y),)),)
        b.outline = (-180, -180, -62, 243)
        new, log = route_pairs(b, Z, budget=2000)
        self.assertTrue(log["accepted"], log)
        self.assertTrue(measure(new, new.diff_pairs[0], Z)["symmetric"])
        self.assertFalse(any(connectivity_report(new, CopperGraph(new)).values()))

    def test_branch_failure_does_not_expose_prior_solution(self):
        b = barrier()
        # Start with a separate legal longer pair, then block the shorter one.
        for i, x in enumerate((-196, 196)):
            ref = f"U{i + 1}"
            b.comps[ref] = Comp(
                ref,
                "",
                x,
                60,
                0,
                (x - 8, 42, x + 8, 76),
                [pin(ref, j + 1, n, "Bottom", x, y, 5) for j, (n, y) in enumerate((("A+", 70), ("A-", 50)))],
                side="Bottom",
            )
        b.diff_pairs.append(dict(b.diff_pairs[0], p="A+", n="A-", name="A"))
        b.vias = []
        q, r = route_pairs(b, Z, budget=1200, via_limit=0, backtracks=1)
        self.assertIsNone(q)
        self.assertEqual(r["pairs"], [])
        self.assertEqual(r["targets"], ["A", "HOST"])
        self.assertEqual([entry["name"] for entry in r["searches"]], ["A", "HOST", "HOST"])
        self.assertEqual(r["backtracks"], 1)
        self.assertEqual(len(b.segs), 1)

    def test_optional_antipad_envelope_checks_both_insertion_orders(self):
        from free_router.spacing import SpacingIndex, trace
        from free_router.via_relief import hole

        base = corridor()
        line = Seg("LANE+", "Top", -80, 0, 80, 0, 5)
        via = Via("AUX", 0, 19, 18, 8)
        self.assertIsNone(SpacingIndex(replace(base, segs=[line])).blocker(hole(via)))
        guarded = replace(base, source={"pair_reference_gap": 9.35})
        self.assertIsNotNone(SpacingIndex(replace(guarded, segs=[line])).blocker(hole(via)))
        self.assertIsNotNone(SpacingIndex(replace(guarded, vias=[via])).blocker(trace(line)))
        for n in ("LANE-", "GND"):
            self.assertIsNone(SpacingIndex(replace(guarded, segs=[line])).blocker(hole(replace(via, net=n))))
        with self.assertRaises(ValueError):
            route_pairs(base, Z, reference_gap=float("nan"))

    def test_octagonal_reference_near_a_turn(self):
        from free_router.route_pairs import _reference_conflict
        from free_router.spacing import SpacingIndex, trace
        from free_router.via_relief import hole

        wire = Seg("LANE+", "Top", -45, 0, 0, 0, 5)
        v = Via("AUX", 21, 9, 18, 8)
        normal = replace(corridor(), source={"pair_reference_gap": 11})
        strict = replace(normal, source=dict(normal.source, octagonal_reference=True))
        self.assertIsNone(SpacingIndex(replace(normal, vias=[v])).blocker(trace(wire)))
        for net, blocked in (("LANE-", False), ("GND", False), ("AUX", True)):
            via = replace(v, net=net)
            a = SpacingIndex(replace(strict, vias=[via])).blocker(trace(wire))
            b = SpacingIndex(replace(strict, segs=[wire])).blocker(hole(via))
            self.assertEqual(bool(a), blocked)
            self.assertEqual(bool(b), blocked)
            conflict = _reference_conflict(replace(strict, segs=[wire], vias=[via]), 11)
            self.assertEqual(bool(conflict), blocked)
            if blocked:
                self.assertAlmostEqual(conflict["gap_mil"], 30 / 2 ** 0.5 - 11.5)
        self.assertIsNone(SpacingIndex(replace(strict, vias=[v])).blocker(trace(replace(wire, net="DATA"))))
        with self.assertRaisesRegex(ValueError, "positive reference"):
            route_pairs(normal, Z, octagonal_reference=True)

    def test_octagonal_reference_other_pair_and_exact_limit(self):
        from free_router.route_pairs import _reference_conflict
        from free_router.spacing import SpacingIndex, trace

        b = corridor()
        b.source.update(pair_reference_gap=11, octagonal_reference=True)
        b.diff_pairs.append(dict(name="PEER", p="OTHER+", n="OTHER-"))
        b.segs = [Seg("OTHER-", "Bottom", -45, 0, 0, 0, 5)]
        for x, blocked in ((22.5, False), (22.49, True), (-67.5, False), (-67.49, True)):
            b.vias = [Via("LANE+", x, 0, 18, 8)]
            self.assertEqual(bool(_reference_conflict(b, 11)), blocked)
            self.assertEqual(bool(SpacingIndex(b).blocker(trace(b.segs[0]))), blocked)

    def test_move_isolated_ground_only_when_available(self):
        b = corridor(35)
        b.vias = [Via("GND", 0, 0, 18, 8)]
        q, r = route_pairs(b, Z, budget=2100, via_limit=0)
        self.assertTrue(r["accepted"], r)
        self.assertNotEqual(q.vias, b.vias)
        self.assertEqual(len(q.vias), 1)
        self.assertEqual(r["pairs"][0]["moves"][0]["reason"], "blocker")
        for k in (dict(locked=["GND"]), {}):
            if not k:
                b.source["spec"] = {"prewires": {"vias": [{"net": "GND", "at": [0, 0]}]}}
            self.assertIsNone(route_pairs(b, Z, via_limit=0, budget=1800, **k)[0])
