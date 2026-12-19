"""Rich terminal rendering."""

from __future__ import annotations

from pathlib import Path

from rich import box
from rich.console import Console, Group
from rich.markup import escape
from rich.panel import Panel
from rich.rule import Rule
from rich.syntax import Syntax
from rich.table import Table
from rich.text import Text

from ..fixes import finding_patches
from ..models import Finding, ScanResult, Severity
from ..rules.base import RULES

SEV_STYLE = {
    Severity.CRITICAL: "bold white on red",
    Severity.HIGH: "bold red",
    Severity.MEDIUM: "bold yellow",
    Severity.LOW: "cyan",
    Severity.INFO: "dim",
}
GRADE_STYLE = {"A": "bold green", "B": "green", "C": "yellow", "D": "dark_orange", "F": "bold red"}
STATUS_ICON = {"verified": ("✔", "green"), "broken": ("✘", "red"), "unverified": ("?", "dim")}


def sev_badge(sev: Severity) -> Text:
    return Text(f" {sev.value.upper():<8}", style=SEV_STYLE[sev])


def _score_bar(score: int, width: int = 24) -> Text:
    filled = round(score / 100 * width)
    grade_style = "green" if score >= 80 else "yellow" if score >= 60 else "red"
    return Text("█" * filled, style=grade_style) + Text("░" * (width - filled), style="grey37")


def render_header(console: Console, result: ScanResult) -> None:
    title = Text.assemble(
        ("truthlint", "bold magenta"), ("  find where your repository contradicts itself", "dim")
    )
    console.print(
        Panel(
            Text(str(result.root), style="bold"),
            title=title,
            title_align="left",
            border_style="magenta",
            box=box.ROUNDED,
        )
    )


def render_profile(console: Console, result: ScanResult) -> None:
    p = result.profile
    table = Table(box=box.SIMPLE, show_header=False, padding=(0, 1), expand=False)
    table.add_column(style="bold cyan", no_wrap=True)
    table.add_column()
    langs = (
        ", ".join(f"{escape(k)} [dim]({v})[/]" for k, v in list(p.languages.items())[:6])
        or "[dim]none detected[/]"
    )
    table.add_row("Files", str(p.file_count) + (" [dim](deep scan)[/]" if result.deep else ""))
    table.add_row("Languages", langs)
    for label, values in (
        ("Frameworks", p.frameworks),
        ("Package managers", p.package_managers),
        ("Build", p.build_systems),
        ("CI", p.ci_systems),
        ("Containers", p.containers),
    ):
        if values:
            table.add_row(label, Text(", ".join(values)))
    console.print(
        Panel(
            table,
            title="[bold]Repository intelligence[/]",
            title_align="left",
            border_style="blue",
            box=box.ROUNDED,
        )
    )


def render_scores(console: Console, result: ScanResult) -> None:
    t, o = result.truth, result.onboarding
    counts = {s: sum(1 for f in result.findings if f.severity == s) for s in Severity}
    left = Table.grid(padding=(0, 1))
    left.add_row(
        Text("Truth Score", style="bold"),
        Text(f"{t.score:>3}/100", style="bold"),
        Text(t.grade, style=GRADE_STYLE[t.grade]),
        _score_bar(t.score),
    )
    left.add_row(
        Text("Onboarding", style="bold"),
        Text(f"{o.score:>3}/100", style="bold"),
        Text(o.grade, style=GRADE_STYLE[o.grade]),
        _score_bar(o.score),
    )
    sev = Text()
    for s in Severity:
        if counts[s]:
            sev.append(f" {counts[s]} {s.value} ", style=SEV_STYLE[s])
            sev.append(" ")
    if not result.findings:
        sev = Text(
            "No new contradictions"
            if result.baseline_suppressed is not None
            else "No contradictions found",
            style="bold green",
        )
    fixable = sum(1 for f in result.findings if f.fix.edits)
    body = Group(
        left,
        Text(""),
        sev,
        Text(t.explanation, style="dim"),
        Text(f"{fixable} finding(s) have a reviewable auto-fix.", style="dim")
        if fixable
        else Text(""),
    )
    console.print(
        Panel(
            body,
            title="[bold]Scores[/]",
            title_align="left",
            border_style="green" if t.score >= 80 else "yellow" if t.score >= 60 else "red",
            box=box.ROUNDED,
        )
    )


def render_finding(
    console: Console, f: Finding, *, verbose: bool = False, root: Path | None = None
) -> None:
    head = Text.assemble(
        sev_badge(f.severity),
        " ",
        (f.id, "bold"),
        "  ",
        (f.title, "bold"),
        ("  " + f.confidence.value + " confidence", "dim"),
    )
    console.print(head)
    console.print(Text("   " + f.message))
    for e in f.evidence:
        line = (
            Text("   ↳ ", style="dim")
            + Text(str(e.location), style="cyan")
            + Text(f"  {e.claim}", style="dim")
        )
        console.print(line)
        if e.excerpt and verbose:
            console.print(Text(f"       │ {e.excerpt}", style="grey50"))
    fix = Text("   Fix: ", style="bold green") + Text(f.fix.summary)
    if f.fix.edits:
        fix.append("  [auto-fix available]", style="green dim")
    console.print(fix)
    if verbose and f.fix.details:
        console.print(Text("   " + f.fix.details.replace("\n", "\n   "), style="dim"))
    if verbose and f.fix.edits and root is not None:
        patches, errors = finding_patches(root, f)
        diff = "".join(p.diff for p in patches)
        if diff:
            console.print(
                Syntax(
                    diff, "diff", theme="ansi_dark", background_color="default", line_numbers=False
                )
            )
        for err in errors:
            console.print(Text(f"   patch unavailable: {err}", style="yellow"))
    console.print()


def render_findings(
    console: Console, result: ScanResult, limit: int | None = None, verbose: bool = False
) -> None:
    if not result.findings:
        if result.baseline_suppressed is not None:
            return
        console.print(
            Panel(
                Text("No inconsistencies detected by the checks that ran.", style="green"),
                border_style="green",
                box=box.ROUNDED,
            )
        )
        return
    console.print(Rule(f"[bold]Findings ({len(result.findings)})[/]", align="left", style="grey37"))
    console.print()
    shown = result.findings if limit is None else result.findings[:limit]
    for f in shown:
        render_finding(console, f, verbose=verbose, root=Path(result.root))
    if limit is not None and len(result.findings) > limit:
        console.print(
            Text(
                f"… {len(result.findings) - limit} more. Use --limit 0 to show all, or `truthlint report` for the full report.",
                style="dim",
            )
        )
        console.print()


def render_onboarding(console: Console, result: ScanResult, max_steps: int = 15) -> None:
    o = result.onboarding
    c = o.counts
    title = f"[bold]Onboarding audit[/]  [dim]{len(o.steps)} documented step(s): {c['verified']} verified, {c['broken']} broken, {c['unverified']} need execution to verify[/]"
    table = Table(box=box.SIMPLE_HEAD, show_edge=False, expand=False, padding=(0, 1))
    table.add_column("", width=1)
    table.add_column("Step", overflow="fold", max_width=48)
    table.add_column("Where", style="cyan", no_wrap=True)
    table.add_column("Result", style="dim", overflow="fold", max_width=60)
    for s in o.steps[:max_steps]:
        icon, style = STATUS_ICON[s.status]
        table.add_row(
            Text(icon, style=style),
            Text(s.command),
            Text(str(s.location)),
            Text(s.reason + (f"  → {s.finding_id}" if s.finding_id else "")),
        )
    parts = [table] if o.steps else [Text("No documented setup steps were found.", style="yellow")]
    if len(o.steps) > max_steps:
        parts.append(
            Text(f"… {len(o.steps) - max_steps} more step(s) in the full report", style="dim")
        )
    if o.prerequisites_required:
        missing = sorted(set(o.prerequisites_required) - set(o.prerequisites_documented))
        txt = Text("Prerequisites: ", style="bold") + Text(", ".join(o.prerequisites_required))
        if missing:
            txt += Text(f"   (not mentioned in docs: {', '.join(missing)})", style="yellow")
        parts.append(txt)
    console.print(
        Panel(Group(*parts), title=title, title_align="left", border_style="blue", box=box.ROUNDED)
    )


def render_notes(console: Console, result: ScanResult) -> None:
    if not result.notes:
        return
    t = Text()
    for n in result.notes[:10]:
        t.append(f"- {n.path}: ", style="yellow")
        t.append(n.message + "\n", style="dim")
    if len(result.notes) > 10:
        t.append(f"… and {len(result.notes) - 10} more (see the JSON report)", style="dim")
    console.print(
        Panel(
            t,
            title="[bold yellow]Not analysed[/] [dim](no findings were inferred from these)[/]",
            title_align="left",
            border_style="yellow",
            box=box.ROUNDED,
        )
    )


def render_next_steps(console: Console, result: ScanResult) -> None:
    if not result.findings:
        return
    first = result.findings[0].id
    tips = Text()
    tips.append("  truthlint explain ", style="bold")
    tips.append(first, style="bold cyan")
    tips.append("       full evidence, rationale and patch for a finding\n", style="dim")
    tips.append("  truthlint fix --interactive", style="bold")
    tips.append("    review and apply suggested patches one by one\n", style="dim")
    tips.append("  truthlint report --format markdown -o truthlint-report.md", style="bold")
    tips.append("  shareable report\n", style="dim")
    if not result.deep:
        tips.append("  truthlint scan . --deep", style="bold")
        tips.append("        add heuristic checks (unused deps, stale paths, ...)", style="dim")
    console.print(
        Panel(
            tips,
            title="[bold]Next steps[/]",
            title_align="left",
            border_style="grey37",
            box=box.ROUNDED,
        )
    )


def render_scan(
    console: Console, result: ScanResult, *, limit: int | None = 25, verbose: bool = False
) -> None:
    render_header(console, result)
    render_profile(console, result)
    render_scores(console, result)
    render_findings(console, result, limit=limit, verbose=verbose)
    render_onboarding(console, result)
    render_notes(console, result)
    render_next_steps(console, result)


def render_explain(console: Console, result: ScanResult, f: Finding) -> None:
    rule = RULES.get(f.rule_id)
    console.print(
        Panel(
            Text(f.message),
            title=Text.assemble(sev_badge(f.severity), " ", (f.id, "bold"), "  ", f.title),
            title_align="left",
            border_style=SEV_STYLE[f.severity].split()[-1],
            box=box.ROUNDED,
        )
    )
    meta = Table.grid(padding=(0, 2))
    meta.add_row("[bold]Rule[/]", Text(f"{f.rule_id} — {rule.title if rule else ''}"))
    meta.add_row("[bold]Category[/]", Text(f.category.value))
    meta.add_row("[bold]Confidence[/]", Text(f.confidence.value))
    meta.add_row("[bold]Verification[/]", Text(f.verification))
    console.print(meta)
    console.print()
    if rule:
        console.print(Text("Why it matters", style="bold"))
        console.print(Text(rule.rationale))
        console.print()
    console.print(Text("Evidence", style="bold"))
    root = Path(result.root)
    for e in f.evidence:
        console.print(
            Text("↳ ", style="dim")
            + Text(str(e.location), style="cyan")
            + Text(f"  {e.claim}", style="dim")
        )
        if e.location.line:
            try:
                text = (root / e.location.path).read_text(encoding="utf-8", errors="replace")
                lexer = Syntax.guess_lexer(e.location.path, text)
                start = max(1, e.location.line - 2)
                console.print(
                    Syntax(
                        text,
                        lexer,
                        line_numbers=True,
                        line_range=(start, e.location.line + 2),
                        highlight_lines={e.location.line},
                        theme="ansi_dark",
                        background_color="default",
                    )
                )
            except OSError:
                if e.excerpt:
                    console.print(Text(f"   {e.excerpt}", style="grey50"))
    console.print()
    console.print(Text("Suggested fix", style="bold green"))
    console.print(Text(f.fix.summary))
    if f.fix.details:
        console.print(Text(f.fix.details, style="dim"))
    if f.fix.edits:
        patches, errors = finding_patches(root, f)
        diff = "".join(p.diff for p in patches)
        if diff:
            console.print()
            console.print(Syntax(diff, "diff", theme="ansi_dark", background_color="default"))
            console.print(
                Text(f"Apply with: truthlint fix --interactive --only {f.id}", style="dim")
            )
        for err in errors:
            console.print(Text(f"patch unavailable: {err}", style="yellow"))
