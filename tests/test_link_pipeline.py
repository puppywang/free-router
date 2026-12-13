"""Check early completion, graceful fallback, parent binding and artifact pinning in memory."""

from __future__ import annotations

import unittest
from argparse import Namespace
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from bench import audit_pipeline as check
from free_router import link_pipeline as lp


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.args = Namespace(
            auto_refine=True,
            out="link-test-result",
            router="engine",
            dsn_prep="prep",
            lock_ref=["R10"],
            skew=0.127,
            max_move_mm=18,
            timeout=90,
            passes=14,
        )
        self.root = Path(self.args.out).resolve()
        self.data = {}
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for module in (lp, check):
            self.stack.enter_context(patch.object(module, "read", side_effect=self.data.__getitem__))
            self.stack.enter_context(patch.object(module, "digest", side_effect=lambda path: str(path)))
        self.stack.enter_context(patch.object(Path, "mkdir"))
        self.stack.enter_context(patch.object(Path, "is_file", return_value=True))
        self.stack.enter_context(patch.object(lp, "save", side_effect=self.data.__setitem__))
        self.stack.enter_context(patch.object(lp.bus_job, "outputs", return_value={}))
        self.stack.enter_context(patch("builtins.print"))

    def execute(self, scores):
        pending = iter(scores)
        functions = []

        def runner(schema):
            def stage(opts):
                self.assertEqual(opts.lock_ref, ["R10"])
                self.assertEqual(opts.max_move_mm, 18)
                folder = Path(opts.out)
                score = next(pending)
                self.data[folder / "report.json"] = dict(
                    schema=schema,
                    accepted=score is not None,
                    inputs={},
                    outputs={},
                    options=vars(opts),
                    candidate="result",
                    reason="placement exhausted",
                )
                if score is None:
                    return 1
                self.data[folder / "result" / "audit.json"] = dict(
                    issues=[{}] * score, networks=58, physical=dict(unconnected=0, violations=0)
                )
                return 0

            return stage

        for (schema, _, _), mod in zip(
            lp._stages(self.args, self.root), (lp.link_job, lp.bus_job, lp.tree_job)
        ):
            functions.append(self.stack.enter_context(patch.object(mod, "run", side_effect=runner(schema))))
        code = lp.run(self.args)
        self.assertEqual(sum(fn.call_count for fn in functions), len(scores))
        return code, self.data[self.root / "report.json"]

    def test_clean_link_stops_early(self):
        code, report = self.execute([0])
        self.assertEqual(code, 0)
        self.assertEqual(report, check.select(self.root)[0])
        self.assertTrue(report["si_clear"])

    def test_fallback_keeps_last_board_with_explicit_partial_status(self):
        code, report = self.execute([9, 4, None])
        self.assertEqual(code, 2)
        self.assertEqual(check.select(self.root)[1], self.root / "buses")
        self.assertFalse(report["si_clear"])
        self.assertEqual(report["issues"], 4)

    def test_refuse_modified_chain(self):
        code, report = self.execute([10, 5, 0])
        self.assertEqual(code, 0)
        self.assertEqual(check.select(self.root)[1], self.root / "trees")
        report["stages"][-1]["sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "manifest"):
            check.select(self.root)

    def test_regression_is_not_a_fallback(self):
        code, report = self.execute([5, 6])
        self.assertEqual(code, 1)
        self.assertFalse(report["accepted"])

    def test_failed_first_route_has_no_fallback(self):
        code, report = self.execute([None])
        self.assertEqual(code, 1)
        self.assertNotIn("candidate", report)
        with self.assertRaises(ValueError):
            check.select(self.root)


if __name__ == "__main__":
    unittest.main()
