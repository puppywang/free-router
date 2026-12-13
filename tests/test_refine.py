"""Small, fully synthetic layouts exercise the same gates as the routed-board job."""
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import unittest

from free_router.bundle_job import tracks
from free_router.model import Board, Comp, Pad, PadShape, Rules, Seg, Via
from free_router.pair_path import channels, measure
from free_router.pair_slide import offsets
from free_router.refine import assess, quality, reasons, splice
from free_router.refine_job import proposals, replay, targets
from free_router.refine_search import locked_dsn
from free_router.route_evidence import attach_route_evidence
from free_router.si import _uncoupled, run_si

Z = {"Top": 0, "Inner1": .2, "Inner2": 1.3, "Bottom": 1.5}
PAIR = dict(name="a", p="D+", n="D-", max_skew_mm=.127, gap_mil=5, width_mil=5)


def board():
    comps = {r: Comp(r, "", x, 100, 0, (x-2, 90, x+2, 130)) for r, x in [("A", 20), ("B", 420)]}
    lines = []
    for sign, y in [("+", 120), ("-", 100)]:
        for r, c in comps.items():
            g = PadShape("circle", "Top", ((c.x, y),), 3)
            c.pads.append(Pad(r, sign, "D"+sign, c.x, y, geometry=(g,)))
        lines.append(Seg("D"+sign, "Top", 20, y, 420, y, 5))
    return Board((0, 0, 450, 250), list(Z), comps, segs=lines, routed=True,
                 rules=Rules(width=5, clearance=5), diff_pairs=[PAIR],
                 planes={"GND": ["Inner1", "Inner2"]}, source={"dsn_to_board_offset": (0, 0)})


def across(b, net, y, layer="Bottom"):
    return replace(b, segs=[s for s in b.segs if s.net != net] + [
        Seg(net, "Top", 20, y, 120, y, 5), Seg(net, layer, 120, y, 320, y, 5),
        Seg(net, "Top", 320, y, 420, y, 5)],
        vias=b.vias + [Via(net, x, y, 12, 6) for x in (120, 320)])


class TestCoupling(unittest.TestCase):
    def test_interval_union_and_tangent(self):
        line = Seg("P", "Top", 0, 0, 100, 0, 5)
        partner = Seg("N", "Top", 60, 4, 20, 4, 5)
        # End circles reach three mil along the axis, covering [17,63].
        # The pad covers [0,20], a second overlapping capsule adds no length.
        covered = [partner, replace(partner, x1=45), replace(partner, layer="Bottom", x1=100)]
        length, spot = _uncoupled(line, covered, [(0, 0)], 5, 20)
        self.assertAlmostEqual(length, 37)
        self.assertEqual(spot, (81.5, 0))
        tangent = replace(line, y1=5, y2=5)
        self.assertEqual(_uncoupled(line, [tangent], [], 5, 0), (0, None))

    def test_diagonal_and_split_invariance(self):
        line = Seg("P", "Top", 0, 0, 100, 100, 5)
        cross = Seg("N", "Top", 0, 100, 100, 0, 5)
        free = lambda s: _uncoupled(s, [cross], [(0, 0), (100, 100)], 5, 15)[0]
        self.assertAlmostEqual(free(line), line.length - 40)
        self.assertAlmostEqual(free(line), free(replace(line, x2=48, y2=48))
                               + free(replace(line, x1=48, y1=48)))
        self.assertEqual(free(replace(line, x2=0, y2=0)), 0)

    def test_offset_keeps_length_and_locks_via_junctions(self):
        path = [Seg("P", "Top", 100, 0, 0, 0, 5), Seg("P", "Top", 110, 10, 100, 0, 5),
                Seg("P", "Top", 110, 10, 210, 10, 5)]
        moves = list(offsets(path, [], 10, 6))
        self.assertEqual(len(moves), 4)
        for changes, move in moves:
            self.assertAlmostEqual(sum(s.length for s in path), sum(s.length for s in changes.values()))
            self.assertEqual(move["delta_mil"][1], 0)
        self.assertFalse(list(offsets(path, [Via("P", 100, 0)], 10, 6)))


class TestPhysical(unittest.TestCase):
    def test_equal_planar_lengths_can_hide_two_barrels(self):
        b = board()
        c = across(b, "D+", 120)
        current = quality(b, PAIR, Z)
        trial = quality(c, PAIR, Z)
        self.assertAlmostEqual(trial["path"]["planar_skew_mm"], 0)
        self.assertAlmostEqual(trial["path"]["skew_mm"], 3)
        veto = reasons(current, trial, .05)
        self.assertIn("physical_skew", veto)
        self.assertIn("transition_sequence", veto)
        self.assertIn("extra_transitions", veto)

    def test_same_via_counts_different_spans(self):
        b = across(across(board(), "D+", 120), "D-", 100, "Inner2")
        q = measure(b, PAIR, Z)
        self.assertEqual(q["p"]["vias"], q["n"]["vias"])
        self.assertFalse(q["symmetric"])
        self.assertAlmostEqual(q["skew_mm"], .4)

    def test_through_pin_is_referenced_to_top(self):
        b = board()
        for p in b.comps["B"].pads:
            p.layers = frozenset({"*"})
            p.geometry = (replace(p.geometry[0], layer="*"),)
        b.segs = [replace(s, x2=120) for s in b.segs] + [
            replace(s, layer="Bottom", x1=120) for s in b.segs]
        b.vias = [Via(s.net, 120, s.y1, 12, 6) for s in b.segs[:2]]
        q = measure(b, PAIR, Z)
        self.assertTrue(q["symmetric"])
        self.assertEqual([s["kind"] for s in q["p"]["transitions"]], ["via", "pin"])
        self.assertAlmostEqual(q["p"]["barrel_mm"], 3)
        self.assertEqual(q["via_separations_mil"], [20])

    def test_bad_stackup_and_multidrop_fail_closed(self):
        b = board()
        for z in ({}, dict(Z, Inner1=1.5), dict(Z, Top=float("nan")), dict(Z, Bottom=-1)):
            with self.assertRaises(ValueError):
                measure(b, PAIR, z)
        b.comps["B"].pads.append(replace(b.comps["B"].pads[0], num="extra"))
        with self.assertRaisesRegex(ValueError, "distinct terminal"):
            measure(b, PAIR, Z)

    def test_matching_must_follow_order_and_avoid_growth(self):
        b = across(across(board(), "D+", 120), "D-", 100)
        q = quality(b, PAIR, Z)
        self.assertEqual(q["unpaired_vias"], 0)
        other = dict(q, path=dict(q["path"], via_separations_mil=[100, 100]))
        self.assertIn("via_position", reasons(q, other, .05))
        self.assertIn("no_gain", reasons(q, q, .05))

    def test_series_accumulation_respects_physical_polarity(self):
        b = board()
        b.diff_pairs.append(dict(PAIR, name="b", p="E-", n="E+"))
        for s in b.segs[:]:
            sign, y = s.net[-1], s.y1
            x = 220 if sign == "+" else 217
            ref = "C" + sign
            c = b.comps[ref] = Comp(ref, "", x, y, 0, (x-1, y-1, x+12, y+1))
            for pin, net, dx in [("1", s.net, 0), ("2", "E"+sign, 10 if sign == "+" else 16)]:
                c.pads.append(Pad(ref, pin, net, x+dx, y,
                                  geometry=(PadShape("circle", "Top", ((x+dx, y),), 2),)))
            b.comps["B"].pads[0 if sign == "+" else 1].net = "E"+sign
            s.x2 = x
            b.segs.append(Seg("E"+sign, "Top", c.pads[1].x, y, 420, y, 5))
        for dp in b.diff_pairs:
            self.assertLess(measure(b, dp, Z)["skew_mm"], .127)
        cfg = dict(name="tx", positive_nets=["D+", "E+"], max_skew_mm=.127)
        row, = channels(b, [cfg], Z)
        self.assertAlmostEqual(row["skew_mm"], 6*.0254)
        self.assertFalse(row["accepted"])
        with self.assertRaisesRegex(ValueError, "polarity"):
            channels(b, [dict(cfg, positive_nets=["D+", "E-"])], Z)


class TestRefine(unittest.TestCase):
    def test_prior_layout_available_only_after_first_change(self):
        b = board()
        trial = Path("work")
        attempts = list(proposals(trial, 1, [], ["mid"], b, b))
        self.assertEqual([x[2] for x in attempts], ["current"])
        c = replace(b, segs=list(reversed(b.segs)))
        attempts = list(proposals(trial, 2, [trial / "cached"], ["mid", "fine"], b, c))
        self.assertEqual([x[2] for x in attempts], ["reuse", "current", "current", "initial", "initial"])
        self.assertIs(attempts[1][-1], c)
        self.assertIs(attempts[3][-1], b)
        self.assertEqual(len({x[0] for x in attempts}), 5)

    def test_full_merge_preserves_other_copper(self):
        seed = board()
        b = across(seed, "D+", 120)
        b.segs.append(Seg("OTHER", "Top", 40, 210, 80, 210, 6))
        before = tracks(b)
        si = run_si(b)
        self.assertEqual(targets(b, si, None), [PAIR])
        winner, info = assess(b, seed, PAIR, Z, quality(b, PAIR, Z), si, .05)
        self.assertIsNotNone(winner, info)
        self.assertEqual(tracks(b), before)
        self.assertIs(winner.segs[0], b.segs[-1])
        self.assertFalse(winner.vias)
        self.assertEqual(info["after"]["uncoupled_mid_mm"], 0)

    def test_widening_neckdown_rechecks_clearance_and_gap(self):
        b = board()
        seed = replace(b, segs=[replace(s, w=3) for s in b.segs])
        merged, count = splice(b, seed, PAIR)
        self.assertEqual(count, 2)
        self.assertTrue(all(s.w == 5 for s in merged.segs))
        with self.assertRaisesRegex(ValueError, "Clearance"):
            splice(b, seed, dict(PAIR, gap_mil=16))
        b.segs.append(Seg("OTHER", "Top", 80, 129.5, 100, 129.5, 5))
        with self.assertRaisesRegex(ValueError, "OTHER"):
            splice(b, seed, PAIR)

    def test_through_via_drill_and_ambiguity(self):
        b = board()
        b.vias.append(Via("GND", 70, 220, 12, 6))
        seed = across(across(board(), "D+", 120), "D-", 100)
        for v in seed.vias:
            v.drill = 9
        merged, _ = splice(b, seed, PAIR)
        self.assertEqual({v.drill for v in merged.vias}, {6})
        b.vias.append(Via("GND", 120, 220, 12, 7))
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            splice(b, seed, PAIR)

    def test_no_detached_copper_or_illegal_layer(self):
        b = board()
        seed = replace(b, segs=b.segs + [Seg("D+", "Top", 80, 190, 90, 190, 5)])
        with self.assertRaisesRegex(ValueError, "branched"):
            splice(b, seed, PAIR)
        b.source["spec"] = {"net_rules": {"D+": {"layers": ["BottomLayer"]}}}
        with self.assertRaisesRegex(ValueError, "layer"):
            splice(b, b, PAIR)

    def test_locked_dsn_projects_only_non_target(self):
        b = board()
        b.source["dsn_to_board_offset"] = (10, 20)
        b.segs.append(Seg("OTHER", "Top", 110, 220, 170, 220, 5))
        text = ("(pcb test (unit mil) (structure (layer TopLayer (type signal)) "
                "(layer Inner1 (type signal)) (layer Inner2 (type signal)) (layer BottomLayer (type signal))))")
        result = locked_dsn(text, b, {"D+", "D-"})
        self.assertNotIn("D+", result)
        self.assertIn("100 200 160 200", result)
        self.assertIn("(type protect)", result)
        with self.assertRaisesRegex(ValueError, "wiring"):
            locked_dsn(result, b, set())

    def test_replay_rechecks_bytes_and_timeout(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            dsn, ses = base / "trial.dsn", base / "route.ses"
            dsn.write_bytes(b"dsn")
            ses.write_bytes(b"ses")
            r = attach_route_evidence(dict(exit=0, timed_out=False, incomplete=0,
                                           total_violations=0, pre_existing_violations=0), dsn, ses)
            doc = base / "router.json"
            doc.write_text(json.dumps(r))
            self.assertEqual(replay(base)[0], ses)
            doc.write_text(json.dumps(dict(r, timed_out=True)))
            self.assertIsNone(replay(base)[0])
            doc.write_text(json.dumps(r))
            ses.write_bytes(b"modified")
            self.assertIsNone(replay(base)[0])
