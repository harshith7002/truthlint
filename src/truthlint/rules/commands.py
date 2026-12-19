"""Static verification of shell commands found in docs, CI, Makefiles and npm scripts.

Nothing is executed. Each command is checked against the repository: does the
npm script / make target / file / compose service / extra it names exist?
Commands that depend on the outside world (network, installed tools) are
reported as *unverified*, never as passing or failing.
"""

from __future__ import annotations

import difflib
import posixpath
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Literal

from ..context import RepoContext, normalize
from ..models import Category, Confidence, Evidence, Finding, Severity, TextEdit
from ..parsers.makefile import Makefile
from ..parsers.node_meta import PackageJson
from ..parsers.python_meta import normalize_name
from ..parsers.shell import (
    PLACEHOLDER,
    Command,
    commands_from_block,
    commands_from_script,
    has_placeholder,
)
from .base import Check, RuleInfo, ev, finding, register

TL201 = register(
    RuleInfo(
        "TL201",
        "Command runs an undefined package script",
        Category.DOCUMENTATION,
        Severity.HIGH,
        "A documented or automated `npm run X` / `yarn X` / `pnpm X` refers to a script that package.json does not define.",
        "The command fails with 'Missing script'. This usually means a script was renamed and the docs/CI were not updated.",
    )
)
TL202 = register(
    RuleInfo(
        "TL202",
        "Command runs an undefined make target",
        Category.DOCUMENTATION,
        Severity.HIGH,
        "`make X` is referenced but the Makefile has no target X.",
        "make stops with 'No rule to make target'.",
    )
)
TL203 = register(
    RuleInfo(
        "TL203",
        "Command references a missing file or directory",
        Category.DOCUMENTATION,
        Severity.HIGH,
        "A command passes a path (script, requirements file, directory, module...) that does not exist in the repository.",
        "Following the instructions fails immediately; the referenced file was probably moved or deleted.",
    )
)
TL204 = register(
    RuleInfo(
        "TL204",
        "Documented CLI command is not provided by the project",
        Category.DOCUMENTATION,
        Severity.MEDIUM,
        "The docs invoke a command named after the project, but the package does not declare that executable.",
        "After installing, users get 'command not found'.",
    )
)
TL205 = register(
    RuleInfo(
        "TL205",
        "Command references an undefined compose service",
        Category.CONTAINERS,
        Severity.HIGH,
        "`docker compose up/run/exec <service>` names a service that the compose file does not define.",
        "docker compose aborts with 'no such service'.",
    )
)
TL206 = register(
    RuleInfo(
        "TL206",
        "Install command requests an undefined extra",
        Category.DOCUMENTATION,
        Severity.MEDIUM,
        "`pip install .[extra]` or `poetry install -E extra` asks for an optional-dependency group that is not defined.",
        "pip only warns and continues, so contributors silently end up without the tools the docs promise.",
    )
)
TL207 = register(
    RuleInfo(
        "TL207",
        "Package manager contradicts the lockfile",
        Category.ONBOARDING,
        Severity.MEDIUM,
        "Instructions install dependencies with one package manager while the repository is locked with another.",
        "The lockfile is ignored and different dependency versions are resolved than the ones the team tested.",
    )
)
TL208 = register(
    RuleInfo(
        "TL208",
        "Documented tool is not configured in the project",
        Category.ONBOARDING,
        Severity.MEDIUM,
        "A command relies on tool configuration (poetry, pipenv, tox, nox, pre-commit, alembic, npm ci lockfile...) that the repository lacks.",
        "The tool errors out because its configuration file is missing.",
    )
)
TL701 = register(
    RuleInfo(
        "TL701",
        "CI references a missing path",
        Category.CI,
        Severity.HIGH,
        "A workflow's working-directory or local action (`uses: ./path`) points to a path that does not exist.",
        "The job fails before running any real work.",
    )
)

YARN_BUILTINS = {
    "add",
    "audit",
    "autoclean",
    "bin",
    "cache",
    "check",
    "config",
    "create",
    "dedupe",
    "dlx",
    "exec",
    "explain",
    "generate-lock-entry",
    "global",
    "help",
    "import",
    "info",
    "init",
    "install",
    "licenses",
    "link",
    "list",
    "login",
    "logout",
    "node",
    "npm",
    "outdated",
    "owner",
    "pack",
    "patch",
    "plugin",
    "policies",
    "publish",
    "rebuild",
    "remove",
    "run",
    "set",
    "tag",
    "team",
    "unlink",
    "unplug",
    "upgrade",
    "upgrade-interactive",
    "up",
    "version",
    "versions",
    "why",
    "workspace",
    "workspaces",
}
PNPM_BUILTINS = {
    "add",
    "install",
    "i",
    "update",
    "up",
    "upgrade",
    "remove",
    "rm",
    "uninstall",
    "link",
    "ln",
    "unlink",
    "import",
    "rebuild",
    "rb",
    "prune",
    "fetch",
    "patch",
    "patch-commit",
    "audit",
    "list",
    "ls",
    "outdated",
    "why",
    "exec",
    "dlx",
    "create",
    "init",
    "publish",
    "pack",
    "run",
    "test",
    "t",
    "start",
    "store",
    "env",
    "setup",
    "config",
    "deploy",
    "licenses",
    "server",
    "doctor",
    "recursive",
    "help",
    "bin",
    "root",
    "dedupe",
}
KNOWN_BINS = {
    "tsc",
    "eslint",
    "prettier",
    "jest",
    "vitest",
    "vite",
    "next",
    "nuxt",
    "webpack",
    "rollup",
    "esbuild",
    "tsx",
    "ts-node",
    "nodemon",
    "mocha",
    "ava",
    "playwright",
    "cypress",
    "storybook",
    "astro",
    "svelte-kit",
    "turbo",
    "nx",
    "lerna",
    "changeset",
    "prisma",
    "drizzle-kit",
    "biome",
    "stylelint",
    "husky",
    "tailwindcss",
}
NPM_SCRIPT_ALIASES = {
    "test": "test",
    "t": "test",
    "tst": "test",
    "start": "start",
    "stop": "stop",
    "restart": "restart",
}
INSTALLERS = {
    "npm": {"install", "i", "ci", "add"},
    "yarn": {"install", ""},
    "pnpm": {"install", "i"},
    "bun": {"install", "i"},
}

Status = Literal["verified", "broken", "unverified"]


@dataclass
class Problem:
    rule: RuleInfo
    detail: str
    fix: str
    key: str
    confidence: Confidence = Confidence.HIGH
    extra: list[Evidence] = field(default_factory=list)
    replacement: tuple[str, str] | None = None  # (old, new) within the source line
    severity: Severity | None = None
    missing_path: str | None = None


@dataclass
class Verdict:
    status: Status
    reason: str
    problem: Problem | None = None


@dataclass
class ShellState:
    cwd: str | None = ""
    created: set[str] = field(default_factory=set)
    cloned: bool = False
    artifacts: bool = False  # CI jobs that download artifacts produce unknown files

    def fork(self) -> ShellState:
        return ShellState(self.cwd, set(self.created), self.cloned, self.artifacts)


def _ok(reason: str) -> Verdict:
    return Verdict("verified", reason)


def _unv(reason: str) -> Verdict:
    return Verdict("unverified", reason)


def _bad(problem: Problem) -> Verdict:
    return Verdict("broken", problem.detail, problem)


def _non_flags(args: list[str], takes_value: set[str] = frozenset()) -> list[str]:
    out = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a.startswith("-"):
            if a in takes_value:
                skip = True
            continue
        out.append(a)
    return out


def _closest(word: str, options: list[str], cutoff: float = 0.75) -> str | None:
    m = difflib.get_close_matches(word, options, n=1, cutoff=cutoff)
    return m[0] if m else None


class CommandVerifier:
    def __init__(self, ctx: RepoContext) -> None:
        self.ctx = ctx
        self._compose_cache: dict[str, list] = {}

    # ---------------------------------------------------------------- helpers
    def resolve(self, path: str, state: ShellState) -> str | None:
        if (
            state.cwd is None
            or has_placeholder(path)
            or path.startswith(("/", "~", "$"))
            or re.match(r"^[A-Za-z]:[\\/]", path)
        ):
            return None
        return normalize(posixpath.join(state.cwd, path)) if state.cwd else normalize(path)

    def file_status(self, path: str, state: ShellState) -> bool | None:
        """True exists, False missing, None cannot tell."""
        if has_placeholder(path):
            return None
        rel = self.resolve(path, state)
        if rel is None:
            return None
        if rel.startswith(".."):
            return None
        if self.ctx.exists(rel):
            return True
        if any(rel == c or rel.startswith(c + "/") for c in state.created):
            return True
        if self.ctx.looks_generated(rel) or state.artifacts:
            return None
        if state.cwd and self.ctx.exists(normalize(path)):
            return None  # ambiguous: exists relative to the repo root
        return False

    def missing(self, path: str, state: ShellState, what: str) -> Problem:
        rel = self.resolve(path, state) or path
        suggestion = None
        base = posixpath.basename(rel)
        same_name = list(self.ctx.by_basename(base))
        if len(same_name) == 1:
            suggestion = same_name[0]
        else:
            pool = list(self.ctx.dirs) if what == "directory" else self.ctx.files
            suggestion = _closest(rel, pool, 0.8)
        fix = f"Update the path; `{rel}` does not exist."
        replacement = None
        if suggestion:
            rel_sugg = posixpath.relpath(suggestion, state.cwd) if state.cwd else suggestion
            fix = f"Did you mean `{rel_sugg}`? It exists in the repository."
            replacement = (path, rel_sugg)
        return Problem(
            TL203,
            f"{what} `{rel}` does not exist",
            fix,
            f"missing|{rel}",
            replacement=replacement,
            missing_path=path,
        )

    def package_at(self, d: str | None) -> PackageJson | None:
        if d is None:
            return None
        for p in self.ctx.node.packages:
            if p.dir == d and not p.error:
                return p
        return None

    def compose_services(
        self, cwd: str, files: list[str]
    ) -> tuple[list[str], dict[str, set[str]]] | None:
        candidates = files or [
            "compose.yaml",
            "compose.yml",
            "docker-compose.yml",
            "docker-compose.yaml",
        ]
        found = []
        services: dict[str, set[str]] = {}
        for c in candidates:
            rel = normalize(posixpath.join(cwd, c)) if cwd else normalize(c)
            for cf in self.ctx.compose_files:
                if cf.path == rel:
                    found.append(rel)
                    services[rel] = set(cf.services)
            if not files and found:
                break
        # docker compose merges compose.override.yml / docker-compose.override.yml automatically
        if not files and found:
            for ov_name in (
                "compose.override.yaml",
                "compose.override.yml",
                "docker-compose.override.yml",
                "docker-compose.override.yaml",
            ):
                override = normalize(posixpath.join(cwd, ov_name)) if cwd else ov_name
                for cf in self.ctx.compose_files:
                    if cf.path == override:
                        services[override] = set(cf.services)
        return (found, services) if found else None

    # ---------------------------------------------------------------- dispatch
    def verify_command(self, command: Command, state: ShellState, origin: str) -> Verdict:
        verdict = self.verify(command.argv, state, origin)
        problem = verdict.problem
        if problem and problem.rule is TL203 and problem.missing_path in command.guarded_paths:
            return _unv(f"the command depends on an existence check for `{problem.missing_path}`")
        return verdict

    def verify(self, argv: list[str], state: ShellState, origin: str = "docs") -> Verdict:
        if not argv:
            return _unv("empty command")
        head = argv[0]
        if PLACEHOLDER in head or "$" in head:
            return _unv("command contains placeholders")
        base = head.rsplit("/", 1)[-1]
        args = argv[1:]
        if head in ("cd", "pushd"):
            return self._cd(args, state)
        if head == "git" and args[:1] == ["clone"]:
            state.cloned = True
            target = _non_flags(args[1:], {"-b", "--branch", "--depth", "-o", "--origin"})
            if len(target) >= 2:
                state.created.add(normalize(target[1]))
            return _unv("clones from the network")
        if head == "mkdir":
            for a in _non_flags(args):
                rel = self.resolve(a, state)
                if rel:
                    state.created.add(rel)
            return _ok("creates a directory")
        if head == "touch":
            for a in _non_flags(args):
                rel = self.resolve(a, state)
                if rel:
                    state.created.add(rel)
            return _ok("creates a file")
        if head in ("cp", "mv", "ln"):
            return self._copy(args, state)
        if head in ("source", "."):
            return self._source(args, state)
        if head == "export":
            return _ok("sets an environment variable")
        if re.fullmatch(r"python(?:3(?:\.\d+)?)?|py", base):
            return self._python(args, state, origin)
        if base in ("pip", "pip3"):
            return self._pip(args, state)
        if base == "poetry":
            return self._poetry(args, state, origin)
        if base == "uv":
            return self._uv(args, state, origin)
        if base == "pipenv":
            return self._pipenv(args, state, origin)
        if base in ("npm", "yarn", "pnpm", "bun"):
            return self._node_pm(base, args, state, origin)
        if base == "make":
            return self._make(args, state)
        if base in ("node", "ts-node", "tsx", "nodemon"):
            return self._script_file(
                args, state, "script", {"-r", "--require", "--import", "--loader", "-e", "--eval"}
            )
        if base in ("bash", "sh", "zsh"):
            if "-c" in args:
                return _unv("inline shell")
            return self._script_file(args, state, "script")
        if base in ("docker", "docker-compose"):
            return self._docker(base, args, state)
        if base == "go" and args[:1] == ["run"]:
            targets = _non_flags(args[1:])
            if targets and (targets[0].startswith("./") or targets[0].endswith(".go")):
                return self._check_path(
                    targets[0].rstrip("/").removesuffix("/..."), state, "Go package"
                )
            return _unv("go run of a module path")
        if base == "pre-commit" and args[:1] == ["install"]:
            return self._needs(
                state, [".pre-commit-config.yaml"], "pre-commit", "`.pre-commit-config.yaml`"
            )
        if base == "tox":
            return self._needs(
                state,
                ["tox.ini", "tox.toml"],
                "tox",
                "tox.ini / tox.toml (or [tool.tox] / [tox:tox])",
                alt_check=self._tox_alt,
            )
        if base == "nox":
            return self._needs(state, ["noxfile.py"], "nox", "noxfile.py")
        if base == "alembic":
            if "-c" in args or "--config" in args:
                return _unv("custom alembic config")
            return self._needs(state, ["alembic.ini"], "alembic", "alembic.ini")
        if base in ("uvicorn", "gunicorn", "hypercorn", "daphne"):
            return self._asgi(args, state)
        if base in ("flask",) and args[:1] == ["run"]:
            return _unv("depends on FLASK_APP")
        if "/" in head and not head.startswith(("/", "~")):
            return self._check_path(head, state, "executable")
        cli = self._project_cli(head, origin)
        if cli is not None:
            return cli
        return _unv(f"`{head}` is an external tool; not verifiable without running it")

    # ---------------------------------------------------------------- handlers
    def _cd(self, args: list[str], state: ShellState) -> Verdict:
        targets = _non_flags(args)
        if not targets or targets[0] in ("~", "-", "/"):
            state.cwd = None
            return _unv("changes to a directory outside the repository")
        t = targets[0]
        if has_placeholder(t):
            state.cwd = None
            return _unv("directory is a placeholder")
        rel = self.resolve(t, state)
        if rel is None or rel.startswith(".."):
            state.cwd = None
            return _unv("directory outside the repository")
        if self.ctx.is_dir(rel) or rel in state.created:
            state.cwd = rel
            return _ok(f"directory `{rel or '.'}` exists")
        if state.cloned and "/" not in t.strip("/"):
            state.cwd = state.cwd if state.cwd is not None else ""
            return _ok("enters the cloned repository")
        p = self.missing(t, state, "directory")
        state.cwd = None
        return _bad(p)

    def _copy(self, args: list[str], state: ShellState) -> Verdict:
        paths = _non_flags(args, {"-t", "--target-directory", "-S", "--suffix"})
        if len(paths) < 2:
            return _unv("incomplete copy command")
        *sources, dest = paths
        for s in sources:
            st = self.file_status(s, state)
            if st is False:
                return _bad(self.missing(s, state, "source file"))
        rel = self.resolve(dest, state)
        if rel:
            state.created.add(rel)
        return _ok("source files exist")

    def _source(self, args: list[str], state: ShellState) -> Verdict:
        if not args:
            return _unv("nothing sourced")
        path = args[0]
        if "activate" in path:
            st = self.file_status(path, state)
            return (
                _ok("activates a virtualenv created earlier")
                if st
                else _unv("activates a local virtualenv")
            )
        st = self.file_status(path, state)
        if st is False:
            return _bad(self.missing(path, state, "file"))
        return _ok("file exists") if st else _unv("cannot resolve sourced file")

    def _check_path(self, path: str, state: ShellState, what: str) -> Verdict:
        st = self.file_status(path, state)
        if st is False:
            return _bad(self.missing(path, state, what))
        if st:
            return _ok(f"{what} `{self.resolve(path, state)}` exists")
        return _unv(f"{what} path cannot be verified statically")

    def _script_file(
        self, args: list[str], state: ShellState, what: str, takes_value: set[str] = frozenset()
    ) -> Verdict:
        if any(a in ("-e", "--eval", "-p", "--print") for a in args):
            return _unv("inline code")
        targets = _non_flags(args, takes_value)
        if not targets:
            return _unv("interactive interpreter")
        t = targets[0]
        if "." not in posixpath.basename(t) and "/" not in t:
            return _unv("not a file path")
        return self._check_path(t, state, what)

    def _needs(
        self, state: ShellState, files: list[str], tool: str, desc: str, alt_check=None
    ) -> Verdict:
        if state.cwd is None:
            return _unv("unknown working directory")
        for f in files:
            if self.ctx.exists(normalize(posixpath.join(state.cwd, f)) if state.cwd else f):
                return _ok(f"{tool} configuration found")
        if alt_check and alt_check(state):
            return _ok(f"{tool} configuration found")
        return _bad(
            Problem(
                TL208,
                f"`{tool}` needs {desc}, which the repository does not have",
                f"Add {desc} or remove the `{tool}` step.",
                f"tool|{tool}",
            )
        )

    def _tox_alt(self, state: ShellState) -> bool:
        for name, marker in (("pyproject.toml", "[tool.tox"), ("setup.cfg", "[tox:tox]")):
            text = self.ctx.read(normalize(posixpath.join(state.cwd or "", name)))
            if text and marker in text:
                return True
        return False

    def _local_module(self, module: str, state: ShellState) -> Verdict:
        top = module.split(".", 1)[0]
        bases = [
            b
            for b in {state.cwd or "", "src", *self.ctx.python.package_dirs.values()}
            if b is not None
        ]
        top_exists = False
        for b in bases:
            pkg = normalize(posixpath.join(b, top)) if b else top
            if self.ctx.is_dir(pkg) or self.ctx.exists(pkg + ".py"):
                top_exists = True
                mod_path = (
                    normalize(posixpath.join(b, module.replace(".", "/")))
                    if b
                    else module.replace(".", "/")
                )
                for cand in (
                    mod_path + ".py",
                    mod_path + "/__main__.py",
                    mod_path + "/__init__.py",
                ):
                    if self.ctx.exists(cand):
                        if cand.endswith("__init__.py") and not self.ctx.exists(
                            mod_path + "/__main__.py"
                        ):
                            return _bad(
                                Problem(
                                    TL203,
                                    f"package `{module}` has no `__main__.py`, so `python -m {module}` cannot run it",
                                    f"Add `{mod_path}/__main__.py` or document the correct module.",
                                    f"nomain|{module}",
                                )
                            )
                        return _ok(f"module `{module}` found at `{cand}`")
        if top_exists:
            return _bad(
                Problem(
                    TL203,
                    f"module `{module}` does not exist in the local package `{top}`",
                    "Point the command at an existing module.",
                    f"module|{module}",
                )
            )
        return _unv(f"`{module}` is not a local module (stdlib or third-party)")

    def _python(self, args: list[str], state: ShellState, origin: str) -> Verdict:
        i = 0
        while i < len(args):
            a = args[i]
            if a == "-m" and i + 1 < len(args):
                mod, rest = args[i + 1], args[i + 2 :]
                if mod in ("venv", "virtualenv"):
                    targets = _non_flags(rest)
                    if targets:
                        rel = self.resolve(targets[0], state)
                        if rel:
                            state.created.add(rel)
                    return _ok("creates a virtual environment")
                if mod == "pip":
                    return self._pip(rest, state)
                if mod in (
                    "pytest",
                    "unittest",
                    "http.server",
                    "build",
                    "twine",
                    "mypy",
                    "ruff",
                    "black",
                    "flake8",
                    "pylint",
                    "coverage",
                    "isort",
                    "pydoc",
                    "doctest",
                    "json.tool",
                    "ensurepip",
                    "pre_commit",
                    "tox",
                    "nox",
                    "sphinx",
                    "mkdocs",
                ):
                    return _unv(f"runs the `{mod}` tool")
                return self._local_module(mod, state)
            if a in ("-c",):
                return _unv("inline code")
            if a.startswith("-"):
                if a in ("-W", "-X", "-Q"):
                    i += 1
                i += 1
                continue
            if a.endswith((".py", ".pyw")) or "/" in a:
                return self._check_path(a, state, "Python script")
            return _unv("interpreter invocation")
        return _unv("interactive interpreter")

    def _install_target(self, target: str, state: ShellState) -> Verdict | None:
        """pip install '.[dev]' / -e path: project must exist and extras must be defined."""
        m = re.match(r"^(.*?)(\[([^\]]*)\])?$", target)
        path, extras = (m.group(1), m.group(3)) if m else (target, None)
        if (
            not (path.startswith((".", "/")) or "/" in path)
            or "://" in path
            or path.endswith((".whl", ".tar.gz", ".zip"))
        ):
            return None
        rel = self.resolve(path, state)
        if rel is None:
            return _unv("install path outside repository")
        if not self.ctx.is_dir(rel):
            st = self.file_status(path, state)
            if st is False:
                return _bad(self.missing(path, state, "install path"))
            return _unv("install path cannot be verified")
        markers = [
            normalize(posixpath.join(rel, f)) if rel else f
            for f in ("pyproject.toml", "setup.py", "setup.cfg")
        ]
        if not any(self.ctx.exists(mk) for mk in markers):
            return _bad(
                Problem(
                    TL203,
                    f"`{rel or '.'}` has no pyproject.toml/setup.py, so there is nothing to install",
                    "Point the install command at the directory that contains the package.",
                    f"noproject|{rel}",
                )
            )
        if extras:
            known = set(self.ctx.python.extras)
            if rel in ("", ".") or rel == "":
                for ex in (e.strip() for e in extras.split(",") if e.strip()):
                    if normalize_name(ex) not in {normalize_name(k) for k in known}:
                        loc = next(iter(self.ctx.python.extras.values()), None)
                        extra_ev = (
                            [
                                ev(
                                    self.ctx,
                                    loc[0],
                                    loc[1],
                                    f"defines extras: {', '.join(sorted(known))}",
                                )
                            ]
                            if loc
                            else []
                        )
                        sugg = _closest(ex, sorted(known), 0.6)
                        return _bad(
                            Problem(
                                TL206,
                                f"extra `[{ex}]` is not defined"
                                + (
                                    f" (defined extras: {', '.join(sorted(known))})"
                                    if known
                                    else " (the project defines no extras)"
                                ),
                                f"Use `[{sugg}]`."
                                if sugg
                                else f"Define `{ex}` under [project.optional-dependencies] or fix the command.",
                                f"extra|{ex}",
                                extra=extra_ev,
                                replacement=(f"[{ex}]", f"[{sugg}]") if sugg else None,
                            )
                        )
        return _ok("installs the local project")

    def _pip(self, args: list[str], state: ShellState) -> Verdict:
        if not args or args[0] != "install":
            return _unv("pip subcommand")
        rest = args[1:]
        verdicts: list[Verdict] = []
        i = 0
        while i < len(rest):
            a = rest[i]
            nxt = rest[i + 1] if i + 1 < len(rest) else None
            if a in ("-r", "--requirement", "-c", "--constraint") and nxt:
                st = self.file_status(nxt, state)
                if st is False:
                    return _bad(self.missing(nxt, state, "requirements file"))
                verdicts.append(
                    _ok(f"requirements file `{nxt}` exists")
                    if st
                    else _unv("requirements file unresolved")
                )
                i += 2
                continue
            if a.startswith(("-r", "--requirement=")) and len(a) > 2 and not a.startswith("--r"):
                f = a.split("=", 1)[1] if "=" in a else a[2:]
                st = self.file_status(f, state)
                if st is False:
                    return _bad(self.missing(f, state, "requirements file"))
                i += 1
                continue
            if a in ("-e", "--editable") and nxt:
                v = self._install_target(nxt, state)
                if v and v.status == "broken":
                    return v
                if v:
                    verdicts.append(v)
                i += 2
                continue
            if a in (
                "-i",
                "--index-url",
                "--extra-index-url",
                "-f",
                "--find-links",
                "-t",
                "--target",
                "--prefix",
                "--root",
            ):
                i += 2
                continue
            if not a.startswith("-"):
                v = self._install_target(a, state)
                if v and v.status == "broken":
                    return v
                verdicts.append(v or _unv("installs packages from an index"))
            i += 1
        if any(v.status == "verified" for v in verdicts):
            return _ok("; ".join(v.reason for v in verdicts if v.status == "verified"))
        return _unv("installs packages from an index")

    def _poetry(self, args: list[str], state: ShellState, origin: str) -> Verdict:
        sub = args[0] if args else ""
        if sub == "run":
            return self.verify(args[1:], state, origin)
        if sub in ("install", "sync", "build", "lock", "shell", "check"):
            if not self.ctx.python.uses_poetry:
                return _bad(
                    Problem(
                        TL208,
                        "the project is not configured for Poetry (no [tool.poetry] or poetry build backend)",
                        "Replace the Poetry instructions with the project's real installer, or add Poetry configuration.",
                        "tool|poetry",
                    )
                )
            if sub == "install":
                i = 0
                while i < len(args):
                    if args[i] in ("-E", "--extras") and i + 1 < len(args):
                        for ex in args[i + 1].replace(",", " ").split():
                            if ex not in self.ctx.python.extras:
                                return _bad(
                                    Problem(
                                        TL206,
                                        f"extra `{ex}` is not defined in pyproject.toml",
                                        "Define the extra or fix the command.",
                                        f"extra|{ex}",
                                    )
                                )
                        i += 2
                        continue
                    i += 1
            return _ok("Poetry project configured")
        return _unv("poetry subcommand")

    def _uv(self, args: list[str], state: ShellState, origin: str) -> Verdict:
        sub = args[0] if args else ""
        if sub == "pip":
            return self._pip(args[1:], state)
        if sub == "run":
            rest = _non_flags(
                args[1:], {"--with", "--python", "-p", "--package", "--extra", "--group"}
            )
            if rest and rest[0].endswith(".py"):
                return self._check_path(rest[0], state, "Python script")
            idx = next((i for i, a in enumerate(args[1:], 1) if not a.startswith("-")), None)
            return self.verify(args[idx:], state, origin) if idx else _unv("uv run")
        if sub == "venv":
            targets = _non_flags(args[1:], {"--python", "-p"})
            state.created.add(self.resolve(targets[0], state) or ".venv" if targets else ".venv")
            return _ok("creates a virtual environment")
        if sub == "sync":
            return self._needs(state, ["pyproject.toml"], "uv sync", "pyproject.toml")
        return _unv("uv subcommand")

    def _pipenv(self, args: list[str], state: ShellState, origin: str) -> Verdict:
        sub = args[0] if args else ""
        if sub == "run":
            return self.verify(args[1:], state, origin)
        if sub in ("install", "sync", "shell") and len(_non_flags(args[1:])) == 0:
            return self._needs(state, ["Pipfile"], "pipenv", "a Pipfile")
        return _unv("pipenv subcommand")

    def _node_pm(self, pm: str, args: list[str], state: ShellState, origin: str) -> Verdict:
        if any(
            a
            in (
                "--prefix",
                "-C",
                "--cwd",
                "--dir",
                "--filter",
                "-F",
                "-w",
                "--workspace",
                "-r",
                "--recursive",
                "--workspaces",
                "-ws",
            )
            for a in args
        ):
            return _unv("targets a workspace/sub-directory")
        pos = _non_flags(args)
        sub = pos[0] if pos else ""
        pkg = self.package_at(state.cwd)
        # installation
        is_install = (
            (pm == "npm" and sub in ("install", "i", "ci") and len(pos) == 1)
            or (pm == "yarn" and sub in ("", "install") and len(pos) <= 1)
            or (pm == "pnpm" and sub in ("install", "i") and len(pos) == 1)
            or (pm == "bun" and sub in ("install", "i", "ci") and len(pos) == 1)
        )
        if is_install:
            if state.cwd is None:
                return _unv("unknown working directory")
            if pkg is None:
                return self._no_package(state)
            if pm == "npm" and sub == "ci":
                d = pkg.dir
                if not any(
                    self.ctx.exists(normalize(posixpath.join(d, f)) if d else f)
                    for f in ("package-lock.json", "npm-shrinkwrap.json")
                ):
                    return _bad(
                        Problem(
                            TL208,
                            "`npm ci` requires package-lock.json, which is not committed",
                            "Commit package-lock.json or use the package manager the repository is locked with.",
                            "tool|npm-ci",
                        )
                    )
            mgr = self.ctx.node.manager_for_dir(pkg.dir)
            if mgr and mgr != pm and origin != "script":
                lock = self.ctx.node.lockfiles.get(mgr, ["?"])[0]
                own_lock = self.ctx.node.lockfiles.get(pm)
                if not own_lock:
                    install_cmd = {
                        "npm": "npm install",
                        "yarn": "yarn install",
                        "pnpm": "pnpm install",
                        "bun": "bun install",
                    }[mgr]
                    ev_list = (
                        [ev(self.ctx, lock, None, f"repository is locked with {mgr}")]
                        if lock != "?"
                        else []
                    )
                    used = f"{pm} {sub}".strip()
                    return _bad(
                        Problem(
                            TL207,
                            f"the repository is locked with {mgr} (`{lock}`), so `{used}` ignores the committed lockfile",
                            f"Use `{install_cmd}` so the committed lockfile is respected.",
                            f"pm|{pm}|{mgr}",
                            extra=ev_list,
                            replacement=(used, install_cmd),
                        )
                    )
            return _ok(f"package.json found at `{pkg.path}`")
        # scripts
        script: str | None = None
        if pm == "npm":
            if sub in ("run", "run-script", "rum", "urn"):
                script = pos[1] if len(pos) > 1 else None
                if script is None:
                    return _unv("lists scripts")
            elif sub in NPM_SCRIPT_ALIASES:
                script = NPM_SCRIPT_ALIASES[sub]
            else:
                return _unv(f"npm {sub}")
        elif pm in ("yarn", "pnpm", "bun"):
            builtins = YARN_BUILTINS if pm == "yarn" else PNPM_BUILTINS
            if sub == "run":
                script = pos[1] if len(pos) > 1 else None
                if script is None:
                    return _unv("lists scripts")
            elif pm == "bun" and sub in (
                "test",
                "x",
                "add",
                "remove",
                "build",
                "create",
                "upgrade",
                "pm",
                "link",
            ):
                return _unv(f"bun {sub}")
            elif (sub in ("test", "start") and pm == "pnpm") or (sub and sub not in builtins):
                script = sub
            else:
                return _unv(f"{pm} {sub}")
            if pm == "bun" and script and "." in posixpath.basename(script):
                return self._check_path(script, state, "script")
        if script is None:
            return _unv("no script")
        if state.cwd is None:
            return _unv("unknown working directory")
        if pkg is None:
            others = [p for p in self.ctx.node.packages if not p.error and script in p.scripts]
            if others:
                return _unv(
                    f"script `{script}` exists in `{others[0].path}`, but the docs don't say to run it there"
                )
            return self._no_package(state)
        if script in pkg.scripts:
            return _ok(f"script `{script}` is defined in `{pkg.path}`")
        if script == "start" and self.ctx.exists(
            normalize(posixpath.join(pkg.dir, "server.js")) if pkg.dir else "server.js"
        ):
            return _ok("`npm start` falls back to `node server.js`")
        implicit = pm != "npm" or sub not in ("run", "run-script")
        if implicit and (script in KNOWN_BINS or script in pkg.deps()):
            return _unv(f"`{script}` is probably a dependency's executable")
        others = [
            p
            for p in self.ctx.node.packages
            if not p.error and p is not pkg and script in p.scripts
        ]
        if others and state.cwd == "":
            return _unv(
                f"script `{script}` exists in `{others[0].path}`, but the docs don't say to run it there"
            )
        sugg = _closest(script, sorted(pkg.scripts), 0.7)
        defined = ", ".join(sorted(pkg.scripts)) or "none"
        return _bad(
            Problem(
                TL201,
                f"script `{script}` is not defined in `{pkg.path}` (defined: {defined})",
                f"Use `{sugg}`, which is defined."
                if sugg
                else f"Add a `{script}` script to {pkg.path} or update the command.",
                f"script|{pkg.path}|{script}",
                confidence=Confidence.HIGH if not implicit else Confidence.MEDIUM,
                extra=[
                    ev(self.ctx, pkg.path, pkg.line_of("scripts"), f"defines scripts: {defined}")
                ],
                replacement=(script, sugg) if sugg else None,
            )
        )

    def _no_package(self, state: ShellState) -> Verdict:
        where = state.cwd or "the repository root"
        if not self.ctx.node.packages:
            return _bad(
                Problem(
                    TL203,
                    "the repository has no package.json at all",
                    "Remove the outdated Node.js instructions or add the missing package.json.",
                    "nopkg|all",
                )
            )
        dirs = ", ".join(f"`{p.dir or '.'}`" for p in self.ctx.node.packages[:4])
        return _bad(
            Problem(
                TL203,
                f"there is no package.json in {where} (package.json files exist in {dirs})",
                "Add a `cd <dir>` step or run the command from the right directory.",
                f"nopkg|{state.cwd}",
                confidence=Confidence.MEDIUM,
            )
        )

    def _make(self, args: list[str], state: ShellState) -> Verdict:
        d = state.cwd
        mk_file: str | None = None
        targets: list[str] = []
        i = 0
        while i < len(args):
            a = args[i]
            if a in ("-C", "--directory") and i + 1 < len(args):
                d = self.resolve(args[i + 1], state)
                i += 2
                continue
            if a in ("-f", "--file", "--makefile") and i + 1 < len(args):
                mk_file = args[i + 1]
                i += 2
                continue
            if a.startswith("-") or "=" in a:
                if a in ("-j", "-l", "-o", "-W", "-I"):
                    i += 1
                i += 1
                continue
            targets.append(a)
            i += 1
        if d is None:
            return _unv("unknown working directory")
        mk: Makefile | None
        if mk_file:
            if has_placeholder(mk_file):
                return _unv("Makefile path contains placeholders")
            rel = normalize(posixpath.join(d, mk_file)) if d else normalize(mk_file)
            mk = next((m for m in self.ctx.makefiles if m.path == rel), None)
            if mk is None:
                return _bad(self.missing(mk_file, state, "Makefile"))
        else:
            mk = self.ctx.makefile_in(d)
        if mk is None:
            others = [m for m in self.ctx.makefiles if any(t in m.targets for t in targets)]
            if others:
                return _unv(
                    f"target exists in `{others[0].path}`, but the docs don't say to run it there"
                )
            return _bad(
                Problem(
                    TL203,
                    f"there is no Makefile in {d or 'the repository root'}",
                    "Add the Makefile or replace the `make` instructions with the real commands.",
                    f"nomake|{d}",
                )
            )
        for t in targets:
            if has_placeholder(t):
                continue
            ok = mk.defines(t)
            if ok is False:
                sugg = _closest(t, sorted(mk.targets), 0.7)
                defined = (
                    ", ".join(sorted(x for x in mk.targets if not x.startswith(".")))[:300]
                    or "none"
                )
                return _bad(
                    Problem(
                        TL202,
                        f"target `{t}` is not defined in `{mk.path}` (defined: {defined})",
                        f"Use `make {sugg}`."
                        if sugg
                        else f"Add a `{t}` target to {mk.path} or update the command.",
                        f"target|{mk.path}|{t}",
                        extra=[ev(self.ctx, mk.path, None, f"defines targets: {defined}")],
                        replacement=(t, sugg) if sugg else None,
                    )
                )
            if ok is None:
                return _unv("Makefile uses includes/pattern rules; target cannot be confirmed")
        if not targets and mk.default_target is None:
            return _unv("Makefile has no explicit targets")
        return _ok(f"target(s) defined in `{mk.path}`")

    def _docker(self, base: str, args: list[str], state: ShellState) -> Verdict:
        if base == "docker" and args[:1] == ["build"]:
            rest = args[1:]
            dockerfile = None
            i = 0
            positional = []
            while i < len(rest):
                a = rest[i]
                if a in ("-f", "--file") and i + 1 < len(rest):
                    dockerfile = rest[i + 1]
                    i += 2
                    continue
                if a in (
                    "-t",
                    "--tag",
                    "--build-arg",
                    "--target",
                    "--platform",
                    "--label",
                    "--secret",
                    "--ssh",
                    "--cache-from",
                    "--network",
                    "--progress",
                    "-o",
                    "--output",
                ):
                    i += 2
                    continue
                if not a.startswith("-"):
                    positional.append(a)
                i += 1
            if (
                positional
                and not positional[-1].startswith(("http", "git@"))
                and positional[-1] != "-"
            ):
                v = self._check_path(positional[-1], state, "build context")
                if v.status == "broken":
                    return v
            if dockerfile:
                return self._check_path(dockerfile, state, "Dockerfile")
            ctx_dir = self.resolve(positional[-1], state) if positional else state.cwd
            if ctx_dir is not None and not self.ctx.exists(
                normalize(posixpath.join(ctx_dir, "Dockerfile")) if ctx_dir else "Dockerfile"
            ):
                return _bad(
                    Problem(
                        TL203,
                        f"there is no Dockerfile in `{ctx_dir or '.'}`",
                        "Pass `-f <path>` or fix the build context.",
                        f"nodockerfile|{ctx_dir}",
                    )
                )
            return _ok("Dockerfile and build context exist")
        if base == "docker" and args[:1] == ["compose"]:
            args = args[1:]
        elif base != "docker-compose":
            return _unv(f"docker {args[0] if args else ''}".strip())
        files: list[str] = []
        i = 0
        while i < len(args) and args[i].startswith("-"):
            if args[i] in ("-f", "--file") and i + 1 < len(args):
                files.append(args[i + 1])
                i += 2
                continue
            if args[i] in (
                "-p",
                "--project-name",
                "--profile",
                "--env-file",
                "--project-directory",
            ):
                i += 2
                continue
            i += 1
        sub_args = args[i:]
        if state.cwd is None:
            return _unv("unknown working directory")
        for f in files:
            st = self.file_status(f, state)
            if st is False:
                return _bad(self.missing(f, state, "compose file"))
        found = self.compose_services(state.cwd, files)
        if found is None:
            if files:
                return _unv("compose file cannot be resolved")
            return _bad(
                Problem(
                    TL203,
                    f"there is no compose file in {state.cwd or 'the repository root'}",
                    "Add the compose file or fix the instructions.",
                    f"nocompose|{state.cwd}",
                )
            )
        paths, services = found
        all_services = set().union(*services.values())
        if not sub_args:
            return _ok("compose file exists")
        sub = sub_args[0]
        names: list[str] = []
        flags_with_values = {
            "-e",
            "--env",
            "-u",
            "--user",
            "-w",
            "--workdir",
            "--scale",
            "-p",
            "--publish",
            "--entrypoint",
            "-t",
            "--timeout",
            "--name",
            "-v",
            "--volume",
            "--index",
            "--tail",
        }
        rest = _non_flags(sub_args[1:], flags_with_values)
        if sub in (
            "up",
            "build",
            "start",
            "stop",
            "restart",
            "logs",
            "pull",
            "push",
            "create",
            "rm",
            "down",
            "kill",
            "pause",
            "unpause",
            "ps",
            "top",
        ):
            names = rest if sub != "down" else []
        elif sub in ("run", "exec"):
            names = rest[:1]
        for n in names:
            if has_placeholder(n) or n in all_services:
                continue
            sugg = _closest(n, sorted(all_services), 0.6)
            return _bad(
                Problem(
                    TL205,
                    f"service `{n}` is not defined in {', '.join(f'`{p}`' for p in paths)} (services: {', '.join(sorted(all_services)) or 'none'})",
                    f"Use `{sugg}`." if sugg else "Use one of the defined services.",
                    f"service|{n}",
                    extra=[
                        ev(
                            self.ctx,
                            paths[0],
                            None,
                            f"defines services: {', '.join(sorted(all_services))}",
                        )
                    ],
                    replacement=(n, sugg) if sugg else None,
                )
            )
        return _ok("compose services exist")

    def _asgi(self, args: list[str], state: ShellState) -> Verdict:
        app_dir = state.cwd
        targets = []
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--app-dir" and i + 1 < len(args):
                app_dir = self.resolve(args[i + 1], state)
                i += 2
                continue
            if a in (
                "--host",
                "--port",
                "-b",
                "--bind",
                "-w",
                "--workers",
                "-k",
                "--worker-class",
                "--log-level",
                "--env-file",
                "-c",
                "--config",
                "--timeout",
                "--reload-dir",
                "--root-path",
                "--chdir",
            ):
                i += 2
                continue
            if not a.startswith("-"):
                targets.append(a)
            i += 1
        if not targets or ":" not in targets[0] or app_dir is None or has_placeholder(targets[0]):
            return _unv("application target not statically resolvable")
        module = targets[0].split(":", 1)[0]
        mod_path = module.replace(".", "/")
        for base in {app_dir, "src"}:
            p = normalize(posixpath.join(base, mod_path)) if base else mod_path
            if self.ctx.exists(p + ".py") or self.ctx.exists(p + "/__init__.py"):
                return _ok(f"application module `{module}` exists")
        return _bad(
            Problem(
                TL203,
                f"application module `{module}` (from `{targets[0]}`) does not exist",
                "Point the server at the module that defines the app.",
                f"asgi|{module}",
            )
        )

    def _project_cli(self, head: str, origin: str) -> Verdict | None:
        if origin != "docs":
            return None
        py = self.ctx.python
        declared = {s.name for s in py.scripts}
        node_bins: set[str] = set()
        node_names: set[str] = set()
        for p in self.ctx.node.packages:
            node_bins |= set(p.bins)
            if p.name:
                node_names.add(p.name.rsplit("/", 1)[-1])
        if head in declared:
            return _ok(f"`{head}` is a console script declared by the project")
        if head in node_bins:
            return _ok(f"`{head}` is a bin declared in package.json")
        names = set()
        if py.project_name:
            names.add(normalize_name(py.project_name))
        names |= {normalize_name(n) for n in node_names}
        if normalize_name(head) in names:
            have = sorted(declared | node_bins)
            return _bad(
                Problem(
                    TL204,
                    f"`{head}` is not an executable the project installs"
                    + (
                        f" (declared: {', '.join(have)})"
                        if have
                        else " (no console scripts / bin entries are declared)"
                    ),
                    "Declare the command under [project.scripts] (or package.json `bin`), or document how to invoke the tool.",
                    f"cli|{head}",
                    confidence=Confidence.MEDIUM,
                )
            )
        return None


# ----------------------------------------------------------------------- checks


@dataclass
class StepRecord:
    path: str
    line: int
    raw: str
    verdict: Verdict
    finding_id: str | None = None


def problem_to_finding(
    ctx: RepoContext, problem: Problem, path: str, line: int, raw: str, origin: str
) -> Finding:
    origin_label = {
        "docs": "documents",
        "ci": "runs in CI",
        "script": "runs in an npm script",
        "make": "runs in a Makefile recipe",
    }[origin]
    category = {"docs": None, "ci": Category.CI, "script": Category.BUILD, "make": Category.BUILD}[
        origin
    ]
    if problem.rule is TL207:
        category = Category.ONBOARDING if origin == "docs" else Category.CI
    edits = []
    if problem.replacement:
        old, new = problem.replacement
        text = ctx.read(path)
        lines = text.splitlines() if text else []
        if 1 <= line <= len(lines) and old in lines[line - 1]:
            edits.append(TextEdit(path=path, kind="replace", line=line, old=old, new=new))
    sev = problem.severity
    if (
        origin == "docs"
        and problem.rule in (TL201, TL202, TL203, TL205)
        and ctx.readme
        and path != ctx.readme.path
        and path.lower().startswith(".github/")
    ):
        sev = Severity.MEDIUM
    return finding(
        problem.rule,
        fingerprint=f"{origin}|{path}|{raw}|{problem.key}",
        title=problem.rule.title,
        message=f"`{path}` {origin_label} `{raw}`, but {problem.detail}.",
        evidence=[ev(ctx, path, line, f"{origin_label} `{raw}`"), *problem.extra],
        fix=problem.fix,
        edits=edits,
        severity=sev,
        confidence=problem.confidence,
        category=category,
        verification="Command parsed statically and resolved against repository files; it was not executed.",
    )


class DocCommandCheck(Check):
    rules = (TL201, TL202, TL203, TL204, TL205, TL206, TL207, TL208)

    def __init__(self) -> None:
        self.steps: list[StepRecord] = []

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        verifier = CommandVerifier(ctx)
        for doc in ctx.docs:
            state = ShellState()
            for block in doc.code_blocks:
                for cmd in commands_from_block(block.lines, block.start_line, block.lang):
                    yield from self._one(ctx, verifier, cmd, state, doc.path)

    def _one(
        self,
        ctx: RepoContext,
        verifier: CommandVerifier,
        cmd: Command,
        state: ShellState,
        path: str,
    ) -> Iterator[Finding]:
        verdict = verifier.verify_command(cmd, state, "docs")
        rec = StepRecord(path, cmd.line, " ".join(cmd.argv), verdict)
        if verdict.problem:
            f = problem_to_finding(ctx, verdict.problem, path, cmd.line, " ".join(cmd.argv), "docs")
            rec.finding_id = f.id
            yield f
        self.steps.append(rec)


class CICommandCheck(Check):
    rules = (TL201, TL202, TL203, TL205, TL207, TL208, TL701)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        verifier = CommandVerifier(ctx)
        for cfg in ctx.ci:
            job_states: dict[str, ShellState] = {}
            for step in cfg.steps:
                job_state = job_states.setdefault(step.job, ShellState())
                if step.uses and ("download-artifact" in step.uses or "cache" in step.uses):
                    job_state.artifacts = True
                if step.uses and step.uses.startswith("./"):
                    local = normalize(step.uses.split("@", 1)[0])
                    if not (
                        ctx.exists(f"{local}/action.yml")
                        or ctx.exists(f"{local}/action.yaml")
                        or ctx.exists(local)
                    ):
                        yield finding(
                            TL701,
                            fingerprint=f"{cfg.path}|uses|{local}",
                            message=f"`{cfg.path}` uses the local action `{step.uses}`, but `{local}` has no action.yml.",
                            evidence=[ev(ctx, cfg.path, step.line, f"uses: {step.uses}")],
                            fix=f"Restore `{local}/action.yml` or update the `uses:` path.",
                        )
                cwd: str | None = None if step.cwd_unknown else ""
                if step.working_directory:
                    wd = step.working_directory
                    if "${{" in wd:
                        cwd = None
                    else:
                        cwd = normalize(wd)
                        if (
                            not ctx.is_dir(cwd)
                            and not ctx.looks_generated(cwd)
                            and cwd not in job_state.created
                        ):
                            yield finding(
                                TL701,
                                fingerprint=f"{cfg.path}|wd|{cwd}",
                                message=f"`{cfg.path}` runs steps in `{wd}`, which does not exist.",
                                evidence=[ev(ctx, cfg.path, step.line, f"working-directory: {wd}")],
                                fix="Fix the working-directory path.",
                            )
                            continue
                if not step.run:
                    continue
                state = job_state.fork()
                if not step.continues_shell:
                    state.cwd = cwd
                for cmd in commands_from_script(step.run, step.run_line or 1):
                    if "${{" in cmd.raw and any(
                        "${{" in a or PLACEHOLDER in a for a in cmd.argv[:2]
                    ):
                        continue
                    verdict = verifier.verify_command(cmd, state, "ci")
                    if verdict.problem:
                        yield problem_to_finding(
                            ctx,
                            verdict.problem,
                            cfg.path,
                            cmd.line if step.run_line else (step.line or 1),
                            " ".join(cmd.argv),
                            "ci",
                        )
                job_state.created |= state.created
                job_state.cloned = job_state.cloned or state.cloned
                job_state.cwd = state.cwd


class ScriptCommandCheck(Check):
    """npm scripts and Makefile recipes that reference missing things."""

    rules = (TL201, TL202, TL203)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        verifier = CommandVerifier(ctx)
        for pkg in ctx.node.packages:
            if pkg.error:
                continue
            for name, body in pkg.scripts.items():
                line = pkg.line_of(name, after="scripts") or 1
                state = ShellState(cwd=pkg.dir)
                for cmd in commands_from_script(body, line):
                    cmd.line = line
                    if (
                        cmd.argv
                        and cmd.argv[0]
                        in (
                            "node",
                            "ts-node",
                            "tsx",
                            "nodemon",
                            "bash",
                            "sh",
                            "npm",
                            "yarn",
                            "pnpm",
                            "make",
                            "python",
                            "python3",
                        )
                    ) or (cmd.argv and cmd.argv[0].startswith("./")):
                        verdict = verifier.verify_command(cmd, state, "script")
                        if verdict.problem and verdict.problem.rule in (TL201, TL202, TL203):
                            yield problem_to_finding(
                                ctx, verdict.problem, pkg.path, line, " ".join(cmd.argv), "script"
                            )
        for mk in ctx.makefiles:
            for recipe in mk.recipes:
                body = (
                    recipe.text.replace("$(MAKE)", "make")
                    .replace("${MAKE}", "make")
                    .replace("$$", "$")
                )
                body = re.sub(r"\$[({][^)}]*[)}]", PLACEHOLDER, body)
                state = ShellState(cwd=mk.dir)
                for cmd in commands_from_script(body, recipe.line):
                    if not cmd.argv:
                        continue
                    head = cmd.argv[0].rsplit("/", 1)[-1]
                    if head in (
                        "python",
                        "python3",
                        "node",
                        "bash",
                        "sh",
                        "make",
                        "npm",
                        "yarn",
                        "pnpm",
                        "docker",
                        "docker-compose",
                        "pip",
                        "pip3",
                    ) or cmd.argv[0].startswith("./"):
                        verdict = verifier.verify_command(cmd, state, "make")
                        if verdict.problem and verdict.problem.rule in (TL201, TL202, TL203, TL205):
                            yield problem_to_finding(
                                ctx,
                                verdict.problem,
                                mk.path,
                                recipe.line,
                                " ".join(cmd.argv),
                                "make",
                            )
            if mk.has_pattern_rules or mk.includes or mk.has_dynamic_targets:
                continue
            for target, prereqs in mk.prerequisites.items():
                for prereq, line in prereqs:
                    if (
                        prereq in mk.targets
                        or "$" in prereq
                        or not ("." in prereq or "/" in prereq)
                    ):
                        continue
                    rel = normalize(posixpath.join(mk.dir, prereq)) if mk.dir else normalize(prereq)
                    if ctx.exists(rel) or ctx.looks_generated(rel):
                        continue
                    yield finding(
                        TL203,
                        fingerprint=f"make-prereq|{mk.path}|{target}|{prereq}",
                        message=f"Target `{target}` in `{mk.path}` depends on `{prereq}`, which does not exist and no rule creates it.",
                        evidence=[ev(ctx, mk.path, line, f"{target}: {prereq}")],
                        category=Category.BUILD,
                        fix=f"Restore `{prereq}` or remove it from the prerequisites of `{target}`.",
                    )
