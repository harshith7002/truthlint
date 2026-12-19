"""Scan orchestration: discovery -> intelligence -> checks -> onboarding -> score."""

from __future__ import annotations

import os
import re
import traceback
from collections.abc import Callable
from pathlib import Path

from . import __version__
from .config import load_config
from .context import RepoContext
from .intel import build_profile
from .models import Finding, ScanNote, ScanResult, Severity
from .onboarding import audit_onboarding
from .rules import DEEP_ONLY, default_checks
from .rules.commands import DocCommandCheck
from .scoring import compute_truth_score

_SUPPRESS = re.compile(r"truthlint-ignore(?:\s*[:=]?\s*((?:TL\d{3}[\s,]*)+))?", re.I)

ProgressFn = Callable[[str], None]


def _suppressed(ctx: RepoContext, f: Finding) -> bool:
    loc = f.primary
    if not loc.line:
        return False
    text = ctx.read(loc.path)
    if not text:
        return False
    lines = text.splitlines()
    for ln in (loc.line, loc.line - 1):
        if 1 <= ln <= len(lines):
            line = lines[ln - 1]
            # a directive on the previous line only counts if that line is a standalone comment
            if ln != loc.line and not line.strip().startswith(
                ("#", "//", "<!--", "/*", "*", "--", ";")
            ):
                continue
            m = _SUPPRESS.search(line)
            if m:
                ids = m.group(1)
                if not ids or f.rule_id in re.findall(r"TL\d{3}", ids.upper()):
                    return True
    return False


def scan(
    root: str | Path,
    *,
    deep: bool = False,
    exclude: list[str] | None = None,
    respect_gitignore: bool = True,
    progress: ProgressFn | None = None,
    baseline_ids: set[str] | None = None,
) -> ScanResult:
    root_path = Path(root).resolve()
    if not root_path.is_dir():
        raise NotADirectoryError(str(root_path))
    say = progress or (lambda _msg: None)

    config, config_source, config_error = load_config(root_path)
    say("Discovering files")
    ctx = RepoContext.discover(
        root_path, config, extra_excludes=exclude, respect_gitignore=respect_gitignore, deep=deep
    )
    if config_error:
        ctx.note(config_source or ".truthlint.toml", config_error)

    say("Building repository profile")
    profile = build_profile(ctx)

    findings: list[Finding] = []
    rules_run: set[str] = set()
    doc_check: DocCommandCheck | None = None
    for check in default_checks():
        name = type(check).__name__
        say(f"Running {name}")
        if isinstance(check, DocCommandCheck):
            doc_check = check
        try:
            for f in check.run(ctx):
                findings.append(f)
        except Exception as exc:  # a broken check must never break the scan
            ctx.notes.append(
                ScanNote(
                    path=name,
                    message=f"internal error, results for this check are incomplete: {exc!r}",
                )
            )
            if os.environ.get("TRUTHLINT_DEBUG"):
                traceback.print_exc()
        rules_run |= {r.id for r in check.rules}

    say("Auditing onboarding")
    onboarding, onboarding_findings = audit_onboarding(ctx, doc_check.steps if doc_check else [])
    findings += onboarding_findings
    rules_run |= {"TL901", "TL902", "TL903"}

    disabled = set(config.disable)
    if not deep:
        disabled |= DEEP_ONLY
    kept: dict[str, Finding] = {}
    suppressed = 0
    for f in findings:
        if f.rule_id in disabled or f.severity.rank < Severity(config.min_severity).rank:
            continue
        if _suppressed(ctx, f):
            suppressed += 1
            continue
        kept.setdefault(f.id, f)
    baseline_suppressed = None
    if baseline_ids is not None:
        matched = kept.keys() & baseline_ids
        baseline_suppressed = len(matched)
        for finding_id in matched:
            del kept[finding_id]
        # Keep the onboarding audit, but drop links to hidden findings.
        for step in onboarding.steps:
            if step.finding_id in matched:
                step.finding_id = None
    final = sorted(
        kept.values(),
        key=lambda f: (-f.severity.rank, f.rule_id, f.primary.path, f.primary.line or 0),
    )

    say("Scoring")
    truth = compute_truth_score(final)
    if baseline_suppressed is not None:
        explanation = truth.explanation if final else "The Truth Score covers new findings only."
        truth.explanation = f"{baseline_suppressed} suppressed by baseline. {explanation}"
    return ScanResult(
        version=__version__,
        root=str(root_path),
        deep=deep,
        profile=profile,
        findings=final,
        truth=truth,
        onboarding=onboarding,
        notes=ctx.notes,
        rules_run=sorted(rules_run - disabled),
        suppressed=suppressed,
        baseline_suppressed=baseline_suppressed,
    )
