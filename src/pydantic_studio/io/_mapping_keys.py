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
    from pydantic_studio.exceptions import ValidationFailedError
    from pydantic_studio.tree.nodes import _model_dump_python_for_serializer_key_check

    try:
        instance = tree.to_instance()
    except ValidationFailedError:
        # ``fill`` supports incomplete trees, so no validated model output exists.
        # Walk its nodes with the same field-exclusion rules used by stub output.
        _reject_visible_tuple_mapping_keys_for_node(tree.root, "")
        return

    output = _model_dump_python_for_serializer_key_check(instance, by_alias=False)
    _reject_tuple_mapping_keys(output, "")


def _reject_visible_tuple_mapping_keys_for_node(node: Any, path: str) -> None:
    from pydantic_studio.tree.nodes import (
        AnyValueNode,
        GroupNode,
        MappingNode,
        SequenceNode,
        UnionNode,
        _field_excluded_for_value,
    )

    if getattr(node, "emit_null", False):
        return
    if getattr(node, "omitted", False) and not getattr(node, "required", False):
        return
    if isinstance(node, GroupNode):
        is_root_model = bool(getattr(node.schema_class, "__pydantic_root_model__", False))
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is not None and _field_excluded_for_value(
                field_info,
                child.to_python(),
            ):
                continue
            child_path = path if is_root_model and child.name == "root" else _field_path(
                path,
                child.name,
            )
            _reject_visible_tuple_mapping_keys_for_node(child, child_path)
        _reject_tuple_mapping_keys(node.extra_values, path)
        return
    if isinstance(node, SequenceNode):
        for index, item in enumerate(node.items):
            item_path = f"{path}[{index}]" if path else f"[{index}]"
            _reject_visible_tuple_mapping_keys_for_node(item, item_path)
        return
    if isinstance(node, MappingNode):
        for key_node, value_node in node.entries:
            key = key_node.to_python()
            if isinstance(key, tuple):
                _raise_lossy_tuple_key(path, key)
            _reject_visible_tuple_mapping_keys_for_node(
                value_node,
                _mapping_item_path(path, key),
            )
        return
    if isinstance(node, UnionNode) and node.selected is not None:
        _reject_visible_tuple_mapping_keys_for_node(node.selected, path)
        return
    if isinstance(node, AnyValueNode):
        _reject_tuple_mapping_keys(node.to_python(), path)


def _reject_tuple_mapping_keys(value: Any, path: str) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, tuple):
                _raise_lossy_tuple_key(path, key)
            _reject_tuple_mapping_keys(item, _mapping_item_path(path, key))
        return
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        for index, item in enumerate(value):
            _reject_tuple_mapping_keys(item, f"{path}[{index}]" if path else f"[{index}]")


def _mapping_item_path(path: str, key: Any) -> str:
    if isinstance(key, str) and key.isidentifier():
        return f"{path}.{key}" if path else key
    return f"{path}[{key!r}]" if path else f"[{key!r}]"


def _field_path(path: str, field_name: str) -> str:
    return f"{path}.{field_name}" if path else field_name


def _raise_lossy_tuple_key(path: str, key: tuple[Any, ...]) -> None:
    location = path or "<root>"
    msg = (
        f"{location}: mapping key {key!r} cannot round-trip through "
        "JSON, YAML, or TOML because tuple keys serialize as strings"
    )
    raise ValueError(msg)
