"""Staggered two-terminal bridges, paired launch clearance and placement audit."""

import unittest
from collections import Counter
from copy import deepcopy

from test_layout_relief import Z, series_fixture

from bench.audit_pair_trial import verify_layout
from free_router import layout_relief, series_alignment
from free_router.copper import CopperGraph, connectivity_report
from free_router.placement import transformed
from free_router.route_pairs import route_pairs


def staggered(a=0, b=8):
    board, _ = series_fixture()
    for ref, offset in (("C7", a), ("C8", b)):
        c = board.comps[ref]
        board.comps[ref] = transformed(c, y=c.y + offset)
    board.source["branch_vias"] = ((18, 8),)
    return board


def plans(board, *, failed="FEED", proposals=0, signals=(), locked=(), anchors=(), radius=24):
    trial = dict(searches=[dict(name=failed, proposals=proposals)], signal_failures=signals, released=[])
    return list(
        series_alignment.alignments(
            board, layout_relief.infer_channels(board), [trial], locked, anchors, radius, Counter()
        )
    )


def solve(board, limit=1, anchors=()):
    options = dict(
        budget=4600,
        backtracks=0,
        relief_limit=0,
        placement_limit=limit,
        move_radius=24,
        locked_refs=anchors,
        locked=(),
    )
    result, report = route_pairs(board, Z, **options)
    return result, dict(report, options=options)


def several_channels(count):
    board = staggered()
    x, y, u, v = board.outline
    board.outline = (x, y, u + (count - 1) * 700, v)
    for i in range(1, count):
        copy = staggered()
        suffix = str(i)
        for d in copy.diff_pairs:
            board.diff_pairs.append({**d, **{k: d[k] + suffix for k in ("p", "n", "name")}})
        for c in copy.comps.values():
            part = transformed(c, x=c.x + i * 700)
            part.ref += suffix
            for pad in part.pads:
                pad.comp = part.ref
                pad.net += suffix
            board.comps[part.ref] = part
        for area in copy.source["keepouts"]:
            board.source["keepouts"].append(
                dict(
                    area,
                    owner=area["owner"] + suffix,
                    points=tuple((a + i * 700, b) for a, b in area["points"]),
                )
            )
    return board


class TestSeriesAlignment(unittest.TestCase):
    def test_multiple_independent_bottlenecks_use_one_shared_retry_budget(self):
        board = several_channels(3)
        saved = deepcopy(board.comps)
        failure, rejected = solve(board, 2)
        self.assertIsNone(failure)
        self.assertFalse(rejected["placements"])
        self.assertEqual(len(rejected["attempts"]), 3)
        result, report = solve(board, 3)
        self.assertTrue(report["accepted"])
        self.assertFalse(any(connectivity_report(result, CopperGraph(result)).values()))
        self.assertEqual(board.comps, saved)
        self.assertEqual(len(report["attempts"]), 4)
        self.assertEqual(len(result.source["layout_delta"]), 6)
        self.assertTrue(all(c["accepted"] for c in report["channels"]))
        steps = verify_layout(board, result, report)
        self.assertEqual([r["failed"] for r in steps], ["FEED", "FEED1", "FEED2"])
        self.assertEqual(result.source["layout_delta"].keys(), {r for s in steps for r in s["refs"]})
        self.assertEqual({r["ref"] for r in report["placements"]}, set(result.source["layout_delta"]))
        tampered = deepcopy(report)
        del tampered["attempts"][1]
        with self.assertRaisesRegex(ValueError, "parent"):
            verify_layout(board, result, tampered)
        tampered = deepcopy(report)
        tampered["attempts"][2]["ordering_trials"][0]["searches"][0]["proposals"] = 0
        with self.assertRaisesRegex(ValueError, "blocked"):
            verify_layout(board, result, tampered)

    def test_dead_branch_does_not_authorize_more_placements(self):
        board = several_channels(2)
        series = layout_relief.infer_channels(board)
        evidence = dict(searches=[dict(name="FEED", proposals=0)], signal_failures=[], released=[])
        args = (board, series, [evidence], (), (), 24, Counter())
        _, _, release, meta = next(series_alignment.alignments(*args))
        evidence["searches"].append(dict(name="FEED1", proposals=0))

        def children():
            return list(series_alignment.alignments(*args, parent=meta, retained=release))

        self.assertFalse(children())
        evidence["searches"][0]["proposals"] = 1
        child = children()[0]
        self.assertEqual(set(child[2]), {"FEED", "FEED1", "END", "END1"})
        self.assertEqual(len(child[1]), 4)
        self.assertEqual(child[3]["prior"], (meta,))

    def test_midpoint_first_and_no_cumulative_motion(self):
        board = staggered(-4, 24)
        saved = deepcopy(board.comps)
        ((changed, moves, released, meta),) = plans(board)
        self.assertEqual(meta["offsets_mil"], {"C7": (0, 14), "C8": (0, -14)})
        self.assertEqual(changed.source["layout_delta"], meta["offsets_mil"])
        self.assertEqual(set(released), {"END", "FEED"})
        self.assertEqual(len(moves), 2)
        self.assertEqual(board.comps, saved)
        with self.assertRaisesRegex(ValueError, "one transaction"):
            layout_relief.relocate(changed, {"C7": (0, 2)}, [])
        self.assertFalse(plans(board, radius=13))
        self.assertFalse(plans(board, anchors=["C7"]))
        self.assertEqual(len(plans(board, radius=14)), 1)

    def test_paired_probe_skips_obstructed_centreline(self):
        board = staggered()
        saved = deepcopy(board.comps)
        self.assertIsNone(solve(board, 0)[0])
        result, r = solve(board)
        self.assertTrue(r["accepted"])
        self.assertFalse(any(connectivity_report(result, CopperGraph(result)).values()))
        self.assertEqual(board.comps, saved)
        self.assertEqual(len(r["attempts"]), 2)
        self.assertTrue(r["attempts"][-1]["ordering_trials"][-1]["accepted"])
        self.assertGreater(r["placement_rejections"]["Deferred obstructed paired launch"], 0)
        self.assertGreater(result.pad("C7.1").y, 8)
        self.assertAlmostEqual(result.pad("C7.1").y, result.pad("C8.1").y)
        self.assertTrue(r["channels"][0]["accepted"])
        for pair in r["pairs"]:
            path = pair["after"]["path"]
            self.assertEqual(path["p"]["vias"], path["n"]["vias"])
        (review,) = verify_layout(board, result, r)
        self.assertEqual(review["before_mil"], [8, 8])
        self.assertEqual(review["after_mil"], [0, 0])
        self.assertEqual(review["transverse_mil"], [54, 54])

    def test_one_anchor_and_negative_audit_controls(self):
        board = staggered(0, 16)
        result, r = solve(board, anchors=["C8"])
        self.assertEqual(result.comps["C8"], board.comps["C8"])
        self.assertEqual(verify_layout(board, result, r)[0]["offsets_mil"], {"C7": (0, 16)})
        for key, value in (
            ("move_radius", 15),
            ("locked_refs", ["C7"]),
            ("locked", ["RIGHT"]),
            ("placement_limit", 0),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                verify_layout(board, result, dict(r, options={**r["options"], key: value}))
        tampered = deepcopy(r)
        tampered["attempts"][-1]["placement"]["offsets_mil"]["C7"] = (0, 15)
        with self.assertRaisesRegex(ValueError, "differs"):
            verify_layout(board, result, tampered)
        tampered = deepcopy(r)
        tampered["attempts"][0]["searches"][-1]["proposals"] = 1
        with self.assertRaisesRegex(ValueError, "blocked"):
            verify_layout(board, result, tampered)
        result.pad("C7.2").y += 0.5
        with self.assertRaisesRegex(ValueError, "out of alignment"):
            verify_layout(board, result, r)

    def test_reject_unrelated_failures_and_protected_nets(self):
        board = staggered()
        self.assertFalse(plans(board, signals=["SDA"]))
        self.assertFalse(plans(board, failed="OTHER"))
        self.assertFalse(plans(board, proposals=1))
        self.assertFalse(plans(board, locked=["OUT+"]))
        board.source["spec"] = {"fixed": {"C7": {}}}
        self.assertEqual(plans(board)[0][-1]["offsets_mil"], {"C8": (0, -8)})
        board.comps["C8"].fixed = True
        self.assertFalse(plans(board))
        board.source["spec"] = {"prewires": {"wires": [{"net": "OUT-"}]}}
        self.assertFalse(plans(board))

    def test_only_matching_axes_and_exact_surface_pads(self):
        self.assertFalse(plans(staggered(0, 0.1)))
        for angle in (90, 180):
            board = staggered()
            board.comps["C8"] = transformed(board.comps["C8"], rot=angle)
            self.assertFalse(plans(board))
        board = staggered()
        board.pad("C8.1").y += 1
        self.assertFalse(plans(board))
        board = staggered()
        board.pad("C7.1").geometry = None
        self.assertFalse(plans(board))
        with self.assertRaisesRegex(ValueError, "exact surface"):
            layout_relief.relocate(board, {"C7": (0, 1)}, [])

    def test_simultaneous_translation_rechecks_mutual_clearance(self):
        board = staggered()
        original = deepcopy(board.comps)
        for bad in ({"C7": (27, 2), "C8": (-27, -2)}, {"C7": (0, float("inf"))}, {"C8": (0, 0)}):
            with self.assertRaises(ValueError):
                layout_relief.relocate(board, bad, [])
        swapped, _ = layout_relief.relocate(board, {"C7": (54, 8), "C8": (-54, -8)}, [])
        self.assertEqual(swapped.pad("C7.1").x, board.pad("C8.1").x)
        self.assertEqual(swapped.pad("C7.1").y, board.pad("C8.1").y)
        self.assertEqual(board.comps, original)
        raw = "(pcb (resolution mil 10) (placement (component CAP (place C7 0 4 front 0) (place C8 2 6 front 0))))"
        updated = layout_relief.translate_dsn(raw, swapped.source["layout_delta"])
        self.assertIn("C7 54 12 front", updated)
        self.assertIn("C8 -52 -2 front", updated)
