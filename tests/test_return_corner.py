"""Coupled corner geometry, physical readback, return ownership and deterministic replay."""

import json
import math
import unittest
from copy import deepcopy
from dataclasses import replace
from itertools import pairwise, product
from unittest.mock import patch

from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_return_corridor import BLANK, loaded
from test_route_pairs import corridor

from bench.audit_pair_trial import check_corner, verify
from bench.trial_view import compare, payload
from free_router import return_corner as co
from free_router.bundle_job import tracks
from free_router.layout_relief import infer_channels
from free_router.model import Seg, Via
from free_router.si import run_si

BASE = RUNS / "vl822-slides-20261212"
OUT = RUNS / "vl822-corners-20261212"


def sample(turn=0, flip=False, reverse=False):
    b = corridor(190)

    def pt(x, y):
        if flip:
            x = -x
        for _ in range(turn):
            x, y = -y, x
        return x, y

    for i, n in enumerate(("LANE+", "LANE-")):
        # Mirrored fanout topology with one extra launch bevel on the inner trace.
        a = 20 * i
        e = [(0, -120), (12, -108), (12, -50), (0, -38), (0, 0)]
        f = [(0, 0)] + ([(7, 7)] if i else []) + [(72, 7 * i), (98, 26 + 7 * i), (98, 87)]
        b.vias.append(Via(n, *pt(a, -a), 18, 8))
        for layer, path in (("Top", e), ("Bottom", f)):
            for j, (s, t) in enumerate(pairwise([pt(x + a, y - a) for x, y in path])):
                if reverse and (j + i) % 2:
                    s, t = t, s
                b.segs.append(Seg(n, layer, *s, *t, 5))
    return b


class TestCorners(unittest.TestCase):
    def test_invariant_under_rotation_mirror_and_unordered_arms(self):
        for turn, flip, reverse in product(range(4), (True, False), (True, False)):
            with self.subTest(turn=turn, flip=flip, reverse=reverse):
                b = sample(turn, flip, reverse)
                b.segs.reverse()
                a, n = next(co._coupled(b, [0, 1], b.diff_pairs[0]))
                self.assertEqual((a.diagonal, n.diagonal), (False, True))
                self.assertEqual(a.x, n.x)
                change = []
                for c in (a, n):
                    edits = c.draw(b, 5, 4, 6, 14)
                    change.append(sum(b.segs[i].length - s.length for i, s in edits.items()))
                    for i, s in edits.items():
                        self.assertEqual(co._direction(*co._ends(s)), co._direction(*co._ends(b.segs[i])))
                        self.assertEqual((s.w, s.layer, s.net), (b.segs[i].w, b.segs[i].layer, b.segs[i].net))
                self.assertAlmostEqual(*change)
                self.assertAlmostEqual(
                    change[0], 2 * (math.sqrt(2) - 1) * 6 + (2 - math.sqrt(2)) * 14 - math.sqrt(2) * 5
                )
                self.assertGreater(change[0], 0)

    def test_walk_stops_at_via_branch_width_change_or_layer_boundary(self):
        for kind in ("via", "branch", "width", "layer", "arc", "angle"):
            b = sample()
            if kind == "via":
                b.vias.append(Via("LANE+", 12, -50, 16, 8))
            elif kind == "branch":
                b.segs.append(Seg("LANE+", "Top", 12, -50, -18, -50, 5))
            else:
                b.segs[2] = replace(
                    b.segs[2],
                    **dict(width=dict(w=6), layer=dict(layer="Bottom"), arc=dict(arc=0), angle=dict(x1=11))[
                        kind
                    ],
                )
            self.assertFalse(list(co._coupled(b, [0, 1], b.diff_pairs[0])), kind)

    def test_short_or_reversing_segment_rejected(self):
        b = sample()
        a, n = next(co._coupled(b, [0, 1], b.diff_pairs[0]))
        for c in (a, n):
            for params in ((0, 0, 11, 4), (4, 0, 15, 2), (2, 33, 3, 34)):
                with self.assertRaises(ValueError):
                    c.draw(b, *params)

    def test_can_filter_all_sites_by_hole_clearance(self):
        b = sample()
        b.source.update(hole_gap_mil=60, editor_gaps={("Via", "Via"): 6})
        corners = next(co._coupled(b, [0, 1], b.diff_pairs[0]))
        via = Via("GND", -30, -15, 18, 8)
        self.assertFalse(co._layouts(b, corners, via, [(-30, -15)], [45, 54], 11))


@unittest.skipUnless((OUT / "review-vl822.json").exists(), "Missing corner trial")
class TestCornerTrial(unittest.TestCase):
    def test_undo_matches_input_and_high_speed_paths(self):
        folder = OUT / "route-vl822"
        base = read(BASE / "review-vl822.json")
        audit = verify(
            CASE / "junctionverified-audit",
            BLANK / "input-104",
            folder,
            folder / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
            (2, 1),
        )
        audit = json.loads(json.dumps(audit, allow_nan=False))
        p = audit["return_corner"]
        self.assertEqual(p["before_sha256"], base["sha256"])
        self.assertEqual(p["pair"], "DP17")
        self.assertLess(max(p["new_mil"]), 39)
        self.assertTrue(all(t["new_mil"] <= t["old_mil"] + 1e-7 for t in p["readings"]))
        for key in (
            "return_corridor",
            "return_balance",
            "pair_via_slides",
            "branches",
            "ordinary_paths",
            "channels",
            "placements",
            "ground_fanout",
            "lines",
            "vias",
        ):
            self.assertEqual(audit[key], base[key], key)
        self.assertFalse(audit["issues"])
        before = payload(BASE / "route-vl822", base)
        after = payload(folder, audit)
        self.assertEqual(compare(after, before), ["DP17"])
        after["holes"][p["via_indices"][1]][1] += 1
        with self.assertRaises(ValueError):
            compare(after, before)

    def test_determinism_and_locking(self):
        b = loaded(BASE / "route-vl822")
        r = read(BASE / "route-vl822" / "report.json")
        saved = tracks(b), deepcopy(r)
        z = read(Z_FILE)
        series = infer_channels(b)
        cand, details = co.optimize(b, r, z, series, (), 120000)
        self.assertEqual(tracks(cand), read(OUT / "route-vl822" / "tracks.json"))
        self.assertEqual(
            details["return_corner"]["lines"], read(OUT / "review-vl822.json")["return_corner"]["lines"]
        )
        self.assertEqual(saved, (tracks(b), r))
        for locked in (["GND"], ["SSRX0-"]):
            self.assertIsNone(co.optimize(b, r, z, series, locked, 120000))
        self.assertIsNone(co.optimize(b, r, z, series, (), 4))

    def test_solve_three_annuli_when_incumbent_ground_is_offset(self):
        b = loaded(BASE / "route-vl822")
        r = read(BASE / "route-vl822" / "report.json")
        plan = read(OUT / "review-vl822.json")["return_corner"]
        k = plan["ground_index"]
        v = b.vias[k]
        b.vias[k] = replace(v, x=v.x - 1.5, y=v.y + 0.5)
        row = next(t for t in r["pairs"] if t["name"] == plan["source_pair"])
        row["moves"][plan["move_index"]]["after"] = list(co._xy(b.vias[k]))
        co.ground_review.review(b, {"GND"})
        z = read(Z_FILE)
        series = infer_channels(b)
        saved = tracks(b)
        after, details = co.optimize(b, r, z, series, (), 120000)
        self.assertEqual(len(details["return_corner"]["vias"]), 3)
        self.assertNotEqual(b.vias[k], after.vias[k])
        audit = json.loads(json.dumps(details))
        audit["options"]["return_corners"] = True
        with patch("bench.audit_pair_trial.read", return_value=tracks(after)):
            restored = check_corner(after, audit, run_si(after), loaded(BLANK / "input-104"), z, series)
        self.assertEqual(saved, restored[3])
        self.assertEqual(saved, tracks(b))

    def test_reject_misreported_corner_compensation(self):
        b = loaded(OUT / "route-vl822")
        r = read(OUT / "route-vl822" / "report.json")
        missing = loaded(BLANK / "input-104")
        si = run_si(b)
        for mutate in (
            lambda p: p["return_corner"]["parameters_mil"].update(extension=5),
            lambda p: p["return_corner"]["parameters_mil"].update(advance=3),
            lambda p: p["return_corner"].update(saved_per_leg_mm=1),
            lambda p: p["return_corner"]["via_indices"].reverse(),
            lambda p: p["return_corner"]["lines"].pop(),
            lambda p: p["return_corner"].update(new_mil=[4, 4]),
            lambda p: p["options"].update(locked=["SSRX0+"]),
            lambda p: p["options"].update(return_corners=False),
        ):
            altered = deepcopy(r)
            mutate(altered)
            with self.assertRaises(ValueError):
                check_corner(b, altered, si, missing, read(Z_FILE), read(CHANNEL_FILE))
