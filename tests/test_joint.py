"""Synthetic multinet cases, independent of saved boards and editor sessions."""
from dataclasses import replace
import json
import unittest

from free_router.joint import balance, solve
from free_router.model import Board, Comp, Pad, PadShape, Rules, Seg, Via
from free_router.native_patch import coalesce, plan, verify, FIELDS
from free_router.paired_channel import Channel
from free_router.pair_path import measure
from free_router.shunt import _trim, shorten
from free_router.via_relief import relocate

Z = {"Top": 0., "Inner1": .15, "Inner2": 1.4, "Bottom": 1.55}
DP = dict(name="data", p="A", n="B", max_skew_mm=.127, width_mil=5.45, gap_mil=6.05)


def pad(ref, net, x, y, layer="Top"):
    geom = PadShape("circle", layer, ((x, y),), 3)
    return Pad(ref, net, net, x, y, layers=frozenset({layer}), geometry=(geom,))


def fixture():
    return Board((-1200, -1200, 1200, 1200), list(Z), {}, routed=True, diff_pairs=[DP],
                 rules=Rules(width=5.45, clearance=6.05), planes={"GND": ["Inner1", "Inner2"]})


def bus(orient):
    b = fixture()
    for ref, layer, locs in (("Q", "Top", [(180, -750), (192, -738)]),
                             ("J", "*", [(16, 0), (-16, 0)])):
        pads = [pad(ref, n, *orient(x, y), layer) for n, (x, y) in zip("AB", locs)]
        b.comps[ref] = Comp(ref, "", 0, 0, 0, (0, 0, 1, 1), pads)
    b.segs = [Seg("bus", "Top", *orient(-200, -330), *orient(550, -330), 6)]
    b.vias = [Via("GND", *orient(-300, -900), 18, 8)]
    return b


class ChannelSearch(unittest.TestCase):
    def test_mirror_rotation_and_physical_spans(self):
        for orient in (lambda x, y: (x, y), lambda x, y: (-y, x), lambda x, y: (-x, y)):
            b = bus(orient)
            channel = Channel(b, DP, 500)
            route, moves = next(channel.proposals())
            self.assertFalse(moves)
            self.assertLessEqual(channel.states, 500)
            built = replace(b, segs=b.segs+route.segs, vias=b.vias+route.vias)
            path = measure(built, DP, Z)
            self.assertTrue(path["symmetric"])
            self.assertEqual(path["p"]["vias"], 2)
            self.assertLess(max(path["via_separations_mil"]), 60)
            self.assertEqual(len(b.segs), 1)

    def test_budget_and_locked_target(self):
        b = bus(lambda x, y: (x, y))
        search = Channel(b, DP, 3)
        self.assertFalse(list(search.proposals()))
        self.assertEqual(search.states, 3)
        with self.assertRaisesRegex(ValueError, "Locked"):
            solve(b, DP, Z, locked=["A"])

    def test_tune_physical_short_leg(self):
        b = fixture()
        for ref, x in (("X", 0), ("Y", 350)):
            pads = [pad(ref, "A", x, 0), pad(ref, "B", x+10 if x else x, 20)]
            b.comps[ref] = Comp(ref, "", x, 0, 0, (x, 0, x+10, 20), pads)
        b.segs = [Seg("A", "Top", 0, 0, 350, 0, 5.45), Seg("B", "Top", 0, 20, 360, 20, 5.45)]
        tuned, evidence = next(balance(b, DP, Z))
        self.assertEqual(evidence["net"], "A")
        self.assertAlmostEqual(measure(tuned, DP, Z)["skew_mm"], 0, places=6)
        self.assertAlmostEqual(measure(b, DP, Z)["skew_mm"], .254)


class Relief(unittest.TestCase):
    def test_both_arms_reconnected_and_mate_locked(self):
        b = fixture()
        for n, y in zip("AB", [0, 28]):
            b.segs.extend([Seg(n, "Top", -90, y, 0, y, 5.45), Seg(n, "Bottom", 0, y, 90, y, 5.45)])
            b.vias.append(Via(n, 0, y, 18, 8))
        b.segs.append(Seg("X", "Top", -8, -40, -8, 16, 5.45))
        self.assertEqual(relocate(b, {0}, {"B"}, [], 60), (None, []))
        updated, changes = relocate(b, {0}, set(), [], 60)
        self.assertEqual({m["net"] for m in changes}, {"A", "B"})
        for i, via in enumerate(updated.vias):
            arms = updated.segs[2*i:2*i+2]
            self.assertTrue(all(s.x1 == via.x and s.y1 == via.y for s in arms))
            self.assertAlmostEqual(sum(s.length for s in arms), 180)
        self.assertEqual(b.vias[0].x, 0)

    def test_stitch_return_and_segment_contact(self):
        b = fixture()
        b.vias = [Via("GND", 0, 0, 18, 8)]
        self.assertIsNone(relocate(b, {0}, (), [(0, 0)], 1)[0])
        updated, actions = relocate(b, {0}, (), [(0, 0)], 6)
        self.assertEqual(len(actions), 1)
        self.assertNotEqual(updated.vias, b.vias)
        b.segs.append(Seg("GND", "Top", -20, 0, 20, 0, 5))
        self.assertIsNone(relocate(b, {0}, (), [], 50)[0])

    def test_passive_trim_keeps_far_half_and_respects_locks(self):
        b = fixture()
        start = pad("C9", "osc", 0, 0)
        b.comps["C9"] = Comp("C9", "", 0, 10, 0, (-8, -8, 8, 28), [start, pad("C9", "GND", 0, 20)])
        b.segs = [Seg("osc", "Top", 200, 0, 0, 0, 6)]
        removed, keep, join = _trim(b, start, (150, 1))
        self.assertEqual((removed, join, keep[0].length), ([0], (150, 0), 50))
        for key in ("C9", "GND", "osc"):
            with self.assertRaisesRegex(ValueError, "Fixed"):
                shorten(b, {"to": start.key}, locked=[key])


def source(rows, locked=False, doc="pcb"):
    lines = ['{"type":"DOCHEAD"}||' + json.dumps({"docType": "PCB", "uuid": doc}) + "|"]
    for i, row in enumerate(rows):
        data = dict(zip(FIELDS["LINE"], row), locked=locked)
        lines.append(json.dumps(dict(id=str(i), type="LINE")) + "||" + json.dumps(data) + "|")
    return "\n".join(lines)


class NativePatch(unittest.TestCase):
    first = ("P", 1, 0, 0, 10, 0, 5)
    second = ("P", 1, 10, 0, 20, 0, 5)

    def test_premerge_respects_vias_junctions_and_width(self):
        rows = [self.first, self.second]
        self.assertEqual(len(coalesce(rows, [])), 1)
        self.assertEqual(len(coalesce(rows, [("P", 10, 0, 18, 8)])), 2)
        self.assertEqual(len(coalesce(rows+[("P", 1, 10, 0, 10, 20, 5)], [])), 3)
        self.assertEqual(len(coalesce([self.first, (*self.second[:-1], 6)], [])), 2)

    def test_drift_locked_net_and_duplicate_readback(self):
        orig = dict(lines=[self.first], vias=[])
        change = dict(lines=[("P", 1, 0, 0, 25.00005, 0, 5)], vias=[])
        before = source(orig["lines"])
        with self.assertRaisesRegex(ValueError, "Protected"):
            plan(source(orig["lines"], True), orig, change, {"P"})
        with self.assertRaisesRegex(ValueError, "unexpected"):
            plan(before, orig, change, {"N"})
        with self.assertRaisesRegex(ValueError, "Baseline"):
            plan(before, change, orig, {"P"})
        patch = dict(plan(before, orig, change, {"P"}), document="pcb", moves=[])
        actual = [("P", 1, 25.0001, 0, 0, 0, 5)]
        self.assertEqual(verify(before, patch, source(actual))["lines"]["count"], 1)
        for bad in [source(actual*2), source(actual, doc="other"), before, source([])]:
            with self.assertRaises(ValueError):
                verify(before, patch, bad)

    def test_extend_across_one_preserved_arm_only(self):
        fresh = ("P", 1, 20, 0, 30, 0, 5)
        rows = [self.first, self.second]
        self.assertEqual(coalesce([], [], rows), rows)
        self.assertEqual(len(coalesce([fresh], [], rows)), 1)
        self.assertEqual(len(coalesce([fresh], [("P", 20, 0, 18, 8)], rows)), 3)


class DetourSearch(unittest.TestCase):
    def test_no_shortcut_through_a_junction_or_hole(self):
        from free_router.detour import windows
        b = fixture()
        points = [(0, 0), (20, 20), (50, 20), (70, 0)]
        b.segs = [Seg("A", "Top", *a, *c, 5.45) for a, c in zip(points, points[1:])]
        self.assertTrue(any(len(path) == 3 for path, _, _ in windows(b, "A")))
        b.vias = [Via("A", 20, 20, 18, 8)]
        self.assertFalse(any(len(path) == 3 for path, _, _ in windows(b, "A")))
        b.vias = []
        b.segs.append(Seg("A", "Top", 20, 20, 20, 90, 5.45))
        self.assertFalse(any(len(path) == 3 for path, _, _ in windows(b, "A")))

    def test_joint_shortcut_of_two_opposing_bends(self):
        from free_router.detour import compact
        b = fixture()
        for ref, x in (("J1", 0), ("J2", 600)):
            pads = [pad(ref, "A", x, 0), pad(ref, "B", x, 15)]
            b.comps[ref] = Comp(ref, "", x, 0, 0, (x, 0, x+5, 20), pads)
        for net, y, bend in [("A", 0, -50), ("B", 15, 65)]:
            pts = [(0, y), (160, y), (210, bend), (390, bend), (440, y), (600, y)]
            b.segs.extend(Seg(net, "Top", *a, *c, 5.45) for a, c in zip(pts, pts[1:]))
        result, log = compact(b, DP, Z)
        self.assertTrue(log["accepted"], log)
        self.assertGreater(log["before"]["uncoupled_mid_mm"], 4)
        self.assertEqual(log["after"]["uncoupled_mid_mm"], 0)
        self.assertEqual(log["after"]["path"]["skew_mm"], 0)
        self.assertLess(len(result.segs), len(b.segs))
        self.assertEqual(len(b.segs), 10)

    def test_bypass_requires_a_single_isolated_feed_and_ground_via(self):
        from free_router.shunt import decoupler
        b = fixture()
        pads = [pad("C8", "VCC_3V3", 0, 0), pad("C8", "GND", 50, 0)]
        b.comps["C8"] = Comp("C8", "", 25, 0, 0, (-5, -5, 55, 5), pads)
        b.vias = [Via("GND", 50, 0, 18, 8), Via("VCC_3V3", -25, 0, 18, 8)]
        b.segs = [Seg("VCC_3V3", "Top", -25, 0, 0, 0, 10)]
        self.assertIsNotNone(decoupler(b, "C8", set()))
        for key in ("C8", "GND", "VCC_3V3"):
            self.assertIsNone(decoupler(b, "C8", {key}))
        b.segs.append(Seg("GND", "Bottom", 50, 0, 55, 30, 6))
        self.assertIsNone(decoupler(b, "C8", set()))

class FrozenDSN(unittest.TestCase):
    def test_register_only_inside_the_same_pad_disk(self):
        from free_router.pad_contact import register, inradius
        g = PadShape("polygon", "Top", ((-4, -5), (8, -5), (8, 5), (-4, 5)))
        self.assertEqual(inradius(g, 0, 0), 4)
        self.assertEqual(inradius(g, -4.01, 0), 0)
        self.assertEqual(inradius(replace(g, exact=False), 0, 0), 0)
        pins = [dict(net="P", key="C1.1", xy=(0, 0), radius={"Top": 4.})]
        wire = dict(net="P", layer="Top", width=5, pts=[(.03, 0), (45., 0.)])
        log = []
        corrected, = register([wire], [], pins, log)
        self.assertEqual(corrected["pts"][0], (0, 0))
        self.assertEqual(corrected["pts"][-1], wire["pts"][-1])
        self.assertLess(log[0]["join"][0]+wire["width"]/2, 4)
        self.assertEqual(wire["pts"][0], (.03, 0))
        for invalid in (dict(wire, width=9), dict(wire, layer="Bottom"),
                        dict(wire, net="N"), dict(wire, pts=[(.12, 0), (45, 0)])):
            self.assertEqual(register([invalid], [], pins, []), [invalid])
        self.assertEqual(register([wire], [dict(net="P", x=.03, y=0)], pins, []), [wire])
        self.assertEqual(register([wire, wire], [], pins, []), [wire, wire])

    def test_comparison_preserves_hole_clearances_and_multiplicity(self):
        from free_router.freeze import compare
        hole = dict(type="holeClearance", severity="error", description="hole", items=[])
        raw = dict(unconnectedItems=[{}], violations=[hole, hole, {"type": "track_dangling"}])
        edited = dict(unconnectedItems=[], violations=[hole])
        d = compare(raw, edited)
        self.assertEqual(len(d["clearances_removed"]), 1)
        self.assertFalse(d["clearances_added"])
        self.assertEqual(d["raw"]["violations"]["track_dangling"], 1)
        self.assertEqual(d["registered"]["disconnected_groups"], 0)

class ControlRelief(unittest.TestCase):
    def test_editor_object_gap_survives_lower_track_rule(self):
        from free_router.spacing import editor_gaps, SpacingIndex, trace
        from free_router.via_relief import hole
        classes = ["Track", "SMD Pad", "TH Pad", "Via"]
        definition = dict(isSetDefault=True, unit="mil", row=classes, column=classes,
                          tables={"1": dict(status=1, content=[[4], [6, 6], [6, 6, 6], [6, 6, 6, 6]])})
        gaps = editor_gaps({"config": {"Spacing": {"Safe Spacing": {"default": definition}}}})
        self.assertEqual(gaps["Via", "Track"], 6)
        self.assertEqual(gaps["Track", "Via"], 6)
        b = fixture()
        b.rules = Rules(width=5, clearance=4)
        b.source["editor_gaps"] = gaps
        b.segs = [Seg("X", "Top", 0, 0, 100, 0, 5)]
        index = SpacingIndex(b)
        self.assertIsNone(index.blocker(trace(Seg("Y", "Top", 0, 9, 100, 9, 5))))
        self.assertIsNotNone(index.blocker(hole(Via("Y", 50, 16.5, 18, 8))))
        self.assertIsNone(index.blocker(hole(Via("Y", 50, 17.5, 18, 8))))
        b.segs = []
        b.vias = [Via("X", 0, 0, 18, 8)]
        self.assertIsNotNone(SpacingIndex(b).blocker(hole(Via("Y", 23, 0, 18, 8))))

    def test_rebuild_control_fanout_keeps_inner_branch_and_widths(self):
        from free_router.corner_channel import _escape
        b = fixture()
        launch = pad("U", "FLAG", 0, 0)
        b.segs = [Seg("FLAG", "Top", 10, 10, 0, 0, 5), Seg("FLAG", "Top", 10, 10, 30, 10, 5),
                  Seg("FLAG", "Inner1", 70, 40, 30, 10, 7), Seg("FLAG", "Top", 30, 10, 30, 75, 5)]
        b.vias = [Via("FLAG", 30, 10, 18, 8)]
        ctrl = _escape(b, launch, "Top")
        self.assertEqual(ctrl.remove, set(range(4)))
        changed = ctrl.reconnect((32, 16))
        self.assertTrue(changed)
        self.assertEqual({(s.layer, s.w) for s in changed.segs}, {("Top", 5), ("Inner1", 7)})
        self.assertEqual((changed.vias[0].x, changed.vias[0].y), (32, 16))
        self.assertEqual(b.vias[0].x, 30)
        b.segs.append(Seg("FLAG", "Top", 10, 10, 30, 40, 5))
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            _escape(b, launch, "Top")

    def test_locked_and_critical_adjacent_launches_cannot_be_released(self):
        from free_router.corner_channel import CornerChannel
        b = fixture()
        b.comps["U"] = Comp("U", "", 0, 0, 0, (0, 0, 500, 500),
                            [pad("U", net, x, x) for net, x in zip("ABXY", (400, 412, 388, 376))])
        for net, x in zip("AB", (-30, 30)):
            ref = "C"+net
            b.comps[ref] = Comp(ref, "", x, 0, 0, (x, 0, x+10, 10), [pad(ref, net, x, 0)])
        b.comps["R"] = Comp("R", "", 300, 200, 0, (300, 200, 330, 215),
                            [pad("R", "X", 310, 210), pad("R", "Y", 325, 210)])
        b.vias = [Via("X", 320, 325, 18, 8)]
        channel = CornerChannel(b, DP)
        for cls, locked in [("normal", ["X"]), ("clock", []), ("diff", []), ("user", [])]:
            with self.assertRaisesRegex(ValueError, "Protected"):
                channel.bind({"X": {"class": cls}}, locked)
