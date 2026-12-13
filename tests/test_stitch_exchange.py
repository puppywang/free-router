"""Selective rollback and isolated ground return recovery on independent synthetic nets."""

import unittest
from collections import Counter
from dataclasses import replace
from unittest.mock import patch

from test_signal_maze import Z, add, blank, pin

from bench import audit_stitches
from free_router import bridge_recovery as br
from free_router import route_pairs as rp
from free_router import signal_maze as sm
from free_router import stitch_exchange as sx
from free_router.model import Seg, Via
from free_router.spacing import SpacingIndex


def crossing():
    b = blank()
    b.source["hole_gap_mil"] = 11.8
    b.vias = [Via("GND", 0, 0, 18, 8)]
    add(b, "STATUS", [("Top", -80, 0), ("Top", 80, 0)])
    records = [
        dict(name="DATA", nets=["DATA+", "DATA-"], moves=[dict(reason="stitch", net="GND", after=[0, 0])])
    ]
    t = sm.SignalTree(b, "STATUS", SpacingIndex(b), (18, 8), 2, sm._record("STATUS"), 1000)
    assert not t.clear(sm.trace(Seg("STATUS", "Top", -40, 0, 40, 0, 5)))
    return b, records, t


def repack(b, rows, locked, size):
    v = Via("GND", 0, 40, *size)
    m = dict(reason="stitch", net="GND", after=[0, 40])
    return replace(b, vias=b.vias + [v]), [dict(rows[0], moves=rows[0]["moves"] + [m])]


class Recovery(unittest.TestCase):
    def test_two_consecutive_blockages_share_budget_and_rollback_ownership(self):
        initial = replace(blank(), outline=(-110, -24, 110, 24))
        initial.source["hole_gap_mil"] = 11.8
        for n, y in (("DATA", -12), ("CLK", 12)):
            add(initial, n, [("Top", -80, y), ("Top", 80, y)])
        b = replace(initial, vias=[Via("GND", 0, y, 18, 8) for y in (-12, 12)])
        rows = [
            dict(
                name="PAIR",
                nets=["P", "N"],
                moves=[dict(reason="stitch", net="GND", after=[0, y]) for y in (-12, 12)],
            )
        ]

        def run(job):
            opts = dict(
                via_size=(18, 8), budget=6200, stitch_limit=job.limit, stitch_exchange_enabled=True, locked=[]
            )
            report = dict(signal_searches=[], escapes=[], options=opts, ground_targets=["GND"])
            result, signals = sm.complete(
                b,
                initial,
                ["DATA", "CLK"],
                Z,
                b.comps,
                size=(18, 8),
                via_limit=1,
                budget=6200,
                retries=0,
                growth=0.05,
                report=report,
                verify=rp._check_copper,
                exchange=job,
            )
            report.update(signals=signals, pairs=job.revised)
            return result, report

        previous = sx.Exchange(rows, {"GND"}, set(), 6200, rp._pack_returns, limit=1)
        with self.assertRaisesRegex(ValueError, "ordinary signal DATA"):
            run(previous)
        self.assertIs(previous.revised, rows)
        self.assertLess(previous.remaining, 6200)
        job = sx.Exchange(rows, {"GND"}, set(), 6200, rp._pack_returns, limit=2)
        result, report = run(job)
        self.assertEqual(len(result.segs), 2)
        self.assertEqual(result.vias, [])
        self.assertEqual(len(b.vias), 2)
        self.assertEqual(job.revised[0]["moves"], [])
        si = dict(return_paths=[])
        audit = audit_stitches.review(result, report, si, initial)
        self.assertEqual([e["exchange"]["signal"] for e in audit["exchanges"]], ["CLK", "DATA"])
        spent = sum(a["checks"] for s in report["signal_searches"] for a in s["stitch_attempts"])
        self.assertEqual(job.remaining, 6200 - spent)
        job.rollback(1)
        self.assertEqual(job.event["signal"], "CLK")
        self.assertEqual(job.revised[0]["moves"], rows[0]["moves"][:1])
        self.assertEqual(job.remaining, 6200 - spent)
        report["options"]["budget"] = spent - 1
        with self.assertRaisesRegex(ValueError, "over budget"):
            audit_stitches.review(result, report, si, initial)
        report["options"]["budget"] = 6200
        report["signals"][1]["stitch_exchange"]["released"][0]["move"] = 2
        with self.assertRaisesRegex(ValueError, "release index"):
            audit_stitches.review(result, report, si, initial)

    def test_later_exchange_can_release_a_prior_replacement(self):
        b, rows, tree = crossing()
        add(b, "AUX", [("Top", -80, 40), ("Top", 80, 40)])

        def shift(board, owners, locked, size):
            y = 80 if any(s.net == "AUX" for s in board.segs) else 40
            m = dict(reason="stitch", net="GND", after=[0, y])
            return (
                replace(board, vias=board.vias + [Via("GND", 0, y, *size)]),
                [dict(owners[0], moves=owners[0]["moves"] + [m])],
            )

        job = sx.Exchange(rows, {"GND"}, set(), 1000, shift)
        s = []
        report = dict(
            options=dict(
                stitch_exchange_enabled=True, stitch_limit=2, locked=[], via_size=(18, 8), budget=1000
            ),
            signal_searches=[],
            signals=s,
            ground_targets=["GND"],
        )

        def append(board, t):
            partial, routed = job.recover(board, t, board.nets()[t.name], [])
            report["signal_searches"].append(dict(t.log, round=0, reserved=False, stitch_exchange=job.event))
            s.append(dict(net=t.name, stitch_exchange=job.event))
            return replace(partial, segs=partial.segs + routed.lines, vias=partial.vias + routed.vias)

        first = append(b, tree)
        other = sm.SignalTree(first, "AUX", SpacingIndex(first), (18, 8), 2, sm._record("AUX"), 1000)
        self.assertFalse(other.clear(sm.trace(Seg("AUX", "Top", -40, 40, 40, 40, 5))))
        last = append(first, other)
        report["pairs"] = job.revised
        review = audit_stitches.review(last, report, dict(return_paths=[]), replace(b, vias=[]))
        self.assertEqual([v.y for v in last.vias], [80])
        self.assertEqual([a["final_moves"] for a in review["exchanges"]], [[None], [0]])
        job.rollback(1)
        self.assertEqual(job.revised[0]["moves"][0]["after"], [0, 40])
        self.assertEqual(first.vias[0].y, 40)

    def test_rollback_reuses_site_order_but_not_copper_or_budget(self):
        board, rows, failed = crossing()
        board.vias.append(Via("GND", 60, 40, 18, 8))
        rows[0]["moves"].append(dict(reason="stitch", net="GND", after=[60, 40]))
        failed.hit_sites["GND", 60, 40] += 1
        job = sx.Exchange(rows, {"GND"}, set(), 12000, repack)
        pins = board.nets()["STATUS"]
        with patch.object(sx, "_options", return_value=[((0, 0, 0),)]):
            self.assertIsNotNone(job.recover(board, failed, pins, []))
        budget = job.remaining
        job.rollback()
        self.assertIsNone(job.event)
        self.assertEqual(job.remaining, budget)
        choices = [((1, 0, 1),), ((0, 0, 0),)]
        with patch.object(sx, "_options", return_value=choices):
            self.assertIsNotNone(job.recover(board, failed, pins, []))
        self.assertEqual(job.event["attempts"][0]["sites"], [[0, 0]])
        self.assertLess(job.remaining, budget)

    def test_failed_neighbour_cannot_spend_a_committed_replay(self):
        b, rows, t = crossing()
        b.source["plane_feedback"] = {"net": "GND", "clearance_mil": 9.1, "guard_mil": 9.2}
        job = sx.Exchange(rows, {"GND"}, set(), 16000, repack)
        job.history.append(({"signal": "EARLY", "attempts": [{"checks": 12000}]}, rows))
        self.assertIsNone(job.recover(b, t, b.nets()["STATUS"], []))
        self.assertEqual(job.remaining, 16000)
        job.rollback()
        self.assertIsNotNone(job.recover(b, t, b.nets()["STATUS"], []))
        self.assertLess(job.remaining, 16000)

    def test_recover_preserves_assigned_launch(self):
        b, rows, _ = crossing()
        b.comps["R1"].pads[0] = pin("R1", 1, "STATUS", "Bottom", 80, 0, 5)
        t = sm.SignalTree(b, "STATUS", SpacingIndex(b), (18, 8), 1, sm._record("STATUS"), 1000)
        launch = ((-40, 0), [Seg("STATUS", "Top", -80, 0, -40, 0, 5)], Via("STATUS", -40, 0, 18, 8))
        self.assertFalse(t.clear(sm.trace(Seg("STATUS", "Bottom", -40, 0, 80, 0, 5))))
        job = sx.Exchange(rows, {"GND"}, set(), 1000, repack)
        _, tree = job.recover(b, t, b.nets()["STATUS"], [], launch)
        self.assertEqual(tree.vias, [launch[2]])
        self.assertEqual(tree.lines[0], launch[1][0])

    def test_invalid_exchange_limit(self):
        for n in (-1, 0, True, 1.5, 9):
            with self.assertRaisesRegex(ValueError, "exchange limit"):
                rp.route_pairs(blank(), Z, stitch_limit=n)

    def test_replay_chosen_path_with_drill_only_conflict(self):
        board = blank()
        board.source["hole_gap_mil"] = 20
        order = ["CROSS", "DRILL", "CLEAR", "PASSIVE", "NEW"]
        snapshots = []
        for n, x in zip(order, (0, 50, 100, 150)):
            board = replace(
                board,
                segs=board.segs + [Seg(n, "Top", x, -30, x, 30, 5)],
                vias=board.vias + [Via(n, x, 30, 18, 8)],
            )
            snapshots.append((board, dict(net=n)))
        log = dict(
            name="NEW",
            reason="blocked",
            rollback=order[:3],
            routing_obstacles=Counter(order[:3]),
            round=0,
            reserved=True,
        )
        lines = [
            Seg("NEW", "Top", -30, 0, 20, 0, 5),
            Seg("NEW", "Top", 20, 0, 25, 5, 5),
            Seg("NEW", "Top", 25, 5, 25, 30, 5),
        ]
        vias = [Via("NEW", 25, 30, 18, 8)]
        # Drill separation is 17 mil, while copper separation is 7 mil.
        (_, restored, released, kept), proof = sm._refine(order, snapshots, log, lines, vias, 5)
        self.assertEqual(released, ["CROSS", "DRILL"])
        self.assertEqual(kept, ["CLEAR", "PASSIVE"])
        self.assertEqual([v.net for v in restored[-1][0].vias], kept)
        self.assertEqual([v.net for v in board.vias], order[:4])
        log.update(rollback=released, retained=kept, path_cut=proof)
        report = dict(
            options=dict(selective_retry=True, path_retry=True),
            signal_searches=[dict(name=n, round=0, reserved=False) for n in order[:4]] + [log],
        )
        _, cuts = audit_stitches._prefix(report, board)
        self.assertEqual(cuts[0]["unchanged"], ["CLEAR"])
        log["rollback"] = ["CROSS"]
        with self.assertRaisesRegex(ValueError, "path blockers"):
            audit_stitches._prefix(report, board)

    def test_compare_after_pair_optimization_and_retain_the_incumbent(self):
        def score(skew):
            return dict(
                pairs=[dict(after=dict(path=dict(skew_mm=skew)))], channels=[dict(skew_mm=skew)], issues=[]
            )

        event = dict(signal="S")
        report = dict(
            score(0.102),
            signals=[dict(net="S", stitch_exchange=event)],
            signal_searches=[dict(name="S", stitch_exchange=event)],
        )
        board = blank()
        board.vias = [Via("GND", x, 0, 18, 8) for x in (-60, 0, 60)]
        history = [dict(accepted=True)]
        alt = replace(board, vias=board.vias + [Via("GND", 120, 0, 18, 8)])

        def solve(*_):
            return alt, score(0.028), [dict(accepted=True)]

        def compare(n):
            def finish(b, r, attempts, save):
                self.assertEqual(len(b.vias), 4)
                self.assertIsNone(save)
                return replace(b, vias=b.vias[:n]), dict(r, attempts=attempts)

            moves = [(alt, [dict(ref="C")], [], dict(strategy="centre"))]
            with patch.object(br, "signal_relief", return_value=iter(moves)):
                return br.polish(board, None, board, report, history, [], [], [], 24, Counter(), solve, finish)

        chosen, trial, steps = compare(2)
        self.assertEqual(len(chosen.vias), 2)
        self.assertEqual(trial["layout_comparison"]["alternative"]["vias"], 2)
        self.assertEqual(trial["layout_comparison"]["chosen"], "centred")
        self.assertEqual(steps, trial["attempts"])
        self.assertIsNone(compare(4))
        self.assertEqual(report["layout_comparison"]["chosen"], "original")
        self.assertEqual(len(board.vias), 3)
        self.assertEqual(history, [dict(accepted=True)])

    def test_only_owned_and_hit_stitches_may_move(self):
        b, rows, t = crossing()

        def options(q=b, records=rows, locked=(), hits=t.hit_sites):
            return list(sx._options(q, records, {"GND"}, locked, hits, q.nets()["STATUS"]))

        self.assertEqual(options(), [((0, 0, 0),)])
        self.assertFalse(options(locked=["GND"]))
        self.assertFalse(options(hits={}))
        self.assertFalse(options(records=[]))
        self.assertFalse(options(records=rows * 2))
        self.assertFalse(options(replace(b, segs=[Seg("GND", "Top", 0, 0, 0, 50, 5)])))
        protected = replace(b, source=dict(spec=dict(prewires=dict(vias=[dict(net="GND")]))))
        self.assertFalse(options(protected))

    def test_rollback_and_unrelated_reservations(self):
        b, rows, t = crossing()
        job = sx.Exchange(rows, {"GND"}, set(), 1000, repack)
        pins = b.nets()["STATUS"]
        via = Via("AUX", 125, 60, 18, 8)
        reservation = ((125, 60), [Seg("AUX", "Top", 145, 60, 125, 60, 5)], via)
        partial, tree = job.recover(b, t, pins, [reservation])
        self.assertEqual([v.y for v in partial.vias], [40])
        self.assertEqual(tree.lines[0].net, "STATUS")
        self.assertNotIn(via, partial.vias)
        self.assertEqual(b.vias[0].y, 0)
        self.assertEqual(job.revised[0]["moves"][0]["after"], [0, 40])
        self.assertEqual(rows[0]["moves"][0]["after"], [0, 0])
        self.assertIsNone(job.recover(b, t, pins, []))
        remaining = job.remaining
        self.assertLess(remaining, 1000)
        job.rollback()
        self.assertEqual(remaining, job.remaining)
        self.assertIsNone(job.event)
        self.assertIs(job.revised, rows)

    def test_impossible_replacement_and_missing_hit_preserve_copper(self):
        b, rows, t = crossing()

        def reject(*args):
            raise ValueError("No return site")

        job = sx.Exchange(rows, {"GND"}, set(), 1000, reject)
        self.assertIsNone(job.recover(b, t, b.nets()["STATUS"], []))
        self.assertIs(job.revised, rows)
        self.assertIsNone(job.event)
        self.assertFalse(sx._blocked(b, [Seg("STATUS", "Top", -80, 60, 80, 60, 5)], [], b.vias, 6))
        self.assertEqual(b.vias[0].x, 0)

    def test_release_disjoint_victims_preserves_prefixes(self):
        board = blank()
        order = ["A", "B", "C", "D", "E", "F"]
        done = []
        for i, n in enumerate(order[:4]):
            board = replace(
                board, segs=board.segs + [Seg(n, "Top", 0, i, 45, i, 5)], vias=board.vias + [Via(n, 45, i)]
            )
            done.append((board, dict(net=n)))
        obstacle = Counter(A=1, C=18)
        candidate, preserved, released, kept = sm._selective(order, done, obstacle)
        self.assertEqual(candidate, ["B", "D", "E", "A", "C", "F"])
        self.assertEqual(released, ["A", "C"])
        self.assertEqual(kept, ["B", "D"])
        for i, (current, _) in enumerate(preserved):
            self.assertEqual([s.net for s in current.segs], kept[: i + 1])
            self.assertEqual([v.net for v in current.vias], kept[: i + 1])
        self.assertEqual([v.net for v in board.vias], order[:4])
        # A suffix can still spare one or more touched nets after the trial.
        suffix = Counter(C=1, D=1)
        self.assertIsNone(sm._selective(order, done, suffix))
        narrowed = sm._selective(order, done, suffix, path_retry=True)
        self.assertEqual(narrowed[0], ["A", "B", "E", "C", "D", "F"])
        self.assertEqual(narrowed[3], [])
        done[0][1]["stitch_exchange"] = {}
        self.assertIsNone(sm._selective(order, done, obstacle))
        self.assertIsNone(sm._selective(order, done, Counter(D=5)))

    def test_wrong_selective_release_and_ranking(self):
        log = [dict(name=n, round=0, reserved=False) for n in ("S1", "S2", "S3")]
        log[-1].update(reason="blocked", rollback=["S1"], retained=["S2"], routing_obstacles={"S1": 1})
        r = dict(signal_searches=log, options=dict(selective_retry=True))
        self.assertEqual(audit_stitches._prefix(r)[1][0]["retained"], ["S2"])
        log[-1]["routing_obstacles"]["S2"] = 1
        with self.assertRaisesRegex(ValueError, "Different selective"):
            audit_stitches._prefix(r)
        old = dict(series_mm=0.1, point_mm=0.07, vias=50, issues=0)
        better = dict(old, series_mm=0.01)
        self.assertTrue(br._better(old, better))
        for k in old:
            self.assertFalse(br._better(old, dict(better, **{k: old[k] + 1})))
