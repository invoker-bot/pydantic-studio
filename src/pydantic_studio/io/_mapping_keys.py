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

    runtime_output = _model_dump_python_for_serializer_key_check(
        instance,
        by_alias=False,
    )
    json_output = tree.to_output_python(by_alias=False)
    _reject_lossy_tuple_mapping_projections(runtime_output, json_output, "")


def reject_lossy_stub_mapping_keys(tree: FormTree) -> None:
    """Validate the schema-aware, potentially incomplete ``fill`` tree."""
    _reject_visible_tuple_mapping_keys_for_node(tree.root, "")


def _reject_lossy_tuple_mapping_projections(
    runtime_value: Any,
    json_value: Any,
    path: str,
) -> None:
    from pydantic_studio.tree.nodes import _pydantic_json_mapping_key

    if isinstance(runtime_value, Mapping):
        if not isinstance(json_value, Mapping):
            # A serializer changed the container shape, so the default mapping-key
            # projection is not what reaches disk. Trust that explicit contract.
            return
        for key, item in runtime_value.items():
            projected_key = _pydantic_json_mapping_key(key)
            if isinstance(key, tuple) and projected_key in json_value:
                _raise_lossy_tuple_key(path, key)
            output_key = _matching_output_key(json_value, key, projected_key)
            if output_key is None:
                continue
            _reject_lossy_tuple_mapping_projections(
                item,
                json_value[output_key],
                _mapping_item_path(path, key),
            )
        return
    if isinstance(runtime_value, Sequence) and not isinstance(
        runtime_value,
        str | bytes | bytearray,
    ):
        if not isinstance(json_value, Sequence) or isinstance(
            json_value,
            str | bytes | bytearray,
        ):
            return
        for index, (runtime_item, json_item) in enumerate(
            zip(runtime_value, json_value, strict=False),
        ):
            item_path = f"{path}[{index}]" if path else f"[{index}]"
            _reject_lossy_tuple_mapping_projections(
                runtime_item,
                json_item,
                item_path,
            )


def _matching_output_key(
    output: Mapping[Any, Any],
    runtime_key: Any,
    projected_key: str,
) -> Any | None:
    try:
        if runtime_key in output:
            return runtime_key
    except TypeError:
        pass
    if projected_key in output:
        return projected_key
    return None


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
