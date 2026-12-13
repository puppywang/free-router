"""Synthetic mirrored contacts, drill rules, frozen lands and real plane openings."""

import unittest
from collections import Counter
from dataclasses import replace

from test_fanout_escape import pin
from test_route_pairs import Z, corridor

from bench.withhold_pairs import without_wiring
from free_router import branch_route as br
from free_router.dsn import read_dsn
from free_router.freeze import through_stacks
from free_router.model import Via
from free_router.route_pairs import route_pairs
from free_router.route_returns import _annulus, _fills
from free_router.si import _touch_layers


def fixture():
    b = corridor(140)
    b.diff_pairs[0]["max_skew_mm"] = 1.27
    b.source.update(editor_skew_mm=0.254, hole_gap_mil=11.8, branch_vias=[(18, 8), (15, 7)])
    b.comps["J1"].x = -190
    jack = b.comps["J2"]
    jack.pads = [pin(jack.ref, i + 1, p.net, "Top", 110, p.y, 6) for i, p in enumerate(jack.pads)]
    jack.pads.extend([pin(jack.ref, i + 3, p.net, "*", 160, -1.57 * p.y, 10) for i, p in enumerate(jack.pads)])
    return b


class TestBranchRoute(unittest.TestCase):
    def test_back_wrap_shares_layer_and_reduces_tie_imbalance(self):
        b = fixture()
        dp = b.diff_pairs[0]
        _, surface, plated = br.rows(b, dp)
        x, y = br._axes(surface, plated)

        def tie(balance, compact=False):
            route = next(
                br._fanout(
                    surface, plated, x, y, 5, 6, (18, 8), backside=True, balance=balance, compact=compact
                )
            )
            self.assertEqual(route.segs[0].layer, "Bottom")
            self.assertEqual(len(route.vias), 2)
            for contact in surface:
                self.assertTrue(
                    any(
                        s.net == contact.net and s.layer == "Top" and (s.x2, s.y2) == (contact.x, contact.y)
                        for s in route.segs
                    )
                )
            return abs(sum(s.length * (1 if s.net == dp["p"] else -1) for s in route.segs))

        self.assertLess(tie(True), tie(False))
        self.assertLess(tie(True, True), tie(True))

    def test_joint_endpoint_score_avoids_long_trunk_tuning_on_either_polarity(self):
        for sense in (-1, 1):
            # Opposite wrap gives smaller post-tuning skew, but requires
            # changing the signed trunk length by almost 60 mil.
            choices = [(sense * delta, i) for i, delta in enumerate((-37, 44, 39, 45, 47, 48))]
            order = list(br._rank_ties(choices, -30 * sense, 0.254, lambda t: t[1]))
            self.assertEqual(order[0], choices[2])
            self.assertTrue(set(choices[:4]).issubset(order))
            self.assertEqual(len(order), len(set(order)))

    def test_compact_ties_keep_legacy_shapes_and_obey_generator_limit(self):
        b = fixture()
        d = b.diff_pairs[0]
        _, surface, plated = br.rows(b, d)

        def choices(enabled, limit):
            log = dict(checks=Counter())
            board = replace(b, source=dict(b.source, compact_ties=enabled))
            ties = br._ties(board, d, surface, plated, [(18, 8)], (), log, limit)
            self.assertLessEqual(log["checks"]["connector"], limit)
            return {(round(delta, 5), round(length, 5)) for delta, length, _, _ in ties}

        legacy = choices(False, 4000)
        self.assertTrue(legacy)
        self.assertLess(legacy, choices(True, 4000))
        self.assertEqual(choices(False, 48), choices(True, 48))

    def test_strip_only_explicit_dsn_wiring(self):
        src = (
            b"(pcb target (library (padstack v)) (network (net x)) (wiring (via v 0 0 (net x)) (wire (net y))))"
        )
        clean, count = without_wiring(src)
        self.assertEqual(clean, b"(pcb target (library (padstack v)) (network (net x)))")
        self.assertEqual(count, 2)
        self.assertEqual(without_wiring(clean), (clean, 0))

    def test_rotated_connector_and_mirror_order(self):
        b = fixture()
        d = b.diff_pairs[0]
        source, surface, plated = br.rows(b, d)
        self.assertEqual(br._axes(surface, plated), ((0, -1), (1, 0)))
        log = {"checks": Counter()}
        ties = br._ties(b, d, surface, plated, b.source["branch_vias"], (), log, 4000)
        self.assertTrue(ties)
        for _, _, hits, route in ties:
            self.assertFalse(hits)
            self.assertEqual({v.net for v in route.vias}, {d["p"], d["n"]})
            self.assertEqual(len(route.vias), 2)
            for v in route.vias:
                self.assertLess(v.x, surface[0].x)
                self.assertEqual({s.layer for s in route.segs if s.net == v.net}, {"Top", "Bottom"})
        b.comps["J2"].pads[-1].y = -30
        with self.assertRaisesRegex(ValueError, "reversed"):
            br.rows(b, d)

    def test_no_partial_or_implicit_replacement(self):
        b = fixture()
        opts = dict(placement_limit=0, relief_limit=0, backtracks=0)
        for limit in (0, 1):
            out, r = route_pairs(b, Z, via_limit=limit, **opts)
            self.assertIsNone(out)
            self.assertTrue(r["searches"][0]["rejected"])
        with self.assertRaisesRegex(ValueError, "protected"):
            route_pairs(b, Z, locked=["LANE-"], **opts)
        b.vias.append(Via("LANE+", 0, 0, 18, 8))
        with self.assertRaisesRegex(ValueError, "entirely open"):
            route_pairs(b, Z, **opts)

    def test_hole_rule_applies_to_same_net_and_pads(self):
        b = fixture()
        plated = b.comps["J2"].pads[-1]
        v = Via(plated.net, plated.x - 20.29, plated.y, 15, 7)
        with self.assertRaisesRegex(ValueError, "plated pad"):
            br.safe_drills(b, [v])
        b.vias = [Via("GND", 0, 0, 18, 8)]
        with self.assertRaisesRegex(ValueError, "Hole-to-hole"):
            br.safe_drills(b, [Via("GND", 19, 0, 15, 7)])
        br.safe_drills(b, [Via("GND", 20, 0, 15, 7)])
        b.source["via_bounds_mil"] = ((15, 7), (30, 16))
        with self.assertRaisesRegex(ValueError, "editor dimensions"):
            br.safe_drills(b, [Via("GND", 35, 0, 14, 6)])
        b.source.pop("hole_gap_mil")
        with self.assertRaisesRegex(ValueError, "Missing"):
            br.safe_drills(b, [v])

    def test_via_near_pad_corner_does_not_touch_all_layers(self):
        b = fixture()
        p = b.comps["J2"].pads[-1]
        for offset, touches in [(16, False), (10, True)]:
            v = Via(p.net, p.x + offset, p.y + offset, 15, 7)
            self.assertEqual(_touch_layers(b, v, {}, {p.net: [p]}), set(b.layers) if touches else set())

    def test_editor_rules_and_units(self):
        def spec(unit, **form):
            return {"rule": dict(isSetDefault=True, unit=unit, form=form)}

        physics = {
            "Via Size": spec(
                "mil",
                viaInnerdiameterMin=7,
                viaOuterdiameterMin=15,
                viaInnerdiameterDefault=8,
                viaOuterdiameterDefault=18,
                viaInnerdiameterMax=80,
                viaOuterdiameterMax=150,
            ),
            "Differential Pair": spec("mil", differentailPairLenTolerMax=10),
        }
        cfg = {"Physics": physics, "Spacing": {"Other Spacing": spec("mm", hole2Hole=0.3)}}
        rules = {"config": cfg}
        profile = br.editor_profile(rules)
        self.assertAlmostEqual(profile["editor_skew_mm"], 0.254)
        self.assertAlmostEqual(profile["hole_gap_mil"], 0.3 / 0.0254)
        self.assertEqual(profile["branch_vias"], [(18, 8), (15, 7)])
        physics["Via Size"]["rule"]["form"]["viaInnerdiameterMin"] = 12
        self.assertNotIn("branch_vias", br.editor_profile(rules))
        cfg["Spacing"]["Other Spacing"] = spec("mm", hole2Hole=-1)
        with self.assertRaisesRegex(ValueError, "hole-to-hole"):
            br.editor_profile(rules)

    def test_frozen_dsn_has_matching_through_land_on_each_layer(self):
        raw = """(pcb test (unit mm)
        (structure (layer Top)(layer Inner1)(layer Bottom)(via v))
        (library (padstack v (shape (circle signal .4572)))))"""
        b = fixture()
        b.vias = [Via("A", 0, 0, 18, 8), Via("B", 25, 0, 15, 7)]
        text, added = through_stacks(raw, b)
        self.assertEqual(added, [15])
        self.assertEqual(through_stacks(text, b), (text, []))
        self.assertNotIn("frozen_through", raw)
        pad = read_dsn(text)["padstacks"]["frozen_through_0"]
        self.assertEqual(pad["layers"], {"Top", "Inner1", "Bottom"})
        for shape in pad["shapes"]:
            self.assertAlmostEqual(shape.radius, 7.5)
        b.vias[1] = replace(b.vias[1], drill=15)
        with self.assertRaisesRegex(ValueError, "dimensions"):
            through_stacks(raw, b)

    def test_return_disk_cannot_intersect_plane_window(self):
        raw = """(pcb test (unit mil) (structure
             (plane GND (polygon In1.Cu 0 0 0 100 0 100 100 0 100)
              (window (polygon In1.Cu 0 40 40 60 40 60 60 40 60)))))"""
        fills = _fills(raw, "GND", (20, 10))
        self.assertIn("Inner1", fills)
        self.assertFalse(_annulus(fills, ["Inner1", "Inner2"], (45, 60), 8))
        for site, passed in [
            ((45, 60), True),
            ((55, 60), False),
            ((70, 60), False),
            ((27, 60), False),
            ((1000, 60), False),
        ]:
            self.assertEqual(_annulus(fills, ["Inner1"], site, 8), passed, site)
