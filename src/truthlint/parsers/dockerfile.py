"""Dockerfile parsing (instructions, ARG resolution, stages)."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field


@dataclass
class Instruction:
    cmd: str
    args: str
    line: int


@dataclass
class Stage:
    image: str
    alias: str | None
    line: int


@dataclass
class Dockerfile:
    path: str
    instructions: list[Instruction] = field(default_factory=list)
    args: dict[str, str] = field(default_factory=dict)
    stages: list[Stage] = field(default_factory=list)
    global_args: dict[str, str] = field(default_factory=dict)

    @property
    def dir(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""

    def resolve(self, text: str) -> str:
        return resolve_vars(text, self.args)

    def resolve_from(self, text: str) -> str:
        """Resolve simple references to ARG defaults declared before the first FROM."""
        if re.search(r"\$\{[^}]*[:+-]", text):
            return text
        return resolve_vars(text, self.global_args)

    def of(self, *cmds: str) -> list[Instruction]:
        return [i for i in self.instructions if i.cmd in cmds]


_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::?[-+]([^}]*))?\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def resolve_vars(text: str, values: dict[str, str]) -> str:
    def repl(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(3)
        if name in values and values[name] != "":
            return values[name]
        if m.group(2) is not None:
            return m.group(2)
        return m.group(0)

    return _VAR.sub(repl, text)


def is_dockerfile(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    lower = name.lower()
    return lower == "dockerfile" or lower.startswith("dockerfile.") or lower.endswith(".dockerfile")


def parse_dockerfile(text: str, path: str) -> Dockerfile:
    df = Dockerfile(path)
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        start = i + 1
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        buf = stripped
        while buf.endswith("\\") and i + 1 < len(lines):
            i += 1
            nxt = lines[i].strip()
            if nxt.startswith("#"):
                continue
            buf = buf[:-1].rstrip() + " " + nxt
        i += 1
        parts = buf.split(None, 1)
        cmd = parts[0].upper()
        args = parts[1] if len(parts) > 1 else ""
        # heredoc bodies (RUN <<EOF ... EOF) are skipped
        hd = re.search(r"<<-?\s*['\"]?([A-Za-z_]+)['\"]?", args)
        if hd and cmd in ("RUN", "COPY"):
            term = hd.group(1)
            while i < len(lines) and lines[i].strip() != term:
                i += 1
            i += 1
        df.instructions.append(Instruction(cmd, args, start))
        if cmd == "ARG":
            for token in args.split():
                if "=" in token:
                    k, v = token.split("=", 1)
                    v = v.strip("\"'")
                    df.args.setdefault(k, v)
                    if not df.stages:
                        df.global_args[k] = v
                else:
                    df.args.setdefault(token, "")
                    if not df.stages:
                        df.global_args.setdefault(token, "")
        elif cmd == "ENV":
            # ENV values are visible to later instructions; useful for version vars
            for k, v in parse_env_pairs(args).items():
                df.args.setdefault(k, v)
        elif cmd == "FROM":
            tokens = [t for t in args.split() if not t.startswith("--")]
            if tokens:
                alias = tokens[2] if len(tokens) >= 3 and tokens[1].lower() == "as" else None
                df.stages.append(Stage(tokens[0], alias, start))
    return df


def parse_env_pairs(args: str) -> dict[str, str]:
    try:
        tokens = shlex.split(args)
    except ValueError:
        return {}
    if tokens and "=" not in tokens[0] and len(tokens) >= 2:
        return {tokens[0]: " ".join(tokens[1:])}
    out = {}
    for t in tokens:
        if "=" in t:
            k, v = t.split("=", 1)
            out[k] = v
    return out


def exec_or_shell(args: str) -> list[str]:
    """argv for CMD/ENTRYPOINT/RUN/COPY in either JSON (exec) or shell form."""
    s = args.strip()
    if s.startswith("["):
        try:
            val = json.loads(s)
            if isinstance(val, list) and all(isinstance(x, str) for x in val):
                return val
        except json.JSONDecodeError:
            pass
    try:
        return shlex.split(s)
    except ValueError:
        return s.split()


def image_tag(image: str) -> tuple[str, str | None]:
    """'python:3.11-slim' -> ('python', '3.11-slim'); strips registry/digest."""
    image = image.split("@", 1)[0]
    name, _, tag = image.rpartition(":")
    if not name or "/" in tag:
        return image.rsplit("/", 1)[-1], None
    return name.rsplit("/", 1)[-1], tag
