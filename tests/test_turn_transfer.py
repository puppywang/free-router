"""Topology edits must survive rigid transforms, reordering and physical replay."""

import copy
import json
import unittest
from collections import Counter
from dataclasses import replace
from itertools import pairwise
from pathlib import Path

from test_route_pairs import corridor

from free_router import tuning_transfer as tune
from free_router import turn_check as tc
from free_router import turn_transfer as tt
from free_router.bundle_job import tracks
from free_router.model import Seg, Via


def strips(board, net, layer, pts):
    board.segs.extend(Seg(net, layer, *b, *a, 5.45) for a, b in pairwise(pts))


class TestReconstruction(unittest.TestCase):
    def test_transfer_across_two_fixed_holes(self):
        host = [
            (0, 0),
            (20, 0),
            (24, 4),
            (55, 4),
            (63, 12),
            (63, 50),
            (72, 59),
            (94, 59),
            (98, 63),
            (98, 85),
            (115, 102),
        ]
        donor = [
            (200, 200),
            (230, 230),
            (236, 230),
            (244, 238),
            (244, 244),
            (260, 260),
            (266, 260),
            (274, 268),
            (274, 274),
            (315, 315),
        ]
        for leg, sign in (("p", -1), ("n", 1)):
            board = corridor(400)
            d = {"name": "BUS", "p": "RX+", "n": "RX-", "width_mil": 5.45, "gap_mil": 6.05}
            net = d[leg]
            path = {i: {"transitions": []} for i in ("p", "n")}
            for points in (host, donor):
                pts = [(sign * y - 150, x - 160) for x, y in points]
                strips(board, net, "Bottom", pts)
                board.vias.append(Via(net, *pts[-1], 18, 8))
                path[leg]["transitions"].append({"kind": "via", "xy": pts[-1]})
            board.segs.reverse()
            counts = Counter()
            rebuilt, info = next(tune.proposals(board, d, {"path": path}, counts))
            self.assertEqual(info["leg"], leg)
            self.assertEqual(counts["banks"], 1)
            self.assertAlmostEqual(info["saved_mil"], tune._length(donor) - 115 * tune.ROOT)
            self.assertEqual(board.vias, rebuilt.vias)
            self.assertLess(len(rebuilt.segs), len(board.segs))
            self.assertAlmostEqual(sum(s.length for s in board.segs), sum(s.length for s in rebuilt.segs))
            path[leg]["transitions"].pop()
            self.assertFalse(list(tune.proposals(board, d, {"path": path}, counts)))

    def test_split_neck_preserves_endpoints_and_lateral_extent(self):
        from free_router.paired_bends import Run

        points = ((0, 0), (17, 17), (39, 17), (45, 23), (45, 45), (68, 68))
        neck = Run(tuple(range(5)), points, Seg("RX", "Top", 0, 0, 17, 17, 5.45))
        samples = list(tune._redistribute(neck, 10.2, 11.5, 5.45))
        # The available span can hold either two or three smaller lobes.
        self.assertEqual({meta["lobes"] for _, meta in samples}, {2, 3})
        for path, meta in samples:
            self.assertEqual((path[0], path[-1]), (points[0], points[-1]))
            self.assertEqual(len(path), 4 * meta["lobes"] + 2)
            self.assertGreaterEqual(min(tune._length([a, b]) for a, b in pairwise(path)), 5.45)
            self.assertAlmostEqual(tune._length(path) - tune._length(points), 10.2)
            self.assertLessEqual(max(x - y for x, y in path), 22)
        self.assertFalse(list(tune._redistribute(neck, 35, 11.5, 5.45)))

    def test_orthogonal_pair_frames(self):
        d = {"p": "A", "n": "B", "width_mil": 5.45}
        for direction in (-1, 1):
            board = corridor(240)
            path = {}
            for k, leg in enumerate(("p", "n")):
                point = (k * 25, 10)
                lead = [point]
                for x, y in reversed([tt.D, tt.E if k else tt.N, tt.D, tt.E, tt.D, tt.N]):
                    u, v = lead[-1]
                    lead.append((u - 10 * y, v + direction * 10 * x))
                strips(board, d[leg], "Top", lead[::-1])
                out = [point]
                for x, y in (tt.E, tt.D, tt.N):
                    u, v = out[-1]
                    out.append((u + 10 * y, v - direction * 10 * x))
                strips(board, d[leg], "Bottom", out)
                board.vias.append(Via(d[leg], *point, 18, 8))
                event = {"kind": "via", "xy": point, "layers": ["Top", "Bottom"]}
                path[leg] = {"transitions": [event]}
            board.segs.reverse()
            choices = [tt._entries(a, b, 2) for _, (a, b, _, _) in tt.frames(board, d, path)]
            edits = next(x for x in choices if x)
            self.assertEqual([len(points) for _, points in edits], [5, 7])
            path["n"]["transitions"][0]["layers"] = ["Top", "Inner1"]
            self.assertFalse(list(tt.frames(board, d, path)))

    def test_reach_covers_interiors_and_both_directions(self):
        a, b = corridor(), corridor()
        strips(a, "A", "Top", [(0, 0), (40, 0)])
        strips(b, "A", "Top", [(0, 0), (20, 0), (40, 0)])
        tc.envelope(a, b, {"A"}, 0.01)
        b.segs.clear()
        strips(b, "A", "Top", [(0, 0), (20, 20), (40, 0)])
        for l, r in ((a, b), (b, a)):
            with self.assertRaisesRegex(ValueError, "envelope"):
                tc.envelope(l, r, {"A"}, 16)
            tc.envelope(l, r, {"A"}, 21)

    def test_reindex_after_an_unrelated_edit(self):
        b = corridor()
        strips(b, "B", "Top", [(0, 0), (20, 0), (40, 0)])
        strips(b, "A", "Top", [(0, 5), (20, 5), (40, 5)])
        t = replace(b, segs=[b.segs[2], replace(b.segs[3], y1=6)])
        self.assertEqual(tc.edits(b, t, {"A"}), {"removed": [3], "segments": [1]})


ROOT = Path(__file__).resolve().parents[1] / "runs"
SOURCE = ROOT / "phase-20261213/fresh/balanced"
DEST = ROOT / "turn-20261213/combined"
HEIGHTS = ROOT / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
CHANNELS = ROOT / "vl822-tool-limit-20261212/channels.json"


@unittest.skipUnless(
    all(x.is_file() for x in (SOURCE / "tracks.json", DEST / "report.json", HEIGHTS, CHANNELS)),
    "archived copper unavailable",
)
class TestArchivedTransfer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from bench.audit_pair_trial import read
        from bench.refine_return_windows import load

        cls.b = load(SOURCE, 12.5)
        cls.t = load(DEST, 12.5)
        cls.z, cls.series = read(HEIGHTS), read(CHANNELS)
        cls.report = read(DEST / "report.json")
        cls.plan = cls.report["plan"]

    def test_reproduce_both_geometry_edits(self):
        t, plan = tt.optimize(self.b, self.z, self.series)
        self.assertEqual(tracks(t), tracks(self.t))
        self.assertEqual(json.loads(json.dumps(plan)), self.plan)
        self.assertEqual(len(plan["groups"]), 2)
        self.assertEqual(len(self.b.segs) - len(t.segs), 26)
        result = tc.review(self.b, self.t, self.plan, self.z, self.series)
        self.assertEqual(json.loads(json.dumps(result)), self.report["audit"])

    def test_retry_without_moving_the_launch(self):
        from bench.refine_return_windows import load

        source = SOURCE.parents[1] / "matrix-auto12"
        dest = DEST.parent / "matrix-auto12"
        if not (source / "tracks.json").exists() or not (dest / "tracks.json").exists():
            self.skipTest("matrix unavailable")
        b = load(source, 12)
        t, plan = tt.optimize(b, self.z, self.series, budget=18)
        self.assertIs(t, b)
        self.assertEqual(plan["stats"]["candidates"], 18)
        self.assertEqual(plan["rejected"]["Longer uncoupled breakout"], 18)
        t, plan = tt.optimize(b, self.z, self.series)
        self.assertEqual(tracks(t), tracks(load(dest, 12)))
        (group,) = plan["groups"]
        self.assertEqual(group["proposal"]["kind"], "fixed_launch")
        pair = next(d for d in b.diff_pairs if d["name"] == group["pair"])
        self.assertEqual(tune.launches(b, pair), tune.launches(t, pair))

    def test_guard_evidence(self):
        for msg, key, value in (
            ("envelope", "reach_mil", 0.001),
            ("locked", "locked", [d["p"] for d in self.b.diff_pairs]),
        ):
            with self.assertRaisesRegex(ValueError, msg):
                tc.review(self.b, self.t, dict(self.plan, **{key: value}), self.z, self.series)
        with self.assertRaisesRegex(ValueError, "Foreign"):
            tc.review(self.b, replace(self.t, segs=self.t.segs[::-1]), self.plan, self.z, self.series)
        p = copy.deepcopy(self.plan)
        p["groups"][0]["removed"].pop()
        with self.assertRaisesRegex(ValueError, "Stale"):
            tc.review(self.b, self.t, p, self.z, self.series)

    def test_hard_search_limits(self):
        for kwargs in ({"budget": 0}, {"locked": [d["p"] for d in self.b.diff_pairs]}):
            t, plan = tt.optimize(self.b, self.z, self.series, **kwargs)
            self.assertFalse(plan["groups"])
            self.assertIs(t, self.b)
        for kwargs in ({"budget": -1}, {"budget": 0.5}, {"reach": float("nan")}, {"reach": 65}):
            with self.assertRaisesRegex(ValueError, "budget"):
                tt.optimize(self.b, self.z, **kwargs)
