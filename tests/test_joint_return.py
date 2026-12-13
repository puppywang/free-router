"""Frame invariance, transaction boundaries and verified differential return repair."""

import unittest
from copy import deepcopy
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

from test_route_pairs import corridor

from bench.audit_pair_trial import read
from bench.joint_return import inspect, verify
from bench.refine_return_windows import load
from free_router import joint_return as joint
from free_router import paired_bends as bends
from free_router import stitch_push
from free_router.bundle_job import tracks
from free_router.model import Seg, Via
from free_router.spacing import trace


def segment(a, b, net):
    return Seg(net, "Bottom", *a, *b, 5)


class Geometry(unittest.TestCase):
    def test_rotated_and_mirrored_folds_without_via_or_net_ids(self):
        dp = {"p": "X", "n": "Y", "width_mil": 5, "gap_mil": 7}
        for x, y in (((0, 1), (1, 0)), ((0, -1), (1, 0)), ((-1, 0), (0, -1))):
            board = corridor()
            board.segs = []
            board.vias = []
            for lane, net in enumerate(("X", "Y")):
                k = lane * 12
                pts = [(k, 0), (k, 13), (k + 3, 16), (k + 3, 80), (k - 8, 91), (k - 8, 114)]
                world = [(a * x[0] + b * y[0], a * x[1] + b * y[1]) for a, b in pts]
                board.segs.extend(segment(b, a, net) for a, b in pairwise(world))
                board.vias.append(Via(net, *world[-1], 18, 8))
            board.segs = board.segs[::2] + board.segs[1::2]
            ends = [(v.x, v.y) for v in reversed(board.vias)]
            runs = list(bends.chains(board, {"X", "Y"}))
            frame, _, arms = next(bends.approaches(runs, dp, *ends))
            self.assertEqual(frame, (x, y))
            new = joint.patch(board, bends.build(bends.fold(arms, 3), frame))
            self.assertEqual(len(new.segs), 6)
            for net in ("X", "Y"):
                old_length, new_length = (sum(s.length for s in b.segs if s.net == net) for b in (board, new))
                self.assertAlmostEqual(old_length - new_length, 6 * bends.BEND)
            with self.assertRaises(ValueError):
                bends.build(bends.fold(arms, 140), frame)

    def test_repacking_conserves_delay(self):
        waves = [(7, 9), (10, 11), (7, 9), (12, 8)]
        choices = list(bends.allocations(waves, 10))
        self.assertTrue(any(len(a) + len(b) == 3 for a, b, _ in choices))
        for a, b, flat in choices:
            self.assertEqual(flat, 8)
            self.assertAlmostEqual(sum(a) + sum(b), 36)
        self.assertEqual(list(bends.allocations([], 12)), [((), (), 12)])

    def test_pitch_counts_only_parallel_same_layer(self):
        dp = {"p": "X", "n": "Y", "width_mil": 5, "gap_mil": 7}
        b = corridor()
        b.segs = [
            segment((0, 0), (30, 0), "X"),
            segment((50, 12), (10, 12), "Y"),
            segment((0, 12), (0, 32), "Y"),
            segment((0, -13), (30, -13), "Y"),
        ]
        b.segs.append(replace(b.segs[1], layer="Top"))
        self.assertAlmostEqual(joint.projected(b, dp), 20)

    def test_push_cannot_split_cluster_or_move_unowned_copper(self):
        b = corridor()
        step = 18 + b.rules.clearance_of("GND") + 1
        b.vias = [Via("GND", k * step, 0, 18, 8) for k in range(3)]
        self.assertIsNone(stitch_push._push(b, 0, (3, 0), {0, 1}))
        self.assertEqual(set(stitch_push._push(b, 0, (3, 0), {0, 1, 2})), {0, 1, 2})
        b.vias.append(Via("GND", 3 * step, 0, 18, 8))
        self.assertIsNone(stitch_push._push(b, 0, (3, 0), set(range(4))))
        self.assertEqual(b.vias[0].x, 0)


ROOT = Path("runs/guard-20261213")
ZFILE = Path("runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json")
OUTPUT = Path("runs/weave-20261213")


@unittest.skipUnless((ROOT / "refined12.5/report.json").exists() and ZFILE.exists(), "no archived board")
class BoardReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.z = read(ZFILE)
        cls.b = load(ROOT / "refined12.5", 12.5)
        cls.log = read(ROOT / "fixed12.5/report.json")
        cls.review = read(ROOT / "checked-fixed12.5.json")
        cls.caps = {g["pair"]: g["strict_mil"] for g in cls.review["return_guard"]["groups"]}
        cls.initial = tracks(cls.b)
        cls.t, cls.plan = joint.optimize(cls.b, cls.log, cls.caps, cls.z)

    def test_only_owned_stitches_and_non_increasing_delays(self):
        self.assertEqual(self.initial, tracks(self.b))
        self.assertEqual(len(self.plan["moves"]), 2)
        self.assertEqual(len(self.t.vias), len(self.b.vias) + 1)
        self.assertLess(self.plan["distance_mil"], 25)
        self.assertEqual(self.plan["lobes"], [4, 3])
        self.assertIsNone(joint.optimize(self.t, self.log, self.caps, self.z))
        self.assertTrue(
            all(s.net == "GND" for s, v in zip(self.t.vias[:-1], self.b.vias, strict=True) if s != v)
        )
        self.assertEqual(self.t.comps, self.b.comps)

    def test_reversed_storage_and_pair_names(self):
        b = replace(
            self.b, segs=[replace(s, x1=s.x2, y1=s.y2, x2=s.x1, y2=s.y1) for s in reversed(self.b.segs)]
        )
        names = {d["name"]: f"pair{i:03}" for i, d in enumerate(reversed(b.diff_pairs))}
        b = replace(b, diff_pairs=[dict(d, name=names[d["name"]]) for d in reversed(b.diff_pairs)])
        log = deepcopy(self.log)
        for row in log["pairs"]:
            row["name"] = names[row["name"]]
        for row in log["reference_fit"]["exchange_stitches"]:
            row["pair"] = names[row["pair"]]
        t, plan = joint.optimize(b, log, {names[k]: v for k, v in self.caps.items()}, self.z)
        self.assertEqual(t.vias, self.t.vias)
        self.assertEqual(plan["pair"], names[self.plan["pair"]])
        self.assertAlmostEqual(sum(s.length for s in self.t.segs), sum(s.length for s in t.segs))

    def test_locked_target_blocker_ground_or_unknown_stitch(self):
        for n in (
            "GND",
            self.plan["net"],
            next(d["p"] for d in self.b.diff_pairs if d["name"] == self.plan["crossing"]),
        ):
            log = deepcopy(self.log)
            log["options"]["locked"] = [n]
            self.assertIsNone(joint.optimize(self.b, log, self.caps, self.z))
        log = deepcopy(self.log)
        log["return_exchange"] = {}
        t, plan = joint.optimize(self.b, log, self.caps, self.z)
        self.assertFalse(plan["moves"])
        self.assertEqual(t.vias[:-1], self.b.vias)

    def test_two_extra_fixed_obstacles_force_different_entries_on_both_layers(self):
        # Deliberately add two isolated test obstacles to the geometry model only.
        obstacles = [
            Seg("fixed1", "Bottom", 762.5, 1552, 762.5, 1557, 5),
            Seg("fixed2", "Top", 760, 1537, 756, 1537, 5),
        ]
        for board, blocked in ((self.b, False), (self.t, True)):
            index = joint._index(board)
            self.assertEqual([bool(index.blocker(trace(s))) for s in obstacles], [blocked] * 2)
        alt = replace(self.b, segs=[*self.b.segs, *obstacles])
        t, plan = joint.optimize(alt, self.log, self.caps, self.z)
        self.assertGreater(plan["stats"]["flank_blocked"], 0)
        self.assertGreater(plan["stats"]["spacing"], 0)
        self.assertEqual(t.segs[-2:], obstacles)
        index = joint._index(t)
        self.assertFalse(any(index.blocker(trace(s)) for s in obstacles))
        self.assertEqual(plan["site"], self.plan["site"])

    def test_rejects_unreported_changes(self):
        bad = deepcopy(self.plan)
        bad["removed"].pop()
        with self.assertRaisesRegex(ValueError, "undeclared"):
            verify(self.b, self.t, bad, self.log, self.review, self.z)
        bad = deepcopy(self.plan)
        bad["moves"].pop()
        with self.assertRaisesRegex(ValueError, "unreported|Unreported"):
            verify(self.b, self.t, bad, self.log, self.review, self.z)
        t = replace(self.t, segs=self.t.segs.copy())
        t.segs[0] = replace(t.segs[0], w=12)
        with self.assertRaises(ValueError):
            verify(self.b, t, self.plan, self.log, self.review, self.z)

    @unittest.skipUnless((OUTPUT / "push12.5/report.json").exists(), "no archived repair")
    def test_archive_and_frozen_evidence(self):
        final = OUTPUT / "push12.5"
        self.assertEqual(read(final / "tracks.json"), tracks(self.t))
        view = inspect(
            ROOT / "fixed12.5", ROOT / "checked-fixed12.5.json", ROOT / "refined12.5", ZFILE, final
        )
        result = view["jointReturn"]
        self.assertTrue(result["peaks"][1] < result["peaks"][2] < result["peaks"][0])
        self.assertGreater(result["saved"], 0)
        self.assertEqual(len(result["readings"]), 22)
        self.assertTrue(all(r["new_mil"] <= r["old_mil"] + 1e-7 for r in result["readings"]))
        self.assertEqual(list(view["after"]["checks"].values()), [[0, 0]] * 3)

    @unittest.skipUnless((OUTPUT / "push12.25/report.json").exists(), "no alternate archive")
    def test_two_different_return_failures(self):
        log = read(ROOT / "fixed12.25/report.json")
        b = load(ROOT / "refined12.25", 12.25)
        caps = {g["pair"]: g["strict_mil"] for g in log["return_guard"]["groups"]}
        t, p = joint.optimize(b, log, caps, self.z)
        self.assertEqual(tracks(t), read(OUTPUT / "push12.25/tracks.json"))
        self.assertEqual(len(p["moves"]), 2)
        log["return_exchange"] = {}
        self.assertIsNone(joint.optimize(b, log, caps, self.z))
