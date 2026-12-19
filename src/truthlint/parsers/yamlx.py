"""Safe YAML loading that keeps line numbers.

Mappings get two hidden keys: ``__line__`` (line of the mapping) and
``__lines__`` ({key: (value_line, is_block_scalar)}). Sequences retain the
locations of their items. Only ``yaml.SafeLoader``
constructors are used, so no arbitrary objects can be instantiated.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import yaml


class _LineLoader(yaml.SafeLoader):
    pass


class _LineSequence(list[Any]):
    def __init__(self, item_lines: list[int]) -> None:
        super().__init__()
        self.item_lines = item_lines


def _construct_sequence(loader: _LineLoader, node: yaml.SequenceNode) -> Iterator[_LineSequence]:
    # Store marks on the constructed sequence, so YAML aliases reuse their
    # source locations instead of expanding a new metadata tree per reference.
    sequence = _LineSequence(
        [
            item.start_mark.line
            + 1
            + (isinstance(item, yaml.ScalarNode) and item.style in ("|", ">"))
            for item in node.value
        ]
    )
    yield sequence
    sequence.extend(loader.construct_sequence(node))


def _construct_mapping(loader: _LineLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
    mapping = yaml.SafeLoader.construct_mapping(loader, node, deep=True)
    lines: dict[Any, tuple[int, bool]] = {}
    for key_node, value_node in node.value:
        try:
            key = loader.construct_object(key_node, deep=True)
        except Exception:  # pragma: no cover - exotic keys
            continue
        if isinstance(key, list | dict):
            continue
        block = isinstance(value_node, yaml.ScalarNode) and value_node.style in ("|", ">")
        lines[key] = (value_node.start_mark.line + 1, block)
    mapping["__line__"] = node.start_mark.line + 1
    mapping["__lines__"] = lines
    return mapping


_LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)
_LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_SEQUENCE_TAG, _construct_sequence)


def load_yaml(text: str) -> Any:
    """Raises yaml.YAMLError on malformed input."""
    return yaml.load(text, Loader=_LineLoader)


def items(mapping: Any) -> list[tuple[Any, Any]]:
    if not isinstance(mapping, dict):
        return []
    return [(k, v) for k, v in mapping.items() if k not in ("__line__", "__lines__")]


def value_line(mapping: Any, key: Any) -> int | None:
    if isinstance(mapping, dict):
        info = mapping.get("__lines__", {}).get(key)
        if info:
            line, block = info
            return line + 1 if block else line
        return mapping.get("__line__")
    return None


def sequence_line(sequence: Any, index: int) -> int | None:
    if isinstance(sequence, _LineSequence) and 0 <= index < len(sequence.item_lines):
        return sequence.item_lines[index]
    return None


def strip_meta(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: strip_meta(v) for k, v in obj.items() if k not in ("__line__", "__lines__")}
    if isinstance(obj, list):
        return [strip_meta(x) for x in obj]
    return obj
