"""TOML I/O via tomllib (read) + tomlkit (write).

``load_toml`` uses stdlib ``tomllib`` for parsing. ``save_toml`` uses
tomlkit to emit a Document with description comments derived from each
field's ``FieldInfo.description``.
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, get_args, get_origin

import tomlkit
from tomlkit import comment, document

from pydantic_studio.io._shape import require_mapping_output
from pydantic_studio.tree.builder import build_form_tree
from pydantic_studio.types.annotated import (
    get_union_args,
    is_optional_type,
    is_union_type,
    strip_annotated,
)
from pydantic_studio.types.transforms import field_info_from_annotation, validate_existing

if TYPE_CHECKING:
    from pydantic import BaseModel
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import AnyNode, FormTree
    from pydantic_studio.types.registry import Registry


def load_toml(
    path: str | Path,
    schema: type[BaseModel],
    *,
    registry: Registry | None = None,
) -> FormTree:
    """Load a TOML file into a FormTree bound to ``schema``.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        tomllib.TOMLDecodeError: If the file is not valid TOML.
    """
    path = Path(path)
    with path.open("rb") as f:
        data = tomllib.load(f)
    return build_form_tree(schema, existing=data, registry=registry)


def save_toml(tree: FormTree, path: str | Path) -> None:
    """Write a FormTree to a TOML file with description comments.

    Tree is materialized via ``to_output_python(by_alias=True)`` so saved keys
    match the schema's external field names.

    Raises:
        ValidationFailedError: If the tree fails validation.
        ValueError: If schema_class is None.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    schema = tree.schema_class
    if schema is None:
        msg = "tree.schema_class is None; cannot derive description comments"
        raise ValueError(msg)

    _reject_explicit_toml_null_nodes(tree.root)
    data = require_mapping_output(
        tree.to_output_python(by_alias=True),
        kind="TOML table",
    )
    _reject_unroundtrippable_toml_nulls(data, schema)
    doc = _build_document(data, schema)

    fd, tmp = tempfile.mkstemp(prefix=".tmp-toml-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(tomlkit.dumps(doc))
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _build_document(data: dict[str, Any], schema: type[BaseModel]) -> Any:
    """Construct a tomlkit Document with description comments per key."""
    doc = document()
    field_output_keys = {
        _output_key_for_field(field_name, field_info)
        for field_name, field_info in schema.model_fields.items()
    }
    for output_key, value in data.items():
        if value is None:
            continue
        if output_key in field_output_keys:
            continue
        doc.add(output_key, _omit_toml_none_mapping_values(value))
    for field_name, field_info in schema.model_fields.items():
        output_key = _output_key_for_field(field_name, field_info)
        if output_key not in data:
            continue
        value = data[output_key]
        if value is None:
            continue
        nested_schema = _nested_schema_class(field_info)
        if isinstance(value, dict) and nested_schema is not None:
            doc.add(output_key, _build_document(value, nested_schema))
        else:
            if field_info.description:
                doc.add(comment(field_info.description))
            doc.add(output_key, _omit_toml_none_mapping_values(value))
    return doc


def _reject_explicit_toml_null_nodes(node: AnyNode, path: str = "") -> None:
    from pydantic_studio.tree.nodes import (
        AnyValueNode,
        GroupNode,
        MappingNode,
        SequenceNode,
        UnionNode,
    )

    if node.emit_null:
        _raise_unrepresentable_toml_null(path or "<root>")

    if isinstance(node, GroupNode):
        is_root_model = bool(getattr(node.schema_class, "__pydantic_root_model__", False))
        for child in node.fields:
            if is_root_model and child.name == "root":
                child_path = path
            else:
                field_info = node.schema_class.model_fields[child.name]
                output_key = _output_key_for_field(child.name, field_info)
                child_path = _toml_child_path(path, output_key)
            _reject_explicit_toml_null_nodes(child, child_path)
        for key, value in node.extra_values.items():
            extra_path = _toml_child_path(path, key)
            if key is None:
                _raise_unrepresentable_toml_null(extra_path)
            _reject_unroundtrippable_toml_nulls_for_unknown_value(value, extra_path)
        return
    if isinstance(node, SequenceNode):
        for index, item in enumerate(node.items):
            _reject_explicit_toml_null_nodes(item, _toml_child_path(path, index))
        return
    if isinstance(node, MappingNode):
        for key_node, value_node in node.entries:
            key = key_node.to_python()
            child_path = _toml_child_path(path, key)
            if key is None:
                _raise_unrepresentable_toml_null(child_path)
            _reject_explicit_toml_null_nodes(value_node, child_path)
        return
    if isinstance(node, UnionNode) and node.selected is not None:
        _reject_explicit_toml_null_nodes(node.selected, path)
        return
    if isinstance(node, AnyValueNode) and isinstance(node.value, (dict, list, tuple)):
        _reject_unroundtrippable_toml_nulls_for_unknown_value(node.value, path)


def _reject_unroundtrippable_toml_nulls(
    data: dict[str, Any],
    schema: type[BaseModel],
    prefix: str = "",
) -> None:
    root_field_info = _root_model_field_info(schema)
    if root_field_info is not None:
        _reject_unroundtrippable_toml_nulls_for_field_value(
            data,
            root_field_info,
            prefix.rstrip("."),
        )
        return

    field_by_output_key = {
        _output_key_for_field(field_name, field_info): (field_name, field_info)
        for field_name, field_info in schema.model_fields.items()
    }
    for output_key, value in data.items():
        field = field_by_output_key.get(output_key)
        path = f"{prefix}{output_key}"
        if field is None:
            _reject_unroundtrippable_toml_nulls_for_unknown_value(value, path)
            continue
        field_name, field_info = field
        if value is None:
            if not _model_field_omission_reloads_as_none(
                data,
                schema,
                field_name,
                output_key,
            ):
                _raise_unrepresentable_toml_null(path)
            continue
        _reject_unroundtrippable_toml_nulls_for_field_value(value, field_info, path)


def _reject_unroundtrippable_toml_nulls_for_field_value(
    value: Any,
    field_info: FieldInfo,
    path: str,
) -> None:
    if value is None:
        _raise_unrepresentable_toml_null(path)

    nested_schema = _nested_schema_class(field_info)
    if isinstance(value, dict) and nested_schema is not None:
        _reject_unroundtrippable_toml_nulls(value, nested_schema, _toml_child_prefix(path))
        return
    union_schema = _union_model_schema_class_for_value(value, field_info)
    if isinstance(value, dict) and union_schema is not None:
        _reject_unroundtrippable_toml_nulls(value, union_schema, _toml_child_prefix(path))
        return
    union_variant_field_info = _union_variant_field_info_for_value(value, field_info)
    if union_variant_field_info is not None:
        _reject_unroundtrippable_toml_nulls_for_field_value(
            value,
            union_variant_field_info,
            path,
        )
        return

    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            if item is None:
                _raise_unrepresentable_toml_null(_toml_child_path(path, index))
            item_path = _toml_child_path(path, index)
            item_field_info = _sequence_item_field_info(field_info, index)
            if item_field_info is not None:
                _reject_unroundtrippable_toml_nulls_for_field_value(
                    item,
                    item_field_info,
                    item_path,
                )
            elif isinstance(item, dict):
                _reject_unroundtrippable_toml_nulls_for_unknown_value(item, item_path)
            elif isinstance(item, (list, tuple)):
                _reject_unroundtrippable_toml_mapping_nulls_in_sequence(
                    item,
                    item_path,
                )

    mapping_value_field_info = _mapping_value_field_info(field_info)
    if isinstance(value, dict):
        for key, item in value.items():
            item_path = _toml_child_path(path, key)
            if key is None or item is None:
                _raise_unrepresentable_toml_null(item_path)
            elif mapping_value_field_info is not None:
                _reject_unroundtrippable_toml_nulls_for_field_value(
                    item,
                    mapping_value_field_info,
                    item_path,
                )
            else:
                _reject_unroundtrippable_toml_nulls_for_unknown_value(item, item_path)


def _reject_unroundtrippable_toml_nulls_for_unknown_value(
    value: Any,
    path: str,
) -> None:
    if value is None:
        _raise_unrepresentable_toml_null(path)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            item_path = _toml_child_path(path, key)
            if key is None:
                _raise_unrepresentable_toml_null(item_path)
            _reject_unroundtrippable_toml_nulls_for_unknown_value(
                item,
                item_path,
            )
        return
    if isinstance(value, (list, tuple)):
        _reject_unroundtrippable_toml_mapping_nulls_in_sequence(value, path)


def _reject_unroundtrippable_toml_mapping_nulls_in_sequence(
    value: list[Any] | tuple[Any, ...],
    path: str,
) -> None:
    for index, item in enumerate(value):
        item_path = _toml_child_path(path, index)
        if item is None:
            _raise_unrepresentable_toml_null(item_path)
        if isinstance(item, dict):
            _reject_unroundtrippable_toml_nulls_for_unknown_value(item, item_path)
        elif isinstance(item, (list, tuple)):
            _reject_unroundtrippable_toml_mapping_nulls_in_sequence(item, item_path)


def _toml_child_path(parent: str, child: Any) -> str:
    return f"{parent}.{child}" if parent else str(child)


def _toml_child_prefix(path: str) -> str:
    return f"{path}." if path else ""


def _model_field_omission_reloads_as_none(
    data: dict[str, Any],
    schema: type[BaseModel],
    field_name: str,
    output_key: str,
) -> bool:
    candidate = dict(data)
    candidate.pop(output_key, None)
    try:
        restored = build_form_tree(schema, existing=candidate).to_instance()
    except Exception:
        return False
    return getattr(restored, field_name) is None


def _raise_unrepresentable_toml_null(path: str) -> None:
    msg = (
        f"TOML cannot represent explicit null at {path}; "
        "saving would reload the field as its default"
    )
    raise ValueError(msg)


def _omit_toml_none_mapping_values(value: Any) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if item is None:
                continue
            toml_key = _toml_mapping_key(key)
            if toml_key in out:
                msg = f"duplicate TOML key {toml_key!r} after mapping key normalization"
                raise ValueError(msg)
            out[toml_key] = _omit_toml_none_mapping_values(item)
        return out
    if isinstance(value, (list, tuple)):
        return [
            _omit_toml_none_mapping_values(item)
            for item in value
        ]
    return value


def _toml_mapping_key(key: Any) -> str:
    if isinstance(key, str):
        return key
    return str(key)


def _output_key_for_field(field_name: str, field_info: FieldInfo) -> str:
    serialization_alias = getattr(field_info, "serialization_alias", None)
    if isinstance(serialization_alias, str) and serialization_alias:
        return serialization_alias
    if isinstance(field_info.alias, str) and field_info.alias:
        return field_info.alias
    return field_name


def _nested_schema_class(field_info: FieldInfo) -> type[BaseModel] | None:
    return _schema_class_from_annotation(field_info.annotation)


def _root_model_field_info(schema: type[BaseModel]) -> FieldInfo | None:
    if not getattr(schema, "__pydantic_root_model__", False):
        return None
    return schema.model_fields.get("root")


def _sequence_item_field_info(field_info: FieldInfo, index: int) -> FieldInfo | None:
    annotation = _unwrap_schema_annotation(field_info.annotation)
    origin = get_origin(annotation)
    if origin not in {list, tuple, set, frozenset}:
        return None

    args = get_args(annotation)
    item_annotations = [arg for arg in args if arg is not Ellipsis]
    if not item_annotations:
        return None

    if origin is tuple and Ellipsis not in args and index < len(item_annotations):
        return field_info_from_annotation(item_annotations[index])
    return field_info_from_annotation(item_annotations[0])


def _mapping_value_field_info(field_info: FieldInfo) -> FieldInfo | None:
    annotation = _unwrap_schema_annotation(field_info.annotation)
    if get_origin(annotation) not in {dict, Mapping}:
        return None

    args = get_args(annotation)
    if len(args) < 2:
        return None
    return field_info_from_annotation(args[1])


def _union_variant_field_info_for_value(
    value: Any,
    field_info: FieldInfo,
) -> FieldInfo | None:
    annotation = _unwrap_schema_annotation(field_info.annotation)
    variants = _true_union_variants(annotation)
    if not variants:
        return None

    try:
        selected_value = validate_existing(field_info, value)
    except Exception:
        return None

    first_valid_variant: FieldInfo | None = None
    for variant in variants:
        variant_field_info = field_info_from_annotation(variant)
        try:
            variant_value = validate_existing(variant_field_info, value)
        except Exception:
            continue
        if first_valid_variant is None:
            first_valid_variant = variant_field_info
        if _same_validated_union_value(variant_value, selected_value):
            return variant_field_info
    return first_valid_variant


def _same_validated_union_value(left: Any, right: Any) -> bool:
    from pydantic import BaseModel

    if type(left) is not type(right):
        return False
    if isinstance(left, BaseModel):
        return left == right
    if isinstance(left, (list, tuple)):
        return len(left) == len(right) and all(
            _same_validated_union_value(left_item, right_item)
            for left_item, right_item in zip(left, right, strict=True)
        )
    if isinstance(left, dict):
        if len(left) != len(right):
            return False
        for key, item in left.items():
            if key not in right:
                return False
            if not _same_validated_union_value(item, right[key]):
                return False
        return True
    return left == right


def _union_model_schema_class_for_value(
    value: Any,
    field_info: FieldInfo,
) -> type[BaseModel] | None:
    annotation = _unwrap_schema_annotation(field_info.annotation)
    if not _is_true_union(annotation):
        return None

    from pydantic import BaseModel

    try:
        parsed = validate_existing(field_info, value)
    except Exception:
        return None
    if isinstance(parsed, BaseModel):
        return type(parsed)
    return None


def _is_true_union(annotation: Any) -> bool:
    return bool(_true_union_variants(annotation))


def _true_union_variants(annotation: Any) -> tuple[Any, ...]:
    annotation = strip_annotated(annotation)
    if not is_union_type(annotation):
        return ()
    variants = tuple(arg for arg in get_union_args(annotation) if arg is not type(None))
    return variants if len(variants) > 1 else ()


def _schema_class_from_annotation(annotation: Any) -> type[BaseModel] | None:
    from pydantic import BaseModel

    annotation = _unwrap_schema_annotation(annotation)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _unwrap_schema_annotation(annotation: Any) -> Any:
    annotation = strip_annotated(annotation)
    if annotation is None:
        return None
    if is_optional_type(annotation):
        nested_args = [
            strip_annotated(arg)
            for arg in get_union_args(annotation)
            if arg is not type(None)
        ]
        if len(nested_args) == 1:
            annotation = nested_args[0]
    return annotation
