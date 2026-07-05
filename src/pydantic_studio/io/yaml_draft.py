"""save_draft_yaml — partial-tree YAML writer that skips validation."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import TypeAdapter
from pydantic_core import to_jsonable_python

from pydantic_studio.io.yaml import (
    _build_commented_map,
    _output_key_for_field,
    _yaml,
)
from pydantic_studio.tree.nodes import (
    BytesNode,
    GroupNode,
    MappingNode,
    SecretNode,
    SequenceNode,
    UnionNode,
    _field_excluded,
    _field_excluded_for_value,
    _masked_secret_mapping_key,
    _reject_duplicate_pydantic_json_keys,
    _schema_field_has_serializer,
    _schema_has_model_serializer,
)

if TYPE_CHECKING:
    from pydantic_studio.tree.nodes import FormTree


_NO_SCHEMA_SERIALIZER = object()


def save_draft_yaml(tree: FormTree, path: str | Path) -> None:
    """Write the FormTree's current state as YAML, skipping validation.

    Use for mid-edit auto-save / draft recovery. Comments come from
    ``FieldInfo.description`` only.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    schema = tree.schema_class
    if schema is None:
        msg = "tree.schema_class is None"
        raise ValueError(msg)

    data = _draft_output_python(tree)
    yaml = _yaml()

    fd, tmp = tempfile.mkstemp(prefix=".tmp-yaml-draft-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if getattr(tree.root.schema_class, "__pydantic_root_model__", False):
                yaml.dump(data, f)
            else:
                cm = _build_commented_map(data, schema, source=None)
                yaml.dump(cm, f)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _draft_output_python(tree: FormTree) -> Any:
    from pydantic_studio.exceptions import ValidationFailedError

    try:
        return tree.to_output_python(by_alias=True)
    except ValidationFailedError:
        pass

    is_root_model = bool(getattr(tree.root.schema_class, "__pydantic_root_model__", False))
    data = (
        _to_draft_output_value(tree.root, tree.root.to_python())
        if is_root_model
        else _group_to_draft_output_python(tree.root) or {}
    )
    if (
        tree.variant is not None
        and tree.variant.persistence == "inline_discriminator"
        and tree.variant.discriminator
    ):
        if not isinstance(data, Mapping):
            msg = "inline discriminator requires mapping draft output"
            raise ValueError(msg)
        if tree.variant.discriminator in data:
            msg = (
                f"inline discriminator key {tree.variant.discriminator!r} "
                "conflicts with a model output field"
            )
            raise ValueError(msg)
        data = {tree.variant.discriminator: tree.variant.selected_id, **data}
    return data


def _group_to_draft_output_python(group: GroupNode) -> dict[str, Any] | None:
    """Project partial group data to the same output keys as regular YAML saves."""
    if group.omitted and not group.required:
        return None

    if _schema_has_model_serializer(group.schema_class):
        serialized = _schema_model_serialized_draft_value(
            group,
            allow_non_mapping=False,
        )
        if serialized is not _NO_SCHEMA_SERIALIZER:
            return serialized

    out: dict[str, Any] = {}
    for child in group.fields:
        field_info = group.schema_class.model_fields.get(child.name)
        if field_info is not None and _field_excluded(field_info):
            continue
        value = child.to_python()
        if value is None:
            if child.emit_null:
                value = None
            else:
                continue
        if field_info is not None and _field_excluded_for_value(field_info, value):
            continue
        if field_info is None:
            if child.name in out:
                msg = (
                    f"duplicate output key {child.name!r} "
                    "after field alias normalization"
                )
                raise ValueError(msg)
            out[child.name] = _to_draft_output_value(child, value)
            continue
        output_key = _output_key_for_field(child.name, field_info)
        if output_key in out:
            msg = (
                f"duplicate output key {output_key!r} "
                "after field alias normalization"
            )
            raise ValueError(msg)
        out[output_key] = _field_to_draft_output_value(
            group,
            child,
            output_key,
            value,
        )
    if not out and not group.required:
        return None
    return out


def _schema_model_serialized_draft_value(
    group: GroupNode,
    *,
    allow_non_mapping: bool,
) -> Any:
    try:
        instance = _construct_partial_model_instance(group)
        python_dump = instance.model_dump(
            mode="python",
            by_alias=True,
            warnings=False,
            fallback=_json_safe_draft_value,
        )
        json_dump = instance.model_dump(
            mode="json",
            by_alias=True,
            warnings=False,
            fallback=_json_safe_draft_value,
        )
    except Exception:
        return _NO_SCHEMA_SERIALIZER

    _reject_duplicate_pydantic_json_keys(python_dump)
    if not isinstance(json_dump, Mapping):
        if allow_non_mapping:
            return json_dump
        return _NO_SCHEMA_SERIALIZER
    return dict(json_dump)


def _field_to_draft_output_value(
    group: GroupNode,
    child: Any,
    output_key: str,
    value: Any,
) -> Any:
    if _schema_field_has_serializer(group.schema_class, child.name):
        serialized = _schema_field_serialized_draft_value(
            group,
            child.name,
            output_key,
        )
        if serialized is not _NO_SCHEMA_SERIALIZER:
            return serialized
    return _to_draft_output_value(child, value)


def _schema_field_serialized_draft_value(
    group: GroupNode,
    field_name: str,
    output_key: str,
) -> Any:
    try:
        instance = _construct_partial_model_instance(group)
        python_dump = instance.model_dump(
            mode="python",
            by_alias=True,
            include={field_name},
            warnings=False,
            fallback=_json_safe_draft_value,
        )
        json_dump = instance.model_dump(
            mode="json",
            by_alias=True,
            include={field_name},
            warnings=False,
            fallback=_json_safe_draft_value,
        )
    except Exception:
        return _NO_SCHEMA_SERIALIZER

    python_value = _dumped_field_value(python_dump, output_key, field_name)
    if python_value is not _NO_SCHEMA_SERIALIZER:
        _reject_duplicate_pydantic_json_keys(python_value)
    return _dumped_field_value(json_dump, output_key, field_name)


def _schema_root_field_serialized_draft_value(group: GroupNode) -> Any:
    try:
        instance = _construct_partial_model_instance(group)
        python_dump = instance.model_dump(
            mode="python",
            by_alias=True,
            include={"root"},
            warnings=False,
            fallback=_json_safe_draft_value,
        )
        json_dump = instance.model_dump(
            mode="json",
            by_alias=True,
            include={"root"},
            warnings=False,
            fallback=_json_safe_draft_value,
        )
    except Exception:
        return _NO_SCHEMA_SERIALIZER

    _reject_duplicate_pydantic_json_keys(python_dump)
    return json_dump


def _construct_partial_model_instance(group: GroupNode) -> Any:
    if getattr(group.schema_class, "__pydantic_root_model__", False):
        root = group.find("root")
        root_value = None if root is None else _construct_partial_model_value(root)
        return group.schema_class.model_construct(root=root_value)

    data: dict[str, Any] = {}
    for child in group.fields:
        value = child.to_python()
        if value is None:
            if child.emit_null:
                data[child.name] = None
            continue
        data[child.name] = _construct_partial_model_value(child)
    return group.schema_class.model_construct(**data)


def _construct_partial_model_value(node: Any) -> Any:
    value = node.to_python()
    if value is None:
        return None

    if isinstance(node, GroupNode):
        return _construct_partial_model_instance(node)

    if isinstance(node, UnionNode) and node.selected is not None:
        return _construct_partial_model_value(node.selected)

    if isinstance(node, SequenceNode):
        values = [_construct_partial_model_value(item_node) for item_node in node.items]
        if node.origin == "list":
            return values
        if node.origin == "set":
            return set(values)
        if (
            node.origin == "tuple_fixed"
            and not node.value_provided
            and all(item is None for item in values)
        ):
            return None
        return tuple(values)

    if isinstance(node, MappingNode):
        return {
            key_node.to_python(): _construct_partial_model_value(value_node)
            for key_node, value_node in node.entries
        }

    return value


def _dumped_field_value(
    dumped: Any,
    output_key: str,
    field_name: str,
) -> Any:
    if not isinstance(dumped, Mapping):
        return _NO_SCHEMA_SERIALIZER
    if output_key in dumped:
        return dumped[output_key]
    if field_name in dumped:
        return dumped[field_name]
    return _NO_SCHEMA_SERIALIZER


def _to_draft_output_value(node: Any, value: Any) -> Any:
    if value is None:
        return None

    serialized = _schema_serialized_draft_value(node, value)
    if serialized is not _NO_SCHEMA_SERIALIZER:
        return serialized

    if isinstance(node, GroupNode):
        if _schema_has_model_serializer(node.schema_class):
            serialized = _schema_model_serialized_draft_value(
                node,
                allow_non_mapping=True,
            )
            if serialized is not _NO_SCHEMA_SERIALIZER:
                return serialized
        if getattr(node.schema_class, "__pydantic_root_model__", False):
            root = node.find("root")
            if _schema_field_has_serializer(node.schema_class, "root"):
                serialized = _schema_root_field_serialized_draft_value(node)
                if serialized is not _NO_SCHEMA_SERIALIZER:
                    return serialized
            return None if root is None else _to_draft_output_value(root, root.to_python())
        return _group_to_draft_output_python(node)

    if isinstance(node, UnionNode) and node.selected is not None:
        return _to_draft_output_value(node.selected, value)

    if isinstance(node, SequenceNode):
        values = [
            _to_draft_output_value(item_node, item_node.to_python())
            for item_node in node.items
        ]
        if node.origin in {"tuple", "tuple_fixed"}:
            return list(values)
        return values

    if isinstance(node, MappingNode):
        out: dict[Any, Any] = {}
        for key_node, value_node in node.entries:
            key = _to_draft_mapping_key(key_node)
            if key in out:
                msg = f"duplicate JSON key {key!r} after mapping key normalization"
                raise ValueError(msg)
            out[key] = _to_draft_output_value(
                value_node,
                value_node.to_python(),
            )
        return out

    if isinstance(node, BytesNode):
        return bytes(value).hex()

    if isinstance(node, SecretNode) and node.validation_field_info is None:
        secret_value = node.value
        if secret_value is None:
            return None
        if node.secret_kind == "str":
            assert isinstance(secret_value, str), (
                "SecretNode(secret_kind='str').value must be str"
            )
            return secret_value
        assert isinstance(secret_value, (bytes, bytearray)), (
            "SecretNode(secret_kind='bytes').value must be bytes"
        )
        return bytes(secret_value).hex()

    return _json_safe_draft_value(value)


def _schema_serialized_draft_value(node: Any, value: Any) -> Any:
    field_info = getattr(node, "serializer_field_info", None)
    if field_info is None:
        return _NO_SCHEMA_SERIALIZER
    try:
        adapter = TypeAdapter(_annotation_with_metadata(field_info))
        return adapter.dump_python(
            adapter.validate_python(value),
            mode="json",
            fallback=_json_safe_draft_value,
        )
    except Exception:
        return _NO_SCHEMA_SERIALIZER


def _annotation_with_metadata(field_info: Any) -> Any:
    annotation: Any = field_info.annotation
    if field_info.metadata:
        annotation = Annotated[tuple([annotation, *field_info.metadata])]
    return annotation


def _to_draft_mapping_key(node: Any) -> Any:
    value = node.to_python()
    serialized = _schema_serialized_draft_value(node, value)
    if serialized is not _NO_SCHEMA_SERIALIZER:
        return _json_safe_draft_mapping_key(serialized)
    if isinstance(node, BytesNode):
        if value is None:
            return None
        return bytes(value).hex()
    if isinstance(node, SecretNode) and node.validation_field_info is None:
        if node.secret_kind == "str":
            return node.value
        if node.value is None:
            return None
        assert isinstance(node.value, (bytes, bytearray)), (
            "SecretNode(secret_kind='bytes').value must be bytes"
        )
        return bytes(node.value).hex()
    return _json_safe_draft_mapping_key(node.to_python())


def _json_safe_draft_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _json_safe_draft_mapping(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_json_safe_draft_value(item) for item in value]
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return to_jsonable_python(value, fallback=str)


def _json_safe_draft_mapping(value: Mapping[Any, Any]) -> dict[Any, Any]:
    reserved_non_secret_keys: set[Any] = set()
    for raw_key in value:
        if hasattr(raw_key, "get_secret_value"):
            continue
        key = _json_safe_draft_mapping_key(raw_key)
        if key in reserved_non_secret_keys:
            msg = f"duplicate JSON key {key!r} after mapping key normalization"
            raise ValueError(msg)
        reserved_non_secret_keys.add(key)

    out: dict[Any, Any] = {}
    masked_secret_index = 0
    for raw_key, raw_value in value.items():
        if hasattr(raw_key, "get_secret_value"):
            while True:
                key = _masked_secret_mapping_key(masked_secret_index)
                masked_secret_index += 1
                if key not in reserved_non_secret_keys and key not in out:
                    break
        else:
            key = _json_safe_draft_mapping_key(raw_key)
        if key in out:
            msg = f"duplicate JSON key {key!r} after mapping key normalization"
            raise ValueError(msg)
        out[key] = _json_safe_draft_value(raw_value)
    return out


def _json_safe_draft_mapping_key(value: Any) -> Any:
    converted = to_jsonable_python({value: None}, fallback=str)
    return next(iter(converted))
