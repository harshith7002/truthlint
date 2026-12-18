"""All analysis checks, in execution order."""

from __future__ import annotations

from .base import RULES, Check, RuleInfo
from .build import ManifestCheck
from .commands import CICommandCheck, DocCommandCheck, ScriptCommandCheck
from .containers import DockerCheck
from .deps import JsDependencyCheck, PythonDependencyCheck
from .docs import DocReferenceCheck
from .env import EnvVarCheck
from .runtime import GoRuntimeCheck, NodeRuntimeCheck, PythonRuntimeCheck

# Heuristic rules with a higher false-positive risk run only with --deep.
DEEP_ONLY = {"TL104", "TL302", "TL402", "TL501", "TL503"}


def default_checks() -> list[Check]:
    return [
        ManifestCheck(),
        PythonRuntimeCheck(),
        NodeRuntimeCheck(),
        GoRuntimeCheck(),
        DocCommandCheck(),
        DocReferenceCheck(),
        CICommandCheck(),
        ScriptCommandCheck(),
        EnvVarCheck(),
        PythonDependencyCheck(),
        JsDependencyCheck(),
        DockerCheck(),
    ]


__all__ = ["DEEP_ONLY", "RULES", "Check", "RuleInfo", "default_checks"]
