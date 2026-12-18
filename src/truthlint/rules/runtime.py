"""Runtime version consistency (Python, Node and Go) across manifests, docs, Docker and CI."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterator
from dataclasses import dataclass

from ..context import RepoContext
from ..models import Category, Confidence, Finding, Severity, TextEdit
from ..parsers.dockerfile import image_tag
from ..parsers.lines import toml_key_line
from ..parsers.markdown import MarkdownDoc
from ..parsers.versions import NodeRange, PySpec, fmt_minor, parse_numeric
from .base import Check, RuleInfo, ev, finding, register

_TOOL_TARGET_FLOORS = {
    "ruff target-version": (3, 7),
    "mypy python_version": (3, 9),
}

TL101 = register(
    RuleInfo(
        "TL101",
        "Python version contradiction",
        Category.RUNTIME,
        Severity.HIGH,
        "A Python version stated in docs, Docker, CI or pin files is not allowed by the project's declared Python constraint.",
        "Installers enforce requires-python. When another file disagrees, users or deployments end up on an interpreter the project refuses (or was never tested on).",
    )
)
TL102 = register(
    RuleInfo(
        "TL102",
        "Node.js version contradiction",
        Category.RUNTIME,
        Severity.HIGH,
        "A Node.js version in docs, Docker, CI or .nvmrc is not allowed by package.json engines.node (or by the documented minimum).",
        "engines.node is the contract package managers check. Drifting pins make local, CI and production behave differently.",
    )
)
TL103 = register(
    RuleInfo(
        "TL103",
        "Container runtime differs from local pin",
        Category.CONTAINERS,
        Severity.LOW,
        "The Docker base image runs a different runtime minor version than the local pin file (.python-version, .nvmrc, ...).",
        "Bugs that only reproduce in production are often runtime-version drift between the container and developer machines.",
    )
)
TL104 = register(
    RuleInfo(
        "TL104",
        "Declared minimum runtime is never tested in CI",
        Category.CI,
        Severity.LOW,
        "CI pins concrete runtime versions, none of which is the lowest version the project claims to support.",
        "Support for the lower bound is a claim nobody verifies; syntax or API usage from newer versions slips in unnoticed.",
    )
)
TL105 = register(
    RuleInfo(
        "TL105",
        "Go version contradiction",
        Category.RUNTIME,
        Severity.HIGH,
        "A numeric Go version selected by an official golang image or GitHub Actions setup-go step is lower than the go directive in the root go.mod. Unresolved expressions and ambiguous versions are skipped.",
        "A configured toolchain below the module's minimum may fail to build it or require an automatic toolchain download.",
    )
)

MIN_CONTEXT = re.compile(
    r"\b(requires?|required|requirements?|minimum|at least|need(?:s|ed)?|prerequisites?|supports?|compatible|install)\b",
    re.I,
)
SECTION_CONTEXT = re.compile(
    r"(requirement|prerequisite|install|getting started|quick ?start|setup|set up|dependencies|development|usage)",
    re.I,
)
PY_CLAIM = re.compile(
    r"\bpython\s*(?:version\s*)?(>=|≥|>|~=|\^)?\s*v?(3\.\d{1,2})(?:\.\d+)?(?!\.\d)\s*(\+|\s*(?:or|and)\s+(?:newer|later|higher|above|greater|up))?",
    re.I,
)
NODE_CLAIM = re.compile(
    r"\bnode(?:\.?js)?\s*(?:version\s*)?(>=|≥|>|\^|~)?\s*v?(\d{1,2})(?:\.\d+){0,2}(?![\d.])\s*(\+|\s*(?:or|and)\s+(?:newer|later|higher|above|greater|up))?",
    re.I,
)
PY_BADGE = re.compile(r"badge/python-v?(3\.\d{1,2})(%2B|\+)?[-_]", re.I)
NODE_BADGE = re.compile(
    r"badge/node(?:\.?js)?-v?(?:%3E%3D|>=)?(\d{1,2})(?:\.\d+)*(%2B|\+)?[-_]", re.I
)

_GO_MINOR = r"[1-9][0-9]*\.(?:0|[1-9][0-9]*)"
_GO_PATCH = r"\.(?:0|[1-9][0-9]*)"
_GO_RELEASE = re.compile(rf"{_GO_MINOR}(?:{_GO_PATCH})?")
_GO_DOCKER_TAG = re.compile(rf"{_GO_RELEASE.pattern}(?:-[a-zA-Z0-9][a-zA-Z0-9.-]*)?")
_GO_CI_VERSION = re.compile(rf"v?{_GO_MINOR}(?:{_GO_PATCH}|\.[xX*])?")
_GO_IMAGES = {
    "golang",
    "library/golang",
    "docker.io/golang",
    "docker.io/library/golang",
    "index.docker.io/golang",
    "index.docker.io/library/golang",
}


@dataclass
class Claim:
    source: str
    kind: str  # "min" | "exact"
    path: str
    line: int | None
    version: tuple[int, ...]
    snippet: str


def _doc_candidates(ctx: RepoContext) -> list[MarkdownDoc]:
    out = []
    for d in ctx.docs:
        low = d.path.lower()
        name = low.rsplit("/", 1)[-1]
        if name.startswith("readme") or re.search(
            r"install|setup|getting|quick|contribut|develop", name
        ):
            out.append(d)
    return out


def _doc_claims(
    ctx: RepoContext, rx: re.Pattern[str], badge: re.Pattern[str], runtime: str
) -> list[Claim]:
    claims: list[Claim] = []
    for doc in _doc_candidates(ctx):
        for lineno, text in doc.prose:
            seen_line = False
            for m in badge.finditer(text):
                v = parse_numeric(m.group(1))
                if v:
                    claims.append(
                        Claim(f"{doc.path} badge", "min", doc.path, lineno, v, m.group(0))
                    )
                    seen_line = True
            if seen_line:
                continue
            for m in rx.finditer(text):
                op, ver, plus = m.group(1), m.group(2), m.group(3)
                v = parse_numeric(ver)
                if not v:
                    continue
                if runtime == "node" and not (4 <= v[0] <= 40):
                    continue
                sections = " / ".join(doc.section_path(lineno))
                is_min = (
                    bool(op or plus)
                    or bool(MIN_CONTEXT.search(text))
                    or bool(SECTION_CONTEXT.search(sections))
                )
                if not is_min:
                    continue  # a bare mention ("tested on Python 3.12") is not a requirement claim
                if op == ">":
                    v = (v[0], v[1] + 1) if runtime == "python" else (v[0] + 1,)
                claims.append(Claim(doc.path, "min", doc.path, lineno, v, m.group(0).strip()))
                break
    return claims


def _first_line(text: str | None) -> tuple[str, int] | None:
    if text is None:
        return None
    for i, line in enumerate(text.splitlines(), start=1):
        s = line.split("#", 1)[0].strip()
        if s:
            return s, i
    return None


def _pin_claims(ctx: RepoContext, runtime: str) -> list[Claim]:
    claims: list[Claim] = []
    names = (".python-version",) if runtime == "python" else (".nvmrc", ".node-version")
    for name in names:
        got = _first_line(ctx.read(name)) if ctx.exists(name) else None
        if got:
            raw, line = got
            raw_clean = re.sub(r"^(?:pypy|python-?|cpython-?)", "", raw, flags=re.I)
            v = parse_numeric(raw_clean)
            if runtime == "node" and raw.lower().startswith("lts/"):
                rng = NodeRange.parse(raw)
                v = (rng.min_major(),) if rng and rng.min_major() is not None else None
            if v:
                claims.append(Claim(name, "exact", name, line, v, raw))
    tv = ctx.read(".tool-versions") if ctx.exists(".tool-versions") else None
    if tv:
        key = "python" if runtime == "python" else "nodejs"
        for i, line in enumerate(tv.splitlines(), start=1):
            parts = line.split()
            if len(parts) >= 2 and parts[0] in (key, "node" if runtime == "node" else key):
                v = parse_numeric(parts[1])
                if v:
                    claims.append(
                        Claim(".tool-versions", "exact", ".tool-versions", i, v, line.strip())
                    )
    for name in ("mise.toml", ".mise.toml"):
        text = ctx.read(name) if ctx.exists(name) else None
        if not text:
            continue
        try:
            tools = tomllib.loads(text).get("tools")
        except tomllib.TOMLDecodeError:
            continue
        raw = tools.get(runtime) if isinstance(tools, dict) else None
        if isinstance(raw, str) and re.fullmatch(r"v?[0-9]+(?:\.[0-9]+){0,2}", raw):
            v = parse_numeric(raw)
            if v:
                claims.append(
                    Claim(name, "exact", name, toml_key_line(text, "tools", runtime), v, raw)
                )
    if runtime == "python" and ctx.exists("runtime.txt"):
        got = _first_line(ctx.read("runtime.txt"))
        if got and got[0].lower().startswith("python-"):
            v = parse_numeric(got[0][7:])
            if v:
                claims.append(Claim("runtime.txt", "exact", "runtime.txt", got[1], v, got[0]))
    if runtime == "node":
        for pkg in ctx.node.packages:
            if pkg.volta_node:
                v = parse_numeric(pkg.volta_node)
                if v:
                    claims.append(
                        Claim(
                            f"{pkg.path} volta",
                            "exact",
                            pkg.path,
                            pkg.line_of("node", after="volta"),
                            v,
                            pkg.volta_node,
                        )
                    )
    return claims


def _docker_claims(ctx: RepoContext, runtime: str) -> list[Claim]:
    claims: list[Claim] = []
    for df in ctx.dockerfiles:
        for stage in df.stages:
            image = df.resolve_from(stage.image) if runtime == "go" else df.resolve(stage.image)
            name, tag = image_tag(image)
            if not tag or "$" in tag:
                continue
            v = None
            if runtime == "go":
                # When a digest is present the tag alone cannot identify the image.
                if "@" in image or "$" in image:
                    continue
                repository = image.rsplit(":", 1)[0]
                if repository in _GO_IMAGES and _GO_DOCKER_TAG.fullmatch(tag):
                    v = parse_numeric(tag)
            elif name == runtime:
                v = parse_numeric(tag)
            elif runtime == "python":
                m = re.search(r"python(3\.\d+)", tag)
                v = parse_numeric(m.group(1)) if m else None
            if v and (runtime == "node" or len(v) >= 2):
                source = (
                    f"{df.path} ({stage.alias})" if runtime == "go" and stage.alias else df.path
                )
                claims.append(Claim(source, "exact", df.path, stage.line, v, image))
    return claims


def _ci_claims(ctx: RepoContext, runtime: str) -> list[Claim]:
    claims = []
    for cfg in ctx.ci:
        for c in cfg.runtime_claims:
            if c.runtime != runtime:
                continue
            raw = c.raw.strip()
            if runtime == "python" and re.match(r"^(pypy|graalpy)", raw, re.I):
                continue
            if runtime == "go" and not _GO_CI_VERSION.fullmatch(raw):
                continue
            v = parse_numeric(raw.lstrip("v"))
            if not v or (runtime == "python" and len(v) < 2):
                continue
            if raw.endswith((".x", "-dev")) and runtime == "python":
                pass
            claims.append(Claim(f"{c.path} ({c.via})", "exact", c.path, c.line, v, raw))
    return claims


def _go_minimum(ctx: RepoContext) -> Claim | None:
    if "go.mod" not in ctx.file_set:
        return None
    text = ctx.read("go.mod")
    if not text:
        return None
    minimum = None
    for line_number, line in enumerate(text.splitlines(), start=1):
        parts = line.split("//", 1)[0].split()
        if not parts or parts[0] != "go":
            continue
        if minimum is not None or len(parts) != 2 or not _GO_RELEASE.fullmatch(parts[1]):
            return None
        version = parse_numeric(parts[1])
        if version:
            minimum = Claim("go.mod", "min", "go.mod", line_number, version, parts[1])
    return minimum


class GoRuntimeCheck(Check):
    rules = (TL105,)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        minimum = _go_minimum(ctx)
        if minimum is None:
            return
        for claim in _docker_claims(ctx, "go") + _ci_claims(ctx, "go"):
            # A floating minor selector (e.g. 1.22) may include a suitable patch.
            if claim.version >= minimum.version[: len(claim.version)]:
                continue
            version = ".".join(str(part) for part in claim.version)
            yield finding(
                TL105,
                fingerprint=f"{claim.source}|{claim.snippet}",
                message=f"{claim.source} selects Go {version}, below the Go {minimum.snippet} minimum in go.mod.",
                evidence=[
                    ev(ctx, claim.path, claim.line, f"selects Go via {claim.snippet!r}"),
                    ev(ctx, minimum.path, minimum.line, f"declares go {minimum.snippet}"),
                ],
                confidence=Confidence.HIGH,
                fix=f"Use Go {minimum.snippet} or newer in {claim.path}.",
            )


def _replace_version_edit(ctx: RepoContext, claim: Claim, new_version: str) -> list[TextEdit]:
    """Swap the version inside the claim's own snippet, nothing else on the line."""
    if claim.line is None:
        return []
    text = ctx.read(claim.path)
    if text is None:
        return []
    lines = text.splitlines()
    if not (1 <= claim.line <= len(lines)):
        return []
    line = lines[claim.line - 1]
    old_ver = ".".join(str(x) for x in claim.version)
    if claim.snippet not in line or old_ver not in claim.snippet:
        return []
    new_snippet = claim.snippet.replace(old_ver, new_version, 1)
    return [
        TextEdit(
            path=claim.path, kind="replace", line=claim.line, old=claim.snippet, new=new_snippet
        )
    ]


def _pin_edit(ctx: RepoContext, claim: Claim, new_version: str) -> list[TextEdit]:
    if claim.source in (".python-version", ".nvmrc", ".node-version") and claim.line:
        return [
            TextEdit(
                path=claim.path, kind="replace", line=claim.line, old=claim.snippet, new=new_version
            )
        ]
    return _replace_version_edit(ctx, claim, new_version)


class PythonRuntimeCheck(Check):
    rules = (TL101, TL103, TL104)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        meta = ctx.python
        spec: PySpec | None = None
        ref_ev = None
        if meta.requires_python:
            raw, path, line = meta.requires_python
            spec = PySpec.parse(raw)
            if spec is None:
                ctx.note(path, f"could not interpret Python constraint {raw!r}")
            else:
                ref_ev = ev(ctx, path, line, f"declares requires-python {raw!r}")
        doc_claims = _doc_claims(ctx, PY_CLAIM, PY_BADGE, "python")
        exact_claims = (
            _pin_claims(ctx, "python") + _docker_claims(ctx, "python") + _ci_claims(ctx, "python")
        )
        ref_is_doc = False
        if spec is None and doc_claims:
            c = doc_claims[0]
            spec = PySpec.parse(f">={fmt_minor(c.version)}")
            ref_ev = ev(
                ctx, c.path, c.line, f"documents Python {fmt_minor(c.version)}+ as the requirement"
            )
            ref_is_doc = True
            doc_claims = doc_claims[1:]
        if spec is None or ref_ev is None:
            yield from _drift(ctx, exact_claims, "Python")
            return
        spec_min = spec.min_minor()
        allowed = spec.allowed_minors()
        conf = Confidence.MEDIUM if ref_is_doc else Confidence.HIGH

        # Documentation minimum claims vs declared minimum
        for c in doc_claims:
            cmin = (c.version[0], c.version[1])
            if spec_min is None or cmin == spec_min:
                continue
            lower = cmin < spec_min
            yield finding(
                TL101,
                fingerprint=f"doc|{c.path}|{fmt_minor(cmin)}",
                message=(
                    f"{c.path} says Python {fmt_minor(cmin)}+ is enough, but the project requires "
                    f"{spec.raw!s} (minimum {fmt_minor(spec_min)}). Users following the docs on "
                    f"Python {fmt_minor(cmin)} will be refused by pip."
                    if lower
                    else f"{c.path} says Python {fmt_minor(cmin)}+ is required, but the declared constraint "
                    f"{spec.raw!s} allows Python {fmt_minor(spec_min)}. One of them is out of date."
                ),
                evidence=[ev(ctx, c.path, c.line, f"claims Python {fmt_minor(cmin)}+"), ref_ev],
                severity=Severity.HIGH if lower else Severity.MEDIUM,
                confidence=conf if lower else Confidence.MEDIUM,
                category=Category.DOCUMENTATION,
                fix=f"Make the docs and the declared constraint agree (state Python {fmt_minor(spec_min)}+ in {c.path}, or raise the constraint).",
                edits=_replace_version_edit(ctx, c, fmt_minor(spec_min)),
            )

        for c in exact_claims:
            if spec.allows_minor(c.version):
                continue
            target = (
                spec_min
                if c.version[:2] < (spec_min or (0, 0))
                else (allowed[-1] if allowed else spec_min)
            )
            is_ci = c.path.startswith(".github/") or c.path.endswith(".gitlab-ci.yml")
            is_docker = "dockerfile" in c.path.lower()
            sev = Severity.HIGH if (is_docker or c.source == "runtime.txt") else Severity.MEDIUM
            where = "The Docker image" if is_docker else ("CI" if is_ci else c.source)
            yield finding(
                TL101,
                fingerprint=f"exact|{c.source}|{c.snippet}",
                message=(
                    f"{where} uses Python {'.'.join(map(str, c.version))}, which the project's constraint "
                    f"{spec.raw} does not allow."
                    + (
                        " The CI job is testing an interpreter users cannot install the package on."
                        if is_ci
                        else ""
                    )
                ),
                evidence=[ev(ctx, c.path, c.line, f"uses Python {c.snippet}"), ref_ev],
                severity=sev,
                confidence=conf,
                category=Category.CI
                if is_ci
                else (Category.CONTAINERS if is_docker else Category.RUNTIME),
                fix=(
                    f"Use Python {fmt_minor(target)} in {c.path}"
                    if target
                    else f"Align {c.path} with {spec.raw}"
                )
                + (" (update the matrix entry)." if is_ci else "."),
                edits=[]
                if (is_ci or not target)
                else (
                    _pin_edit(ctx, c, fmt_minor(target))
                    if not is_docker
                    else _replace_version_edit(ctx, c, fmt_minor(target))
                ),
            )

        for minor, path, line in ctx.python.classifier_versions:
            if not spec.allows_minor(minor):
                yield finding(
                    TL101,
                    fingerprint=f"classifier|{fmt_minor(minor)}",
                    message=f"The package advertises Python {fmt_minor(minor)} in its classifiers, but {spec.raw} excludes it.",
                    evidence=[
                        ev(ctx, path, line, f"classifier for Python {fmt_minor(minor)}"),
                        ref_ev,
                    ],
                    severity=Severity.LOW,
                    confidence=conf,
                    fix=f"Remove the 'Programming Language :: Python :: {fmt_minor(minor)}' classifier.",
                )
        for label, minor, path, line in ctx.python.tool_targets:
            floor = _TOOL_TARGET_FLOORS.get(label)
            if spec_min is None or minor <= spec_min or minor == floor:
                continue
            lowest_target = max(spec_min, floor or spec_min)
            yield finding(
                TL101,
                fingerprint=f"tool|{label}",
                message=(
                    f"{label} is {fmt_minor(minor)} but the project supports Python {fmt_minor(spec_min)}. "
                    f"Check whether the configured target can cover Python {fmt_minor(spec_min)}."
                ),
                evidence=[ev(ctx, path, line, f"{label} = {fmt_minor(minor)}"), ref_ev],
                severity=Severity.LOW,
                confidence=Confidence.HIGH,
                category=Category.BUILD,
                fix=f"Select Python {fmt_minor(lowest_target)} for {label}.",
            )

        yield from _drift(ctx, [c for c in exact_claims if spec.allows_minor(c.version)], "Python")

        ci = [
            c
            for c in exact_claims
            if c.path.startswith(".github/") or c.path.endswith(".gitlab-ci.yml")
        ]
        if spec_min and ci and not ref_is_doc:
            tested = {c.version[:2] for c in ci}
            if spec_min not in tested and min(tested) > spec_min:
                yield finding(
                    TL104,
                    fingerprint=f"python|{fmt_minor(spec_min)}",
                    message=(
                        f"The project claims Python {fmt_minor(spec_min)} support, but CI only tests "
                        f"{', '.join(sorted(fmt_minor(t) for t in tested))}."
                    ),
                    evidence=[
                        ref_ev,
                        *[ev(ctx, c.path, c.line, f"tests Python {c.snippet}") for c in ci[:3]],
                    ],
                    confidence=Confidence.MEDIUM,
                    fix=f"Add Python {fmt_minor(spec_min)} to the CI matrix, or raise the declared minimum.",
                )


def _drift(ctx: RepoContext, claims: list[Claim], label: str) -> Iterator[Finding]:
    pins = [
        c
        for c in claims
        if c.source
        in (".python-version", ".nvmrc", ".node-version", ".tool-versions", "runtime.txt")
    ]
    dockers = [c for c in claims if "dockerfile" in c.path.lower()]
    if not pins or not dockers:
        return
    pin = pins[0]
    depth = 2 if label == "Python" else 1
    for d in dockers:
        if (
            d.version[:depth] != pin.version[:depth]
            and len(d.version) >= depth
            and len(pin.version) >= depth
        ):
            pv = ".".join(map(str, pin.version[:depth]))
            dv = ".".join(map(str, d.version[:depth]))
            yield finding(
                TL103,
                fingerprint=f"{label}|{d.path}|{pin.path}",
                message=f"Developers run {label} {pv} ({pin.path}) but the container runs {label} {dv}.",
                evidence=[
                    ev(ctx, d.path, d.line, f"base image {d.snippet}"),
                    ev(ctx, pin.path, pin.line, f"local pin {pin.snippet}"),
                ],
                confidence=Confidence.HIGH,
                fix=f"Use the same {label} version in {d.path} and {pin.path}.",
                edits=_replace_version_edit(ctx, d, pv),
            )


class NodeRuntimeCheck(Check):
    rules = (TL102, TL103, TL104)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        rng: NodeRange | None = None
        ref_ev = None
        ref_is_doc = False
        root = ctx.node.root_package
        pkgs = [root] if root else [p for p in ctx.node.packages if not p.error]
        for pkg in pkgs:
            if pkg and pkg.engines_node:
                rng = NodeRange.parse(pkg.engines_node)
                if rng:
                    ref_ev = ev(
                        ctx,
                        pkg.path,
                        pkg.line_of("node", after="engines"),
                        f"declares engines.node {pkg.engines_node!r}",
                    )
                    break
                ctx.note(pkg.path, f"could not interpret engines.node {pkg.engines_node!r}")
        if not ctx.node.packages and not ctx.exists(".nvmrc"):
            return
        doc_claims = _doc_claims(ctx, NODE_CLAIM, NODE_BADGE, "node")
        exact = _pin_claims(ctx, "node") + _docker_claims(ctx, "node") + _ci_claims(ctx, "node")
        if rng is None and doc_claims:
            c = doc_claims[0]
            rng = NodeRange.parse(f">={c.version[0]}")
            ref_ev = ev(
                ctx, c.path, c.line, f"documents Node.js {c.version[0]}+ as the requirement"
            )
            ref_is_doc = True
            doc_claims = doc_claims[1:]
        if rng is None or ref_ev is None:
            yield from _drift(ctx, exact, "Node.js")
            return
        rmin = rng.min_major()
        conf = Confidence.MEDIUM if ref_is_doc else Confidence.HIGH
        for c in doc_claims:
            if rmin is None or c.version[0] == rmin:
                continue
            lower = c.version[0] < rmin
            yield finding(
                TL102,
                fingerprint=f"doc|{c.path}|{c.version[0]}",
                message=(
                    f"{c.path} says Node.js {c.version[0]}+ works, but engines.node is {rng.raw!r} (minimum {rmin})."
                    if lower
                    else f"{c.path} says Node.js {c.version[0]}+ is required, but engines.node {rng.raw!r} allows Node.js {rmin}."
                ),
                evidence=[ev(ctx, c.path, c.line, f"claims Node.js {c.version[0]}+"), ref_ev],
                severity=Severity.HIGH if lower else Severity.MEDIUM,
                confidence=conf if lower else Confidence.MEDIUM,
                category=Category.DOCUMENTATION,
                fix=f"State Node.js {rmin}+ in {c.path}, or change engines.node.",
                edits=_replace_version_edit(ctx, c, str(rmin)),
            )
        for c in exact:
            if rng.allows(c.version):
                continue
            is_ci = c.path.startswith(".github/") or c.path.endswith(".gitlab-ci.yml")
            is_docker = "dockerfile" in c.path.lower()
            target = rmin if (rmin is not None and c.version[0] < rmin) else None
            yield finding(
                TL102,
                fingerprint=f"exact|{c.source}|{c.snippet}",
                message=f"{'The Docker image' if is_docker else ('CI' if is_ci else c.source)} uses Node.js {c.snippet}, which engines.node {rng.raw!r} does not allow.",
                evidence=[ev(ctx, c.path, c.line, f"uses Node.js {c.snippet}"), ref_ev],
                severity=Severity.HIGH if is_docker else Severity.MEDIUM,
                confidence=conf,
                category=Category.CI
                if is_ci
                else (Category.CONTAINERS if is_docker else Category.RUNTIME),
                fix=f"Use Node.js {target if target is not None else 'a version allowed by engines.node'} in {c.path}.",
                edits=[] if (is_ci or target is None) else _pin_edit(ctx, c, str(target)),
            )
        yield from _drift(ctx, [c for c in exact if rng.allows(c.version)], "Node.js")
        ci = [c for c in exact if c.path.startswith(".github/")]
        if rmin is not None and ci and not ref_is_doc:
            tested = {c.version[0] for c in ci}
            if rmin not in tested and min(tested) > rmin:
                yield finding(
                    TL104,
                    fingerprint=f"node|{rmin}",
                    message=f"engines.node allows Node.js {rmin}, but CI only tests {', '.join(str(t) for t in sorted(tested))}.",
                    evidence=[
                        ref_ev,
                        *[ev(ctx, c.path, c.line, f"tests Node.js {c.snippet}") for c in ci[:3]],
                    ],
                    confidence=Confidence.MEDIUM,
                    fix=f"Add Node.js {rmin} to the CI matrix, or raise engines.node.",
                )
