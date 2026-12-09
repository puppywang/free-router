"""Real regression: unchanged violation counts do not prove unchanged violations."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import sys

from free_router import bench
from free_router.route_evidence import SCHEMA, attach_route_evidence, inspect_route_evidence

def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()

def row(identity, layer=0, kind="clearance"):
    return {"type":kind,"layer":layer,"identity":identity}

class RouteEvidence(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dsn=Path(self.tmp.name)/"input.dsn"
        self.ses=Path(self.tmp.name)/"output.ses"
        self.side=Path(str(self.ses)+".violations.json")
        self.dsn.write_bytes(b"(pcb immutable-input)")
        self.ses.write_bytes(b"(session immutable-output)")

    def report(self, baseline, output, **extra):
        doc={"schema":SCHEMA,"inputDsnSha256":sha(self.dsn),"outputSesSha256":sha(self.ses),
             "baseline":baseline,"output":output,**extra}
        self.side.write_text(json.dumps(doc),encoding="utf-8")
        return doc

    def inspect(self, pre, total, reported=True):
        return inspect_route_evidence(self.dsn,self.ses,
            {"pre_existing_violations":pre,"total_violations":total,"pre_existing_reported":reported})

    def test_same_four_existing_violations_pass_with_exact_artifact_hashes(self):
        old=[row("fixed-hole-"+str(i),i%2) for i in range(4)]
        self.report(old,list(reversed(old)))
        r=self.inspect(4,4)
        self.assertTrue(r["pass"])
        self.assertTrue(r["hashVerified"])
        self.assertEqual((r["baselineCount"],r["outputCount"],r["newCount"]),(4,4,0))

    def test_replaced_violation_fails_even_when_count_is_unchanged_or_lower(self):
        for output in ([row("old-A"),row("new-X")],[row("new-X")]):
            self.report([row("old-A"),row("old-B")],output)
            r=self.inspect(2,len(output))
            self.assertFalse(r["pass"])
            self.assertEqual(r["newCount"],1)
            self.assertGreater(r["resolvedCount"],0)

    def test_type_and_layer_are_part_of_the_identity(self):
        for changed in (row("same",1),row("same",0,"hole-to-hole")):
            self.report([row("same")],[changed])
            self.assertEqual(self.inspect(1,1)["newCount"],1)

    def test_removed_old_violations_and_missing_pre_log_are_supported(self):
        self.report([row("old-A"),row("old-B")],[row("old-A")])
        self.assertTrue(self.inspect(2,1)["pass"])
        self.assertTrue(self.inspect(0,1,reported=False)["pass"])
        self.assertFalse(self.inspect(0,1,reported=True)["pass"])
        self.assertFalse(self.inspect(2,0)["pass"])

    def test_current_dsn_and_ses_bytes_are_both_rechecked(self):
        for target in (self.dsn,self.ses):
            self.report([],[])
            original=target.read_bytes()
            target.write_bytes(original+b"changed")
            r=self.inspect(0,0)
            self.assertFalse(r["pass"])
            self.assertFalse(r["hashVerified"])
            target.write_bytes(original)

    def test_consistent_replacement_files_do_not_replace_captured_job_identity(self):
        input_at_start, output_at_finish = sha(self.dsn), sha(self.ses)
        self.dsn.write_bytes(b'(pcb another-job)')
        self.ses.write_bytes(b'(session another-job)')
        self.report([],[])
        checked=attach_route_evidence(
            {'incomplete':0,'total_violations':0,'pre_existing_violations':0},self.dsn,self.ses,
            expected_input_sha=input_at_start,expected_output_sha=output_at_finish)
        self.assertFalse(checked['clearance_evidence']['pass'])
        self.assertFalse(bench.score(checked,{'unrouted':0})['gate'])

    def test_missing_report_only_allows_legacy_absolute_zero(self):
        self.assertTrue(self.inspect(0,0)["pass"])
        self.assertEqual(self.inspect(0,0)["policy"],"legacy-zero-total")
        for pre,total in ((4,4),(1,0),(0,1),(0,None)):
            self.assertFalse(self.inspect(pre,total)["pass"])

    def test_invalid_present_report_never_falls_back_to_zero_count(self):
        invalid=[
            "{",
            json.dumps({"schema":"different"}),
        ]
        for text in invalid:
            self.side.write_text(text,encoding="utf-8")
            self.assertFalse(self.inspect(0,0)["pass"])
        for rows in ([row("repeat"),row("repeat")],[row("",0)],[row("bad",-1)],
                     [row("bad",True)],[row("bad",0,"unknown")],None):
            self.report([],rows)
            self.assertFalse(self.inspect(0,0)["pass"])

    def test_log_count_subtraction_does_not_certify_existing_violations(self):
        parsed=bench.parse_router_log(
            "Board has 4 pre-existing clearance violations\n"
            "incomplete connections: 0, clearance violations: 4")
        self.assertEqual(parsed["violation_count_delta"],0)
        self.assertIsNone(parsed["violations"])
        self.assertEqual(parsed["total_violations"],4)
        self.assertFalse(bench.score(parsed,{"unrouted":0})["gate"])
        old=[row(str(i)) for i in range(4)]
        self.report(old,old)
        checked=attach_route_evidence(parsed,self.dsn,self.ses)
        self.assertTrue(bench.score(checked,{"unrouted":0})["gate"])
        self.report(old,old[:-1]+[row("new")])
        checked=attach_route_evidence(parsed,self.dsn,self.ses)
        self.assertFalse(bench.score(checked,{"unrouted":0})["gate"])
        self.assertEqual(checked["violations"],1)

    def test_mixed_log_formats_always_use_the_last_completion(self):
        for text, expected in (
            ("incomplete connections: 0, clearance violations: 0\n"
             "(2 unrouted and 1 violations)", (2, 1)),
            ("(3 unrouted and 2 violations)\n"
             "incomplete connections: 0, clearance violations: 0", (0, 0)),
        ):
            r = bench.parse_router_log(text)
            self.assertEqual((r["incomplete"], r["total_violations"]), expected)
        self.assertFalse(bench.score(bench.parse_router_log(
            "incomplete connections: 0, clearance violations: 0\n"
            "(2 unrouted and 1 violations)"), {"unrouted": 0})["gate"])

    def test_previously_bound_sidecar_cannot_disappear_or_be_replaced(self):
        self.report([], [])
        checked = attach_route_evidence(
            {"incomplete": 0, "total_violations": 0, "pre_existing_violations": 0},
            self.dsn, self.ses)
        self.assertTrue(checked["clearance_evidence"]["pass"])
        self.assertEqual(checked["clearance_evidence"]["evidenceSha256"], sha(self.side))
        original = self.side.read_bytes()
        self.side.unlink()
        missing = attach_route_evidence(checked, self.dsn, self.ses)
        self.assertFalse(missing["clearance_evidence"]["pass"])
        self.assertFalse(bench.score(missing, {"unrouted": 0})["gate"])
        self.side.write_bytes(original + b"\n")
        replaced = attach_route_evidence(checked, self.dsn, self.ses)
        self.assertFalse(replaced["clearance_evidence"]["pass"])
        self.side.write_bytes(original)
        self.assertTrue(attach_route_evidence(checked, self.dsn, self.ses)["clearance_evidence"]["pass"])

    def test_failed_recheck_cannot_replace_original_artifact_anchors(self):
        self.report([], [])
        original = attach_route_evidence(
            {"incomplete": 0, "total_violations": 0, "pre_existing_violations": 0},
            self.dsn, self.ses)
        anchors = dict(original["clearance_evidence"]["artifactBinding"])
        self.dsn.write_bytes(b"(pcb replacement)")
        self.ses.write_bytes(b"(session replacement)")
        self.report([], [])
        changed = attach_route_evidence(original, self.dsn, self.ses)
        changed_again = attach_route_evidence(changed, self.dsn, self.ses)
        for result in (changed, changed_again):
            self.assertFalse(result["clearance_evidence"]["pass"])
            self.assertEqual(result["clearance_evidence"]["artifactBinding"], anchors)
        supplied_new = attach_route_evidence(original, self.dsn, self.ses,
            expected_input_sha=sha(self.dsn), expected_output_sha=sha(self.ses),
            expected_evidence_sha=sha(self.side))
        self.assertFalse(supplied_new["clearance_evidence"]["pass"])
        self.assertEqual(supplied_new["clearance_evidence"]["artifactBinding"], anchors)

    def test_new_process_cannot_reuse_a_stale_successful_session(self):
        self.report([], [])
        result = bench.run_router(
            [sys.executable, "-c", "print(\'incomplete connections: 0, clearance violations: 0\')",
             "-de", str(self.dsn), "-do", str(self.ses)],
            str(Path(self.tmp.name) / "router.log"), 5)
        self.assertEqual(result["exit"], 0)
        self.assertFalse(self.ses.exists())
        self.assertFalse(self.side.exists())
        self.assertFalse(result["clearance_evidence"]["pass"])
        self.assertFalse(bench.score(result, {"unrouted": 0})["job_gate"])

    def test_input_cannot_be_deleted_as_an_output_alias(self):
        original = self.dsn.read_bytes()
        with self.assertRaisesRegex(ValueError, "must not alias"):
            bench.run_router([sys.executable, "-de", str(self.dsn), "-do", str(self.dsn)],
                             str(Path(self.tmp.name) / "router.log"), 5)
        self.assertEqual(self.dsn.read_bytes(), original)

    def test_log_only_geometry_does_not_claim_process_completion(self):
        log_only = {"incomplete": 0, "violations": 0}
        out = bench.score(log_only, {"unrouted": 0})
        self.assertTrue(out["gate"])
        self.assertFalse(out["completion_verified"])
        self.assertFalse(out["job_gate"])
        finished = bench.score({**log_only, "exit": 0, "killed": False}, {"unrouted": 0})
        self.assertTrue(finished["completion_verified"])
        self.assertTrue(finished["job_gate"])

    def test_unknown_or_failed_router_result_cannot_pass_gate(self):
        m={"unrouted":0}
        for router in ({"incomplete":0,"violations":None},
                       {"incomplete":None,"violations":0},
                       {"incomplete":0,"violations":0,"exit":1},
                       {"incomplete":0,"violations":0,"killed":True},
                       {"incomplete":0,"violations":0,"clearance_evidence":{"pass":False}}):
            self.assertFalse(bench.score(router,m)["gate"])

if __name__=="__main__":
    unittest.main()
