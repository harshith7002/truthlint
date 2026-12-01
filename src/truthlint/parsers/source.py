"""Static source analysis: imports and environment-variable references.

Python is analysed with ``ast`` (never imported or executed); other languages use
conservative regular expressions.
"""

from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass, field

PY_EXT = (".py", ".pyi")
JS_EXT = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".vue", ".svelte", ".astro")

TEST_DIR_NAMES = {"test", "tests", "testing", "__tests__", "spec", "e2e"}
AUX_DIR_NAMES = {
    "docs",
    "doc",
    "examples",
    "example",
    "scripts",
    "benchmarks",
    "bench",
    "tools",
    "samples",
}
AUX_FILES = {
    "setup.py",
    "noxfile.py",
    "tasks.py",
    "fabfile.py",
    "conftest.py",
    "manage.py",
    "conf.py",
}


@dataclass
class EnvRef:
    name: str
    path: str
    line: int
    has_default: bool
    required: bool = False  # access that fails hard when unset (os.environ["X"], ENV["X"])


@dataclass
class ImportRef:
    top: str
    full: str
    path: str
    line: int
    guarded: bool = False


@dataclass
class PyFileInfo:
    path: str
    imports: list[ImportRef] = field(default_factory=list)
    env_refs: list[EnvRef] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    dynamic_names: bool = False  # star import or module __getattr__
    syntax_error: str | None = None


def is_test_path(path: str) -> bool:
    parts = path.split("/")
    name = parts[-1]
    if any(p in TEST_DIR_NAMES for p in parts[:-1]):
        return True
    return (
        name.startswith("test_")
        or name.endswith(
            ("_test.py", ".test.js", ".test.ts", ".spec.js", ".spec.ts", ".test.tsx", ".spec.tsx")
        )
        or name == "conftest.py"
    )


def is_aux_path(path: str) -> bool:
    parts = path.split("/")
    return parts[-1] in AUX_FILES or any(p in AUX_DIR_NAMES for p in parts[:-1])


# --------------------------------------------------------------------------- Python


def _is_environ(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute) and node.attr == "environ":
        return isinstance(node.value, ast.Name) and node.value.id == "os"
    return isinstance(node, ast.Name) and node.id == "environ"


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _catches_import_error(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    names: list[str] = []
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    for t in types:
        if isinstance(t, ast.Name):
            names.append(t.id)
        elif isinstance(t, ast.Attribute):
            names.append(t.attr)
    return any(
        n in ("ImportError", "ModuleNotFoundError", "Exception", "BaseException") for n in names
    )


class _PyVisitor(ast.NodeVisitor):
    def __init__(self, info: PyFileInfo) -> None:
        self.info = info
        self.guard = 0
        self.depth = 0
        self.env_libs: set[str] = set()

    # imports -------------------------------------------------------------
    def _add_import(self, full: str, line: int) -> None:
        top = full.split(".", 1)[0]
        if top:
            self.info.imports.append(ImportRef(top, full, self.info.path, line, self.guard > 0))
        if top in ("environ", "decouple"):
            self.env_libs.add(top)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._add_import(alias.name, node.lineno)
            if self.depth == 0:
                self.info.names.add((alias.asname or alias.name).split(".", 1)[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.level == 0 and node.module:
            self._add_import(node.module, node.lineno)
            if node.module == "decouple":
                self.env_libs.add("decouple")
        for alias in node.names:
            if alias.name == "*":
                self.info.dynamic_names = True
            elif self.depth == 0:
                self.info.names.add(alias.asname or alias.name)

    def visit_Try(self, node: ast.Try) -> None:
        guarded = any(_catches_import_error(h) for h in node.handlers)
        self.guard += guarded
        for stmt in node.body:
            self.visit(stmt)
        self.guard -= guarded
        for part in (node.handlers, node.orelse, node.finalbody):
            for stmt in part:
                self.visit(stmt)

    visit_TryStar = visit_Try

    def visit_If(self, node: ast.If) -> None:
        test = node.test
        type_checking = (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING") or (
            isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"
        )
        self.visit(node.test)
        self.guard += type_checking
        for stmt in node.body:
            self.visit(stmt)
        self.guard -= type_checking
        for stmt in node.orelse:
            self.visit(stmt)

    # top-level names -----------------------------------------------------
    def _scoped(self, node: ast.AST, name: str | None) -> None:
        if self.depth == 0 and name:
            self.info.names.add(name)
            if name == "__getattr__":
                self.info.dynamic_names = True
        self.depth += 1
        self.generic_visit(node)
        self.depth -= 1

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scoped(node, node.name)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._scoped(node, node.name)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        if any(_base_name(b).endswith("BaseSettings") for b in node.bases):
            self._settings_class(node)
        self._scoped(node, node.name)

    def visit_Assign(self, node: ast.Assign) -> None:
        if self.depth == 0:
            for t in node.targets:
                for n in ast.walk(t):
                    if isinstance(n, ast.Name):
                        self.info.names.add(n.id)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if self.depth == 0 and isinstance(node.target, ast.Name):
            self.info.names.add(node.target.id)
        self.generic_visit(node)

    # env vars ------------------------------------------------------------
    def _env(
        self, name: str | None, node: ast.AST, has_default: bool, required: bool = False
    ) -> None:
        if name:
            self.info.env_refs.append(
                EnvRef(name, self.info.path, node.lineno, has_default, required)
            )

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if _is_environ(node.value) and isinstance(node.ctx, ast.Load):
            self._env(_const_str(node.slice), node, False, required=True)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        if (
            len(node.ops) == 1
            and isinstance(node.ops[0], ast.In | ast.NotIn)
            and _is_environ(node.comparators[0])
        ):
            self._env(_const_str(node.left), node, True)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        f = node.func
        arg0 = _const_str(node.args[0]) if node.args else None
        default_kw = any(k.arg == "default" for k in node.keywords)
        has_default = (
            len(node.args) >= 2
            and not (isinstance(node.args[1], ast.Constant) and node.args[1].value is None)
        ) or default_kw
        if (
            (
                isinstance(f, ast.Attribute)
                and f.attr in ("get", "setdefault", "pop")
                and _is_environ(f.value)
            )
            or (
                isinstance(f, ast.Attribute)
                and f.attr == "getenv"
                and isinstance(f.value, ast.Name)
                and f.value.id == "os"
            )
            or (isinstance(f, ast.Name) and f.id == "getenv")
            or (
                "environ" in self.env_libs
                and arg0
                and (
                    (isinstance(f, ast.Name) and f.id == "env")
                    or (
                        isinstance(f, ast.Attribute)
                        and isinstance(f.value, ast.Name)
                        and f.value.id == "env"
                    )
                )
            )
            or (
                "decouple" in self.env_libs
                and isinstance(f, ast.Name)
                and f.id == "config"
                and arg0
            )
        ):
            self._env(arg0, node, has_default)
        self.generic_visit(node)

    def _settings_class(self, node: ast.ClassDef) -> None:
        prefix = ""
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "model_config" for t in stmt.targets
            ):
                if isinstance(stmt.value, ast.Call):
                    for kw in stmt.value.keywords:
                        if kw.arg == "env_prefix" and _const_str(kw.value) is not None:
                            prefix = _const_str(kw.value) or ""
                elif isinstance(stmt.value, ast.Dict):
                    for k, v in zip(stmt.value.keys, stmt.value.values, strict=False):
                        if _const_str(k) == "env_prefix" and _const_str(v) is not None:
                            prefix = _const_str(v) or ""
            if isinstance(stmt, ast.ClassDef) and stmt.name == "Config":
                for inner in stmt.body:
                    if isinstance(inner, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "env_prefix" for t in inner.targets
                    ):
                        prefix = _const_str(inner.value) or prefix
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                name = stmt.target.id
                if name.startswith("_") or name == "model_config":
                    continue
                self._env(
                    (prefix + name).upper(),
                    stmt,
                    stmt.value is not None,
                    required=stmt.value is None,
                )


def _base_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def analyze_python(text: str, path: str) -> PyFileInfo:
    info = PyFileInfo(path)
    try:
        with warnings.catch_warnings():
            # Ignore diagnostics emitted for the scanned source, not for truthlint.
            warnings.simplefilter("ignore", SyntaxWarning)
            warnings.simplefilter("ignore", DeprecationWarning)  # invalid escapes on Python 3.11
            tree = ast.parse(text, filename=path)
    except (SyntaxError, ValueError) as exc:
        info.syntax_error = f"{type(exc).__name__}: {getattr(exc, 'msg', exc)}"
        return info
    _PyVisitor(info).visit(tree)
    return info


# --------------------------------------------------------------------------- JavaScript / TypeScript

_JS_IMPORTS = [
    re.compile(r"\bimport\s+(?:type\s+)?(?:[\w*{}\s,$]+?\s+from\s+)?[\"']([^\"'\n]+)[\"']"),
    re.compile(
        r"\bexport\s+(?:type\s+)?(?:\*(?:\s+as\s+\w+)?|\{[^}]*\})\s*from\s+[\"']([^\"'\n]+)[\"']"
    ),
    re.compile(r"\brequire(?:\.resolve)?\(\s*[\"']([^\"'\n]+)[\"']\s*\)"),
    re.compile(r"\bimport\(\s*[\"']([^\"'\n]+)[\"']\s*\)"),
]
_JS_ENV = [
    re.compile(r"\bprocess\.env\.([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"\bprocess\.env\[\s*[\"']([^\"']+)[\"']\s*\]"),
    re.compile(r"\bimport\.meta\.env\.([A-Za-z_][A-Za-z0-9_]*)"),
    re.compile(r"\bDeno\.env\.get\(\s*[\"']([^\"']+)[\"']"),
    re.compile(r"\bBun\.env\.([A-Za-z_][A-Za-z0-9_]*)"),
]
_JS_DESTRUCTURE = re.compile(r"(?:const|let|var)\s*\{([^}]*)\}\s*=\s*process\.env\b")
_VITE_BUILTINS = {"MODE", "DEV", "PROD", "SSR", "BASE_URL"}

NODE_BUILTINS = {
    "assert",
    "async_hooks",
    "buffer",
    "child_process",
    "cluster",
    "console",
    "constants",
    "crypto",
    "dgram",
    "diagnostics_channel",
    "dns",
    "domain",
    "events",
    "fs",
    "http",
    "http2",
    "https",
    "inspector",
    "module",
    "net",
    "os",
    "path",
    "perf_hooks",
    "process",
    "punycode",
    "querystring",
    "readline",
    "repl",
    "stream",
    "string_decoder",
    "sys",
    "timers",
    "tls",
    "trace_events",
    "tty",
    "url",
    "util",
    "v8",
    "vm",
    "wasi",
    "worker_threads",
    "zlib",
    "test",
}


def strip_js_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    return re.sub(r"(?<![:\"'`\\\w])//[^\n]*", "", text)


def _line_at(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def js_package_name(spec: str) -> str | None:
    if not spec or spec.startswith(
        (
            ".",
            "/",
            "#",
            "~",
            "$",
            "@/",
            "node:",
            "bun:",
            "http:",
            "https:",
            "data:",
            "virtual:",
            "npm:",
            "jsr:",
        )
    ):
        return None
    if "!" in spec or "?" in spec or "{" in spec:
        return None
    parts = spec.split("/")
    if spec.startswith("@"):
        return "/".join(parts[:2]) if len(parts) >= 2 and parts[1] else None
    name = parts[0]
    if name in NODE_BUILTINS:
        return None
    return name


@dataclass
class JsFileInfo:
    path: str
    imports: list[tuple[str, int]] = field(default_factory=list)  # (specifier, line)
    env_refs: list[EnvRef] = field(default_factory=list)


def analyze_js(text: str, path: str) -> JsFileInfo:
    info = JsFileInfo(path)
    code = strip_js_comments(text)
    for rx in _JS_IMPORTS:
        for m in rx.finditer(code):
            info.imports.append((m.group(1), _line_at(code, m.start(1))))
    for i, rx in enumerate(_JS_ENV):
        for m in rx.finditer(code):
            name = m.group(1)
            if i == 2 and name in _VITE_BUILTINS:
                continue
            tail = code[m.end() : m.end() + 6]
            has_default = bool(re.match(r"\s*(\|\||\?\?)", tail))
            info.env_refs.append(EnvRef(name, path, _line_at(code, m.start()), has_default))
    for m in _JS_DESTRUCTURE.finditer(code):
        for part in m.group(1).split(","):
            part = part.strip()
            if not part or part.startswith("..."):
                continue
            name = re.split(r"[:=]", part, maxsplit=1)[0].strip()
            if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                info.env_refs.append(EnvRef(name, path, _line_at(code, m.start()), "=" in part))
    return info


# --------------------------------------------------------------------------- other languages

_OTHER_ENV: dict[tuple[str, ...], list[tuple[re.Pattern[str], bool]]] = {
    (".go",): [(re.compile(r"\bos\.(?:Getenv|LookupEnv)\(\s*\"([^\"]+)\""), False)],
    (".rb", ".rake"): [
        (re.compile(r"\bENV\[\s*[\"']([^\"']+)[\"']\s*\]"), False),
        (re.compile(r"\bENV\.fetch\(\s*[\"']([^\"']+)[\"']\s*\)"), False),
        (re.compile(r"\bENV\.fetch\(\s*[\"']([^\"']+)[\"']\s*,"), True),
    ],
    (".rs",): [
        (re.compile(r"\b(?:std::)?env::var(?:_os)?\(\s*\"([^\"]+)\""), False),
        (re.compile(r"\benv!\(\s*\"([^\"]+)\""), False),
    ],
    (".java", ".kt", ".kts", ".scala", ".groovy"): [
        (re.compile(r"\bSystem\.getenv\(\s*\"([^\"]+)\""), False)
    ],
    (".php",): [
        (re.compile(r"\bgetenv\(\s*[\"']([^\"']+)[\"']"), False),
        (re.compile(r"\$_(?:ENV|SERVER)\[\s*[\"']([A-Z][A-Z0-9_]*)[\"']"), False),
        (re.compile(r"\benv\(\s*[\"']([^\"']+)[\"']\s*\)"), False),
        (re.compile(r"\benv\(\s*[\"']([^\"']+)[\"']\s*,"), True),
    ],
    (".cs",): [(re.compile(r"\bGetEnvironmentVariable\(\s*\"([^\"]+)\""), False)],
    (".ex", ".exs"): [(re.compile(r"\bSystem\.(?:get_env|fetch_env!?)\(\s*\"([^\"]+)\""), False)],
    (".prisma",): [(re.compile(r"\benv\(\s*\"([^\"]+)\"\s*\)"), False)],
    (".sh", ".bash", ".zsh"): [
        (re.compile(r"\$\{([A-Z_][A-Z0-9_]*):?\?[^}]*\}"), False),
        (re.compile(r"\$\{([A-Z_][A-Z0-9_]*):?[-=][^}]*\}"), True),
    ],
}

OTHER_ENV_EXT = tuple(ext for exts in _OTHER_ENV for ext in exts)


def analyze_other_env(text: str, path: str) -> list[EnvRef]:
    lower = path.lower()
    out: list[EnvRef] = []
    for exts, patterns in _OTHER_ENV.items():
        if lower.endswith(exts):
            for rx, has_default in patterns:
                for m in rx.finditer(text):
                    out.append(EnvRef(m.group(1), path, _line_at(text, m.start()), has_default))
    return out
