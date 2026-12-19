"""Markdown report (suitable for PR comments, wikis and CI artifacts)."""

from __future__ import annotations

from pathlib import Path

from ..fixes import finding_patches
from ..models import Finding, ScanResult, Severity

SEV_ICON = {
    Severity.CRITICAL: "🟥",
    Severity.HIGH: "🟧",
    Severity.MEDIUM: "🟨",
    Severity.LOW: "🟦",
    Severity.INFO: "⬜",
}


def _esc(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _finding_md(result: ScanResult, f: Finding) -> str:
    out = [f"### {SEV_ICON[f.severity]} `{f.id}` — {f.title}", ""]
    out.append(
        f"**Severity:** {f.severity.value} · **Confidence:** {f.confidence.value} · **Category:** {f.category.value} · **Rule:** `{f.rule_id}`"
    )
    out.append("")
    out.append(f.message)
    out.append("")
    out.append("**Evidence**")
    out.append("")
    for e in f.evidence:
        loc = f"`{e.location}`"
        line = f"- {loc} — {e.claim}"
        if e.excerpt:
            line += f"\n  > `{e.excerpt.replace('`', 'ˋ')}`"
        out.append(line)
    out.append("")
    out.append(f"**Suggested fix:** {f.fix.summary}")
    if f.fix.details:
        out.append("")
        out.append(f.fix.details)
    if f.fix.edits:
        patches, _ = finding_patches(Path(result.root), f)
        diff = "".join(p.diff for p in patches)
        if diff:
            out += [
                "",
                "<details><summary>Proposed patch (review before applying)</summary>",
                "",
                "```diff",
                diff.rstrip(),
                "```",
                "",
                "</details>",
            ]
    out += ["", f"<sub>Verification: {f.verification}</sub>", ""]
    return "\n".join(out)


def render_markdown(result: ScanResult) -> str:
    t, o = result.truth, result.onboarding
    counts = dict.fromkeys(Severity, 0)
    for f in result.findings:
        counts[f.severity] += 1
    lines = [
        "# truthlint Repository Consistency Report",
        "",
        f"_Repository:_ `{Path(result.root).name}` · _TRACE {result.version}_ · _mode: {'deep' if result.deep else 'standard'}_",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| **Repository Truth Score** | **{t.score}/100 ({t.grade})** |",
        f"| Onboarding reliability | {o.score}/100 ({o.grade}) |",
        f"| Findings | {len(result.findings)} ({', '.join(f'{counts[s]} {s.value}' for s in Severity if counts[s])}{'none' if not result.findings else ''}) |",
        f"| Files analysed | {result.profile.file_count} |",
        f"| Auto-fixable | {sum(1 for f in result.findings if f.fix.edits)} |",
        "",
        f"> {t.explanation}",
        "",
        "## Repository profile",
        "",
    ]
    p = result.profile
    rows = [
        ("Languages", ", ".join(f"{k} ({v})" for k, v in list(p.languages.items())[:6]) or "—"),
        ("Frameworks", ", ".join(p.frameworks) or "—"),
        ("Package managers", ", ".join(p.package_managers) or "—"),
        ("Build systems", ", ".join(p.build_systems) or "—"),
        ("CI", ", ".join(p.ci_systems) or "—"),
        ("Containers", ", ".join(p.containers) or "—"),
    ]
    lines += ["| | |", "|---|---|", *[f"| {k} | {_esc(v)} |" for k, v in rows], ""]

    lines += ["## Findings", ""]
    if not result.findings:
        lines += [
            "No new contradictions found. ✅"
            if result.baseline_suppressed is not None
            else "No contradictions found. ✅",
            "",
        ]
    else:
        lines += ["| ID | Severity | Confidence | Title | Location |", "|---|---|---|---|---|"]
        for f in result.findings:
            lines.append(
                f"| `{f.id}` | {SEV_ICON[f.severity]} {f.severity.value} | {f.confidence.value} | {_esc(f.title)} | `{f.primary}` |"
            )
        lines.append("")
        for f in result.findings:
            lines.append(_finding_md(result, f))

    lines += ["## Onboarding audit", ""]
    c = o.counts
    lines.append(f"Setup docs analysed: {', '.join(f'`{d}`' for d in o.setup_docs) or 'none'}  ")
    lines.append(
        f"Documented steps: {len(o.steps)} — ✅ {c['verified']} verified, ❌ {c['broken']} broken, ❔ {c['unverified']} not statically verifiable"
    )
    lines.append("")
    if o.prerequisites_required:
        missing = sorted(set(o.prerequisites_required) - set(o.prerequisites_documented))
        lines.append(
            f"Prerequisites required: {', '.join(o.prerequisites_required)}"
            + (f" — **not mentioned:** {', '.join(missing)}" if missing else "")
        )
        lines.append("")
    if o.steps:
        lines += ["| Step | Status | Why |", "|---|---|---|"]
        icon = {"verified": "✅", "broken": "❌", "unverified": "❔"}
        for s in o.steps:
            lines.append(
                f"| `{_esc(s.command)}` ({s.location}) | {icon[s.status]} {s.status} | {_esc(s.reason)} |"
            )
        lines.append("")
    if o.deductions:
        lines += ["Score deductions:", "", *[f"- {d}" for d in o.deductions], ""]

    lines += ["## How the Truth Score was computed", ""]
    if t.deductions:
        lines += ["| Finding | Points | Reason |", "|---|---|---|"]
        for d in t.deductions:
            lines.append(f"| `{d.finding_id}` | -{d.points:g} | {d.reason} |")
        lines.append("")
    lines.append(
        "Each finding deducts severity weight (critical 20, high 10, medium 5, low 1.5) × confidence (1.0 / 0.7 / 0.4); repeats of a rule count half as much each time and each rule is capped at 25 points. Score = 100 × e^(−points/90)."
    )
    lines.append("")
    if result.notes:
        lines += [
            "## Not analysed",
            "",
            "truthlint could not fully analyse these files; no findings were inferred from them:",
            "",
        ]
        lines += [f"- `{n.path}`: {n.message}" for n in result.notes]
        lines.append("")
    lines += [
        "---",
        f"_Generated by truthlint {result.version}. All findings come from static analysis; no repository code or scripts were executed. Rules run: {len(result.rules_run)}{f'; {result.suppressed} finding(s) suppressed via truthlint-ignore' if result.suppressed else ''}._",
        "",
    ]
    return "\n".join(lines)
