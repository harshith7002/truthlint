"""User configuration: ``.truthlint.toml`` or ``[tool.truthlint]`` in ``pyproject.toml``.

Example::

    [tool.truthlint]
    exclude = ["examples/**", "vendor/"]
    disable = ["TL402"]
    ignore_env = ["MY_CI_ONLY_VAR"]
    min_severity = "low"
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError, field_validator

from .models import Severity


class TraceConfig(BaseModel):
    exclude: list[str] = Field(default_factory=list)
    disable: list[str] = Field(default_factory=list)
    ignore_env: list[str] = Field(default_factory=list)
    min_severity: Severity = Severity.INFO
    max_file_size: int = 1_000_000
    max_files: int = 50_000

    @field_validator("disable")
    @classmethod
    def _upper(cls, v: list[str]) -> list[str]:
        return [x.strip().upper() for x in v]


def load_config(root: Path) -> tuple[TraceConfig, str | None, str | None]:
    """Return (config, source_path, error_message)."""
    candidates = [root / ".truthlint.toml", root / "pyproject.toml"]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
        except tomllib.TOMLDecodeError as exc:
            if path.name == ".truthlint.toml":
                return TraceConfig(), path.name, f"invalid TOML: {exc}"
            continue  # malformed pyproject is reported by the TL001 rule instead
        section = data if path.name == ".truthlint.toml" else data.get("tool", {}).get("truthlint")
        if section is None:
            continue
        if path.name == ".truthlint.toml" and "tool" in section and "truthlint" in section["tool"]:
            section = section["tool"]["truthlint"]
        try:
            return TraceConfig.model_validate(section), path.name, None
        except ValidationError as exc:
            err = exc.errors()[0]
            key = ".".join(str(part) for part in err["loc"])
            error_message = err["msg"]
            invalid_value = err["input"]
            message = f"invalid configuration: {key}: {error_message} (got {invalid_value!r})"
            return TraceConfig(), path.name, message
    return TraceConfig(), None, None
