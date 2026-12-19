import json

import pytest
from typer.testing import CliRunner

from conftest import EXAMPLES
from truthlint.cli import app
from truthlint.models import Evidence, Location, Severity

runner = CliRunner()

REPO = {
    "Makefile": "test:\n\tpytest\n",
    ".env.example": "A=\n",
    "app.py": "import os\nos.environ['A']\nos.environ['B']\n",
    "README.md": "# Demo\n\n## Setup\n\n```bash\nmake test\nmake lint\n```\n",
}


def test_scan_terminal(make_repo):
    root = make_repo(REPO)
    res = runner.invoke(app, ["scan", str(root)])
    assert res.exit_code == 0, res.output
    assert "Truth Score" in res.output and "TL202" in res.output


def test_scan_json_is_valid_and_complete(make_repo):
    root = make_repo(REPO)
    res = runner.invoke(app, ["scan", str(root), "--format", "json"])
    data = json.loads(res.stdout)
    assert data["schema_version"] == 1
    assert {f["rule_id"] for f in data["findings"]} >= {"TL202", "TL401"}
    f = next(f for f in data["findings"] if f["rule_id"] == "TL401")
    assert f["evidence"][0]["location"]["line"] == 3
    assert "+B=" in f["fix"]["patch"]


def test_baseline_suppresses_existing_findings_for_both_gates(make_repo, tmp_path):
    root = make_repo(REPO)
    baseline = tmp_path / "baseline.json"
    saved = runner.invoke(app, ["report", str(root), "-f", "json", "-o", str(baseline)])
    assert saved.exit_code == 0, saved.output
    before = json.loads(baseline.read_text(encoding="utf-8"))
    assert before["findings"]
    assert "baseline_suppressed" not in before["summary"]
    args = [
        "scan",
        str(root),
        "--baseline",
        str(baseline),
        "--fail-on",
        "low",
        "--fail-under",
        "100",
    ]
    terminal = runner.invoke(app, args)
    assert terminal.exit_code == 0, terminal.output
    assert f"{len(before['findings'])} suppressed by baseline" in terminal.stdout
    assert "No new contradictions" in terminal.stdout
    hidden = {f["id"] for f in before["findings"]}
    assert not any(fid in terminal.stdout for fid in hidden)
    assert any(step["finding_id"] in hidden for step in before["onboarding"]["steps"])
    for step in before["onboarding"]["steps"]:
        if step["finding_id"] in hidden:
            step["finding_id"] = None
    for command in ("scan", "report"):
        res = runner.invoke(app, [command, str(root), "--baseline", str(baseline), "-f", "json"])
        assert res.exit_code == 0, res.output
        data = json.loads(res.stdout)
        assert data["findings"] == data["truth"]["deductions"] == []
        assert data["summary"]["truth_score"] == 100
        assert data["summary"]["baseline_suppressed"] == len(before["findings"])
        assert data["onboarding"] == before["onboarding"]
        assert data["suppressed"] == before["suppressed"]


@pytest.mark.parametrize(
    ("gate", "expected"),
    [(["--fail-on", "medium"], 1), (["--fail-on", "high"], 0), (["--fail-under", "100"], 1)],
)
def test_baseline_gates_only_new_finding_after_line_shift(make_repo, tmp_path, gate, expected):
    root = make_repo(REPO)
    baseline = tmp_path / "baseline.json"
    saved = runner.invoke(app, ["report", str(root), "-f", "json", "-o", str(baseline)])
    assert saved.exit_code == 0
    (root / "app.py").write_text("\n" + REPO["app.py"] + "os.environ['C']\n", encoding="utf-8")
    res = runner.invoke(app, ["scan", str(root), "--baseline", str(baseline), "-f", "json", *gate])
    assert res.exit_code == expected, res.output
    data = json.loads(res.stdout)
    (new,) = data["findings"]
    assert new["rule_id"] == "TL401"
    assert new["evidence"][0]["location"]["line"] == 5
    assert [d["finding_id"] for d in data["truth"]["deductions"]] == [new["id"]]


def test_empty_baseline_does_not_hide_new_findings(make_repo, tmp_path):
    root = make_repo(REPO)
    baseline = tmp_path / "empty.json"
    saved = runner.invoke(
        app, ["report", str(EXAMPLES / "healthy-library"), "-f", "json", "-o", str(baseline)]
    )
    assert saved.exit_code == 0
    res = runner.invoke(app, ["scan", str(root), "--baseline", str(baseline), "--fail-on", "high"])
    assert res.exit_code == 1
    assert "0 suppressed by baseline" in res.stdout and "TL202" in res.stdout


def test_baseline_rejects_malformed_finding_id(make_repo, tmp_path):
    root = make_repo(REPO)
    report = json.loads(runner.invoke(app, ["report", str(root), "-f", "json"]).stdout)
    report["findings"][0]["id"] = "TL202"
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    res = runner.invoke(app, ["scan", str(root), "--baseline", str(path)])
    assert res.exit_code == 2 and "invalid finding ID" in res.stderr


def test_baseline_other_formats(make_repo, tmp_path):
    root = make_repo(REPO)
    baseline = tmp_path / "baseline.json"
    assert (
        runner.invoke(app, ["report", str(root), "-f", "json", "-o", str(baseline)]).exit_code == 0
    )
    count = len(json.loads(baseline.read_text(encoding="utf-8"))["findings"])
    args = ["report", str(root), "--baseline", str(baseline), "-f"]
    md = runner.invoke(app, [*args, "markdown"])
    assert f"{count} suppressed by baseline" in md.stdout
    assert "No new contradictions" in md.stdout
    github = runner.invoke(app, [*args, "github"])
    assert github.exit_code == 0 and github.stdout == ""
    assert f"{count} suppressed by baseline" in github.stderr
    sarif = runner.invoke(app, [*args, "sarif"])
    run = json.loads(sarif.stdout)["runs"][0]
    assert run["results"] == []
    assert run["properties"]["baselineSuppressed"] == count


@pytest.mark.parametrize("content", [None, b"not-json", b"[]", b"{}", b"\xff", b'{"findings":[]}'])
def test_bad_baseline_is_a_usage_error(make_repo, tmp_path, content):
    root = make_repo(REPO)
    path = tmp_path / "bad.json"
    if content is not None:
        path.write_bytes(content)
    res = runner.invoke(app, ["scan", str(root), "--baseline", str(path), "-f", "json"])
    assert res.exit_code == 2
    assert "baseline" in res.stderr and "bad.json" in res.stderr and not res.stdout


@pytest.mark.parametrize(
    "change",
    [{"schema_version": 2}, {"tool": "other"}, {"findings": [{"id": "bad"}]}],
)
def test_invalid_report_rejected_before_writing(make_repo, tmp_path, change):
    root = make_repo(REPO)
    report = json.loads(runner.invoke(app, ["report", str(root), "-f", "json"]).stdout)
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({**report, **change}), encoding="utf-8")
    output = tmp_path / "report.md"
    res = runner.invoke(app, ["report", str(root), "--baseline", str(path), "-o", str(output)])
    assert res.exit_code == 2 and "truthlint JSON" in res.stderr
    assert not output.exists()


def test_report_markdown_to_file(make_repo, tmp_path):
    root = make_repo(REPO)
    out = tmp_path / "report.md"
    res = runner.invoke(app, ["report", str(root), "--format", "markdown", "-o", str(out)])
    assert res.exit_code == 0
    text = out.read_text(encoding="utf-8")
    assert "# truthlint Repository Consistency Report" in text and "```diff" in text


@pytest.mark.parametrize("command", ["scan", "report"])
def test_github_format_emits_one_annotation_per_finding(make_repo, command):
    root = make_repo(REPO)
    findings = json.loads(runner.invoke(app, ["scan", str(root), "-f", "json"]).stdout)["findings"]
    res = runner.invoke(app, [command, str(root), "--format", "github"])
    assert res.exit_code == 0, res.output
    annotations = res.stdout.splitlines()
    assert len(annotations) == len(findings)
    for annotation, finding in zip(annotations, findings, strict=True):
        primary = finding["evidence"][0]["location"]
        assert annotation.startswith(("::error ", "::warning ", "::notice "))
        assert f"file={primary['path']}," in annotation
        if primary["line"] is not None:
            assert f"line={primary['line']}," in annotation
        assert f"title={finding['rule_id']}" in annotation
    assert str(root) not in res.stdout


@pytest.mark.parametrize("command", ["scan", "report"])
def test_github_output_to_file_matches_stdout(make_repo, tmp_path, command):
    root = make_repo(REPO)
    out = tmp_path / "annotations.txt"
    stdout = runner.invoke(app, [command, str(root), "--format", "github"])
    res = runner.invoke(app, [command, str(root), "--format", "github", "-o", str(out)])
    assert res.exit_code == stdout.exit_code == 0, res.output
    assert res.stdout == ""
    assert out.read_text(encoding="utf-8") == stdout.stdout


@pytest.mark.parametrize(
    ("gate", "expected"),
    [
        (["--fail-on", "high"], 1),
        (["--fail-on", "critical"], 0),
        (["--fail-under", "100"], 1),
    ],
)
def test_github_format_preserves_scan_gates(make_repo, gate, expected):
    root = make_repo(REPO)
    res = runner.invoke(app, ["scan", str(root), "-f", "github", *gate])
    assert res.exit_code == expected, res.output
    assert res.stdout.startswith("::")


@pytest.mark.parametrize("command", ["scan", "report"])
def test_github_format_empty_when_no_findings(command):
    res = runner.invoke(app, [command, str(EXAMPLES / "healthy-library"), "-f", "github"])
    assert res.exit_code == 0, res.output
    assert res.stdout == ""


def test_github_renderer_escapes_all_untrusted_fields(make_repo, run_scan):
    from truthlint.render.github import render_github

    report = run_scan(make_repo(REPO))
    finding = report.findings[0].model_copy(
        update={
            "rule_id": "TL999",
            "severity": Severity.HIGH,
            "title": "Title, 100%: check\r\n::notice::forged",
            "message": "10% and literal %0A\r\n::warning::forged",
            "evidence": [
                Evidence(location=Location(path="docs\\file,%:\r\nname.md", line=7), claim="x"),
                Evidence(location=Location(path="other.md", line=10), claim="y"),
            ],
        }
    )
    rendered = render_github(report.model_copy(update={"findings": [finding]}))
    assert rendered == (
        "::error file=docs/file%2C%25%3A%0D%0Aname.md,line=7,"
        "title=TL999%3A Title%2C 100%25%3A check%0D%0A%3A%3Anotice%3A%3Aforged"
        "::10%25 and literal %250A%0D%0A::warning::forged\n"
    )
    assert len(rendered.splitlines()) == 1


def test_github_renderer_severity_mapping_and_optional_line(make_repo, run_scan):
    from truthlint.render.github import render_github

    report = run_scan(make_repo(REPO))
    base = report.findings[0].model_copy(
        update={
            "evidence": [Evidence(location=Location(path="README.md"), claim="x")],
        }
    )
    findings = [
        base.model_copy(update={"severity": severity})
        for severity in (
            Severity.CRITICAL,
            Severity.HIGH,
            Severity.MEDIUM,
            Severity.LOW,
            Severity.INFO,
        )
    ]
    lines = render_github(report.model_copy(update={"findings": findings})).splitlines()
    assert [line.split(" ", 1)[0] for line in lines] == [
        "::error",
        "::error",
        "::warning",
        "::notice",
        "::notice",
    ]
    assert all("file=README.md,title=" in line and "line=" not in line for line in lines)


def test_github_renderer_keeps_file_paths_inside_repository(make_repo, run_scan):
    from truthlint.render.github import render_github

    root = make_repo(REPO)
    report = run_scan(root)
    base = report.findings[0]
    paths = [
        str(root / "README.md"),
        "../outside.md",
        str(root.parent / "outside.md"),
        "C:/outside.md",
        "//server/share/outside.md",
    ]
    findings = [
        base.model_copy(
            update={"evidence": [Evidence(location=Location(path=path, line=4), claim="x")]}
        )
        for path in paths
    ]
    lines = render_github(report.model_copy(update={"findings": findings})).splitlines()
    assert len(lines) == len(paths)
    assert "file=README.md,line=4," in lines[0]
    assert all("file=" not in line and "line=" not in line for line in lines[1:])


def test_fail_gates(make_repo):
    root = make_repo(REPO)
    assert runner.invoke(app, ["scan", str(root), "--fail-under", "100"]).exit_code == 1
    assert runner.invoke(app, ["scan", str(root), "--fail-on", "high"]).exit_code == 1
    assert runner.invoke(app, ["scan", str(root), "--fail-on", "critical"]).exit_code == 0


def test_explain_rule_and_finding(make_repo):
    root = make_repo(REPO)
    res = runner.invoke(app, ["explain", "TL202"])
    assert res.exit_code == 0 and "make target" in res.output
    data = json.loads(runner.invoke(app, ["scan", str(root), "-f", "json"]).stdout)
    fid = next(f["id"] for f in data["findings"] if f["rule_id"] == "TL202")
    res = runner.invoke(app, ["explain", fid[:9], str(root)])
    assert res.exit_code == 0 and "Evidence" in res.output and "make lint" in res.output
    assert runner.invoke(app, ["explain", "TL999-FFFFFF", str(root)]).exit_code == 2


def test_fix_is_dry_run_by_default_and_exports_patch(make_repo, tmp_path):
    root = make_repo(REPO)
    before = (root / ".env.example").read_text()
    res = runner.invoke(app, ["fix", str(root)])
    assert res.exit_code == 0 and "dry run" in res.output
    assert (root / ".env.example").read_text() == before
    patch = tmp_path / "fixes.patch"
    res = runner.invoke(app, ["fix", str(root), "-o", str(patch)])
    assert res.exit_code == 0 and "+B=" in patch.read_text()
    assert (root / ".env.example").read_text() == before


def test_interactive_fix_requires_consent(make_repo, monkeypatch):
    import truthlint.cli as cli

    root = make_repo(REPO)
    before = (root / ".env.example").read_text()
    # without a terminal, --interactive refuses instead of guessing consent
    assert runner.invoke(app, ["fix", str(root), "--interactive"]).exit_code == 2
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    res = runner.invoke(app, ["fix", str(root), "--interactive"], input="n\n")
    assert res.exit_code == 0 and "0 applied" in res.output
    assert (root / ".env.example").read_text() == before
    res = runner.invoke(app, ["fix", str(root), "--interactive"], input="y\n")
    assert "1 applied" in res.output
    assert (root / ".env.example").read_text() == before + "B=\n"


def test_rules_and_inspect(make_repo):
    assert "TL601" in runner.invoke(app, ["rules"]).output
    root = make_repo(REPO)
    res = runner.invoke(app, ["inspect", str(root)])
    assert res.exit_code == 0 and "Python" in res.output


def test_bad_path():
    assert runner.invoke(app, ["scan", "/definitely/not/here"]).exit_code == 2
