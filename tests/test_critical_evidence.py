"""Stage-one copper must retain its original routing proof before becoming fixed input."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from free_router import bench, critical
from free_router.route_evidence import SCHEMA, attach_route_evidence

try:
    from test_critical import DSN, SES
except ImportError:
    from tests.test_critical import DSN, SES


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def violation(identity):
    return {"type": "clearance", "layer": 0, "identity": identity}


_DEFAULT = object()
SEL = {"pairs": [{"p": "USB_DP", "n": "USB_DM", "multidrop": False}],
       "nets": ["USB_DP", "USB_DM"]}
CONTEXT = {"nets": [], "pins": {}}


class CriticalEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)

    def emit(self, args, log_path, timeout_s, *, baseline=(), output=None,
             total=_DEFAULT, exit_code=0, killed=False, incomplete=0, sidecar="valid"):
        """A stand-in engine writes actual bytes; the production verifier binds them."""
        dsn = Path(args[args.index("-de") + 1])
        ses = Path(args[args.index("-do") + 1])
        ses.write_text(SES, encoding="utf-8")
        Path(log_path).write_text("test routing log", encoding="utf-8")
        rows = list(baseline if output is None else output)
        report = {"schema": SCHEMA, "inputDsnSha256": sha(dsn), "outputSesSha256": sha(ses),
                  "baseline": list(baseline), "output": rows}
        evidence_file = Path(str(ses) + ".violations.json")
        if sidecar == "valid":
            evidence_file.write_text(json.dumps(report), encoding="utf-8")
        elif sidecar == "invalid":
            evidence_file.write_text("{", encoding="utf-8")
        elif evidence_file.exists():
            evidence_file.unlink()
        router = {"exit": exit_code, "killed": killed, "seconds": 0.01, "timed_out": False,
                  "incomplete": incomplete,
                  "total_violations": len(rows) if total is _DEFAULT else total,
                  "pre_existing_violations": len(baseline), "pre_existing_reported": True,
                  "input_dsn_file": str(dsn), "input_dsn_sha256_at_start": sha(dsn)}
        return attach_route_evidence(router, dsn, ses, expected_input_sha=sha(dsn))

    def attempt(self, **engine_options):
        with mock.patch.object(bench, "run_router",
                               side_effect=lambda *args: self.emit(*args, **engine_options)) as engine, \
                mock.patch.object(critical, "_pair_metrics", return_value=[]):
            result = critical.run_try("fr", DSN, SEL, {"id": "probe", "order": "p", "params": {}},
                                      str(self.folder), {"board": "unused"}, 30, 60, {}, CONTEXT)
        return result, engine.call_count

    def candidate(self, name="verified", cost=10):
        dsn = self.folder / (name + ".dsn")
        ses = self.folder / (name + ".ses")
        dsn.write_text(DSN, encoding="utf-8")
        router = self.emit(["-de", str(dsn), "-do", str(ses)],
                           str(self.folder / (name + ".log")), 60,
                           baseline=[violation("original-hole")])
        copper = critical.read_copper(SES, set(SEL["nets"]))
        return {"id": name, "router": router, "copper": copper, "pairs": [],
                "cost": cost, "diff": 0, "vias": 1, "mm": 10}

    def pipeline(self, candidates, engine_options=None):
        dsn = self.folder / "input.dsn"
        ses = self.folder / "output.ses"
        dsn.write_text(DSN, encoding="utf-8")
        seen = []
        options = iter(engine_options or [{}])

        def engine(*args):
            seen.append(args[0][args[0].index("-de") + 1])
            return self.emit(*args, **next(options))

        attempts = [{"id": c["id"], "order": "both", "params": {}} for c in candidates]
        with mock.patch.object(critical, "critical_nets", return_value=SEL), \
                mock.patch.object(critical, "context_pins", return_value=CONTEXT), \
                mock.patch.object(critical, "tries", return_value=attempts), \
                mock.patch.object(critical, "run_try", side_effect=candidates), \
                mock.patch("free_router.io_easyeda.load_board", return_value=None), \
                mock.patch.object(bench, "run_router", side_effect=engine):
            result = critical.route_critical_first(
                "fr", str(dsn), str(ses), str(self.folder / "router.log"),
                {"board": "unused"}, 30, 60, jobs=1)
        return result, seen, dsn, ses

    def test_valid_same_baseline_survives_both_stages_and_keeps_evidence(self):
        result, count = self.attempt(baseline=[violation("old-a"), violation("old-b")])
        self.assertNotIn("error", result)
        self.assertEqual(count, 2)
        self.assertEqual(result["router"]["exit"], 0)
        self.assertEqual(result["router"]["total_violations"], 2)
        self.assertEqual(result["router"]["clearance_evidence"]["newCount"], 0)
        self.assertTrue(result["router"]["clearance_evidence"]["hashVerified"])

    def test_same_count_replacement_is_rejected_before_first_injection(self):
        with mock.patch.object(critical, "inject_wiring", wraps=critical.inject_wiring) as inject:
            result, count = self.attempt(
                baseline=[violation("old-a"), violation("old-b")],
                output=[violation("old-a"), violation("new-x")])
        self.assertIn("unverified routing", result["error"])
        self.assertEqual(count, 1)
        inject.assert_not_called()

    def test_missing_invalid_or_unknown_evidence_never_supplies_copper(self):
        cases = [
            {"baseline": [violation("old")], "sidecar": None},
            {"sidecar": "invalid"},
            {"total": None},
        ]
        for options in cases:
            with self.subTest(options=options):
                result, count = self.attempt(**options)
                self.assertIn("error", result)
                self.assertEqual(count, 1)

    def test_abnormal_exit_kill_or_open_connection_blocks_the_next_stage(self):
        for options in ({"exit_code": 1}, {"killed": True}, {"incomplete": 1}):
            with self.subTest(options=options):
                result, count = self.attempt(**options)
                self.assertIn("error", result)
                self.assertEqual(count, 1)

    def test_real_legacy_zero_evidence_remains_supported(self):
        result, count = self.attempt(sidecar=None)
        self.assertNotIn("error", result)
        self.assertEqual(count, 2)
        evidence = result["router"]["clearance_evidence"]
        self.assertEqual(evidence["policy"], "legacy-zero-total")
        self.assertEqual((evidence["baselineCount"], evidence["outputCount"]), (0, 0))

    def test_candidate_selection_rejects_a_cheaper_unverified_result(self):
        good = self.candidate()
        bad = copy.deepcopy(good)
        bad.update(id="unverified", cost=-100)
        bad["router"]["violations"] = None
        bad["router"]["clearance_evidence"]["pass"] = False
        result, _, _, _ = self.pipeline([bad, good])
        self.assertEqual(result["critical"]["chosen"], "verified")

    def test_success_binds_the_actual_locked_stage_two_input(self):
        result, calls, original, ses = self.pipeline([self.candidate()])
        actual = self.folder / "critical" / "stage2.dsn"
        self.assertEqual(calls, [str(actual)])
        self.assertEqual(Path(result["router"]["input_dsn_file"]), actual)
        self.assertIn("(type protect)", actual.read_text(encoding="utf-8"))
        self.assertNotEqual(sha(actual), sha(original))
        evidence = json.loads(Path(str(ses) + ".violations.json").read_text(encoding="utf-8"))
        self.assertEqual(evidence["inputDsnSha256"], sha(actual))
        self.assertEqual(evidence["outputSesSha256"], sha(ses))

    def test_fallback_archives_the_matching_sidecar_with_failed_session(self):
        result, calls, original, ses = self.pipeline(
            [self.candidate()], [{"incomplete": 1, "baseline": [violation("old")]}, {}])
        stage_two = self.folder / "critical" / "stage2.dsn"
        archived = self.folder / "critical" / "stage2-failed.ses"
        evidence = json.loads(Path(str(archived) + ".violations.json").read_text(encoding="utf-8"))
        self.assertEqual(evidence["inputDsnSha256"], sha(stage_two))
        self.assertEqual(evidence["outputSesSha256"], sha(archived))
        self.assertEqual(calls, [str(stage_two), str(original)])
        self.assertEqual(Path(result["router"]["input_dsn_file"]), original)
        final_evidence = json.loads(Path(str(ses) + ".violations.json").read_text(encoding="utf-8"))
        self.assertEqual(final_evidence["inputDsnSha256"], sha(original))

    def test_unverified_stage_two_falls_back_without_leaving_a_stale_archive_proof(self):
        archive = self.folder / "critical" / "stage2-failed.ses.violations.json"
        archive.parent.mkdir()
        archive.write_text("stale previous report", encoding="utf-8")
        result, calls, original, _ = self.pipeline(
            [self.candidate()], [{"baseline": [violation("old")], "sidecar": None}, {}])
        self.assertEqual(len(calls), 2)
        self.assertFalse(archive.exists())
        self.assertEqual(Path(result["router"]["input_dsn_file"]), original)


if __name__ == "__main__":
    unittest.main()
