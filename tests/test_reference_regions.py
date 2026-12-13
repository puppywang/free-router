"""Conflict regions, fixed obstacles, and selection of complete alternative routes."""

import json
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_fanout_escape import pin
from test_reference_fit import ordinary, readback, repair, two_lanes
from test_route_pairs import Z

from bench.audit_pair_trial import read, reference_choice
from bench.audit_reference_choice import review
from bench.trial_view import pair_changes, strict_view
from free_router import layer_fit as lf
from free_router import reference_fit as fit
from free_router import route_pairs as rp
from free_router.bundle_job import tracks
from free_router.io_easyeda import load_workdir
from free_router.model import Comp, Seg, Via
from free_router.reference_choice import compare
from free_router.si import run_si


def separate():
    """Two component pairs with identical internal conflicts, physically far apart."""
    b, r = two_lanes()
    b.outline = (-210, -125, 630, 125)

    def rename(name):
        return name if name == "GND" else "NEXT_" + name

    for item in list(b.comps.values()):
        tag = rename(item.ref)
        x, y, u, v = item.bbox
        pads = [pin(tag, p.num, rename(p.net), "Top", p.x + 420, p.y, p.w / 2) for p in item.pads]
        b.comps[tag] = replace(item, ref=tag, x=item.x + 420, bbox=(x + 420, y, u + 420, v), pads=pads)
    b.segs += [replace(s, net=rename(s.net), x1=s.x1 + 420, x2=s.x2 + 420) for s in b.segs]
    b.vias += [replace(v, net=rename(v.net), x=v.x + 420) for v in b.vias]
    for dp in list(b.diff_pairs):
        other = dict(dp, name=rename(dp["name"]), p=rename(dp["p"]), n=rename(dp["n"]))
        b.diff_pairs.append(other)
        r["targets"].append(other["name"])
        r["pairs"].append(dict(name=other["name"], after=lf.quality(b, other, Z), moves=[]))
    return b, r


def shared():
    """Three distinct, short signal landings along one pair."""
    from free_router.pair_path import _path

    b, r = ordinary()
    for i, x in enumerate((-20, 20)):
        name = f"AUX_{i}"
        for j, (y, side) in enumerate(((72, "Top"), (21, "Bottom"))):
            ref = f"R{i + 3}{j}"
            pad = pin(ref, 1, name, side, x, y, 3)
            b.comps[ref] = Comp(ref, "", x, y, 0, (x - 4, y - 4, x + 4, y + 4), [pad], side=side)
            b.segs.append(Seg(name, side, x, y, x, 36, 5))
        b.vias.append(Via(name, x, 36, 12, 6))
        r["signal_targets"].append(name)
        r["signals"].append(dict(net=name, paths=[_path(b, b.nets()[name], Z, branched=True)]))
    return b, r


def planar():
    b, log = two_lanes()
    b.vias = [v for v in b.vias if v.net not in {"LANE+", "LANE-"}]
    b.segs = [replace(s, layer="Top") if s.net in {"LANE+", "LANE-"} else s for s in b.segs]
    log["pairs"][0]["after"] = lf.quality(b, b.diff_pairs[0], Z)
    return b, log


def island():
    b, r = two_lanes()
    b.diff_pairs = b.diff_pairs[:1]
    r["pairs"] = r["pairs"][:1]
    r["targets"] = r["targets"][:1]
    b.comps = {k: v for k, v in b.comps.items() if k.startswith("HOST")}
    b.segs = [s for s in b.segs if s.net.startswith("LANE")]
    b.vias = [v for v in b.vias if v.net.startswith("LANE") or v.net == "GND" and v.y > 0]
    for i, (y, side) in enumerate([(-112, "Top"), (-40, "Bottom")]):
        ref = f"R{i}"
        b.comps[ref] = Comp(
            ref, "", 0, y, 0, (-4, y - 4, 4, y + 4), [pin(ref, 1, "MODE", side, 0, y, 3)], side=side
        )
        b.segs.append(Seg("MODE", side, 0, y, 0, -15, 5))
    b.vias.append(Via("MODE", 0, -15, 12, 6))
    b.vias.append(Via("GND", -41, -19, 12, 6))
    b.source.update(dsn="test", dsn_to_board_offset=(0, 0))
    r["return_exchange"] = dict(events=[dict(signal="CTRL", ground="GND", site=[-41, -19])])
    r["options"].update(return_exchange_enabled=True)
    shell = (b.outline, [(-210, -125), (210, -125), (210, 125), (-210, 125)])
    return b, r, {k: [(shell, [])] for k in b.planes["GND"]}


class TestRegions(unittest.TestCase):
    def test_isolated_exchange_via_is_last_resort_and_must_be_owned(self):
        b, r, fills = island()
        initial = tracks(b)
        with (
            patch("free_router.layout_relief.source_text", return_value=""),
            patch("free_router.route_returns._fills", return_value=fills),
        ):
            self.assertIsNone(fit.optimize(b, r, Z, [], ["GND"], 4096))
            self.assertIsNone(fit.optimize(b, dict(r, return_exchange=None), Z, [], [], 4096))
            t, log = repair(b, r)
            self.assertEqual(tracks(b), initial)
            plan = log["reference_fit"]
            self.assertEqual(plan["checks"]["infeasible"], 4)
            self.assertEqual(plan["exchange_stitches"], [dict(index=len(t.vias) - 1, pair="HOST")])
            self.assertNotEqual(t.vias[-1], b.vias[-1])
            self.assertEqual(t.vias[-2], b.vias[-2])
            _, _, _, raw, proof = readback(b, t, log)
            self.assertEqual(raw, initial)
            self.assertTrue(all(m["new_mil"] <= m["old_mil"] + 1e-7 for m in proof["readings"]))
            for key in ("pair", "index", "empty", "lock", "site", "compact", "enabled"):
                fake = deepcopy(log)
                local = fake["reference_fit"]
                if key == "pair":
                    local["exchange_stitches"][0]["pair"] = "OTHER"
                elif key == "index":
                    local["exchange_stitches"][0]["index"] -= 1
                elif key == "empty":
                    local["exchange_stitches"] = []
                elif key == "lock":
                    fake["options"]["locked"] = ["GND"]
                elif key == "site":
                    fake["return_exchange"]["events"][0]["site"][0] += 5
                elif key == "compact":
                    local["compact"] = False
                else:
                    fake["options"]["return_exchange_enabled"] = False
                with self.subTest(key=key), self.assertRaises(ValueError):
                    readback(b, t, fake)

    def test_no_moving_a_stitch_into_a_plane_void(self):
        b, r, fills = island()
        window = ((-44, -8, -38, -6), [(-44, -8), (-38, -8), (-38, -6), (-44, -6)])
        fills["Inner2"][0][1].append(window)
        with (
            patch("free_router.layout_relief.source_text", return_value=""),
            patch("free_router.route_returns._fills", return_value=fills),
        ):
            result = fit.optimize(b, r, Z, [], [], 4096)
            if result:
                self.assertLess(result[0].vias[-1].y, -14)
            fills["Inner1"].clear()
            self.assertIsNone(fit.optimize(b, r, Z, [], [], 4096))

    def test_no_three_participant_limit(self):
        b, r = shared()
        t, log = repair(b, r)
        plan = log["reference_fit"]
        self.assertEqual(plan["regions"], [[0, 1, 2]])
        self.assertEqual(len(plan["slides"]), 3)
        self.assertEqual(len(plan["participants"]), 1)
        self.assertTrue(all(v.y == 37.2 for v in t.vias[-3:]))
        self.assertEqual(readback(b, t, log)[3], tracks(b))
        for regions in [[[0, 1], [2]], [[0, 1]], [[0, 1, 2, 2]], []]:
            wrong = deepcopy(log)
            wrong["reference_fit"]["regions"] = regions
            with self.assertRaises(ValueError):
                readback(b, t, wrong)

    def test_disjoint_regions_identical_replay_and_atomic_failure(self):
        b, r = separate()
        raw, prior = tracks(b), deepcopy(r)
        t, log = repair(b, r)
        _, _, _, restored, plan = readback(b, t, log)
        self.assertEqual(restored, raw)
        self.assertEqual(plan["regions"], [list(range(8)), list(range(8, 16))])
        self.assertEqual(len(plan["groups"]), 4)
        self.assertEqual(log, repair(b, r)[1])
        for item in ("NEXT_LANE+", "NEXT_AUX+"):
            self.assertIsNone(fit.optimize(b, r, Z, [], [item], 4096))
            self.assertEqual(tracks(b), raw)
            self.assertEqual(r, prior)
        altered = deepcopy(log)
        altered["reference_fit"]["regions"] = [list(range(16))]
        with self.assertRaises(ValueError):
            readback(b, t, altered)

    def test_planar_pair_can_yield_to_locked_neighbor(self):
        b, r = planar()
        b.source["pair_reference_gap"] = 16
        r["options"].update(reference_gap=16, locked=["AUX-"])
        t, log = fit.optimize(b, r, Z, [], ["AUX-"], 4096)
        log["reference_search"] = dict(
            mode="local", attempts=1, conflict=log["reference_fit"]["conflicts"][0]
        )
        plan = readback(b, t, json.loads(json.dumps(log)))[4]
        self.assertEqual(t.vias, b.vias)
        self.assertEqual([g["pair"] for g in plan["groups"]], ["HOST"])
        self.assertTrue(all(l["after"][0].startswith("LANE") for l in plan["lines"]))
        self.assertIsNone(fit.optimize(b, r, Z, [], ["LANE-", "AUX+"], 4096))

    def test_conflict_edges_connect_transitively_and_not_by_label(self):
        edges = [
            (("pair", "A"), ("signal", "X")),
            (("pair", "B"), ("signal", "Y")),
            (("pair", "C"), ("signal", "A")),
            (("pair", "B"), ("signal", "X")),
        ]
        self.assertEqual(list(fit._regions(edges)), [[0, 1, 3], [2]])


class TestComparisonView(unittest.TestCase):
    def test_declares_individual_tradeoffs_and_requires_matching_copper(self):
        p = dict(net="DATA+", mm=15, vias=1)
        n = dict(net="DATA-", mm=15, vias=1)
        before = dict(
            sha="sig",
            bounds=[],
            layers=[],
            nets=[],
            pads=[],
            moves=[],
            holes=[1, 2, 3],
            envelope=dict(limit=12),
            pairs={"P": [["", p, n, 0, 0.1]]},
            layer_lengths={"P": dict(mismatch_mm=0.08)},
            returns=[dict(net="DATA+", nearest_mil=20)],
            peaks={"P": 0.025},
        )
        comparison = dict(strict_sha256="sig", strict=dict(vias=3), selected=dict(vias=2))
        after = dict(
            before,
            sha="next",
            holes=[1, 2],
            peaks={"P": 0.032},
            returns=[dict(net="DATA+", nearest_mil=25)],
            reference_search=dict(mode="compared", comparison=comparison),
        )
        expected = {"P": {"peak_mm": [0.025, 0.032], "return_mil": [20, 25]}}
        self.assertEqual(pair_changes(before, after), expected)
        self.assertEqual(strict_view(after, before)["increases"], expected)
        for change in (dict(sha="bad"), dict(moves=["X"]), dict(holes=[]), dict(envelope=dict(limit=11))):
            with self.assertRaises(ValueError):
                strict_view(after, dict(before, **change))


class TestAlternative(unittest.TestCase):
    def _choose(self, extra, blocked=False):
        b, r = ordinary()
        repaired, _ = repair(b, r)
        strict = replace(repaired, vias=repaired.vias + extra)

        def complete(state):
            si = run_si(state)
            return dict(r, accepted=True, channels=[], issues=si["issues"], return_paths=si["return_paths"])

        failure = dict(reason="first failed", signal_searches=[dict(name="MODE", reason="blocked")])
        attempts = [
            (None, failure),
            (strict, complete(strict)),
            (None, failure) if blocked else (b, complete(b)),
        ]
        history = []
        with patch.object(rp, "route_pairs", side_effect=attempts) as route:
            q, log = rp.route_adaptive(
                replace(b, segs=[], vias=[]),
                Z,
                reference_gap=18.5,
                save_incumbent=lambda *args: history.append(args),
            )
        self.assertEqual([call.kwargs["reference_gap"] for call in route.call_args_list], [18.5, 18.5, 18])
        return b, strict, history, q, json.loads(json.dumps(log))

    def test_complete_comparison_has_independent_rollback(self):
        b, strict, history, trial, log = self._choose([Via("GND", -150, 60, 12, 6)])
        self.assertEqual(len(history), 1)
        backup, status = history[0]
        self.assertIs(backup, strict)
        self.assertEqual(status["reference_search"]["mode"], "strict")
        self.assertNotIn("reference_fit", status)
        self.assertEqual(log["reference_search"]["mode"], "compared")
        self.assertEqual(log["strict_copper"], tracks(strict))
        self.assertEqual(readback(b, trial, log)[3], tracks(b))
        review(trial, log, Z, [])
        for attr in ("selected", "strict"):
            bad = deepcopy(log)
            bad["reference_search"]["comparison"][attr]["transitions"] += 1
            with self.assertRaises(ValueError):
                review(trial, bad, Z, [])
        bad = deepcopy(log)
        bad["reference_fit"]["checks"]["pivots"] = 4097
        with self.assertRaises(ValueError):
            readback(b, trial, bad)

    def test_failed_or_equal_alternative_preserves_the_strict_solution(self):
        for failed in (True, False):
            _, strict, history, trial, log = self._choose([], blocked=failed)
            self.assertIs(trial, strict)
            self.assertFalse(history)
            self.assertNotIn("strict_copper", log)
            decision = reference_choice(log, {})
            self.assertEqual(decision["mode"], "strict")
            self.assertEqual(decision["attempts"], 3)
            self.assertEqual(decision["alternative"]["blockers"], ["MODE"])
            decision["alternative"]["construction_gap_mil"] = 17
            with self.assertRaises(ValueError):
                reference_choice(log, {})


ARCHIVE = Path("runs/regions-20261213")
ZFILE = Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json")
SERIES = Path("runs/vl822-tool-limit-20261212/channels.json")


@unittest.skipUnless((ARCHIVE / "fixed12.25" / "tracks.json").exists(), "no live fixture")
class TestSelection(unittest.TestCase):
    def test_restore_strict_copper_and_reject_modified_measurements(self):
        src = ARCHIVE / "fixed12.25"
        q = load_workdir(src)
        log = read(src / "report.json")
        self.assertEqual(log["reference_search"]["mode"], "compared")
        z = read(ZFILE)
        series = read(SERIES)
        review(q, log, z, series)
        reference_choice(log, {})
        for k in ("selected", "strict", "hash", "via", "reason", "gap"):
            altered = deepcopy(log)
            decision = altered["reference_search"]
            if k in ("selected", "strict"):
                decision["comparison"][k]["transitions"] += 2
            elif k == "hash":
                decision["comparison"]["strict_sha256"] = "f" * 64
            elif k == "via":
                altered["strict_copper"]["vias"][0][1] += 1
            elif k == "reason":
                decision["reason"] = ""
            elif k == "gap":
                decision["construction_gap_mil"] = 11
            with self.subTest(k=k), self.assertRaises(ValueError):
                reference_choice(altered, {})
                review(q, altered, z, series)

    def test_worse_quality_or_no_gain_keeps_strict(self):
        strict = Path("runs/gap-sweep-20261213/adaptfixed12p25")
        trial = ARCHIVE / "fixed12.25"
        previous, result = [read(f / "report.json") for f in (strict, trial)]
        a, b = [load_workdir(f) for f in (strict, trial)]
        z = read(ZFILE)
        self.assertTrue(compare(a, previous, b, result, z))
        self.assertFalse(compare(a, previous, a, previous, z))
        self.assertFalse(compare(b, result, a, previous, z))
        bad = dict(result, return_paths=[dict(p, nearest_mil=99) for p in result["return_paths"]])
        self.assertFalse(compare(a, previous, b, bad, z))
        self.assertFalse(compare(a, previous, b, dict(result, issues=["split"]), z))
        self.assertFalse(compare(a, previous, b, dict(result, inferred_channels=[]), z))
