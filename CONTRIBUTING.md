# Contributing to truthlint

Thanks for helping make repositories more honest! This guide takes you from clone to merged pull request.
If you are new to open source, start with an issue labelled **good first issue**.

## Finding something to work on

Issues are labelled by difficulty:

| Label | What to expect |
|---|---|
| `good first issue` | Small and well scoped: one file plus a test. A good first PR. |
| `medium` | A new rule, output format or parser change. Read [docs/architecture.md](docs/architecture.md) first. |
| `advanced` | Touches several modules and needs design decisions. Explain your approach in the issue before writing code. |

Issues prepared for the Elite Coders program also carry the `elite-coders-2027` label.

Before you start, comment on the issue to say you are working on it, so two people don't do the same work.
If you want to do something that has no issue yet, open one first using the templates:

- **Bug report**: truthlint crashed or printed something wrong.
- **False positive**: truthlint reported a contradiction that isn't real. These are the most valuable reports.
- **Rule request**: a new contradiction truthlint should detect.
- **Feature request**: anything else (CLI option, output format, parser, docs).

## Local setup

You need Python 3.11 or newer and git.

1. Fork the repository on GitHub, then clone your fork:

   ```bash
   git clone https://github.com/<your-username>/truthlint.git
   cd truthlint
   ```

2. Create a virtual environment and install truthlint in editable mode with the development tools
   (pytest, pytest-cov, ruff, jsonschema):

   ```bash
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -e ".[dev]"
   ```

3. Check that everything works:

   ```bash
   pytest
   truthlint scan examples/healthy-library   # must report 100/100 and zero findings
   ```

4. Create a branch for your change:

   ```bash
   git switch -c fix/short-description
   ```

## Running tests and checks

CI runs these on every pull request (tests on Linux, Windows and macOS with Python 3.11, 3.12 and 3.13).
Run them locally before pushing:

```bash
pytest                                  # the full test suite
ruff check src tests                    # lint
ruff format --check src tests           # formatting (run `ruff format src tests` to fix)
truthlint scan . --deep --fail-on medium   # truthlint checks its own repository
```

Useful while you work:

```bash
pytest tests/test_rules.py              # one file
pytest -k tl203                         # tests whose name matches
pytest --cov=truthlint --cov-report=term-missing   # with coverage, as CI does
```

Tests build throwaway repositories with the `make_repo` fixture in [tests/conftest.py](tests/conftest.py)
and scan them with `run_scan`. `findings_for(result, "TL101")` returns the findings of one rule.

## Adding a new rule, step by step

Open a **Rule request** issue first, so the idea can be discussed before you write code. Then:

1. **Pick an ID.** Use the next free number in the right family: `TL1xx` runtime, `TL2xx` commands,
   `TL3xx` docs, `TL4xx` env, `TL5xx` dependencies, `TL6xx` containers, `TL7xx` CI, `TL8xx` build,
   `TL9xx` onboarding. `truthlint rules` lists the IDs in use.
2. **Register it** in the module for that family under `src/truthlint/rules/`:

   ```python
   TL999 = register(RuleInfo(
       "TL999", "Short title", Category.BUILD, Severity.MEDIUM,
       "What the rule detects.",
       "Why it matters to a developer.",
   ))
   ```

3. **Emit findings** from a `Check.run()` generator using `finding(...)` from `rules/base.py`. Give evidence
   (file and line) for **every** side of the contradiction, an honest confidence level and a concrete fix.
   `finding()` refuses to build a finding without evidence. Read files only through the `RepoContext`
   (`ctx`); add a parser under `src/truthlint/parsers/` if you need a new file format.
4. **Wire it up.** Add the rule to the `rules` tuple of the `Check` that emits it (this is how the engine
   knows which rules ran). If you wrote a new `Check` class, add it to `default_checks()` in
   `src/truthlint/rules/__init__.py`. If the rule relies on heuristics, add its ID to `DEEP_ONLY` there.
5. **Test it** in `tests/test_rules.py` with at least one **positive** case (the rule fires) and one
   **negative** case (a similar, consistent repository produces no finding).
6. **Regenerate the rule reference** and note the change in `CHANGELOG.md` under *Unreleased*:

   ```bash
   python scripts/gen_rules_doc.py
   ```

7. Run every check in [Running tests and checks](#running-tests-and-checks). `examples/healthy-library` must
   still score 100 with zero findings.

More detail on the pipeline: [docs/architecture.md](docs/architecture.md).

### Ground rules for rules

truthlint is used as a CI gate, so precision beats recall:

1. **Never execute repository content.** Parsers read files; they never import, `eval`, shell out or call `git`.
   `tests/test_safety.py` checks that scanning never executes repository code.
2. **Every finding needs evidence**: the file and line for each side of the contradiction.
3. **Pick an honest confidence.** If a check relies on heuristics (name mapping, implicit framework behaviour),
   use `Confidence.MEDIUM` or `LOW` and consider making the rule `--deep` only.
4. **When unsure, say "unverified"**, not "broken".

## Commit style

Use [Conventional Commits](https://www.conventionalcommits.org/): `type: short summary` in the imperative,
lower case, no trailing period.

| Type | Use for |
|---|---|
| `feat` | a new rule, option or output format |
| `fix` | a bug or false-positive fix |
| `docs` | documentation only |
| `test` | tests only |
| `refactor` | code changes that don't change behaviour |
| `ci`, `chore` | CI configuration, tooling, housekeeping |

Examples:

```text
fix: recognize tox.toml configuration
feat: add TL105 Go version contradiction rule
test: cover TL204 documented CLI checks
```

## Pull requests and review

- **One change per pull request.** One rule, one fix or one feature. Unrelated changes go in separate PRs.
- **Link the issue** in the description (`Closes #123`) and fill in the checklist in the PR template.
- Describe the user-visible behaviour change and how you tested it.
- CI must be green. A PR with failing tests or lint won't be reviewed until it passes.
- **Reviews happen in batches every 2–3 days**, so please be patient and don't ping for review sooner.
  If changes are requested, push new commits to the same branch; the PR updates automatically.
- Keep your branch up to date with `main` if there are conflicts.

## Code style

`ruff` handles linting and formatting (config in `pyproject.toml`). Type hints are expected on public
functions. Prefer small, pure functions over shared mutable state.

## Code of conduct

This project follows the [Code of Conduct](CODE_OF_CONDUCT.md). Be kind and assume good intent.
