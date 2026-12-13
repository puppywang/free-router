"""Geometry-only regression cases for signal via escape and passive placement."""

import json
import unittest
from dataclasses import replace
from unittest.mock import patch

from free_router.copper import CopperGraph, connectivity_report
from free_router.fanout_escape import (
    PathGrowth,
    Space,
    _contact_keys,
    _si_ok,
    escape,
    path_changes,
)
from free_router.ground_escape import escape_grounds
from free_router.model import Board, Comp, Pad, PadShape, Rules, Seg, Via
from free_router.passive_escape import _tap, _trunk, escape_passives
from free_router.plane_evidence import annulus_margins, plane_contacts
from free_router.si import run_si
from free_router.spacing import Shape
from free_router.via_contacts import audit

Z = {"Top": 0.0, "Inner1": 0.12, "Inner2": 0.7, "Inner3": 1.4, "Bottom": 1.5}
N = "LED3"


def pin(ref, num, net, side, x, y, radius=8):
    geo = PadShape("circle", side, ((x, y),), radius)
    return Pad(ref, str(num), net, x, y, w=2 * radius, h=2 * radius, layers=frozenset({side}), geometry=(geo,))


def fixture(bottom=False, branch=False):
    board = Board(
        (-250, -250, 250, 250),
        list(Z),
        {},
        routed=True,
        rules=Rules(width=5, clearance=5),
        planes={"GND": ["Inner1", "Inner3"]},
    )
    for i, x in enumerate([-110, 110]):
        ref = "J" + str(i + 1)
        side = "Bottom" if i and bottom else "Top"
        board.comps[ref] = Comp(
            ref, "", x, 0, 0, (x - 10, -10, x + 10, 10), [pin(ref, 1, N, side, x, 0)], side=side
        )
        board.vias.append(Via(N, x, 0, 18, 8))
    board.segs = [Seg(N, "Inner2", -110, 0, 110, 0, 5)]
    if branch:
        board.comps["J3"] = Comp(
            "J3", "", -110, 70, 0, (-120, 60, -100, 80), [pin("J3", 1, N, "Top", -110, 70)]
        )
        board.segs.append(Seg(N, "Top", -110, 0, -110, 70, 5))
    return board


class TestEscape(unittest.TestCase):
    def test_report_all_over_budget_branches(self):
        b = fixture(branch=True)
        points = [(-110, 0), (-85, 25), (85, 25), (110, 0)]
        detour = [Seg(N, "Inner2", *a, *c, 5) for a, c in zip(points, points[1:])]
        q = replace(b, segs=detour + b.segs[1:])
        with self.assertRaises(PathGrowth) as raised:
            path_changes(b, q, N, Z, 0.01)
        gaps = raised.exception.excess
        self.assertEqual(len(gaps), 2)
        self.assertTrue(all("J2.1" in r["terminals"] for r in gaps))
        self.assertAlmostEqual(
            raised.exception.worst, max(r["delta_mm"] - r["allowed_growth_mm"] for r in gaps)
        )

    def test_planar_rebuild_removes_two_holes_and_keeps_input(self):
        b = fixture()
        trial, _, data = escape(b, Z, run_si(b))
        self.assertEqual((data["before"], data["after"]), (2, 0))
        self.assertFalse(trial.vias)
        self.assertEqual(len(b.vias), 2)
        self.assertFalse(any(connectivity_report(trial, CopperGraph(trial)).values()))
        self.assertLess(data["paths"][0]["delta_mm"], 0)
        self.assertFalse(data["paths"][0]["after_spans"])

    def test_two_surfaces_share_one_hole(self):
        b = fixture(bottom=True)
        trial, _, data = escape(b, Z, run_si(b))
        self.assertEqual(len(trial.vias), 1)
        self.assertEqual(data["after"], 0)
        self.assertEqual(data["paths"][0]["after_spans"], [("via", ["Top", "Bottom"])])
        self.assertFalse(audit(trial)["single_layer_nonplane"])

    def test_locked_net_or_component_blocks_neighbour(self):
        b = fixture(bottom=True)
        for opts in (dict(locked=[N]), dict(locked_parts=["J2"])):
            trial, _, data = escape(b, Z, run_si(b), **opts)
            self.assertIs(trial, b)
            self.assertFalse(data["actions"])

    def test_protected_trunk_and_vias_unchanged(self):
        b = fixture()
        for pre in (
            dict(wires=[dict(net=N, layer="Inner2", points=[[110, 0], [-110, 0]])]),
            dict(vias=[dict(net=N, at=[x, 0]) for x in [-110, 110]]),
        ):
            b.source["spec"] = dict(prewires=pre)
            trial, _, data = escape(b, Z, run_si(b))
            self.assertEqual(trial, b)
            self.assertEqual(data["after"], 2)

    def test_three_terminal_tree_reviews_all_pairs_by_identity(self):
        b = fixture(branch=True)
        q, _, data = escape(b, Z, run_si(b))
        self.assertEqual(len(data["paths"]), 3)
        q = replace(q, comps=dict(reversed(list(q.comps.items()))))
        self.assertEqual(path_changes(b, q, N, Z, 0.05), data["paths"])
        with self.assertRaisesRegex(ValueError, "identity"):
            path_changes(b, fixture(), N, Z, 0.05)

    def test_cannot_hide_one_new_overlap_by_removing_another(self):
        b = fixture()
        q = replace(b, vias=[Via(N, 111, 1, 18, 8)])
        old, new = [_contact_keys(audit(v))[0] for v in (b, q)]
        self.assertLess(len(new), len(old))
        self.assertTrue(new - old)

    def test_acute_or_crossing_new_junction_is_illegal(self):
        b = fixture()
        env = Space(b, N, [], [])
        for x, y in [(90, 14), (100, 0)]:
            self.assertFalse(env.legal([Seg(N, "Inner2", 110, 0, x, y, 5)]))
        self.assertFalse(env.legal([Seg(N, "Inner2", 0, 20, 0, -20, 5)]))
        self.assertTrue(env.legal([Seg(N, "Inner2", 110, 0, 110, 20, 5)]))

    def test_return_gets_worse_below_limit(self):
        si = run_si(fixture())
        p = dict(net="DP", at=[0, 0], layers=["Top", "Bottom"], nearest_mil=20)
        self.assertFalse(_si_ok(dict(si, return_paths=[p]), dict(si, return_paths=[dict(p, nearest_mil=21)])))
        self.assertFalse(_si_ok(dict(si, return_paths=[p]), dict(si, return_paths=[])))


def pull():
    b = fixture()
    b.comps = {
        "R8": Comp(
            "R8",
            "R0402",
            20,
            0,
            0,
            (-9, -9, 49, 9),
            [pin("R8", 1, N, "Top", 0, 0), pin("R8", 2, "VCC_3V3", "Top", 40, 0)],
        ),
        "U1": Comp(
            "U1", "", -195, 0, 0, (-205, -10, -185, 10), [pin("U1", 1, N, "Bottom", -195, 0)], side="Bottom"
        ),
    }
    for ref, y in [("J1", -105), ("J2", 105)]:
        b.comps[ref] = Comp(ref, "", 40, y, 0, (30, y - 10, 50, y + 10), [pin(ref, 1, "VCC_3V3", "Top", 40, y)])
    b.segs = [
        Seg(N, "Top", -10, 0, 0, 0, 5),
        Seg(N, "Bottom", -195, 0, -10, 0, 5),
        Seg("VCC_3V3", "Top", 40, -105, 40, 0, 8),
        Seg("VCC_3V3", "Top", 40, 0, 40, 105, 8),
    ]
    b.vias = [Via(N, -10, 0, 18, 8)]
    return b


def boxes(board):
    out = {}
    for c in board.comps.values():
        a, b, x, y = c.bbox
        out[c.ref] = [Shape(c.ref, c.side, ((a, b), (a, y), (x, y), (x, b)), 0, c.ref)]
    return out


@patch("free_router.passive_escape._envelopes", boxes)
class TestPlacement(unittest.TestCase):
    def test_pull_translation_preserves_trunk_and_fixed_via(self):
        b = pull()
        q, _, data = escape_passives(b, Z, run_si(b), radius=18, budget=2000)
        self.assertEqual(data["after"], 0)
        self.assertEqual(q.vias, b.vias)
        self.assertNotEqual(q.comps["R8"], b.comps["R8"])
        self.assertEqual(data["actions"][0]["width_mil"], 8)
        self.assertAlmostEqual(sum(s.length for s in q.segs if s.net == "VCC_3V3" and s.x1 == s.x2 == 40), 210)
        self.assertFalse(any(connectivity_report(q, CopperGraph(q)).values()))

    def test_protection_and_budget_are_strict(self):
        b = pull()
        for opts in (dict(locked=["VCC_3V3"]), dict(locked_parts=["R8"]), dict(growth=0), dict(budget=1)):
            q, _, data = escape_passives(b, Z, run_si(b), radius=14, **opts)
            self.assertIs(q, b)
            self.assertEqual(data["after"], 1)
        b.comps["R8"].fixed = True
        self.assertIs(escape_passives(b, Z, run_si(b))[0], b)

    def test_reject_supply_corner_or_tap_beyond_end(self):
        b = pull()
        p = b.pad("R8.2")
        with self.assertRaisesRegex(ValueError, "tap"):
            _tap(_trunk(b, p, "Top"), replace(p, x=30, y=150))
        b.segs[-1] = replace(b.segs[-1], x2=120)
        with self.assertRaisesRegex(ValueError, "turns"):
            _trunk(b, p, "Top")


def discrete():
    board = fixture()
    part = Comp(
        "R7",
        "R0603",
        20,
        140,
        0,
        (-10, 130, 50, 150),
        [pin("R7", 1, "GND", "Top", 0, 140), pin("R7", 2, "SENSE", "Top", 40, 140)],
    )
    board.comps[part.ref] = part
    board.vias.append(Via("GND", 0, 140, 18, 8))
    board.rules.per_net["GND"] = dict(width=10)
    return board


class TestReturns(unittest.TestCase):
    def test_keep_barrel_and_use_net_width(self):
        b = discrete()
        q, _, data = escape_grounds(b, run_si(b))
        self.assertEqual(data["before"] - data["after"], 1)
        self.assertEqual(len(q.vias), len(b.vias))
        self.assertEqual(q.segs[-1].w, 10)
        hit = audit(q)["contacts"][-1]
        self.assertFalse(hit["pads"])
        self.assertEqual(len(hit["traces"]), 1)
        self.assertEqual(hit["layers"], ["Top"])

    def test_plane_lock_shared_contact_and_protected_via(self):
        b = discrete()
        for q in [
            replace(b, planes={"GND": ["Inner1"]}),
            replace(b, source={"spec": {"prewires": {"vias": [dict(net="GND", at=[0, 140])]}}}),
            replace(b, segs=b.segs + [Seg("GND", "Top", 0, 140, -50, 140, 10)]),
        ]:
            self.assertIs(escape_grounds(q, run_si(q))[0], q)
        self.assertIs(escape_grounds(b, run_si(b), locked_parts=["R7"])[0], b)
        self.assertIs(escape_grounds(b, run_si(b), locked=["GND"])[0], b)

    def test_nearest_return_cannot_move_away(self):
        b = discrete()
        si = run_si(b)
        si["return_paths"] = [
            dict(net="DP", need="via", at=(0, 140), nearest_mil=0, plane_nets=["GND"], layers=["Top", "Bottom"])
        ]
        q, _, r = escape_grounds(b, si)
        self.assertIs(q, b)
        self.assertTrue(r["actions"][0]["rejected"]["movement or return"])


def filled(antipad=7, ground=160, stale=False):
    lines = []

    def emit(kind, key, payload):
        lines.append(json.dumps(dict(type=kind, id=key)) + "||" + json.dumps(payload) + "|")

    for n, x in [("GND", ground), ("LED", 70)]:
        emit("VIA", n, dict(netName=n, centerX=x, centerY=110, viaDiameter=18, holeDiameter=8))
    emit("POUR", "a", dict(netName="GND", layerId=15, keepIsland=False, pourType=dict(pourType="SOLID")))
    path = [
        [0, 0, "L", 0, 20, 20, 20, 20, 0, 0, 0],
        [antipad, 9, "ARC", 180, antipad, 13, "ARC", 180, antipad, 9],
    ]
    if not stale:
        emit("POURED", json.dumps(["POURED", "a"]), dict(pourFill=[dict(strokeWidth=0, fill=True, path=path)]))
    return "\n".join(lines)


class TestPlaneEvidence(unittest.TestCase):
    def test_margin_at_shell_cutout_and_partial_annulus(self):
        for x, expected in ((160, 31), (103, 4), (193, -2)):
            result = annulus_margins(filled(ground=x), "GND", ["Inner1"], {3: ("GND", x + .00004, 110, 18, 8)})
            value = result["Inner1"][3]
            self.assertEqual(value["center"], [x, 110])
            self.assertLessEqual(value["margin_mil"], expected)
            self.assertGreaterEqual(value["margin_mil"], expected - .011)

    def test_margin_requires_exact_via_and_rebuilt_plane(self):
        via = ("GND", 160, 110, 18, 8)
        for source, rows in ((filled(stale=True), {0: via}), (filled(), {0: via, 1: via}),
                             (filled(), {0: (*via[:-1], 7)}), (filled(ground=161), {0: via})):
            with self.assertRaises(ValueError):
                annulus_margins(source, "GND", ["Inner1"], rows)

    def test_annulus_and_cutout_in_saved_units(self):
        proof = plane_contacts(filled(), "GND", ["Inner1"], [(160, 110)])
        self.assertEqual(proof["Inner1"]["full_annuli"], 1)
        self.assertEqual(proof["Inner1"]["other_net_antipads"], 1)
        self.assertFalse(proof["Inner1"]["partial_annuli"])

    def test_no_fill_displaced_cutout_and_exposed_drill_fail(self):
        for source in [filled(stale=True), filled(antipad=7.5), filled(ground=74), filled(ground=240)]:
            with self.assertRaises(ValueError):
                plane_contacts(source, "GND", ["Inner1"])

    def test_partial_annulus_rejected_for_moved_return(self):
        proof = plane_contacts(filled(ground=193), "GND", ["Inner1"])
        self.assertEqual(proof["Inner1"]["partial_annuli"], [(193, 110)])
        with self.assertRaisesRegex(ValueError, "annulus"):
            plane_contacts(filled(ground=193), "GND", ["Inner1"], [(193, 110)])
