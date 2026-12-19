"""CI configuration: GitHub Actions workflows and GitLab CI."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from . import yamlx


@dataclass
class CIStep:
    workflow: str
    job: str
    name: str | None
    uses: str | None
    run: str | None
    run_line: int | None
    with_: dict[str, Any]
    with_lines: dict[str, int | None]
    working_directory: str | None
    line: int | None
    continues_shell: bool = False
    cwd_unknown: bool = False


@dataclass
class CIRuntimeClaim:
    runtime: str  # "python" | "node" | "go"
    raw: str
    path: str
    line: int | None
    via: str


@dataclass
class CIConfig:
    path: str
    system: str  # "github-actions" | "gitlab-ci"
    steps: list[CIStep] = field(default_factory=list)
    runtime_claims: list[CIRuntimeClaim] = field(default_factory=list)
    error: str | None = None


_MATRIX_REF = re.compile(r"^\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}$")


def _matrix_values(
    strategy: Any, key: str, *, skip_ambiguous: bool = False
) -> list[tuple[str, int | None]]:
    if not isinstance(strategy, dict):
        return []
    matrix = strategy.get("matrix")
    if not isinstance(matrix, dict):
        return []
    if (
        skip_ambiguous
        and key not in matrix
        and any(name not in ("include", "exclude") for name, _ in yamlx.items(matrix))
    ):
        # A later include can replace a value added to another matrix axis.
        return []
    out: list[tuple[str, int | None]] = []
    vals = matrix.get(key)
    line = yamlx.value_line(matrix, key)
    if isinstance(vals, list):
        out += [(str(v), line) for v in vals if not isinstance(v, dict | list)]
    elif isinstance(vals, str | int | float) and not str(vals).startswith("${{"):
        out.append((str(vals), line))
    exclusions = matrix.get("exclude")
    if skip_ambiguous and exclusions:
        # Without expanding every combination, keep only values that no exclusion
        # could remove. Explicit include entries are applied after exclusions.
        if not isinstance(exclusions, list) or any(
            not isinstance(exclusion, dict)
            or key not in exclusion
            or not isinstance(exclusion[key], str | int | float)
            or "${{" in str(exclusion[key])
            for exclusion in exclusions
        ):
            out = []
        else:
            excluded = {str(exclusion[key]) for exclusion in exclusions}
            out = [(val, line) for val, line in out if val not in excluded]
    for inc in matrix.get("include") or []:
        if isinstance(inc, dict) and key in inc:
            out.append((str(inc[key]), yamlx.value_line(inc, key)))
    return out


def parse_github_workflow(text: str, path: str) -> CIConfig:
    cfg = CIConfig(path, "github-actions")
    try:
        data = yamlx.load_yaml(text)
    except Exception as exc:  # yaml.YAMLError and friends
        cfg.error = f"invalid YAML: {str(exc).splitlines()[0]}"
        return cfg
    if not isinstance(data, dict):
        cfg.error = "workflow is not a mapping"
        return cfg
    jobs = data.get("jobs")
    wf_defaults_dir = _defaults_wd(data)
    for job_name, job in yamlx.items(jobs):
        if not isinstance(job, dict):
            continue
        job_wd = _defaults_wd(job) or wf_defaults_dir
        strategy = job.get("strategy")
        for step in job.get("steps") or []:
            if not isinstance(step, dict):
                continue
            with_ = step.get("with") if isinstance(step.get("with"), dict) else {}
            with_lines = {k: yamlx.value_line(with_, k) for k, _ in yamlx.items(with_)}
            run = step.get("run") if isinstance(step.get("run"), str) else None
            s = CIStep(
                workflow=path,
                job=str(job_name),
                name=step.get("name") if isinstance(step.get("name"), str) else None,
                uses=step.get("uses") if isinstance(step.get("uses"), str) else None,
                run=run,
                run_line=yamlx.value_line(step, "run") if run else None,
                with_=dict(yamlx.items(with_)),
                with_lines=with_lines,
                working_directory=step.get("working-directory")
                if isinstance(step.get("working-directory"), str)
                else job_wd,
                line=step.get("__line__"),
            )
            cfg.steps.append(s)
            if s.uses:
                action = s.uses.split("@", 1)[0].lower()
                for runtime, act, key in (
                    ("python", "actions/setup-python", "python-version"),
                    ("node", "actions/setup-node", "node-version"),
                    ("go", "actions/setup-go", "go-version"),
                ):
                    if action == act and key in s.with_:
                        raw = str(s.with_[key])
                        mref = _MATRIX_REF.match(raw.strip())
                        if mref:
                            for val, line in _matrix_values(
                                strategy, mref.group(1), skip_ambiguous=runtime == "go"
                            ):
                                cfg.runtime_claims.append(
                                    CIRuntimeClaim(runtime, val, path, line, f"{job_name} matrix")
                                )
                        elif "${{" not in raw:
                            # setup-go accepts one version selector, including ranges.
                            pieces = [raw] if runtime == "go" else raw.split("\n")
                            via = f"{job_name} {act}" if runtime == "go" else act
                            for piece in pieces:
                                if piece.strip():
                                    cfg.runtime_claims.append(
                                        CIRuntimeClaim(
                                            runtime,
                                            piece.strip(),
                                            path,
                                            s.with_lines.get(key),
                                            via,
                                        )
                                    )
        container = job.get("container")
        image = (
            container
            if isinstance(container, str)
            else (container or {}).get("image")
            if isinstance(container, dict)
            else None
        )
        if isinstance(image, str):
            _image_claim(
                cfg, image, path, yamlx.value_line(job, "container"), f"{job_name} container"
            )
    return cfg


def _defaults_wd(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    d = obj.get("defaults")
    if isinstance(d, dict) and isinstance(d.get("run"), dict):
        wd = d["run"].get("working-directory")
        return wd if isinstance(wd, str) else None
    return None


def _image_claim(cfg: CIConfig, image: str, path: str, line: int | None, via: str) -> None:
    m = re.match(r"^(?:[\w.-]+/)*(python|node):(\d+(?:\.\d+)*)", image.strip())
    if m:
        cfg.runtime_claims.append(CIRuntimeClaim(m.group(1), m.group(2), path, line, via))


_GITLAB_SCRIPT_KEYS = ("before_script", "script", "after_script")
_GITLAB_MAX_ITEMS = 50_000
_GITLAB_MAX_SCRIPT_CHARS = 5_000_000
_GITLAB_EXPANSION_LIMIT = "GitLab CI expansion limit reached; some jobs or commands were skipped"
_GITLAB_GLOBAL_KEYS = {
    "default",
    "include",
    "stages",
    "types",
    "workflow",
    "variables",
    "spec",
    "image",
    "services",
    "cache",
    "before_script",
    "after_script",
}


@dataclass
class _GitLabBudget:
    items: int
    chars: int
    exhausted: bool = False

    def take(self, items: int = 1, chars: int = 0) -> bool:
        self.items -= items
        self.chars -= chars
        self.exhausted = self.items < 0 or self.chars < 0
        return not self.exhausted


def _gitlab_sources(job: dict) -> dict[str, dict]:
    # Keep the original mapping for each value so inherited commands retain their
    # source lines. Script arrays and image values replace the parent's values.
    sources = {key: job for key in (*_GITLAB_SCRIPT_KEYS, "image", "trigger") if key in job}
    if "inherit" in job:
        inherit = job["inherit"]
        # The default subkey is deep-merged independently from inherit:variables.
        if not isinstance(inherit, dict) or "default" in inherit:
            sources["inherit"] = job
    return sources


def _gitlab_resolve_job(
    jobs: dict[str, dict],
    name: str,
    cache: dict[tuple[str, int], dict[str, dict]],
    budget: _GitLabBudget,
    ancestors: tuple[str, ...] = (),
) -> dict[str, dict] | None:
    # GitLab supports at most eleven inheritance levels.
    if name not in jobs or name in ancestors or len(ancestors) > 11:
        return None
    if not budget.take():
        return None
    cache_key = (name, len(ancestors))
    if cache_key in cache:
        return cache[cache_key]
    job = jobs[name]
    parents = job.get("extends", [])
    if isinstance(parents, str):
        parents = [parents]
    if not isinstance(parents, list):
        return None
    if not budget.take(len(parents)) or not all(isinstance(parent, str) for parent in parents):
        return None
    sources: dict[str, dict] = {}
    for parent in parents:
        inherited = _gitlab_resolve_job(jobs, parent, cache, budget, (*ancestors, name))
        if inherited is None:
            return None
        sources.update(inherited)
    sources.update(_gitlab_sources(job))
    cache[cache_key] = sources
    return sources


def _gitlab_inherits_default(sources: dict[str, dict], key: str) -> bool:
    source = sources.get("inherit")
    if source is None:
        return True
    inherit = source["inherit"]
    if not isinstance(inherit, dict):
        return False
    policy = inherit.get("default", True)
    return policy is True or (isinstance(policy, list) and key in policy)


def _gitlab_script_commands(
    value: Any,
    line: int | None,
    budget: _GitLabBudget,
    ancestors: tuple[int, ...] = (),
) -> Iterator[tuple[str, int | None]]:
    # GitLab accepts nested script arrays up to ten levels. The global budget
    # also bounds repeated alias expansion and the work of the command verifier.
    if not budget.take(chars=len(value) if isinstance(value, str) else 0):
        return
    if isinstance(value, str):
        yield value, line
    elif isinstance(value, list) and len(ancestors) < 10 and id(value) not in ancestors:
        for idx, item in enumerate(value):
            yield from _gitlab_script_commands(
                item, yamlx.sequence_line(value, idx) or line, budget, (*ancestors, id(value))
            )
            if budget.exhausted:
                return


def parse_gitlab_ci(text: str, path: str) -> CIConfig:
    cfg = CIConfig(path, "gitlab-ci")
    try:
        data = yamlx.load_yaml(text)
    except Exception as exc:
        cfg.error = f"invalid YAML: {str(exc).splitlines()[0]}"
        return cfg
    if not isinstance(data, dict):
        return cfg
    if isinstance(data.get("image"), str):
        _image_claim(cfg, data["image"], path, yamlx.value_line(data, "image"), "default image")
    jobs = {
        str(name): job
        for name, job in yamlx.items(data)
        if isinstance(job, dict) and name not in _GITLAB_GLOBAL_KEYS
    }
    defaults = data.get("default")
    defaults = defaults if isinstance(defaults, dict) else {}
    cache: dict[tuple[str, int], dict[str, dict]] = {}
    budget = _GitLabBudget(_GITLAB_MAX_ITEMS, _GITLAB_MAX_SCRIPT_CHARS)
    image_sources: set[int] = set()
    for job_name, job in jobs.items():
        if job_name.startswith("."):
            continue
        resolved = _gitlab_resolve_job(jobs, job_name, cache, budget)
        if budget.exhausted:
            cfg.error = _GITLAB_EXPANSION_LIMIT
            return cfg
        if resolved is None:
            # Missing included templates and invalid inheritance cannot establish
            # defaults or parent values. Still check explicitly written commands.
            sources = _gitlab_sources(job)
        else:
            sources = dict(resolved)
            if "trigger" not in sources:
                for key in ("before_script", "after_script", "image"):
                    if (
                        key not in sources
                        and key in defaults
                        and _gitlab_inherits_default(sources, key)
                    ):
                        sources[key] = defaults
        image_source = sources.get("image", {})
        img = image_source.get("image")
        if isinstance(img, str) and id(image_source) not in image_sources:
            via = "default image" if image_source is defaults else f"{job_name} image"
            _image_claim(cfg, img, path, yamlx.value_line(image_source, "image"), via)
            image_sources.add(id(image_source))
        continues_shell = False
        cwd_unknown = resolved is None and "before_script" not in sources
        for key in _GITLAB_SCRIPT_KEYS:
            if key == "after_script":
                continues_shell = False
                cwd_unknown = False
            source = sources.get(key, {})
            if key not in source:
                continue
            for command, line in _gitlab_script_commands(
                source[key], yamlx.value_line(source, key), budget
            ):
                cfg.steps.append(
                    CIStep(
                        path,
                        str(job_name),
                        None,
                        None,
                        command,
                        line,
                        {},
                        {},
                        None,
                        line,
                        continues_shell=continues_shell,
                        cwd_unknown=cwd_unknown,
                    )
                )
                continues_shell = continues_shell or bool(command)
            if budget.exhausted:
                cfg.error = _GITLAB_EXPANSION_LIMIT
                return cfg
    return cfg
