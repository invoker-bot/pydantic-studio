"""save_draft_yaml — partial-tree YAML writer that skips validation."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_studio.io.yaml import (
    _build_commented_map,
    _is_sequence_value,
    _mapping_value_schema_class,
    _nested_schema_class,
    _output_key_for_field,
    _sequence_item_schema_class,
    _yaml,
)

if TYPE_CHECKING:
    from pydantic import BaseModel

    from pydantic_studio.tree.nodes import FormTree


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

    data = _to_draft_output_python(tree.to_python(), schema)
    if (
        tree.variant is not None
        and tree.variant.persistence == "inline_discriminator"
        and tree.variant.discriminator
    ):
        if tree.variant.discriminator in data:
            msg = (
                f"inline discriminator key {tree.variant.discriminator!r} "
                "conflicts with a model output field"
            )
            raise ValueError(msg)
        data = {tree.variant.discriminator: tree.variant.selected_id, **data}
    cm = _build_commented_map(data, schema, source=None)
    yaml = _yaml()

    fd, tmp = tempfile.mkstemp(prefix=".tmp-yaml-draft-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.dump(cm, f)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _to_draft_output_python(data: dict[str, Any], schema: type[BaseModel]) -> dict[str, Any]:
    """Project partial tree data to the same output keys as regular YAML saves."""
    out: dict[str, Any] = {}
    for field_name, value in data.items():
        field_info = schema.model_fields.get(field_name)
        if field_info is None:
            out[field_name] = value
            continue
        output_key = _output_key_for_field(field_name, field_info)
        out[output_key] = _to_draft_output_value(value, field_info)
    return out


def _to_draft_output_value(value: Any, field_info: Any) -> Any:
    nested_schema = _nested_schema_class(field_info)
    if nested_schema is not None and isinstance(value, Mapping):
        return _to_draft_output_python(dict(value), nested_schema)

    sequence_item_schema = _sequence_item_schema_class(field_info)
    if sequence_item_schema is not None and _is_sequence_value(value):
        return [
            _to_draft_output_python(dict(item), sequence_item_schema)
            if isinstance(item, Mapping)
            else item
            for item in value
        ]

    mapping_value_schema = _mapping_value_schema_class(field_info)
    if mapping_value_schema is not None and isinstance(value, Mapping):
        return {
            key: (
                _to_draft_output_python(dict(item), mapping_value_schema)
                if isinstance(item, Mapping)
                else item
            )
            for key, item in value.items()
        }

    return value
