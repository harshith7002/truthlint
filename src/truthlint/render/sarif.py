"""SARIF 2.1.0 report for GitHub code scanning and other SARIF consumers.

Every finding becomes a SARIF ``result``: its first piece of evidence is the
primary location, and the other side(s) of the contradiction become
``relatedLocations`` so reviewers see both files. Paths stay relative to the
scanned repository (``%SRCROOT%``), which is what GitHub expects; the local
absolute path of the scan is deliberately not embedded. truthlint findings are
correctness problems, not vulnerabilities, so no ``security-severity`` is set.
"""

from __future__ import annotations

import json
import re
from urllib.parse import quote

from ..models import Evidence, Finding, ScanResult, Severity
from ..rules import RULES

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
INFORMATION_URI = "https://github.com/harshith7002/truthlint"
RULES_DOC = f"{INFORMATION_URI}/blob/main/docs/rules.md"
SRCROOT = "%SRCROOT%"

# SARIF has three result levels; map truthlint's five severities onto them.
_LEVEL = {
    Severity.CRITICAL: "error",
    Severity.HIGH: "error",
    Severity.MEDIUM: "warning",
    Severity.LOW: "note",
    Severity.INFO: "note",
}


def _uri(path: str) -> str:
    return quote(path.replace("\\", "/").lstrip("/"), safe="/")


def _physical(ev: Evidence) -> dict:
    loc: dict = {"artifactLocation": {"uri": _uri(ev.location.path), "uriBaseId": SRCROOT}}
    if ev.location.line and ev.location.line > 0:
        # Excerpts are stripped/truncated for display, so they are not emitted as
        # SARIF snippets (which must match the region's text exactly).
        loc["region"] = {"startLine": ev.location.line}
    return loc


def _rule_descriptor(rule_id: str) -> dict:
    info = RULES.get(rule_id)
    if info is None:  # a rule id we have no metadata for: still emit a valid descriptor
        return {"id": rule_id, "helpUri": RULES_DOC}
    return {
        "id": info.id,
        "name": "".join(w.capitalize() for w in re.split(r"[^0-9A-Za-z]+", info.title) if w),
        "shortDescription": {"text": info.title},
        "fullDescription": {"text": info.description},
        "help": {"text": info.rationale, "markdown": info.rationale},
        "helpUri": f"{RULES_DOC}#{info.id.lower()}",
        "defaultConfiguration": {"level": _LEVEL[info.default_severity]},
        "properties": {
            "tags": ["truthlint", info.category.value] + (["deep"] if info.deep_only else []),
            "precision": "high",
        },
    }


def _result(f: Finding, rule_index: int) -> dict:
    text = f"{f.message}\nFix: {f.fix.summary}"
    result: dict = {
        "ruleId": f.rule_id,
        "ruleIndex": rule_index,
        "level": _LEVEL[f.severity],
        "message": {"text": text},
        "locations": [{"physicalLocation": _physical(f.evidence[0])}],
        "partialFingerprints": {"truthlintFindingId/v1": f.id},
        "properties": {
            "findingId": f.id,
            "title": f.title,
            "category": f.category.value,
            "severity": f.severity.value,
            "confidence": f.confidence.value,
            "verification": f.verification,
            "autoFixAvailable": f.fix.automatic,
        },
    }
    result["locations"][0]["message"] = {"text": f.evidence[0].claim}
    related = [
        {"id": i, "physicalLocation": _physical(ev), "message": {"text": ev.claim}}
        for i, ev in enumerate(f.evidence[1:], start=1)
    ]
    if related:
        result["relatedLocations"] = related
    return result


def render_sarif(result: ScanResult) -> str:
    # Describe every rule that ran (so "fixed" alerts can be closed) plus any
    # rule that produced a finding without being listed as run.
    rule_ids = list(dict.fromkeys([*result.rules_run, *(f.rule_id for f in result.findings)]))
    index = {rid: i for i, rid in enumerate(rule_ids)}

    run: dict = {
        "tool": {
            "driver": {
                "name": "truthlint",
                "version": result.version,
                "semanticVersion": result.version,
                "informationUri": INFORMATION_URI,
                "rules": [_rule_descriptor(rid) for rid in rule_ids],
            }
        },
        "automationDetails": {"id": "truthlint/"},
        "columnKind": "unicodeCodePoints",
        "results": [_result(f, index[f.rule_id]) for f in result.findings],
        "invocations": [
            {
                "executionSuccessful": True,
                "toolExecutionNotifications": [
                    {
                        "level": "warning",
                        "message": {"text": f"Not analysed: {n.message}"},
                        "locations": [
                            {
                                "physicalLocation": {
                                    "artifactLocation": {"uri": _uri(n.path), "uriBaseId": SRCROOT}
                                }
                            }
                        ],
                    }
                    for n in result.notes
                ],
            }
        ],
        "properties": {
            "truthScore": result.truth.score,
            "truthGrade": result.truth.grade,
            "onboardingScore": result.onboarding.score,
            "deep": result.deep,
            "suppressed": result.suppressed,
        },
    }
    if result.baseline_suppressed is not None:
        run["properties"]["baselineSuppressed"] = result.baseline_suppressed
    doc = {"$schema": SARIF_SCHEMA, "version": SARIF_VERSION, "runs": [run]}
    return json.dumps(doc, indent=2, ensure_ascii=False)
