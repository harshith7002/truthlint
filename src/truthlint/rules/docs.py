"""Documentation references: broken links, missing paths, outdated architecture trees."""

from __future__ import annotations

import difflib
import posixpath
import re
from collections.abc import Iterator
from urllib.parse import unquote

from ..context import RepoContext, normalize
from ..models import Category, Confidence, Finding, Severity, TextEdit
from ..parsers.markdown import MarkdownDoc
from .base import Check, RuleInfo, ev, finding, register

TL301 = register(
    RuleInfo(
        "TL301",
        "Broken relative link",
        Category.DOCUMENTATION,
        Severity.MEDIUM,
        "A Markdown link or image points to a file, or a heading anchor, that does not exist in the repository.",
        "Readers hit 404s on GitHub; it usually means files were moved or headings renamed.",
    )
)
TL302 = register(
    RuleInfo(
        "TL302",
        "Documentation references a missing path",
        Category.DOCUMENTATION,
        Severity.LOW,
        "Inline code in the docs names a repository path (such as a moved source file) that does not exist.",
        "Docs that describe files which are gone mislead contributors about where things live.",
    )
)
TL303 = register(
    RuleInfo(
        "TL303",
        "Architecture tree is outdated",
        Category.DOCUMENTATION,
        Severity.MEDIUM,
        "A directory-tree diagram in the docs lists files or folders that no longer exist.",
        "Project-structure sections are the first thing new contributors read; stale ones send them to the wrong place.",
    )
)

KNOWN_EXT = (
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".mjs",
    ".cjs",
    ".json",
    ".toml",
    ".yaml",
    ".yml",
    ".md",
    ".txt",
    ".cfg",
    ".ini",
    ".sh",
    ".go",
    ".rs",
    ".rb",
    ".java",
    ".kt",
    ".php",
    ".cs",
    ".sql",
    ".html",
    ".css",
    ".scss",
    ".vue",
    ".svelte",
    ".lock",
    ".env",
    ".example",
    ".dockerfile",
    ".proto",
    ".graphql",
    ".ipynb",
)
SPECIAL_NAMES = {
    "Dockerfile",
    "Makefile",
    "Procfile",
    "Gemfile",
    "Pipfile",
    "Justfile",
    "Vagrantfile",
    "LICENSE",
    "README",
}
TREE_LINE = re.compile(r"^([\s│|]*)(?:├──|└──|├─|└─|\|--|`--|\+--)\s*(.+?)\s*$")


def _is_url(target: str) -> bool:
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target)) or target.startswith("//")


def _close_file(ctx: RepoContext, rel: str) -> str | None:
    base = posixpath.basename(rel)
    same = ctx.by_basename(base)
    if len(same) == 1:
        return same[0]
    m = difflib.get_close_matches(rel, ctx.files, n=1, cutoff=0.85)
    return m[0] if m else None


def _anchors_for(ctx: RepoContext, path: str) -> set[str] | None:
    for d in ctx.docs:
        if d.path == path:
            return d.slugs | _html_anchors(d)
    text = ctx.read(path)
    if text is None or not path.lower().endswith((".md", ".markdown")):
        return None
    from ..parsers.markdown import parse_markdown

    d = parse_markdown(text, path)
    return d.slugs | _html_anchors(d)


def _html_anchors(doc: MarkdownDoc) -> set[str]:
    out = set()
    for line in doc.lines:
        for m in re.finditer(r"""<a\s+[^>]*(?:name|id)\s*=\s*["']([^"']+)["']""", line, re.I):
            out.add(m.group(1).lower())
    for _, line in doc.prose:
        m = re.match(r"^\s*\(([A-Za-z0-9_.:-]+)\)=\s*$", line)
        if m:
            out.add(m.group(1).lower())
    return out


class DocReferenceCheck(Check):
    rules = (TL301, TL302, TL303)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        for doc in ctx.docs:
            base_dir = posixpath.dirname(doc.path)
            yield from self._links(ctx, doc, base_dir)
            yield from self._paths(ctx, doc, base_dir)
            yield from self._trees(ctx, doc)

    def _links(self, ctx: RepoContext, doc: MarkdownDoc, base_dir: str) -> Iterator[Finding]:
        seen: set[str] = set()
        for link in doc.links:
            target = link.target.strip()
            if not target or _is_url(target) or "{" in target or "<" in target:
                continue
            path_part, _, anchor = target.partition("#")
            path_part = unquote(path_part.split("?", 1)[0])
            if not path_part:
                anchors = doc.slugs | _html_anchors(doc)
                if (
                    anchor
                    and anchor.lower() not in anchors
                    and anchor.lower() != "readme"
                    and not anchor.startswith(("L", "user-content-"))
                ):
                    key = f"anchor|{doc.path}|{anchor}"
                    if key in seen:
                        continue
                    seen.add(key)
                    sugg = difflib.get_close_matches(
                        anchor.lower(), sorted(anchors), n=1, cutoff=0.6
                    )
                    yield finding(
                        TL301,
                        fingerprint=key,
                        message=f"`{doc.path}` links to `#{anchor}`, but no heading in the file produces that anchor.",
                        evidence=[ev(ctx, doc.path, link.line, f"links to #{anchor}")],
                        severity=Severity.LOW,
                        confidence=Confidence.HIGH,
                        fix=f"Link to `#{sugg[0]}`."
                        if sugg
                        else "Point the link at an existing heading.",
                        edits=[
                            TextEdit(
                                path=doc.path,
                                kind="replace",
                                line=link.line,
                                old=f"#{anchor})",
                                new=f"#{sugg[0]})",
                            )
                        ]
                        if sugg
                        else [],
                    )
                continue
            if path_part.startswith("/"):
                rel = normalize(path_part.lstrip("/"))
            else:
                rel = (
                    normalize(posixpath.join(base_dir, path_part))
                    if base_dir
                    else normalize(path_part)
                )
            if rel.startswith(".."):
                continue  # outside the repo (e.g. wiki links) - not verifiable
            key = f"link|{doc.path}|{rel}#{anchor}"
            if key in seen:
                continue
            seen.add(key)
            if not ctx.exists(rel):
                if ctx.looks_generated(rel):
                    continue
                sugg = _close_file(ctx, rel)
                edits = []
                if sugg:
                    new_target = posixpath.relpath(sugg, base_dir) if base_dir else sugg
                    edits = [
                        TextEdit(
                            path=doc.path,
                            kind="replace",
                            line=link.line,
                            old=f"({link.target}",
                            new=f"({new_target}{'#' + anchor if anchor else ''}",
                        )
                    ]
                yield finding(
                    TL301,
                    fingerprint=key,
                    message=f"`{doc.path}` links to `{path_part}`, which does not exist"
                    + (f"; `{sugg}` looks like the moved file." if sugg else "."),
                    evidence=[
                        ev(
                            ctx,
                            doc.path,
                            link.line,
                            f"{'image' if link.is_image else 'link'} to {path_part}",
                        )
                    ],
                    fix=f"Update the link to `{sugg}`." if sugg else "Fix or remove the link.",
                    edits=edits,
                )
            elif (
                anchor and rel.lower().endswith((".md", ".markdown")) and not anchor.startswith("L")
            ):
                anchors = _anchors_for(ctx, rel)
                if anchors is not None and anchor.lower() not in anchors:
                    yield finding(
                        TL301,
                        fingerprint=f"xanchor|{doc.path}|{rel}#{anchor}",
                        message=f"`{doc.path}` links to `{rel}#{anchor}`, but `{rel}` has no heading with that anchor.",
                        evidence=[ev(ctx, doc.path, link.line, f"links to {rel}#{anchor}")],
                        severity=Severity.LOW,
                        fix="Point the link at an existing heading.",
                    )

    def _paths(self, ctx: RepoContext, doc: MarkdownDoc, base_dir: str) -> Iterator[Finding]:
        seen: set[str] = set()
        for code in doc.inline_code:
            text = code.text.strip().rstrip(".,:;")
            if not self._looks_like_path(ctx, text):
                continue
            candidates = [normalize(text)]
            if base_dir:
                candidates.append(normalize(posixpath.join(base_dir, text)))
            if any(c.startswith("..") for c in candidates):
                continue
            if any(ctx.exists(c) for c in candidates):
                continue
            rel = candidates[0]
            if ctx.looks_generated(rel) or rel in seen or self._created_by_docs(ctx, rel):
                continue
            # basename-only mentions that exist somewhere are fine ("edit `config.py`")
            if "/" not in rel.rstrip("/") and ctx.by_basename(rel.rstrip("/")):
                continue
            # so are package-relative mentions ("`parsers/ci.py`" for src/pkg/parsers/ci.py)
            suffix = "/" + rel.rstrip("/")
            if any(
                f.endswith(suffix) for f in ctx.by_basename(rel.rstrip("/").rsplit("/", 1)[-1])
            ) or any(d.endswith(suffix) for d in ctx.dirs):
                continue
            seen.add(rel)
            sugg = _close_file(ctx, rel)
            yield finding(
                TL302,
                fingerprint=f"{doc.path}|{rel}",
                message=f"`{doc.path}` refers to `{text}`, which does not exist in the repository"
                + (f" (did it move to `{sugg}`?)" if sugg else "")
                + ".",
                evidence=[ev(ctx, doc.path, code.line, f"mentions `{text}`")],
                confidence=Confidence.MEDIUM if not sugg else Confidence.HIGH,
                fix=f"Replace with `{sugg}`." if sugg else "Update or remove the reference.",
                edits=[
                    TextEdit(
                        path=doc.path,
                        kind="replace",
                        line=code.line,
                        old=f"`{code.text}`",
                        new=f"`{sugg}`",
                    )
                ]
                if sugg
                else [],
            )

    def _created_by_docs(self, ctx: RepoContext, rel: str) -> bool:
        name = rel.rsplit("/", 1)[-1]
        return name in (".env", ".venv", "venv", "node_modules", ".env.local") or name.startswith(
            ".env"
        )

    def _looks_like_path(self, ctx: RepoContext, text: str) -> bool:
        if not text or len(text) > 120 or any(ch in text for ch in " \t<>{}[]()*?$|=,;'\"@\\:"):
            return False
        if _is_url(text) or text.startswith(("/", "~", "-", "#", "http")):
            return False
        if re.fullmatch(r"v?\d+(\.\d+)*", text) or text.count("/") > 8:
            return False
        first = text.split("/", 1)[0]
        name = text.rstrip("/").rsplit("/", 1)[-1]
        if "/" in text.rstrip("/"):
            # require a recognisable extension or an existing top-level directory, so
            # `owner/repo`, `application/json` and `feature/x` branches are not flagged
            return (
                name.lower().endswith(KNOWN_EXT)
                or name in SPECIAL_NAMES
                or (ctx.is_dir(first) and first not in (".", ".."))
            )
        # bare names ("config.py", "dist/") are too ambiguous to verify without a directory
        return False

    def _trees(self, ctx: RepoContext, doc: MarkdownDoc) -> Iterator[Finding]:
        for block in doc.code_blocks:
            if not any(TREE_LINE.match(line) for line in block.lines):
                continue
            entries = self._parse_tree(block.lines, block.start_line)
            if not entries:
                continue
            root_prefix = self._detect_root(ctx, entries)
            if root_prefix is None:
                continue
            missing = []
            checked = 0
            for path, line, is_dir in entries:
                rel = (
                    normalize(posixpath.join(root_prefix, path)) if root_prefix else normalize(path)
                )
                if any(c in path for c in "*<>{}") or "..." in path or "…" in path:
                    continue
                checked += 1
                if any(rel.startswith(m[0] + "/") for m in missing):
                    continue  # parent already reported missing
                if (
                    not ctx.exists(rel)
                    and not ctx.looks_generated(rel)
                    and not self._created_by_docs(ctx, rel)
                ):
                    missing.append((rel, line, is_dir))
            if not missing or checked < 3:
                continue
            ratio = len(missing) / checked
            conf = Confidence.HIGH if ratio < 0.5 else Confidence.MEDIUM
            if ratio > 0.8:
                continue  # probably describes a different layout entirely (e.g. a template)
            listed = ", ".join(f"`{m[0]}`" for m in missing[:8]) + (
                f" and {len(missing) - 8} more" if len(missing) > 8 else ""
            )
            yield finding(
                TL303,
                fingerprint=f"{doc.path}|{block.start_line // 50}|{len(entries)}",
                message=f"The project-structure tree in `{doc.path}` lists {len(missing)} of {checked} paths that no longer exist: {listed}.",
                evidence=[ev(ctx, doc.path, m[1], f"tree lists `{m[0]}`") for m in missing[:5]],
                confidence=conf,
                fix="Regenerate the tree from the current layout (e.g. `tree -L 2 -I node_modules`) and update the descriptions.",
                fix_details="Missing entries:\n" + "\n".join(f"- {m[0]}" for m in missing),
            )

    def _parse_tree(self, lines: list[str], start: int) -> list[tuple[str, int, bool]]:
        stack: list[tuple[int, str]] = []
        out: list[tuple[str, int, bool]] = []
        for i, raw in enumerate(lines):
            m = TREE_LINE.match(raw)
            if not m:
                continue
            depth = len(m.group(1).replace("│", " ").replace("|", " ").expandtabs(4)) // 4
            name = re.split(r"\s+(?:#|<-|←|--|-\s)", m.group(2), maxsplit=1)[0].strip().strip("`")
            if not name or name in (".", "..") or " " in name:
                continue
            while stack and stack[-1][0] >= depth:
                stack.pop()
            parent = stack[-1][1] if stack else ""
            path = f"{parent}/{name.rstrip('/')}" if parent else name.rstrip("/")
            is_dir = name.endswith("/")
            stack.append((depth, path))
            out.append((path, start + i, is_dir))
        # entries that have children are directories
        paths = {p for p, _, _ in out}
        return [(p, ln, d or any(q.startswith(p + "/") for q in paths)) for p, ln, d in out]

    def _detect_root(self, ctx: RepoContext, entries: list[tuple[str, int, bool]]) -> str | None:
        """Trees often start with the repo name as the top node; find the prefix that matches best."""
        tops = {p.split("/", 1)[0] for p, _, _ in entries}
        best, best_hits = None, -1
        candidates = [""]
        if len(tops) == 1:
            candidates.append("STRIP")
        for cand in candidates:
            hits = 0
            for p, _, _ in entries:
                rel = (
                    p.split("/", 1)[1]
                    if cand == "STRIP" and "/" in p
                    else (None if cand == "STRIP" else p)
                )
                if rel and ctx.exists(rel):
                    hits += 1
            if hits > best_hits:
                best, best_hits = cand, hits
        if best_hits <= 0:
            return None
        if best == "STRIP":
            # the top node is the repository itself: drop it
            entries[:] = [(p.split("/", 1)[1], ln, d) for p, ln, d in entries if "/" in p]
            return ""
        return best
