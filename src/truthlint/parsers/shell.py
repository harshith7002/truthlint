"""Extract simple commands from shell snippets without ever executing them."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

PLACEHOLDER = "__TRUTHLINT_PLACEHOLDER__"

SHELL_LANGS = {
    "bash",
    "sh",
    "shell",
    "zsh",
    "fish",
    "console",
    "shell-session",
    "terminal",
    "shellsession",
}
PROMPT_LANGS = {"console", "shell-session", "terminal", "shellsession"}
UNTYPED_LANGS = {"", "text", "txt", "plaintext", "none"}

# Commands that make a line in an *untyped* code block look like a shell command.
KNOWN_HEADS = {
    "apt",
    "apt-get",
    "brew",
    "bun",
    "bundle",
    "cargo",
    "cd",
    "chmod",
    "composer",
    "conda",
    "cp",
    "curl",
    "deno",
    "docker",
    "docker-compose",
    "export",
    "gem",
    "git",
    "go",
    "gradle",
    "helm",
    "hatch",
    "kubectl",
    "make",
    "mkdir",
    "mvn",
    "mv",
    "node",
    "npm",
    "npx",
    "nox",
    "pdm",
    "php",
    "pip",
    "pip3",
    "pipenv",
    "pipx",
    "pnpm",
    "poetry",
    "pre-commit",
    "pytest",
    "python",
    "python3",
    "py",
    "rake",
    "rails",
    "ruby",
    "rustup",
    "sh",
    "bash",
    "source",
    "tox",
    "ts-node",
    "tsx",
    "uv",
    "uvx",
    "virtualenv",
    "wget",
    "yarn",
    "./gradlew",
    "./mvnw",
}

_PROMPT = re.compile(r"^(?:\([^)]*\)\s*)?(?:[\w.-]+@[\w.-]+(?::[^$#]*)?)?[$%]\s+")
_PLACEHOLDERS = [
    re.compile(r"\$\{\{.*?\}\}"),  # GitHub Actions expressions
    re.compile(r"\$\([^()]*\)"),  # command substitution
    re.compile(r"`[^`\n]*`"),  # backtick command substitution
    re.compile(r"\{\{.*?\}\}"),  # templating
    re.compile(r"<[A-Za-z][^<>\n]*>"),  # <your-value>
    re.compile(r"(?<=\s)\[[a-z][a-z0-9 _-]*\](?=\s|$)"),  # [optional-arg] in usage lines
]
_SEPARATORS = {";", "&&", "||", "|", "&", "(", ")", ";;", "|&"}
_REDIRECTS = {">", ">>", "<", "<<", ">&", "&>", "<&", ">|", "<<<"}
_PUNCTUATION = ";&|<>()"
# shlex strips quotes, so compare its separators to the unquoted operators before using guards.
_OPERATORS = re.compile(r"""\\.|'[^']*'|"(?:\\.|[^"\\])*"|#.*|([;&|<>()]+)""")
_WRAPPERS = {"sudo", "time", "exec", "nohup", "command", "builtin", "noglob"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


@dataclass
class Command:
    argv: list[str]
    raw: str
    line: int
    guarded_paths: tuple[str, ...] = ()


def substitute_placeholders(text: str) -> str:
    for rx in _PLACEHOLDERS:
        text = rx.sub(PLACEHOLDER, text)
    return text


def split_commands(text: str) -> list[list[str]]:
    """Split one logical shell line into simple commands (argv lists)."""
    parts = _command_parts(substitute_placeholders(text))
    return [argv for words, _ in parts if (argv := normalize_argv(words))]


def _command_parts(text: str) -> list[tuple[list[str], str]]:
    """Split a shell line while retaining the operator after each command."""
    lex = shlex.shlex(text, posix=True, punctuation_chars=_PUNCTUATION)
    lex.whitespace_split = True
    lex.commenters = "#"
    try:
        tokens = list(lex)
    except ValueError:
        return []
    parts: list[tuple[list[str], str]] = []
    current: list[str] = []
    skip_next = False
    for tok in tokens:
        if skip_next:
            skip_next = False
            continue
        if tok in _SEPARATORS:
            parts.append((current, tok))
            current = []
            continue
        if tok in _REDIRECTS or (tok and set(tok) <= set("<>&|") and tok not in _SEPARATORS):
            if current and current[-1].isdigit():
                current.pop()
            skip_next = True
            continue
        current.append(tok)
    if current:
        parts.append((current, ""))
    return parts


def _existence_test(words: list[str]) -> str | None:
    match words:
        case ["test", flag, path] | ["[", flag, path, "]"] | ["[[", flag, path, "]]"]:
            if flag in ("-e", "-f", "-d") and path and not has_placeholder(path):
                return path
    return None


def _commands_on_line(text: str, line: int) -> list[Command]:
    masked = substitute_placeholders(text)
    parts = _command_parts(masked)
    operators = [op for _, op in parts if op]
    track_guards = "&&" in operators and operators == [
        match[1] for match in _OPERATORS.finditer(masked) if match[1] in _SEPARATORS
    ]
    guarded: list[str] = []
    result: list[Command] = []
    ambiguous = False
    for words, after in parts:
        argv = normalize_argv(words)
        if argv:
            result.append(Command(argv, text, line, tuple(guarded)))
        if not track_guards or after != "&&":
            guarded.clear()
            # A test to the right of || may be skipped even if a later && command runs.
            ambiguous = after not in (";", ";;", "&")
            continue
        if argv and argv[0] in ("cd", "pushd", "popd", ".", "source", "eval"):
            guarded.clear()
        if not ambiguous and (path := _existence_test(words)) is not None:
            guarded.append(path)
    return result


def normalize_argv(argv: list[str]) -> list[str]:
    """Drop leading VAR=value assignments and wrappers like sudo / env."""
    i = 0
    while i < len(argv):
        tok = argv[i]
        if _ASSIGN.match(tok):
            i += 1
        elif tok in _WRAPPERS:
            i += 1
            while i < len(argv) and argv[i].startswith("-"):
                i += 1
        elif tok == "env":
            i += 1
            while i < len(argv) and (argv[i].startswith("-") or _ASSIGN.match(argv[i])):
                i += 1
        else:
            break
    return argv[i:]


def logical_lines(lines: list[str], start_line: int) -> list[tuple[int, str]]:
    """Join backslash continuations; returns (line_number, text)."""
    out: list[tuple[int, str]] = []
    buf: list[str] = []
    first = start_line
    for offset, raw in enumerate(lines):
        line = raw.rstrip()
        if not buf:
            first = start_line + offset
        if line.endswith("\\") and not line.endswith("\\\\"):
            buf.append(line[:-1])
            continue
        buf.append(line)
        out.append((first, " ".join(part.strip() for part in buf)))
        buf = []
    if buf:
        out.append((first, " ".join(part.strip() for part in buf)))
    return out


def commands_from_block(lines: list[str], start_line: int, lang: str) -> list[Command]:
    """Commands documented in a fenced code block.

    Conservative by design: in prompt-style blocks only prompt lines count, and in
    untyped blocks only lines starting with a well-known command are considered.
    """
    lang = lang.lower()
    if lang not in SHELL_LANGS and lang not in UNTYPED_LANGS:
        return []
    joined = logical_lines(lines, start_line)
    has_prompts = any(_PROMPT.match(t.lstrip()) for _, t in joined)
    result: list[Command] = []
    for lineno, text in joined:
        s = text.strip()
        if not s or s.startswith("#"):
            continue
        pm = _PROMPT.match(s)
        if pm:
            s = s[pm.end() :]
        elif has_prompts or lang in PROMPT_LANGS:
            continue  # command output, not a command
        if lang in UNTYPED_LANGS:
            head = s.split(maxsplit=1)[0] if s.split() else ""
            if head not in KNOWN_HEADS:
                continue
        if any(ch in s for ch in "├└│"):
            continue
        result.extend(_commands_on_line(s, lineno))
    return result


def commands_from_script(text: str, start_line: int = 1) -> list[Command]:
    """Commands in a plain script body (CI ``run:``, Makefile recipe, npm script)."""
    result: list[Command] = []
    for lineno, line in logical_lines(text.splitlines(), start_line):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        result.extend(_commands_on_line(s, lineno))
    return result


def has_placeholder(token: str) -> bool:
    return PLACEHOLDER in token or "$" in token or "*" in token or "?" in token or "~" in token
