"""No SES, private project, precomputed tree or installed router needed."""

import unittest
from argparse import Namespace
from dataclasses import replace

from test_mirrored_link import fixture
from test_route_pairs import corridor, pin

from free_router import (
    flat_layout,
    tree_feeds,
    tree_layout,
    tree_paths,
)
from free_router import junction_relief as jr
from free_router import side_trees as st
from free_router.model import Seg, Via


def source():
    # Previously placed connector and parallel bank on the public empty fixture.
    # The downstream export has positional hints only. The original retains the schematic.
    orig = fixture("h723")[0]
    bank = {"R17": (-34, 660, 270), "R18": (34, 660, 270)}
    placed = {
        **bank,
        "R12": (-891.101, 423.92, 0),
        "R13": (-891.101, 503.92, 0),
        "U9": (-1389.6006, -25.195, 0),
    }
    q = flat_layout.validate(flat_layout.aligned(orig, placed), placed)
    q = replace(q, sch={}, routed=True, source={k: v for k, v in q.source.items() if "sch" not in k})
    plan = dict(plans=placed, bank=dict(refs=list(bank)))
    t, u = st.discover(q)
    src = Namespace(
        prior=q,
        original=orig,
        options={"lock_ref": []},
        plan=plan,
        before=dict(issues=[dict(nets=list(u.names))]),
        inherited=set(),
    )
    args = Namespace(max_move_mm=44, hole_gap=11.8, layout_limit=1, budget=32000, skew=0.127, lock_ref=[])
    return src, args


class TreeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src, cls.args = source()
        cls.trees = st.discover(cls.src.prior)
        cls.failed = []
        _, cls.board, cls.plan = next(tree_layout.candidates(cls.src, cls.args, cls.failed))

    def test_bind_roles_and_reject_missing_arm(self):
        for name in ("rc4", "h723"):
            b = fixture(name)[0]
            a, c = st.discover(b)
            self.assertEqual(a.switches, c.switches)
            self.assertEqual(c.loads, ("R17", "R18"))
            self.assertEqual((a.socket, c.socket), ("J1", "J2"))
            b.pad("U6.2").net = "UNUSED"
            with self.assertRaisesRegex(ValueError, "unambiguous"):
                st.discover(b)

    def test_preflight_reports_ambiguous_supply_and_geometry_together(self):
        b = replace(fixture("rc4")[0], sch={})
        _, problems = tree_layout.prerequisites(b, st.discover(b))
        self.assertTrue({"U5", "U6", "D8"} <= {p["ref"] for p in problems})
        self.assertEqual({p["group"] for p in problems}, {"geometry", "supply"})
        self.assertFalse(b.segs or b.vias)

    def test_both_trees_six_independent_paths(self):
        self.assertFalse(self.failed)
        self.assertFalse(self.src.prior.segs or self.src.prior.vias)
        paths = tree_paths.inspect(self.board, self.trees, 0.127)
        self.assertEqual(paths, self.plan["tree_paths"])
        for row in paths.values():
            for ref in ("clamp", "connector", "switch"):
                self.assertLess(abs(row[ref + "_delta_mm"]), 0.00001)
        self.assertEqual(paths["CAN2_H"]["switch_layers"], ["Top", "Bottom", "Top"])
        self.assertEqual(paths["CAN2_H"]["connector_layers"], ["Top", "Bottom"])
        self.assertEqual(paths["CAN0_H"]["p"]["vias"], 0)
        self.assertGreater(self.plan["tree_search"]["J1"]["tap_balance"]["before_mm"], 5)
        self.assertLess(self.plan["tree_search"]["J2"]["connector_balance"]["before_mm"], -10)
        rows = tree_paths.compare(self.board, self.board, self.trees, 0.127)["after"]
        self.assertEqual(sum(map(len, rows.values())), 6)
        with self.assertRaises(ValueError):
            tree_paths.compare(self.board, self.board, self.trees, 0.001)

    def test_undercut_switch_arm_and_extra_branch_fail(self):
        b = self.board
        a, c = self.trees
        n = a.pair["p"]
        lead = next(s for s in b.segs if s.net == n and (s.x1, s.y1) == st.xy(st.pin(b, a.switches[0], n)))
        for wrong in (
            replace(b, segs=[s for s in b.segs if s is not lead]),
            replace(b, segs=b.segs + [lead]),
            replace(b, vias=b.vias[1:]),
            replace(b, vias=b.vias + [Via(c.pair["p"], 123, 444, 24, 12)]),
        ):
            with self.assertRaises(ValueError):
                tree_paths.inspect(wrong, self.trees, 0.127)

    def test_crossed_via_order_rejected_even_if_each_has_a_nearby_mate(self):
        a = ((20, 20), (225, 140))
        b = ((25, 20), (220, 140))
        tree_paths._paired(a, b)
        for wrong in (b[::-1], b[:1], ((81, 20), b[1])):
            with self.assertRaisesRegex(ValueError, "ordered"):
                tree_paths._paired(a, wrong)

    def test_paired_return_plane_contacts(self):
        b = self.board
        target = self.trees[1].names
        checks = tree_feeds.measure(b, target)
        feeds = [f for row in checks for f in row["feeds"]]
        self.assertEqual(len(feeds), 8)
        self.assertEqual({f["plane"] for f in feeds}, set(b.planes))
        self.assertLessEqual(max(f["radius_mil"] for f in feeds), 150)
        # The geometric capacitor proximity stays the same when its ground drill vanishes.
        cut = replace(b, vias=b.vias[:-1])
        self.assertEqual(len(tree_feeds.returns(cut, target)), 2)
        with self.assertRaisesRegex(ValueError, "plane access"):
            tree_feeds.measure(cut, target)

    def test_placement_limits_and_dual_ownership(self):
        self.assertEqual({"pcb", "schematic"}, {r["source"] for r in self.plan["feed"]})
        self.assertTrue(all(r["after_mil"] <= r["before_mil"] for r in self.plan["feed"]))
        for ref in self.plan["tree_moves"]:
            args = Namespace(**dict(vars(self.args), lock_ref=[ref]))
            self.assertFalse(list(tree_layout.variants(self.src, args, self.trees)))
        restricted = Namespace(**dict(vars(self.args), max_move_mm=20))
        self.assertFalse(list(tree_layout.variants(self.src, restricted, self.trees)))

    def test_junction_and_neighbours_slide_together(self):
        b = corridor(140)
        b.source["hole_gap_mil"] = 11.8
        n = "ENABLE"
        b.comps["J1"].pads.append(pin("J1", 3, n, "Top", -42, -28, 5))
        b.comps["J2"].pads.append(pin("J2", 3, n, "Bottom", -60, 60, 5))
        arms = [
            Seg(n, "Top", 0, 0, -14, 0, 5),
            Seg(n, "Top", -14, 0, -42, -28, 5),
            Seg(n, "Top", 24, 24, 0, 0, 5),
            Seg(n, "Top", 28, 24, 24, 24, 5),
            Seg(n, "Bottom", -60, 60, 0, 0, 5),
        ]
        lane = Seg("LANE+", "Top", -14, 19, -5, 19, 5)
        b.segs = arms + [lane]
        b.vias = [Via(n, 0, 0, 24, 12)]
        fixed = replace(b, segs=[lane], vias=[])
        shifted, log = jr.refine(b, fixed)
        self.assertEqual(len(log), 1)
        self.assertEqual(len(log[0]["adjusted"]), 5)
        self.assertEqual(log[0]["delta_mil"], [1, -1])
        self.assertEqual(b.vias[0].x, 0)
        self.assertEqual(shifted.segs[-1], lane)
        self.assertEqual(jr.refine(shifted, fixed)[1], [])
        self.assertEqual(jr.refine(b, b)[1], [])
        self.assertTrue(
            all(
                jr._vector(a) == jr._vector(c) or jr._vector(a) == tuple(-v for v in jr._vector(c))
                for a, c in zip(b.segs, shifted.segs)
            )
        )


if __name__ == "__main__":
    unittest.main()
