# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- GitLab CI scans now follow local `extends`, inherit job defaults and check `after_script`.
  Findings point to the command in the job or template that defines it. Inheritance expansion is bounded,
  nested script arrays retain source locations, and the main and after-script shells are tracked separately.
- GitHub Actions workflow-command annotations via `truthlint scan --format github` or `truthlint report --format github`.
- TL105 reports Go toolchain versions selected by Docker and GitHub Actions that are below the minimum in the root `go.mod`.
- TL101 and TL102 now check Python and Node versions pinned in the `[tools]` table of
  `mise.toml` and `.mise.toml` at the repository root.
- SARIF 2.1.0 output (`truthlint report --format sarif`, also `scan --format sarif`) for GitHub code scanning:
  one result per finding with the other side of the contradiction as related locations, rule metadata
  linking to the rule docs, and stable fingerprints. Validated against the official OASIS schema in tests.

### Fixed

- TL203 treats paths protected by a matching shell existence check as unverified.
- TL101 respects Ruff and mypy's minimum Python targets. Tool-target findings are now low severity.
- Backtick command substitution is masked like `$(...)`, so its contents are no longer parsed as a command (false missing-executable finding).
- Recognize `tox.toml` as tox configuration, avoiding false TL208 findings for commands in repositories that use tox's native TOML format.
- Ignore multiline Makefile variable bodies between `define` and `endef`, including nested definitions, instead of treating their contents as targets or recipes.

## [0.1.0] - 2026-11-11

### Added

- `truthlint scan` with repository intelligence, 35 cross-file consistency rules, Truth Score and onboarding audit.
- `truthlint report` (Markdown and JSON, including evidence, confidence and patches).
- `truthlint explain` for findings (evidence in context) and rules.
- `truthlint fix` (dry-run preview, `--output` patch export, `--interactive` consent-gated application).
- `truthlint rules` and `truthlint inspect`.
- `--deep` mode for heuristic checks; `[tool.truthlint]` / `.truthlint.toml` configuration; `truthlint-ignore` suppressions.
- CI gates: `--fail-under` and `--fail-on`.
- Sample repositories: `drifting-python-api`, `drifting-node-service`, `healthy-library`.
