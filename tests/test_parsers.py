import pytest

from truthlint.ignore import IgnoreMatcher, parse_rules
from truthlint.parsers.ci import parse_gitlab_ci
from truthlint.parsers.dockerfile import image_tag, parse_dockerfile
from truthlint.parsers.makefile import parse_makefile
from truthlint.parsers.markdown import parse_markdown, slugify
from truthlint.parsers.python_meta import parse_requirement_string, parse_requirements_file
from truthlint.parsers.shell import commands_from_block, split_commands
from truthlint.parsers.source import analyze_js, analyze_python, js_package_name

# ------------------------------------------------------------------ GitLab CI


def test_gitlab_extends_keeps_source_lines_and_job_names():
    cfg = parse_gitlab_ci(
        """\
default:
  before_script: echo prepare
.base:
  image: python:3.11
  script:
    - echo build
    # keep exact source lines
    - |
      echo test
.child:
  extends: .base
  after_script: [echo finish, echo done]
build:
  extends: .child
""",
        ".gitlab-ci.yml",
    )
    assert [(s.job, s.run, s.run_line) for s in cfg.steps] == [
        ("build", "echo prepare", 2),
        ("build", "echo build", 6),
        ("build", "echo test\n", 9),
        ("build", "echo finish", 12),
        ("build", "echo done", 12),
    ]
    assert [(r.raw, r.line) for r in cfg.runtime_claims] == [("3.11", 4)]


def test_gitlab_overrides_replace_scripts_and_respect_inherit():
    cfg = parse_gitlab_ci(
        """\
default:
  before_script: echo prepare
  after_script: echo cleanup
.first:
  script: echo first
  before_script: echo setup
.last:
  script: echo last
test:
  extends: [.first, .last]
  after_script: []
lint:
  extends: .first
  before_script: null
  script: echo local
  inherit: {default: false}
check:
  inherit: {default: [after_script]}
  script: echo check
""",
        ".gitlab-ci.yml",
    )
    assert [(s.job, s.run) for s in cfg.steps] == [
        ("test", "echo setup"),
        ("test", "echo last"),
        ("lint", "echo local"),
        ("check", "echo check"),
        ("check", "echo cleanup"),
    ]


def test_gitlab_ignores_unused_templates_and_non_jobs():
    cfg = parse_gitlab_ci(
        "default: {before_script: echo setup}\n.unused: {script: echo skip}\n"
        "variables: {script: unused}\nworkflow: {name: Example}\n",
        ".gitlab-ci.yml",
    )
    assert cfg.steps == []


def test_gitlab_cycle_and_missing_parent_keep_local_script():
    cfg = parse_gitlab_ci(
        ".a: {extends: .b}\n.b: {extends: .a}\ntest:\n"
        "  extends: [.a, .external]\n  script: echo here\n",
        ".gitlab-ci.yml",
    )
    assert [(s.job, s.run) for s in cfg.steps] == [("test", "echo here")]


def test_gitlab_unresolved_parents_do_not_imply_default_scripts():
    cfg = parse_gitlab_ci(
        "default:\n  before_script: echo default\n"
        ".a:\n  extends: .b\n  script: echo a\n"
        ".b:\n  extends: .a\n  script: echo b\n"
        "cycle:\n  extends: .a\n  script: echo cycle\n"
        "external:\n  extends: .from-include\n  script: echo external\n"
        "regular:\n  script: echo regular\n",
        ".gitlab-ci.yml",
    )
    assert [(s.job, s.run) for s in cfg.steps] == [
        ("cycle", "echo cycle"),
        ("external", "echo external"),
        ("regular", "echo default"),
        ("regular", "echo regular"),
    ]


def test_gitlab_nested_script_aliases_keep_original_lines():
    cfg = parse_gitlab_ci(
        ".template:\n"
        "  script: &commands\n"
        "    - echo first\n"
        "    # comment\n"
        "    - |\n"
        "      echo second\n"
        ".parent:\n"
        "  script:\n"
        "    - *commands\n"
        "    - echo third\n"
        "job:\n"
        "  extends: .parent\n",
        ".gitlab-ci.yml",
    )
    assert [(s.job, s.run, s.run_line) for s in cfg.steps] == [
        ("job", "echo first", 3),
        ("job", "echo second\n", 6),
        ("job", "echo third", 10),
    ]


def test_gitlab_inheritance_depth_limit():
    templates = ".parent0:\n  script: echo inherited\n"
    templates += "".join(f".parent{i}:\n  extends: .parent{i - 1}\n" for i in range(1, 12))
    cfg = parse_gitlab_ci(
        templates + "valid:\n  extends: .parent10\n" + "too-deep:\n  extends: .parent11\n",
        ".gitlab-ci.yml",
    )
    assert [(s.job, s.run) for s in cfg.steps] == [("valid", "echo inherited")]


def test_gitlab_expansion_budget_limits_aliased_jobs(monkeypatch):
    from truthlint.parsers import ci

    monkeypatch.setattr(ci, "_GITLAB_MAX_ITEMS", 12, raising=False)
    text = ".template:\n  script: [echo first, echo second, echo third]\n"
    text += "".join(f"job{i}:\n  extends: .template\n" for i in range(20))
    cfg = parse_gitlab_ci(text, ".gitlab-ci.yml")
    assert len(cfg.steps) < 12
    assert cfg.error and "expansion limit" in cfg.error


def test_gitlab_expansion_budget_limits_repeated_command_text(monkeypatch):
    from truthlint.parsers import ci

    monkeypatch.setattr(ci, "_GITLAB_MAX_SCRIPT_CHARS", 20, raising=False)
    cfg = parse_gitlab_ci(
        ".template:\n  script: echo a-very-long-command\njob:\n  extends: .template\n",
        ".gitlab-ci.yml",
    )
    assert cfg.steps == []
    assert cfg.error and "expansion limit" in cfg.error


# ------------------------------------------------------------------ ignore


def test_gitignore_semantics():
    m = IgnoreMatcher(parse_rules("node_modules/\n*.log\n!keep.log\n/build\ndocs/**/*.tmp\n"))
    assert m.is_ignored("node_modules", True)
    assert m.is_ignored("a/node_modules/x.js")  # inside an ignored dir
    assert not m.is_ignored("node_modules")  # dir-only rule, file of same name
    assert m.is_ignored("x/y/debug.log")
    assert not m.is_ignored("keep.log")
    assert m.is_ignored("build", True)
    assert not m.is_ignored("src/build", True)  # anchored
    assert m.is_ignored("docs/a/b/c.tmp")


def test_nested_gitignore_base():
    m = IgnoreMatcher(parse_rules("*.gen.py\n", base="pkg"))
    assert m.is_ignored("pkg/a.gen.py")
    assert not m.is_ignored("other/a.gen.py")


# ------------------------------------------------------------------ markdown


def test_markdown_structure():
    doc = parse_markdown(
        "---\ntitle: x\n---\n# Title\n\nSee [guide](docs/guide.md) and `src/app.py`.\n\n## Install\n\n```bash\npip install .\n```\n\n## Install\n",
        "README.md",
    )
    assert [h.slug for h in doc.headings] == ["title", "install", "install-1"]
    assert doc.links[0].target == "docs/guide.md"
    assert doc.inline_code[0].text == "src/app.py"
    block = doc.code_blocks[0]
    assert block.lang == "bash" and block.lines == ["pip install ."]
    assert block.start_line == 11
    assert block.heading == "Install"


def test_links_inside_code_are_ignored():
    doc = parse_markdown("```md\n[x](missing.md)\n```\n`[y](also.md)`\n", "a.md")
    assert doc.links == []


def test_slugify_matches_github():
    assert slugify("Getting Started!") == "getting-started"
    assert slugify("API `v2` — Reference") == "api-v2--reference"
    assert (
        slugify("Migrating from `send_default_pii` to `data_collection`")
        == "migrating-from-send_default_pii-to-data_collection"
    )
    assert slugify("The `send_pii` option") == "the-send_pii-option"
    assert slugify("_italic_ and __bold__") == "italic-and-bold"
    assert slugify("`__init__`") == "__init__"


# ------------------------------------------------------------------ shell


def test_split_commands():
    assert split_commands("cd app && npm ci && npm run build") == [
        ["cd", "app"],
        ["npm", "ci"],
        ["npm", "run", "build"],
    ]
    assert split_commands("FOO=1 sudo -E make test > out.log 2>&1") == [["make", "test"]]
    assert split_commands("echo 'unterminated") == []


def test_commands_from_block_prompts_and_output():
    lines = [
        "$ pip install -e '.[dev]'",
        "Successfully installed foo",
        "$ make test \\",
        "    VERBOSE=1",
    ]
    cmds = commands_from_block(lines, 10, "console")
    assert [c.argv for c in cmds] == [
        ["pip", "install", "-e", ".[dev]"],
        ["make", "test", "VERBOSE=1"],
    ]
    assert cmds[1].line == 12


def test_untyped_blocks_require_known_command():
    cmds = commands_from_block(["Hello world", "npm test"], 1, "")
    assert [c.argv for c in cmds] == [["npm", "test"]]
    assert commands_from_block(["SELECT 1;"], 1, "sql") == []


def test_placeholders_are_masked():
    (argv,) = split_commands("git clone https://github.com/<you>/repo.git")
    assert "<you>" not in " ".join(argv)


def test_backtick_substitution_is_masked():
    (argv,) = split_commands("VAR=`date +%m/%d` make")
    assert argv == ["make"]
    (argv,) = split_commands("echo `uname -m`")
    assert "`" not in " ".join(argv)
    (argv,) = split_commands('echo "Updated `date +%m/%d`"')
    assert "`" not in " ".join(argv)


# ------------------------------------------------------------------ manifests


def test_requirements_parsing():
    reqs, includes = parse_requirements_file(
        "-r base.txt\nDjango==4.2 ; python_version>'3.8'\nuvicorn[standard]>=0.29\n# comment\n-e git+https://x/y.git#egg=mylib\n",
        "requirements.txt",
    )
    assert includes == ["base.txt"]
    assert [(r.name, r.pinned) for r in reqs] == [
        ("Django", "4.2"),
        ("uvicorn", None),
        ("mylib", None),
    ]
    assert reqs[1].extras == ["standard"]
    assert parse_requirement_string("pkg @ https://x/pkg.whl", "p", 1, "main").name == "pkg"


def test_dockerfile_args_and_stages():
    df = parse_dockerfile(
        "ARG PY=3.11\nFROM python:${PY}-slim AS base\nRUN apt-get update \\\n  && apt-get install -y curl\nCOPY . .\n",
        "Dockerfile",
    )
    assert df.resolve(df.stages[0].image) == "python:3.11-slim"
    assert df.stages[0].alias == "base"
    run = df.of("RUN")[0]
    assert run.line == 3 and "apt-get install" in run.args
    assert image_tag("ghcr.io/org/node:20-alpine") == ("node", "20-alpine")


def test_makefile_targets():
    mk = parse_makefile(
        ".PHONY: test\nVAR := 1\ntest: build\n\tpytest\nbuild:\n\t@python setup.py\n%.o: %.c\n\tcc $<\n",
        "Makefile",
    )
    assert set(mk.targets) == {"test", "build"}
    assert mk.has_pattern_rules
    assert mk.defines("missing") is None  # pattern rules make it undecidable
    assert [r.text for r in mk.recipes][:2] == ["pytest", "python setup.py"]


@pytest.mark.parametrize(
    "directive",
    ["define", "override define", "export define", "override export define", "private define"],
)
def test_makefile_define_body_is_not_structure(directive):
    mk = parse_makefile(
        f"{directive} BROWSER_PYSCRIPT :=\n"
        "import webbrowser\n"
        'webbrowser.open("file://" + "index.html")\n'
        "fake: missing\n"
        "\tpython nonexistent.py\n"
        ".PHONY: fake\n"
        "%.o: %.c\n"
        "$(generated): missing\n"
        "include absent.mk\n"
        "endef # end variable\n"
        "docs: source\n"
        "\t@echo ok\n",
        "Makefile",
    )
    assert mk.targets == {"docs": 11}
    assert mk.prerequisites == {"docs": [("source", 11)]}
    assert [(r.target, r.text, r.line) for r in mk.recipes] == [("docs", "echo ok", 12)]
    assert mk.phony == set()
    assert mk.includes == []
    assert not mk.has_pattern_rules
    assert not mk.has_dynamic_targets


def test_makefile_nested_define_and_recipe_directive_text():
    mk = parse_makefile(
        "before:\n"
        "\techo before\n"
        "  define OUTER\n"
        "# endef\n"
        "define INNER +=\n"
        "inner: missing\n"
        "endef\n"
        "\tendef\n"
        "\tdefine not_a_directive\n"
        "still_hidden: missing\n"
        "endef\n"
        "after:\n"
        "\tdefine shell_text\n"
        "\tendef\n",
        "Makefile",
    )
    assert mk.targets == {"before": 1, "after": 12}
    assert [(r.target, r.text, r.line) for r in mk.recipes] == [
        ("before", "echo before", 2),
        ("after", "define shell_text", 13),
        ("after", "endef", 14),
    ]


@pytest.mark.parametrize("body", ["override define TEXT", "endef#literal"])
def test_makefile_define_body_directives_require_exact_keywords(body):
    mk = parse_makefile(
        f"define OUTER\n{body}\nhidden: missing\nendef\nreal:\n\techo ok\n",
        "Makefile",
    )
    assert mk.targets == {"real": 5}
    assert [(r.target, r.text, r.line) for r in mk.recipes] == [("real", "echo ok", 6)]


def test_makefile_recipe_after_define_keeps_its_target():
    mk = parse_makefile(
        "docs:\ndefine CONTENT\n\tvalue\nendef\n\tpython missing.py\n",
        "Makefile",
    )
    assert mk.targets == {"docs": 1}
    assert [(r.target, r.text, r.line) for r in mk.recipes] == [("docs", "python missing.py", 5)]


def test_makefile_define_continuation_and_keyword_assignments():
    mk = parse_makefile(
        "define := not a directive\n"
        "endef := not a directive\n"
        "# define COMMENTED\n"
        "export define \\\n"
        "  CONTENT\n"
        "hidden: missing\n"
        "endef\n"
        "real: first \\\n"
        "  second\n"
        "\techo ok\n",
        "Makefile",
    )
    assert mk.targets == {"real": 8}
    assert mk.prerequisites == {"real": [("first", 8), ("second", 8)]}
    assert [(r.target, r.text, r.line) for r in mk.recipes] == [("real", "echo ok", 10)]


# ------------------------------------------------------------------ source


def test_python_analysis():
    info = analyze_python(
        "import os\nimport requests\ntry:\n    import ujson\nexcept ImportError:\n    ujson = None\n"
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import boto3\n"
        "A = os.environ['A']\nB = os.getenv('B', 'x')\nC = os.environ.get('C')\n"
        "def main(): pass\n"
        "from pydantic_settings import BaseSettings\n"
        "class S(BaseSettings):\n    model_config = {'env_prefix': 'APP_'}\n    db_url: str\n    debug: bool = False\n",
        "m.py",
    )
    tops = {i.top: i.guarded for i in info.imports}
    assert tops["requests"] is False and tops["ujson"] is True and tops["boto3"] is True
    refs = {r.name: (r.required, r.has_default) for r in info.env_refs}
    assert refs["A"] == (True, False)
    assert refs["B"] == (False, True)
    assert refs["C"] == (False, False)
    assert refs["APP_DB_URL"] == (True, False)
    assert refs["APP_DEBUG"] == (False, True)
    assert "main" in info.names


def test_python_syntax_error_is_reported_not_raised():
    info = analyze_python("def broken(:\n", "x.py")
    assert info.syntax_error


def test_analyze_python_suppresses_syntax_warning(recwarn):
    info = analyze_python('pattern = r"ok"\nbad = "\\["\n', "x.py")
    assert info.syntax_error is None
    assert not [w for w in recwarn if issubclass(w.category, SyntaxWarning)]


def test_js_analysis():
    info = analyze_js(
        "import x from 'react';\n// import y from 'commented-out'\nconst z = require(\"@scope/pkg/sub\");\n"
        "import {\n  a,\n} from 'multi-line';\nconst p = process.env.PORT || 3000;\nconst { A, B = 'x' } = process.env;\n",
        "a.ts",
    )
    specs = [s for s, _ in info.imports]
    assert "react" in specs and "@scope/pkg/sub" in specs and "multi-line" in specs
    assert "commented-out" not in specs
    refs = {r.name: r.has_default for r in info.env_refs}
    assert refs == {"PORT": True, "A": False, "B": True}
    assert js_package_name("@scope/pkg/sub") == "@scope/pkg"
    assert (
        js_package_name("node:fs") is None
        and js_package_name("fs") is None
        and js_package_name("./x") is None
    )
