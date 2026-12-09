"""Verify complete router clearance sets bound to exact DSN and SES bytes.

Count subtraction cannot distinguish an old violation removed from a new one added.
The shared v1 contract is also consumed by the EasyEDA MCP import gate.
"""
from __future__ import annotations
import hashlib
import json
import math
from pathlib import Path
import re

SCHEMA = "freerouting-clearance-diff/v1"
_SHA = re.compile(r"^[a-f0-9]{64}$")
_MAX_SAFE_INTEGER = (1 << 53) - 1

def _count(value):
    return (type(value) in (int, float) and math.isfinite(value)
            and 0 <= value <= _MAX_SAFE_INTEGER and value == int(value))

def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()

def validate_clearance_evidence(report, *, input_sha, output_sha, total_violations,
                                pre_existing=0, pre_reported=False):
    summary = {"schema": report.get("schema") if isinstance(report, dict) else None,
               "hashVerified": False, "baselineCount": None, "outputCount": None,
               "newCount": None, "resolvedCount": None, "pass": False}
    def reject(error):
        return {**summary, "error": error}
    if not isinstance(report, dict) or report.get("schema") != SCHEMA:
        return reject("Unsupported or missing clearance evidence schema.")
    hashes = (input_sha, output_sha, report.get("inputDsnSha256"), report.get("outputSesSha256"))
    if not all(isinstance(x, str) and _SHA.fullmatch(x) for x in hashes) or hashes[:2] != hashes[2:]:
        return reject("Clearance evidence does not match the current DSN and SES hashes.")
    summary["hashVerified"] = True
    def keys(rows, name):
        if not isinstance(rows, list) or len(rows) > 100000:
            raise ValueError("Invalid " + name + " clearance evidence array.")
        unique = set()
        for row in rows:
            if not isinstance(row, dict) or row.get("type") not in ("clearance", "hole-to-hole") or not _count(row.get("layer")):
                raise ValueError("Invalid " + name + " clearance identity.")
            identity = row.get("identity")
            if not isinstance(identity, str) or not 0 < len(identity) <= 1000000:
                raise ValueError("Invalid " + name + " clearance identity.")
            key = (row["type"], row["layer"], identity)
            if key in unique:
                raise ValueError("Duplicate " + name + " clearance identity.")
            unique.add(key)
        return unique
    try:
        baseline = keys(report.get("baseline"), "baseline")
        output = keys(report.get("output"), "output")
    except ValueError as exc:
        return reject(str(exc))
    summary.update(baselineCount=len(baseline), outputCount=len(output),
                   newCount=len(output-baseline), resolvedCount=len(baseline-output))
    if not _count(total_violations) or total_violations != len(output):
        return reject("Router final violation count differs from the complete output evidence.")
    if pre_reported and (not _count(pre_existing) or pre_existing != len(baseline)):
        return reject("Router input violation count differs from the complete baseline evidence.")
    if summary["newCount"]:
        return reject(f'The route introduced {summary["newCount"]} physical clearance violation(s).')
    return {**summary, "pass": True}

def inspect_route_evidence(dsn, ses, router):
    evidence = Path(str(ses) + ".violations.json")
    summary = {"schema": None, "hashVerified": False, "baselineCount": None, "outputCount": None,
               "newCount": None, "resolvedCount": None, "pass": False, "evidenceFile": str(evidence),
               "evidenceSha256": None}
    try:
        input_sha, output_sha = _sha(dsn), _sha(ses)
    except (OSError, TypeError) as exc:
        return {**summary, "error": "Cannot bind routing artifacts: " + str(exc)}
    binding = {"evidenceFile": str(evidence), "inputDsnSha256": input_sha, "outputSesSha256": output_sha}
    total = router.get("total_violations")
    pre = router.get("pre_existing_violations", 0)
    if evidence.exists():
        try:
            with evidence.open("rb") as stream:
                raw = stream.read(32 * 1024 * 1024 + 1)
            if len(raw) > 32 * 1024 * 1024:
                raise ValueError("Clearance evidence file exceeds 32 MiB.")
            binding["evidenceSha256"] = hashlib.sha256(raw).hexdigest()
            report = json.loads(raw.decode("utf-8-sig"))
            result = validate_clearance_evidence(
                report, input_sha=input_sha, output_sha=output_sha, total_violations=total,
                pre_existing=pre, pre_reported=router.get("pre_existing_reported", False))
        except (OSError, UnicodeError, ValueError) as exc:
            result = {**summary, "error": "Cannot read complete clearance evidence: " + str(exc)}
        return {**result, **binding}
    if _count(pre) and pre == 0 and _count(total) and total == 0:
        return {**summary, **binding, "baselineCount": 0, "outputCount": 0, "newCount": 0,
                "resolvedCount": 0, "pass": True, "policy": "legacy-zero-total"}
    return {**summary, **binding,
            "error": "Nonzero or unknown clearance counts require DSN/SES-bound complete violation evidence."}

def attach_route_evidence(router, dsn, ses, *, expected_input_sha=None, expected_output_sha=None,
                          expected_evidence_sha=None):
    result = dict(router)
    prior = router.get("clearance_evidence") or {}
    evidence = inspect_route_evidence(dsn, ses, result)
    expected = {"inputDsnSha256": expected_input_sha, "outputSesSha256": expected_output_sha,
                "evidenceSha256": expected_evidence_sha}
    # Keep original anchors separate from the current observed files. Otherwise a
    # failed recheck against replacement B could turn B into the next check\'s anchor.
    binding = dict(prior.get("artifactBinding") or {})
    changed_anchor = False
    for key, supplied in expected.items():
        if key not in binding:
            binding[key] = supplied if supplied is not None else prior.get(key, evidence.get(key))
        elif supplied is not None and supplied != binding[key]:
            changed_anchor = True
    evidence["artifactBinding"] = binding
    if changed_anchor or any(evidence.get(key) != value for key, value in binding.items()):
        evidence = {**evidence, "pass": False, "hashVerified": False,
                    "error": "Routing artifacts differ from the hashes captured for this job."}
    if prior and prior.get("pass") is not True:
        evidence = {**evidence, "pass": False,
                    "error": "A previously failed routing proof cannot be upgraded by rechecking its files."}
    result["clearance_evidence"] = evidence
    result["violations"] = evidence["newCount"]
    return result
