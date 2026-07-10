"""Persistence-only validation for mapping keys."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from pydantic_studio.tree.nodes import FormTree


def reject_lossy_mapping_keys(tree: FormTree) -> None:
    """Reject mapping keys whose serialized text cannot restore their runtime type.

    Pydantic's default JSON-mode serialization flattens tuple mapping keys to
    comma-separated strings. Before rejecting one, validate the actual persistence
    projection through the schema and confirm whether the same tuple key/value returns.
    """
    from pydantic_studio.exceptions import ValidationFailedError

    try:
        instance = tree.to_instance()
    except ValidationFailedError:
        # ``fill`` supports incomplete trees, so no validated model output exists.
        # Walk its nodes with the same field-exclusion rules used by stub output.
        _reject_visible_tuple_mapping_keys_for_node(tree.root, "")
        return

    runtime_output = _raw_python_state(
        instance,
        by_alias=True,
        node=tree.root,
        allow_node_fallback=True,
    )
    json_output = tree.to_output_python(by_alias=True)
    schema = tree.schema_class
    if schema is None:
        msg = "FormTree.schema_class is not set"
        raise RuntimeError(msg)
    try:
        restored_instance = schema.model_validate(
            json_output,
            by_name=True,
        )
        restored_output = _raw_python_state(
            restored_instance,
            by_alias=True,
            node=tree.root,
            allow_node_fallback=False,
        )
    except Exception:
        restored_output = _UNRESTORED
    _reject_unrestored_tuple_mapping_keys(runtime_output, restored_output, "")


def reject_lossy_stub_mapping_keys(tree: FormTree) -> None:
    """Validate the schema-aware, potentially incomplete ``fill`` tree."""
    _reject_visible_tuple_mapping_keys_for_node(tree.root, "")


_UNRESTORED = object()


def _raw_python_state(
    value: Any,
    *,
    by_alias: bool,
    node: Any | None = None,
    annotation: Any | None = None,
    allow_node_fallback: bool = False,
) -> Any:
    from pydantic import BaseModel

    from pydantic_studio.tree.nodes import (
        GroupNode,
        MappingNode,
        SequenceNode,
        UnionNode,
        _field_excluded_for_value,
        _field_output_key,
    )
    from pydantic_studio.types.core_schema_fallback import _strip_or_unwrap_existing

    if isinstance(value, BaseModel):
        group_node = node if isinstance(node, GroupNode) else None
        if getattr(value.__class__, "__pydantic_root_model__", False):
            root_value = cast("Any", value).root
            root_info = value.__class__.model_fields["root"]
            if _field_excluded_for_value(root_info, root_value):
                return None
            root_node = group_node.find("root") if group_node is not None else None
            return _raw_python_state(
                root_value,
                by_alias=by_alias,
                node=root_node,
                annotation=root_info.annotation,
                allow_node_fallback=allow_node_fallback,
            )

        output: dict[Any, Any] = {}
        for field_name, field_info in value.__class__.model_fields.items():
            field_value = getattr(value, field_name)
            if _field_excluded_for_value(field_info, field_value):
                continue
            output_key = _field_output_key(
                field_name,
                field_info,
                by_alias=by_alias,
            )
            child_node = group_node.find(field_name) if group_node is not None else None
            output[output_key] = _raw_python_state(
                field_value,
                by_alias=by_alias,
                node=child_node,
                annotation=field_info.annotation,
                allow_node_fallback=allow_node_fallback,
            )
        for key, item in (value.model_extra or {}).items():
            output[key] = _raw_python_state(
                item,
                by_alias=by_alias,
                allow_node_fallback=allow_node_fallback,
            )
        return output

    if isinstance(node, UnionNode) and node.selected is not None:
        selected_annotation = None
        if (
            node.variant_annotations is not None
            and node.selected_index is not None
            and node.selected_index < len(node.variant_annotations)
        ):
            selected_annotation = node.variant_annotations[node.selected_index]
        return _raw_python_state(
            value,
            by_alias=by_alias,
            node=node.selected,
            annotation=selected_annotation,
            allow_node_fallback=allow_node_fallback,
        )
    if (
        (isinstance(node, MappingNode) and not isinstance(value, Mapping))
        or (isinstance(node, SequenceNode) and not _is_supported_sequence(value))
    ) and isinstance(annotation, type):
        unwrapped = _strip_or_unwrap_existing(value, annotation)
        value = (
            node.to_python()
            if unwrapped is None and allow_node_fallback and value is not None
            else unwrapped
        )

    if isinstance(value, Mapping):
        mapping_node = node if isinstance(node, MappingNode) else None
        output_mapping: dict[Any, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            value_node = None
            if mapping_node is not None and index < len(mapping_node.entries):
                value_node = mapping_node.entries[index][1]
            output_mapping[key] = _raw_python_state(
                item,
                by_alias=by_alias,
                node=value_node,
                annotation=(
                    mapping_node.value_annotation
                    if mapping_node is not None
                    else None
                ),
                allow_node_fallback=allow_node_fallback,
            )
        return output_mapping
    if _is_supported_sequence(value):
        sequence_node = node if isinstance(node, SequenceNode) else None
        items = [
            _raw_python_state(
                item,
                by_alias=by_alias,
                node=(
                    sequence_node.items[index]
                    if sequence_node is not None and index < len(sequence_node.items)
                    else None
                ),
                annotation=(
                    sequence_node.item_annotation
                    if sequence_node is not None
                    else None
                ),
                allow_node_fallback=allow_node_fallback,
            )
            for index, item in enumerate(value)
        ]
        if isinstance(value, tuple):
            return tuple(items)
        if isinstance(value, deque):
            return deque(items)
        if isinstance(value, set):
            return set(items)
        if isinstance(value, frozenset):
            return frozenset(items)
        return items
    return value


def _reject_unrestored_tuple_mapping_keys(
    runtime_value: Any,
    restored_value: Any,
    path: str,
) -> None:
    from pydantic_studio.tree.nodes import _pydantic_json_mapping_key

    if isinstance(runtime_value, Mapping):
        restored_mapping = restored_value if isinstance(restored_value, Mapping) else None
        for key, item in runtime_value.items():
            restored_key = _matching_restored_key(
                restored_mapping,
                key,
                _pydantic_json_mapping_key(key),
                allow_projected=not isinstance(key, tuple),
            )
            if restored_key is _UNRESTORED:
                restored_item = _UNRESTORED
            else:
                assert restored_mapping is not None
                restored_item = restored_mapping[restored_key]
            if isinstance(key, tuple) and (
                restored_item is _UNRESTORED
                or not _values_equal(restored_item, item)
            ):
                _raise_lossy_tuple_key(path, key)
            if restored_item is _UNRESTORED:
                _reject_unrestored_tuple_mapping_keys(
                    item,
                    _UNRESTORED,
                    _mapping_item_path(path, key),
                )
                continue
            _reject_unrestored_tuple_mapping_keys(
                item,
                restored_item,
                _mapping_item_path(path, key),
            )
        return
    if _is_supported_sequence(runtime_value):
        restored_items = list(restored_value) if _is_supported_sequence(restored_value) else []
        for index, runtime_item in enumerate(runtime_value):
            restored_item = (
                restored_items[index]
                if index < len(restored_items)
                else _UNRESTORED
            )
            item_path = f"{path}[{index}]" if path else f"[{index}]"
            _reject_unrestored_tuple_mapping_keys(
                runtime_item,
                restored_item,
                item_path,
            )


def _matching_restored_key(
    restored: Mapping[Any, Any] | None,
    runtime_key: Any,
    projected_key: str,
    *,
    allow_projected: bool,
) -> Any:
    if restored is None:
        return _UNRESTORED
    try:
        if runtime_key in restored:
            return runtime_key
    except TypeError:
        pass
    if allow_projected and projected_key in restored:
        return projected_key
    return _UNRESTORED


def _values_equal(left: Any, right: Any) -> bool:
    try:
        return bool(left == right)
    except Exception:
        return False


def _is_supported_sequence(value: Any) -> bool:
    return isinstance(value, Sequence | deque | set | frozenset) and not isinstance(
        value,
        str | bytes | bytearray,
    )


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
    if _is_supported_sequence(value):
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
