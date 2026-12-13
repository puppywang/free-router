"""Coupled escape from a reference-plane envelope conflict on an independent four-layer board."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import patch

from test_fanout_escape import pin
from test_route_pairs import Z, corridor

from bench.audit_pair_trial import reference_choice
from bench.audit_prefix_fit import review
from free_router import layer_fit as lf
from free_router import reference_fit as fit
from free_router import route_pairs as rp
from free_router.bundle_job import tracks
from free_router.model import Comp, Seg, Via
from free_router.si import run_si


def two_lanes():
    b = corridor(125)
    b.comps.clear()
    b.source.update(tracks="unit", hole_gap_mil=8, editor_gaps={("Track", "Via"): 5}, pair_reference_gap=18.5)
    b.diff_pairs.append(dict(b.diff_pairs[0], name="SENSOR", p="AUX+", n="AUX-"))
    for sign, dp in zip([1, -1], b.diff_pairs):
        for j, key in enumerate(("p", "n")):
            y = sign * (9 + 20 * j)
            x1, x2 = -51 + sign * 10, 51 + sign * 10
            net = dp[key]
            for side in [-1, 1]:
                ref = dp["name"] + str(side)
                x = side * 172
                h = y + 34 * sign
                c = b.comps.setdefault(
                    ref, Comp(ref, "", x, sign * 53, 0, (x - 6, sign * 53 - 16, x + 6, sign * 53 + 16))
                )
                c.pads.append(pin(ref, j + 1, net, "Top", x, h, 5))
                pts = [
                    (x, h),
                    (side * 147, h),
                    (side * 137, y + 24 * sign),
                    (side * 121, y + 24 * sign),
                    (side * 97, y),
                    (x1 if side < 0 else x2, y),
                ]
                b.segs.extend(Seg(net, "Top", *a, *c, 5) for a, c in zip(pts, pts[1:]))
            b.segs.append(Seg(net, "Bottom", x1, y, x2, y, 5))
            b.vias.extend(Via(net, x, y, 12, 6) for x in (x1, x2))
        b.vias.extend(Via("GND", x, sign * 56, 15, 7) for x in (x1, x2))
    pairs = [dict(name=d["name"], after=lf.quality(b, d, Z), moves=[]) for d in b.diff_pairs]
    return b, dict(
        pairs=pairs,
        ground_targets={"GND": {}},
        targets=[d["name"] for d in b.diff_pairs],
        options=dict(
            adaptive_reference=True,
            octagonal_reference=True,
            reference_gap=18.5,
            reference_fit_enabled=True,
            budget=4096,
            locked=[],
        ),
    )


def ordinary():
    from test_prefix_fit import simple

    from free_router.pair_path import _path

    b, r = simple()
    n = "MODE"
    for ref, y, side in (("R1", 72, "Top"), ("R2", 21, "Bottom")):
        b.comps[ref] = Comp(ref, "", 0, y, 0, (-4, y - 4, 4, y + 4), [pin(ref, 1, n, side, 0, y, 3)], side=side)
        b.segs.append(Seg(n, side, 0, y, 0, 36, 5))
    b.vias.append(Via(n, 0, 36, 12, 6))
    b.source["pair_reference_gap"] = 18.5
    r.update(signal_targets=[n], signals=[dict(net=n, paths=[_path(b, b.nets()[n], Z, branched=True)])])
    r["options"].update(
        adaptive_reference=True,
        octagonal_reference=True,
        reference_gap=18.5,
        reference_fit_enabled=True,
        budget=4096,
    )
    return b, r


def repair(b, r, locked=()):
    empty = replace(b, segs=[], vias=[])
    with patch.object(rp, "route_pairs", return_value=(b, deepcopy(r))) as search:
        t, log = rp.route_adaptive(empty, Z, reference_gap=18.5, locked=locked, budget=4096)
        assert search.call_count == 1
    return t, json.loads(json.dumps(log))


def readback(b, t, log):
    groups = {d[k]: d["name"] for d in t.diff_pairs for k in ("p", "n")}
    reference_choice(log, groups)
    return review(t, log, run_si(t), replace(b, segs=[], vias=[]), Z, [], raw=tracks(t), reference=True)


class TestLocalReference(unittest.TestCase):
    def test_straight_ordinary_via_slides_without_changing_the_pair(self):
        b, r = ordinary()
        t, log = repair(b, r)
        plan = log["reference_fit"]
        self.assertEqual(plan["groups"], [])
        self.assertEqual(plan["ordinary"], ["MODE"])
        self.assertEqual(len(plan["lines"]), 2)
        self.assertAlmostEqual(t.vias[-1].y, 37.2)
        self.assertEqual(t.segs[:-2], b.segs[:-2])
        self.assertEqual(t.vias[:-1], b.vias[:-1])
        self.assertIsNone(fit.optimize(b, r, Z, [], ["MODE"], 4096))
        _, prev, _, raw, proof = readback(b, t, log)
        self.assertEqual(prev["signals"], json.loads(json.dumps(r["signals"])))
        self.assertEqual(raw, tracks(b))
        self.assertAlmostEqual(proof["sites"][0]["after_mil"], 18.7)
        for target in ("before", "after"):
            fake = deepcopy(log)
            fake["reference_fit"]["slides"][0][target][0]["mm"] += 0.05
            with self.assertRaises(ValueError):
                readback(b, t, fake)
        # A via on a corner or on a branch has no straight sliding axis.
        b.segs[-1] = replace(b.segs[-1], x1=2)
        self.assertIsNone(fit._via_piece(b, "MODE", 4))
        b.segs.append(Seg("MODE", "Bottom", 0, 36, 48, 36, 5))
        self.assertIsNone(fit._via_piece(b, "MODE", 4))

    def test_common_dead_end_uses_bounded_recovery_and_rechecks_requested_margin(self):
        b, r = ordinary()
        empty = replace(b, segs=[], vias=[])
        bad = dict(
            accepted=False, reason="routing failure", signal_searches=[dict(name="MODE", reason="blocked")]
        )
        with patch.object(rp, "route_pairs", side_effect=[(None, bad), (None, bad), (b, deepcopy(r))]) as route:
            t, result = rp.route_adaptive(empty, Z, reference_gap=18.5)
            self.assertEqual([c.kwargs["reference_gap"] for c in route.call_args_list], [18.5, 18.5, 18])
        self.assertIsNone(rp._reference_conflict(t, 18.5))
        self.assertEqual(result["reference_search"]["mode"], "recovered")
        self.assertEqual(result["reference_search"]["blockers"], ["MODE"])
        log = json.loads(json.dumps(result))
        readback(b, t, log)
        log["reference_search"]["construction_gap_mil"] = 17
        with self.assertRaises(ValueError):
            readback(b, t, log)
        for blocked in (False, True):
            stale = dict(bad, signal_searches=[dict(name="OTHER", reason="blocked")])
            with patch.object(
                rp,
                "route_pairs",
                side_effect=[(None, bad), (None, bad if blocked else stale), (b, deepcopy(r))],
            ) as route:
                t, result = rp.route_adaptive(empty, Z, reference_gap=18.5, locked=["MODE"])
                self.assertEqual(route.call_count, 3 if blocked else 2)
                self.assertEqual(result["reference_search"]["attempts"], route.call_count)
                self.assertIsNone(t)
                self.assertFalse(result["accepted"])

    def test_both_pairs_must_yield(self):
        b, r = two_lanes()
        original = tracks(b)
        self.assertEqual(len(list(rp._reference_conflicts(b, 18.5))), 8)
        for n in ["LANE+", "AUX-"]:
            self.assertIsNone(fit.optimize(b, r, Z, [], [n], 4096))
        t, log = repair(b, r)
        self.assertFalse(rp._reference_conflict(t, 18.5))
        self.assertEqual(tracks(b), original)
        self.assertFalse(rp._open(t)[0])
        self.assertEqual(log["reference_search"]["mode"], "local")
        prev, _, _, raw, summary = readback(b, t, log)
        self.assertEqual(original, raw)
        self.assertEqual(original, tracks(prev))
        self.assertEqual(len(summary["sites"]), 8)
        self.assertEqual(len(summary["vias"]), 8)
        self.assertEqual(len(summary["groups"]), 2)
        for row in summary["groups"]:
            self.assertEqual(row["reach_mil"], 8)
            self.assertAlmostEqual(row["after"]["path"]["skew_mm"], 0)
            self.assertAlmostEqual(row["new_profile"]["peak_mm"], 0)
        self.assertTrue(all(p["new_mil"] <= p["old_mil"] for p in summary["readings"]))

    def test_unrelated_labels_and_reversed_input(self):
        b, r = two_lanes()
        b.segs = [replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1) for s in reversed(b.segs)]
        b.vias.reverse()
        for i, d in enumerate(b.diff_pairs):
            d["name"] = "Pair" + str(8 - i)
            d["p"], d["n"] = d["n"], d["p"]
            r["pairs"][i].update(name=d["name"], after=lf.quality(b, d, Z))
            r["targets"][i] = d["name"]
        t, log = repair(b, r)
        readback(b, t, log)
        self.assertFalse(rp._reference_conflict(t, 18.5))

    def test_bounded_and_no_repair_without_plane_ownership(self):
        b, r = two_lanes()
        self.assertIsNone(fit.optimize(b, r, Z, [], [], 511))
        self.assertIsNone(fit.optimize(b, dict(r, ground_targets={}), Z, [], [], 4096))
        self.assertIsNone(
            fit.optimize(replace(b, vias=[v for v in b.vias if v.net != "GND"]), r, Z, [], [], 4096)
        )
        self.assertIsNone(
            fit.optimize(replace(b, source=dict(b.source, pair_reference_gap=8)), r, Z, [], [], 4096)
        )

    def test_strict_retry_when_local_is_disabled_or_rejected(self):
        b, r = two_lanes()
        strict, _ = repair(b, r)
        for disable in (True, False):
            with patch.object(rp, "route_pairs", side_effect=[(b, r), (strict, r)]) as f:
                t, log = rp.route_adaptive(
                    replace(b, segs=[], vias=[]),
                    Z,
                    reference_gap=18.5,
                    reference_fit_enabled=not disable,
                    locked=[] if disable else ["LANE+"],
                )
            self.assertEqual(f.call_count, 2)
            self.assertTrue(f.call_args.kwargs["octagonal_reference"])
            self.assertIs(t, strict)
            self.assertEqual(log["reference_search"]["mode"], "strict")

    def test_reject_omissions_and_false_repairs(self):
        b, r = two_lanes()
        t, log = repair(b, r)
        for change in ("locked", "participant", "conflict", "pin", "reserve", "budget", "undo", "hash", "mode"):
            altered = deepcopy(log)
            p = altered["reference_fit"]
            if change == "locked":
                altered["options"]["locked"] = ["AUX-"]
            if change == "participant":
                p["participants"].pop()
            if change == "conflict":
                p["conflicts"].pop()
            if change == "pin":
                p["groups"][0]["pinned"] = 1
            if change == "reserve":
                p["reserve_mil"] = 1.0
            if change == "budget":
                altered["options"]["budget"] = 1
            if change == "undo":
                p["vias"][0]["before"][2] += 1
            if change == "hash":
                p["before_sha256"] = "0" * 64
            if change == "mode":
                altered["reference_search"]["mode"] = "strict"
            with self.subTest(change=change), self.assertRaises(ValueError):
                readback(b, t, altered)
