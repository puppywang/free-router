"""Board-independent examples of rerouting a tapped branch across several layers."""

import unittest
from dataclasses import replace
from unittest.mock import patch

from test_fanout_escape import boxes, filled, pin

from free_router.fanout_escape import Space, path_changes
from free_router.joint_escape import joint_escape
from free_router.model import Board, Comp, Rules, Seg, Via
from free_router.paired_clearance import clear_pair
from free_router.plane_evidence import antipad_clearance, trace_reference
from free_router.si import run_si
from free_router.via_contacts import audit
from free_router.via_relief import hole

Z = {"Top": 0.0, "Inner1": 0.1, "Inner2": 0.7, "Inner3": 0.8, "Inner4": 1.4, "Bottom": 1.5}
F = "SENSE"
T = "STATUS"


def fixture():
    b = Board(
        (-250, -250, 250, 250),
        list(Z),
        {},
        routed=True,
        rules=Rules(width=5, clearance=5),
        planes={"GND": ["Inner1", "Inner4"]},
    )
    b.comps["R99"] = Comp(
        "R99",
        "R0402",
        20,
        0,
        0,
        (-9, -9, 49, 9),
        [pin("R99", 1, F, "Top", 0, 0), pin("R99", 2, T, "Top", 40, 0)],
    )
    for name, net, side, x, y in [
        ("U1", F, "Bottom", 0, -180),
        ("U2", T, "Top", -45, 120),
        ("U3", T, "Top", 110, 120),
    ]:
        b.comps[name] = Comp(
            name, "", x, y, 0, (x - 10, y - 10, x + 10, y + 10), [pin(name, 1, net, side, x, y)], side=side
        )
    b.vias = [
        Via(n, x, y, 18, 8) for n, x, y in [(F, 0, -120), (F, 0, 0), (T, -45, 120), (T, 40, 205), (T, 40, 0)]
    ]
    b.segs = [
        Seg(F, "Bottom", 0, -180, 0, -120, 5),
        Seg(F, "Inner2", 0, -120, 0, 0, 5),
        Seg(T, "Top", -45, 120, 110, 120, 5),
        Seg(T, "Inner2", -45, 120, 40, 205, 5),
        Seg(T, "Inner3", 40, 205, 40, 0, 5),
    ]
    return b


@patch("free_router.joint_escape._envelopes", boxes)
class TestTree(unittest.TestCase):
    def test_change_branch_point_and_remove_relay(self):
        b = fixture()
        q, _, r = joint_escape(b, Z, run_si(b), gap=9.35, radius=24)
        self.assertEqual(r["after"], 0, r)
        self.assertEqual(r["before"], 3)
        self.assertEqual(len(q.vias), 4)
        self.assertFalse(audit(q)["single_layer_nonplane"])
        self.assertEqual(len(r["actions"][0]["paths"]), 4)
        self.assertLess(len(path_changes(b, q, T, Z, 0.05)[-1]["after_spans"]), 3)
        self.assertEqual(len(b.vias), 5)
        self.assertEqual(audit(b)["smd_drill_overlap"], 3)

    def test_locks_and_expired_search_do_not_leak_partial_changes(self):
        b = fixture()
        for settings in [
            dict(locked=[T]),
            dict(locked_parts=["R99"]),
            dict(locked_parts=["U2"]),
            dict(budget=1),
        ]:
            q, _, r = joint_escape(b, Z, run_si(b), gap=9.35, **settings)
            self.assertIs(q, b)
            self.assertEqual(r["after"], r["before"])
        b.source["spec"] = {"prewires": {"vias": [{"net": F, "at": [0, -120]}]}}
        self.assertIs(joint_escape(b, Z, run_si(b), gap=9.35)[0], b)

    def test_short_bend_at_last_via_does_not_depend_on_enumeration(self):
        b = fixture()
        env = Space(b, F, {1}, {1})
        v = Via(F, 30, -56, 18, 8)
        ls = [Seg(F, "Inner2", 80, -114, 30, -64, 5), Seg(F, "Inner2", 30, -64, 30, -56, 5)]
        self.assertTrue(env.legal(ls, [hole(v)]))
        self.assertTrue(env.legal(ls[::-1], [hole(v)]))
        self.assertFalse(env.legal(ls[:1], [hole(v)]))


class TestPlaneProjection(unittest.TestCase):
    def test_radii_from_source(self):
        self.assertEqual(antipad_clearance(filled(), "GND", ["Inner1"], 18), {"Inner1": 11.0})
        with self.assertRaises(ValueError):
            antipad_clearance(filled(antipad=7.5), "GND", ["Inner1"], 18)

    def test_trace_width_over_a_cutout_despite_both_endpoints_being_clear(self):
        s = Seg("D+", "Top", 15, 132, 170, 132, 5)
        with self.assertRaisesRegex(ValueError, "crosses"):
            trace_reference(filled(), "GND", "Inner1", [s])
        q = replace(s, y1=136, y2=136)
        proof = trace_reference(filled(), "GND", "Inner1", [q])
        self.assertAlmostEqual(proof[0]["margin_mil"], 3.5, delta=0.02)


def coupled():
    b = fixture()
    b.comps = {}
    b.segs = []
    b.vias = []
    b.diff_pairs = [dict(p="D+", n="D-", width_mil=5, gap_mil=7, name="BUS", max_skew_mm=0.127)]
    for leg, x, y in [("D+", 0, 0), ("D-", -5, 12)]:
        pts = [(u + x, v + y) for u, v in ((0, 0), (50, 50), (150, 50), (200, 100))]
        for i, (a, c) in enumerate([pts[0], pts[-1]]):
            ref = "J" + str(i)
            part = b.comps.setdefault(ref, Comp(ref, "", a, c, 0, (a - 10, c - 4, a + 4, c + 16), []))
            part.pads.append(pin(ref, 2 if x else 1, leg, "Top", a, c, 3))
        if x:
            pts.reverse()
        b.segs.extend(Seg(leg, "Top", *a, *c, 5) for a, c in zip(pts, pts[1:]))
    b.vias = [Via("AUX", 100, 82, 18, 8)]
    return b


class TestCoupledMove(unittest.TestCase):
    def test_antipad_can_move_both_legs_only(self):
        b = coupled()
        q, row = clear_pair(b, b.vias[0], Z, {"D+", "D-"}, 9.35, set(), 4)
        self.assertTrue(row)
        self.assertEqual(row["delta_mil"], [-1.0, -1.0])
        self.assertEqual(len([s for s in q.segs if s not in b.segs]), 6)
        for leg in ("p", "n"):
            self.assertAlmostEqual(row["before"]["path"][leg]["mm"], row["after"]["path"][leg]["mm"])
        for locked in ({"D+"}, {"D-"}):
            with self.assertRaises(ValueError):
                clear_pair(b, b.vias[0], Z, {"D+", "D-"}, 9.35, locked, 4)

    def test_no_motion_when_not_required(self):
        b = coupled()
        q, row = clear_pair(b, b.vias[0], Z, {"D+", "D-"}, 7.5, set(), 4)
        self.assertIs(q, b)
        self.assertIsNone(row)


class TestTunedSlide(unittest.TestCase):
    def test_jog_retains_length_under_axis_and_direction_changes(self):
        from free_router.tuned_slide import _edits

        for axis, across, along in [(0, 1, 1), (1, -1, 1), (0, -1, -1), (1, 1, -1)]:

            def project(x, y):
                p = x * across, y * along
                return p[::-1] if axis else p

            b = coupled()
            b.segs = []
            b.vias = []
            first = [(0, 0), (20, 20), (20, 60), (12, 68), (12, 84), (20, 92), (20, 190)]
            other = [(12, 0), (32, 20), (32, 135), (75, 178)]
            for net, vertices in (("D+", first), ("D-", other[::-1])):
                b.segs.extend(
                    Seg(net, "Top", *project(*p), *project(*q), 5) for p, q in zip(vertices, vertices[1:])
                )
            changes = list(_edits(b, b.diff_pairs[0], "Top", axis, across, along, 0, 50, 5))
            self.assertEqual(len(changes), 5)
            for cut, wires, shift in changes:
                self.assertEqual(len(cut), 9)
                for net in ("D+", "D-"):
                    self.assertAlmostEqual(
                        sum(s.length for s in b.segs if s.net == net),
                        sum(s.length for s in wires if s.net == net),
                    )
                starts = {(s.x1, s.y1) for s in wires}
                self.assertIn(project(12 - shift, 68), starts)
                self.assertIn(project(12 - shift, 84), starts)
            b.source["spec"] = {
                "prewires": {"wires": [dict(net="D+", layer="Top", points=[project(20, 20), project(20, 60)])]}
            }
            self.assertFalse(list(_edits(b, b.diff_pairs[0], "Top", axis, across, along, 0, 50, 5)))

    def test_collinear_subtraction_keeps_new_extent_and_other_layer(self):
        from free_router.plane_evidence import _new_spans

        b = fixture()
        src = Seg(F, "Top", 80, 0, 0, 0, 5)
        b.segs = [Seg(F, "Top", 30, 0, 50, 0, 5), Seg(F, "Bottom", 10, 0, 30, 0, 5)]
        spans = _new_spans(b, src)
        self.assertEqual([(s.x1, s.x2) for s in spans], [(80, 50), (30, 0)])
        self.assertEqual(_new_spans(b, b.segs[0]), [])

    def test_ambiguous_ground_connections_fail_closed(self):
        from free_router.junction_escape import _walk

        b = fixture()
        pad = b.pad("R99.1")
        b.segs.extend(
            [Seg(F, "Top", 0, 0, 0, 15, 5), Seg(F, "Top", 0, 15, 5, 20, 5), Seg(F, "Top", 0, 15, -5, 20, 5)]
        )
        with self.assertRaisesRegex(ValueError, "Shared"):
            _walk(b, pad, "Top")


class TestEscapeReadback(unittest.TestCase):
    def test_duplicate_pin_numbers_do_not_hide_changed_geometry(self):
        from free_router.escape_readback import _parts

        old, actual = fixture(), fixture()
        for board in (old, actual):
            part = board.comps["U1"]
            part.pads.append(replace(part.pads[0], x=80))
        actual.comps["U1"].pads.reverse()
        self.assertEqual(_parts(old, actual, []), [])
        actual.comps["U1"].pads[0] = replace(actual.comps["U1"].pads[0], x=81)
        with self.assertRaisesRegex(ValueError, "DSN pad geometry"):
            _parts(old, actual, [])

    def test_pair_translation_cannot_rewrite_trace_width(self):
        b = coupled()
        b.segs[0] = replace(b.segs[0], w=4.9)
        with self.assertRaises(ValueError):
            clear_pair(b, b.vias[0], Z, {"D+", "D-"}, 9.35, set(), 4)

    def test_changed_clearances_reject_even_when_copper_matches(self):
        from free_router.escape_readback import readback_work

        b = fixture()
        b.source.update(spec={}, editor_gaps={("Via", "Via"): 6.0})
        files = dict.fromkeys(("board", "dsn", "tracks", "floorplan"), __file__)
        with (
            patch("free_router.escape_readback.find_inputs", return_value=files),
            patch("free_router.escape_readback.load_workdir", return_value=b),
            self.assertRaisesRegex(ValueError, "spacing matrix"),
        ):
            readback_work(".", None, "", b, b, {}, Z, [], {})
