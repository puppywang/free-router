"""Regression tests for bounded per-leg search and selection across stages."""

import json
import unittest
from collections import Counter
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from test_via_sweep import Z, angled

from bench import pareto_pipeline as pipeline
from bench.audit_pair_trial import read
from bench.refine_return_windows import load
from bench.transition_view import _guard_markers, geometry
from free_router import pareto_fit as pf
from free_router.bundle_job import tracks
from free_router.model import Seg
from free_router.si import run_si


class Selection(unittest.TestCase):
    def test_pareto_dominance_is_componentwise(self):
        a = {"return_mil": 0.12, "peak_mm": 0.005}
        b = {"return_mil": 2.2, "peak_mm": 0.002}
        self.assertFalse(pf._dominates(a, b))
        self.assertFalse(pf._dominates(b, a))
        self.assertTrue(pf._dominates(b, dict(b, peak_mm=0)))
        self.assertFalse(pf._dominates(a, a))
        self.assertFalse(pf._useful({"return_mil": 0.04, "peak_mm": 0.004}))

    def test_anchors_fix_a_bend_inside_a_pad(self):
        c = angled()
        d = c.diff_pairs[0]
        copper = {
            0: Seg("LANE+", "Top", -172, 10, -171, 10, 5),
            1: Seg("LANE+", "Top", -171, 10, -150, 10, 5),
            2: Seg("LANE-", "Top", -172, -10, -150, -10, 5),
        }
        free = {("LANE+", (-171, 10)): np.eye(2)}
        eq, limits = [], []
        pf._anchors(c, d, (np.zeros(2), eq, limits, free, copper, {}))
        np.testing.assert_array_equal(eq, np.eye(2))
        self.assertTrue(limits)

    def test_four_layer_coupling_skew_and_returns_all_improve(self):
        for flip in (False, True):
            c = angled(flip)
            snapshot = deepcopy(tracks(c))
            t, plan = pf.optimize(c, Z)
            self.assertEqual(snapshot, tracks(c))
            self.assertLessEqual(plan["stats"]["pivots"], plan["budget"])
            self.assertGreater(len(plan["groups"][0]["front"]), 1)
            r = pf.review(c, t, plan, Z, [])
            self.assertGreater(r["gain_mm"], 0)
            self.assertGreater(r["parallel_gain_mm"], 0.34)
            self.assertGreater(r["return_gain_mil"]["HOST"], 0.05)
            self.assertEqual(r["plane_guard"], {"before": [], "after": []})

    def test_no_budget_or_locked_leg(self):
        c = angled()
        for opts in ({"budget": 0}, {"locked": ["LANE-"]}, {"budget": 31}):
            result, plan = pf.optimize(c, Z, **opts)
            self.assertIs(c, result)
            self.assertFalse(plan["groups"])
            self.assertFalse(plan["stats"].get("solves"))
        for opts in (
            {"reach": float("nan")},
            {"budget": -1},
            {"budget": True},
            {"reach": 25},
        ):
            with self.assertRaisesRegex(ValueError, "bounds"):
                pf.optimize(c, Z, **opts)

    def test_move_front_or_replay_evidence_cannot_be_faked(self):
        c = angled()
        t, plan = pf.optimize(c, Z)
        with self.assertRaisesRegex(ValueError, "guards"):
            pf.review(c, t, dict(plan, protect_launches=False), Z, [])
        with self.assertRaisesRegex(ValueError, "bounds"):
            pf.review(c, t, dict(plan, budget=0), Z, [])
        bad = deepcopy(plan)
        bad["groups"][0]["front"][0]["parallel_mm"] += 1
        with self.assertRaisesRegex(ValueError, "Stale"):
            pf.review(c, t, bad, Z, [])
        bad = deepcopy(plan)
        front = bad["groups"][0]["front"]
        front.append({k: v / 2 for k, v in front[0].items()})
        with self.assertRaisesRegex(ValueError, "Dominated"):
            pf.review(c, t, bad, Z, [])
        bad = deepcopy(plan)
        bad["groups"][0]["radius_mil"] = 1e-6
        with self.assertRaisesRegex(ValueError, "radius"):
            pf.review(c, t, bad, Z, [])

    def test_search_and_cell_evidence(self):
        c = angled()
        t, plan = pf.optimize(c, Z)
        for key, value, error in (
            ("weights", [0, 0, 0], "direction"),
            ("pinned", [-1], "pinned"),
            ("radius_mil", 17.9, "radius"),
        ):
            bad = deepcopy(plan)
            bad["groups"][0][key] = value
            with self.assertRaisesRegex(ValueError, error):
                pf.review(c, t, bad, Z, [])
        bad = deepcopy(plan)
        front = bad["groups"][0]["front"]
        front.append(front[-1])
        with self.assertRaisesRegex(ValueError, "Dominated"):
            pf.review(c, t, bad, Z, [])
        with self.assertRaisesRegex(ValueError, "guards"):
            pf.review(c, t, dict(plan, plane_aware=1), Z, [])
        with self.assertRaisesRegex(ValueError, "Insufficient"):
            pf.review(c, t, dict(plan, stats=dict(plan["stats"], feasible=1)), Z, [])

    def test_two_runs_must_start_with_identical_verified_files(self):
        args = Path("source"), Path("after"), None, None, None
        with self.assertRaisesRegex(ValueError, "endpoint"):
            geometry(*args, alternate_source=Path("other"))
        with (
            patch("bench.transition_view.read", return_value={"schema": "stage/v1"}),
            patch(
                "bench.verify_transition_pipeline.checkpoint",
                side_effect=[{"files": {"rules": "1"}}, {"files": {"rules": "2"}}],
            ),
            self.assertRaisesRegex(ValueError, "Different common inputs"),
        ):
            geometry(*args, alternate_source=Path("other"), alternate=Path("branch"))

    def test_shortest_segment_is_a_per_leg_floor(self):
        c = angled()
        lines = c.segs.copy()
        lines[0] = replace(lines[0], x2=-171)
        with self.assertRaisesRegex(ValueError, "Shorter minimum"):
            pf._floors(c, replace(c, segs=lines), c.diff_pairs[0])

    def test_empty_round_allows_guard_and_failed_round_keeps_parent(self):
        args = SimpleNamespace(
            out=Path("result"),
            selection=Path("seed/selection.json"),
            layer_z=Path("layers"),
            channels=Path("channels"),
            check_clearance=[Path("engine"), Path("prep")],
            verify=False,
        )
        seed = {"sha256": "origin", "guard_limits_mil": {}}
        inputs = {
            str(p.resolve()): "origin"
            for p in (args.layer_z, args.channels, *args.check_clearance)
        }

        def config(path):
            return seed if path == args.selection else {"inputs": inputs}

        with (
            patch.object(pipeline, "_check_parent", return_value=Path("seed/parent")),
            patch.object(pipeline, "read", side_effect=config),
            patch.object(pipeline, "digest", return_value="origin"),
            patch.object(Path, "mkdir"),
            patch.object(pipeline, "_record"),
            patch.object(
                pipeline,
                "_advance",
                side_effect=[
                    {"accepted": False, "reason": "No verified gain"},
                    ValueError("Frozen clearance findings"),
                ],
            ) as step,
        ):
            result = pipeline.run(args)
            self.assertEqual(
                [c.args[5] for c in step.call_args_list], ["main", "guard"]
            )
            self.assertEqual(result["sha256"], "origin")
            self.assertEqual(result["selected"], str(Path("seed/parent").resolve()))
            self.assertEqual(
                result["stages"]["guard"]["reason"], "Frozen clearance findings"
            )

    def test_missing_successful_stage_is_rejected_on_verification(self):
        args = SimpleNamespace(
            out=Path("result"),
            layer_z=Path("layers"),
            channels=Path("channels"),
            check_clearance=[Path("engine"), Path("prep")],
            verify=True,
        )
        with (
            patch.object(Path, "is_dir", return_value=False),
            patch.object(
                pipeline, "read", return_value={"reference_gap": 10, "locked": []}
            ),
            patch.object(pipeline, "load", return_value=angled()),
            patch.object(pf, "optimize", return_value=(None, {"groups": [{}]})),
            self.assertRaisesRegex(ValueError, "Missing verified stage"),
        ):
            pipeline._advance(args, Path("parent"), None, None, [], "main", {})

    def test_stale_selection_or_guard_limits(self):
        seed = {
            "selected": "refitted",
            "baseline": "routed",
            "sha256": "refitted",
            "unresolved": [],
            "guard_limits_mil": {"A": 30},
        }
        guard = {"return_guard": {"groups": [{"pair": "A", "strict_mil": 30}]}}

        def verified(folder):
            return {"files": {"tracks.json": folder.name}}

        with (
            patch.object(pipeline, "checkpoint", side_effect=verified),
            patch.object(pipeline, "read", return_value=guard),
        ):
            root = Path("cold")
            self.assertEqual(pipeline._check_parent(root, seed), root / "refitted")
            for corrupt in (
                {"selected": ".."},
                {"unresolved": ["A"]},
                {"baseline": "other"},
                {"sha256": "other"},
                {"guard_limits_mil": {"A": 32}},
            ):
                with self.assertRaises(ValueError):
                    pipeline._check_parent(root, dict(seed, **corrupt))


RUNS = Path(__file__).resolve().parents[1] / "runs"
SOURCE = RUNS / "exchange-20261213/fresh/refitted"
OUT = RUNS / "pareto-20261214"
HEIGHTS = RUNS / "usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json"
CHANNELS = RUNS / "vl822-tool-limit-20261212/channels.json"


@unittest.skipUnless(
    all(
        f.is_file()
        for f in (
            SOURCE / "tracks.json",
            OUT / "auto/selection.json",
            HEIGHTS,
            CHANNELS,
        )
    ),
    "six-layer archive unavailable",
)
class Replay(unittest.TestCase):
    def test_selected_branch_remeasures_on_export(self):
        chosen = read(OUT / "auto/selection.json")
        a = load(SOURCE, 12.5)
        z, tx = read(HEIGHTS), read(CHANNELS)
        for stage in ("main", "guard"):
            root = OUT / "auto" / stage
            r = read(root / "report.json")
            self.assertEqual(r["outputs"], read(OUT / stage / "report.json")["outputs"])
            b = load(root, 12.5)
            actual = pf.review(a, b, r["plan"], z, tx)
            self.assertEqual(json.loads(json.dumps(actual)), r["audit"])
            self.assertEqual(
                chosen["stages"][stage]["sha256"], r["outputs"]["tracks.json"]
            )
            self.assertEqual(r["physical"]["clean"], ["bodies", "raw", "registered"])
            a = b
        final = chosen["stages"]["guard"]["comparison"]
        self.assertEqual(final["status"], "better")
        changes = Counter(
            row["change"] for p in final["pairs"].values() for row in p["metrics"]
        )
        self.assertEqual(changes, {"better": 49, "same": 89})
        self.assertEqual(
            actual["plane_guard"], {"before": [131, 132, 191], "after": [191]}
        )
        cells = _guard_markers(a, run_si(a)["config"], [191])
        self.assertEqual([m["via"] for m in cells], [191])
        self.assertEqual(set(cells[0]["layers"]), {"Inner1", "Inner4"})
