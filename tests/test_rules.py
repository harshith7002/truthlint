"""Each rule gets at least one positive case (finds the problem) and one negative
case (does not raise a false positive on a consistent repository)."""

import pytest

from conftest import findings_for, rule_ids
from truthlint.models import Category, Confidence, Severity

PYPROJECT = """
[project]
name = "demo"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = ["requests>=2"]

[project.optional-dependencies]
test = ["pytest"]
"""


# ------------------------------------------------------------------ runtime


@pytest.mark.parametrize("filename", ["mise.toml", ".mise.toml"])
def test_mise_runtime_pins_cite_tools_lines(make_repo, run_scan, filename):
    root = make_repo(
        {
            "pyproject.toml": PYPROJECT,
            "package.json": '{"engines": {"node": ">=20"}}',
            filename: '[env]\npython = "3.12"\n[tools]\npython = "3.9"\nnode = "18.1.0"\n',
        }
    )
    result = run_scan(root)
    for rule, line in (("TL101", 4), ("TL102", 5)):
        (finding,) = findings_for(result, rule)
        assert any(
            e.location.path == filename and e.location.line == line for e in finding.evidence
        )


@pytest.mark.parametrize(
    "config",
    [
        '[tools]\npython = "3.10"\nnode = "20"',
        '[tools]\npython = "latest"\nnode = "lts"',
        '[tools]\npython = ["3.8"]\nnode = "18.x"',
        '[tools]\npython = "3.8"\ninvalid = [',
        'tools = "3.8"',
    ],
)
def test_mise_matching_or_unsupported_pins(make_repo, run_scan, config):
    root = make_repo(
        {
            "pyproject.toml": PYPROJECT,
            "package.json": '{"engines": {"node": ">=20"}}',
            "mise.toml": config,
        }
    )
    assert {"TL101", "TL102"}.isdisjoint(rule_ids(run_scan(root)))


def test_tr101_readme_claims_lower_python(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": PYPROJECT,
            "README.md": "# Demo\n\n## Requirements\n\n- Python 3.8+\n",
            "demo.py": "import requests\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL101")
    assert f.severity == Severity.HIGH
    assert {e.location.path for e in f.evidence} == {"README.md", "pyproject.toml"}
    assert f.fix.edits and f.fix.edits[0].new == "Python 3.10+"


def test_tr101_mention_without_requirement_context_is_ignored(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": PYPROJECT,
            "README.md": "# Demo\n\nWe benchmarked against Python 3.8 last year.\n",
            "demo.py": "import requests\n",
        }
    )
    assert "TL101" not in rule_ids(run_scan(root))


def test_tr101_docker_and_ci(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": PYPROJECT,
            "demo.py": "import requests\n",
            "Dockerfile": "FROM python:3.9-slim\nCOPY . .\n",
            ".github/workflows/ci.yml": """
            on: push
            jobs:
              t:
                runs-on: ubuntu-latest
                strategy:
                  matrix:
                    py: ["3.9", "3.12"]
                steps:
                  - uses: actions/setup-python@v5
                    with:
                      python-version: ${{ matrix.py }}
            """,
        }
    )
    msgs = [f.message for f in findings_for(run_scan(root), "TL101")]
    assert any("Docker image uses Python 3.9" in m for m in msgs)
    assert any(m.startswith("CI uses Python 3.9") for m in msgs)
    assert not any("3.12" in m for m in msgs)


@pytest.mark.parametrize(
    ("minimum", "config"),
    [
        ("3.5", '[tool.ruff]\ntarget-version = "py37"'),
        ("3.8", '[tool.mypy]\npython_version = "3.9"'),
    ],
)
def test_tr101_accepts_tool_floor(make_repo, run_scan, minimum, config):
    project = f"{PYPROJECT.replace('>=3.10', '>=' + minimum)}\n{config}\n"
    root = make_repo({"pyproject.toml": project})
    assert "TL101" not in rule_ids(run_scan(root))


@pytest.mark.parametrize(
    ("minimum", "config", "expected_target"),
    [
        ("3.5", '[tool.ruff]\ntarget-version = "py38"', "3.7"),
        ("3.7", '[tool.mypy]\npython_version = "3.8"', "3.9"),
        ("3.8", '[tool.mypy]\npython_version = "3.10"', "3.9"),
        ("3.10", '[tool.ruff]\ntarget-version = "py311"', "3.10"),
        ("3.10", '[tool.black]\ntarget-version = ["py311"]', "3.10"),
    ],
)
def test_tr101_reports_tool_target_mismatch(make_repo, run_scan, minimum, config, expected_target):
    project = f"{PYPROJECT.replace('>=3.10', '>=' + minimum)}\n{config}\n"
    root = make_repo({"pyproject.toml": project})
    (finding,) = findings_for(run_scan(root), "TL101")
    assert finding.severity == Severity.LOW
    assert finding.fix.summary.startswith(f"Select Python {expected_target} ")


def test_tr102_node_versions(make_repo, run_scan):
    root = make_repo(
        {
            "package.json": '{"name": "x", "engines": {"node": ">=18"}, "scripts": {"test": "vitest"}}',
            ".nvmrc": "16\n",
            "Dockerfile": "FROM node:20-alpine\n",
        }
    )
    found = findings_for(run_scan(root), "TL102")
    assert len(found) == 1 and ".nvmrc" in found[0].message


def test_tr103_container_drift(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": PYPROJECT,
            "demo.py": "import requests\n",
            ".python-version": "3.12.1\n",
            "Dockerfile": "FROM python:3.10\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL103")
    assert "3.12" in f.message and "3.10" in f.message


def test_tl105_docker_and_ci(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\n\n// Minimum version\ngo 1.22.3 // required\n",
            "Dockerfile": "ARG GO_VERSION=1.21\nFROM golang:${GO_VERSION}-alpine AS build\n",
            ".github/workflows/ci.yml": """
            on: push
            jobs:
              test:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: "1.22.2"
            """,
        }
    )
    findings = findings_for(run_scan(root, deep=False), "TL105")
    assert len(findings) == 2
    expected_locations = {("Dockerfile", 2), (".github/workflows/ci.yml", 8)}
    for f in findings:
        assert f.severity == Severity.HIGH
        assert f.category == Category.RUNTIME
        assert f.confidence == Confidence.HIGH
        locations = {(e.location.path, e.location.line) for e in f.evidence}
        assert ("go.mod", 4) in locations
        expected_locations -= locations
        assert "1.22.3" in f.fix.summary
    assert not expected_locations


@pytest.mark.parametrize(
    ("minimum", "docker_tag", "ci_version", "expected"),
    [
        ("1.22", "1.21", "1.21.x", 2),
        ("1.22.3", "1.22.2-bookworm", "1.22.2", 2),
        ("1.22.3", "1.22.3", "1.22.3", 0),
        ("1.22", "1.22", "1.22.0", 0),
        ("1.22", "1.23", "1.23.1", 0),
        ("1.22.3", "1.22-alpine", "1.22.x", 0),
        ("1.22", "latest", "stable", 0),
        ("1.22", "${GO_VERSION}", "${{ inputs.go-version }}", 0),
        ("1.22", "1.21invalid", "1.21 || 1.22", 0),
        ("1.22", "1.21rc1", "^1.21", 0),
    ],
)
def test_tl105_compares_only_known_versions(
    make_repo, run_scan, minimum, docker_tag, ci_version, expected
):
    root = make_repo(
        {
            "go.mod": f"module example.com/demo\ngo {minimum}\n",
            "Dockerfile": f"FROM docker.io/library/golang:{docker_tag}\n",
            ".github/workflows/ci.yml": f"""
            jobs:
              test:
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: "{ci_version}"
            """,
        }
    )
    assert len(findings_for(run_scan(root), "TL105")) == expected


def test_tl105_resolves_go_matrix(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            ".github/workflows/ci.yml": """
            jobs:
              test:
                strategy:
                  matrix:
                    go: ["1.21", "1.22", "1.23"]
                    include:
                      - go: "1.20.14"
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: ${{ matrix.go }}
            """,
        }
    )
    findings = findings_for(run_scan(root), "TL105")
    assert len(findings) == 2
    assert {
        e.location.line
        for f in findings
        for e in f.evidence
        if e.location.path == ".github/workflows/ci.yml"
    } == {5, 7}


def test_tl105_skips_excluded_and_unresolved_matrix_versions(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            ".github/workflows/excluded.yml": """
            jobs:
              test:
                strategy:
                  matrix:
                    go: ["1.21", "1.22"]
                    exclude:
                      - go: "1.21"
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: ${{ matrix.go }}
            """,
            ".github/workflows/dynamic.yml": """
            jobs:
              test:
                strategy:
                  matrix: ${{ fromJSON(inputs.matrix) }}
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: ${{ matrix.go }}
            """,
        }
    )
    assert not findings_for(run_scan(root), "TL105")


def test_tl105_reports_remaining_matrix_versions_after_exclusions(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            ".github/workflows/ci.yml": """
            jobs:
              test:
                strategy:
                  matrix:
                    go: ["1.20", "1.21", "1.22"]
                    exclude:
                      - go: "1.20"
                    include:
                      - go: "1.19"
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: ${{ matrix.go }}
            """,
        }
    )
    findings = findings_for(run_scan(root), "TL105")
    assert len(findings) == 2
    assert any("1.21" in f.message for f in findings)
    assert any("1.19" in f.message for f in findings)
    assert not any("1.20" in f.message for f in findings)


def test_tl105_only_compares_official_golang_images(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            "Dockerfile.hub": "FROM docker.io/golang:1.21\n",
            "Dockerfile.custom": "FROM example.org/custom/golang:1.21\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL105")
    assert {e.location.path for e in f.evidence} == {"go.mod", "Dockerfile.hub"}


@pytest.mark.parametrize(
    "dockerfile",
    [
        "FROM golang:${GO_VERSION}\nARG GO_VERSION=1.21\n",
        "FROM golang:${GO_VERSION:-1.22}\nARG GO_VERSION=1.21\n",
        "FROM golang:1.22 AS first\nENV GO_VERSION=1.21\nFROM golang:${GO_VERSION}\n",
        "FROM golang:1.21@" + "sha256:" + "a" * 64 + "\n",
    ],
)
def test_tl105_does_not_infer_go_versions_from_stage_local_args_or_digests(
    make_repo, run_scan, dockerfile
):
    root = make_repo({"go.mod": "module example.com/demo\ngo 1.22\n", "Dockerfile": dockerfile})
    assert not findings_for(run_scan(root), "TL105")


def test_tl105_skips_ambiguous_matrix_include_values(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            ".github/workflows/ci.yml": """
            jobs:
              test:
                strategy:
                  matrix:
                    os: [ubuntu-latest]
                    include:
                      - go: "1.21"
                      - go: "1.22"
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: ${{ matrix.go }}
            """,
        }
    )
    assert not findings_for(run_scan(root), "TL105")


def test_tl105_handles_include_only_matrix(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            ".github/workflows/ci.yml": """
            jobs:
              test:
                strategy:
                  matrix:
                    include:
                      - go: "1.21"
                      - go: "1.22"
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: ${{ matrix.go }}
            """,
        }
    )
    (f,) = findings_for(run_scan(root), "TL105")
    assert "1.21" in f.message


def test_tl105_skips_multiline_version_ranges(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            ".github/workflows/ci.yml": """
            jobs:
              test:
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: |
                        1.21
                        || 1.22
            """,
        }
    )
    assert not findings_for(run_scan(root), "TL105")


def test_tl105_distinguishes_named_stages_and_jobs(make_repo, run_scan):
    root = make_repo(
        {
            "go.mod": "module example.com/demo\ngo 1.22\n",
            "Dockerfile": "FROM golang:1.21 AS build\nFROM golang:1.21 AS test\n",
            ".github/workflows/ci.yml": """
            jobs:
              build:
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: "1.21"
              test:
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version: "1.21"
            """,
        }
    )
    findings = findings_for(run_scan(root), "TL105")
    assert len(findings) == 4
    assert {
        (e.location.path, e.location.line)
        for f in findings
        for e in f.evidence
        if e.location.path != "go.mod"
    } == {
        ("Dockerfile", 1),
        ("Dockerfile", 2),
        (".github/workflows/ci.yml", 6),
        (".github/workflows/ci.yml", 11),
    }


@pytest.mark.parametrize(
    "files",
    [
        {},
        {"submodule/go.mod": "module example.com/submodule\ngo 1.22\n"},
        {"go.mod": "module example.com/demo\n// go 1.22\ntoolchain go1.22.0\n"},
        {"go.mod": "module example.com/demo\ngo 1.22oops\n"},
        {"go.mod": "module example.com/demo\ngo 1.22\ngo 1.23\n"},
        {"go.mod": "module example.com/demo\ngo 1.22\n", ".gitignore": "go.mod\n"},
    ],
)
def test_tl105_requires_root_go_directive(make_repo, run_scan, files):
    root = make_repo({**files, "Dockerfile": "FROM golang:1.21\n"})
    assert not findings_for(run_scan(root), "TL105")


# ------------------------------------------------------------------ commands


def test_tr201_missing_npm_script_with_suggestion(make_repo, run_scan):
    root = make_repo(
        {
            "package.json": '{"name": "x", "scripts": {"lint": "eslint .", "test": "jest"}}',
            "README.md": "# X\n\n```bash\nnpm install\nnpm run lnt\nnpm test\n```\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL201")
    assert "lnt" in f.message
    assert f.fix.edits[0].old == "lnt" and f.fix.edits[0].new == "lint"


def test_tr201_cd_into_subpackage(make_repo, run_scan):
    root = make_repo(
        {
            "web/package.json": '{"name": "web", "scripts": {"dev": "vite"}}',
            "README.md": "# X\n\n```bash\ncd web\nnpm run dev\n```\n",
        }
    )
    result = run_scan(root)
    assert "TL201" not in rule_ids(result) and "TL203" not in rule_ids(result)


def test_tr202_missing_make_target(make_repo, run_scan):
    root = make_repo(
        {"Makefile": "test:\n\tpytest\n", "README.md": "```sh\nmake test\nmake docs\n```\n"}
    )
    (f,) = findings_for(run_scan(root), "TL202")
    assert "docs" in f.message


def test_make_define_body_does_not_create_command_findings(make_repo, run_scan):
    root = make_repo(
        {
            "Makefile": "define BROWSER_PYSCRIPT\n"
            'webbrowser.open("file://" + "index.html")\n'
            "fake:\n\tpython nonexistent.py\nendef\ndocs:\n\techo ok\n",
            "README.md": "```sh\nmake docs\n```\n",
        }
    )
    assert not findings_for(run_scan(root), "TL202")
    assert not findings_for(run_scan(root), "TL203")


def test_make_define_body_does_not_satisfy_documented_target(make_repo, run_scan):
    root = make_repo(
        {
            "Makefile": "define CONTENT\nfake:\nendef\ndocs:\n\tpython missing.py\n",
            "README.md": "```sh\nmake fake\n```\n",
        }
    )
    result = run_scan(root)
    (missing_target,) = findings_for(result, "TL202")
    assert "fake" in missing_target.message
    (missing_script,) = findings_for(result, "TL203")
    assert "missing.py" in missing_script.message


def test_make_recipe_after_define_is_still_checked(make_repo, run_scan):
    root = make_repo({"Makefile": "docs:\ndefine CONTENT\n\tvalue\nendef\n\tpython missing.py\n"})
    (missing_script,) = findings_for(run_scan(root), "TL203")
    assert "missing.py" in missing_script.message


def test_tr203_missing_script_and_close_match(make_repo, run_scan):
    root = make_repo({"scripts/seed.py": "", "README.md": "```bash\npython scripts/sed.py\n```\n"})
    (f,) = findings_for(run_scan(root), "TL203")
    assert "scripts/seed.py" in f.fix.summary


@pytest.mark.parametrize(
    "command",
    [
        "test -f scripts/setup.sh && bash scripts/setup.sh || true",
        "[ -f scripts/setup.sh ] && bash scripts/setup.sh",
        "[[ -e 'scripts/setup demo.sh' ]] && bash 'scripts/setup demo.sh'",
        "test -d optional && cd optional",
        "test -f scripts/setup.sh && echo preparing && bash scripts/setup.sh",
        "test -f scripts/setup.sh && \\\n  bash scripts/setup.sh",
    ],
)
def test_tl203_guarded_ci_path_is_unverified(make_repo, run_scan, command):
    root = make_repo(
        {
            ".github/workflows/test.yml": (
                "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - run: |\n"
                + "".join(f"          {line}\n" for line in command.splitlines())
            ),
        }
    )
    assert findings_for(run_scan(root), "TL203") == []


@pytest.mark.parametrize(
    "command",
    [
        "bash scripts/setup.sh",
        "test -f scripts/other.sh && bash scripts/setup.sh",
        "test -f scripts/setup.sh || bash scripts/setup.sh",
        "echo fallback || test -f scripts/setup.sh && bash scripts/setup.sh",
        "test -f scripts/setup.sh; bash scripts/setup.sh",
        "test -f scripts/setup.sh\nbash scripts/setup.sh",
        "! test -f scripts/setup.sh && bash scripts/setup.sh",
        "test -f scripts/setup.sh && cd sub && bash scripts/setup.sh",
    ],
)
def test_tl203_guard_does_not_hide_unrelated_missing_path(make_repo, run_scan, command):
    root = make_repo({"README.md": f"```bash\n{command}\n```\n", "sub/file.txt": ""})
    (missing,) = findings_for(run_scan(root), "TL203")
    assert "scripts/setup.sh" in missing.message


def test_tl203_gitlab_inherited_script_cites_template(make_repo, run_scan):
    root = make_repo(
        {
            ".gitlab-ci.yml": (
                ".base:\n  script:\n    - echo ready\n\n    - bash scripts/missing.sh\n"
                "build:\n  extends: .base\n"
            )
        }
    )
    (missing,) = findings_for(run_scan(root), "TL203")
    assert "scripts/missing.sh" in missing.message
    assert any(
        e.location.path == ".gitlab-ci.yml" and e.location.line == 5 for e in missing.evidence
    )


def test_gitlab_inherited_before_script_and_after_script_shell_state(make_repo, run_scan):
    root = make_repo(
        {
            ".gitlab-ci.yml": (
                "default:\n"
                "  before_script:\n"
                "    - cd app\n"
                "build:\n"
                "  script:\n"
                "    - python run.py\n"
                "  after_script:\n"
                '    - ""\n'
                "    - python cleanup.py\n"
                "    - cd app\n"
                "    - python run.py\n"
            ),
            "app/run.py": "pass\n",
            "cleanup.py": "pass\n",
        }
    )
    assert not findings_for(run_scan(root), "TL203")


def test_gitlab_missing_template_does_not_assume_root_cwd(make_repo, run_scan):
    root = make_repo(
        {
            ".gitlab-ci.yml": (
                "include: [external.yml]\n"
                "unresolved:\n  extends: .external\n  script: python run.py\n"
                "explicit:\n  extends: .external\n  before_script: []\n"
                "  script: python run.py\n"
            ),
            "app/run.py": "pass\n",
        }
    )
    (missing,) = findings_for(run_scan(root), "TL203")
    assert missing.primary.line == 8


def test_gitlab_expansion_limit_is_reported_as_scan_note(make_repo, run_scan, monkeypatch):
    from truthlint.parsers import ci

    monkeypatch.setattr(ci, "_GITLAB_MAX_SCRIPT_CHARS", 8)
    root = make_repo({".gitlab-ci.yml": "job:\n  script: echo a-long-command\n"})
    result = run_scan(root)
    assert any(
        note.path == ".gitlab-ci.yml" and "expansion limit" in note.message for note in result.notes
    )


def test_tl203_guarded_documented_command_is_unverified(make_repo, run_scan):
    root = make_repo(
        {
            "README.md": (
                "# Setup\n\n```bash\ntest -f scripts/setup.sh && bash scripts/setup.sh\n```\n"
            ),
        }
    )
    result = run_scan(root)
    assert findings_for(result, "TL203") == []
    (step,) = [step for step in result.onboarding.steps if step.command == "bash scripts/setup.sh"]
    assert step.status == "unverified"


def test_commands_created_by_earlier_steps_are_not_missing(make_repo, run_scan):
    root = make_repo(
        {
            ".env.example": "A=1\n",
            "README.md": "```bash\npython -m venv .venv\nsource .venv/bin/activate\ncp .env.example .env\ncat .env\n```\n",
        }
    )
    result = run_scan(root)
    assert not [f for f in result.findings if f.rule_id.startswith("TL2")]


def test_tl204_documented_project_cli_is_missing(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": '[project]\nname = "demo"\nversion = "1.0"\n',
            "README.md": "```bash\ndemo --help\n```\n",
        }
    )
    (missing,) = findings_for(run_scan(root), "TL204")
    assert missing.evidence[0].location.path == "README.md"
    assert missing.evidence[0].location.line == 2


def test_tl204_documented_project_cli_is_declared(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": (
                '[project]\nname = "demo"\nversion = "1.0"\n[project.scripts]\ndemo = "demo:main"\n'
            ),
            "README.md": "```bash\ndemo --help\n```\n",
        }
    )
    assert findings_for(run_scan(root), "TL204") == []


def test_tl204_ignores_project_cli_in_ci(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": '[project]\nname = "demo"\nversion = "1.0"\n',
            ".github/workflows/test.yml": (
                "on: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n"
                "    steps:\n      - run: demo --help\n"
            ),
        }
    )
    assert findings_for(run_scan(root), "TL204") == []


def test_tr205_compose_service(make_repo, run_scan):
    root = make_repo(
        {
            "compose.yaml": "services:\n  web:\n    image: nginx\n  db:\n    image: postgres\n",
            "README.md": "```bash\ndocker compose up web worker\n```\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL205")
    assert "worker" in f.message


def test_tr206_undefined_extra(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": PYPROJECT,
            "demo.py": "import requests\n",
            "README.md": "```bash\npip install -e '.[dev]'\npip install '.[test]'\n```\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL206")
    assert "[dev]" in f.message


def test_tr207_wrong_package_manager(make_repo, run_scan):
    root = make_repo(
        {
            "package.json": '{"name":"x"}',
            "yarn.lock": "",
            "README.md": "Install with yarn.\n\n```bash\nnpm install\n```\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL207")
    assert f.fix.edits[0].new == "yarn install"


def test_tr208_poetry_not_configured(make_repo, run_scan):
    root = make_repo(
        {
            "requirements.txt": "flask\n",
            "app.py": "import flask\n",
            "README.md": "```bash\npoetry install\n```\n",
        }
    )
    assert "TL208" in rule_ids(run_scan(root))


@pytest.mark.parametrize("directory", ["", "package/"])
@pytest.mark.parametrize(
    ("config_name", "config_text"),
    [
        ("tox.ini", "[tox]\nenvlist = py312\n"),
        ("tox.toml", 'env_list = ["py312"]\n'),
        ("pyproject.toml", '[tool.tox]\nenv_list = ["py312"]\n'),
        ("setup.cfg", "[tox:tox]\nenvlist = py312\n"),
    ],
)
def test_tr208_recognizes_tox_configuration(
    make_repo, run_scan, directory, config_name, config_text
):
    command = "cd package\ntox -e py312" if directory else "tox -e py312"
    root = make_repo(
        {
            directory + config_name: config_text,
            "README.md": f"```bash\n{command}\n```\n",
        }
    )

    assert findings_for(run_scan(root), "TL208") == []


@pytest.mark.parametrize("files", [{}, {"other/tox.toml": 'env_list = ["py312"]\n'}])
def test_tr208_reports_missing_tox_configuration(make_repo, run_scan, files):
    root = make_repo({**files, "README.md": "```bash\ntox -e py312\n```\n"})

    (finding,) = findings_for(run_scan(root), "TL208")
    assert "`tox`" in finding.message
    assert {e.location.path for e in finding.evidence} == {"README.md"}


def test_ci_working_directory_and_scripts(make_repo, run_scan):
    root = make_repo(
        {
            "package.json": '{"name": "x", "scripts": {"build": "tsc"}}',
            ".github/workflows/ci.yml": """
            on: push
            jobs:
              a:
                runs-on: ubuntu-latest
                steps:
                  - run: npm run build
                  - run: npm run e2e
                  - uses: ./.github/actions/setup
              b:
                runs-on: ubuntu-latest
                defaults:
                  run:
                    working-directory: frontend
                steps:
                  - run: npm test
            """,
        }
    )
    result = run_scan(root)
    assert any("e2e" in f.message for f in findings_for(result, "TL201"))
    assert len(findings_for(result, "TL701")) == 2


def test_npm_script_references_missing_file(make_repo, run_scan):
    root = make_repo(
        {
            "package.json": '{"name":"x","scripts":{"seed":"node scripts/seed.js","build":"tsc && node dist/post.js"}}'
        }
    )
    found = findings_for(run_scan(root), "TL203")
    assert len(found) == 1 and "scripts/seed.js" in found[0].message  # dist/ is build output


# ------------------------------------------------------------------ docs


def test_tr301_links_and_anchors(make_repo, run_scan):
    root = make_repo(
        {
            "docs/guide.md": "# Guide\n\n## Setup\n",
            "README.md": "# X\n\n[ok](docs/guide.md#setup) [bad](docs/Guide.md) [anchor](#nope) [x](docs/guide.md#missing) [web](https://example.com)\n",
        }
    )
    found = findings_for(run_scan(root), "TL301")
    msgs = " ".join(f.message for f in found)
    assert "docs/Guide.md" in msgs and "#nope" in msgs and "#missing" in msgs
    assert len(found) == 3
    case_fix = next(f for f in found if "Guide.md" in f.message)
    assert case_fix.fix.edits and "docs/guide.md" in case_fix.fix.edits[0].new


def test_tr302_paths_and_tr303_tree(make_repo, run_scan):
    root = make_repo(
        {
            "src/app/main.py": "",
            "src/app/util.py": "",
            "tests/test_x.py": "",
            "README.md": (
                "Edit `src/app/config.py` and `src/app/main.py`. Owner `octocat/hello` uses `application/json`.\n\n"
                "```\nproject/\n├── src/\n│   └── app/\n│       ├── main.py\n│       ├── util.py\n│       └── routes.py\n└── tests/\n    └── test_x.py\n```\n"
            ),
        }
    )
    result = run_scan(root)
    (p,) = findings_for(result, "TL302")
    assert "src/app/config.py" in p.message
    (t,) = findings_for(result, "TL303")
    assert "src/app/routes.py" in t.message


# ------------------------------------------------------------------ env


def test_tr401_and_tr402(make_repo, run_scan):
    root = make_repo(
        {
            ".env.example": "DATABASE_URL=\nUNUSED_THING=\n# OPTIONAL_FLAG=1\n",
            "app.py": "import os\nDB = os.environ['DATABASE_URL']\nKEY = os.environ['API_KEY']\nFLAG = os.getenv('OPTIONAL_FLAG')\nHOME = os.getenv('HOME')\n",
        }
    )
    result = run_scan(root)
    (missing,) = findings_for(result, "TL401")
    assert "API_KEY" in missing.message and missing.confidence == Confidence.HIGH
    assert missing.fix.edits[0].kind == "append"
    (unused,) = findings_for(result, "TL402")
    assert "UNUSED_THING" in unused.message


def test_tr403_no_example(make_repo, run_scan):
    root = make_repo(
        {
            "index.js": "const a = process.env.API_TOKEN;\nconst b = process.env.SERVICE_URL;\n",
            "package.json": '{"name":"x"}',
        }
    )
    (f,) = findings_for(run_scan(root), "TL403")
    assert f.fix.edits[0].kind == "create"


def test_env_used_only_in_compose_is_documented(make_repo, run_scan):
    root = make_repo(
        {
            ".env.example": "TOKEN=\n",
            "docker-compose.yml": "services:\n  a:\n    image: x\n    environment:\n      TOKEN: ${TOKEN}\n",
        }
    )
    assert "TL402" not in rule_ids(run_scan(root))


# ------------------------------------------------------------------ deps


def test_tr502_undeclared_and_guarded_imports(make_repo, run_scan):
    root = make_repo(
        {
            "requirements.txt": "requests\nPyYAML\n",
            "pkg/__init__.py": "",
            "pkg/core.py": "import requests, yaml, json\nimport pkg.core\nimport numpy\ntry:\n    import orjson\nexcept ImportError:\n    orjson = None\n",
            "tests/test_core.py": "import pytest\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL502")
    assert "numpy" in f.message


def test_tr501_unused_with_mapping(make_repo, run_scan):
    root = make_repo(
        {
            "requirements.txt": "beautifulsoup4\nPillow\nrequests\ngunicorn\npsycopg2-binary\n",
            "app.py": "from bs4 import BeautifulSoup\nfrom PIL import Image\n",
        }
    )
    (f,) = findings_for(run_scan(root), "TL501")
    assert "requests" in f.message  # gunicorn/psycopg2 are tools/drivers, not imports


def test_tr505_dev_only_import(make_repo, run_scan):
    root = make_repo({"pyproject.toml": PYPROJECT, "demo.py": "import requests\nimport pytest\n"})
    assert "TL505" in rule_ids(run_scan(root))


def test_js_dependencies(make_repo, run_scan):
    root = make_repo(
        {
            "package.json": '{"name":"x","main":"src/a.js","dependencies":{"express":"4","lodash":"4","pg":"8"},"devDependencies":{"jest":"29"}}',
            "src/a.js": "const express = require('express');\nimport fs from 'node:fs';\nimport path from 'path';\nimport axios from 'axios';\nimport local from './local';\nimport alias from '@/thing';\n",
            "src/a.test.js": "const jest = require('jest');\n",
        }
    )
    result = run_scan(root)
    (undeclared,) = findings_for(result, "TL504")
    assert "axios" in undeclared.message
    (unused,) = findings_for(result, "TL503")
    assert "lodash" in unused.message  # pg is a driver loaded by name


# ------------------------------------------------------------------ containers


def test_docker_checks(make_repo, run_scan):
    root = make_repo(
        {
            "requirements.txt": "flask==3.0.0\n",
            "app/__init__.py": "",
            "app/main.py": "import flask\n",
            ".dockerignore": "secrets/\n",
            "secrets/key.pem": "x",
            "Dockerfile": 'FROM python:3.12\nCOPY requirements.txt .\nRUN pip install -r requirements.txt && pip install flask==2.0.0\nCOPY config.yaml .\nCOPY secrets/ /secrets\nCOPY . .\nCMD ["python", "-m", "app.server"]\n',
        }
    )
    result = run_scan(root)
    msgs = " ".join(f.message for f in findings_for(result, "TL601"))
    assert "config.yaml" in msgs and ".dockerignore" in msgs
    assert "TL602" in rule_ids(result)
    (cmd,) = findings_for(result, "TL604")
    assert "app.server" in cmd.message


def test_compose_references(make_repo, run_scan):
    root = make_repo(
        {
            "docker-compose.yml": "services:\n  api:\n    build: ./api\n    env_file: config.env\n    depends_on: [cache]\n",
        }
    )
    result = run_scan(root)
    assert len(findings_for(result, "TL605")) == 3


# ------------------------------------------------------------------ build


def test_entry_points_and_manifest_files(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": '[project]\nname="t"\nreadme="README.rst"\nrequires-python=">=3.10"\ndependencies=[]\n[project.scripts]\nt = "t.cli:main"\nu = "t.gone:main"\n',
            "t/__init__.py": "",
            "t/cli.py": "def run():\n    pass\n",
        }
    )
    result = run_scan(root)
    msgs = [f.message for f in findings_for(result, "TL801")]
    assert any("no top-level `main`" in m for m in msgs) and any("t.gone" in m for m in msgs)
    assert "TL802" in rule_ids(result)


def test_malformed_files_are_findings_not_crashes(make_repo, run_scan):
    root = make_repo(
        {
            "pyproject.toml": "[project\nname=",
            "package.json": "{not json",
            ".github/workflows/x.yml": "jobs: [unclosed",
        }
    )
    result = run_scan(root)
    assert len(findings_for(result, "TL001")) == 3
    assert all(f.severity == Severity.CRITICAL for f in findings_for(result, "TL001"))


# ------------------------------------------------------------------ onboarding & suppression


def test_onboarding_missing_setup_and_prereqs(make_repo, run_scan):
    root = make_repo(
        {"package.json": '{"name":"x"}', "pnpm-lock.yaml": "", "README.md": "# X\n\nA library.\n"}
    )
    result = run_scan(root)
    assert "TL901" in rule_ids(result) and "TL902" in rule_ids(result)
    assert result.onboarding.score < 60


def test_inline_suppression(make_repo, run_scan):
    root = make_repo(
        {
            "Makefile": "a:\n\ttrue\n",
            "README.md": "```bash\nmake docs  # truthlint-ignore TL202\nmake other\n```\n",
        }
    )
    result = run_scan(root)
    assert [f.message for f in findings_for(result, "TL202")] == [
        m for m in [f.message for f in findings_for(result, "TL202")] if "other" in m
    ]
    assert result.suppressed == 1


def test_deep_only_rules_hidden_by_default(make_repo, run_scan):
    root = make_repo({".env.example": "NOPE=\n", "app.py": "x = 1\n"})
    assert "TL402" not in rule_ids(run_scan(root, deep=False))
    assert "TL402" in rule_ids(run_scan(root, deep=True))


def test_config_disable_and_exclude(make_repo, run_scan):
    root = make_repo(
        {
            ".truthlint.toml": 'disable = ["TL202"]\nexclude = ["legacy/**"]\n',
            "Makefile": "a:\n\ttrue\n",
            "README.md": "```bash\nmake nope\n```\n",
            "legacy/README.md": "[x](missing.md)\n",
        }
    )
    result = run_scan(root)
    assert "TL202" not in rule_ids(result) and "TL301" not in rule_ids(result)


def test_finding_ids_are_stable(make_repo, run_scan):
    root = make_repo({"Makefile": "a:\n\ttrue\n", "README.md": "```bash\nmake nope\n```\n"})
    assert [f.id for f in run_scan(root).findings] == [f.id for f in run_scan(root).findings]


def test_tr301_underscore_myst_attr_and_readme_anchors(make_repo, run_scan):
    root = make_repo(
        {
            "README.md": "# Demo\n\nSee [the option](#the-send_pii-option).\n\n## The `send_pii` option\n",
            "docs/guide.md": (
                "# Guide\n\n"
                "See [below](#my-label) and [top](#readme).\n\n"
                "(my-label)=\n"
                "## Some section {#custom-id}\n"
                "Link to [custom](#custom-id).\n"
            ),
        }
    )
    assert findings_for(run_scan(root, deep=True), "TL301") == []


def test_tr203_make_placeholder_variables(make_repo, run_scan):
    root = make_repo(
        {
            "Makefile": (
                "BUILDDIR = _build\n"
                "pdf:\n\tmake -C $(BUILDDIR)/latex all-pdf\n"
                "help:\n\tmake -f $(MAKEFILE_LIST) all\n"
                "all:\n\ttrue\n"
            ),
        }
    )
    found = run_scan(root).findings
    assert findings_for(run_scan(root), "TL203") == []
    assert all("PLACEHOLDER" not in f.message for f in found)


def test_bun_ci_and_compose_override(make_repo, run_scan):
    root = make_repo(
        {
            "package.json": '{"name":"x","scripts":{"dev":"vite"}}',
            "compose.yaml": "services:\n  web:\n    image: nginx\n",
            "compose.override.yaml": "services:\n  playwright:\n    image: mcr.microsoft.com/playwright\n",
            "README.md": "# X\n\n```bash\nbun ci\ndocker compose run playwright\n```\n",
        }
    )
    result = run_scan(root)
    assert findings_for(result, "TL201") == []
    assert findings_for(result, "TL205") == []
