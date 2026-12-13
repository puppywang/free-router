"""Automatic paired via reduction with a locked board outside the selected group."""

import unittest
from collections import Counter
from unittest.mock import patch

from test_fanout_escape import pin
from test_joint_board import CASE, CHANNEL_FILE, RUNS, Z_FILE, read
from test_route_pairs import Z, corridor

from bench.audit_pair_trial import verify
from free_router import pair_exchange as pe
from free_router.bundle_job import tracks
from free_router.model import Comp, Seg, Via
from free_router.route_pairs import route_pairs


def tunnel():
    b = corridor(140)
    b.source["hole_gap_mil"] = 11.8
    for i, sign in enumerate((1, -1)):
        n = "LANE+" if i == 0 else "LANE-"
        y = 10 * sign
        b.vias.extend([Via(n, x, y, 12, 6) for x in (-70, 70)])
        b.segs.extend(
            [
                Seg(n, layer, x, y, u, y, 5)
                for x, u, layer in [(-172, -70, "Top"), (-70, 70, "Bottom"), (70, 172, "Top")]
            ]
        )
    return b


def crossed():
    b = tunnel()
    b.diff_pairs.append(dict(b.diff_pairs[0], p="BUS+", n="BUS-", name="SUPPORT"))
    for ref, x in [("J3", -135), ("J4", 135)]:
        b.comps[ref] = Comp(
            ref,
            "",
            x,
            -88,
            0,
            (x - 6, -104, x + 6, -72),
            [pin(ref, i + 1, n, "Top", x, -78 - 20 * i, 5) for i, n in enumerate(("BUS+", "BUS-"))],
        )
    for i, n in enumerate(("BUS+", "BUS-")):
        y = -78 - 20 * i
        h = 39 + i * 18
        x = 33 + 20 * i
        points = [
            (-135, y),
            (-x - 11, y),
            (-x, y + 11),
            (-x, h - 11),
            (-x + 11, h),
            (x - 11, h),
            (x, h - 11),
            (x, y + 11),
            (x + 11, y),
            (135, y),
        ]
        b.segs.extend(Seg(n, "Top", *a, *q, 5) for a, q in zip(points, points[1:]))
    return b


class JointExchange(unittest.TestCase):
    def test_surface_shortcut_without_a_blocking_pair(self):
        b = tunnel()
        old = tracks(b)
        q, log = route_pairs(b, Z, pair_exchanges=1)
        self.assertTrue(log["accepted"])
        self.assertFalse(q.vias)
        (event,) = log["pair_exchanges"]
        self.assertEqual(event["blockers"], [])
        self.assertEqual(event["saved_vias"], 4)
        self.assertGreater(event["saved_mm"], 5)
        self.assertEqual(tracks(b), old)

    def test_joint_surface_route_and_companion_both_change(self):
        b = crossed()
        old = tracks(b)
        q, log = route_pairs(b, Z, pair_exchanges=1, via_limit=0)
        self.assertTrue(log["exchange_only"])
        self.assertFalse(q.vias)
        self.assertEqual(log["targets"], ["HOST", "SUPPORT"])
        (event,) = log["pair_exchanges"]
        self.assertEqual(event["blockers"], ["SUPPORT"])
        self.assertGreater(event["projected_hits"]["SUPPORT"], 0)
        for row in log["pairs"]:
            prev = event["before"][row["name"]]["path"]
            path = pe.quality(q, next(dp for dp in q.diff_pairs if dp["name"] == row["name"]), Z)["path"]
            self.assertEqual(row["after"]["path"], path)
            for leg in ("p", "n"):
                self.assertLess(path[leg]["mm"], prev[leg]["mm"])
            self.assertLessEqual(path["skew_mm"], prev["skew_mm"] + 1e-6)
        self.assertFalse(any(log["after"].values()))
        self.assertEqual(tracks(b), old)

    def test_fixed_obstacle_or_protected_net_blocks_exchange(self):
        for lock in ("BUS-", "LANE+", "protected", "invalid pitch"):
            b = crossed()
            original = tracks(b)
            if lock == "protected":
                b.source["spec"] = {"prewires": {"wires": [{"net": "BUS+"}]}}
            if lock == "invalid pitch":
                b.diff_pairs[1].pop("gap_mil")
            q, r = route_pairs(b, Z, pair_exchanges=1, locked=[lock])
            self.assertIsNone(q)
            self.assertFalse(r["pair_exchanges"])
            self.assertEqual(original, tracks(b))

    def test_opt_in_and_limits_on_completed_boards(self):
        for options in ({}, {"pair_exchanges": 0}, {"pair_exchanges": 1, "budget": 1}):
            b = crossed()
            q, r = route_pairs(b, Z, **options)
            self.assertIsNone(q)
            self.assertFalse(r["accepted"])
            self.assertEqual(tracks(b), tracks(crossed()))
        for count in (True, 9, -1, 0.5):
            with self.assertRaisesRegex(ValueError, "exchange budget"):
                route_pairs(crossed(), Z, pair_exchanges=count)
        with self.assertRaisesRegex(ValueError, "separate passes"):
            route_pairs(crossed(), Z, pair_exchanges=1, shorten=True)

    def test_retry_a_second_grid_when_first_companion_fails(self):
        original = pe.rp._solutions
        calls = []

        def first_blocked(board, dp, *args, **kw):
            if dp["name"] == "SUPPORT":
                calls.append(args[5])
                if len(calls) == 1:
                    return
            yield from original(board, dp, *args, **kw)

        with patch.object(pe.rp, "_solutions", side_effect=first_blocked):
            q, r = route_pairs(crossed(), Z, pair_exchanges=1, budget=60000)
        self.assertIsNotNone(q)
        self.assertEqual(len(calls), 2)
        self.assertLessEqual(sum(calls), 30000)
        self.assertTrue(r["pair_exchanges"][0]["accepted"])

    def test_reject_incomplete_group_and_bad_final_graph(self):
        b = crossed()
        old = tracks(b)
        with patch.object(pe, "review", side_effect=ValueError("detached copper")):
            q, r = route_pairs(b, Z, pair_exchanges=1)
        self.assertIsNone(q)
        self.assertFalse(r["accepted"])
        self.assertGreater(r["pair_exchanges"][0]["rejected"]["detached copper"], 0)
        self.assertEqual(old, tracks(b))


BLANK = RUNS / "vl822-ground-20261212"
OUT = RUNS / "vl822-portfolio-20261212"


@unittest.skipUnless((OUT / "review-final.json").is_file(), "Local VL822 exchange cases unavailable")
class JointReadback(unittest.TestCase):
    def test_complete_board_and_connected_exchange_from_same_layout(self):
        out = OUT / "route-final"
        r = verify(
            CASE / "junctionverified-audit",
            BLANK / "input-104",
            out,
            out / "physical",
            read(Z_FILE),
            read(CHANNEL_FILE),
        )
        self.assertEqual((r["omitted"], r["input_groups"], r["pair_count"]), (104, 286, 20))
        self.assertFalse(r["issues"])
        self.assertLess(r["max_skew_mm"], 0.0011)
        self.assertLess(r["branch_max_skew_mm"], 1.27)
        self.assertEqual(len(r["returns"]), 22)
        self.assertTrue(all(not check["missing"] for check in r["returns"]))
        out = OUT / "route-retrofit"
        report = verify(BLANK / "route-array", None, out, out / "physical", read(Z_FILE), read(CHANNEL_FILE))
        self.assertEqual(set(report["pairs"]), {"DP14", "DP17"})
        self.assertEqual(report["ground_fanout"], r["ground_fanout"])
        self.assertEqual(report["vias"], 191)

    def test_three_layouts_have_identical_nonparticipant_copper(self):
        for suffix in ("", "-shift", "-tight"):
            with self.subTest(layout=suffix):
                base = read(BLANK / ("review-array" + suffix + ".json"))
                review = read(OUT / ("review-final" + suffix + ".json"))
                self.assertEqual(len(review["ordinary_paths"]), 1137)
                self.assertEqual(review["ordinary_paths"], base["ordinary_paths"])
                self.assertEqual(review["branches"], base["branches"])
                self.assertEqual(base["vias"] - review["vias"], 4)
                self.assertEqual(
                    set(k for k in base["pairs"] if base["pairs"][k] != review["pairs"][k]), {"DP14", "DP17"}
                )
                self.assertFalse(review["issues"])
                old = read(BLANK / ("route-array" + suffix) / "tracks.json")
                joint = read(OUT / ("route-final" + suffix) / "tracks.json")
                self.assertEqual(joint, read(OUT / ("route-retrofit" + suffix) / "tracks.json"))
                changed = {
                    review["pairs"][k]["path"][leg]["net"] for k in ("DP14", "DP17") for leg in ("p", "n")
                }
                for kind in ("lines", "vias", "arcs"):

                    def frozen(rows):
                        return Counter(tuple(r) for r in rows if r[0] not in changed)

                    self.assertEqual(frozen(old[kind]), frozen(joint[kind]))
                for leg in ("p", "n"):
                    a = base["pairs"]["DP17"]["path"][leg]
                    b = review["pairs"]["DP17"]["path"][leg]
                    self.assertAlmostEqual(a["mm"], b["mm"], places=6)
                    self.assertEqual(a["vias"], b["vias"])
                    self.assertEqual(review["pairs"]["DP14"]["path"][leg]["vias"], 0)
