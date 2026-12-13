"""Three-side clearance, branch retry and final plane exit regressions."""

import math
import unittest
from copy import deepcopy
from dataclasses import replace

from test_signal_maze import Z, add, blank

from bench import audit_access
from free_router import ground_repair
from free_router import signal_maze as sm
from free_router.model import Seg, Via
from free_router.route_pairs import _check_copper
from free_router.spacing import SpacingIndex, trace
from free_router.track_pockets import sites
from free_router.via_relief import hole


def triangle(turn=0, *, slack=0.00253, centre=(3.61237, -5.02468), cut=False):
    b = blank()
    b.layers.insert(1, "Mid")
    x, y = centre
    b.diff_pairs = [dict(name="BUS", p="A", n="B")]
    b.source.update(pair_reference_gap=9, editor_gaps={("Via", "Track"): 6, ("Track", "Via"): 6})
    for i, (name, offset, width, required) in enumerate(zip("ABC", (0, 3, 5), (5, 6, 8), (9, 9, 6))):
        theta = (turn + offset) * math.pi / 4
        u, v = math.cos(theta), math.sin(theta)
        d = 9 + width / 2 + required + slack
        a, h = x - d * u, y - d * v
        lo = 24 if cut and i == 0 else -28
        b.segs.append(Seg(name, "Top", a - lo * v, h + lo * u, a - 28 * v, h + 28 * u, width))
    add(b, "AUX", [("Bottom", x - 34, y + 7), ("Mid", x + 90, y), ("Mid", x + 44, y + 36)])
    return b, sm._round(centre)


def solver(b, budget=10000):
    return sm.SignalTree(
        b,
        "AUX",
        SpacingIndex(b, octagonal_tracks=True, octagonal_vias=True),
        (18, 8),
        2,
        sm._record("AUX"),
        budget,
    )


def ground_case():
    board = blank()
    board.source.update(hole_gap_mil=11.8)
    add(board, "GND", [("Bottom", 0, 0)])
    add(board, "SENSE", [("Top", -120, 15), ("Top", 120, 15)])
    q = replace(board, segs=[Seg("SENSE", "Top", -120, 15, 120, 15, 5)])
    rows = [dict(net="SENSE", vias=0)]
    args = dict(
        original=board,
        rows=rows,
        locked=(),
        anchors=board.comps,
        size=(18, 8),
        budget=12000,
        z=Z,
        growth=0.2,
        verify=_check_copper,
    )
    return q, args


class PocketTests(unittest.TestCase):
    def test_all_orientations_rules_and_reverse_order(self):
        for k in range(8):
            b, c = triangle(k, centre=(2.16532 + k, -3.46321 - k))
            if k % 2:
                b.segs = [replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1) for s in reversed(b.segs)]
            t = solver(b)
            hits = dict(sites(t, sm._xy(b.pad("R0.1"))))[c]
            self.assertEqual({h["net"]: h["required"] for h in hits}, dict(A=9, B=9, C=6))
            for h in hits:
                self.assertAlmostEqual(h["slack"], 0.00253, 6)
            obj = hole(Via("AUX", *c, 18, 8))
            self.assertTrue(t.via(c, ()))
            for seg in b.segs:
                wire = trace(seg)
                self.assertEqual(t.index.required(obj, wire), t.index.required(wire, obj))

    def test_finite_support_and_insufficient_space(self):
        for options in (dict(cut=True), dict(slack=-0.01)):
            b, c = triangle(**options)
            self.assertNotIn(c, dict(sites(solver(b), (-20, 2))))

    def test_off_grid_reservation_and_budget(self):
        b, c = triangle()
        pins = b.nets()["AUX"]
        t = solver(b)
        t.index.add(hole(Via("GND", *c, 18, 8)))
        self.assertFalse(any(a[1][0] == c for a in sm._pocket_launches(t, pins)))
        t = solver(b, 4)
        self.assertFalse(list(sm._pocket_launches(t, pins)))
        self.assertLessEqual(t.log["checks"], 4)
        b.source["track_pockets"] = False
        with self.assertRaises(ValueError):
            sm._branch_retry(solver(b), pins)

    def test_branch_rejects_invalid_trunk_then_recovers(self):
        b, c = triangle()
        t = solver(b)
        attempts = []

        def check(lines, vias):
            attempts.append(len(lines))
            if len(attempts) == 1:
                raise ValueError("same-net shortcut")
            _check_copper(replace(b, segs=lines, vias=vias), {"AUX"}, branched=True)

        lines, vias = sm._branch_retry(t, b.nets()["AUX"], check)
        self.assertEqual(t.log["branch_rejections"]["same-net shortcut"], 1)
        self.assertEqual(t.log["track_pocket"]["site"], c)
        self.assertTrue(lines and vias and sm._xy(vias[0]) == c)
        self.assertLessEqual(t.log["checks"], t.budget)
        self.assertFalse(t.lines or t.vias)
        routed = replace(b, segs=b.segs + lines, vias=vias)
        options = dict(track_pockets=True, budget=t.budget, via_size=t.size)
        entry = dict(t.log, reserved=False)
        verified = audit_access.pocket(routed, entry, options)
        self.assertTrue(verified["retained"] and verified["via_retained"])
        self.assertAlmostEqual(verified["minimum_margin_mil"], 0.00253, 6)
        # Replay the provisional pocket at 9 mil and check retained copper
        # separately at the requested margin. Historical rules cannot exempt it.
        strict = replace(routed, source=dict(routed.source, pair_reference_gap=9.15))
        with self.assertRaisesRegex(ValueError, "Obstructed final pocket"):
            audit_access.pocket(strict, entry, options, construction=b)
        relaxed = replace(routed, source=dict(routed.source, pair_reference_gap=9.001))
        checked = audit_access.pocket(relaxed, entry, options, construction=b)
        self.assertAlmostEqual(checked["minimum_margin_mil"], 0.00253, 6)
        self.assertAlmostEqual(checked["final_tracks"][0]["slack"], 0.00153, 6)
        for k in ("slack", "required", "width"):
            bad = deepcopy(entry)
            bad["track_pocket"]["constraints"][0][k] += 0.01
            with self.assertRaises(ValueError):
                audit_access.pocket(routed, bad, options)

    def test_ground_repair_protects_existing_copper_and_bounds_growth(self):
        q, args = ground_case()
        original = list(q.segs)

        def run(**kw):
            return ground_repair.recover(q, "GND", [q.pad("R0.1")], dict(checks=100), **(args | kw))

        for kw in (dict(locked=["SENSE"]), dict(budget=101), dict(original=q), dict(growth=0)):
            self.assertIsNone(run(**kw))
        final, changes, log, proof = run()
        self.assertEqual(proof["order"], ["SENSE"])
        self.assertEqual(changes["SENSE"]["vias"], 0)
        self.assertEqual(log["checks"], 100 + proof["checks"])
        self.assertEqual(q.segs, original)
        self.assertFalse(q.vias)
        self.assertTrue(final.vias)
        report = dict(
            options=dict(
                growth=0.2, budget=12000, locked=[], path_retry=True, selective_retry=True, signal_retries=1
            ),
            ground_targets={"GND": {}},
            ground_searches=[log],
        )

        def review(event):
            return audit_access.plane_repair(final, report, event, args["original"], ["SENSE"], Z)

        self.assertIn("SENSE", review(proof)["paths_mm"])
        for bad in (dict(checks=12000), dict(order=["OTHER"]), dict(pins=["R1.1"]), dict(removed=[])):
            with self.assertRaises(ValueError):
                review(proof | bad)

    def test_joint_plane_exchange_keeps_a_third_net_and_untouched_input(self):
        q, args = ground_case()
        for name, y in [("DEBUG", -15), ("SHARED", 65)]:
            add(q, name, [("Top", -120, y), ("Top", 120, y)])
            q.segs.append(Seg(name, "Top", -120, y, 120, y, 5))
            args["rows"].append(dict(net=name, vias=0))
        old = q.segs.copy()
        final, changes, _, proof = ground_repair.recover(q, "GND", [q.pad("R0.1")], dict(checks=100), **args)
        self.assertEqual(set(changes), {"DEBUG", "SENSE"})
        self.assertEqual(sorted(proof["order"]), ["DEBUG", "SENSE"])
        self.assertIn(old[-1], final.segs)
        self.assertEqual(q.segs, old)
        self.assertEqual([v.net for v in final.vias], ["GND"])
        self.assertFalse(q.vias)


class RefitTests(unittest.TestCase):
    def test_narrow_tree_after_pair_exchange(self):
        from test_joint_board import RUNS, Z_FILE, read

        from free_router.branch_route import editor_profile
        from free_router.io_easyeda import load_workdir
        from free_router.pocket_refit import improve
        from free_router.spacing import editor_gaps

        root = RUNS / "access-20261212" / "verified12"
        if not (root / "report.json").exists():
            self.skipTest("Optional via refit snapshot not installed")
        q = load_workdir(root)
        initial = replace(q, segs=[], vias=[])
        r = read(root / "report.json")
        z = read(Z_FILE)
        cfg = read(root / "drc_rules.json")
        q.source.update(
            editor_gaps=editor_gaps(cfg),
            pair_reference_gap=r["options"]["reference_gap"],
            **editor_profile(cfg),
        )
        entry = next(s for s in r["signal_searches"] if "track_pocket" in s)
        net = entry["name"]
        self.assertIsNone(improve(q, dict(r, pair_exchanges=[]), z, [], 2, 120000))
        self.assertIsNone(improve(q, r, z, [net], 2, 120000))
        self.assertIsNone(improve(q, r, z, [], 2, 3))
        final, report = improve(q, r, z, [], 2, 120000)
        self.assertNotIn("pocket_refit", r)
        self.assertEqual(
            [s for s in final.segs + final.vias if s.net != net], [s for s in q.segs + q.vias if s.net != net]
        )
        site = audit_access.pocket(final, entry, r["options"])
        checked = audit_access.refit(final, report, [site], initial, z)
        self.assertEqual(checked["via_count"], [3, 2])
        self.assertGreater(checked["saved_mm"], 1.9)
        self.assertGreater(checked["new_margin_mil"], 2)
        self.assertTrue(all(p["mm"] < p["before_mm"] for p in checked["paths"]))
        for change in (dict(new_margin_mil=0), dict(checks=30000), dict(old_vias=[])):
            bad = dict(report, pocket_refit=report["pocket_refit"] | change)
            with self.assertRaises(ValueError):
                audit_access.refit(final, bad, [site], initial, z)
