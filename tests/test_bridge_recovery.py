"""Recovery must be supported by the failed routing order and independent geometry."""

import unittest
from collections import Counter
from copy import deepcopy

from test_series_alignment import Z, several_channels, solve, staggered

from bench.audit_pair_trial import _verify_backoff, verify_layout
from free_router import bridge_recovery as br
from free_router import layout_relief as lr
from free_router import series_alignment
from free_router.copper import CopperGraph, connectivity_report
from free_router.placement import transformed
from free_router.route_pairs import route_pairs


def triple():
    board = several_channels(3)
    for suffix in ("", "1", "2"):
        for ref, delta in (("C7", -10), ("C8", 26)):
            part = board.comps[ref + suffix]
            board.comps[part.ref] = transformed(part, y=part.y + delta)
    return board


def signal_fixture():
    board = staggered(18, 18)
    for ref in ("C7", "C8"):
        part = board.comps[ref]
        board.comps[ref] = transformed(part, x=part.x + 22)
    failure = dict(name="FLAG", routing_obstacles={"LEFT": 9, "RIGHT": 5})
    trial = dict(
        accepted=False,
        released=[],
        searches=[dict(name="FEED", proposals=1)],
        rejected={"Failed to connect ordinary signal FLAG": 1},
        signal_failures=[failure],
    )
    return board, trial


def relief(board, trial, locked=(), anchors=()):
    return list(br.signal_relief(board, lr.infer_channels(board), [trial], locked, anchors, 18, Counter()))


class BridgeRecovery(unittest.TestCase):
    def test_backoff_from_same_parent_with_budget_and_audited_trials(self):
        board, source = signal_fixture()
        series = lr.infer_channels(board)
        channel = dict(series[0], accepted=True, skew_mm=0.08, max_skew_mm=0.1, lengths_mm=[10.08, 10])
        search = dict(source["signal_failures"][0], reserved=True, round=0)
        incumbent = dict(source, accepted=True, rejected={}, signal_failures=[])
        opts = dict(locked=[], locked_refs=[], relief_limit=0, move_radius=18, placement_limit=3)
        calls = []

        def status():
            return dict(
                channels=[channel],
                signals=[dict(net="FLAG")],
                signal_searches=[search],
                pairs=[],
                signal_targets=["FLAG"],
                issues=[],
                options=opts,
                targets=["FEED", "END"],
            )

        def solve(variant, release):
            calls.append(round(variant.comps["C7"].x - board.comps["C7"].x))
            if abs(calls[-1]) > 6:
                return None, {}, [dict(accepted=False, rejected={"blocked": 1})]
            routed = dict(status(), channels=[dict(channel, skew_mm=0.01)])
            return variant, routed, [dict(accepted=True, searches=[], signal_failures=[])]

        def finish(trial, report, attempts, save):
            return trial, dict(report, attempts=attempts)

        def run(budget):
            calls.clear()
            return br.polish(
                board,
                None,
                board,
                status(),
                [incumbent],
                series,
                [],
                [],
                18,
                Counter(),
                solve,
                finish,
                remaining=budget,
            )

        self.assertIsNone(run(0))
        self.assertFalse(calls)
        self.assertIsNone(run(2))
        self.assertEqual(calls, [-18, -12])
        final, report, history = run(3)
        self.assertEqual(calls, [-18, -12, -6])
        self.assertEqual(verify_layout(board, final, report)[0]["after_mil"], [16])
        self.assertEqual(len(report["layout_comparison"]["discarded"]), 2)
        for key, value in [("placement_limit", 2), ("move_radius", 16)]:
            with self.assertRaises(ValueError):
                verify_layout(board, final, dict(report, options=dict(opts, **{key: value})))
        changes = [history[-1]]
        for k, v in (("delta_mil", (12, 0)), ("row", "OTHER")):
            bad = deepcopy(report)
            bad["layout_comparison"]["discarded"][1]["placement"][k] = v
            with self.assertRaises(ValueError):
                _verify_backoff(bad, changes)
        report["layout_comparison"]["discarded"][0]["ordering_trials"][0]["accepted"] = True
        with self.assertRaisesRegex(ValueError, "Invalid failed placement"):
            verify_layout(board, final, report)

    def test_successful_route_with_little_skew_headroom_and_actual_hits(self):
        board, source = signal_fixture()
        series = lr.infer_channels(board)[0]
        channel = dict(series, accepted=True, skew_mm=0.08, max_skew_mm=0.1, lengths_mm=[10.08, 10])
        search = dict(source["signal_failures"][0], reserved=True, round=1)
        status = dict(
            channels=[channel],
            signals=[dict(net="FLAG")],
            signal_searches=[dict(search, reason="budget", routing_obstacles={"LEFT": 99}), search],
        )
        witness = br._pressure(board, status)
        self.assertIs(witness["search"], search)
        before = dict(source, accepted=True, rejected={}, signal_failures=[], channel_pressure=witness)
        changed, edits, release, meta = relief(board, before)[0]
        self.assertEqual(meta["channel"], series["name"])
        success = dict(accepted=True, signal_failures=[], searches=[dict(name=k, proposals=1) for k in release])
        trial = dict(success, ordering_trials=[success], placement=meta)
        old = dict(point_mm=0.08, series_mm=0.08, vias=2, issues=0, branch_mm=0.2)
        alt = dict(old, point_mm=0.02, series_mm=0.02)
        comparison = dict(original=old, alternative=alt, chosen="centred", placement=meta, signal="FLAG")
        report = dict(
            placements=[dict(c, accepted=True) for c in edits],
            attempts=[before, trial],
            targets=release,
            signal_targets=["FLAG"],
            layout_comparison=comparison,
            options=dict(locked=[], locked_refs=[], relief_limit=0, move_radius=18, placement_limit=1),
        )
        self.assertEqual(verify_layout(board, changed, report)[0]["hits"], 14)
        self.assertFalse(br._better(old, dict(alt, branch_mm=0.21)))
        self.assertFalse(relief(board, before, anchors=["C8"]))
        channel["lengths_mm"][1] = 9
        with self.assertRaisesRegex(ValueError, "pressure"):
            verify_layout(board, changed, report)
        self.assertIsNone(br._pressure(board, dict(status, channels=[dict(channel, skew_mm=0.074)])))
        self.assertIsNone(
            br._pressure(board, dict(status, signal_searches=[dict(search, routing_obstacles={"GND": 55})]))
        )

    def test_two_axes_share_the_original_radius(self):
        board, source = signal_fixture()
        part = board.comps["C8"]
        board.comps["C8"] = transformed(part, y=part.y + 20)
        series = lr.infer_channels(board)
        blocked = dict(
            accepted=False, released=[], signal_failures=[], searches=[dict(name="FEED", proposals=0)]
        )
        parent, _, release, step = next(
            series_alignment.alignments(board, series, [blocked], (), (), 18, Counter())
        )
        second = dict(source, placement=step, ordering_trials=[source])
        result, edits, released, meta = next(
            br.signal_relief(
                board, series, [second], (), (), 18, Counter(), parent=parent, retained=release, source_offset=1
            )
        )
        self.assertEqual(release, released)
        self.assertAlmostEqual(meta["delta_mil"][0], -((18**2 - 10**2) ** 0.5))
        success = dict(accepted=True, signal_failures=[], searches=[dict(name=k, proposals=1) for k in release])
        final = dict(success, ordering_trials=[success], placement=meta)
        opts = dict(locked=[], locked_refs=[], relief_limit=0, move_radius=18, placement_limit=2)
        report = dict(
            placements=[dict(c, accepted=True) for c in edits],
            attempts=[blocked, second, final],
            targets=release,
            options=opts,
            signal_targets=["FLAG"],
        )
        (row,) = verify_layout(board, result, report)
        self.assertEqual(row["after_mil"], [0, 0])
        self.assertEqual(row["centring"]["before_mil"], [22])
        self.assertLess(row["centring"]["after_mil"][0], 8)
        with self.assertRaisesRegex(ValueError, "radius"):
            verify_layout(board, result, dict(report, options=dict(opts, move_radius=17)))
        tampered = deepcopy(report)
        tampered["attempts"][2]["placement"]["delta_mil"] = (-15, 0)
        with self.assertRaises(ValueError):
            verify_layout(board, result, tampered)
        tampered = deepcopy(report)
        del tampered["attempts"][1]
        with self.assertRaises(ValueError):
            verify_layout(board, result, tampered)

    def test_simultaneous_moves_with_one_retry(self):
        q = triple()
        original = deepcopy(q.comps)
        opts = dict(
            placement_limit=1,
            move_radius=30,
            budget=4600,
            backtracks=0,
            relief_limit=0,
            locked_refs=[],
            locked=[],
        )
        self.assertIsNone(route_pairs(q, Z, bridge_recovery_enabled=False, **opts)[0])
        result, r = route_pairs(q, Z, **opts)
        r["options"] = opts
        self.assertTrue(r["accepted"])
        self.assertFalse(any(connectivity_report(result, CopperGraph(result)).values()))
        self.assertEqual(original, q.comps)
        self.assertEqual(len(r["attempts"]), 2)
        steps = verify_layout(q, result, r)
        self.assertEqual([s["failed"] for s in steps], ["FEED", "FEED1", "FEED2"])
        self.assertTrue(all(s["after_mil"] == [0, 0] for s in steps))
        probes = r["attempts"][0]["searches"][-1]["bridge_probes"]
        self.assertEqual([p["name"] for p in probes if p["status"] == "empty"], ["FEED1", "FEED2"])
        for bad in ({"status": "path"}, {"checks": probes[0]["limit"]}, {"refs": ["C7", "C8"]}):
            tampered = deepcopy(r)
            tampered["attempts"][0]["searches"][-1]["bridge_probes"][0].update(bad)
            with self.assertRaises(ValueError):
                verify_layout(q, result, tampered)
        for key, value in (("locked_refs", ["C72"]), ("locked", ["OUT+1"]), ("bridge_recovery_enabled", False)):
            with self.assertRaises(ValueError):
                verify_layout(q, result, dict(r, options=dict(opts, **{key: value})))
        changed = deepcopy(r)
        changed["attempts"][1]["placement"]["groups"].pop()
        with self.assertRaisesRegex(ValueError, "Missing batch"):
            verify_layout(q, result, changed)

    def test_limited_probe_does_not_trigger_move(self):
        board = several_channels(3)
        result, r = solve(board, 1)
        self.assertIsNone(result)
        self.assertEqual(r["attempts"][0]["searches"][-1]["bridge_probes"][0]["status"], "limit")
        self.assertEqual(r["attempts"][1]["placement"]["strategy"], "align")
        self.assertFalse(r["placements"])
        self.assertNotIn("bridge_probes", solve(board, 0)[1]["attempts"][0]["searches"][-1])

    def test_last_signal_must_hit_real_copper(self):
        board, t = signal_fixture()
        saved = deepcopy(board.comps)
        cases = relief(board, t)
        self.assertEqual([m["delta_mil"] for *_, m in cases], [(-18, 0), (-12, 0), (-6, 0)])
        self.assertEqual(saved, board.comps)
        self.assertFalse(relief(board, t, locked=["OUT-"]))
        self.assertFalse(relief(board, t, anchors=["C8"]))
        self.assertFalse(relief(board, dict(t, rejected={})))
        self.assertFalse(relief(board, dict(t, searches=[dict(name="FEED", proposals=0)])))
        t["signal_failures"][-1].update(routing_obstacles={"GND": 10}, obstacles={"LEFT": 90})
        self.assertFalse(relief(board, t))
        board, t = signal_fixture()
        self.assertFalse(relief(staggered(18, 18), t))

    def test_rigid_centre_is_remeasured(self):
        board, t = signal_fixture()
        changed, edits, release, meta = relief(board, t)[0]
        self.assertEqual(set(release), {"FEED", "END"})
        success = dict(accepted=True, signal_failures=[], searches=[dict(name=k, proposals=1) for k in release])
        trial = dict(success, ordering_trials=[success], placement=meta)
        opts = dict(locked=[], locked_refs=[], relief_limit=0, move_radius=18, placement_limit=1)
        report = dict(
            placements=[dict(c, accepted=True) for c in edits],
            attempts=[t, trial],
            targets=release,
            options=opts,
            signal_targets=["FLAG"],
        )
        (row,) = verify_layout(board, changed, report)
        self.assertEqual((row["before_mil"], row["after_mil"]), ([22], [4]))
        for field, value in (
            ("signal", "S"),
            ("endpoint", "U3"),
            ("hits", 1),
            ("offset_mil", 18),
            ("source_trial", -1),
        ):
            tampered = deepcopy(report)
            tampered["attempts"][-1]["placement"][field] = value
            with self.assertRaises(ValueError):
                verify_layout(board, changed, tampered)
