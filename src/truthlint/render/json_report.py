"""Machine-readable JSON report (stable schema, see ScanResult)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from pydantic import StrictInt, ValidationError

from ..fixes import finding_patches
from ..models import ScanResult

SCHEMA_VERSION = 1


class _BaselineReport(ScanResult):
    tool: Literal["truthlint"]
    schema_version: StrictInt


def load_baseline(path: Path) -> set[str]:
    """Validate a saved report. Only its finding IDs affect the new scan."""
    if not path.is_file():
        raise ValueError("file not found or not a regular file")
    try:
        report = _BaselineReport.model_validate_json(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, ValidationError) as exc:
        raise ValueError("expected a truthlint JSON report") from exc
    if report.schema_version != SCHEMA_VERSION:
        raise ValueError(f"expected truthlint JSON schema version {SCHEMA_VERSION}")
    if any(not re.fullmatch(r"TL\d{3}-[0-9A-F]{6}", f.id) for f in report.findings):
        raise ValueError("invalid finding ID in truthlint JSON report")
    return {f.id for f in report.findings}


def render_json(result: ScanResult, include_patches: bool = True) -> str:
    data = result.model_dump(mode="json")
    data["schema_version"] = SCHEMA_VERSION
    data["summary"] = {
        "truth_score": result.truth.score,
        "grade": result.truth.grade,
        "onboarding_score": result.onboarding.score,
        "findings": len(result.findings),
        "by_severity": {
            s: sum(1 for f in result.findings if f.severity.value == s)
            for s in ("critical", "high", "medium", "low", "info")
        },
        "auto_fixable": sum(1 for f in result.findings if f.fix.edits),
    }
    if result.baseline_suppressed is not None:
        data["summary"]["baseline_suppressed"] = result.baseline_suppressed
    if include_patches:
        root = Path(result.root)
        for item, f in zip(data["findings"], result.findings, strict=True):
            if f.fix.edits:
                patches, errors = finding_patches(root, f)
                item["fix"]["patch"] = "".join(p.diff for p in patches) or None
                if errors:
                    item["fix"]["patch_errors"] = errors
    return json.dumps(data, indent=2, ensure_ascii=False)
