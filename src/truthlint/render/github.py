"""GitHub Actions workflow-command annotations, one per finding."""

from __future__ import annotations

from pathlib import PurePosixPath, PureWindowsPath

from ..models import ScanResult, Severity

_LEVEL = {
    Severity.CRITICAL: "error",
    Severity.HIGH: "error",
    Severity.MEDIUM: "warning",
    Severity.LOW: "notice",
    Severity.INFO: "notice",
}


def _escape_data(value: str) -> str:
    # Percent first so literal escape sequences in repository content stay literal.
    return value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(value: str) -> str:
    return _escape_data(value).replace(":", "%3A").replace(",", "%2C")


def _relative_path(path: str, root: str) -> str | None:
    """Keep annotation locations relative to the scanned repository, without I/O."""
    location = PurePosixPath(path.replace("\\", "/"))
    if location.is_absolute() or PureWindowsPath(path).drive:
        try:
            location = location.relative_to(PurePosixPath(root.replace("\\", "/")))
        except ValueError:
            return None
    if location == PurePosixPath(".") or ".." in location.parts:
        return None
    return location.as_posix()


def render_github(result: ScanResult) -> str:
    lines = []
    for finding in result.findings:
        properties = []
        if finding.evidence:
            location = finding.primary
            path = _relative_path(location.path, result.root)
            if path is not None:
                properties.append(f"file={_escape_property(path)}")
                if location.line is not None and location.line > 0:
                    properties.append(f"line={location.line}")
        title = _escape_property(f"{finding.rule_id}: {finding.title}")
        properties.append(f"title={title}")
        message = _escape_data(finding.message)
        lines.append(f"::{_LEVEL[finding.severity]} {','.join(properties)}::{message}\n")
    return "".join(lines)
