"""Declared dependencies vs actual imports (Python and JavaScript/TypeScript)."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator

from ..context import RepoContext
from ..models import Category, Confidence, Finding, Severity, TextEdit
from ..parsers.python_meta import Requirement, normalize_name
from ..parsers.source import is_aux_path, is_test_path, js_package_name
from .base import Check, RuleInfo, ev, finding, register

TL501 = register(
    RuleInfo(
        "TL501",
        "Python dependency declared but never imported",
        Category.DEPENDENCIES,
        Severity.LOW,
        "A runtime dependency is declared, but no Python file imports it and no config/script mentions it.",
        "Unused dependencies slow installs, enlarge images and widen the supply-chain attack surface.",
    )
)
TL502 = register(
    RuleInfo(
        "TL502",
        "Python import not declared as a dependency",
        Category.DEPENDENCIES,
        Severity.HIGH,
        "Code imports a third-party package that no dependency manifest declares.",
        "It works on the author's machine because the package happens to be installed; a clean install crashes with ModuleNotFoundError.",
    )
)
TL503 = register(
    RuleInfo(
        "TL503",
        "JavaScript dependency declared but never used",
        Category.DEPENDENCIES,
        Severity.LOW,
        "A package in `dependencies` is never imported/required and not referenced by scripts or config files.",
        "Unused production dependencies ship to every consumer and every container image.",
    )
)
TL504 = register(
    RuleInfo(
        "TL504",
        "JavaScript import not declared in package.json",
        Category.DEPENDENCIES,
        Severity.HIGH,
        "Code imports a package that is not listed in the nearest package.json.",
        "Works only through hoisting or a global install; breaks for fresh clones and strict package managers (pnpm).",
    )
)
TL505 = register(
    RuleInfo(
        "TL505",
        "Runtime code imports a dev-only dependency",
        Category.DEPENDENCIES,
        Severity.MEDIUM,
        "Application code imports a package that is only declared in a dev/test dependency group.",
        "Production installs (`pip install .`, `npm ci --omit=dev`) do not include it, so the app crashes at import time.",
    )
)

# distribution name -> import names (only where they differ from the normalised name)
DIST_TO_IMPORTS: dict[str, list[str]] = {
    "pyyaml": ["yaml"],
    "pillow": ["PIL"],
    "beautifulsoup4": ["bs4"],
    "scikit-learn": ["sklearn"],
    "scikit-image": ["skimage"],
    "opencv-python": ["cv2"],
    "opencv-python-headless": ["cv2"],
    "opencv-contrib-python": ["cv2"],
    "python-dateutil": ["dateutil"],
    "python-dotenv": ["dotenv"],
    "psycopg2-binary": ["psycopg2"],
    "psycopg-binary": ["psycopg"],
    "psycopg": ["psycopg"],
    "mysqlclient": ["MySQLdb"],
    "python-jose": ["jose"],
    "pyjwt": ["jwt"],
    "protobuf": ["google"],
    "grpcio": ["grpc"],
    "grpcio-tools": ["grpc_tools"],
    "attrs": ["attr", "attrs"],
    "python-multipart": ["multipart", "python_multipart"],
    "email-validator": ["email_validator"],
    "typing-extensions": ["typing_extensions"],
    "setuptools": ["setuptools", "pkg_resources"],
    "pyzmq": ["zmq"],
    "pycryptodome": ["Crypto"],
    "pycryptodomex": ["Cryptodome"],
    "pyopenssl": ["OpenSSL"],
    "python-magic": ["magic"],
    "discord-py": ["discord"],
    "faiss-cpu": ["faiss"],
    "faiss-gpu": ["faiss"],
    "python-slugify": ["slugify"],
    "ruamel-yaml": ["ruamel"],
    "pyserial": ["serial"],
    "pywin32": ["win32api", "win32con", "pywintypes", "win32com"],
    "websocket-client": ["websocket"],
    "python-docx": ["docx"],
    "python-pptx": ["pptx"],
    "pymupdf": ["fitz", "pymupdf"],
    "djangorestframework": ["rest_framework"],
    "django-cors-headers": ["corsheaders"],
    "django-environ": ["environ"],
    "python-decouple": ["decouple"],
    "opensearch-py": ["opensearchpy"],
    "kafka-python": ["kafka"],
    "paho-mqtt": ["paho"],
    "python-telegram-bot": ["telegram"],
    "pygithub": ["github"],
    "gitpython": ["git"],
    "pyinstaller": ["PyInstaller"],
    "pycairo": ["cairo"],
    "pygobject": ["gi"],
    "python-json-logger": ["pythonjsonlogger"],
    "sentry-sdk": ["sentry_sdk"],
    "aws-cdk-lib": ["aws_cdk"],
    "msgpack-python": ["msgpack"],
    "mypy-extensions": ["mypy_extensions"],
    "tensorflow-cpu": ["tensorflow"],
    "tensorflow-gpu": ["tensorflow"],
    "pytorch-lightning": ["pytorch_lightning", "lightning"],
    "google-generativeai": ["google"],
    "google-genai": ["google"],
    "llama-index": ["llama_index"],
    "pymongo": ["pymongo", "bson", "gridfs"],
    "dnspython": ["dns"],
    "ldap3": ["ldap3"],
    "python-ldap": ["ldap"],
    "pysocks": ["socks"],
    "pyusb": ["usb"],
    "pybluez": ["bluetooth"],
    "pyobjc": ["objc", "Foundation", "AppKit"],
    "matplotlib": ["matplotlib", "mpl_toolkits"],
    "markdown": ["markdown"],
    "markdown-it-py": ["markdown_it"],
    "jinja2": ["jinja2"],
    "scipy": ["scipy"],
    "lxml": ["lxml"],
    "importlib-metadata": ["importlib_metadata"],
    "importlib-resources": ["importlib_resources"],
    "backports-zoneinfo": ["backports"],
    "tzdata": ["tzdata"],
    "pyasn1-modules": ["pyasn1_modules"],
    "google-auth": ["google"],
    "google-api-python-client": ["googleapiclient"],
    "azure-identity": ["azure"],
    "uvicorn": ["uvicorn"],
    "pydantic-settings": ["pydantic_settings"],
    "sqlalchemy-utils": ["sqlalchemy_utils"],
    "typer-slim": ["typer"],
    "fastapi-slim": ["fastapi"],
    "langchain-community": ["langchain_community"],
}
NAMESPACE_PREFIXES = {
    "google-": "google",
    "azure-": "azure",
    "opentelemetry-": "opentelemetry",
    "zope-": "zope",
    "jaraco-": "jaraco",
    "backports-": "backports",
    "sphinxcontrib-": "sphinxcontrib",
    "types-": None,
}

# Distributions used as CLIs, plugins, drivers or servers rather than imports
NON_IMPORT_DISTS = {
    "gunicorn",
    "uvicorn",
    "hypercorn",
    "daphne",
    "waitress",
    "supervisor",
    "honcho",
    "awscli",
    "pip",
    "setuptools",
    "wheel",
    "build",
    "twine",
    "black",
    "ruff",
    "flake8",
    "pylint",
    "mypy",
    "isort",
    "pre-commit",
    "tox",
    "nox",
    "coverage",
    "pytest",
    "alembic",
    "psycopg2",
    "psycopg2-binary",
    "psycopg",
    "psycopg-binary",
    "pymysql",
    "mysqlclient",
    "asyncpg",
    "aiosqlite",
    "cx-oracle",
    "oracledb",
    "mysql-connector-python",
    "certifi",
    "uvloop",
    "httptools",
    "watchfiles",
    "python-multipart",
    "email-validator",
    "bcrypt",
    "argon2-cffi",
    "cryptography",
    "pyopenssl",
    "gevent",
    "eventlet",
    "greenlet",
    "tzdata",
    "jinja2",
    "pytz",
    "orjson",
    "ujson",
    "brotli",
    "lxml",
    "html5lib",
    "openpyxl",
    "xlrd",
    "pyarrow",
    "fastparquet",
    "tabulate",
    "redis",
    "hiredis",
    "boto3-stubs",
    "celery",
    "flower",
    "sphinx",
    "mkdocs",
    "mkdocs-material",
    "jupyter",
    "notebook",
    "ipykernel",
    "ipython",
    "jupyterlab",
    "streamlit",
    "dvc",
    "invoke",
    "ansible",
    "pip-tools",
    "hatch",
    "hatchling",
    "poetry",
    "poetry-core",
    "pdm",
    "uv",
    "setuptools-scm",
    "cython",
    "maturin",
    "pybind11",
    "nuitka",
    "pyinstaller",
    "django-extensions",
    "whitenoise",
    "sentry-sdk",
    "newrelic",
    "ddtrace",
    "torchvision",
    "torchaudio",
}
NON_IMPORT_PREFIXES = (
    "pytest-",
    "types-",
    "flake8-",
    "mypy-",
    "sphinx-",
    "mkdocs-",
    "django-",
    "flask-",
    "opentelemetry-instrumentation",
    "pre-commit-",
    "jupyterlab-",
)
NON_IMPORT_SUFFIXES = ("-stubs",)

JS_IMPLICIT = (
    "@types/",
    "eslint",
    "prettier",
    "typescript",
    "@babel/",
    "babel-",
    "postcss",
    "autoprefixer",
    "tailwindcss",
    "nodemon",
    "ts-node",
    "tsx",
    "husky",
    "lint-staged",
    "concurrently",
    "cross-env",
    "dotenv-cli",
    "rimraf",
    "npm-run-all",
    "@vitejs/",
    "vite-plugin",
    "webpack",
    "-loader",
    "@swc/",
    "esbuild",
    "pg",
    "pg-hstore",
    "mysql",
    "mysql2",
    "sqlite3",
    "better-sqlite3",
    "tedious",
    "oracledb",
    "@prisma/client",
    "prisma",
    "sharp",
    "next",
    "react-dom",
    "@next/",
    "nuxt",
    "@nuxt/",
    "pm2",
    "serve",
    "http-server",
    "react-scripts",
    "@sveltejs/",
    "svelte",
    "vue",
    "@vue/",
    "@astrojs/",
    "astro",
    "jest",
    "vitest",
    "@testing-library/",
    "playwright",
    "@playwright/",
    "cypress",
)


def _dist_imports(req_name: str) -> set[str]:
    norm = normalize_name(req_name)
    out = set(DIST_TO_IMPORTS.get(norm, []))
    out.add(norm.replace("-", "_"))
    out.add(req_name.replace("-", "_").replace(".", "_"))
    out.add(norm.replace("-", ""))
    for prefix, ns in NAMESPACE_PREFIXES.items():
        if norm.startswith(prefix) and ns:
            out.add(ns)
    if norm.startswith("python-"):
        out.add(norm[7:].replace("-", "_"))
    if norm.endswith("-python"):
        out.add(norm[:-7].replace("-", "_"))
    if norm.startswith("py") and len(norm) > 4:
        out.add(norm[2:].replace("-", "_"))
    return {x.lower() for x in out}


def _is_non_import(norm: str) -> bool:
    return (
        norm in NON_IMPORT_DISTS
        or norm.startswith(NON_IMPORT_PREFIXES)
        or norm.endswith(NON_IMPORT_SUFFIXES)
    )


class PythonDependencyCheck(Check):
    rules = (TL501, TL502, TL505)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        meta = ctx.python
        if not ctx.python_files:
            return
        if not meta.has_dependency_manifest:
            return
        stdlib = set(sys.stdlib_module_names) | {"__future__", "_typeshed", "__main__"}
        local = ctx.local_python_modules
        reqs = meta.requirements
        main_reqs = [r for r in reqs if not r.is_dev]
        import_to_reqs: dict[str, list[Requirement]] = {}
        for r in reqs:
            for imp in _dist_imports(r.name):
                import_to_reqs.setdefault(imp, []).append(r)

        used_imports: dict[str, list] = {}
        for info in ctx.python_files:
            for imp in info.imports:
                used_imports.setdefault(imp.top.lower(), []).append(imp)

        # ---- TL502 / TL505: imported but not declared (or only in dev groups)
        if not meta.dynamic_dependencies:
            reported: set[str] = set()
            for info in ctx.python_files:
                test_like = is_test_path(info.path) or is_aux_path(info.path)
                for imp in info.imports:
                    top = imp.top
                    if imp.guarded or top in stdlib or top in local or top.lower() in reported:
                        continue
                    if top.startswith("_"):
                        continue
                    declared = import_to_reqs.get(top.lower())
                    if declared:
                        if (
                            not test_like
                            and all(r.is_dev for r in declared)
                            and top.lower() not in reported
                        ):
                            r = declared[0]
                            reported.add(top.lower())
                            yield finding(
                                TL505,
                                fingerprint=top,
                                message=f"`{info.path}` imports `{top}`, which is only declared as a dev dependency (`{r.path}`). Production installs will not include it.",
                                evidence=[
                                    ev(ctx, info.path, imp.line, f"imports {imp.full}"),
                                    ev(ctx, r.path, r.line, f"declares {r.name} in a dev group"),
                                ],
                                confidence=Confidence.MEDIUM,
                                fix=f"Move `{r.name}` to the runtime dependencies, or keep the import out of runtime code.",
                            )
                        continue
                    if test_like:
                        continue  # tests/docs/scripts often use tooling deps; avoid noise
                    reported.add(top.lower())
                    manifest = next(
                        (m for m in meta.manifests if m.endswith(".txt")), meta.manifests[0]
                    )
                    edits = []
                    if manifest.endswith(".txt"):
                        edits.append(
                            TextEdit(path=manifest, kind="append", new=top.replace("_", "-"))
                        )
                    yield finding(
                        TL502,
                        fingerprint=top,
                        message=f"`{info.path}` imports `{top}`, but no dependency manifest ({', '.join(sorted(set(meta.manifests)))}) declares it.",
                        evidence=[
                            ev(ctx, info.path, imp.line, f"imports {imp.full}"),
                            ev(ctx, manifest, None, f"does not declare {top}"),
                        ],
                        confidence=Confidence.MEDIUM
                        if top.lower() in {"google", "azure"}
                        else Confidence.HIGH,
                        fix=f"Declare the package that provides `{top}` in {manifest} (the distribution name may differ from the import name).",
                        edits=edits,
                    )

        # ---- TL501: declared but never imported
        mention_blob = self._mention_blob(ctx)
        for r in main_reqs:
            norm = r.normalized
            if _is_non_import(norm) or r.group.startswith("extra:"):
                continue
            imports = _dist_imports(r.name)
            if any(i in used_imports for i in imports):
                continue
            if re.search(r"(?<![\w-])" + re.escape(norm) + r"(?![\w-])", mention_blob, re.I) or any(
                re.search(r"[\"']" + re.escape(i) + r"[\"'.]", mention_blob) for i in imports
            ):
                continue
            yield finding(
                TL501,
                fingerprint=f"{r.path}|{norm}",
                message=f"`{r.name}` is declared in `{r.path}` but nothing imports it ({', '.join(sorted(imports)[:3])}) and no script, Dockerfile or config mentions it.",
                evidence=[ev(ctx, r.path, r.line, f"declares {r.name}")],
                confidence=Confidence.MEDIUM,
                fix=f"Remove `{r.name}` if it is no longer needed (plugins loaded by name are an exception).",
                edits=[
                    TextEdit(
                        path=r.path,
                        kind="replace",
                        line=r.line,
                        old=ctx.read(r.path).splitlines()[r.line - 1],
                        new="",
                    )
                ]
                if r.path.endswith(".txt") and r.line and ctx.read(r.path)
                else [],
                verification="Searched every Python import (AST) plus string mentions in Python, Dockerfiles, compose, workflows, Makefiles, Procfiles and config files.",
            )

    def _mention_blob(self, ctx: RepoContext) -> str:
        parts = []
        for f in ctx.files:
            name = f.rsplit("/", 1)[-1].lower()
            if name.startswith(
                ("dockerfile", "docker-compose", "compose.", "procfile", "makefile", "justfile")
            ) or name.endswith((".yml", ".yaml", ".cfg", ".ini", ".sh", ".toml")):
                if (
                    name
                    in (
                        "pyproject.toml",
                        "poetry.lock",
                        "uv.lock",
                        "pipfile.lock",
                    )
                    or name.startswith("requirements")
                ) and name != "pyproject.toml":
                    continue
                text = ctx.read(f)
                if text:
                    if name == "pyproject.toml":
                        # only tool configuration, not the dependency arrays themselves
                        text = "\n".join(
                            line
                            for line in text.splitlines()
                            if line.lstrip().startswith(("plugins", "addopts", "[tool."))
                        )
                    parts.append(text)
        for info in ctx.python_files:
            t = ctx.read(info.path)
            if t:
                parts.append("\n".join(re.findall(r"[\"'][\w.:-]+[\"']", t)))
        return "\n".join(parts)


class JsDependencyCheck(Check):
    rules = (TL503, TL504, TL505)

    def run(self, ctx: RepoContext) -> Iterator[Finding]:
        pkgs = [p for p in ctx.node.packages if not p.error]
        if not pkgs:
            return
        alias_prefixes = self._aliases(ctx)
        workspace_names = {p.name for p in pkgs if p.name}
        root = ctx.node.root_package
        used_by_pkg: dict[str, set[str]] = {p.path: set() for p in pkgs}
        reported: set[tuple[str, str]] = set()
        for js in ctx.js_files:
            owner = ctx.node.package_for(js.path)
            if owner is None:
                continue
            declared = set(owner.deps())
            if root and root is not owner:
                declared |= set(root.deps())
            prod = set(owner.deps("dependencies", "peerDependencies", "optionalDependencies"))
            test_like = (
                is_test_path(js.path)
                or is_aux_path(js.path)
                or js.path.rsplit("/", 1)[-1].startswith(
                    (
                        "vite.config",
                        "vitest.config",
                        "jest.config",
                        "webpack.config",
                        "next.config",
                        "tailwind.config",
                        "postcss.config",
                        "eslint.config",
                        "rollup.config",
                        "playwright.config",
                        "astro.config",
                        "svelte.config",
                        "nuxt.config",
                    )
                )
            )
            for spec, line in js.imports:
                if any(spec.startswith(a) for a in alias_prefixes):
                    continue
                name = js_package_name(spec)
                if not name:
                    continue
                used_by_pkg[owner.path].add(name)
                if root and root is not owner:
                    used_by_pkg[root.path].add(name)
                if name in workspace_names or (owner.name and name == owner.name):
                    continue
                if name not in declared and f"@types/{name}" not in declared:
                    key = (owner.path, name)
                    if key in reported:
                        continue
                    reported.add(key)
                    yield finding(
                        TL504,
                        fingerprint=f"{owner.path}|{name}",
                        message=f"`{js.path}` imports `{name}`, but `{owner.path}` does not declare it.",
                        evidence=[
                            ev(ctx, js.path, line, f"imports '{spec}'"),
                            ev(
                                ctx,
                                owner.path,
                                owner.line_of("dependencies"),
                                f"does not list {name}",
                            ),
                        ],
                        severity=Severity.MEDIUM if test_like else Severity.HIGH,
                        confidence=Confidence.HIGH,
                        fix=f"Add `{name}` to {'devDependencies' if test_like else 'dependencies'} in {owner.path}.",
                    )
                elif (
                    name not in prod
                    and not test_like
                    and name in declared
                    and not spec.startswith("@types/")
                ):
                    key = (owner.path, "dev:" + name)
                    if key in reported or js.path.endswith((".d.ts",)):
                        continue
                    if (
                        owner.data.get("private") is True
                        and not owner.bins
                        and not owner.data.get("main")
                    ):
                        continue  # apps that bundle everything (Vite/Next) legitimately import devDependencies
                    reported.add(key)
                    yield finding(
                        TL505,
                        fingerprint=f"js|{owner.path}|{name}",
                        message=f"`{js.path}` imports `{name}`, which `{owner.path}` lists only in devDependencies.",
                        evidence=[
                            ev(ctx, js.path, line, f"imports '{spec}'"),
                            ev(
                                ctx,
                                owner.path,
                                owner.line_of(name, after="devDependencies"),
                                f"devDependency {name}",
                            ),
                        ],
                        confidence=Confidence.MEDIUM,
                        fix=f"Move `{name}` to dependencies in {owner.path}.",
                    )

        for pkg in pkgs:
            used = used_by_pkg.get(pkg.path, set())
            blob = self._config_blob(ctx, pkg)
            for name in pkg.deps("dependencies"):
                if name in used or any(
                    name.startswith(p) or p in name
                    for p in JS_IMPLICIT
                    if p.endswith(("/", "-")) or p.startswith("-")
                ):
                    continue
                if name in JS_IMPLICIT or name in workspace_names:
                    continue
                if re.search(r"(?<![\w@/-])" + re.escape(name) + r"(?![\w-])", blob):
                    continue
                if any(f.endswith((".jsx", ".tsx")) for f in ctx.files) and name == "react":
                    continue
                yield finding(
                    TL503,
                    fingerprint=f"{pkg.path}|{name}",
                    message=f"`{name}` is in `{pkg.path}` dependencies but no source file imports it and no script/config references it.",
                    evidence=[
                        ev(
                            ctx,
                            pkg.path,
                            pkg.line_of(name, after="dependencies"),
                            f"depends on {name}",
                        )
                    ],
                    confidence=Confidence.MEDIUM,
                    fix=f"Remove `{name}` (e.g. `npm uninstall {name}`) if it is unused.",
                    verification="Searched import/require/dynamic import statements in JS/TS files under the package plus scripts and *.config.* / rc files.",
                )

    def _aliases(self, ctx: RepoContext) -> list[str]:
        prefixes = ["@/", "~/", "#", "$"]
        import json

        for f in ctx.files:
            name = f.rsplit("/", 1)[-1]
            if name.startswith(("tsconfig", "jsconfig")) and name.endswith(".json"):
                text = ctx.read(f) or ""
                try:
                    data = json.loads(re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S))
                except ValueError:
                    continue
                paths = (
                    ((data.get("compilerOptions") or {}).get("paths") or {})
                    if isinstance(data, dict)
                    else {}
                )
                for key in paths:
                    prefixes.append(key.rstrip("*"))
        return [p for p in prefixes if p]

    def _config_blob(self, ctx: RepoContext, pkg) -> str:
        parts = [" ".join(pkg.scripts.values())]
        for k in (
            "eslintConfig",
            "babel",
            "jest",
            "prettier",
            "browserslist",
            "stylelint",
            "lint-staged",
            "nodemonConfig",
        ):
            if k in pkg.data:
                parts.append(str(pkg.data[k]))
        base = pkg.dir
        for f in ctx.files:
            if base and not f.startswith(base + "/"):
                continue
            name = f.rsplit("/", 1)[-1]
            if (
                ".config." in name
                or (name.startswith(".") and ("rc" in name or name.endswith(".json")))
                or name in ("Dockerfile", "Procfile", "vercel.json", "netlify.toml")
            ):
                t = ctx.read(f)
                if t:
                    parts.append(t)
        return "\n".join(parts)
