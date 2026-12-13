"""Adaptive envelope routing, rollback isolation and independent envelope readback."""

import copy
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_route_pairs import Z, corridor

from bench.audit_pair_trial import read, reference_choice
from bench.trial_view import reference_site
from free_router.io_easyeda import load_workdir
from free_router.model import Seg, Via
from free_router.route_pairs import _reference_conflict, route_adaptive, route_pairs


def routed(x):
    return replace(
        corridor(),
        segs=[Seg("LANE+", "Top", -45, 0, 0, 0, 5)],
        vias=[Via("AUX", x, 9, 18, 8)],
    )


class TestReference(unittest.TestCase):
    def test_genuine_open_route(self):
        b = corridor()
        q, r = route_adaptive(b, Z, reference_gap=11, budget=2400)
        self.assertTrue(r["accepted"])
        self.assertEqual(r["reference_search"], dict(mode="verified", attempts=1))
        self.assertTrue(q.segs)
        self.assertFalse(b.segs)
        self.assertIsNone(_reference_conflict(q, 11))
        for x in (0, -1, 101, float("nan")):
            with self.assertRaises(ValueError):
                route_adaptive(b, Z, reference_gap=x)

    def test_first_pass_filters_frozen_fallback(self):
        def route(b, z, series, **opts):
            self.assertFalse(opts["octagonal_reference"])
            opts["save_incumbent"](routed(21), dict(label="under"))
            opts["save_incumbent"](routed(24), dict(label="safe"))
            return routed(25), dict(accepted=True)

        history = []
        with patch("free_router.route_pairs.route_pairs", side_effect=route) as runner:
            candidate, r = route_adaptive(
                corridor(), Z, reference_gap=11, save_incumbent=lambda _, log: history.append(log)
            )
        self.assertEqual(runner.call_count, 1)
        self.assertEqual([s["label"] for s in history], ["safe"])
        self.assertEqual(history[0]["reference_search"], r["reference_search"])
        self.assertEqual(candidate.vias[0].x, 25)

    def test_second_pass_starts_clean_and_has_no_unsafe_escape(self):
        b = corridor()
        for first_open, strict_open in ((True, False), (False, False), (False, True)):
            history = []

            def route(original, z, series, **opts):
                self.assertIs(original, b)
                self.assertEqual(opts["locked"], ["MODE"])
                self.assertEqual(opts["budget"], 541)
                if opts["octagonal_reference"]:
                    if strict_open:
                        return None, dict(accepted=False, reason="failed strict")
                    opts["save_incumbent"](routed(24), dict(label="second"))
                    return routed(26), dict(accepted=True)
                opts["save_incumbent"](routed(25), dict(label="first"))
                if first_open:
                    return None, dict(accepted=False, reason="no proposal")
                return routed(21), dict(accepted=True)

            with patch("free_router.route_pairs.route_pairs", side_effect=route) as runner:
                candidate, r = route_adaptive(
                    b,
                    Z,
                    reference_gap=11,
                    save_incumbent=lambda _, v: history.append(v),
                    locked=["MODE"],
                    budget=541,
                )
            self.assertEqual(runner.call_count, 2)
            self.assertEqual(candidate is None, strict_open)
            self.assertEqual([h["label"] for h in history], [] if strict_open else ["second"])
            r["options"] = dict(adaptive_reference=True, octagonal_reference=True, reference_gap=11)
            log = reference_choice(r, {"LANE+": "HOST"})
            self.assertEqual(log["attempts"], 2)
            self.assertEqual(log["mode"], "strict")
            if first_open:
                self.assertEqual(log["reason"], "no proposal")
            else:
                self.assertAlmostEqual(log["conflict"]["gap_mil"], 30 / 2**0.5 - 11.5)

    def test_strict_rechecks_imported_copper_and_pending_candidates(self):
        history = []

        def finish(*args):
            save = args[-1]
            save(routed(21), dict(label="bad"))
            save(routed(25), dict(label="good"))
            return routed(21), dict(accepted=True)

        with patch("free_router.route_pairs._finish", side_effect=finish):
            q, r = route_pairs(
                corridor(),
                Z,
                reference_gap=11,
                octagonal_reference=True,
                save_incumbent=lambda _, v: history.append(v),
                budget=2400,
            )
        self.assertIsNone(q)
        self.assertFalse(r["accepted"])
        self.assertEqual(r["reason"], "Octagonal reference gap")
        self.assertEqual([v["label"] for v in history], ["good"])

    def test_reject_wrong_claims_and_stale_minimum(self):
        log = dict(attempts=2, mode="strict", conflict=_reference_conflict(routed(21), 11))
        options = dict(adaptive_reference=True, octagonal_reference=True, reference_gap=11)
        for field, value in (("gap_mil", 11), ("via", "GND"), ("via", "LANE+"), ("xy", [1])):
            altered = copy.deepcopy(log)
            altered["conflict"][field] = value
            with self.assertRaises(ValueError):
                reference_choice(dict(options=options, reference_search=altered), {"LANE+": "HOST"})
        with self.assertRaises(ValueError):
            reference_choice(dict(options=options), {})
        expected = [12.5, "LANE+", "AUX", [24, 9], "Top"]
        site = reference_site(routed(24), 11, expected)
        self.assertEqual(site["radius"], 22.5)
        for value in (None, [13, *expected[1:]]):
            with self.assertRaises(ValueError):
                reference_site(routed(24), 11, value)
        with self.assertRaises(ValueError):
            reference_site(routed(24), 13, expected)


BASE = Path("runs/cumulative-20261213")
STRICT = Path("runs/envelope-20261213")
CASES = ["auto12", "fixed12", "joint935", "five935", "five12"]


@unittest.skipUnless(
    all((d / k / "tracks.json").exists() for d in (BASE, STRICT) for k in CASES), "VL822 trials"
)
class TestEnvelopeFixtures(unittest.TestCase):
    def test_adaptive_gate_on_actual_routed_snapshots(self):
        for name in CASES:
            first, second = load_workdir(BASE / name), load_workdir(STRICT / name)
            gap = read(STRICT / name / "report.json")["options"]["reference_gap"]
            final = read(STRICT / f"checked-{name}.json")
            self.assertIsNone(_reference_conflict(second, gap))
            self.assertTrue(reference_site(second, gap, final["octagonal_reference_minimum_mil"]))
            needed = name in {"fixed12", "joint935", "five935"}
            with patch("free_router.route_pairs.route_pairs", side_effect=[(first, {}), (second, {})]) as f:
                result, report = route_adaptive(corridor(), Z, reference_gap=gap)
            self.assertEqual(f.call_count, 1 + needed)
            self.assertIs(result, second if needed else first)
            if needed:
                witness = report["reference_search"]["conflict"]
                self.assertLess(witness["gap_mil"], gap)
                self.assertIn("SSRX0-", (witness["track"], witness["via"]))
