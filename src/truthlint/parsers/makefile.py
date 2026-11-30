"""Makefile structure: targets, phony declarations, recipes and includes."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_TARGET = re.compile(r"^([^\s:=#][^:=#]*?)\s*(::?)(?![=])\s*(.*)$")
_ASSIGN = re.compile(
    r"^\s*(?:export\s+|override\s+)?[A-Za-z_][A-Za-z0-9_.-]*\s*(?::{1,3}=|\?=|\+=|!=|=)"
)
_DEFINE = re.compile(r"^(?:(?:export|override|private)\s+)*define\s+(?![:?+!=])\S")
_NESTED_DEFINE = re.compile(r"^define(?:\s|$)")


@dataclass
class Recipe:
    target: str
    text: str
    line: int


@dataclass
class Makefile:
    path: str
    targets: dict[str, int] = field(default_factory=dict)
    prerequisites: dict[str, list[tuple[str, int]]] = field(default_factory=dict)
    phony: set[str] = field(default_factory=set)
    recipes: list[Recipe] = field(default_factory=list)
    includes: list[str] = field(default_factory=list)
    has_pattern_rules: bool = False
    has_dynamic_targets: bool = False

    @property
    def dir(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""

    @property
    def default_target(self) -> str | None:
        for name in self.targets:
            if not name.startswith("."):
                return name
        return None

    def defines(self, target: str) -> bool | None:
        """True/False, or None when the Makefile is too dynamic to be sure."""
        if target in self.targets:
            return True
        if self.has_pattern_rules or self.has_dynamic_targets or self.includes:
            return None
        return False


def is_makefile(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name in ("Makefile", "makefile", "GNUmakefile") or name.endswith(".mk")


def parse_makefile(text: str, path: str) -> Makefile:
    mk = Makefile(path)
    lines = text.splitlines()
    current: list[str] = []
    define_depth = 0
    i = 0
    while i < len(lines):
        raw = lines[i]
        lineno = i + 1
        # join continuation lines
        while raw.endswith("\\") and i + 1 < len(lines):
            i += 1
            raw = raw[:-1] + " " + lines[i].strip()
        i += 1
        # Multiline variables contain arbitrary text, not Makefile structure.
        # Tab-prefixed define/endef text belongs to the value or to a recipe.
        if not raw.startswith("\t"):
            s = raw.strip()
            directive = _NESTED_DEFINE if define_depth else _DEFINE
            if directive.match(s):
                define_depth += 1
                continue
            if define_depth and re.fullmatch(r"endef(?:\s+#.*)?", s):
                define_depth -= 1
                continue
        if define_depth:
            continue
        if raw.startswith("\t"):
            if current:
                body = raw.lstrip("\t").lstrip("@-+ ")
                for t in current:
                    mk.recipes.append(Recipe(t, body, lineno))
            continue
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        inc = re.match(r"^-?(?:include|sinclude)\s+(.+)$", s)
        if inc:
            mk.includes.extend(inc.group(1).split())
            current = []
            continue
        if re.match(
            r"^(ifeq|ifneq|ifdef|ifndef|else|endif|define|endef|export|unexport|vpath)\b", s
        ):
            continue
        if _ASSIGN.match(s):
            current = []
            continue
        m = _TARGET.match(s)
        if not m:
            current = []
            continue
        names = m.group(1).split()
        rest = m.group(3)
        recipe_inline = None
        if ";" in rest:
            rest, recipe_inline = rest.split(";", 1)
        prereqs = [p for p in rest.split() if p != "|"]
        if names and names[0] == ".PHONY":
            mk.phony.update(prereqs)
            current = []
            continue
        current = []
        for name in names:
            if "%" in name:
                mk.has_pattern_rules = True
                continue
            if "$" in name:
                mk.has_dynamic_targets = True
                continue
            mk.targets.setdefault(name, lineno)
            mk.prerequisites.setdefault(name, []).extend((p, lineno) for p in prereqs)
            current.append(name)
        if recipe_inline and recipe_inline.strip():
            for t in current:
                mk.recipes.append(Recipe(t, recipe_inline.strip(), lineno))
    return mk
