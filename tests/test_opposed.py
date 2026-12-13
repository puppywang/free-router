"""Opposed switch placement and branch-specific tuning, with the empty DSN fixture."""

import unittest
from argparse import Namespace
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_mirrored_link import fixture
from test_route_pairs import connect, corridor

from bench import audit_trees
from free_router import (
    flat_layout,
    reseed,
    tree_channels,
    tree_cluster,
    tree_feeds,
    tree_layout,
    tree_paths,
)
from free_router import side_trees as st
from free_router.model import Seg
from free_router.placement import transformed


def source():
    orig = fixture("rc4")[0]
    bank = {"R17": (186, 720, 270), "R18": (254, 720, 270)}
    placed = {**bank, "R12": (-891.101, 435.22, 0), "R13": (-891.101, 515.22, 0), "U9": (-1389.6006, 0.005, 0)}
    b = flat_layout.validate(flat_layout.aligned(orig, placed), placed)
    b = replace(b, sch={}, routed=True, source={k: v for k, v in b.source.items() if "sch" not in k})
    src = Namespace(
        original=orig,
        prior=b,
        plan=dict(plans=placed, bank=dict(refs=list(bank))),
        options=dict(lock_ref=[]),
        inherited=set(),
        before=dict(issues=[dict(nets=list(st.discover(b)[1].names))]),
    )
    return src, Namespace(max_move_mm=18, hole_gap=11.8, layout_limit=1, budget=32000, skew=0.127, lock_ref=[])


class OpposedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.src, cls.args = source()
        cls.trees = st.discover(cls.src.prior)
        cls.reasons = []
        _, cls.board, cls.plan = next(tree_layout.candidates(cls.src, cls.args, cls.reasons))

    def test_six_endpoints_with_one_matched_transition_at_each_socket(self):
        b = self.board
        self.assertFalse(self.src.prior.segs or self.src.prior.vias)
        self.assertEqual({r["group"] for r in self.reasons}, {"supply", "geometry"})
        self.assertEqual(self.plan["tree_search"]["strategy"], "opposed")
        self.assertEqual(set(b.comps), set(self.src.prior.comps))
        self.assertFalse(any(s.net.startswith("~") for s in b.segs))
        paths = tree_paths.inspect(b, self.trees, 0.127)
        self.assertEqual(paths, self.plan["tree_paths"])
        self.assertEqual(len(paths), 2)
        for row in paths.values():
            self.assertEqual(row["switch_layers"], ["Top"])
            self.assertEqual(row["clamp_layers"], ["Top"])
            self.assertEqual(row["connector_layers"], ["Top", "Bottom"])
            self.assertEqual([row[k]["vias"] for k in ("p", "n")], [1, 1])
        contacts = tree_paths.compare(b, b, self.trees, 0.127)["after"]
        self.assertEqual(sum(map(len, contacts.values())), 6)
        self.assertLess(max(r["skew_mm"] for group in contacts.values() for r in group.values()), 0.042)
        with self.assertRaises(ValueError):
            tree_paths.inspect(b, self.trees, 0.02)
        with self.assertRaises(ValueError):
            tree_paths.compare(b, b, self.trees, 0.04)

    def test_tuning_regions_exclude_legs_and_resistor_stubs(self):
        d = self.trees[0]
        b = self.board
        n = d.pair["p"]
        trunk, arm, socket = [tree_paths.tuning_region(b, d, n, t) for t in ("clamp", "switch", "connector")]
        self.assertTrue(trunk and arm and socket)
        self.assertFalse(trunk & arm or arm & socket or trunk & socket)
        self.assertEqual({b.segs[i].layer for i in socket}, {"Bottom"})
        self.assertEqual({b.segs[i].layer for i in arm | trunk}, {"Top"})
        stub = [s for i, s in enumerate(b.segs) if s.net == n and i not in trunk | arm | socket]
        # A short common lead from the clamp to the fork also stays out of all three windows.
        self.assertIn(st.xy(st.pin(b, d.loads[0], n)), {(s.x1, s.y1) for s in stub})
        self.assertIn(st.xy(st.pin(b, d.clamp, n)), {(s.x2, s.y2) for s in stub})
        self.assertEqual(set(self.plan["tree_search"][d.socket]["tuning"]), {"clamp", "switch", "connector"})

    def test_shared_reference_checks_actual_drills(self):
        b = self.board
        names = self.trees[0].names | self.trees[1].names
        rows = tree_feeds.measure(b, names)
        self.assertEqual({r["net"] for r in rows}, names)
        self.assertEqual(len(rows), 4)
        self.assertEqual({r["cap"] for r in rows}, {"C25"})
        self.assertEqual(sum(len(r["feeds"]) for r in rows), 8)
        for r in rows:
            self.assertEqual({f["plane"] for f in r["feeds"]}, set(b.planes))
            self.assertLessEqual(max(f["radius_mil"] for f in r["feeds"]), r["limit_mil"])
        for net in names | set(b.planes):
            broken = replace(b, vias=[v for v in b.vias if v.net != net])
            with self.assertRaises(ValueError):
                tree_feeds.measure(broken, names)

    def test_no_silent_reassignment_or_overrides(self):
        self.assertNotIn("C25", self.plan["tree_moves"])
        self.assertIn("C8", self.plan["tree_moves"])
        report = self.plan["feed"]
        self.assertEqual({r["source"] for r in report}, {"nearest_plane", "schematic"})
        self.assertIn(("C8", "U1.70"), {(r["ref"], r["pin"]) for r in report})
        self.assertTrue(all(r["after_mil"] <= r["before_mil"] for r in report))
        self.assertTrue(any(r["after_mil"] > r["limit_mil"] for r in report))
        for opts in (dict(lock_ref=["U6"]), dict(lock_ref=["C8", "C13", "C32"]), dict(max_move_mm=2)):
            args = Namespace(**{**vars(self.args), **opts})
            self.assertFalse(list(tree_cluster.variants(self.src, args, self.trees)))
        args = Namespace(**{**vars(self.args), "budget": 1})
        self.assertFalse(list(tree_layout.candidates(self.src, args, [])))

    def test_unchanged_when_already_clean(self):
        src = Namespace(**{**vars(self.src), "before": dict(issues=[])})
        with self.assertRaisesRegex(ValueError, "No open SI"):
            next(tree_layout.candidates(src, self.args, []))

    def test_translated_geometry_moves_both_channels(self):
        dx, dy = 200, -200

        def translate(b):
            comps = {k: transformed(c, c.x + dx, c.y + dy, c.rot) for k, c in b.comps.items()}
            outline = tuple(v + x for v, x in zip(b.outline, (dx, dy, dx, dy), strict=True))
            return replace(b, comps=comps, outline=outline)

        raw, _, _, cap = next(tree_cluster.variants(self.src, self.args, self.trees))
        log = {}
        q, _, _ = tree_channels.route(
            translate(raw), self.trees, translate(self.src.prior), cap, self.args.skew, self.args.budget, log
        )
        for d in self.trees:
            expected = [(x + dx, y + dy) for x, y in self.plan["tree_search"][d.socket]["sites"]]
            self.assertEqual(log[d.socket]["sites"], expected)
        contacts = tree_paths.contacts(q, self.trees)
        self.assertLess(max(r["skew_mm"] for g in contacts.values() for r in g.values()), 0.042)

    def test_compares_bulk_centre_with_original_and_obeys_lock(self):
        ref = tree_cluster.common_rail(self.src, self.args)
        self.assertEqual(ref, "C22")
        locked = Namespace(**{**vars(self.args), "lock_ref": [ref]})
        self.assertIsNone(tree_cluster.common_rail(self.src, locked))
        opts = Namespace(**{**vars(self.args), "rail_cap": ref, "layout_limit": 2})
        rows = list(tree_layout.candidates(self.src, opts, []))
        self.assertEqual(len(rows), 2)
        (_, first, original), (_, second, variant) = rows
        self.assertNotIn(ref, original["tree_moves"])
        self.assertEqual(set(variant["tree_moves"]) - set(original["tree_moves"]), {ref})
        self.assertEqual(first.segs, second.segs)
        self.assertEqual(first.vias, second.vias)
        extra = next(r for r in variant["feed"] if r["ref"] == ref)
        self.assertEqual(extra["pin"], "U7.1")
        self.assertLess(extra["after_mil"], extra["before_mil"])
        self.assertEqual(st.xy(first.comps[ref]), st.xy(self.src.prior.comps[ref]))

    def test_supply_diagnostic_distinguishes_rail_and_plane_contacts(self):
        b = self.src.prior
        start = b.pad("U5.4")
        cap = b.pad("C22.1")
        net = start.net
        self.assertEqual(net, cap.net)
        switches = self.trees[0].switches
        before = tree_feeds.switch_access(self.src.original, b, switches)
        self.assertEqual(before["U5.5"]["kind"], "plated")
        self.assertIsNone(before[start.key]["contact"])
        connected = replace(b, segs=[Seg(net, "Top", *st.xy(start), *st.xy(cap), 5)])
        after = tree_feeds.switch_access(self.src.original, connected, switches)
        self.assertEqual(after[start.key]["contact"], "pad:" + cap.key)
        self.assertAlmostEqual(after[start.key]["planar_mm"], connected.segs[0].length * 0.0254)
        self.assertIsNone(after["U6.4"]["planar_mm"])


class ReplayTest(unittest.TestCase):
    def test_replays_other_layout_when_first_layout_wins(self):
        # Relative paths exercise the standalone CLI as well as the pipeline.
        opts = Namespace(rail_cap="C7")
        base = Path("runs/replay-in-memory")
        src = Namespace()
        fixed = object()
        plan = {"tree_moves": {}}
        rows = []

        def result(i):
            score = dict(rank=[i], after={"issues": 0})
            if opts.rail_cap:
                score["rail"] = dict(longest_mm=3 + i, paths={})
            return score

        for index in range(2):
            for mode in ("paired", "whole"):
                rows.append(
                    dict(
                        candidate=f"layout-{index:02d}-{mode}",
                        mode=mode,
                        rank=[index],
                        score=dict(issues=0),
                        rail=dict(longest_mm=3 + index),
                    )
                )
        report = dict(attempts=rows, layout_failures=[])

        def read(path):
            if path.name == "placement.json":
                return plan
            if path.name == "audit.json":
                return dict(improvement=result(int(path.parent.name.split("-")[1])), mechanical={})
            if path.name == "solver.json":
                return dict(pre_existing_violations=0)
            return {}

        routes = [(i, fixed, plan) for i in range(2)]

        def replay(path, *args):
            return (int(path.name.split("-")[1]), path.name)

        with ExitStack() as stack:
            stack.enter_context(patch.object(audit_trees, "read", side_effect=read))
            stack.enter_context(patch.object(audit_trees.audit_bus, "read", side_effect=read))
            stack.enter_context(patch.object(tree_layout, "candidates", return_value=routes))
            stack.enter_context(patch.object(audit_trees.job, "tracks", return_value={}))
            stack.enter_context(patch.object(audit_trees.job, "check_final"))
            stack.enter_context(
                patch.object(audit_trees.tree_job, "assess", side_effect=lambda s, b, a: result(b))
            )
            calls = stack.enter_context(patch.object(audit_trees.audit_bus, "replay", side_effect=replay))
            winner = base / rows[0]["candidate"]
            self.assertEqual(audit_trees.restore(winner, src, opts, report), ((0, winner.name), result(0)))
            self.assertEqual(calls.call_count, 4)
            rows[-1]["rail"]["longest_mm"] = 0
            with self.assertRaisesRegex(ValueError, "rail comparison"):
                audit_trees.restore(winner, src, opts, report)
            report["attempts"] = rows[:2]
            with self.assertRaisesRegex(ValueError, "Missing tree attempt"):
                audit_trees.restore(winner, src, opts, report)
            # Non-rail comparisons previously skipped the alternative rip-up policy.
            opts.rail_cap = None
            for row in rows[:2]:
                del row["rail"]
            self.assertEqual(audit_trees.restore(winner, src, opts, report)[1], result(0))
            rows[1]["rank"] = [100]
            with self.assertRaisesRegex(ValueError, "candidate comparison"):
                audit_trees.restore(winner, src, opts, report)
            del rows[1]["rank"]
            rows[1]["reason"] = "omitted"
            with self.assertRaisesRegex(ValueError, "Missing rank"):
                audit_trees.restore(winner, src, opts, report)


class FragmentTest(unittest.TestCase):
    def test_edge_only_pad_contact_handed_back_to_solver(self):
        b = corridor()
        connect(b, "BOOT", [(-80, -42), (40, -42)])
        connect(b, "KEEP", [(-80, -21), (40, -21)])
        # Radius 5. The old trace stops 1 mil outside the pad with a 2.5 mil half width.
        b.segs[0] = replace(b.segs[0], x2=34)
        cut = {"BOOT", "KEEP"}
        self.assertEqual(set(reseed._grazing_ends(b, cut)), {"BOOT"})
        self.assertFalse(list(reseed._grazing_ends(b, {"KEEP"})))
        self.assertEqual({s.net for s in reseed._fragments(b, cut).segs}, {"KEEP"})
        b.segs.append(replace(b.segs[0], x1=34, x2=40))
        self.assertFalse(list(reseed._grazing_ends(b, cut)))
        # The graph may omit a short edge it considers redundant. Recheck after pruning.
        self.assertFalse(list(reseed._grazing_ends(reseed._fragments(b, cut), cut)))
        b.segs[0] = replace(b.segs[0], x2=40)
        b.segs.pop()
        self.assertEqual({s.net for s in reseed._fragments(b, cut).segs}, cut)


if __name__ == "__main__":
    unittest.main()
