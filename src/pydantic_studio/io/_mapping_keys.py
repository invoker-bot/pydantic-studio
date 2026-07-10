"""Persistence-only validation for mapping keys."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pydantic_studio.tree.nodes import FormTree


def reject_lossy_mapping_keys(tree: FormTree) -> None:
    """Reject mapping keys whose serialized text cannot restore their runtime type.

    Pydantic's JSON-mode serialization flattens tuple mapping keys to comma-separated
    strings.  JSON, YAML, and TOML then all persist that normalized string, so a later
    load cannot validate it back into the tuple key annotation.
    """
    _reject_tuple_mapping_keys(tree.to_python(), "")


def _reject_tuple_mapping_keys(value: Any, path: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, tuple):
                location = path or "<root>"
                msg = (
                    f"{location}: mapping key {key!r} cannot round-trip through "
                    "JSON, YAML, or TOML because tuple keys serialize as strings"
                )
                raise ValueError(msg)
            _reject_tuple_mapping_keys(item, _mapping_item_path(path, key))
        return
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        for index, item in enumerate(value):
            _reject_tuple_mapping_keys(item, f"{path}[{index}]" if path else f"[{index}]")


def _mapping_item_path(path: str, key: Any) -> str:
    if isinstance(key, str) and key.isidentifier():
        return f"{path}.{key}" if path else key
    return f"{path}[{key!r}]" if path else f"[{key!r}]"
