"""Line-accurate Markdown structure extraction (headings, fences, links, code spans)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

_FENCE = re.compile(r"^( {0,3})(`{3,}|~{3,})\s*([^\s`{]*)")
_HEADING = re.compile(r"^ {0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_ATTR_ID = re.compile(r"\s*\{#([A-Za-z0-9_:-]+)\}\s*$")
_SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
_INLINE_CODE = re.compile(r"(`+)(?!`)(.+?)(?<!`)\1(?!`)")
_LINK = re.compile(
    r"(!?)\[((?:[^\[\]]|\[[^\]]*\])*)\]\(\s*(<[^>]*>|[^)\s]+)(?:\s+(?:\"[^\"]*\"|'[^']*'))?\s*\)"
)
_REF_DEF = re.compile(r"^ {0,3}\[([^\]]+)\]:\s*<?([^\s>]+)>?")
_HTML_ATTR = re.compile(r"""<(?:a|img|source)\b[^>]*?\b(?:href|src)\s*=\s*["']([^"']+)["']""", re.I)
_HTML_COMMENT = re.compile(r"<!--.*?-->")


@dataclass
class Heading:
    level: int
    text: str
    line: int
    slug: str


@dataclass
class CodeBlock:
    lang: str
    lines: list[str]
    start_line: int  # line number of the first content line
    heading: str | None


@dataclass
class InlineCode:
    text: str
    line: int


@dataclass
class Link:
    target: str
    text: str
    line: int
    is_image: bool = False


@dataclass
class MarkdownDoc:
    path: str
    lines: list[str]
    headings: list[Heading] = field(default_factory=list)
    code_blocks: list[CodeBlock] = field(default_factory=list)
    inline_code: list[InlineCode] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    prose: list[tuple[int, str]] = field(default_factory=list)

    @property
    def slugs(self) -> set[str]:
        return {h.slug for h in self.headings}

    def heading_for(self, line: int) -> Heading | None:
        current = None
        for h in self.headings:
            if h.line <= line:
                current = h
            else:
                break
        return current

    def section_path(self, line: int) -> list[str]:
        """Heading texts enclosing ``line`` from outermost to innermost."""
        stack: list[Heading] = []
        for h in self.headings:
            if h.line > line:
                break
            while stack and stack[-1].level >= h.level:
                stack.pop()
            stack.append(h)
        return [h.text for h in stack]


def _strip_emphasis(text: str) -> str:
    text = re.sub(r"[*~]", "", text)
    return re.sub(r"(?<!\w)(_+)(.+?)\1(?!\w)", r"\2", text)


def strip_markdown(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    parts: list[str] = []
    pos = 0
    for m in _INLINE_CODE.finditer(text):
        parts.append(_strip_emphasis(text[pos : m.start()]))
        parts.append(m.group(2))
        pos = m.end()
    parts.append(_strip_emphasis(text[pos:]))
    return "".join(parts).replace("`", "")


def slugify(text: str) -> str:
    """GitHub-compatible heading anchor."""
    text = strip_markdown(text).strip().lower()
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in " -":
            out.append("-")
        elif ch == "_" or cat[0] in ("L", "N"):
            out.append(ch)
    return "".join(out)


def parse_markdown(text: str, path: str) -> MarkdownDoc:
    lines = text.splitlines()
    doc = MarkdownDoc(path=path, lines=lines)
    slug_counts: dict[str, int] = {}
    fence: tuple[str, int] | None = None  # (char, length)
    block: CodeBlock | None = None
    current_heading: str | None = None
    in_html_comment = False

    def add_heading(level: int, raw: str, lineno: int) -> None:
        nonlocal current_heading
        attr_m = _ATTR_ID.search(raw)
        custom_id = attr_m.group(1).lower() if attr_m else None
        clean_raw = raw[: attr_m.start()] if attr_m else raw
        txt = strip_markdown(clean_raw).strip()
        base = custom_id or slugify(clean_raw)
        count = slug_counts.get(base, 0)
        slug_counts[base] = count + 1
        slug = base if count == 0 else f"{base}-{count}"
        doc.headings.append(Heading(level, txt, lineno, slug))
        current_heading = txt

    front_matter_end = -1
    if lines and lines[0].strip() == "---":
        for j in range(1, len(lines)):
            if lines[j].strip() in ("---", "..."):
                front_matter_end = j
                break

    for idx, line in enumerate(lines):
        lineno = idx + 1
        if idx <= front_matter_end:
            continue
        if fence is not None and block is not None:
            stripped = line.strip()
            if stripped.startswith(fence[0] * fence[1]) and set(stripped) <= {fence[0]}:
                doc.code_blocks.append(block)
                fence, block = None, None
            else:
                block.lines.append(line)
            continue
        m = _FENCE.match(line)
        if m:
            fence = (m.group(2)[0], len(m.group(2)))
            block = CodeBlock(m.group(3).lower(), [], lineno + 1, current_heading)
            continue

        # HTML comments (possibly multi-line) are not prose
        scan = line
        if in_html_comment:
            if "-->" in scan:
                scan = scan.split("-->", 1)[1]
                in_html_comment = False
            else:
                continue
        scan = _HTML_COMMENT.sub("", scan)
        if "<!--" in scan:
            scan = scan.split("<!--", 1)[0]
            in_html_comment = True

        hm = _HEADING.match(scan)
        if hm:
            add_heading(len(hm.group(1)), hm.group(2), lineno)
        elif (
            _SETEXT.match(scan)
            and idx > 0
            and lines[idx - 1].strip()
            and not lines[idx - 1].lstrip().startswith(("-", "*", ">", "|"))
            and not _SETEXT.match(lines[idx - 1])
        ):
            level = 1 if scan.strip().startswith("=") else 2
            # Re-label the previous prose line as a heading.
            if doc.prose and doc.prose[-1][0] == lineno - 1:
                doc.prose.pop()
            add_heading(level, lines[idx - 1], lineno - 1)
            continue

        doc.prose.append((lineno, scan))
        for cm in _INLINE_CODE.finditer(scan):
            doc.inline_code.append(InlineCode(cm.group(2).strip(), lineno))
        no_code = _INLINE_CODE.sub("", scan)
        for lm in _LINK.finditer(no_code):
            target = lm.group(3).strip("<>")
            doc.links.append(Link(target, lm.group(2), lineno, lm.group(1) == "!"))
        rm = _REF_DEF.match(no_code)
        if rm:
            doc.links.append(Link(rm.group(2), rm.group(1), lineno))
        for am in _HTML_ATTR.finditer(no_code):
            doc.links.append(Link(am.group(1), "", lineno, "src=" in am.group(0).lower()))

    if block is not None:  # unterminated fence: keep what we have
        doc.code_blocks.append(block)
    return doc
