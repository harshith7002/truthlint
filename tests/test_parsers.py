import warnings

from truthlint.ignore import IgnoreMatcher, parse_rules
from truthlint.parsers.dockerfile import image_tag, parse_dockerfile
from truthlint.parsers.makefile import parse_makefile
from truthlint.parsers.markdown import parse_markdown, slugify
from truthlint.parsers.python_meta import parse_requirement_string, parse_requirements_file
from truthlint.parsers.shell import commands_from_block, split_commands
from truthlint.parsers.source import analyze_js, analyze_python, js_package_name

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


def test_python_analysis_does_not_emit_warnings_from_scanned_source():
    with warnings.catch_warnings(record=True) as emitted:
        warnings.simplefilter("always")
        info = analyze_python(r'pattern = "\["' + "\nimport pathlib\n", "sample.py")
    assert not emitted
    assert info.syntax_error is None
    assert [item.full for item in info.imports] == ["pathlib"]


def test_python_syntax_error_is_reported_not_raised():
    info = analyze_python("def broken(:\n", "x.py")
    assert info.syntax_error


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
