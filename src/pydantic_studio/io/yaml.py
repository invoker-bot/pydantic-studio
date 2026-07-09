"""YAML round-trip I/O via ``ruamel.yaml``.

``load_yaml`` reads a file into a ``CommentedMap`` (preserves comments
and key order), builds a ``FormTree`` from the values, and stashes the
CommentedMap on the tree for ``save_yaml`` to use as a comment source.

``save_yaml`` writes a schema-ordered CommentedMap whose values come
from ``tree.to_output_python(by_alias=True)`` and whose comments come
from the stashed source (preserving user comments) or from
``FieldInfo.description`` (auto-generated for new keys).
"""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeGuard, get_args, get_origin

from pydantic import BaseModel, ValidationError
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap

from pydantic_studio.io._shape import is_root_model_schema, require_mapping_output
from pydantic_studio.tree.builder import build_form_tree
from pydantic_studio.types.aliases import (
    InputPath,
    field_input_paths,
    input_value_or_missing_for_field,
    is_missing_input_value,
    top_level_input_keys,
)
from pydantic_studio.types.annotated import (
    get_union_args,
    is_optional_type,
    is_union_type,
    strip_annotated,
)
from pydantic_studio.types.transforms import (
    field_info_from_annotation,
    missing_only_validation_input,
    validate_existing,
)

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import FormTree
    from pydantic_studio.types.registry import Registry


_VALIDATION_FAILED = object()


def _yaml() -> YAML:
    """Build a ruamel YAML instance configured for round-trip I/O."""
    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def load_yaml(
    path: str | Path,
    schema: type[BaseModel],
    *,
    registry: Registry | None = None,
) -> FormTree:
    """Load a YAML file into a FormTree bound to ``schema``.

    Args:
        path: Path to a YAML file. Accepts either a string or a Path.
        schema: A Pydantic BaseModel subclass — drives field-level
            type construction.

    Returns:
        FormTree with values populated from the file. Fields absent from
        the file get their schema defaults. Fields in the file but not in
        the schema are dropped with a stderr warning.
        ``tree.yaml_source`` carries the parsed CommentedMap for save_yaml's
        comment-preservation pass.

    Raises:
        FileNotFoundError: If ``path`` does not exist.
        ruamel.yaml.YAMLError: If the file is not valid YAML.
    """
    path = Path(path)
    yaml = _yaml()
    if is_root_model_schema(schema):
        text = path.read_text(encoding="utf-8")
        cm: Any = yaml.load(text)
        if cm is None and not text.strip():
            tree = build_form_tree(schema, registry=registry)
            tree.yaml_source = cm
            return tree
        root_field_info = _root_model_field_info(schema)
        if root_field_info is not None:
            _warn_unknown_yaml_fields(
                [
                    _normalize_root_unknown_path(path)
                    for path in _unknown_key_paths_for_field_value(
                        cm,
                        root_field_info,
                        "",
                    )
                ]
            )
        tree = build_form_tree(
            schema,
            existing=dict(cm) if isinstance(cm, Mapping) else cm,
            registry=registry,
        )
        tree.yaml_source = cm
        return tree
    with path.open("r", encoding="utf-8") as f:
        cm = yaml.load(f)
    if cm is None:  # empty file
        cm = {}
    if not isinstance(cm, Mapping):
        msg = f"expected YAML mapping at top level, got {type(cm).__name__}"
        raise ValueError(msg)
    _warn_unknown_yaml_fields(_unknown_key_paths(cm, schema))
    # CommentedMap is a dict subclass — pass directly to build_form_tree.
    # Unknown keys are filtered automatically because GroupBuilder iterates
    # only over schema fields.
    tree = build_form_tree(schema, existing=dict(cm), registry=registry)
    tree.yaml_source = cm
    return tree


def save_yaml(tree: FormTree, path: str | Path) -> None:
    """Write a FormTree to a YAML file with smart-comment generation.

    Resolves the source CommentedMap in this priority order:

    1. ``tree.yaml_source`` (set by ``load_yaml``)
    2. The current contents of ``path`` (if it exists)
    3. None (write a fresh map with description comments)

    User comments from the source are preserved verbatim on fields that
    still exist in the schema (per spec §10.1 rule #3). New fields get
    description comments from ``FieldInfo.description``. Fields removed
    from the schema are dropped with a stderr warning.

    The tree is first materialized via ``tree.to_instance()`` so that
    schema defaults are resolved into the output (a fresh tree with all
    defaults still produces a populated YAML rather than ``{}``).

    The write is atomic: writes to a temp file in the same directory,
    then ``os.replace``s into place. Parent directories are created as
    needed (mirroring ``draft_save``).

    Raises:
        pydantic_studio.ValidationFailedError: If ``tree`` does not yet
            represent a valid instance of its schema (e.g. required
            fields are unset). Propagated from ``tree.to_instance()``.
            The temp file is cleaned up.
        ValueError: If ``tree.schema_class`` is None.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    schema = tree.schema_class
    if schema is None:
        msg = "tree.schema_class is None; cannot derive description comments"
        raise ValueError(msg)

    # Resolve the source data (priority: tree.yaml_source > on-disk). Regular
    # models only preserve comments from mappings; RootModel can still inspect
    # list/scalar sources for dropped nested model fields before overwriting.
    root_source: Any | None = None
    source: CommentedMap | None = None
    if tree.yaml_source is not None:
        root_source = tree.yaml_source
        source = (
            tree.yaml_source
            if isinstance(tree.yaml_source, CommentedMap)
            else None
        )
    elif path.exists():
        yaml_loader = _yaml()
        with path.open("r", encoding="utf-8") as f:
            loaded = yaml_loader.load(f)
        root_source = loaded
        if isinstance(loaded, CommentedMap):
            source = loaded

    # Run through validation so schema defaults are resolved into concrete
    # values, with root-variant output metadata injected when configured.
    data = tree.to_output_python(by_alias=True)
    yaml = _yaml()

    if is_root_model_schema(schema):
        root_field_info = _root_model_field_info(schema)
        if root_field_info is not None:
            _warn_unknown_yaml_fields(
                [
                    _normalize_root_unknown_path(path)
                    for path in _dropped_source_key_paths_for_field_value(
                        root_source,
                        data,
                        root_field_info,
                        "",
                    )
                ]
            )

    if is_root_model_schema(schema) and not isinstance(data, Mapping):
        fd, tmp = tempfile.mkstemp(prefix=".tmp-yaml-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                yaml.dump(data, f)
            os.replace(tmp, path)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise
        return

    data = require_mapping_output(data, kind="YAML mapping")
    if not is_root_model_schema(schema):
        _warn_unknown_yaml_fields(_dropped_source_key_paths(source, data, schema))
    cm = _build_commented_map(data, schema, source)

    fd, tmp = tempfile.mkstemp(prefix=".tmp-yaml-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            yaml.dump(cm, f)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


def _build_commented_map(
    data: dict[str, Any],
    schema: type[BaseModel],
    source: CommentedMap | None = None,
) -> CommentedMap:
    """Construct a CommentedMap with keys in schema definition order.

    Comment selection per key:

    1. If ``source`` has a user comment on this key, copy it forward.
    2. Otherwise, fall back to ``FieldInfo.description``.
    3. If neither, the key gets no comment.

    Document-level (top-of-file) comments on ``source`` are also copied
    onto the returned map — ruamel stores those on ``ca.comment`` rather
    than per-key, so the per-key copy alone would lose them.

    Nested BaseModel fields recurse — the nested source (if any) is
    threaded through.
    """
    cm = CommentedMap()
    # Document-level comment (top-of-file) lives on ca.comment, not in
    # ca.items[key]. Copy it once before per-key processing.
    if source is not None:
        src_ca = getattr(source, "ca", None)
        if src_ca is not None and src_ca.comment is not None:
            cm.ca.comment = src_ca.comment

    field_output_keys = {
        _output_key_for_field(field_name, field_info)
        for field_name, field_info in schema.model_fields.items()
    }

    for key, value in data.items():
        if key in field_output_keys:
            continue
        cm[key] = value
        _copy_comment_if_present(source, cm, key)

    for field_name, field_info in schema.model_fields.items():
        output_key = _output_key_for_field(field_name, field_info)
        if output_key not in data:
            continue
        value = data[output_key]
        nested_schema = _nested_schema_class(field_info)
        nested_source: CommentedMap | None = None
        if source is not None:
            for source_key in _source_keys_for_field(field_name, field_info, output_key):
                if source_key in source and isinstance(source[source_key], CommentedMap):
                    nested_source = source[source_key]
                    break

        if isinstance(value, dict) and nested_schema is not None:
            cm[output_key] = _build_commented_map(
                value, nested_schema, nested_source
            )
        else:
            cm[output_key] = value

        # Copy the source comment if present, else use the description.
        copied = _copy_field_comment_if_present(source, cm, output_key, field_name, field_info)
        if not copied and field_info.description:
            cm.yaml_set_comment_before_after_key(
                output_key,
                before=field_info.description,
            )
    return cm


def _output_key_for_field(field_name: str, field_info: FieldInfo) -> str:
    serialization_alias = getattr(field_info, "serialization_alias", None)
    if isinstance(serialization_alias, str) and serialization_alias:
        return serialization_alias
    if field_info.alias:
        return field_info.alias
    return field_name


def _source_keys_for_field(
    field_name: str,
    field_info: FieldInfo,
    output_key: str,
) -> tuple[str, ...]:
    keys = [output_key, field_name, *top_level_input_keys(field_name, field_info)]
    return tuple(dict.fromkeys(keys))


def _copy_field_comment_if_present(
    source: CommentedMap | None,
    target: CommentedMap,
    target_key: str,
    field_name: str,
    field_info: FieldInfo,
) -> bool:
    for source_key in _source_keys_for_field(field_name, field_info, target_key):
        if _copy_comment_if_present(source, target, target_key, source_key=source_key):
            return True
    return False


def _copy_comment_if_present(
    source: CommentedMap | None,
    target: CommentedMap,
    key: str,
    *,
    source_key: str | None = None,
) -> bool:
    """If ``source`` has any comments associated with ``key``, copy them
    onto ``target``. Returns True if a comment was copied.

    ruamel.yaml stores per-key comments on the parent CommentedMap in
    ``ca.items`` (a dict keyed by child name → list of CommentToken).
    Copying the entry verbatim preserves every kind of per-key comment
    (before, inline, after) without parsing the structure.
    """
    source_key = key if source_key is None else source_key
    if source is None or source_key not in source:
        return False
    src_ca = getattr(source, "ca", None)
    if src_ca is None:
        return False
    src_items = src_ca.items.get(source_key)
    if not src_items:
        return False
    # Detach the list so subsequent mutations on either side don't alias.
    target.ca.items[key] = list(src_items)
    return True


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


def _schema_class_from_annotation(annotation: Any) -> type[BaseModel] | None:
    annotation = _unwrap_schema_annotation(annotation)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _nested_schema_class(field_info: FieldInfo) -> type[BaseModel] | None:
    """If ``field_info`` is a BaseModel field, return the model class.
    Otherwise return None.

    Used by ``_build_commented_map`` to recurse into nested groups for
    description-comment generation.
    """
    return _schema_class_from_annotation(field_info.annotation)


def _root_model_field_info(schema: type[BaseModel]) -> FieldInfo | None:
    if not getattr(schema, "__pydantic_root_model__", False):
        return None
    return schema.model_fields.get("root")


def _sequence_item_schema_class(field_info: FieldInfo) -> type[BaseModel] | None:
    annotation = _unwrap_schema_annotation(field_info.annotation)
    if get_origin(annotation) not in {list, tuple, set, frozenset}:
        return None

    item_annotations = [arg for arg in get_args(annotation) if arg is not Ellipsis]
    if not item_annotations:
        return None

    item_schemas = [_schema_class_from_annotation(arg) for arg in item_annotations]
    first = item_schemas[0]
    if first is None or any(schema is not first for schema in item_schemas):
        return None
    return first


def _mapping_value_schema_class(field_info: FieldInfo) -> type[BaseModel] | None:
    annotation = _unwrap_schema_annotation(field_info.annotation)
    if get_origin(annotation) not in {dict, Mapping}:
        return None

    args = get_args(annotation)
    if len(args) < 2:
        return None
    return _schema_class_from_annotation(args[1])


def _is_sequence_value(value: Any) -> TypeGuard[Sequence[Any]]:
    return isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray)


def _field_entries_for_key(
    schema: type[BaseModel],
    key: str,
) -> tuple[tuple[str, FieldInfo], ...]:
    """Return model fields addressed by a model field name or alias."""
    return tuple(
        (field_name, field_info)
        for field_name, field_info in schema.model_fields.items()
        if key in top_level_input_keys(field_name, field_info)
    )


def _unknown_key_paths(
    data: Mapping[Any, Any],
    schema: type[BaseModel],
    prefix: str = "",
) -> list[str]:
    """Return YAML keys that would be ignored by ``build_form_tree``."""
    paths: list[str] = []
    for key, value in data.items():
        key_str = str(key)
        path = f"{prefix}{key_str}"
        candidate_path_sets = _unknown_key_path_sets_for_key(
            schema,
            key_str,
            value,
            path,
        )
        if candidate_path_sets is None:
            if not _schema_allows_extra(schema):
                paths.append(path)
            continue
        paths.extend(_paths_unknown_to_every_candidate(candidate_path_sets))
    return _filter_model_validator_consumed_unknown_paths(data, schema, paths, prefix)


def _schema_allows_extra(schema: type[BaseModel]) -> bool:
    return schema.model_config.get("extra") == "allow"


def _filter_model_validator_consumed_unknown_paths(
    data: Mapping[Any, Any],
    schema: type[BaseModel],
    paths: list[str],
    prefix: str,
) -> list[str]:
    if not paths or not _schema_has_pre_input_model_validator(schema):
        return paths

    original = _declared_field_validation_fingerprint(schema, data)
    if original is _VALIDATION_FAILED:
        return paths

    filtered: list[str] = []
    for path in paths:
        relative = path[len(prefix) :] if prefix and path.startswith(prefix) else path
        if not relative:
            filtered.append(path)
            continue
        consumed = False
        for candidate in _without_display_path_candidates(data, relative):
            without_path = _declared_field_validation_fingerprint(schema, candidate)
            if not _validation_fingerprints_equal(original, without_path):
                consumed = True
                break
        if not consumed:
            filtered.append(path)
    return filtered


def _schema_has_pre_input_model_validator(schema: type[BaseModel]) -> bool:
    decorators = getattr(schema, "__pydantic_decorators__", None)
    validators = getattr(decorators, "model_validators", None)
    if not validators:
        return False
    return any(
        getattr(getattr(decorator, "info", None), "mode", None) in {"before", "wrap"}
        for decorator in validators.values()
    )


def _declared_field_validation_fingerprint(
    schema: type[BaseModel],
    data: object,
) -> object:
    try:
        instance = schema.model_validate(data, by_name=True)
    except ValidationError as exc:
        available, transformed = missing_only_validation_input(exc)
        if not available or not isinstance(transformed, Mapping):
            return _VALIDATION_FAILED
        return _partial_declared_field_validation_fingerprint(schema, transformed)
    except Exception:
        return _VALIDATION_FAILED
    return {
        field_name: (getattr(instance, field_name), field_name in instance.model_fields_set)
        for field_name in schema.model_fields
        if hasattr(instance, field_name)
    }


def _partial_declared_field_validation_fingerprint(
    schema: type[BaseModel],
    data: Mapping[Any, Any],
) -> object:
    fingerprint: dict[str, tuple[Any, bool]] = {}
    for field_name, field_info in schema.model_fields.items():
        value = input_value_or_missing_for_field(data, field_name, field_info)
        if not is_missing_input_value(value):
            fingerprint[field_name] = (value, True)
    return fingerprint


def _validation_fingerprints_equal(left: object, right: object) -> bool:
    if left is _VALIDATION_FAILED or right is _VALIDATION_FAILED:
        return left is right
    try:
        result = left == right
    except Exception:
        return False
    return bool(result) if isinstance(result, bool) else False


def _without_display_path_candidates(value: object, display_path: str) -> list[object]:
    candidates: list[object] = []
    if isinstance(value, Mapping):
        for key, child in value.items():
            key_path = str(key)
            if display_path == key_path:
                updated = dict(value)
                del updated[key]
                candidates.append(updated)
            child_prefix = f"{key_path}."
            if display_path.startswith(child_prefix):
                child_path = display_path[len(child_prefix) :]
                for child_candidate in _without_display_path_candidates(child, child_path):
                    updated = dict(value)
                    updated[key] = child_candidate
                    candidates.append(updated)
        return candidates
    if _is_sequence_value(value):
        for index, child in enumerate(value):
            index_path = str(index)
            if display_path == index_path:
                updated = list(value)
                del updated[index]
                candidates.append(updated)
            child_prefix = f"{index_path}."
            if display_path.startswith(child_prefix):
                child_path = display_path[len(child_prefix) :]
                for child_candidate in _without_display_path_candidates(child, child_path):
                    updated = list(value)
                    updated[index] = child_candidate
                    candidates.append(updated)
        return candidates
    return candidates


def _unknown_key_path_sets_for_key(
    schema: type[BaseModel],
    key: str,
    value: object,
    path: str,
) -> list[list[str]] | None:
    """Return unknown-path candidates for every field interpretation of key."""
    field_entries = _field_entries_for_key(schema, key)
    if not field_entries:
        return None

    candidates: list[list[str]] = []
    for field_name, field_info in field_entries:
        for input_path in field_input_paths(field_name, field_info):
            if (
                not input_path
                or not isinstance(input_path[0], str)
                or input_path[0] != key
            ):
                continue
            if len(input_path) > 1:
                candidates.append(
                    _unknown_key_paths_for_input_paths(
                        value,
                        (input_path[1:],),
                        f"{path}.",
                    )
                )
            else:
                candidates.append(
                    _unknown_key_paths_for_field_value(value, field_info, path)
                )
    return candidates or [[]]


def _unknown_key_paths_for_field_value(
    value: object,
    field_info: FieldInfo,
    path: str,
) -> list[str]:
    paths: list[str] = []
    nested_schema = _nested_schema_class(field_info)
    if nested_schema is not None:
        root_field_info = _root_model_field_info(nested_schema)
        if root_field_info is not None:
            paths.extend(_unknown_key_paths_for_field_value(value, root_field_info, path))
        elif isinstance(value, Mapping):
            paths.extend(_unknown_key_paths(value, nested_schema, f"{path}."))
    sequence_item_schema = _sequence_item_schema_class(field_info)
    if sequence_item_schema is not None and _is_sequence_value(value):
        for index, item in enumerate(value):
            if isinstance(item, Mapping):
                paths.extend(
                    _unknown_key_paths(item, sequence_item_schema, f"{path}.{index}.")
                )
    mapping_value_schema = _mapping_value_schema_class(field_info)
    if mapping_value_schema is not None and isinstance(value, Mapping):
        for item_key, item in value.items():
            if isinstance(item, Mapping):
                paths.extend(
                    _unknown_key_paths(item, mapping_value_schema, f"{path}.{item_key}.")
                )
    union_candidate_paths = [
        _unknown_key_paths_for_field_value(value, variant_field_info, path)
        for variant_field_info in _valid_true_union_variant_field_infos(value, field_info)
    ]
    paths.extend(_paths_unknown_to_every_candidate(union_candidate_paths))
    return paths


def _normalize_root_unknown_path(path: str) -> str:
    return path[1:] if path.startswith(".") else path


def _paths_unknown_to_every_candidate(candidate_path_sets: list[list[str]]) -> list[str]:
    """Return paths that no matching field interpretation covers."""
    if not candidate_path_sets:
        return []
    common = set(candidate_path_sets[0])
    for candidate_paths in candidate_path_sets[1:]:
        common.intersection_update(candidate_paths)
    return sorted(common)


def _unknown_key_paths_for_input_paths(
    data: object,
    input_paths: tuple[InputPath, ...],
    prefix: str = "",
) -> list[str]:
    """Return mapping keys not covered by any remaining field input path."""
    paths: list[str] = []
    entries: Iterable[tuple[Any, Any]]
    if isinstance(data, Mapping):
        entries = data.items()
    elif _is_sequence_value(data):
        entries = enumerate(data)
    else:
        return paths

    for key, value in entries:
        key_str = str(key)
        path = f"{prefix}{key_str}"
        matched_tails = tuple(
            input_path[1:]
            for input_path in input_paths
            if input_path and _input_path_segment_matches_key(input_path[0], key)
        )
        if not matched_tails:
            paths.append(path)
            continue
        if any(not tail for tail in matched_tails):
            continue
        paths.extend(_unknown_key_paths_for_input_paths(value, matched_tails, f"{path}."))
    return paths


def _input_path_segment_matches_key(segment: str | int, key: Any) -> bool:
    if isinstance(segment, str):
        return str(key) == segment
    return key == segment


def _dropped_source_key_paths(
    source: Mapping[Any, Any] | None,
    data: Mapping[str, Any],
    schema: type[BaseModel],
    prefix: str = "",
) -> list[str]:
    """Return source keys that will not be written back by ``save_yaml``."""
    if source is None:
        return []

    paths: list[str] = []
    for key, value in source.items():
        key_str = str(key)
        path = f"{prefix}{key_str}"
        candidate_path_sets = _dropped_source_key_path_sets_for_key(
            schema,
            key_str,
            value,
            data,
            path,
        )
        if candidate_path_sets is None:
            if key_str not in data:
                paths.append(path)
            continue
        paths.extend(_paths_unknown_to_every_candidate(candidate_path_sets))
    return _filter_model_validator_consumed_unknown_paths(source, schema, paths, prefix)


def _dropped_source_key_path_sets_for_key(
    schema: type[BaseModel],
    key: str,
    value: object,
    data: Mapping[str, Any],
    path: str,
) -> list[list[str]] | None:
    """Return dropped-path candidates for every field interpretation of key."""
    field_entries = _field_entries_for_key(schema, key)
    if not field_entries:
        return None

    candidates: list[list[str]] = []
    for field_name, field_info in field_entries:
        output_key = _output_key_for_field(field_name, field_info)
        nested_data = data.get(output_key)
        for input_path in field_input_paths(field_name, field_info):
            if (
                not input_path
                or not isinstance(input_path[0], str)
                or input_path[0] != key
            ):
                continue
            if len(input_path) > 1:
                candidates.append(
                    _unknown_key_paths_for_input_paths(
                        value,
                        (input_path[1:],),
                        f"{path}.",
                    )
                )
            else:
                candidates.append(
                    _dropped_source_key_paths_for_field_value(
                        value,
                        nested_data,
                        field_info,
                        path,
                    )
                )
    return candidates or [[]]


def _dropped_source_key_paths_for_field_value(
    value: object,
    nested_data: object,
    field_info: FieldInfo,
    path: str,
) -> list[str]:
    paths: list[str] = []
    nested_schema = _nested_schema_class(field_info)
    if nested_schema is not None:
        root_field_info = _root_model_field_info(nested_schema)
        if root_field_info is not None:
            paths.extend(
                _dropped_source_key_paths_for_field_value(
                    value,
                    nested_data,
                    root_field_info,
                    path,
                )
            )
        elif isinstance(value, Mapping) and isinstance(nested_data, Mapping):
            paths.extend(
                _dropped_source_key_paths(value, nested_data, nested_schema, f"{path}.")
            )
    sequence_item_schema = _sequence_item_schema_class(field_info)
    if (
        sequence_item_schema is not None
        and _is_sequence_value(value)
        and _is_sequence_value(nested_data)
    ):
        for index, item in enumerate(value):
            if index >= len(nested_data):
                continue
            nested_item_data = nested_data[index]
            if isinstance(item, Mapping) and isinstance(nested_item_data, Mapping):
                paths.extend(
                    _dropped_source_key_paths(
                        item,
                        nested_item_data,
                        sequence_item_schema,
                        f"{path}.{index}.",
                    )
                )
    mapping_value_schema = _mapping_value_schema_class(field_info)
    if (
        mapping_value_schema is not None
        and isinstance(value, Mapping)
        and isinstance(nested_data, Mapping)
    ):
        for item_key, item in value.items():
            if item_key not in nested_data:
                continue
            nested_item_data = nested_data[item_key]
            if isinstance(item, Mapping) and isinstance(nested_item_data, Mapping):
                paths.extend(
                    _dropped_source_key_paths(
                        item,
                        nested_item_data,
                        mapping_value_schema,
                        f"{path}.{item_key}.",
                    )
                )
    union_candidate_paths = [
        _dropped_source_key_paths_for_field_value(
            value,
            nested_data,
            variant_field_info,
            path,
        )
        for variant_field_info in _valid_true_union_variant_field_infos(value, field_info)
    ]
    paths.extend(_paths_unknown_to_every_candidate(union_candidate_paths))
    return paths


def _valid_true_union_variant_field_infos(
    value: object,
    field_info: FieldInfo,
) -> tuple[FieldInfo, ...]:
    variants = _true_union_variants(field_info.annotation)
    if not variants:
        return ()

    valid_variants: list[FieldInfo] = []
    for variant in variants:
        variant_field_info = field_info_from_annotation(variant)
        try:
            validate_existing(variant_field_info, value)
        except Exception:
            continue
        valid_variants.append(variant_field_info)
    return tuple(valid_variants)


def _true_union_variants(annotation: Any) -> tuple[Any, ...]:
    annotation = strip_annotated(annotation)
    if not is_union_type(annotation):
        return ()
    variants = tuple(arg for arg in get_union_args(annotation) if arg is not type(None))
    return variants if len(variants) > 1 else ()


def _warn_unknown_yaml_fields(paths: list[str]) -> None:
    if not paths:
        return
    joined = ", ".join(sorted(paths))
    print(
        f"pydantic-studio: dropping unknown YAML field(s) {joined}",
        file=sys.stderr,
    )
