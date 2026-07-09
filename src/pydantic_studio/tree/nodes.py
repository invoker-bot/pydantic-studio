"""Form tree node hierarchy.

The tree is a Pydantic v2 hierarchy with a ``kind`` discriminator.
Concrete node types are added in subsequent tasks; this file defines
the abstract base ``FormNode``.
"""

from __future__ import annotations

import contextlib
import copy
import json
import math
import sys
import weakref
from collections import Counter, OrderedDict, defaultdict, deque
from collections.abc import (
    Iterable,
    Mapping,
    MutableMapping,
    MutableSequence,
    MutableSet,
    Sequence,
    Set,
)
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path as FsPath
from typing import TYPE_CHECKING, Annotated, Any, Literal, cast, get_args, get_origin
from uuid import UUID

from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    FieldSerializationInfo,
    PrivateAttr,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    field_serializer,
    field_validator,
    model_validator,
)
from pydantic_core import (
    CoreSchema,
    PydanticSerializationError,
    SchemaValidator,
    to_jsonable_python,
)

from pydantic_studio.tree.validation import ValidationResult

if TYPE_CHECKING:
    from pydantic_studio.types.registry import Registry  # noqa: TC004

AnyValueMode = Literal["null", "str", "int", "float", "bool", "list", "dict"]
_MISSING_KEY = object()
_UNSET_VALUE = object()
ANY_SNAPSHOT_CONTEXT_KEY = "pydantic_studio_any_snapshot"
ANY_JSON_DISPLAY_CONTEXT_KEY = "pydantic_studio_any_json_display"
SCHEMA_CLASS_LOOKUP_CONTEXT_KEY = "pydantic_studio_schema_class_lookup"
_ANY_SNAPSHOT_MARKER = "__pydantic_studio_any_snapshot__"
_ANY_SNAPSHOT_VERSION = 1
_ANY_SNAPSHOT_VALUE = "value"
_MODEL_DUMP_SUPPORTS_EXCLUDE_COMPUTED_FIELDS = (
    "exclude_computed_fields" in (BaseModel.model_dump.__kwdefaults__ or {})
)


def schema_class_lookup_context(
    schema_class: type[BaseModel],
) -> dict[str, type[BaseModel]]:
    lookup: dict[str, type[BaseModel]] = {}
    _collect_schema_class_lookup(schema_class, lookup, set())
    return lookup


def _schema_class_lookup_key(schema_class: type[BaseModel]) -> str:
    return f"{schema_class.__module__}.{schema_class.__qualname__}"


def _legacy_schema_class_lookup_key(schema_class: type[BaseModel]) -> str:
    return f"{schema_class.__module__}.{schema_class.__name__}"


_RUNTIME_SCHEMA_CLASS_LOOKUP: weakref.WeakValueDictionary[
    str,
    type[BaseModel],
] = weakref.WeakValueDictionary()


def _register_runtime_schema_class(schema_class: type[BaseModel]) -> None:
    _RUNTIME_SCHEMA_CLASS_LOOKUP[_schema_class_lookup_key(schema_class)] = schema_class


def _runtime_schema_class(name: str) -> type[BaseModel] | None:
    return _RUNTIME_SCHEMA_CLASS_LOOKUP.get(name)


def _resolve_qualified_name(name: str) -> Any:
    """Resolve ``module.Qualname`` using the longest imported module prefix."""
    parts = name.split(".")
    for index in range(len(parts) - 1, 0, -1):
        module_name = ".".join(parts[:index])
        module = sys.modules.get(module_name)
        if module is None:
            continue
        qualname = ".".join(parts[index:])
        obj: Any = module
        for part in qualname.split("."):
            obj = getattr(obj, part, None)
            if obj is None:
                msg = f"{module_name!r} has no {part!r} (resolving {name!r})"
                raise ValueError(msg)
        return obj
    module_name = name.rsplit(".", 1)[0] if "." in name else name
    msg = (
        f"module {module_name!r} not in sys.modules — "
        f"import it before resolving {name!r}"
    )
    raise ValueError(msg)


def _collect_schema_class_lookup(
    annotation: Any,
    lookup: dict[str, type[BaseModel]],
    seen: set[int],
) -> None:
    from pydantic_studio.types.annotated import (
        get_union_args,
        is_union_type,
        strip_annotated,
    )

    annotation = strip_annotated(annotation)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if id(annotation) in seen:
            return
        seen.add(id(annotation))
        _register_runtime_schema_class(annotation)
        lookup[_schema_class_lookup_key(annotation)] = annotation
        lookup.setdefault(_legacy_schema_class_lookup_key(annotation), annotation)
        for field_info in annotation.model_fields.values():
            _collect_schema_class_lookup(field_info.annotation, lookup, seen)
        return

    if is_union_type(annotation):
        for arg in get_union_args(annotation):
            _collect_schema_class_lookup(arg, lookup, seen)
        return

    origin = get_origin(annotation)
    if origin in {
        dict,
        Counter,
        OrderedDict,
        defaultdict,
        deque,
        Mapping,
        MutableMapping,
        Sequence,
        MutableSequence,
        list,
        set,
        frozenset,
        Set,
        MutableSet,
        tuple,
    }:
        for arg in get_args(annotation):
            _collect_schema_class_lookup(arg, lookup, seen)


def _resolve_type_name(name: str) -> Any:
    """Look up a fully-qualified type name (``module.Qualname``).

    Handles ``builtins.str`` etc. specially so unit tests don't need to
    import builtins. ``typing.List[...]``, ``typing.Dict[...]``,
    ``typing.Set[...]``, ``typing.Tuple[...]``, ``typing.Union[...]`` and
    ``typing.Literal[...]`` are rebuilt from their JSON-encoded arguments (the
    inverse of ``_fq``'s structural encodings) so containers restore
    parametrized forms instead of builder-less bare typing objects. Raises
    ValueError on miss with a diagnostic message.
    """
    if not isinstance(name, str):
        msg = f"malformed type name {name!r} (expected string type name)"
        raise ValueError(msg)
    container_specs = {
        "typing.List": (1, lambda args: list[args[0]]),
        "typing.Dict": (2, lambda args: dict[args[0], args[1]]),
        "typing.Set": (1, lambda args: set[args[0]]),
        "typing.Tuple": (None, lambda args: tuple[tuple(args)]),
    }
    for prefix, (expected_length, factory) in container_specs.items():
        if name.startswith(f"{prefix}[") and name.endswith("]"):
            try:
                type_names = json.loads(name[len(prefix) :])
            except ValueError as exc:
                msg = f"cannot reconstruct {prefix} arguments from {name!r}"
                raise ValueError(msg) from exc
            if not isinstance(type_names, list):
                msg = f"cannot reconstruct {prefix} arguments from {name!r}"
                raise ValueError(msg)
            if expected_length is not None and len(type_names) != expected_length:
                msg = f"cannot reconstruct {prefix} arguments from {name!r}"
                raise ValueError(msg)
            if expected_length is None and not type_names:
                msg = f"cannot reconstruct {prefix} arguments from {name!r}"
                raise ValueError(msg)
            args = [_resolve_type_name(type_name) for type_name in type_names]
            return factory(args)
    if name.startswith("typing.Union[") and name.endswith("]"):
        try:
            type_names = json.loads(name[len("typing.Union") :])
        except ValueError as exc:
            msg = f"cannot reconstruct Union variants from {name!r}"
            raise ValueError(msg) from exc
        if not isinstance(type_names, list) or not type_names:
            msg = f"cannot reconstruct Union variants from {name!r}"
            raise ValueError(msg)
        variants = [_resolve_type_name(type_name) for type_name in type_names]
        result = variants[0]
        for variant in variants[1:]:
            result = result | variant
        return result
    if name.startswith("typing.Literal[") and name.endswith("]"):
        try:
            choices = json.loads(name[len("typing.Literal") :])
        except ValueError as exc:
            msg = f"cannot reconstruct Literal choices from {name!r}"
            raise ValueError(msg) from exc
        if not isinstance(choices, list) or any(
            choice is not None
            and not isinstance(choice, str | int | float | bool)
            for choice in choices
        ):
            msg = f"cannot reconstruct Literal choices from {name!r}"
            raise ValueError(msg)
        return Literal[tuple(choices)]  # type: ignore[misc]
    if "." not in name:
        msg = f"malformed type name {name!r} (expected 'module.Qualname')"
        raise ValueError(msg)
    module_name, qualname = name.split(".", 1)
    if module_name == "builtins":
        if qualname == "NoneType":
            return type(None)
        builtin = (
            __builtins__.get(qualname)
            if isinstance(__builtins__, dict)
            else getattr(__builtins__, qualname, None)
        )
        if builtin is None:
            msg = f"unknown builtin {qualname!r}"
            raise ValueError(msg)
        return builtin
    return _resolve_qualified_name(name)


def _resolve_target_type(target_type_name: str | None, fallback: type[Any]) -> type[Any]:
    if target_type_name is None:
        return fallback
    target = _resolve_type_name(target_type_name)
    if not isinstance(target, type):
        msg = f"{target_type_name!r} resolved to non-type {type(target).__name__}"
        raise ValueError(msg)
    return target


def _coerce_to_target_type(
    value: Any,
    target_type_name: str | None,
    fallback: type[Any],
) -> Any:
    if value is None:
        return None
    target = _resolve_target_type(target_type_name, fallback)
    return target(value)


def _json_safe_any_value(value: Any) -> Any:
    try:
        return json.loads(
            json.dumps(value, allow_nan=False),
            object_pairs_hook=_reject_duplicate_json_key_pairs,
        )
    except (TypeError, ValueError, OverflowError) as exc:
        if _is_duplicate_json_key_error(exc):
            raise
        if isinstance(value, Mapping):
            return _json_safe_any_mapping(value)
        if isinstance(value, (list, tuple, set)):
            return [_json_safe_any_value(item) for item in value]
        if isinstance(value, (bytes, bytearray)):
            return bytes(value).hex()
        if hasattr(value, "get_secret_value"):
            return "**********"
        return str(value)


def _reject_duplicate_json_key_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, item in pairs:
        if key in out:
            msg = f"duplicate JSON key {key!r} after Any value normalization"
            raise ValueError(msg)
        out[key] = item
    return out


def _is_duplicate_json_key_error(exc: BaseException) -> bool:
    return isinstance(exc, ValueError) and str(exc).startswith("duplicate JSON key ")


def _json_safe_any_mapping(value: Mapping[Any, Any]) -> dict[str, Any]:
    reserved_non_secret_keys: set[str] = set()
    for key in value:
        if hasattr(key, "get_secret_value"):
            continue
        safe_key = _json_safe_any_key(key)
        if safe_key in reserved_non_secret_keys:
            msg = f"duplicate JSON key {safe_key!r} after Any value normalization"
            raise ValueError(msg)
        reserved_non_secret_keys.add(safe_key)

    out: dict[str, Any] = {}
    masked_secret_index = 0
    for key, item in value.items():
        if hasattr(key, "get_secret_value"):
            while True:
                safe_key = _masked_secret_mapping_key(masked_secret_index)
                masked_secret_index += 1
                if safe_key not in reserved_non_secret_keys and safe_key not in out:
                    break
        else:
            safe_key = _json_safe_any_key(key)
        if safe_key in out:
            msg = f"duplicate JSON key {safe_key!r} after Any value normalization"
            raise ValueError(msg)
        out[safe_key] = _json_safe_any_value(item)
    return out


def _json_safe_any_key(key: Any) -> str:
    safe_key = _json_safe_any_value(key)
    try:
        pairs = json.loads(
            json.dumps({safe_key: None}, allow_nan=False),
            object_pairs_hook=lambda pairs: pairs,
        )
    except (TypeError, ValueError, OverflowError):
        return str(safe_key)
    return pairs[0][0]


def _hex_encode_python_bytes(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, Mapping):
        return _json_safe_any_mapping(
            {
                _hex_encode_python_bytes(key): _hex_encode_python_bytes(item)
                for key, item in value.items()
            }
        )
    if isinstance(value, (list, tuple, set, frozenset, deque)):
        return [_hex_encode_python_bytes(item) for item in value]
    return value


def _model_dump_json_with_bytes_fallback(
    instance: BaseModel,
    *,
    by_alias: bool,
) -> dict[str, Any]:
    try:
        if _MODEL_DUMP_SUPPORTS_EXCLUDE_COMPUTED_FIELDS:
            return instance.model_dump(
                mode="json",
                by_alias=by_alias,
                exclude_computed_fields=True,
                warnings=False,
                fallback=_json_safe_any_value,
            )
        return instance.model_dump(
            mode="json",
            by_alias=by_alias,
            warnings=False,
            fallback=_json_safe_any_value,
        )
    except UnicodeDecodeError:
        if _MODEL_DUMP_SUPPORTS_EXCLUDE_COMPUTED_FIELDS:
            python_data = instance.model_dump(
                mode="python",
                by_alias=by_alias,
                exclude_computed_fields=True,
                warnings=False,
                fallback=_json_safe_any_value,
            )
        else:
            python_data = instance.model_dump(
                mode="python",
                by_alias=by_alias,
                warnings=False,
                fallback=_json_safe_any_value,
            )
        return cast(
            "dict[str, Any]",
            to_jsonable_python(
                _hex_encode_python_bytes(python_data),
                fallback=_json_safe_any_value,
            ),
        )


def _model_dump_python_for_serializer_key_check(
    instance: BaseModel,
    *,
    by_alias: bool,
) -> Any:
    if _MODEL_DUMP_SUPPORTS_EXCLUDE_COMPUTED_FIELDS:
        return instance.model_dump(
            mode="python",
            by_alias=by_alias,
            exclude_computed_fields=True,
            warnings=False,
            fallback=_json_safe_any_value,
        )
    return instance.model_dump(
        mode="python",
        by_alias=by_alias,
        warnings=False,
        fallback=_json_safe_any_value,
    )


def _pydantic_json_mapping_key(key: Any) -> str:
    dumped = TypeAdapter(dict[object, object]).dump_python(
        {key: None},
        mode="json",
        fallback=_json_safe_any_value,
        warnings=False,
    )
    return str(next(iter(dumped)))


def _reject_duplicate_pydantic_json_keys(value: Any) -> None:
    if isinstance(value, Mapping):
        seen: set[str] = set()
        for key, item in value.items():
            json_key = _pydantic_json_mapping_key(key)
            if json_key in seen:
                msg = (
                    f"duplicate JSON key {json_key!r} "
                    "after serializer key normalization"
                )
                raise ValueError(msg)
            seen.add(json_key)
            _reject_duplicate_pydantic_json_keys(item)
        return
    if isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        for item in value:
            _reject_duplicate_pydantic_json_keys(item)


def _node_tree_has_serializer_output(node: Any) -> bool:
    if getattr(node, "serializer_field_info", None) is not None:
        return True
    if isinstance(node, GroupNode):
        if _schema_has_model_serializer(node.schema_class):
            return True
        return any(
            _schema_field_has_serializer(node.schema_class, child.name)
            or _node_tree_has_serializer_output(child)
            for child in node.fields
        )
    if isinstance(node, SequenceNode):
        return any(_node_tree_has_serializer_output(item) for item in node.items)
    if isinstance(node, MappingNode):
        return any(
            _node_tree_has_serializer_output(key_node)
            or _node_tree_has_serializer_output(value_node)
            for key_node, value_node in node.entries
        )
    if isinstance(node, UnionNode) and node.selected is not None:
        return _node_tree_has_serializer_output(node.selected)
    return False


def _mapping_python_data_value(data: Mapping[Any, Any], key_node: Any) -> Any:
    raw_key = key_node.to_python()
    safe_key = _json_safe_any_key(raw_key)
    for output_key in (
        _key_present(cast("dict[Any, Any]", data), raw_key),
        _key_present(cast("dict[Any, Any]", data), safe_key),
        _key_present(cast("dict[Any, Any]", data), str(safe_key)),
    ):
        if output_key is not _MISSING_KEY:
            return data[output_key]
    return _MISSING_KEY


def _reject_duplicate_serializer_json_keys_for_node(
    data: Any,
    node: Any,
    *,
    by_alias: bool,
) -> None:
    if getattr(node, "serializer_field_info", None) is not None:
        _reject_duplicate_pydantic_json_keys(data)
        return
    if isinstance(node, GroupNode):
        if _schema_has_model_serializer(node.schema_class):
            _reject_duplicate_pydantic_json_keys(data)
            return
        if not isinstance(data, Mapping):
            return
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is None:
                continue
            if _field_excluded_for_value(field_info, child.to_python()):
                continue
            key = _field_output_key(child.name, field_info, by_alias=by_alias)
            if key not in data:
                continue
            child_data = data[key]
            if _schema_field_has_serializer(node.schema_class, child.name):
                _reject_duplicate_pydantic_json_keys(child_data)
            else:
                _reject_duplicate_serializer_json_keys_for_node(
                    child_data,
                    child,
                    by_alias=by_alias,
                )
        return
    if isinstance(node, SequenceNode) and isinstance(data, Sequence):
        if isinstance(data, str | bytes | bytearray):
            return
        for item_data, item_node in zip(data, node.items, strict=False):
            _reject_duplicate_serializer_json_keys_for_node(
                item_data,
                item_node,
                by_alias=by_alias,
            )
        return
    if isinstance(node, MappingNode) and isinstance(data, Mapping):
        for key_node, value_node in node.entries:
            key_data = _mapping_python_data_value(data, key_node)
            if key_data is _MISSING_KEY:
                continue
            _reject_duplicate_serializer_json_keys_for_node(
                key_data,
                value_node,
                by_alias=by_alias,
            )
        return
    if isinstance(node, UnionNode) and node.selected is not None:
        _reject_duplicate_serializer_json_keys_for_node(
            data,
            node.selected,
            by_alias=by_alias,
        )


def _reject_duplicate_serializer_json_keys(
    instance: BaseModel,
    root: Any,
    *,
    by_alias: bool,
) -> None:
    if not _node_tree_has_serializer_output(root):
        return
    python_data = _model_dump_python_for_serializer_key_check(
        instance,
        by_alias=by_alias,
    )
    _reject_duplicate_serializer_json_keys_for_node(
        python_data,
        root,
        by_alias=by_alias,
    )


def _snapshot_serialization_error_detail(exc: BaseException) -> str:
    detail = str(exc)
    for marker in ("ValueError: ", "TypeError: ", "OverflowError: "):
        if marker in detail:
            return detail.rsplit(marker, 1)[-1]
    return detail


def _encode_any_snapshot_value(value: Any) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return {
            "type": "mapping",
            "items": [
                [
                    _encode_any_snapshot_value(key),
                    _encode_any_snapshot_value(item),
                ]
                for key, item in value.items()
            ],
        }
    if isinstance(value, list):
        return {
            "type": "list",
            "items": [_encode_any_snapshot_value(item) for item in value],
        }
    if isinstance(value, tuple):
        return {
            "type": "tuple",
            "items": [_encode_any_snapshot_value(item) for item in value],
        }
    if isinstance(value, (set, frozenset)):
        return {
            "type": "frozenset" if isinstance(value, frozenset) else "set",
            "items": [_encode_any_snapshot_value(item) for item in value],
        }
    if isinstance(value, (bytes, bytearray)):
        return {"type": "bytes", "value": bytes(value).hex()}
    if isinstance(value, float) and not math.isfinite(value):
        if math.isnan(value):
            return {"type": "float", "value": "nan"}
        return {"type": "float", "value": "inf" if value > 0 else "-inf"}
    if value is None or isinstance(value, (str, int, float, bool)):
        return {"type": "scalar", "value": value}
    if hasattr(value, "get_secret_value"):
        secret_value = value.get_secret_value()
        if isinstance(secret_value, str):
            return {"type": "secret_str", "value": secret_value}
        if isinstance(secret_value, (bytes, bytearray)):
            return {"type": "secret_bytes", "value": bytes(secret_value).hex()}
        return {"type": "string", "value": "**********"}
    return {"type": "string", "value": str(value)}


def _decode_any_snapshot_value(value: Any) -> Any:
    if not isinstance(value, dict):
        return value
    value_type = value.get("type")
    if value_type == "mapping":
        out: dict[Any, Any] = {}
        for key, item in value.get("items", []):
            out[_decode_any_snapshot_value(key)] = _decode_any_snapshot_value(item)
        return out
    if value_type == "list":
        return [_decode_any_snapshot_value(item) for item in value.get("items", [])]
    if value_type == "tuple":
        return tuple(_decode_any_snapshot_value(item) for item in value.get("items", []))
    if value_type == "set":
        return {_decode_any_snapshot_value(item) for item in value.get("items", [])}
    if value_type == "frozenset":
        return frozenset(
            _decode_any_snapshot_value(item) for item in value.get("items", [])
        )
    if value_type == "bytes":
        raw = value.get("value")
        if isinstance(raw, str):
            with contextlib.suppress(ValueError):
                return bytes.fromhex(raw)
        return b""
    if value_type == "secret_str":
        from pydantic import SecretStr

        raw = value.get("value")
        return SecretStr(raw if isinstance(raw, str) else "")
    if value_type == "secret_bytes":
        from pydantic import SecretBytes

        raw = value.get("value")
        if isinstance(raw, str):
            with contextlib.suppress(ValueError):
                return SecretBytes(bytes.fromhex(raw))
        return SecretBytes(b"")
    if value_type == "float":
        raw = value.get("value")
        if raw == "nan":
            return float("nan")
        if raw == "inf":
            return float("inf")
        if raw == "-inf":
            return float("-inf")
    if value_type in {"scalar", "string"}:
        return value.get("value")
    return value


def _serialize_any_snapshot_value(value: Any) -> dict[str, Any]:
    return {
        _ANY_SNAPSHOT_MARKER: _ANY_SNAPSHOT_VERSION,
        _ANY_SNAPSHOT_VALUE: _encode_any_snapshot_value(value),
    }


def _maybe_decode_any_snapshot_value(value: Any) -> tuple[Any, bool]:
    if (
        isinstance(value, dict)
        and set(value) == {_ANY_SNAPSHOT_MARKER, _ANY_SNAPSHOT_VALUE}
        and value.get(_ANY_SNAPSHOT_MARKER) == _ANY_SNAPSHOT_VERSION
    ):
        return _decode_any_snapshot_value(value[_ANY_SNAPSHOT_VALUE]), True
    return value, False


class FormNode(BaseModel):
    """Abstract base. Concrete subclasses set their own ``kind`` literal.

    All FormNodes carry minimal metadata: ``name`` (the field name in the
    parent's schema), ``description`` (markdown, may be None), ``required``
    (mirrors the schema's required-ness), and ``error`` (last validation
    message; None when valid).
    """

    model_config = ConfigDict(extra="forbid")

    kind: str  # set by subclass
    name: str
    description: str | None = None
    required: bool = True
    error: str | None = None
    nullable: bool = False
    emit_null: bool = False
    validation_field_info: Any | None = Field(default=None, exclude=True, repr=False)
    serializer_field_info: Any | None = Field(default=None, exclude=True, repr=False)
    fallback_output_annotation: Any | None = Field(default=None, exclude=True, repr=False)
    validation_input_path: tuple[str | int, ...] | None = Field(default=None, repr=False)

    def validate_value(self, value: Any) -> tuple[str, ...]:
        """Return tuple of error messages for ``value`` against this node's
        type. Empty tuple = valid. Default: accept any value.

        Subclasses override to enforce per-type rules.
        """
        return ()

    # Convenience hook used in subsequent tasks; subclasses may override.
    def to_python(self) -> Any:
        """Return this node's value in a form suitable for `model_validate`."""
        msg = f"{type(self).__name__}.to_python is not implemented"
        raise NotImplementedError(msg)


class StringNode(FormNode):
    """Holds a string value, with optional length / regex / multiline / secret hints."""

    kind: Literal["string"] = "string"
    value: str | None = None
    default: str | None = None
    target_type_name: str = "builtins.str"

    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None
    multiline: bool = False
    secret: bool = False

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, str):
            return (f"expected str, got {type(value).__name__}",)
        errors: list[str] = []
        if self.min_length is not None and len(value) < self.min_length:
            errors.append(f"length must be >= {self.min_length}")
        if self.max_length is not None and len(value) > self.max_length:
            errors.append(f"length must be <= {self.max_length}")
        if self.pattern is not None:
            try:
                TypeAdapter(Annotated[str, Field(pattern=self.pattern)]).validate_python(value)
            except ValidationError:
                errors.append(f"must match pattern {self.pattern}")
        return tuple(errors)

    def to_python(self) -> Any:
        return _coerce_to_target_type(self.value, self.target_type_name, str)


class IntNode(FormNode):
    """Holds an integer value, with optional comparison and multiple-of constraints."""

    kind: Literal["int"] = "int"
    value: int | None = None
    default: int | None = None
    target_type_name: str = "builtins.int"

    ge: int | None = None
    le: int | None = None
    gt: int | None = None
    lt: int | None = None
    multiple_of: int | None = None

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        # Reject bool explicitly even though it is an int subclass.
        if isinstance(value, bool) or not isinstance(value, int):
            return (f"expected int, got {type(value).__name__}",)
        errors: list[str] = []
        if self.ge is not None and value < self.ge:
            errors.append(f"must be >= {self.ge}")
        if self.le is not None and value > self.le:
            errors.append(f"must be <= {self.le}")
        if self.gt is not None and value <= self.gt:
            errors.append(f"must be > {self.gt}")
        if self.lt is not None and value >= self.lt:
            errors.append(f"must be < {self.lt}")
        if self.multiple_of is not None and value % self.multiple_of != 0:
            errors.append(f"must be a multiple of {self.multiple_of}")
        return tuple(errors)

    def to_python(self) -> Any:
        return _coerce_to_target_type(self.value, self.target_type_name, int)


class FloatNode(FormNode):
    """Holds a float value, with optional comparison and infinity/NaN constraints."""

    kind: Literal["float"] = "float"
    value: float | None = None
    default: float | None = None
    target_type_name: str = "builtins.float"

    ge: float | None = None
    le: float | None = None
    gt: float | None = None
    lt: float | None = None
    multiple_of: float | None = None
    allow_inf_nan: bool = True

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        # Accept int (Pydantic coerces). Reject bool.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return (f"expected float, got {type(value).__name__}",)
        if not self.allow_inf_nan and not math.isfinite(value):
            return ("must be finite",)
        errors: list[str] = []
        value_is_nan = math.isnan(value)
        if self.ge is not None and (value_is_nan or value < self.ge):
            errors.append(f"must be >= {self.ge}")
        if self.le is not None and (value_is_nan or value > self.le):
            errors.append(f"must be <= {self.le}")
        if self.gt is not None and (value_is_nan or value <= self.gt):
            errors.append(f"must be > {self.gt}")
        if self.lt is not None and (value_is_nan or value >= self.lt):
            errors.append(f"must be < {self.lt}")
        if self.multiple_of is not None:
            try:
                TypeAdapter(Annotated[float, Field(multiple_of=self.multiple_of)]).validate_python(
                    value
                )
            except ValidationError:
                errors.append(f"must be a multiple of {self.multiple_of}")
        return tuple(errors)

    def to_python(self) -> Any:
        return _coerce_to_target_type(self.value, self.target_type_name, float)


class BoolNode(FormNode):
    """Holds a boolean value."""

    kind: Literal["bool"] = "bool"
    value: bool | None = None
    default: bool | None = None

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, bool):
            return (f"expected bool, got {type(value).__name__}",)
        return ()

    def to_python(self) -> bool | None:
        return self.value


class DecimalNode(FormNode):
    """Holds a Decimal value, with optional digit and comparison constraints."""

    kind: Literal["decimal"] = "decimal"
    value: Decimal | None = None
    default: Decimal | None = None
    target_type_name: str = "decimal.Decimal"

    max_digits: int | None = None
    decimal_places: int | None = None
    ge: Decimal | None = None
    le: Decimal | None = None
    gt: Decimal | None = None
    lt: Decimal | None = None
    allow_inf_nan: bool = False

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        # Reject bool first — Pydantic's Decimal validation rejects it.
        if isinstance(value, bool):
            return (f"expected Decimal, got {type(value).__name__}",)
        if isinstance(value, Decimal):
            decimal_value = value
        # Pydantic coerces int / float / str via Decimal(str(...)). Mirror
        # that behavior so validate_value does not flag values the schema
        # would happily accept.
        elif isinstance(value, (int, float, str)):
            try:
                decimal_value = Decimal(str(value)) if isinstance(value, float) else Decimal(value)
            except (InvalidOperation, ValueError):
                return (f"cannot convert {value!r} to Decimal",)
        else:
            return (f"expected Decimal, got {type(value).__name__}",)
        if not self.allow_inf_nan and not decimal_value.is_finite():
            return ("must be finite",)
        errors: list[str] = []
        value_is_nan = decimal_value.is_nan()
        if self.ge is not None and (value_is_nan or decimal_value < self.ge):
            errors.append(f"must be >= {self.ge}")
        if self.le is not None and (value_is_nan or decimal_value > self.le):
            errors.append(f"must be <= {self.le}")
        if self.gt is not None and (value_is_nan or decimal_value <= self.gt):
            errors.append(f"must be > {self.gt}")
        if self.lt is not None and (value_is_nan or decimal_value >= self.lt):
            errors.append(f"must be < {self.lt}")
        if self.max_digits is not None:
            try:
                TypeAdapter(Annotated[Decimal, Field(max_digits=self.max_digits)]).validate_python(
                    decimal_value
                )
            except ValidationError:
                errors.append(f"must have no more than {self.max_digits} digits")
        if self.decimal_places is not None:
            try:
                TypeAdapter(
                    Annotated[Decimal, Field(decimal_places=self.decimal_places)]
                ).validate_python(decimal_value)
            except ValidationError:
                errors.append(f"must have no more than {self.decimal_places} decimal places")
        return tuple(errors)

    def to_python(self) -> Any:
        return _coerce_to_target_type(self.value, self.target_type_name, Decimal)


class DatetimeNode(FormNode):
    """Holds a timezone-aware-or-naive ``datetime.datetime`` value.

    Pydantic emits ISO 8601 strings on ``model_dump_json`` and parses them
    back on ``model_validate_json``, so no custom serializer is needed.
    """

    kind: Literal["datetime"] = "datetime"
    value: datetime | None = None
    default: datetime | None = None
    target_type_name: str = "datetime.datetime"

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, datetime):
            return (f"expected datetime, got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        target = _resolve_target_type(self.target_type_name, datetime)
        return target(
            self.value.year,
            self.value.month,
            self.value.day,
            self.value.hour,
            self.value.minute,
            self.value.second,
            self.value.microsecond,
            tzinfo=self.value.tzinfo,
            fold=self.value.fold,
        )


class DateNode(FormNode):
    """Holds a ``datetime.date`` value (no time component)."""

    kind: Literal["date"] = "date"
    value: date | None = None
    default: date | None = None
    target_type_name: str = "datetime.date"

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, date) or isinstance(value, datetime):
            return (f"expected date, got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        target = _resolve_target_type(self.target_type_name, date)
        return target(self.value.year, self.value.month, self.value.day)


class TimeNode(FormNode):
    """Holds a ``datetime.time`` value (no date component)."""

    kind: Literal["time"] = "time"
    value: time | None = None
    default: time | None = None
    target_type_name: str = "datetime.time"

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, time):
            return (f"expected time, got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        target = _resolve_target_type(self.target_type_name, time)
        return target(
            self.value.hour,
            self.value.minute,
            self.value.second,
            self.value.microsecond,
            tzinfo=self.value.tzinfo,
            fold=self.value.fold,
        )


class TimedeltaNode(FormNode):
    """Holds a ``datetime.timedelta`` value (a duration).

    Pydantic emits ISO 8601 duration strings (``PT1H30M``) on JSON dump
    and parses them back on load — round-trip works without a custom
    serializer.
    """

    kind: Literal["timedelta"] = "timedelta"
    value: timedelta | None = None
    default: timedelta | None = None
    target_type_name: str = "datetime.timedelta"

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, timedelta):
            return (f"expected timedelta, got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        target = _resolve_target_type(self.target_type_name, timedelta)
        return target(
            days=self.value.days,
            seconds=self.value.seconds,
            microseconds=self.value.microseconds,
        )


class IpAddressNode(FormNode):
    """Holds an IPv4 or IPv6 address as a string.

    The ``version`` field discriminates 4 vs 6 — set by the builder from
    the field annotation (IPv4Address vs IPv6Address). Stored as a string
    rather than the ``IPv4Address``/``IPv6Address`` instance because:

    1. Pydantic's union handling for the two address classes is brittle.
    2. Strings are JSON-friendly without custom serializers.
    3. ``to_python`` coerces back via ``ipaddress.ip_address`` for the
       schema's validate step.
    """

    kind: Literal["ip_address"] = "ip_address"
    value: str | None = None
    default: str | None = None
    version: Literal[4, 6]
    target_type_name: str | None = None

    def validate_value(self, value: Any) -> tuple[str, ...]:
        from ipaddress import (
            AddressValueError,
            IPv4Address,
            IPv6Address,
        )

        if value is None:
            return () if not self.required else ("value is required",)
        # Accept already-parsed instances of the right version.
        if self.version == 4 and isinstance(value, IPv4Address):
            return ()
        if self.version == 6 and isinstance(value, IPv6Address):
            return ()
        if isinstance(value, str):
            cls = IPv4Address if self.version == 4 else IPv6Address
            other_cls = IPv6Address if self.version == 4 else IPv4Address
            other_version = 6 if self.version == 4 else 4
            try:
                cls(value)
            except (AddressValueError, ValueError):
                # Check if it parses as the other version — if so, give a
                # clearer "wrong version" message.
                try:
                    other_cls(value)
                    return (
                        f"expected IPv{self.version} address, "
                        f"got IPv{other_version}: {value!r}",
                    )
                except (AddressValueError, ValueError):
                    pass
                return (f"invalid IPv{self.version} address: {value!r}",)
            return ()
        return (f"expected IPv{self.version} address, got {type(value).__name__}",)

    def to_python(self) -> Any:
        from ipaddress import IPv4Address, IPv6Address

        if self.value is None:
            return None
        fallback = IPv4Address if self.version == 4 else IPv6Address
        target = _resolve_target_type(self.target_type_name, fallback)
        return target(self.value)


class IpNetworkNode(FormNode):
    """Holds an IPv4 or IPv6 network in CIDR form, as a string."""

    kind: Literal["ip_network"] = "ip_network"
    value: str | None = None
    default: str | None = None
    version: Literal[4, 6]
    target_type_name: str | None = None

    def validate_value(self, value: Any) -> tuple[str, ...]:
        from ipaddress import IPv4Network, IPv6Network

        if value is None:
            return () if not self.required else ("value is required",)
        if self.version == 4 and isinstance(value, IPv4Network):
            return ()
        if self.version == 6 and isinstance(value, IPv6Network):
            return ()
        if isinstance(value, str):
            cls = IPv4Network if self.version == 4 else IPv6Network
            try:
                cls(value, strict=False)
            except ValueError:
                return (f"invalid IPv{self.version} network: {value!r}",)
            return ()
        return (f"expected IPv{self.version} network, got {type(value).__name__}",)

    def to_python(self) -> Any:
        from ipaddress import IPv4Network, IPv6Network

        if self.value is None:
            return None
        fallback = IPv4Network if self.version == 4 else IPv6Network
        target = _resolve_target_type(self.target_type_name, fallback)
        return target(self.value, strict=False)


class UrlNode(FormNode):
    """Holds a URL as a string, with the original Pydantic URL type
    recorded in ``target_type_name`` for round-trip coercion.

    Covers ``AnyUrl``, ``AnyHttpUrl``, ``HttpUrl``, ``FileUrl``,
    ``WebsocketUrl``, and any other ``Annotated[Url, UrlConstraints(...)]``
    variant exposed by Pydantic. ``validate_value`` and ``to_python``
    delegate to a ``TypeAdapter`` built from ``target_type_name`` so
    each URL subtype's specific constraints (scheme set, default port,
    etc.) are enforced.
    """

    kind: Literal["url"] = "url"
    value: str | None = None
    default: str | None = None
    target_type_name: str  # e.g., "pydantic.HttpUrl"

    def _adapter(self) -> Any:
        """Build (and cache) a TypeAdapter for this URL's target type.

        Cached as an instance attribute via ``object.__setattr__`` to bypass
        Pydantic's own attribute machinery — TypeAdapters aren't Pydantic
        fields and shouldn't be model_dumped.
        """
        cached = getattr(self, "__url_adapter__", None)
        if cached is not None:
            return cached
        from pydantic import TypeAdapter

        target = _resolve_type_name(self.target_type_name)
        adapter = TypeAdapter(target)
        object.__setattr__(self, "__url_adapter__", adapter)
        return adapter

    def validate_value(self, value: Any) -> tuple[str, ...]:
        from pydantic import ValidationError

        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, str):
            return (f"expected str URL, got {type(value).__name__}",)
        try:
            self._adapter().validate_python(value)
        except ValidationError as e:
            first = e.errors()[0]
            return (first.get("msg", "invalid URL"),)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        return self._adapter().validate_python(self.value)


class EmailNode(FormNode):
    """Holds an email address as a string, validated via Pydantic's
    ``EmailStr`` (which depends on ``email-validator``).
    """

    kind: Literal["email"] = "email"
    value: str | None = None
    default: str | None = None

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, str):
            return (f"expected str email, got {type(value).__name__}",)
        # Lazy import: email-validator is an optional dep; if missing, fall
        # back to a permissive '@'-presence check so EmailNode still works
        # in environments that haven't installed the extra.
        try:
            from email_validator import EmailNotValidError, validate_email
        except ImportError:
            if "@" not in value or value.startswith("@") or value.endswith("@"):
                return (f"invalid email: {value!r}",)
            return ()
        try:
            validate_email(value, check_deliverability=False)
        except EmailNotValidError as e:
            return (str(e),)
        return ()

    def to_python(self) -> str | None:
        return self.value


class PathNode(FormNode):
    """Holds a filesystem path as a string.

    Stored as a string (not a ``Path`` instance) so JSON round-trip is
    OS-portable — `Path("/etc/x")` becomes `WindowsPath` on Windows, which
    breaks equality on round-trip across platforms. ``set_value`` accepts
    either a string or a ``Path`` instance and normalizes to ``str``.
    ``target_type_name`` records the original pathlib annotation so
    ``to_python`` can rebuild ``PureWindowsPath`` on POSIX and other
    non-native path flavors.
    """

    kind: Literal["path"] = "path"
    value: str | None = None
    default: str | None = None
    target_type_name: str = "pathlib.Path"

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    @field_validator("value", "default", mode="before")
    @classmethod
    def _normalize_path(cls, v: Any) -> Any:
        from pathlib import PurePath

        if isinstance(v, PurePath):
            return str(v)
        return v

    def validate_value(self, value: Any) -> tuple[str, ...]:
        from pathlib import PurePath

        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, (str, PurePath)):
            return (f"expected str or Path, got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        target = _resolve_type_name(self.target_type_name)
        return target(self.value)


class UuidNode(FormNode):
    """Holds a ``uuid.UUID`` value.

    Pydantic round-trips UUIDs as strings via JSON, so the proper field
    type works directly with no custom serializer.
    """

    kind: Literal["uuid"] = "uuid"
    value: UUID | None = None
    default: UUID | None = None
    target_type_name: str = "uuid.UUID"

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, UUID):
            return (f"expected UUID, got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        target = _resolve_target_type(self.target_type_name, UUID)
        return target(str(self.value))


class SecretNode(FormNode):
    """Holds the plaintext value of a ``pydantic.SecretStr`` or
    ``pydantic.SecretBytes`` field.

    The ``secret_kind`` field discriminates str vs bytes so renderers can
    pick the correct widget. ``to_python`` wraps the stored value in the
    appropriate Pydantic Secret type so model validation passes.

    Security caveat: secret values are stored in plaintext in snapshots
    (in-memory) and in ``draft_save`` JSON (on disk). Don't use drafts on
    shared storage for sensitive deployments. A future release may add
    encrypted drafts or a "skip secrets in drafts" mode.
    """

    kind: Literal["secret"] = "secret"
    value: str | bytes | None = None
    default: str | bytes | None = None
    secret_kind: Literal["str", "bytes"]
    target_type_name: str | None = None

    @field_serializer("value", "default", when_used="json")
    def _serialize_secret_value(self, value: str | bytes | None) -> str | None:
        if value is None:
            return None
        if self.secret_kind == "bytes":
            assert isinstance(value, (bytes, bytearray)), (
                "SecretNode(secret_kind='bytes') must store bytes before JSON serialization"
            )
            return bytes(value).hex()
        assert isinstance(value, str), (
            "SecretNode(secret_kind='str') must store str before JSON serialization"
        )
        return value

    @model_validator(mode="before")
    @classmethod
    def _decode_bytes_fields(cls, data: Any) -> Any:
        """Use hex for SecretBytes JSON/config forms, matching BytesNode.

        Old/plain text config values remain loadable: non-hex strings are
        treated as UTF-8 text bytes.
        """
        if not isinstance(data, dict) or data.get("secret_kind") != "bytes":
            return data
        out = dict(data)
        for key in ("value", "default"):
            raw = out.get(key)
            if isinstance(raw, bytearray):
                out[key] = bytes(raw)
            elif isinstance(raw, str):
                with contextlib.suppress(ValueError):
                    out[key] = bytes.fromhex(raw)
                    continue
                out[key] = raw.encode()
        return out

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if self.secret_kind == "str" and not isinstance(value, str):
            return (f"expected str (SecretStr value), got {type(value).__name__}",)
        if self.secret_kind == "bytes" and not isinstance(value, (bytes, bytearray)):
            return (f"expected bytes (SecretBytes value), got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        from pydantic import SecretBytes, SecretStr

        if self.value is None:
            return None
        if self.secret_kind == "str":
            assert isinstance(self.value, str), (
                f"SecretNode(secret_kind='str').value must be str, got {type(self.value).__name__}"
            )
            target = _resolve_target_type(self.target_type_name, SecretStr)
            return target(self.value)
        assert isinstance(self.value, (bytes, bytearray)), (
            f"SecretNode(secret_kind='bytes').value must be bytes, got {type(self.value).__name__}"
        )
        target = _resolve_target_type(self.target_type_name, SecretBytes)
        return target(bytes(self.value))


class PatternNode(FormNode):
    """Holds a regex pattern as its source string + flags.

    ``to_python`` recompiles via ``re.compile(value, flags)``.
    """

    kind: Literal["pattern"] = "pattern"
    value: str | None = None
    default: str | None = None
    flags: int = 0

    def validate_value(self, value: Any) -> tuple[str, ...]:
        import re as _re

        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, str):
            return (f"expected regex source string, got {type(value).__name__}",)
        try:
            _re.compile(value, self.flags)
        except _re.error as e:
            return (f"invalid regex: {e}",)
        return ()

    def to_python(self) -> Any:
        import re as _re

        if self.value is None:
            return None
        return _re.compile(self.value, self.flags)


class BytesNode(FormNode):
    """Holds a ``bytes`` value (JSON-serialized as hex to guarantee lossless
    round-trips — Pydantic's default JSON bytes handling is UTF-8 encoding,
    which is not safe for arbitrary binary data).

    The ``_value_hex`` / ``_default_hex`` *string* fields are the on-disk
    representation; the ``value`` / ``default`` *bytes* properties are the
    in-memory API.  External code should use ``value`` and ``default``; the
    hex fields are an implementation detail.
    """

    kind: Literal["bytes"] = "bytes"
    # Store as hex strings so JSON serialization is always lossless.
    _value_hex: str | None = None
    _default_hex: str | None = None

    # Public fields (bytes); private storage is the hex strings above.
    value: bytes | None = None
    default: bytes | None = None
    target_type_name: str = "builtins.bytes"

    @field_serializer("value", when_used="json")
    def _serialize_value(self, v: bytes | None) -> str | None:
        if v is None:
            return None
        return v.hex()

    @field_serializer("default", when_used="json")
    def _serialize_default(self, v: bytes | None) -> str | None:
        if v is None:
            return None
        return v.hex()

    @model_validator(mode="before")
    @classmethod
    def _decode_hex_fields(cls, data: Any) -> Any:
        """On JSON load, ``value``/``default`` arrive as hex strings.
        Convert them back to ``bytes`` before field assignment so Pydantic
        receives the correct type.
        """
        if not isinstance(data, dict):
            return data
        for key in ("value", "default"):
            raw = data.get(key)
            if isinstance(raw, str):
                with contextlib.suppress(ValueError):
                    data = {**data, key: bytes.fromhex(raw)}
        return data

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if value is None:
            return () if not self.required else ("value is required",)
        if not isinstance(value, (bytes, bytearray)):
            return (f"expected bytes, got {type(value).__name__}",)
        return ()

    def to_python(self) -> Any:
        if self.value is None:
            return None
        target = _resolve_target_type(self.target_type_name, bytes)
        return target(bytes(self.value))


class EnumNode(FormNode):
    """Holds a single value drawn from a closed set of Enum members.

    Snapshot round-trip: ``value``, ``default``, and the member side of
    each ``choices`` tuple are serialized as the member's ``.name`` (a
    string) and rehydrated back into Enum members on validation, using
    ``enum_class_name`` for sys.modules lookup. This matches the pattern
    GroupNode uses for ``schema_class``.

    Invariant: ``choices[i][1]`` is always an Enum member when the node is
    in a fresh-from-builder OR fresh-from-snapshot-load state. After JSON
    serialization but before re-validation it is transiently a string.
    """

    kind: Literal["enum"] = "enum"
    value: Any = None
    default: Any = None
    enum_class_name: str
    choices: list[tuple[str, Any]] = []

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    @field_serializer("value", "default", when_used="json")
    def _serialize_member(self, value: Any) -> Any:
        from enum import Enum

        if isinstance(value, Enum):
            return value.name
        return value

    @field_serializer("choices", when_used="json")
    def _serialize_choices(
        self, choices: list[tuple[str, Any]]
    ) -> list[tuple[str, Any]]:
        from enum import Enum

        return [
            (name, member.name if isinstance(member, Enum) else member)
            for name, member in choices
        ]

    @model_validator(mode="after")
    def _rehydrate_members(self) -> EnumNode:
        """After JSON/YAML load, ``value`` / ``default`` / ``choices[i][1]`` may
        be raw strings or numbers. Look up the Enum class and convert back.

        This runs on every validation including initial construction, but
        Enum members short-circuit.
        """
        enum_cls = self._lookup_enum_class()
        if enum_cls is None:
            # If the class can't be resolved (e.g., the module isn't
            # imported), skip rehydration and let downstream code see
            # raw strings. validate_value will catch this.
            return self

        return self._rehydrate_members_with_enum_class(enum_cls)

    def _rehydrate_members_with_enum_class(self, enum_cls: Any) -> EnumNode:
        from enum import Enum

        def to_member(v: Any) -> Any:
            if isinstance(v, Enum):
                return v
            if isinstance(v, str):
                try:
                    return enum_cls[v]
                except KeyError:
                    pass
            try:
                return enum_cls(v)
            except (TypeError, ValueError):
                return v

        self.value = to_member(self.value)
        self.default = to_member(self.default)
        new_choices: list[tuple[str, Any]] = []
        for name, member in self.choices:
            new_choices.append((name, to_member(member)))
        self.choices = new_choices
        return self

    def _lookup_enum_class(self) -> Any:
        """Resolve ``enum_class_name`` (e.g. ``mymodule.Color``) via
        sys.modules. Returns the class, or None if not importable."""
        import sys
        from enum import Enum

        parts = self.enum_class_name.rsplit(".", 1)
        if len(parts) != 2:
            return None
        module_name, class_name = parts
        module = sys.modules.get(module_name)
        if module is None:
            return None
        cls = getattr(module, class_name, None)
        if cls is None or not (isinstance(cls, type) and issubclass(cls, Enum)):
            return None
        return cls

    def to_python(self) -> Any:
        return self.value

    def validate_value(self, value: Any) -> tuple[str, ...]:
        from enum import Enum

        if value is None:
            return () if not self.required else ("value is required",)
        short_name = self.enum_class_name.rsplit(".", 1)[-1]
        if not isinstance(value, Enum):
            return (f"{value!r} is not a {short_name} member",)
        enum_cls = self._lookup_enum_class()
        if enum_cls is not None and not isinstance(value, enum_cls):
            return (f"{value!r} is not a {short_name} member",)
        if enum_cls is None:
            choice_classes = {
                type(member)
                for _, member in self.choices
                if isinstance(member, Enum)
            }
            if choice_classes and type(value) not in choice_classes:
                return (f"{value!r} is not a {short_name} member",)
        # Compare by name to avoid identity drift across imports.
        if value.name not in [name for name, _ in self.choices]:
            return (f"{value!r} is not a {short_name} member",)
        return ()


class LiteralNode(FormNode):
    """Holds a value drawn from a closed list defined by ``Literal[...]``.

    Literal values are always JSON-friendly primitives (str / int / bool /
    None / Enum members), so no special serializer is needed — Pydantic's
    default JSON encoding round-trips them correctly.
    """

    kind: Literal["literal"] = "literal"
    value: Any = None
    default: Any = None
    choices: list[Any] = []

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    def rehydrate_choices_from_annotation(self, annotation: Any) -> None:
        if get_origin(annotation) is not Literal:
            return
        choices = list(get_args(annotation))

        def to_choice(value: Any) -> Any:
            if value in choices:
                return value
            from enum import Enum

            for choice in choices:
                if isinstance(choice, Enum) and (
                    value == choice.value or value == choice.name
                ):
                    return choice
            return value

        self.value = to_choice(self.value)
        self.default = to_choice(self.default)
        self.choices = choices

    def to_python(self) -> Any:
        return self.value

    def validate_value(self, value: Any) -> tuple[str, ...]:
        # If None is a declared choice, treat it like any other member.
        if value is None and None not in self.choices:
            return () if not self.required else ("value is required",)
        if value not in self.choices:
            return (f"{value!r} not in choices {self.choices!r}",)
        return ()


class SequenceNode(FormNode):
    """Container for list / set / tuple values.

    ``origin`` selects the Python container used by ``to_python``.
    ``item_type_name`` is the FQ name of the (homogeneous) item annotation,
    used by ``FormTree.add_item`` to build a fresh child via the registry.
    For fixed-length heterogeneous tuples (``origin="tuple_fixed"``),
    ``slot_type_names`` carries one FQ name per slot.
    """

    kind: Literal["sequence"] = "sequence"
    origin: Literal["list", "set", "tuple", "tuple_fixed"]
    items: "list[AnyNode]" = []
    item_type_name: str | None = None
    slot_type_names: list[str] | None = None
    item_annotation: Any | None = Field(default=None, exclude=True, repr=False)
    slot_annotations: list[Any] | None = Field(default=None, exclude=True, repr=False)
    min_length: int | None = None
    max_length: int | None = None
    value_provided: bool = False
    # Optional containers defaulting to None keep their display items
    # separate from their submitted value until the user edits them.
    omitted: bool = False

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    def to_python(self) -> Any:
        if self.emit_null or (self.omitted and not self.required):
            return None
        values = [it.to_python() for it in self.items]
        if self.origin == "list":
            return values
        if self.origin == "set":
            return set(values)
        # For fixed-length heterogeneous tuples: if every slot is None
        # and no tuple/default value was provided, return None so GroupNode
        # can omit the key and let Pydantic report missing/defaulted fields.
        if (
            self.origin == "tuple_fixed"
            and not self.value_provided
            and all(v is None for v in values)
        ):
            return None
        return tuple(values)  # both "tuple" and "tuple_fixed"

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if not isinstance(value, (list, tuple, set, frozenset, deque)):
            return (
                "expected list/tuple/set/deque for sequence value, got "
                f"{type(value).__name__}",
            )
        return ()


class MappingNode(FormNode):
    """Container for ``dict[K, V]`` values.

    ``entries`` preserves insertion order; each entry is a (key_node,
    value_node) pair built from the corresponding annotations.
    """

    kind: Literal["mapping"] = "mapping"
    entries: "list[tuple[AnyNode, AnyNode]]" = []
    key_type_name: str
    value_type_name: str
    key_annotation: Any | None = Field(default=None, exclude=True, repr=False)
    value_annotation: Any | None = Field(default=None, exclude=True, repr=False)
    min_length: int | None = None
    max_length: int | None = None
    # Optional containers defaulting to None keep their display entries
    # separate from their submitted value until the user edits them.
    omitted: bool = False

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    def to_python(self) -> dict[Any, Any] | None:
        if self.emit_null or (self.omitted and not self.required):
            return None
        return {k.to_python(): v.to_python() for k, v in self.entries}

    def validate_value(self, value: Any) -> tuple[str, ...]:
        if not isinstance(value, dict):
            return (f"expected dict for mapping value, got {type(value).__name__}",)
        return ()


class UnionNode(FormNode):
    """Holds a value that could be one of several types.

    The user picks a variant; the node's ``selected`` carries the chosen
    variant's child node. ``variant_type_names`` records all candidate
    types for ``select_variant`` to rebuild on switch.
    """

    kind: Literal["union"] = "union"
    variant_type_names: list[str]
    variant_annotations: list[Any] | None = Field(default=None, exclude=True, repr=False)
    selected_index: int | None = None
    selected: "AnyNode | None" = None

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    def to_python(self) -> Any:
        if self.selected is None:
            return None
        return self.selected.to_python()

    def validate_value(self, value: Any) -> tuple[str, ...]:
        # Per-leaf validation happens on the inner node; the union itself
        # accepts any value the user is staging.
        return ()


class GroupNode(FormNode):
    """Represents a nested Pydantic BaseModel with a list of child nodes."""

    kind: Literal["group"] = "group"
    schema_class: type[BaseModel]
    fields: "list[AnyNode]"  # forward ref; rebuilt at module bottom
    extra_values: dict[str, Any] = Field(default_factory=dict)
    # An ``Optional[Model]`` field defaulting to None starts *omitted*:
    # children carry their schema defaults for display, but ``to_python``
    # resolves the whole group to None until the user activates it by
    # editing any descendant (``FormTree.set_value`` clears the flag on
    # every group it walks through). Without this, an untouched optional
    # nested model materializes as a fully-defaulted instance on submit
    # instead of round-tripping None.
    omitted: bool = False

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    @field_serializer("schema_class", when_used="json")
    def serialize_schema_class(self, value: type[BaseModel]) -> str:
        """Serialize schema_class to a fully qualified name for JSON."""
        return _schema_class_lookup_key(value)

    @field_validator("schema_class", mode="before")
    @classmethod
    def _deserialize_schema_class(cls, v: Any, info: ValidationInfo) -> Any:
        """If ``v`` is a serialized string (`module.ClassName`), look up the
        class from ``sys.modules``. Raise ValueError with diagnostic info on
        failure so debugging draft-load problems is easier."""
        if not isinstance(v, str):
            return v  # already a class object — no change needed
        lookup = (
            info.context.get(SCHEMA_CLASS_LOOKUP_CONTEXT_KEY)
            if info.context is not None
            else None
        )
        if isinstance(lookup, dict):
            found = lookup.get(v)
            if found is not None:
                return found
        if "." not in v:
            msg = (
                f"Cannot deserialize schema_class from {v!r}: expected the "
                f"'module.ClassName' format produced by the field_serializer."
            )
            raise ValueError(msg)
        try:
            resolved = _resolve_qualified_name(v)
        except ValueError as exc:
            msg = (
                f"Cannot deserialize schema_class {v!r}: {exc}. Ensure the module "
                "is imported before loading the snapshot/draft."
            )
            raise ValueError(msg) from exc
        if not (isinstance(resolved, type) and issubclass(resolved, BaseModel)):
            msg = (
                f"Cannot deserialize schema_class {v!r}: resolved to "
                f"{type(resolved).__name__}, not a BaseModel class."
            )
            raise ValueError(msg)
        return resolved

    def find(self, name: str) -> AnyNode | None:
        """Find a child node by name, or None if not found."""
        for f in self.fields:
            if f.name == name:
                return f
        return None

    def to_python(self) -> Any:
        """Collect child values into a dict keyed by child names.

        Filters by *omitting the key from the returned dict* whenever a
        child's ``to_python()`` returns ``None`` — which causes Pydantic to
        apply the field's schema default.

        An all-None nested *required* ``GroupNode`` returns ``{}``: the
        empty dict stays in the parent so Pydantic reports the nested
        model's missing required leaves with precise dotted locations.
        An all-None *optional* group returns ``None`` instead — the
        parent omits the key and the field's default (``None``) applies.
        Keeping ``{}`` there used to manufacture validation errors for
        ``Optional[Model]`` fields the user never touched, making fresh
        trees of such schemas unsaveable.

        An *omitted* group short-circuits to ``None`` regardless of its
        children: their pre-filled schema defaults are presentation only
        until the user activates the group (see ``GroupNode.omitted``).
        The parent decides whether that ``None`` means "omit the key"
        or "write explicit null" from ``emit_null``.
        """
        if self.emit_null:
            return None
        if self.omitted:
            return None
        if getattr(self.schema_class, "__pydantic_root_model__", False):
            root = self.find("root")
            return None if root is None else root.to_python()
        out: dict[Any, Any] = {}
        for f in self.fields:
            v = f.to_python()
            if v is None:
                if f.emit_null:
                    field_info = self.schema_class.model_fields.get(f.name)
                    _set_validation_input_path(
                        out,
                        _field_validation_input_path(f.name, field_info),
                        None,
                    )
                continue
            field_info = self.schema_class.model_fields.get(f.name)
            _set_validation_input_path(
                out,
                _field_validation_input_path(f.name, field_info),
                v,
            )
        for key, value in self.extra_values.items():
            if key not in out:
                out[key] = value
        if not out and not self.required:
            return None
        return out


class AnyValueNode(FormNode):
    """Holds a value of unconstrained type (``typing.Any``).

    Pydantic accepts ``Any`` as an "anything goes" escape hatch — this
    node carries the value as-is plus a ``mode`` discriminator that
    indicates the value's runtime shape (``str`` / ``int`` / ``float`` /
    ``bool`` / ``list`` / ``dict`` / ``null``). Renderers use ``mode``
    to pick a widget; tree-side validation stays permissive so the
    underlying ``Any`` semantics are not narrowed by the form.

    Round-trip is direct: ``to_python`` returns ``value`` unchanged
    and ``model_validate`` accepts it back because ``Any`` does no
    validation. JSON snapshots round-trip primitives losslessly; non-
    JSON-native types (tuple, set, custom objects) collapse to their
    JSON form on reload, which matches what ``Any`` can guarantee.

    ``validate_assignment=True`` plus the ``_sync_mode`` model
    validator keeps ``mode`` consistent with ``value`` after every
    ``tree.set_value`` mutation — so renderers always pick the right
    widget without the caller having to set ``mode`` manually.
    """

    kind: Literal["any"] = "any"
    mode: AnyValueMode = "null"
    value: Any = None

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    @model_validator(mode="after")
    def _sync_mode(self) -> AnyValueNode:
        inferred = AnyValueNode.infer_mode(self.value)
        if self.mode != inferred:
            object.__setattr__(self, "mode", inferred)
        return self

    @field_serializer("value", when_used="json")
    def _serialize_json_value(
        self,
        value: Any,
        info: FieldSerializationInfo,
    ) -> Any:
        if (
            isinstance(info.context, Mapping)
            and info.context.get(ANY_SNAPSHOT_CONTEXT_KEY) is True
        ):
            return _serialize_any_snapshot_value(value)
        try:
            return _json_safe_any_value(value)
        except ValueError as exc:
            if (
                isinstance(info.context, Mapping)
                and info.context.get(ANY_JSON_DISPLAY_CONTEXT_KEY) is True
                and _is_duplicate_json_key_error(exc)
            ):
                return str(value)
            raise

    @model_validator(mode="before")
    @classmethod
    def _decode_snapshot_value(cls, data: Any, info: ValidationInfo) -> Any:
        if not isinstance(data, dict):
            return data
        if not (
            isinstance(info.context, Mapping)
            and info.context.get(ANY_SNAPSHOT_CONTEXT_KEY) is True
        ):
            return data
        decoded, changed = _maybe_decode_any_snapshot_value(data.get("value"))
        if changed:
            return {**data, "value": decoded}
        return data

    def validate_value(self, value: Any) -> tuple[str, ...]:
        # ``typing.Any`` accepts every value, including None — tree-level
        # validation imposes nothing. ``required`` carries through from
        # the field annotation but does not gate values here.
        return ()

    def to_python(self) -> Any:
        return self.value

    @staticmethod
    def infer_mode(value: Any) -> AnyValueMode:
        """Map ``value``'s runtime type to one of the seven modes.

        ``bool`` is checked before ``int`` because ``bool`` is an int
        subclass in Python and the order would otherwise mis-classify
        every boolean as int.
        """
        if value is None:
            return "null"
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, int):
            return "int"
        if isinstance(value, float):
            return "float"
        if isinstance(value, str):
            return "str"
        if isinstance(value, list):
            return "list"
        if isinstance(value, dict):
            return "dict"
        # tuple / set / custom objects collapse to ``str`` mode so the
        # form has *some* representation — round-trip uses ``value``
        # directly so the original object survives in memory.
        return "str"


# Discriminated union — every concrete node type uses ``kind`` as discriminator.
AnyNode = Annotated[
    StringNode
    | IntNode
    | FloatNode
    | BoolNode
    | DecimalNode
    | DatetimeNode
    | DateNode
    | TimeNode
    | TimedeltaNode
    | IpAddressNode
    | IpNetworkNode
    | UrlNode
    | EmailNode
    | PathNode
    | UuidNode
    | SecretNode
    | PatternNode
    | BytesNode
    | EnumNode
    | LiteralNode
    | SequenceNode
    | MappingNode
    | UnionNode
    | GroupNode
    | AnyValueNode,
    Discriminator("kind"),
]


# Resolve the forward references inside GroupNode.fields, SequenceNode.items,
# MappingNode.entries, and UnionNode.selected.
GroupNode.model_rebuild()
SequenceNode.model_rebuild()
MappingNode.model_rebuild()
UnionNode.model_rebuild()


def _leaf_none_counts_as_missing(node: Any, *, none_is_absent: bool = True) -> bool:
    if not getattr(node, "required", False):
        return False
    if not hasattr(node, "value") or node.value is not None:
        return False
    if getattr(node, "emit_null", False) and getattr(node, "nullable", False):
        return False
    if none_is_absent:
        return True
    return bool(_validate_value_against_node(node, None))


def _collect_missing_required(
    node: Any,
    base: str,
    out: list[str],
    *,
    none_is_absent: bool = True,
) -> None:
    """Preorder walk collecting required-and-unset leaf paths."""

    def join(segment: Any) -> str:
        return f"{base}.{segment}" if base else str(segment)

    kind = getattr(node, "kind", None)
    if kind == "group":
        if node.emit_null and node.nullable:
            return
        if node.omitted:
            if node.required and (none_is_absent or not node.nullable):
                out.append(base)
            return
        if none_is_absent and base and node.required and node.to_python() is None:
            out.append(base)
            return
        # An untouched optional group resolves to None (field default) —
        # its required children only become real validation gaps once
        # the subtree holds any value. Mirrors GroupNode.to_python.
        if not node.required and node.to_python() is None:
            return
        child_none_is_absent = not getattr(
            node.schema_class,
            "__pydantic_root_model__",
            False,
        )
        for child in node.fields:
            _collect_missing_required(
                child,
                join(child.name),
                out,
                none_is_absent=child_none_is_absent,
            )
        return
    if kind == "sequence":
        value = node.to_python()
        if value is None:
            if node.required and not (node.nullable and node.emit_null):
                out.append(base)
            return
        for idx, item in enumerate(node.items):
            _collect_missing_required(
                item,
                join(idx),
                out,
                none_is_absent=False,
            )
        return
    if kind == "mapping":
        value = node.to_python()
        if value is None:
            if node.required and not (node.nullable and node.emit_null):
                out.append(base)
            return
        for idx, (_key, value) in enumerate(node.entries):
            _collect_missing_required(
                value,
                join(idx),
                out,
                none_is_absent=False,
            )
        return
    if kind == "union":
        if node.selected is not None:
            _collect_missing_required(
                node.selected,
                base,
                out,
                none_is_absent=none_is_absent and not node.emit_null,
            )
        elif node.required and not (
            node.nullable and (node.emit_null or not none_is_absent)
        ):
            out.append(base)
        return
    if _leaf_none_counts_as_missing(node, none_is_absent=none_is_absent):
        out.append(base)


def _collect_mapping_key_validation_errors(
    node: Any,
    base: str,
    errors: list[str],
    paths: list[str],
) -> None:
    if isinstance(node, GroupNode):
        if node.emit_null or (node.omitted and not node.required):
            return
        for child in node.fields:
            _collect_mapping_key_validation_errors(
                child,
                _join_validation_path(base, child.name),
                errors,
                paths,
            )
        return
    if isinstance(node, SequenceNode):
        if node.emit_null or (node.omitted and not node.required):
            return
        for index, item in enumerate(node.items):
            _collect_mapping_key_validation_errors(
                item,
                _join_validation_path(base, index),
                errors,
                paths,
            )
        return
    if isinstance(node, MappingNode):
        if node.emit_null or (node.omitted and not node.required):
            return
        seen: list[Any] = []
        for index, (key_node, value_node) in enumerate(node.entries):
            key = key_node.to_python()
            try:
                hash(key)
            except TypeError:
                errors.append(f"{base}: mapping key {key!r} is not hashable")
                paths.append(base)
                continue
            try:
                duplicate = any(existing == key for existing in seen)
            except Exception as exc:
                errors.append(f"{base}: could not compare mapping key {key!r}: {exc}")
                paths.append(base)
                continue
            if duplicate:
                errors.append(f"{base}: duplicate key {key!r}")
                paths.append(base)
                continue
            seen.append(key)
            _collect_mapping_key_validation_errors(
                key_node,
                _join_validation_path(base, "key"),
                errors,
                paths,
            )
            _collect_mapping_key_validation_errors(
                value_node,
                _join_validation_path(base, index),
                errors,
                paths,
            )
        return
    if isinstance(node, UnionNode) and node.selected is not None:
        _collect_mapping_key_validation_errors(node.selected, base, errors, paths)


def _join_validation_path(base: str, segment: Any) -> str:
    if not base:
        return str(segment)
    return f"{base}.{segment}"


def _validation_loc_to_form_path(root: Any, loc: Sequence[Any]) -> str:
    segments = tuple(loc)
    if getattr(root.schema_class, "__pydantic_root_model__", False):
        root_child = root.find("root")
        if not segments:
            return "root"
        if segments == ("root",):
            return "root"
        if segments and segments[0] == "root":
            if root_child is None:
                return _join_loc_segments(segments)
            child_segments = _validation_loc_segments_to_form_segments(
                root_child,
                segments[1:],
            )
            if child_segments is not None:
                return _join_loc_segments(("root", *child_segments))
        elif root_child is not None:
            child_segments = _validation_loc_segments_to_form_segments(
                root_child,
                segments,
            )
            if child_segments is not None:
                return _join_loc_segments(("root", *child_segments))

    mapped = _validation_loc_segments_to_form_segments(root, segments)
    if mapped is None:
        return _join_loc_segments(segments)
    return _join_loc_segments(mapped)


def _validation_loc_segments_to_form_segments(
    node: Any,
    segments: tuple[Any, ...],
) -> tuple[Any, ...] | None:
    kind = getattr(node, "kind", None)
    if kind == "group":
        if not segments:
            return None
        fields = getattr(node.schema_class, "model_fields", {})
        for child in getattr(node, "fields", ()):
            field_info = fields.get(child.name)
            input_paths = _field_validation_input_paths_for_node(
                child,
                child.name,
                field_info,
                default_to_all=True,
            )
            for input_path in sorted(input_paths, key=len, reverse=True):
                if not _loc_starts_with_input_path(segments, input_path):
                    continue
                rest = segments[len(input_path) :]
                if not rest:
                    return (child.name,)
                child_segments = _validation_loc_segments_to_form_segments(child, rest)
                return (
                    child.name,
                    *(child_segments if child_segments is not None else rest),
                )
        return None
    if kind == "sequence":
        if not segments:
            return None
        first = segments[0]
        if not _loc_segment_is_index(first):
            return segments
        index = int(first)
        children = getattr(node, "items", ())
        if index >= len(children):
            return segments
        rest = segments[1:]
        if not rest:
            return (str(index),)
        child_segments = _validation_loc_segments_to_form_segments(children[index], rest)
        return (str(index), *(child_segments if child_segments is not None else rest))
    if kind == "mapping":
        if not segments:
            return None
        first = segments[0]
        entries = cast("Sequence[tuple[Any, Any]]", getattr(node, "entries", ()))
        matched: tuple[int, Any, Any] | None = None
        for index, (key_node, value_node) in enumerate(entries):
            if _mapping_key_matches_loc_segment(key_node, first):
                matched = (index, key_node, value_node)
                break
        if matched is None:
            for index, (key_node, value_node) in enumerate(entries):
                if str(index) == str(first):
                    matched = (index, key_node, value_node)
                    break
        if matched is None:
            return segments
        index, key_node, value_node = matched
        rest = segments[1:]
        index_segment = str(index)
        if not rest:
            return (index_segment,)
        if rest[0] == "[key]":
            key_rest = rest[1:]
            if not key_rest:
                return (index_segment, "key")
            child_segments = _validation_loc_segments_to_form_segments(
                key_node,
                key_rest,
            )
            return (
                index_segment,
                "key",
                *(child_segments if child_segments is not None else key_rest),
            )
        child_segments = _validation_loc_segments_to_form_segments(
            value_node,
            rest,
        )
        return (
            index_segment,
            *(child_segments if child_segments is not None else rest),
        )
    if kind == "union":
        selected = getattr(node, "selected", None)
        if selected is None:
            return segments if segments else None
        return _validation_loc_segments_to_form_segments(selected, segments)
    return segments if segments else ()


def _loc_starts_with_input_path(
    segments: tuple[Any, ...],
    input_path: tuple[str | int, ...],
) -> bool:
    if len(input_path) > len(segments):
        return False
    return all(
        str(expected) == str(actual)
        for expected, actual in zip(input_path, segments, strict=False)
    )


def _loc_segment_is_index(segment: Any) -> bool:
    if isinstance(segment, int):
        return segment >= 0
    return isinstance(segment, str) and segment.isdigit()


def _mapping_key_matches_loc_segment(key_node: Any, segment: Any) -> bool:
    try:
        return str(key_node.to_python()) == str(segment)
    except Exception:
        return False


def _join_loc_segments(segments: Sequence[Any]) -> str:
    return ".".join(str(segment) for segment in segments)


def _field_output_key(field_name: str, field_info: Any, *, by_alias: bool) -> str:
    if not by_alias:
        return field_name
    serialization_alias = getattr(field_info, "serialization_alias", None)
    if isinstance(serialization_alias, str) and serialization_alias:
        return serialization_alias
    alias = getattr(field_info, "alias", None)
    if isinstance(alias, str) and alias:
        return alias
    return field_name


def _field_excluded(field_info: Any) -> bool:
    return bool(getattr(field_info, "exclude", False))


def _field_excluded_for_value(field_info: Any, value: Any) -> bool:
    if _field_excluded(field_info):
        return True
    exclude_if = getattr(field_info, "exclude_if", None)
    return bool(exclude_if(value)) if callable(exclude_if) else False


def _field_validation_input_path(field_name: str, field_info: Any | None) -> tuple[str | int, ...]:
    return _field_validation_input_paths(field_name, field_info)[0]


def _field_validation_input_paths(
    field_name: str,
    field_info: Any | None,
) -> tuple[tuple[str | int, ...], ...]:
    if field_info is None:
        return ((field_name,),)
    validation_alias = getattr(field_info, "validation_alias", None)
    if isinstance(validation_alias, str):
        return ((validation_alias,),)
    if isinstance(validation_alias, AliasPath):
        return (tuple(validation_alias.path),)
    if isinstance(validation_alias, AliasChoices):
        paths: list[tuple[str | int, ...]] = []
        for choice in validation_alias.choices:
            if isinstance(choice, str):
                paths.append((choice,))
            elif isinstance(choice, AliasPath):
                paths.append(tuple(choice.path))
        if paths:
            return tuple(dict.fromkeys(paths))
    alias = getattr(field_info, "alias", None)
    if isinstance(alias, str) and alias:
        return ((alias,),)
    return ((field_name,),)


def _field_validation_input_paths_for_node(
    node: Any,
    field_name: str,
    field_info: Any | None,
    *,
    default_to_all: bool,
) -> tuple[tuple[str | int, ...], ...]:
    paths = _field_validation_input_paths(field_name, field_info)
    origin = getattr(node, "validation_input_path", None)
    if origin is not None:
        origin_path = tuple(origin)
        if origin_path in paths:
            return (origin_path,)
    return paths if default_to_all else paths[:1]


def _container_for_input_path_segment(segment: str | int) -> dict[Any, Any] | list[Any]:
    return [] if isinstance(segment, int) else {}


def _container_matches_input_path_segment(value: Any, segment: str | int) -> bool:
    if isinstance(segment, int):
        return isinstance(value, list)
    return isinstance(value, dict)


def _merge_validation_input_value(value: Any, existing: Any) -> Any:
    if isinstance(value, dict) and isinstance(existing, dict):
        merged = dict(value)
        for key, existing_child in existing.items():
            if key in merged:
                merged[key] = _merge_validation_input_value(
                    merged[key],
                    existing_child,
                )
            else:
                merged[key] = existing_child
        return merged
    if isinstance(value, list) and isinstance(existing, list):
        merged = list(value)
        for index, existing_child in enumerate(existing):
            if index < len(merged):
                merged[index] = _merge_validation_input_value(
                    merged[index],
                    existing_child,
                )
            else:
                merged.append(existing_child)
        return merged
    return existing


def _set_validation_input_path(
    out: dict[Any, Any],
    path: tuple[str | int, ...],
    value: Any,
) -> None:
    current: dict[Any, Any] | list[Any] = out
    for index, segment in enumerate(path):
        is_last = index == len(path) - 1
        if isinstance(current, list):
            if not isinstance(segment, int) or segment < 0:
                msg = f"cannot assign validation alias path segment {segment!r}"
                raise ValueError(msg)
            while len(current) <= segment:
                current.append(None)
            if is_last:
                current[segment] = (
                    _merge_validation_input_value(value, current[segment])
                    if current[segment] is not None
                    else value
                )
                return
            next_segment = path[index + 1]
            child = current[segment]
            if not _container_matches_input_path_segment(child, next_segment):
                child = _container_for_input_path_segment(next_segment)
                current[segment] = child
            current = cast("dict[Any, Any] | list[Any]", child)
            continue
        if is_last:
            current[segment] = (
                _merge_validation_input_value(value, current[segment])
                if segment in current
                else value
            )
            return
        next_segment = path[index + 1]
        child = current.get(segment)
        if not _container_matches_input_path_segment(child, next_segment):
            child = _container_for_input_path_segment(next_segment)
            current[segment] = child
        current = cast("dict[Any, Any] | list[Any]", child)


def _validation_path_startswith(
    path: tuple[Any, ...],
    prefix: tuple[Any, ...],
) -> bool:
    return len(path) >= len(prefix) and path[: len(prefix)] == prefix


def _value_at_validation_input_path(
    value: Any,
    path: tuple[Any, ...],
) -> tuple[bool, Any]:
    current = value
    for segment in path:
        if isinstance(current, Mapping):
            if segment not in current:
                return False, None
            current = current[segment]
            continue
        if (
            isinstance(current, Sequence)
            and not isinstance(current, str | bytes | bytearray)
            and isinstance(segment, int)
        ):
            if segment < 0 or segment >= len(current):
                return False, None
            current = current[segment]
            continue
        return False, None
    return True, current


def _validation_input_paths_to_node(
    node: Any,
    target: Any,
) -> tuple[tuple[Any, ...], ...]:
    if node is target:
        return ((),)
    if isinstance(node, GroupNode):
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            child_paths = _validation_input_paths_to_node(child, target)
            if child_paths:
                return tuple(
                    (*field_path, *child_path)
                    for field_path in _field_validation_input_paths_for_node(
                        child,
                        child.name,
                        field_info,
                        default_to_all=False,
                    )
                    for child_path in child_paths
                )
        return ()
    if isinstance(node, SequenceNode):
        for index, item in enumerate(node.items):
            child_paths = _validation_input_paths_to_node(item, target)
            if child_paths:
                return tuple((index, *child_path) for child_path in child_paths)
        return ()
    if isinstance(node, MappingNode):
        for key_node, value_node in node.entries:
            child_paths = _validation_input_paths_to_node(value_node, target)
            if child_paths:
                return tuple(
                    (key_node.to_python(), *child_path)
                    for child_path in child_paths
                )
        return ()
    if isinstance(node, UnionNode) and node.selected is not None:
        return _validation_input_paths_to_node(node.selected, target)
    return ()


def _missing_alias_path_should_sync(
    child_paths: tuple[tuple[str | int, ...], ...],
    source_path: tuple[Any, ...],
) -> bool:
    return all(
        _validation_path_startswith(child_path, source_path)
        for child_path in child_paths
    )


def _append_alias_path_sync_action(
    actions: list[tuple[Any, Any, tuple[str | int, ...] | None]],
    node: Any,
    value: Any,
    source_node: Any,
    origin_path: tuple[str | int, ...] | None = None,
) -> None:
    if node is source_node or not hasattr(node, "value"):
        return
    actions.append((node, value, origin_path))


def _collect_alias_path_descendant_sync_actions(
    actions: list[tuple[Any, Any, tuple[str | int, ...] | None]],
    node: Any,
    path: tuple[Any, ...],
    value: Any,
    source_node: Any,
) -> None:
    if not path:
        _append_alias_path_sync_action(actions, node, value, source_node)
        return
    segment = path[0]
    tail = path[1:]
    if isinstance(node, GroupNode):
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            child_paths = _field_validation_input_paths_for_node(
                child,
                child.name,
                field_info,
                default_to_all=True,
            )
            for child_path in child_paths:
                if _validation_path_startswith(path, child_path):
                    _collect_alias_path_descendant_sync_actions(
                        actions,
                        child,
                        path[len(child_path) :],
                        value,
                        source_node,
                    )
                elif _validation_path_startswith(child_path, path):
                    found, child_value = _value_at_validation_input_path(
                        value,
                        child_path[len(path) :],
                    )
                    if found or _missing_alias_path_should_sync(child_paths, path):
                        _append_alias_path_sync_action(
                            actions,
                            child,
                            child_value if found else None,
                            source_node,
                            child_path,
                        )
        return
    if isinstance(node, SequenceNode) and isinstance(segment, int):
        if 0 <= segment < len(node.items):
            _collect_alias_path_descendant_sync_actions(
                actions,
                node.items[segment],
                tail,
                value,
                source_node,
            )
        return
    if isinstance(node, MappingNode):
        for key_node, value_node in node.entries:
            if _input_path_segment_matches_seed_key(segment, key_node.to_python()):
                _collect_alias_path_descendant_sync_actions(
                    actions,
                    value_node,
                    tail,
                    value,
                    source_node,
                )
                return
        return
    if isinstance(node, UnionNode) and node.selected is not None:
        _collect_alias_path_descendant_sync_actions(
            actions,
            node.selected,
            path,
            value,
            source_node,
        )


def _alias_path_sync_actions(
    groups: list[GroupNode],
    source_node: Any,
    source_value: Any,
) -> list[tuple[Any, Any, tuple[str | int, ...] | None]]:
    actions: list[tuple[Any, Any, tuple[str | int, ...] | None]] = []
    for group in groups:
        for source_path in _validation_input_paths_to_node(group, source_node):
            for child in group.fields:
                field_info = group.schema_class.model_fields.get(child.name)
                child_paths = _field_validation_input_paths_for_node(
                    child,
                    child.name,
                    field_info,
                    default_to_all=True,
                )
                for child_path in child_paths:
                    if child_path == source_path:
                        _append_alias_path_sync_action(
                            actions,
                            child,
                            source_value,
                            source_node,
                            child_path,
                        )
                    elif _validation_path_startswith(source_path, child_path):
                        _collect_alias_path_descendant_sync_actions(
                            actions,
                            child,
                            source_path[len(child_path) :],
                            source_value,
                            source_node,
                        )
                    elif _validation_path_startswith(child_path, source_path):
                        found, child_value = _value_at_validation_input_path(
                            source_value,
                            child_path[len(source_path) :],
                        )
                        if found or _missing_alias_path_should_sync(
                            child_paths,
                            source_path,
                        ):
                            _append_alias_path_sync_action(
                                actions,
                                child,
                                child_value if found else None,
                                source_node,
                                child_path,
                            )
    return actions


def _validate_alias_path_sync_actions(
    actions: list[tuple[Any, Any, tuple[str | int, ...] | None]],
) -> list[str]:
    for node, value, _origin_path in actions:
        errors = _validate_value_against_node(node, value)
        if errors:
            return errors
    return []


def _apply_alias_path_sync_actions(
    actions: list[tuple[Any, Any, tuple[str | int, ...] | None]],
) -> None:
    for node, value, origin_path in actions:
        node.value = value
        if origin_path is not None and hasattr(node, "validation_input_path"):
            node.validation_input_path = origin_path
        if hasattr(node, "nullable"):
            node.emit_null = value is None and node.nullable
        if hasattr(node, "error"):
            node.error = None


def _key_present(data: dict[Any, Any], key: Any) -> Any:
    with contextlib.suppress(TypeError):
        if key in data:
            return key
    return _MISSING_KEY


def _utf8_decoded_bytes_key(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        with contextlib.suppress(UnicodeDecodeError):
            return bytes(value).decode()
    return _MISSING_KEY


def _reject_duplicate_mapping_json_keys(node: MappingNode) -> None:
    seen: set[str] = set()
    for key_node, _value_node in node.entries:
        json_key = _json_safe_mapping_node_key(key_node)
        if json_key in seen:
            msg = f"duplicate JSON key {json_key!r} after mapping key normalization"
            raise ValueError(msg)
        seen.add(json_key)


def _json_safe_mapping_node_key(key_node: Any) -> str:
    if (
        isinstance(key_node, SecretNode)
        and key_node.validation_field_info is None
    ):
        return _json_safe_any_key(_plain_secret_output_value(key_node, mask=False))
    return _json_safe_any_key(key_node.to_python())


def _validation_error_messages(exc: Exception) -> list[str]:
    errors = getattr(exc, "errors", None)
    if callable(errors):
        raw_errors = cast("list[dict[str, Any]]", errors())
        messages = [
            str(err.get("msg", err))
            for err in raw_errors
            if isinstance(err, dict)
        ]
        if messages:
            return messages
    return [str(exc)]


def _validation_error_messages_with_locations(exc: ValidationError) -> list[str]:
    messages: list[str] = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error.get("loc", ()))
        message = str(error.get("msg", error))
        messages.append(f"{loc}: {message}" if loc else message)
    return messages


def _transforming_field_info(annotation: Any, field_info: Any | None = None) -> Any | None:
    from pydantic_studio.types.transforms import has_transforming_validator

    if field_info is not None and has_transforming_validator(field_info):
        return field_info

    for candidate in _field_infos_from_runtime_annotation(annotation):
        if field_info is not None:
            candidate = type(field_info).merge_field_infos(field_info, candidate)
        if has_transforming_validator(candidate):
            return candidate
    return None


def _field_info_has_serializer_metadata(field_info: Any) -> bool:
    from pydantic import PlainSerializer, WrapSerializer

    serializer_types = (PlainSerializer, WrapSerializer)
    return any(
        isinstance(meta, serializer_types)
        for meta in getattr(field_info, "metadata", ())
    )


def _field_infos_from_runtime_annotation(annotation: Any) -> tuple[Any, ...]:
    from pydantic_studio.types.annotated import get_optional_inner
    from pydantic_studio.types.transforms import field_info_from_annotation

    field_infos = [field_info_from_annotation(annotation)]
    inner = get_optional_inner(annotation)
    if inner is not annotation:
        field_infos.append(field_info_from_annotation(inner))
    return tuple(field_infos)


def _serializing_field_info(annotation: Any, field_info: Any | None = None) -> Any | None:
    if field_info is not None and _field_info_has_serializer_metadata(field_info):
        return field_info

    for candidate in _field_infos_from_runtime_annotation(annotation):
        if field_info is not None:
            candidate = type(field_info).merge_field_infos(field_info, candidate)
        if _field_info_has_serializer_metadata(candidate):
            return candidate
    return None


def _schema_field_has_serializer(schema_class: type[BaseModel], field_name: str) -> bool:
    decorators = getattr(schema_class, "__pydantic_decorators__", None)
    serializers = getattr(decorators, "field_serializers", None)
    if not serializers:
        return False
    for decorator in serializers.values():
        info = getattr(decorator, "info", None)
        fields = getattr(info, "fields", ())
        if "*" in fields or field_name in fields:
            return True
    return False


def _schema_has_model_serializer(schema_class: type[BaseModel]) -> bool:
    decorators = getattr(schema_class, "__pydantic_decorators__", None)
    serializers = getattr(decorators, "model_serializers", None)
    return bool(serializers)


def _schema_has_pre_input_model_validator(schema_class: type[BaseModel]) -> bool:
    decorators = getattr(schema_class, "__pydantic_decorators__", None)
    validators = getattr(decorators, "model_validators", None)
    if not validators:
        return False
    return any(
        getattr(getattr(decorator, "info", None), "mode", None) in {"before", "wrap"}
        for decorator in validators.values()
    )


def _schema_field_has_validator(schema_class: type[BaseModel], field_name: str) -> bool:
    decorators = getattr(schema_class, "__pydantic_decorators__", None)
    validators = getattr(decorators, "field_validators", None)
    if not validators:
        return False
    for decorator in validators.values():
        info = getattr(decorator, "info", None)
        fields = getattr(info, "fields", ())
        if "*" in fields or field_name in fields:
            return True
    return False


def _model_core_schema_without_model_validators(
    schema_class: type[BaseModel],
) -> dict[str, Any] | None:
    schema = getattr(schema_class, "__pydantic_core_schema__", None)
    node = schema
    while isinstance(node, Mapping):
        if node.get("type") == "model":
            model_schema = copy.deepcopy(dict(node))
            # Recompile this as an isolated partial model schema; keeping the
            # original ref can make pydantic-core resolve the full model instead.
            model_schema.pop("ref", None)
            return model_schema
        node = node.get("schema")
    return None


def _field_validator_model_schema(
    schema_class: type[BaseModel],
    field_name: str,
) -> dict[str, Any] | None:
    model_schema = _model_core_schema_without_model_validators(schema_class)
    if model_schema is None:
        return None

    model_fields_schema = model_schema.get("schema")
    if not isinstance(model_fields_schema, dict):
        return None
    fields = model_fields_schema.get("fields")
    if not isinstance(fields, dict) or field_name not in fields:
        return None

    partial_fields: dict[str, Any] = {}
    for name, field_schema in fields.items():
        if name == field_name:
            partial_fields[name] = field_schema
            break
        partial_fields[name] = {
            "type": "model-field",
            "schema": {"type": "any"},
            "metadata": {},
        }
    model_fields_schema["fields"] = partial_fields
    return model_schema


def _field_validator_input_data(
    group: GroupNode,
    field_name: str,
    value: Any,
) -> dict[str, Any]:
    data: dict[str, Any] = {}
    schema_fields = group.schema_class.model_fields
    for child in group.fields:
        if child.name not in schema_fields:
            continue
        if child.name == field_name:
            data[field_name] = value
            break
        child_value = child.to_python()
        if child_value is not None or child.emit_null:
            data[child.name] = child_value
    if field_name not in data:
        data[field_name] = value
    return data


def _validate_model_field_validators_against_group(
    group: GroupNode,
    field_name: str,
    value: Any,
) -> list[str]:
    if not _schema_field_has_validator(group.schema_class, field_name):
        return []

    model_schema = _field_validator_model_schema(group.schema_class, field_name)
    if model_schema is None:
        return []
    try:
        validator = SchemaValidator(cast("CoreSchema", model_schema))
    except Exception:
        return []

    try:
        validator.validate_python(
            _field_validator_input_data(group, field_name, value),
            by_name=True,
        )
    except ValidationError as exc:
        return _validation_error_messages(exc)
    except Exception as exc:
        return [str(exc) or type(exc).__name__]
    return []


def _validate_model_field_validators_for_child(
    walked_groups: list[GroupNode],
    child: Any,
    value: Any,
) -> list[str]:
    if not walked_groups:
        return []
    owner = walked_groups[-1]
    field_name = getattr(child, "name", None)
    if not isinstance(field_name, str):
        return []
    if owner.find(field_name) is None:
        return []
    return _validate_model_field_validators_against_group(owner, field_name, value)


def _bytes_node_uses_schema_output(node: Any, annotation: Any | None = None) -> bool:
    if not isinstance(node, BytesNode):
        return False
    if node.validation_field_info is not None or node.serializer_field_info is not None:
        return True
    if annotation is None:
        return False
    from pydantic_studio.types.transforms import has_transforming_validator

    return any(
        has_transforming_validator(field_info)
        or _field_info_has_serializer_metadata(field_info)
        for field_info in _field_infos_from_runtime_annotation(annotation)
    )


def _attach_validation_field_info(
    node: Any,
    annotation: Any,
    field_info: Any | None = None,
) -> None:
    if hasattr(node, "validation_field_info"):
        node.validation_field_info = _transforming_field_info(annotation, field_info)


def _attach_serializer_field_info(
    node: Any,
    annotation: Any,
    field_info: Any | None = None,
) -> None:
    if hasattr(node, "serializer_field_info"):
        node.serializer_field_info = _serializing_field_info(annotation, field_info)


def _candidate_python_value(node: Any, value: Any) -> Any:
    if hasattr(node, "value") and hasattr(node, "model_copy"):
        return node.model_copy(update={"value": value}).to_python()
    return value


def _validate_transforming_python_value_against_node(
    node: Any,
    python_value: Any,
) -> list[str]:
    field_info = getattr(node, "validation_field_info", None)
    if field_info is None:
        return []

    from pydantic_studio.types.transforms import validate_existing

    try:
        validate_existing(field_info, python_value)
    except ValidationError as exc:
        return _validation_error_messages(exc)
    return []


def _validate_transforming_value_against_node(node: Any, value: Any) -> list[str]:
    return _validate_transforming_python_value_against_node(
        node,
        _candidate_python_value(node, value),
    )


def _validate_sequence_items_against_node(
    seq: SequenceNode,
    items: list[AnyNode],
) -> list[str]:
    uniqueness_errors = _validate_set_sequence_unique_items(seq, items)
    if uniqueness_errors:
        return uniqueness_errors
    candidate = seq.model_copy(
        update={"items": items, "omitted": False, "emit_null": False}
    )
    return _validate_transforming_python_value_against_node(seq, candidate.to_python())


def _validate_set_sequence_unique_items(
    seq: SequenceNode,
    items: list[AnyNode],
) -> list[str]:
    if seq.origin != "set":
        return []
    seen: list[Any] = []
    for item in items:
        value = item.to_python()
        try:
            hash(value)
        except TypeError:
            return [f"set item {value!r} is not hashable"]
        try:
            duplicate = any(existing == value for existing in seen)
        except Exception as exc:
            return [f"could not compare set item {value!r}: {exc}"]
        if duplicate:
            return [f"duplicate set item {value!r}"]
        seen.append(value)
    return []


def _validate_mapping_entries_against_node(
    mp: MappingNode,
    entries: list[tuple[AnyNode, AnyNode]],
) -> list[str]:
    key_errors = _validate_mapping_entry_python_keys(entries)
    if key_errors:
        return key_errors
    candidate = mp.model_copy(
        update={"entries": entries, "omitted": False, "emit_null": False}
    )
    return _validate_transforming_python_value_against_node(mp, candidate.to_python())


def _validate_mapping_entry_python_keys(
    entries: list[tuple[AnyNode, AnyNode]],
) -> list[str]:
    seen: list[Any] = []
    for key_node, _value_node in entries:
        key = key_node.to_python()
        try:
            hash(key)
        except TypeError:
            return [f"mapping key {key!r} is not hashable"]
        try:
            duplicate = any(existing == key for existing in seen)
        except Exception as exc:
            return [f"could not compare mapping key {key!r}: {exc}"]
        if duplicate:
            return [f"duplicate key {key!r}"]
        seen.append(key)
    return []


def _validate_union_selected_against_node(
    union: UnionNode,
    selected_index: int | None,
    selected: AnyNode | None,
) -> list[str]:
    candidate = union.model_copy(
        update={"selected_index": selected_index, "selected": selected}
    )
    return _validate_transforming_python_value_against_node(union, candidate.to_python())


def _validate_value_against_node(node: Any, value: Any) -> list[str]:
    validate_value = getattr(node, "validate_value", None)
    if callable(validate_value) and not (
        value is None and getattr(node, "nullable", False)
    ):
        errors = list(cast("tuple[str, ...]", validate_value(value)))
        if errors:
            return errors
    return _validate_transforming_value_against_node(node, value)


def _strip_optional_annotation(annotation: Any) -> Any:
    from pydantic_studio.types.annotated import (
        get_union_args,
        is_optional_type,
        strip_annotated,
    )

    annotation = strip_annotated(annotation)
    if is_optional_type(annotation):
        non_none = tuple(
            arg for arg in get_union_args(annotation) if arg is not type(None)
        )
        if len(non_none) == 1:
            return strip_annotated(non_none[0])
    return annotation


def _attach_runtime_annotations_to_group(group: GroupNode) -> None:
    for child in group.fields:
        field_info = group.schema_class.model_fields.get(child.name)
        if field_info is not None:
            _attach_runtime_annotations_to_node(child, field_info.annotation, field_info)


def _attach_runtime_annotations_to_node(
    node: Any,
    annotation: Any,
    field_info: Any | None = None,
) -> None:
    _attach_validation_field_info(node, annotation, field_info)
    _attach_serializer_field_info(node, annotation, field_info)
    if hasattr(node, "fallback_output_annotation"):
        node.fallback_output_annotation = _fallback_output_annotation(annotation)
    annotation = _strip_optional_annotation(annotation)
    if isinstance(node, EnumNode):
        from enum import Enum

        if isinstance(annotation, type) and issubclass(annotation, Enum):
            node.enum_class_name = f"{annotation.__module__}.{annotation.__qualname__}"
            node._rehydrate_members_with_enum_class(annotation)
        return
    if isinstance(node, LiteralNode):
        node.rehydrate_choices_from_annotation(annotation)
        return
    if isinstance(node, GroupNode):
        _attach_runtime_annotations_to_group(node)
        return
    if isinstance(node, SequenceNode):
        args = get_args(annotation)
        origin = get_origin(annotation)
        if origin in {
            list,
            deque,
            Sequence,
            MutableSequence,
            set,
            frozenset,
            Set,
            MutableSet,
        }:
            item_annotation = args[0] if args else object
            node.item_annotation = item_annotation
            for item in node.items:
                _attach_runtime_annotations_to_node(item, item_annotation)
            return
        if annotation is tuple or origin is tuple:
            if len(args) == 2 and args[1] is Ellipsis:
                item_annotation = args[0]
                node.item_annotation = item_annotation
                for item in node.items:
                    _attach_runtime_annotations_to_node(item, item_annotation)
            elif args:
                node.slot_annotations = list(args)
                for item, item_annotation in zip(node.items, args, strict=False):
                    _attach_runtime_annotations_to_node(item, item_annotation)
        return
    if isinstance(node, MappingNode):
        args = get_args(annotation)
        origin = get_origin(annotation)
        if origin in {
            dict,
            Counter,
            OrderedDict,
            defaultdict,
            Mapping,
            MutableMapping,
        }:
            key_annotation = args[0] if len(args) >= 1 else str
            value_annotation = (
                int
                if origin is Counter
                else args[1]
                if len(args) >= 2
                else str
            )
            node.key_annotation = key_annotation
            node.value_annotation = value_annotation
            for key_node, value_node in node.entries:
                _attach_runtime_annotations_to_node(key_node, key_annotation)
                _attach_runtime_annotations_to_node(value_node, value_annotation)
        return
    if isinstance(node, UnionNode):
        args = tuple(arg for arg in get_args(annotation) if arg is not type(None))
        node.variant_annotations = list(args)
        if (
            node.selected is not None
            and node.selected_index is not None
            and node.selected_index < len(args)
        ):
            _attach_runtime_annotations_to_node(node.selected, args[node.selected_index])


def _fallback_output_annotation(annotation: Any) -> Any | None:
    annotation = _strip_optional_annotation(annotation)
    if not isinstance(annotation, type) or issubclass(annotation, BaseModel):
        return None
    if not hasattr(annotation, "__get_pydantic_core_schema__"):
        return None
    from pydantic_studio.types.core_schema_fallback import (
        fallback_output_annotation_for_type,
    )

    return fallback_output_annotation_for_type(annotation)


def _matching_runtime_annotation(
    annotation: Any | None,
    type_name: str,
) -> Any | None:
    if annotation is None:
        return None
    from pydantic_studio.types.utils import _fq

    if _fq(annotation) == type_name:
        return annotation
    return None


def _runtime_annotation_or_resolved_type(
    type_name: str,
    annotation: Any | None,
) -> Any:
    if runtime_annotation := _matching_runtime_annotation(annotation, type_name):
        return runtime_annotation
    return _resolve_type_name(type_name)


def _sequence_item_annotation(seq: SequenceNode, index: int) -> Any | None:
    if seq.origin == "tuple_fixed":
        if seq.slot_annotations is not None and index < len(seq.slot_annotations):
            slot_annotation = seq.slot_annotations[index]
            if seq.slot_type_names is not None and index < len(seq.slot_type_names):
                return _runtime_annotation_or_resolved_type(
                    seq.slot_type_names[index],
                    slot_annotation,
                )
            return slot_annotation
        if seq.slot_type_names is not None and index < len(seq.slot_type_names):
            return _resolve_type_name(seq.slot_type_names[index])
        return None
    if seq.item_type_name is not None:
        return _runtime_annotation_or_resolved_type(
            seq.item_type_name,
            seq.item_annotation,
        )
    if seq.item_annotation is not None:
        return seq.item_annotation
    return None


def _mapping_key_annotation(mp: MappingNode) -> Any:
    return _runtime_annotation_or_resolved_type(mp.key_type_name, mp.key_annotation)


def _mapping_value_annotation(mp: MappingNode) -> Any:
    return _runtime_annotation_or_resolved_type(mp.value_type_name, mp.value_annotation)


def _union_variant_annotation(union: UnionNode, index: int) -> Any:
    if union.variant_annotations is not None and index < len(union.variant_annotations):
        return _runtime_annotation_or_resolved_type(
            union.variant_type_names[index],
            union.variant_annotations[index],
        )
    return _resolve_type_name(union.variant_type_names[index])


UnionValidationContext = tuple[UnionNode, tuple[Any, ...]]


def _replace_descendant_for_validation(
    node: Any,
    segments: tuple[Any, ...],
    replacement: Any,
) -> Any:
    if not segments:
        return replacement

    seg = segments[0]
    rest = segments[1:]
    candidate = node.model_copy(deep=True)
    if isinstance(candidate, GroupNode) and isinstance(seg, str):
        fields = list(candidate.fields)
        for index, child in enumerate(fields):
            if child.name == seg:
                fields[index] = _replace_descendant_for_validation(child, rest, replacement)
                candidate.fields = fields
                return candidate
        msg = f"no field named {seg!r} at this level"
        raise KeyError(msg)
    if isinstance(candidate, SequenceNode) and isinstance(seg, int):
        if not (0 <= seg < len(candidate.items)):
            msg = f"index {seg} out of range for sequence of length {len(candidate.items)}"
            raise KeyError(msg)
        items = list(candidate.items)
        items[seg] = _replace_descendant_for_validation(items[seg], rest, replacement)
        candidate.items = items
        return candidate
    if isinstance(candidate, MappingNode) and isinstance(seg, int):
        if not (0 <= seg < len(candidate.entries)):
            msg = f"index {seg} out of range for mapping of length {len(candidate.entries)}"
            raise KeyError(msg)
        entries = list(candidate.entries)
        key_node, value_node = entries[seg]
        entries[seg] = (
            key_node,
            _replace_descendant_for_validation(value_node, rest, replacement),
        )
        candidate.entries = entries
        return candidate
    if isinstance(candidate, UnionNode):
        if candidate.selected is None:
            msg = "cannot navigate into a union with no selected variant"
            raise KeyError(msg)
        candidate.selected = _replace_descendant_for_validation(
            candidate.selected,
            segments,
            replacement,
        )
        return candidate
    msg = (
        f"cannot navigate segment {seg!r} into {type(candidate).__name__} "
        f"(no rule for ({type(candidate).__name__}, {type(seg).__name__}))"
    )
    raise KeyError(msg)


def _validate_union_contexts_with_replacement(
    contexts: list[UnionValidationContext],
    replacement: Any,
) -> list[str]:
    for union, relative_segments in contexts:
        if union.selected is None or union.selected_index is None:
            continue
        candidate_selected = _replace_descendant_for_validation(
            union.selected,
            relative_segments,
            replacement,
        )
        errors = _validate_union_selected_against_node(
            union,
            union.selected_index,
            candidate_selected,
        )
        if errors:
            return errors
    return []


def _validate_union_selection_with_contexts(
    union: UnionNode,
    selected_index: int | None,
    selected: AnyNode | None,
    contexts: list[UnionValidationContext],
) -> list[str]:
    errors = _validate_union_selected_against_node(union, selected_index, selected)
    if errors:
        return errors
    if not contexts:
        return []
    candidate_union = union.model_copy(
        update={
            "selected_index": selected_index,
            "selected": selected,
            "emit_null": selected is None,
        }
    )
    return _validate_union_contexts_with_replacement(contexts, candidate_union)


def _validate_seed_against_node(
    node: Any,
    seed: Any,
    *,
    registry: Registry,
    none_is_absent: bool = True,
) -> list[str]:
    if seed is None and none_is_absent:
        return []
    if isinstance(node, GroupNode):
        if getattr(node.schema_class, "__pydantic_root_model__", False):
            root = node.find("root")
            if root is None:
                return [f"{node.schema_class.__name__} has no root field"]
            errors = _validate_seed_against_node(
                root,
                seed,
                registry=registry,
                none_is_absent=none_is_absent,
            )
            if errors:
                return errors
            return _validate_transforming_python_value_against_node(node, seed)

        from pydantic_studio.types.aliases import (
            field_input_paths,
            input_value_or_missing_for_field,
            is_missing_input_value,
        )

        if isinstance(seed, BaseModel):
            if not isinstance(seed, node.schema_class):
                return [
                    f"expected {node.schema_class.__name__} BaseModel "
                    f"for group seed, got {type(seed).__name__}"
                ]
            data = seed.model_dump(mode="python")
        elif isinstance(seed, dict):
            data = seed
        else:
            return [
                "expected dict/BaseModel for group seed, got "
                f"{type(seed).__name__}"
            ]
        errors: list[str] = []
        fields = node.schema_class.model_fields
        if (
            node.schema_class.model_config.get("extra") == "forbid"
            and not _schema_has_pre_input_model_validator(node.schema_class)
        ):
            input_paths = tuple(
                path
                for field_name, field_info in fields.items()
                for path in field_input_paths(field_name, field_info)
            )
            for path in _extra_seed_field_paths(data, input_paths):
                errors.append(f"extra seed field {path!r} is not permitted")
        for child in node.fields:
            field_info = fields.get(child.name)
            if field_info is None:
                continue
            value = input_value_or_missing_for_field(data, child.name, field_info)
            if is_missing_input_value(value):
                continue
            for message in _validate_seed_against_node(
                child,
                value,
                registry=registry,
                none_is_absent=False,
            ):
                errors.append(f"{child.name}: {message}")
        if errors:
            return errors
        try:
            node.schema_class.model_validate(data, by_name=True)
        except ValidationError as exc:
            return _validation_error_messages_with_locations(exc)
        errors.extend(_validate_transforming_python_value_against_node(node, data))
        return errors
    if isinstance(node, SequenceNode):
        if not isinstance(seed, (list, tuple, set, frozenset, deque)):
            return [
                "expected list/tuple/set/deque for sequence value, got "
                f"{type(seed).__name__}"
            ]
        errors: list[str] = []
        length = len(seed)
        if node.min_length is not None and length < node.min_length:
            errors.append(f"length must be >= {node.min_length}")
        if node.max_length is not None and length > node.max_length:
            errors.append(f"length must be <= {node.max_length}")

        from pydantic_studio.types.transforms import field_info_from_annotation

        values = list(seed)
        if node.origin == "tuple_fixed":
            expected_length = None
            if node.slot_annotations is not None:
                expected_length = len(node.slot_annotations)
            elif node.slot_type_names is not None:
                expected_length = len(node.slot_type_names)
            if expected_length is not None and len(values) != expected_length:
                errors.append(f"length must be exactly {expected_length}")
        items: list[Any] = []
        for index, value in enumerate(values):
            item_type = _sequence_item_annotation(node, index)
            if item_type is None:
                continue
            item_field = field_info_from_annotation(item_type)
            try:
                child = registry.find(item_type).build(
                    item_type,
                    item_field,
                    value,
                )
            except ValidationError as exc:
                for message in _validation_error_messages(exc):
                    errors.append(f"[{index}]: {message}")
                continue
            _attach_runtime_annotations_to_node(child, item_type, item_field)
            for message in _validate_seed_against_node(
                child,
                value,
                registry=registry,
                none_is_absent=False,
            ):
                errors.append(f"[{index}]: {message}")
            child.name = str(index)
            items.append(child)
        if errors:
            return errors
        return _validate_sequence_items_against_node(node, items)
    if isinstance(node, MappingNode):
        if not isinstance(seed, dict):
            return [f"expected dict for mapping value, got {type(seed).__name__}"]
        errors: list[str] = []
        length = len(seed)
        if node.min_length is not None and length < node.min_length:
            errors.append(f"length must be >= {node.min_length}")
        if node.max_length is not None and length > node.max_length:
            errors.append(f"length must be <= {node.max_length}")
        from pydantic_studio.types.transforms import field_info_from_annotation

        key_type = _mapping_key_annotation(node)
        value_type = _mapping_value_annotation(node)
        key_builder = registry.find(key_type)
        value_builder = registry.find(value_type)
        key_field = field_info_from_annotation(key_type)
        value_field = field_info_from_annotation(value_type)
        entries: list[tuple[Any, Any]] = []
        for raw_key, raw_value in seed.items():
            try:
                key_node = key_builder.build(key_type, key_field, raw_key)
            except ValidationError as exc:
                for message in _validation_error_messages(exc):
                    errors.append(f"key {raw_key!r}: {message}")
                continue
            _attach_runtime_annotations_to_node(key_node, key_type, key_field)
            for message in _validate_seed_against_node(
                key_node,
                raw_key,
                registry=registry,
                none_is_absent=False,
            ):
                errors.append(f"key {raw_key!r}: {message}")
            try:
                value_node = value_builder.build(value_type, value_field, raw_value)
            except ValidationError as exc:
                for message in _validation_error_messages(exc):
                    errors.append(f"[{raw_key!r}]: {message}")
                continue
            _attach_runtime_annotations_to_node(value_node, value_type, value_field)
            for message in _validate_seed_against_node(
                value_node,
                raw_value,
                registry=registry,
                none_is_absent=False,
            ):
                errors.append(f"[{raw_key!r}]: {message}")
            key_node.name = "key"
            value_node.name = "value"
            entries.append((key_node, value_node))
        if errors:
            return errors
        return _validate_mapping_entries_against_node(node, entries)
    if isinstance(node, UnionNode):
        return _validate_union_seed_against_node(
            node,
            seed,
            registry=registry,
            none_is_absent=none_is_absent,
        )
    return _validate_value_against_node(node, seed)


def _validate_union_seed_against_node(
    union: UnionNode,
    seed: Any,
    *,
    registry: Registry,
    none_is_absent: bool,
) -> list[str]:
    if seed is None and none_is_absent:
        return []
    if seed is None and union.nullable:
        return _validate_union_selected_against_node(union, None, None)

    from pydantic_studio.exceptions import NoBuilderError
    from pydantic_studio.types.transforms import field_info_from_annotation
    from pydantic_studio.types.unions import UnionBuilder

    variants = [
        _union_variant_annotation(union, index)
        for index in range(len(union.variant_type_names))
    ]
    selected_index, selected = UnionBuilder(registry)._preselect(variants, seed)
    if selected is not None:
        errors = _validate_union_selected_against_node(
            union,
            selected_index,
            selected,
        )
        if not errors:
            return []
        return errors

    current_variant_errors: list[str] | None = None
    union_validator_errors: list[str] | None = None
    errors_by_variant: list[str] = []
    for index, type_name in enumerate(union.variant_type_names):
        variant_type = _union_variant_annotation(union, index)
        try:
            builder = registry.find(variant_type)
        except NoBuilderError as exc:
            errors = [str(exc)]
            if index == union.selected_index:
                current_variant_errors = errors
            errors_by_variant.append(f"variant {index} ({type_name}): {errors[0]}")
            continue

        selected, errors = _build_seeded_node(
            builder,
            variant_type,
            field_info_from_annotation(variant_type),
            seed,
            registry=registry,
        )
        if errors or selected is None:
            detail_errors = errors or ["did not build a selected node"]
            if index == union.selected_index:
                current_variant_errors = detail_errors
            errors_by_variant.append(
                f"variant {index} ({type_name}): {', '.join(detail_errors)}"
            )
            continue

        errors = _validate_union_selected_against_node(union, index, selected)
        if errors:
            union_validator_errors = errors
            errors_by_variant.append(
                f"variant {index} ({type_name}): {', '.join(errors)}"
            )
            continue
        return []

    if union_validator_errors is not None:
        return union_validator_errors
    if current_variant_errors is not None:
        return current_variant_errors
    return ["no union variant accepted value: " + "; ".join(errors_by_variant)]


def _extra_seed_field_paths(
    seed: object,
    input_paths: tuple[tuple[str | int, ...], ...],
    prefix: str = "",
) -> list[str]:
    paths: list[str] = []
    entries: Iterable[tuple[Any, Any]]
    if isinstance(seed, Mapping):
        entries = seed.items()
    elif (
        isinstance(seed, Sequence)
        and not isinstance(seed, str | bytes | bytearray)
    ):
        entries = enumerate(seed)
    else:
        return paths

    for key, value in entries:
        key_str = str(key)
        path = f"{prefix}{key_str}"
        matched_tails = tuple(
            input_path[1:]
            for input_path in input_paths
            if input_path and _input_path_segment_matches_seed_key(input_path[0], key)
        )
        if not matched_tails:
            paths.append(path)
            continue
        if any(not tail for tail in matched_tails):
            continue
        child_paths = _extra_seed_field_paths(value, matched_tails, f"{path}.")
        if child_paths:
            paths.extend(child_paths)
        elif not _seed_has_complete_input_path(value, matched_tails):
            paths.append(path)
    return paths


def _seed_has_complete_input_path(
    seed: object,
    input_paths: tuple[tuple[str | int, ...], ...],
) -> bool:
    if any(not input_path for input_path in input_paths):
        return True
    entries: Iterable[tuple[Any, Any]]
    if isinstance(seed, Mapping):
        entries = seed.items()
    elif (
        isinstance(seed, Sequence)
        and not isinstance(seed, str | bytes | bytearray)
    ):
        entries = enumerate(seed)
    else:
        return False

    for key, value in entries:
        matched_tails = tuple(
            input_path[1:]
            for input_path in input_paths
            if input_path and _input_path_segment_matches_seed_key(input_path[0], key)
        )
        if matched_tails and _seed_has_complete_input_path(value, matched_tails):
            return True
    return False


def _input_path_segment_matches_seed_key(segment: str | int, key: Any) -> bool:
    if isinstance(segment, str):
        return str(key) == segment
    return key == segment


def _build_seeded_node(
    builder: Any,
    type_: Any,
    field_info: Any,
    seed: Any = _UNSET_VALUE,
    *,
    registry: Registry,
) -> tuple[Any | None, list[str]]:
    try:
        node = builder.build(type_, field_info, None)
    except Exception as exc:
        return None, _validation_error_messages(exc)
    _attach_runtime_annotations_to_node(node, type_, field_info)
    if seed is _UNSET_VALUE:
        return node, []
    seeded: Any | None = None
    validation_seed = seed
    target_type_name = getattr(node, "target_type_name", None)
    if (
        not isinstance(node, (GroupNode, SequenceNode, MappingNode, UnionNode))
        and isinstance(target_type_name, str)
    ):
        try:
            target_type = _resolve_type_name(target_type_name)
        except (AttributeError, TypeError, ValueError):
            target_type = None
        if isinstance(target_type, type) and isinstance(seed, target_type):
            try:
                seeded = builder.build(type_, field_info, seed)
            except Exception as exc:
                return None, _validation_error_messages(exc)
            _attach_runtime_annotations_to_node(seeded, type_, field_info)
            validation_seed = getattr(seeded, "value", seed)
    try:
        errors = _validate_seed_against_node(
            node,
            validation_seed,
            registry=registry,
            none_is_absent=False,
        )
    except Exception as exc:
        return None, _validation_error_messages(exc)
    if errors:
        return None, errors
    if seeded is not None:
        return seeded, []
    try:
        seeded = builder.build(type_, field_info, seed)
    except Exception as exc:
        return None, _validation_error_messages(exc)
    _attach_runtime_annotations_to_node(seeded, type_, field_info)
    return seeded, []


def _reset_group_to_schema_defaults(
    group: GroupNode,
    *,
    registry: Registry,
) -> None:
    """Reset a group subtree to the same children produced for no existing value."""
    rebuilt: list[Any] = []
    for name, field_info in group.schema_class.model_fields.items():
        child_type = field_info.annotation or str
        child_builder = registry.find(child_type)
        child = child_builder.build(child_type, field_info, None)
        _attach_runtime_annotations_to_node(child, child_type, field_info)
        child.name = name
        rebuilt.append(child)
    group.fields = rebuilt
    group.error = None


def _root_model_overlay_child(node: Any) -> Any | None:
    if not isinstance(node, GroupNode):
        return None
    if not getattr(node.schema_class, "__pydantic_root_model__", False):
        return None
    if _schema_has_model_serializer(node.schema_class):
        return None
    root = node.find("root")
    field_info = node.schema_class.model_fields.get("root")
    if root is None or field_info is None:
        return None
    if _field_excluded_for_value(field_info, root.to_python()):
        return None
    if _schema_field_has_serializer(node.schema_class, "root"):
        return None
    return root


def _overlay_any_output_values(data: Any, node: Any, *, by_alias: bool) -> Any:
    if isinstance(node, AnyValueNode):
        if node.serializer_field_info is not None:
            return data
        return _json_safe_any_value(node.value)
    root_child = _root_model_overlay_child(node)
    if root_child is not None:
        return _overlay_any_output_values(data, root_child, by_alias=by_alias)
    if isinstance(node, GroupNode) and isinstance(data, dict):
        if _schema_has_model_serializer(node.schema_class):
            return data
        out = dict(data)
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is None:
                continue
            if _field_excluded_for_value(field_info, child.to_python()):
                continue
            if _schema_field_has_serializer(node.schema_class, child.name):
                continue
            key = _field_output_key(child.name, field_info, by_alias=by_alias)
            if key in out:
                out[key] = _overlay_any_output_values(out[key], child, by_alias=by_alias)
        return out
    if isinstance(node, SequenceNode) and isinstance(data, list):
        return [
            _overlay_any_output_values(item_data, item_node, by_alias=by_alias)
            for item_data, item_node in zip(data, node.items, strict=False)
        ]
    if isinstance(node, MappingNode) and isinstance(data, dict):
        _reject_duplicate_mapping_json_keys(node)
        out = dict(data)
        for key_node, value_node in node.entries:
            raw_key = key_node.to_python()
            safe_key = _json_safe_any_value(raw_key)
            for output_key in (
                _key_present(out, raw_key),
                _key_present(out, safe_key),
                _key_present(out, str(safe_key)),
            ):
                if output_key is not _MISSING_KEY:
                    break
            if output_key is not _MISSING_KEY:
                out[output_key] = _overlay_any_output_values(
                    out[output_key], value_node, by_alias=by_alias
                )
        return out
    if isinstance(node, UnionNode) and node.selected is not None:
        return _overlay_any_output_values(data, node.selected, by_alias=by_alias)
    return data


def _overlay_bytes_output_values(data: Any, node: Any, *, by_alias: bool) -> Any:
    if isinstance(node, BytesNode):
        if _bytes_node_uses_schema_output(node):
            return data
        return None if node.value is None else bytes(node.value).hex()
    root_child = _root_model_overlay_child(node)
    if root_child is not None:
        return _overlay_bytes_output_values(data, root_child, by_alias=by_alias)
    if isinstance(node, GroupNode) and isinstance(data, dict):
        if _schema_has_model_serializer(node.schema_class):
            return data
        out = dict(data)
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is None:
                continue
            if _field_excluded_for_value(field_info, child.to_python()):
                continue
            if _schema_field_has_serializer(node.schema_class, child.name):
                continue
            key = _field_output_key(child.name, field_info, by_alias=by_alias)
            if key in out:
                out[key] = _overlay_bytes_output_values(out[key], child, by_alias=by_alias)
        return out
    if isinstance(node, SequenceNode) and isinstance(data, list):
        return [
            _overlay_bytes_output_values(item_data, item_node, by_alias=by_alias)
            for item_data, item_node in zip(data, node.items, strict=False)
        ]
    if isinstance(node, MappingNode) and isinstance(data, dict):
        key_annotation = _mapping_key_annotation(node)
        if any(
            isinstance(key_node, BytesNode)
            and not _bytes_node_uses_schema_output(key_node, key_annotation)
            for key_node, _ in node.entries
        ):
            out: dict[Any, Any] = {}
            for key_node, value_node in node.entries:
                raw_key = key_node.to_python()
                safe_key = _json_safe_any_key(raw_key)
                annotation_key = _mapping_output_key_from_annotation(
                    key_node,
                    key_annotation,
                )
                validated_annotation_key = _mapping_output_key_from_validated_annotation(
                    key_node,
                    key_annotation,
                )
                decoded_key = _utf8_decoded_bytes_key(raw_key)
                candidates = [
                    candidate
                    for candidate in (
                        validated_annotation_key,
                        annotation_key,
                        raw_key,
                    )
                    if candidate is not _MISSING_KEY
                ]
                if decoded_key is not _MISSING_KEY:
                    candidates.append(decoded_key)
                candidates.extend([safe_key, str(safe_key)])
                output_key = _MISSING_KEY
                for candidate in candidates:
                    output_key = _key_present(data, candidate)
                    if output_key is not _MISSING_KEY:
                        break
                if output_key is _MISSING_KEY:
                    continue
                output_value = _overlay_bytes_output_values(
                    data[output_key],
                    value_node,
                    by_alias=by_alias,
                )
                target_key = (
                    safe_key
                    if isinstance(key_node, BytesNode)
                    and not _bytes_node_uses_schema_output(key_node, key_annotation)
                    else output_key
                )
                if target_key in out:
                    msg = f"duplicate JSON key {target_key!r} after mapping key normalization"
                    raise ValueError(msg)
                out[target_key] = output_value
            return out
        out = dict(data)
        for key_node, value_node in node.entries:
            raw_key = key_node.to_python()
            safe_key = _json_safe_any_key(raw_key)
            for output_key in (
                _key_present(out, raw_key),
                _key_present(out, safe_key),
                _key_present(out, str(safe_key)),
            ):
                if output_key is not _MISSING_KEY:
                    break
            if output_key is _MISSING_KEY:
                continue
            output_value = _overlay_bytes_output_values(
                out[output_key],
                value_node,
                by_alias=by_alias,
            )
            if (
                isinstance(key_node, BytesNode)
                and not _bytes_node_uses_schema_output(key_node, key_annotation)
                and safe_key != output_key
            ):
                out.pop(output_key)
                out[safe_key] = output_value
            else:
                out[output_key] = output_value
        return out
    if isinstance(node, UnionNode) and node.selected is not None:
        return _overlay_bytes_output_values(data, node.selected, by_alias=by_alias)
    return data


def _plain_secret_output_value(node: SecretNode, *, mask: bool) -> Any:
    if node.value is None:
        return None
    if mask:
        return "**********"
    if node.secret_kind == "str":
        return node.value
    assert isinstance(node.value, (bytes, bytearray)), (
        f"SecretNode(secret_kind='bytes').value must be bytes, got {type(node.value).__name__}"
    )
    return bytes(node.value).hex()


def _secret_node_uses_plain_output(node: SecretNode) -> bool:
    return node.validation_field_info is None and node.serializer_field_info is None


def _masked_secret_mapping_key(index: int) -> str:
    return "**********" if index == 0 else f"**********#{index + 1}"


def _dump_mapping_value_node(
    node: Any,
    annotation: Any,
    *,
    by_alias: bool,
    mask: bool,
) -> Any:
    value = node.to_python()
    if value is None:
        return None
    if isinstance(node, MappingNode):
        _reject_duplicate_mapping_output_keys(node)
    adapter = TypeAdapter(annotation)
    validated = adapter.validate_python(value)
    try:
        data = adapter.dump_python(
            validated,
            mode="json",
            by_alias=by_alias,
            fallback=_json_safe_any_value,
        )
    except UnicodeDecodeError:
        data = to_jsonable_python(
            _hex_encode_python_bytes(adapter.dump_python(validated, mode="python")),
            fallback=_json_safe_any_value,
        )
    data = _overlay_bytes_output_values(data, node, by_alias=by_alias)
    data = _overlay_plain_secret_output_values(
        data,
        node,
        by_alias=by_alias,
        mask=mask,
    )
    return _overlay_any_output_values(data, node, by_alias=by_alias)


def _overlay_fallback_output_values(
    data: Any,
    node: Any,
    *,
    by_alias: bool,
    mask: bool,
) -> Any:
    if getattr(node, "serializer_field_info", None) is not None:
        return data
    annotation = getattr(node, "fallback_output_annotation", None)
    if annotation is not None:
        return _dump_mapping_value_node(
            node,
            annotation,
            by_alias=by_alias,
            mask=mask,
        )
    root_child = _root_model_overlay_child(node)
    if root_child is not None:
        return _overlay_fallback_output_values(
            data,
            root_child,
            by_alias=by_alias,
            mask=mask,
        )
    if isinstance(node, GroupNode) and isinstance(data, dict):
        if _schema_has_model_serializer(node.schema_class):
            return data
        out = dict(data)
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is None:
                continue
            if _field_excluded_for_value(field_info, child.to_python()):
                continue
            if _schema_field_has_serializer(node.schema_class, child.name):
                continue
            key = _field_output_key(child.name, field_info, by_alias=by_alias)
            if key in out:
                out[key] = _overlay_fallback_output_values(
                    out[key],
                    child,
                    by_alias=by_alias,
                    mask=mask,
                )
        return out
    if isinstance(node, SequenceNode) and isinstance(data, list):
        return [
            _overlay_fallback_output_values(
                item_data,
                item_node,
                by_alias=by_alias,
                mask=mask,
            )
            for item_data, item_node in zip(data, node.items, strict=False)
        ]
    if isinstance(node, MappingNode) and isinstance(data, dict):
        out = dict(data)
        key_annotation = _mapping_key_annotation(node)
        for key_node, value_node in node.entries:
            raw_key = key_node.to_python()
            safe_key = _json_safe_any_key(raw_key)
            fallback_key_annotation = getattr(
                key_node,
                "fallback_output_annotation",
                None,
            )
            validated_annotation_key = _mapping_output_key_from_validated_annotation(
                key_node,
                key_annotation,
            )
            annotation_key = _mapping_output_key_from_annotation(
                key_node,
                key_annotation,
            )
            for output_key in (
                _key_present(out, validated_annotation_key),
                _key_present(out, annotation_key),
                _key_present(out, raw_key),
                _key_present(out, safe_key),
                _key_present(out, str(safe_key)),
            ):
                if output_key is not _MISSING_KEY:
                    break
            if output_key is _MISSING_KEY:
                continue
            output_value = _overlay_fallback_output_values(
                out[output_key],
                value_node,
                by_alias=by_alias,
                mask=mask,
            )
            if fallback_key_annotation is not None:
                target_key = _mapping_output_key(key_node, key_annotation)
            else:
                target_key = output_key
            if target_key != output_key:
                if target_key in out:
                    msg = (
                        f"duplicate JSON key {target_key!r} "
                        "after mapping key normalization"
                    )
                    raise ValueError(msg)
                out.pop(output_key)
                out[target_key] = output_value
            else:
                out[output_key] = output_value
        return out
    if isinstance(node, UnionNode) and node.selected is not None:
        return _overlay_fallback_output_values(
            data,
            node.selected,
            by_alias=by_alias,
            mask=mask,
        )
    return data


def _reject_duplicate_mapping_output_keys(node: MappingNode) -> None:
    key_annotation = _mapping_key_annotation(node)
    seen: set[Any] = set()
    for key_node, _value_node in node.entries:
        output_key = _mapping_output_key(key_node, key_annotation)
        try:
            duplicate = output_key in seen
        except TypeError:
            output_key = str(output_key)
            duplicate = output_key in seen
        if duplicate:
            msg = f"duplicate JSON key {output_key!r} after mapping key normalization"
            raise ValueError(msg)
        seen.add(output_key)


def _reject_duplicate_group_output_keys(node: GroupNode, *, by_alias: bool) -> None:
    seen: set[str] = set()
    for child in node.fields:
        field_info = node.schema_class.model_fields.get(child.name)
        if field_info is not None and _field_excluded_for_value(
            field_info,
            child.to_python(),
        ):
            continue
        output_key = (
            _field_output_key(child.name, field_info, by_alias=by_alias)
            if field_info is not None
            else child.name
        )
        if output_key in seen:
            msg = f"duplicate output key {output_key!r} after field alias normalization"
            raise ValueError(msg)
        seen.add(output_key)


def _reject_duplicate_output_keys_in_tree(node: Any, *, by_alias: bool) -> None:
    if isinstance(node, GroupNode):
        _reject_duplicate_group_output_keys(node, by_alias=by_alias)
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is not None and _field_excluded_for_value(
                field_info,
                child.to_python(),
            ):
                continue
            _reject_duplicate_output_keys_in_tree(child, by_alias=by_alias)
        return
    if isinstance(node, SequenceNode):
        for item in node.items:
            _reject_duplicate_output_keys_in_tree(item, by_alias=by_alias)
        return
    if isinstance(node, MappingNode):
        _reject_duplicate_mapping_output_keys(node)
        for key_node, value_node in node.entries:
            _reject_duplicate_output_keys_in_tree(key_node, by_alias=by_alias)
            _reject_duplicate_output_keys_in_tree(value_node, by_alias=by_alias)
        return
    if isinstance(node, UnionNode) and node.selected is not None:
        _reject_duplicate_output_keys_in_tree(node.selected, by_alias=by_alias)


def _mapping_output_key_from_annotation(key_node: Any, key_annotation: Any) -> Any:
    if isinstance(key_node, BytesNode) and not _bytes_node_uses_schema_output(
        key_node,
        key_annotation,
    ):
        return _json_safe_any_key(key_node.to_python())
    if isinstance(key_node, SecretNode) and _secret_node_uses_plain_output(key_node):
        return _json_safe_any_key(_plain_secret_output_value(key_node, mask=False))
    if getattr(key_node, "serializer_field_info", None) is not None:
        output_key = _mapping_output_key_from_validated_annotation(
            key_node,
            key_annotation,
        )
        if output_key is not _MISSING_KEY:
            return output_key

    raw_key = key_node.to_python()
    try:
        dumped = TypeAdapter(dict[key_annotation, object]).dump_python(
            {raw_key: None},
            mode="json",
            fallback=_json_safe_any_value,
            warnings=False,
        )
    except (TypeError, ValueError, OverflowError, PydanticSerializationError):
        return _json_safe_any_key(raw_key)
    return next(iter(dumped))


def _mapping_output_key_from_validated_annotation(
    key_node: Any,
    key_annotation: Any,
) -> Any:
    raw_key = key_node.to_python()
    try:
        validated_key = TypeAdapter(key_annotation).validate_python(raw_key)
        dumped = TypeAdapter(dict[key_annotation, object]).dump_python(
            {validated_key: None},
            mode="json",
            fallback=_json_safe_any_value,
            warnings=False,
        )
    except (TypeError, ValueError, OverflowError, PydanticSerializationError):
        return _MISSING_KEY
    return next(iter(dumped))


def _mapping_output_key(key_node: Any, key_annotation: Any) -> Any:
    annotation = getattr(key_node, "fallback_output_annotation", None)
    if annotation is None:
        return _mapping_output_key_from_annotation(key_node, key_annotation)

    value = key_node.to_python()
    if value is None:
        return _json_safe_any_key(value)
    adapter = TypeAdapter(annotation)
    try:
        dumped = adapter.dump_python(
            adapter.validate_python(value),
            mode="json",
            fallback=_json_safe_any_value,
            warnings=False,
        )
    except (TypeError, ValueError, OverflowError, PydanticSerializationError):
        return _json_safe_any_key(value)
    return _json_safe_any_key(dumped)


def _overlay_plain_secret_output_values(
    data: Any,
    node: Any,
    *,
    by_alias: bool,
    mask: bool,
) -> Any:
    if isinstance(node, SecretNode):
        if node.validation_field_info is not None or node.serializer_field_info is not None:
            return data
        return _plain_secret_output_value(node, mask=mask)
    root_child = _root_model_overlay_child(node)
    if root_child is not None:
        return _overlay_plain_secret_output_values(
            data,
            root_child,
            by_alias=by_alias,
            mask=mask,
        )
    if isinstance(node, GroupNode) and isinstance(data, dict):
        if _schema_has_model_serializer(node.schema_class):
            return data
        out = dict(data)
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is None:
                continue
            child_value = child.to_python()
            if child_value is None and not child.emit_null:
                continue
            if _field_excluded_for_value(field_info, child_value):
                continue
            if _schema_field_has_serializer(node.schema_class, child.name):
                continue
            key = _field_output_key(child.name, field_info, by_alias=by_alias)
            if key in out:
                out[key] = _overlay_plain_secret_output_values(
                    out[key],
                    child,
                    by_alias=by_alias,
                    mask=mask,
                )
        return out
    if isinstance(node, SequenceNode) and isinstance(data, list):
        return [
            _overlay_plain_secret_output_values(
                item_data,
                item_node,
                by_alias=by_alias,
                mask=mask,
            )
            for item_data, item_node in zip(data, node.items, strict=False)
        ]
    if isinstance(node, MappingNode) and isinstance(data, dict):
        if any(
            isinstance(key_node, SecretNode)
            and _secret_node_uses_plain_output(key_node)
            for key_node, _ in node.entries
        ):
            value_annotation = _mapping_value_annotation(node)
            out: dict[Any, Any] = {}
            masked_secret_index = 0
            for key_node, value_node in node.entries:
                if (
                    isinstance(key_node, SecretNode)
                    and _secret_node_uses_plain_output(key_node)
                ):
                    if mask:
                        target_key = _masked_secret_mapping_key(masked_secret_index)
                        masked_secret_index += 1
                    else:
                        target_key = _json_safe_any_key(
                            _plain_secret_output_value(key_node, mask=False)
                        )
                else:
                    target_key = _json_safe_any_key(key_node.to_python())
                if target_key in out:
                    msg = f"duplicate JSON key {target_key!r} after mapping key normalization"
                    raise ValueError(msg)
                out[target_key] = _dump_mapping_value_node(
                    value_node,
                    value_annotation,
                    by_alias=by_alias,
                    mask=mask,
                )
            return out
        out = dict(data)
        for key_node, value_node in node.entries:
            raw_key = key_node.to_python()
            safe_key = _json_safe_any_key(raw_key)
            for output_key in (
                _key_present(out, raw_key),
                _key_present(out, safe_key),
                _key_present(out, str(safe_key)),
            ):
                if output_key is not _MISSING_KEY:
                    break
            if output_key is _MISSING_KEY:
                continue
            output_value = _overlay_plain_secret_output_values(
                out[output_key],
                value_node,
                by_alias=by_alias,
                mask=mask,
            )
            if (
                isinstance(key_node, SecretNode)
                and _secret_node_uses_plain_output(key_node)
            ):
                secret_key = _plain_secret_output_value(key_node, mask=mask)
                if secret_key != output_key:
                    out.pop(output_key)
                    out[str(secret_key)] = output_value
                else:
                    out[output_key] = output_value
            else:
                out[output_key] = output_value
        return out
    if isinstance(node, UnionNode) and node.selected is not None:
        return _overlay_plain_secret_output_values(
            data,
            node.selected,
            by_alias=by_alias,
            mask=mask,
        )
    return data


class VariantOption(BaseModel):
    """Serializable metadata for one selectable root model variant."""

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="forbid")

    id: str
    label: str
    description: str | None = None
    model_type_name: str
    model_class: type[BaseModel] | None = Field(
        default=None,
        exclude=True,
        repr=False,
    )


def _variant_option_model(option: VariantOption) -> type[BaseModel]:
    if option.model_class is not None:
        return option.model_class
    try:
        model = cast("type[BaseModel]", _resolve_type_name(option.model_type_name))
    except ValueError:
        runtime_model = _runtime_schema_class(option.model_type_name)
        if runtime_model is None:
            raise
        model = runtime_model
    option.model_class = model
    return model


class VariantState(BaseModel):
    """Root-level variant selector state for a FormTree."""

    model_config = ConfigDict(extra="forbid")

    options: list[VariantOption]
    selected_id: str
    discriminator: str | None = None
    persistence: Literal["metadata", "inline_discriminator"] = "metadata"


class FormTree(BaseModel):
    """Root container: schema reference, root group, and history (added later)."""

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        extra="forbid",
        validate_assignment=True,
    )

    schema_class: type[BaseModel] | None = None  # may be re-attached via context on load
    schema_name: str
    root: GroupNode
    created_at: datetime
    snapshots: list[bytes] = []
    cursor: int = Field(default=0, ge=0, strict=True)
    snapshot_limit: int = Field(default=50, ge=1, strict=True)
    draft_path: FsPath | None = None
    variant: VariantState | None = None

    _registry: Registry | None = PrivateAttr(default=None)

    # Stashed source CommentedMap for round-trip save (preserves comments).
    # Excluded from JSON snapshots — re-populated only via load_yaml.
    yaml_source: Any = Field(default=None, exclude=True, repr=False)

    @property
    def registry(self) -> Registry:
        if self._registry is None:
            from pydantic_studio.tree.builder import default_registry

            self._registry = default_registry()
        return self._registry

    def bind_registry(self, registry: Registry) -> FormTree:
        self._registry = registry
        return self

    @field_validator("cursor")
    @classmethod
    def _validate_cursor_assignment(cls, value: int, info: ValidationInfo) -> int:
        snapshots = info.data.get("snapshots") if info.data else None
        if snapshots is not None and value > len(snapshots):
            msg = f"cursor {value} exceeds snapshot history length {len(snapshots)}"
            raise ValueError(msg)
        return value

    def to_python(self) -> Any:
        # The root group is always required, so to_python never returns
        # None for regular object models; RootModel may legitimately
        # materialize falsy root values such as [] or 0.
        value = self.root.to_python()
        if getattr(self.root.schema_class, "__pydantic_root_model__", False):
            return value
        return value or {}

    def to_instance(self) -> BaseModel:
        """Materialize the tree into the user's schema_class.

        Raises:
            ValidationFailedError: if the schema rejects the produced dict.
        """
        from pydantic import ValidationError

        from pydantic_studio.exceptions import ValidationFailedError

        if self.schema_class is None:
            msg = "FormTree.schema_class is not set"
            raise RuntimeError(msg)
        mapping_key_errors: list[str] = []
        mapping_key_paths: list[str] = []
        _collect_mapping_key_validation_errors(
            self.root,
            "",
            mapping_key_errors,
            mapping_key_paths,
        )
        if mapping_key_errors:
            raise ValidationFailedError(
                mapping_key_errors,
                paths=mapping_key_paths,
            )
        # GroupNode.to_python now filters None at every depth, so no
        # additional top-level filtering is needed here.
        data = self.to_python()
        try:
            return self.schema_class.model_validate(data, by_name=True)
        except ValidationError as e:
            errors: list[str] = []
            paths: list[str] = []
            for err in e.errors():
                path = _validation_loc_to_form_path(
                    self.root,
                    cast("Sequence[Any]", err["loc"]),
                )
                message = str(err["msg"])
                errors.append(f"{path}: {message}" if path else message)
                paths.append(path)
            raise ValidationFailedError(errors, paths=paths) from e
        except Exception as e:
            raise ValidationFailedError(_validation_error_messages(e)) from e

    def to_output_python(
        self,
        *,
        by_alias: bool = False,
        mask_plain_secrets: bool = False,
    ) -> Any:
        """Materialize and dump tree values, including configured variant metadata."""
        instance = self.to_instance()
        _reject_duplicate_serializer_json_keys(
            instance,
            self.root,
            by_alias=by_alias,
        )
        _reject_duplicate_output_keys_in_tree(self.root, by_alias=by_alias)
        data = _model_dump_json_with_bytes_fallback(instance, by_alias=by_alias)
        data = _overlay_fallback_output_values(
            data,
            self.root,
            by_alias=by_alias,
            mask=mask_plain_secrets,
        )
        data = _overlay_bytes_output_values(data, self.root, by_alias=by_alias)
        data = _overlay_plain_secret_output_values(
            data,
            self.root,
            by_alias=by_alias,
            mask=mask_plain_secrets,
        )
        data = _overlay_any_output_values(data, self.root, by_alias=by_alias)
        if (
            self.variant is not None
            and self.variant.persistence == "inline_discriminator"
            and self.variant.discriminator
        ):
            if not isinstance(data, Mapping):
                msg = "inline discriminator requires mapping output"
                raise ValueError(msg)
            if self.variant.discriminator in data:
                msg = (
                    f"inline discriminator key {self.variant.discriminator!r} "
                    "conflicts with a model output field"
                )
                raise ValueError(msg)
            data = {self.variant.discriminator: self.variant.selected_id, **data}
        return data

    def missing_required_paths(self) -> list[str]:
        """Dotted paths of required leaves with no value, in field order.

        Drives the required-field guidance surface: the `n` jump key,
        the HelpBar counter, and the post-save-failure cursor jump.
        Containers are walked (sequence items, mapping values, selected
        union variants); an *unselected* union only counts when the
        field itself is required.
        """
        out: list[str] = []
        _collect_missing_required(self.root, "", out)
        return out

    @model_validator(mode="after")
    def _inject_schema_from_context(self, info: ValidationInfo) -> FormTree:
        """If schema_class is missing (e.g., loaded from JSON), pull it
        from the validation context (which ``draft_load`` supplies)."""
        if self.schema_class is None and info.context and "schema_class" in info.context:
            self.schema_class = info.context["schema_class"]
        _attach_runtime_annotations_to_group(self.root)
        if len(self.snapshots) > self.snapshot_limit:
            self._trim_snapshot_history()
        return self

    def attach_variant_registry(
        self,
        variants: Any,
        *,
        selected_id: str,
        discriminator: str | None = None,
        persistence: Literal["metadata", "inline_discriminator"] = "metadata",
    ) -> None:
        """Attach caller-supplied root variant choices to this tree."""
        options = [
            VariantOption(
                id=spec.id,
                label=spec.display_label,
                description=spec.description,
                model_type_name=spec.model_type_name,
                model_class=spec.model,
            )
            for spec in variants
        ]
        for option in options:
            if option.model_class is not None:
                _register_runtime_schema_class(option.model_class)
        ids = {option.id for option in options}
        if selected_id not in ids:
            msg = f"selected variant {selected_id!r} is not in registry"
            raise ValueError(msg)
        self.variant = VariantState(
            options=options,
            selected_id=selected_id,
            discriminator=discriminator,
            persistence=persistence,
        )

    def select_root_variant(
        self, variant_id: str, seed: Any = _UNSET_VALUE
    ) -> ValidationResult:
        """Switch the root model to a caller-supplied variant."""
        if self.variant is None:
            return ValidationResult.fail(["tree does not have root variants"])
        option = next(
            (candidate for candidate in self.variant.options if candidate.id == variant_id),
            None,
        )
        if option is None:
            known = ", ".join(candidate.id for candidate in self.variant.options)
            return ValidationResult.fail(
                [f"unknown variant id {variant_id!r}; known variants: {known}"]
            )
        if variant_id == self.variant.selected_id and seed is _UNSET_VALUE:
            return ValidationResult.ok()

        from pydantic.fields import FieldInfo

        from pydantic_studio.exceptions import NoBuilderError
        from pydantic_studio.tree import snapshots as _snap

        try:
            model = _variant_option_model(option)
            builder = self.registry.find(model)
        except (NoBuilderError, TypeError, ValueError) as exc:
            return ValidationResult.fail(
                [f"could not resolve root variant {variant_id!r}: {exc}"]
            )
        # Omitted seed (the caller-facing default) means "no field values
        # supplied yet" — build a default-valued skeleton without running
        # full model validation, mirroring the plain (non-variant) node
        # build path. This is distinct from an *explicit* seed of ``{}`` or
        # ``None``, which the caller supplied on purpose and which must
        # still be validated as a (possibly invalid) seed.
        root_seed = seed
        if (
            self.variant.persistence == "inline_discriminator"
            and self.variant.discriminator
            and isinstance(root_seed, dict)
            and self.variant.discriminator in root_seed
        ):
            raw_selected = root_seed[self.variant.discriminator]
            if raw_selected is not None and not isinstance(raw_selected, str):
                return ValidationResult.fail(
                    [
                        f"inline discriminator {self.variant.discriminator!r} "
                        f"must be a string, got {type(raw_selected).__name__}"
                    ]
                )
            if raw_selected is not None and raw_selected != variant_id:
                return ValidationResult.fail(
                    [
                        f"selected variant {variant_id!r} conflicts with "
                        f"inline discriminator {self.variant.discriminator!r} "
                        f"value {raw_selected!r}"
                    ]
                )
            root_seed = {
                key: value
                for key, value in root_seed.items()
                if key != self.variant.discriminator
            }
        new_root, errors = _build_seeded_node(
            builder,
            model,
            FieldInfo(annotation=model),
            root_seed,
            registry=self.registry,
        )
        if errors:
            return ValidationResult.fail(errors)
        if not isinstance(new_root, GroupNode):
            return ValidationResult.fail(
                [f"variant {variant_id!r} did not build a group root"]
            )

        self.schema_class = model
        self.schema_name = f"{model.__module__}:{model.__qualname__}"
        self.root = new_root
        self.variant.selected_id = variant_id
        # Root variant switches replace the schema as well as values. Existing
        # root-only snapshots belong to the old schema, so keeping them would
        # let undo restore an incompatible root.
        self.cursor = 0
        self.snapshots = []
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    # ----- mutations -----

    def set_value(self, path: str, value: Any) -> ValidationResult:
        """Set ``value`` at the given path; runs node-local validation.

        Path segments may be field names (str) — for navigating into
        GroupNode children — or integer indices — for SequenceNode items
        and MappingNode entries (where the index targets the *value* side
        of the (key, value) pair). The terminal segment identifies the
        node whose ``value`` field is mutated.

        On success: push a snapshot, write the value to the target node,
        clear ``target.error``, and return ``ValidationResult.ok()``.

        On failure: leave ``target.value`` untouched (so the FormTree's
        typed fields stay type-correct and snapshots remain serializable),
        record the first error message on ``target.error`` for renderer
        display, and return ``ValidationResult.fail(...)``. Note that
        ``target.error`` carries only the primary message; the full list
        of errors lives in the returned ``ValidationResult``.

        Cross-field validation runs at submit time (``to_instance``).
        """
        from pydantic_studio.tree import snapshots as _snap
        from pydantic_studio.tree.paths import Path as _Path

        path_obj = _Path.parse(path)
        if not path_obj.segments:
            msg = "cannot set value on the root group itself"
            raise ValueError(msg)

        # Walk all but the last segment, pivoting on the current node's type.
        # Collect the GroupNodes on the way so a successful write can
        # activate any *omitted* optional group the edit passed through.
        node: Any = self.root
        walked_groups: list[GroupNode] = []
        union_contexts: list[UnionValidationContext] = []
        for index, seg in enumerate(path_obj.segments[:-1]):
            if isinstance(node, GroupNode):
                walked_groups.append(node)
            if isinstance(node, UnionNode):
                union_contexts.append((node, tuple(path_obj.segments[index:])))
            node = self._descend(node, seg)
        if isinstance(node, GroupNode):
            walked_groups.append(node)

        # Resolve the terminal segment to a target node.
        last = path_obj.segments[-1]
        if isinstance(node, UnionNode):
            union_contexts.append((node, (last,)))
        target = self._descend(node, last)
        field_owner: GroupNode | None = None
        field_name: str | None = None
        if isinstance(last, str):
            if isinstance(node, GroupNode):
                field_owner = node
                field_name = last
            elif isinstance(node, UnionNode) and isinstance(node.selected, GroupNode):
                field_owner = node.selected
                field_name = last

        def validate_field_decorators(candidate_value: Any) -> list[str]:
            if field_owner is None or field_name is None:
                return []
            return _validate_model_field_validators_against_group(
                field_owner,
                field_name,
                candidate_value,
            )

        if isinstance(target, GroupNode):
            if value is None:
                if target.required and not target.nullable:
                    target.error = "value is required"
                    return ValidationResult.fail([target.error])
                errors = _validate_transforming_python_value_against_node(target, None)
                if errors:
                    target.error = errors[0]
                    return ValidationResult.fail(errors)
                if target.omitted and not target.required:
                    return ValidationResult.ok()
                candidate_target = target.model_copy(deep=True)
                _reset_group_to_schema_defaults(
                    candidate_target,
                    registry=self.registry,
                )
                candidate_target.omitted = True
                candidate_target.emit_null = target.nullable
                union_errors = _validate_union_contexts_with_replacement(
                    union_contexts,
                    candidate_target,
                )
                if union_errors:
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
                field_errors = validate_field_decorators(candidate_target.to_python())
                if field_errors:
                    target.error = field_errors[0]
                    return ValidationResult.fail(field_errors)

                snapshot_result = self._push_current_snapshot()
                if not snapshot_result.ok:
                    return snapshot_result
                _reset_group_to_schema_defaults(target, registry=self.registry)
                target.omitted = True
                target.emit_null = target.nullable
                for group in walked_groups:
                    if group.omitted:
                        group.omitted = False
                if self.draft_path is not None:
                    _snap.draft_save(self, self.draft_path)
                return ValidationResult.ok()

            result, fields = self._build_group_fields(target, value)
            if not result.ok:
                target.error = result.errors[0] if result.errors else "invalid"
                return result
            candidate_target = target.model_copy(
                update={"fields": fields, "omitted": False, "emit_null": False}
            )
            union_errors = _validate_union_contexts_with_replacement(
                union_contexts,
                candidate_target,
            )
            if union_errors:
                target.error = union_errors[0]
                return ValidationResult.fail(union_errors)

            alias_sync_actions = _alias_path_sync_actions(
                walked_groups,
                target,
                candidate_target.to_python(),
            )
            sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
            if sync_errors:
                target.error = sync_errors[0]
                return ValidationResult.fail(sync_errors)
            field_errors = validate_field_decorators(candidate_target.to_python())
            if field_errors:
                target.error = field_errors[0]
                return ValidationResult.fail(field_errors)

            snapshot_result = self._push_current_snapshot()
            if not snapshot_result.ok:
                return snapshot_result
            target.fields = fields
            target.omitted = False
            target.emit_null = False
            target.error = None
            _apply_alias_path_sync_actions(alias_sync_actions)
            for group in walked_groups:
                if group.omitted:
                    group.omitted = False
            if self.draft_path is not None:
                _snap.draft_save(self, self.draft_path)
            return ValidationResult.ok()

        write_target = target
        if isinstance(target, UnionNode):
            if value is None and target.nullable:
                errors = _validate_transforming_python_value_against_node(target, None)
                if errors:
                    target.error = errors[0]
                    return ValidationResult.fail(errors)
                if target.selected is None and target.emit_null:
                    return ValidationResult.ok()
                union_errors = _validate_union_selection_with_contexts(
                    target,
                    None,
                    None,
                    union_contexts,
                )
                if union_errors:
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
                field_errors = validate_field_decorators(None)
                if field_errors:
                    target.error = field_errors[0]
                    return ValidationResult.fail(field_errors)

                snapshot_result = self._push_current_snapshot()
                if not snapshot_result.ok:
                    return snapshot_result
                target.selected_index = None
                target.selected = None
                target.emit_null = True
                target.error = None
                for group in walked_groups:
                    if group.omitted:
                        group.omitted = False
                if self.draft_path is not None:
                    _snap.draft_save(self, self.draft_path)
                return ValidationResult.ok()
            if target.selected is None:
                result, variant_index, selected = self._build_union_variant_for_value(
                    target,
                    value,
                )
                if not result.ok:
                    target.error = result.errors[0] if result.errors else "invalid"
                    return result
                union_errors = _validate_union_selection_with_contexts(
                    target,
                    variant_index,
                    selected,
                    union_contexts,
                )
                if union_errors:
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
                field_errors = validate_field_decorators(
                    None if selected is None else selected.to_python()
                )
                if field_errors:
                    target.error = field_errors[0]
                    return ValidationResult.fail(field_errors)

                snapshot_result = self._push_current_snapshot()
                if not snapshot_result.ok:
                    return snapshot_result
                target.selected_index = variant_index
                target.selected = selected
                target.emit_null = False
                target.error = None
                for group in walked_groups:
                    if group.omitted:
                        group.omitted = False
                if self.draft_path is not None:
                    _snap.draft_save(self, self.draft_path)
                return ValidationResult.ok()
            write_target = target.selected
            if (
                not isinstance(write_target, (GroupNode, SequenceNode, MappingNode))
                and not hasattr(write_target, "value")
            ):
                return ValidationResult.fail(
                    ["selected union variant is not directly editable"]
                )

        if isinstance(write_target, GroupNode):
            if value is None:
                if write_target.required:
                    write_target.error = "value is required"
                    target.error = write_target.error
                    return ValidationResult.fail([write_target.error])
                errors = _validate_transforming_python_value_against_node(
                    write_target,
                    None,
                )
                if errors:
                    write_target.error = errors[0]
                    target.error = errors[0]
                    return ValidationResult.fail(errors)
                if write_target.omitted:
                    return ValidationResult.ok()
                candidate_selected = write_target.model_copy(deep=True)
                _reset_group_to_schema_defaults(
                    candidate_selected,
                    registry=self.registry,
                )
                candidate_selected.omitted = True
                candidate_selected.emit_null = write_target.nullable
                union_errors = _validate_union_contexts_with_replacement(
                    union_contexts,
                    candidate_selected,
                )
                if union_errors:
                    write_target.error = union_errors[0]
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
                field_errors = validate_field_decorators(candidate_selected.to_python())
                if field_errors:
                    write_target.error = field_errors[0]
                    target.error = field_errors[0]
                    return ValidationResult.fail(field_errors)

                snapshot_result = self._push_current_snapshot()
                if not snapshot_result.ok:
                    return snapshot_result
                _reset_group_to_schema_defaults(
                    write_target,
                    registry=self.registry,
                )
                write_target.omitted = True
                write_target.emit_null = write_target.nullable
            else:
                result, fields = self._build_group_fields(write_target, value)
                if not result.ok:
                    message = result.errors[0] if result.errors else "invalid"
                    write_target.error = message
                    target.error = message
                    return result

                if isinstance(target, UnionNode):
                    candidate_selected = write_target.model_copy(
                        update={"fields": fields, "omitted": False, "emit_null": False}
                    )
                    union_errors = _validate_union_selection_with_contexts(
                        target,
                        target.selected_index,
                        candidate_selected,
                        union_contexts,
                    )
                    if union_errors:
                        write_target.error = union_errors[0]
                        target.error = union_errors[0]
                        return ValidationResult.fail(union_errors)
                else:
                    candidate_selected = write_target.model_copy(
                        update={"fields": fields, "omitted": False, "emit_null": False}
                    )
                    union_errors = _validate_union_contexts_with_replacement(
                        union_contexts,
                        candidate_selected,
                    )
                    if union_errors:
                        write_target.error = union_errors[0]
                        target.error = union_errors[0]
                        return ValidationResult.fail(union_errors)

                alias_sync_actions = _alias_path_sync_actions(
                    walked_groups,
                    write_target,
                    candidate_selected.to_python(),
                )
                sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
                if sync_errors:
                    write_target.error = sync_errors[0]
                    target.error = sync_errors[0]
                    return ValidationResult.fail(sync_errors)
                field_errors = validate_field_decorators(candidate_selected.to_python())
                if field_errors:
                    write_target.error = field_errors[0]
                    target.error = field_errors[0]
                    return ValidationResult.fail(field_errors)

                snapshot_result = self._push_current_snapshot()
                if not snapshot_result.ok:
                    return snapshot_result
                write_target.fields = fields
                write_target.omitted = False
                write_target.emit_null = False
                write_target.error = None
                _apply_alias_path_sync_actions(alias_sync_actions)
            for group in walked_groups:
                if group.omitted:
                    group.omitted = False
            if isinstance(target, UnionNode):
                target.emit_null = False
                target.error = None
            if self.draft_path is not None:
                _snap.draft_save(self, self.draft_path)
            return ValidationResult.ok()

        if isinstance(write_target, SequenceNode):
            if value is None and write_target.nullable:
                errors = _validate_transforming_python_value_against_node(
                    write_target,
                    None,
                )
                if errors:
                    write_target.error = errors[0]
                    target.error = errors[0]
                    return ValidationResult.fail(errors)
                if write_target.omitted and write_target.emit_null:
                    return ValidationResult.ok()
                candidate_selected = write_target.model_copy(
                    update={"items": [], "omitted": True, "emit_null": True}
                )
                union_errors = _validate_union_contexts_with_replacement(
                    union_contexts,
                    candidate_selected,
                )
                if union_errors:
                    write_target.error = union_errors[0]
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
                field_errors = validate_field_decorators(candidate_selected.to_python())
                if field_errors:
                    write_target.error = field_errors[0]
                    target.error = field_errors[0]
                    return ValidationResult.fail(field_errors)

                snapshot_result = self._push_current_snapshot()
                if not snapshot_result.ok:
                    return snapshot_result
                write_target.items = []
                write_target.omitted = True
                write_target.emit_null = True
                write_target.error = None
                for group in walked_groups:
                    if group.omitted:
                        group.omitted = False
                if isinstance(target, UnionNode):
                    target.emit_null = False
                    target.error = None
                if self.draft_path is not None:
                    _snap.draft_save(self, self.draft_path)
                return ValidationResult.ok()

            result, items = self._build_sequence_items(write_target, value)
            if not result.ok:
                message = result.errors[0] if result.errors else "invalid"
                write_target.error = message
                target.error = message
                return result

            if isinstance(target, UnionNode):
                candidate_selected = write_target.model_copy(
                    update={"items": items, "omitted": False, "emit_null": False}
                )
                union_errors = _validate_union_selection_with_contexts(
                    target,
                    target.selected_index,
                    candidate_selected,
                    union_contexts,
                )
                if union_errors:
                    write_target.error = union_errors[0]
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
            else:
                candidate_selected = write_target.model_copy(
                    update={"items": items, "omitted": False, "emit_null": False}
                )
                union_errors = _validate_union_contexts_with_replacement(
                    union_contexts,
                    candidate_selected,
                )
                if union_errors:
                    write_target.error = union_errors[0]
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)

            alias_sync_actions = _alias_path_sync_actions(
                walked_groups,
                write_target,
                candidate_selected.to_python(),
            )
            sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
            if sync_errors:
                write_target.error = sync_errors[0]
                target.error = sync_errors[0]
                return ValidationResult.fail(sync_errors)
            field_errors = validate_field_decorators(candidate_selected.to_python())
            if field_errors:
                write_target.error = field_errors[0]
                target.error = field_errors[0]
                return ValidationResult.fail(field_errors)

            snapshot_result = self._push_current_snapshot()
            if not snapshot_result.ok:
                return snapshot_result
            write_target.items = items
            write_target.omitted = False
            write_target.emit_null = False
            write_target.error = None
            _apply_alias_path_sync_actions(alias_sync_actions)
            for group in walked_groups:
                if group.omitted:
                    group.omitted = False
            if isinstance(target, UnionNode):
                target.emit_null = False
                target.error = None
            if self.draft_path is not None:
                _snap.draft_save(self, self.draft_path)
            return ValidationResult.ok()

        if isinstance(write_target, MappingNode):
            if value is None and write_target.nullable:
                errors = _validate_transforming_python_value_against_node(
                    write_target,
                    None,
                )
                if errors:
                    write_target.error = errors[0]
                    target.error = errors[0]
                    return ValidationResult.fail(errors)
                if write_target.omitted and write_target.emit_null:
                    return ValidationResult.ok()
                candidate_selected = write_target.model_copy(
                    update={"entries": [], "omitted": True, "emit_null": True}
                )
                union_errors = _validate_union_contexts_with_replacement(
                    union_contexts,
                    candidate_selected,
                )
                if union_errors:
                    write_target.error = union_errors[0]
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
                field_errors = validate_field_decorators(candidate_selected.to_python())
                if field_errors:
                    write_target.error = field_errors[0]
                    target.error = field_errors[0]
                    return ValidationResult.fail(field_errors)

                snapshot_result = self._push_current_snapshot()
                if not snapshot_result.ok:
                    return snapshot_result
                write_target.entries = []
                write_target.omitted = True
                write_target.emit_null = True
                write_target.error = None
                for group in walked_groups:
                    if group.omitted:
                        group.omitted = False
                if isinstance(target, UnionNode):
                    target.emit_null = False
                    target.error = None
                if self.draft_path is not None:
                    _snap.draft_save(self, self.draft_path)
                return ValidationResult.ok()

            result, entries = self._build_mapping_entries(write_target, value)
            if not result.ok:
                message = result.errors[0] if result.errors else "invalid"
                write_target.error = message
                target.error = message
                return result

            if isinstance(target, UnionNode):
                candidate_selected = write_target.model_copy(
                    update={"entries": entries, "omitted": False, "emit_null": False}
                )
                union_errors = _validate_union_selection_with_contexts(
                    target,
                    target.selected_index,
                    candidate_selected,
                    union_contexts,
                )
                if union_errors:
                    write_target.error = union_errors[0]
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)
            else:
                candidate_selected = write_target.model_copy(
                    update={"entries": entries, "omitted": False, "emit_null": False}
                )
                union_errors = _validate_union_contexts_with_replacement(
                    union_contexts,
                    candidate_selected,
                )
                if union_errors:
                    write_target.error = union_errors[0]
                    target.error = union_errors[0]
                    return ValidationResult.fail(union_errors)

            alias_sync_actions = _alias_path_sync_actions(
                walked_groups,
                write_target,
                candidate_selected.to_python(),
            )
            sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
            if sync_errors:
                write_target.error = sync_errors[0]
                target.error = sync_errors[0]
                return ValidationResult.fail(sync_errors)
            field_errors = validate_field_decorators(candidate_selected.to_python())
            if field_errors:
                write_target.error = field_errors[0]
                target.error = field_errors[0]
                return ValidationResult.fail(field_errors)

            snapshot_result = self._push_current_snapshot()
            if not snapshot_result.ok:
                return snapshot_result
            write_target.entries = entries
            write_target.omitted = False
            write_target.emit_null = False
            write_target.error = None
            _apply_alias_path_sync_actions(alias_sync_actions)
            for group in walked_groups:
                if group.omitted:
                    group.omitted = False
            if isinstance(target, UnionNode):
                target.emit_null = False
                target.error = None
            if self.draft_path is not None:
                _snap.draft_save(self, self.draft_path)
            return ValidationResult.ok()

        errors = _validate_value_against_node(write_target, value)
        if errors:
            if isinstance(target, UnionNode):
                result, variant_index, selected = self._build_union_variant_for_value(
                    target,
                    value,
                )
                if result.ok:
                    union_errors = _validate_union_selection_with_contexts(
                        target,
                        variant_index,
                        selected,
                        union_contexts,
                    )
                    if union_errors:
                        write_target.error = union_errors[0]
                        target.error = union_errors[0]
                        return ValidationResult.fail(union_errors)
                    field_errors = validate_field_decorators(
                        None if selected is None else selected.to_python()
                    )
                    if field_errors:
                        write_target.error = field_errors[0]
                        target.error = field_errors[0]
                        return ValidationResult.fail(field_errors)
                    snapshot_result = self._push_current_snapshot()
                    if not snapshot_result.ok:
                        return snapshot_result
                    target.selected_index = variant_index
                    target.selected = selected
                    target.emit_null = False
                    target.error = None
                    for group in walked_groups:
                        if group.omitted:
                            group.omitted = False
                    if self.draft_path is not None:
                        _snap.draft_save(self, self.draft_path)
                    return ValidationResult.ok()
                write_target.error = errors[0]
                target.error = result.errors[0] if result.errors else errors[0]
                return result
            write_target.error = errors[0]
            target.error = errors[0]
            return ValidationResult.fail(list(errors))

        if isinstance(target, UnionNode):
            candidate_selected = cast("Any", write_target).model_copy(
                update={"value": value}
            )
            union_errors = _validate_union_selection_with_contexts(
                target,
                target.selected_index,
                candidate_selected,
                union_contexts,
            )
            if union_errors:
                write_target.error = union_errors[0]
                target.error = union_errors[0]
                return ValidationResult.fail(union_errors)
        else:
            candidate_selected = cast("Any", write_target).model_copy(
                update={
                    "value": value,
                    "emit_null": value is None and write_target.nullable,
                }
            )
            union_errors = _validate_union_contexts_with_replacement(
                union_contexts,
                candidate_selected,
            )
            if union_errors:
                write_target.error = union_errors[0]
                target.error = union_errors[0]
                return ValidationResult.fail(union_errors)

        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            write_target,
            value,
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            write_target.error = sync_errors[0]
            target.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = validate_field_decorators(candidate_selected.to_python())
        if field_errors:
            write_target.error = field_errors[0]
            target.error = field_errors[0]
            return ValidationResult.fail(field_errors)

        # Validation passed: snapshot before mutating so undo can revert.
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        editable_target = cast("Any", write_target)
        editable_target.value = value
        editable_target.emit_null = value is None and editable_target.nullable
        editable_target.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        # Editing any descendant activates omitted optional groups on the
        # path — from now on the group materializes instead of None.
        for group in walked_groups:
            if group.omitted:
                group.omitted = False
        if isinstance(target, UnionNode):
            target.emit_null = False
            target.error = None
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    def _descend(self, node: Any, seg: Any) -> Any:
        """Navigate one path segment into ``node``.

        Pivots on ``node``'s type:
        - GroupNode + str → child by name
        - SequenceNode + int → items[seg]
        - MappingNode + int → entries[seg][1] (the value node)

        Raises KeyError on any mismatch (out-of-range index, unknown name,
        or type/segment mismatch).
        """
        if isinstance(node, GroupNode) and isinstance(seg, str):
            child = node.find(seg)
            if child is None:
                msg = f"no field named {seg!r} at this level"
                raise KeyError(msg)
            return child
        if isinstance(node, SequenceNode) and isinstance(seg, int):
            if not (0 <= seg < len(node.items)):
                msg = f"index {seg} out of range for sequence of length {len(node.items)}"
                raise KeyError(msg)
            return node.items[seg]
        if isinstance(node, MappingNode) and isinstance(seg, int):
            if not (0 <= seg < len(node.entries)):
                msg = f"index {seg} out of range for mapping of length {len(node.entries)}"
                raise KeyError(msg)
            # Index into mapping selects the value side of the pair —
            # rename_key handles the key side via its dedicated mutation.
            return node.entries[seg][1]
        if isinstance(node, UnionNode):
            if node.selected is None:
                msg = "cannot navigate into a union with no selected variant"
                raise KeyError(msg)
            return self._descend(node.selected, seg)
        msg = (
            f"cannot navigate segment {seg!r} into {type(node).__name__} "
            f"(no rule for ({type(node).__name__}, {type(seg).__name__}))"
        )
        raise KeyError(msg)

    def _resolve_path(self, path: str) -> Any:
        """Resolve ``path`` to a node using the same descent rules as set_value."""
        node, _contexts = self._resolve_path_with_union_contexts(path)
        return node

    def _resolve_path_with_union_contexts(
        self,
        path: str,
    ) -> tuple[Any, list[UnionValidationContext]]:
        node, contexts, _walked_groups = self._resolve_path_with_mutation_contexts(path)
        return node, contexts

    def _resolve_path_with_mutation_contexts(
        self,
        path: str,
    ) -> tuple[Any, list[UnionValidationContext], list[GroupNode]]:
        from pydantic_studio.tree.paths import Path as _Path

        path_obj = _Path.parse(path)
        contexts: list[UnionValidationContext] = []
        walked_groups: list[GroupNode] = []
        if not path_obj.segments:
            return self.root, contexts, walked_groups
        node: Any = self.root
        for index, seg in enumerate(path_obj.segments):
            if isinstance(node, GroupNode):
                walked_groups.append(node)
            if isinstance(node, UnionNode):
                contexts.append((node, tuple(path_obj.segments[index:])))
            node = self._descend(node, seg)
        return node, contexts, walked_groups

    @staticmethod
    def _activate_omitted_groups(walked_groups: list[GroupNode]) -> None:
        for group in walked_groups:
            if group.omitted:
                group.omitted = False

    def _walk_to_sequence(self, path: str) -> SequenceNode:
        """Resolve ``path`` and return the SequenceNode at that location."""

        node = self._resolve_path(path)
        if not isinstance(node, SequenceNode):
            msg = f"{path!r} is not a SequenceNode"
            raise TypeError(msg)
        return node

    def _walk_to_sequence_with_union_contexts(
        self,
        path: str,
    ) -> tuple[SequenceNode, list[UnionValidationContext], list[GroupNode]]:
        node, contexts, walked_groups = self._resolve_path_with_mutation_contexts(path)
        if isinstance(node, UnionNode) and isinstance(node.selected, SequenceNode):
            contexts.append((node, ()))
            return node.selected, contexts, walked_groups
        if not isinstance(node, SequenceNode):
            msg = f"{path!r} is not a SequenceNode"
            raise TypeError(msg)
        return node, contexts, walked_groups

    @staticmethod
    def _validate_sequence_length(seq: SequenceNode, new_length: int) -> ValidationResult:
        errors: list[str] = []
        if seq.min_length is not None and new_length < seq.min_length:
            errors.append(f"length must be >= {seq.min_length}")
        if seq.max_length is not None and new_length > seq.max_length:
            errors.append(f"length must be <= {seq.max_length}")
        if errors:
            return ValidationResult.fail(errors)
        return ValidationResult.ok()

    @staticmethod
    def _validate_index_argument(name: str, value: Any) -> ValidationResult:
        if isinstance(value, bool) or not isinstance(value, int):
            return ValidationResult.fail([f"{name} must be an integer"])
        return ValidationResult.ok()

    @staticmethod
    def _find_node_builder(
        registry: Any,
        type_: Any,
    ) -> tuple[ValidationResult, Any | None]:
        from pydantic_studio.exceptions import NoBuilderError

        try:
            return ValidationResult.ok(), registry.find(type_)
        except NoBuilderError as exc:
            return ValidationResult.fail([str(exc)]), None

    def _build_union_variant_for_value(
        self,
        union: UnionNode,
        value: Any,
    ) -> tuple[ValidationResult, int | None, AnyNode | None]:
        from pydantic_studio.types.transforms import field_info_from_annotation

        errors_by_variant: list[str] = []
        for index, type_name in enumerate(union.variant_type_names):
            variant_type = _union_variant_annotation(union, index)
            builder_result, builder = self._find_node_builder(
                self.registry,
                variant_type,
            )
            if not builder_result.ok:
                detail = ", ".join(builder_result.errors)
                errors_by_variant.append(f"variant {index} ({type_name}): {detail}")
                continue
            assert builder is not None
            selected, errors = _build_seeded_node(
                builder,
                variant_type,
                field_info_from_annotation(variant_type),
                value,
                registry=self.registry,
            )
            if not errors and selected is not None:
                return ValidationResult.ok(), index, selected
            detail = ", ".join(errors) if errors else "did not build a selected node"
            errors_by_variant.append(f"variant {index} ({type_name}): {detail}")

        return (
            ValidationResult.fail(
                ["no union variant accepted value: " + "; ".join(errors_by_variant)]
            ),
            None,
            None,
        )

    def _build_group_fields(
        self, group: GroupNode, value: Any
    ) -> tuple[ValidationResult, list[AnyNode]]:
        from pydantic.fields import FieldInfo

        builder = self.registry.find(group.schema_class)
        field_info = group.validation_field_info or FieldInfo(annotation=group.schema_class)
        candidate, errors = _build_seeded_node(
            builder,
            group.schema_class,
            field_info,
            value,
            registry=self.registry,
        )
        if errors:
            return ValidationResult.fail(errors), []
        if not isinstance(candidate, GroupNode):
            return ValidationResult.fail(
                [f"{group.schema_class.__name__} did not build a group node"]
            ), []
        return ValidationResult.ok(), candidate.fields

    def _build_sequence_items(
        self, seq: SequenceNode, value: Any
    ) -> tuple[ValidationResult, list[AnyNode]]:
        from pydantic_studio.types.transforms import field_info_from_annotation

        errors = list(seq.validate_value(value))
        if errors:
            return ValidationResult.fail(errors), []

        values = list(value)
        length_result = self._validate_sequence_length(seq, len(values))
        if not length_result.ok:
            return length_result, []

        if seq.origin == "tuple_fixed":
            expected_length = None
            if seq.slot_annotations is not None:
                expected_length = len(seq.slot_annotations)
            elif seq.slot_type_names is not None:
                expected_length = len(seq.slot_type_names)
            if expected_length is None:
                return ValidationResult.fail(["fixed tuple has no slot_type_names"]), []
            if expected_length != len(values):
                return ValidationResult.fail(
                    [f"length must be exactly {expected_length}"]
                ), []

        items: list[AnyNode] = []
        for index, raw_value in enumerate(values):
            item_type = _sequence_item_annotation(seq, index)
            if item_type is None:
                return ValidationResult.fail(["sequence has no item_type_name"]), []
            item_field = field_info_from_annotation(item_type)
            item_builder_result, item_builder = self._find_node_builder(
                self.registry,
                item_type,
            )
            if not item_builder_result.ok:
                return item_builder_result, []
            assert item_builder is not None
            try:
                probe = item_builder.build(item_type, item_field, None)
            except Exception as exc:
                errors.extend(
                    f"[{index}]: {message}"
                    for message in _validation_error_messages(exc)
                )
                continue

            _attach_runtime_annotations_to_node(probe, item_type, item_field)
            try:
                value_errors = _validate_seed_against_node(
                    probe,
                    raw_value,
                    registry=self.registry,
                    none_is_absent=False,
                )
            except Exception as exc:
                value_errors = _validation_error_messages(exc)
            if value_errors:
                errors.extend(f"[{index}]: {message}" for message in value_errors)
                continue

            try:
                child = item_builder.build(item_type, item_field, raw_value)
            except Exception as exc:
                errors.extend(
                    f"[{index}]: {message}"
                    for message in _validation_error_messages(exc)
                )
                continue

            _attach_runtime_annotations_to_node(child, item_type, item_field)
            child.name = str(index)
            items.append(child)

        if errors:
            return ValidationResult.fail(errors), []
        container_errors = _validate_sequence_items_against_node(seq, items)
        if container_errors:
            return ValidationResult.fail(container_errors), []
        return ValidationResult.ok(), items

    def add_item(self, path: str, value: Any = _UNSET_VALUE) -> ValidationResult:
        """Append a default child to the SequenceNode at ``path``."""
        from pydantic_studio.tree import snapshots as _snap
        from pydantic_studio.types.transforms import field_info_from_annotation

        seq, union_contexts, walked_groups = self._walk_to_sequence_with_union_contexts(path)
        if seq.origin == "tuple_fixed":
            return ValidationResult.fail(["cannot add to a fixed-length tuple"])
        item_type = _sequence_item_annotation(seq, len(seq.items))
        if item_type is None:
            return ValidationResult.fail(["sequence has no item_type_name"])
        length_result = self._validate_sequence_length(seq, len(seq.items) + 1)
        if not length_result.ok:
            return length_result
        # Resolve + build BEFORE snapshotting — failure here must not pollute
        # the undo history (mirrors the validate-first contract of set_value).
        builder_result, builder = self._find_node_builder(self.registry, item_type)
        if not builder_result.ok:
            return builder_result
        assert builder is not None
        item_field = field_info_from_annotation(item_type)
        child, errors = _build_seeded_node(
            builder,
            item_type,
            item_field,
            value,
            registry=self.registry,
        )
        if errors:
            return ValidationResult.fail(errors)
        if child is None:
            return ValidationResult.fail(["sequence item did not build a child node"])
        new_items = [*seq.items, child]
        container_errors = _validate_sequence_items_against_node(seq, new_items)
        if container_errors:
            return ValidationResult.fail(container_errors)
        candidate_seq = seq.model_copy(
            update={"items": new_items, "omitted": False, "emit_null": False}
        )
        union_errors = _validate_union_contexts_with_replacement(
            union_contexts,
            candidate_seq,
        )
        if union_errors:
            seq.error = union_errors[0]
            return ValidationResult.fail(union_errors)
        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            seq.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        if field_errors:
            seq.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        child.name = str(len(seq.items))
        seq.items = new_items
        seq.omitted = False
        seq.emit_null = False
        seq.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    def remove_item(self, path: str, index: int) -> ValidationResult:
        """Remove the child at ``index`` from the SequenceNode at ``path``."""
        from pydantic_studio.tree import snapshots as _snap

        seq, union_contexts, walked_groups = self._walk_to_sequence_with_union_contexts(path)
        index_result = self._validate_index_argument("index", index)
        if not index_result.ok:
            return index_result
        if not (0 <= index < len(seq.items)):
            return ValidationResult.fail([f"index {index} out of range"])
        length_result = self._validate_sequence_length(seq, len(seq.items) - 1)
        if not length_result.ok:
            return length_result
        new_items = [it for i, it in enumerate(seq.items) if i != index]
        container_errors = _validate_sequence_items_against_node(seq, new_items)
        if container_errors:
            return ValidationResult.fail(container_errors)
        candidate_seq = seq.model_copy(
            update={"items": new_items, "omitted": False, "emit_null": False}
        )
        union_errors = _validate_union_contexts_with_replacement(
            union_contexts,
            candidate_seq,
        )
        if union_errors:
            seq.error = union_errors[0]
            return ValidationResult.fail(union_errors)
        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            seq.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        if field_errors:
            seq.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        for i, it in enumerate(new_items):
            it.name = str(i)
        seq.items = new_items
        seq.omitted = False
        seq.emit_null = False
        seq.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    def insert_item(
        self, path: str, index: int, value: Any = _UNSET_VALUE
    ) -> ValidationResult:
        """Insert a new child at ``index`` in the SequenceNode at ``path``."""
        from pydantic_studio.tree import snapshots as _snap
        from pydantic_studio.types.transforms import field_info_from_annotation

        seq, union_contexts, walked_groups = self._walk_to_sequence_with_union_contexts(path)
        if seq.origin == "tuple_fixed":
            return ValidationResult.fail(
                ["cannot insert into a fixed-length tuple"]
            )
        index_result = self._validate_index_argument("index", index)
        if not index_result.ok:
            return index_result
        if not (0 <= index <= len(seq.items)):
            return ValidationResult.fail([f"index {index} out of range"])
        item_type = _sequence_item_annotation(seq, index)
        if item_type is None:
            return ValidationResult.fail(["sequence has no item_type_name"])
        length_result = self._validate_sequence_length(seq, len(seq.items) + 1)
        if not length_result.ok:
            return length_result
        builder_result, builder = self._find_node_builder(self.registry, item_type)
        if not builder_result.ok:
            return builder_result
        assert builder is not None
        item_field = field_info_from_annotation(item_type)
        child, errors = _build_seeded_node(
            builder,
            item_type,
            item_field,
            value,
            registry=self.registry,
        )
        if errors:
            return ValidationResult.fail(errors)
        if child is None:
            return ValidationResult.fail(["sequence item did not build a child node"])
        new_items = [*seq.items[:index], child, *seq.items[index:]]
        container_errors = _validate_sequence_items_against_node(seq, new_items)
        if container_errors:
            return ValidationResult.fail(container_errors)
        candidate_seq = seq.model_copy(
            update={"items": new_items, "omitted": False, "emit_null": False}
        )
        union_errors = _validate_union_contexts_with_replacement(
            union_contexts,
            candidate_seq,
        )
        if union_errors:
            seq.error = union_errors[0]
            return ValidationResult.fail(union_errors)
        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            seq.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        if field_errors:
            seq.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        for i, it in enumerate(new_items):
            it.name = str(i)
        seq.items = new_items
        seq.omitted = False
        seq.emit_null = False
        seq.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    def move_item(
        self, path: str, from_index: int, to_index: int
    ) -> ValidationResult:
        """Move the child at ``from_index`` to ``to_index`` in the SequenceNode at ``path``."""
        from pydantic_studio.tree import snapshots as _snap

        seq, union_contexts, walked_groups = self._walk_to_sequence_with_union_contexts(path)
        from_index_result = self._validate_index_argument("from_index", from_index)
        if not from_index_result.ok:
            return from_index_result
        to_index_result = self._validate_index_argument("to_index", to_index)
        if not to_index_result.ok:
            return to_index_result
        if not (0 <= from_index < len(seq.items)):
            return ValidationResult.fail(
                [f"from_index {from_index} out of range"]
            )
        if not (0 <= to_index < len(seq.items)):
            return ValidationResult.fail(
                [f"to_index {to_index} out of range"]
            )
        if from_index == to_index:
            return ValidationResult.ok()
        items = list(seq.items)
        item = items.pop(from_index)
        items.insert(to_index, item)
        container_errors = _validate_sequence_items_against_node(seq, items)
        if container_errors:
            return ValidationResult.fail(container_errors)
        candidate_seq = seq.model_copy(
            update={"items": items, "omitted": False, "emit_null": False}
        )
        union_errors = _validate_union_contexts_with_replacement(
            union_contexts,
            candidate_seq,
        )
        if union_errors:
            seq.error = union_errors[0]
            return ValidationResult.fail(union_errors)
        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            seq.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            seq,
            candidate_seq.to_python(),
        )
        if field_errors:
            seq.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        for i, it in enumerate(items):
            it.name = str(i)
        seq.items = items
        seq.omitted = False
        seq.emit_null = False
        seq.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    def _walk_to_mapping(self, path: str) -> MappingNode:
        """Resolve ``path`` and return the MappingNode at that location."""

        node = self._resolve_path(path)
        if not isinstance(node, MappingNode):
            msg = f"{path!r} is not a MappingNode"
            raise TypeError(msg)
        return node

    def _walk_to_mapping_with_union_contexts(
        self,
        path: str,
    ) -> tuple[MappingNode, list[UnionValidationContext], list[GroupNode]]:
        node, contexts, walked_groups = self._resolve_path_with_mutation_contexts(path)
        if isinstance(node, UnionNode) and isinstance(node.selected, MappingNode):
            contexts.append((node, ()))
            return node.selected, contexts, walked_groups
        if not isinstance(node, MappingNode):
            msg = f"{path!r} is not a MappingNode"
            raise TypeError(msg)
        return node, contexts, walked_groups

    @staticmethod
    def _validate_mapping_length(mp: MappingNode, new_length: int) -> ValidationResult:
        errors: list[str] = []
        if mp.min_length is not None and new_length < mp.min_length:
            errors.append(f"length must be >= {mp.min_length}")
        if mp.max_length is not None and new_length > mp.max_length:
            errors.append(f"length must be <= {mp.max_length}")
        if errors:
            return ValidationResult.fail(errors)
        return ValidationResult.ok()

    @staticmethod
    def _validate_mapping_unique_key(
        mp: MappingNode, key: Any, exclude_index: int | None = None
    ) -> ValidationResult:
        for index, (key_node, _value_node) in enumerate(mp.entries):
            if exclude_index is not None and index == exclude_index:
                continue
            try:
                duplicate = key_node.to_python() == key
            except Exception as exc:
                return ValidationResult.fail(
                    [f"could not compare mapping key {key!r}: {exc}"]
                )
            if duplicate:
                return ValidationResult.fail([f"duplicate key {key!r}"])
        return ValidationResult.ok()

    def _build_mapping_entries(
        self, mp: MappingNode, value: Any
    ) -> tuple[ValidationResult, list[tuple[AnyNode, AnyNode]]]:
        from pydantic_studio.types.transforms import field_info_from_annotation

        errors = list(mp.validate_value(value))
        if errors:
            return ValidationResult.fail(errors), []

        length_result = self._validate_mapping_length(mp, len(value))
        if not length_result.ok:
            return length_result, []

        key_type = _mapping_key_annotation(mp)
        value_type = _mapping_value_annotation(mp)
        key_builder: Any | None = None
        value_builder: Any | None = None
        key_field = field_info_from_annotation(key_type)
        value_field = field_info_from_annotation(value_type)

        entries: list[tuple[AnyNode, AnyNode]] = []
        normalized_keys: list[Any] = []
        for raw_key, raw_value in value.items():
            if key_builder is None:
                key_builder_result, key_builder = self._find_node_builder(
                    self.registry,
                    key_type,
                )
                if not key_builder_result.ok:
                    return key_builder_result, []
                assert key_builder is not None
            if value_builder is None:
                value_builder_result, value_builder = self._find_node_builder(
                    self.registry,
                    value_type,
                )
                if not value_builder_result.ok:
                    return value_builder_result, []
                assert value_builder is not None
            try:
                key_probe = key_builder.build(key_type, key_field, None)
            except Exception as exc:
                errors.extend(
                    f"key {raw_key!r}: {message}"
                    for message in _validation_error_messages(exc)
                )
                continue
            _attach_runtime_annotations_to_node(key_probe, key_type, key_field)
            try:
                key_errors = _validate_seed_against_node(
                    key_probe,
                    raw_key,
                    registry=self.registry,
                    none_is_absent=False,
                )
            except Exception as exc:
                key_errors = _validation_error_messages(exc)
            if key_errors:
                errors.extend(f"key {raw_key!r}: {message}" for message in key_errors)
                continue
            try:
                key_node = key_builder.build(key_type, key_field, raw_key)
            except Exception as exc:
                errors.extend(
                    f"key {raw_key!r}: {message}"
                    for message in _validation_error_messages(exc)
                )
                continue

            _attach_runtime_annotations_to_node(key_node, key_type, key_field)
            normalized_key = key_node.to_python()
            try:
                duplicate = any(
                    existing_key == normalized_key for existing_key in normalized_keys
                )
            except Exception as exc:
                errors.append(f"could not compare mapping key {normalized_key!r}: {exc}")
                continue
            if duplicate:
                errors.append(f"duplicate key {normalized_key!r}")
                continue

            try:
                value_probe = value_builder.build(value_type, value_field, None)
            except Exception as exc:
                errors.extend(
                    f"[{raw_key!r}]: {message}"
                    for message in _validation_error_messages(exc)
                )
                continue
            _attach_runtime_annotations_to_node(value_probe, value_type, value_field)
            try:
                value_errors = _validate_seed_against_node(
                    value_probe,
                    raw_value,
                    registry=self.registry,
                    none_is_absent=False,
                )
            except Exception as exc:
                value_errors = _validation_error_messages(exc)
            if value_errors:
                errors.extend(f"[{raw_key!r}]: {message}" for message in value_errors)
                continue
            try:
                value_node = value_builder.build(value_type, value_field, raw_value)
            except Exception as exc:
                errors.extend(
                    f"[{raw_key!r}]: {message}"
                    for message in _validation_error_messages(exc)
                )
                continue

            _attach_runtime_annotations_to_node(value_node, value_type, value_field)
            key_node.name = "key"
            value_node.name = "value"
            entries.append((key_node, value_node))
            normalized_keys.append(normalized_key)

        if errors:
            return ValidationResult.fail(errors), []
        container_errors = _validate_mapping_entries_against_node(mp, entries)
        if container_errors:
            return ValidationResult.fail(container_errors), []
        return ValidationResult.ok(), entries

    def add_entry(
        self, path: str, key: Any, value: Any = _UNSET_VALUE
    ) -> ValidationResult:
        """Append a (key, value) entry to the MappingNode at ``path``."""
        from pydantic_studio.tree import snapshots as _snap
        from pydantic_studio.types.transforms import field_info_from_annotation

        mp, union_contexts, walked_groups = self._walk_to_mapping_with_union_contexts(path)
        length_result = self._validate_mapping_length(mp, len(mp.entries) + 1)
        if not length_result.ok:
            return length_result
        key_type = _mapping_key_annotation(mp)
        value_type = _mapping_value_annotation(mp)
        key_builder_result, k_builder = self._find_node_builder(
            self.registry,
            key_type,
        )
        if not key_builder_result.ok:
            return key_builder_result
        assert k_builder is not None
        value_builder_result, v_builder = self._find_node_builder(
            self.registry,
            value_type,
        )
        if not value_builder_result.ok:
            return value_builder_result
        assert v_builder is not None
        key_field = field_info_from_annotation(key_type)
        k_node, key_errors = _build_seeded_node(
            k_builder,
            key_type,
            key_field,
            key,
            registry=self.registry,
        )
        if key_errors:
            return ValidationResult.fail(key_errors)
        if k_node is None:
            return ValidationResult.fail(["mapping key did not build a child node"])
        unique_result = self._validate_mapping_unique_key(mp, k_node.to_python())
        if not unique_result.ok:
            return unique_result
        value_field = field_info_from_annotation(value_type)
        v_node, value_errors = _build_seeded_node(
            v_builder,
            value_type,
            value_field,
            value,
            registry=self.registry,
        )
        if value_errors:
            return ValidationResult.fail(value_errors)
        if v_node is None:
            return ValidationResult.fail(["mapping value did not build a child node"])
        new_entries = [*mp.entries, (k_node, v_node)]
        container_errors = _validate_mapping_entries_against_node(mp, new_entries)
        if container_errors:
            return ValidationResult.fail(container_errors)
        candidate_mp = mp.model_copy(
            update={"entries": new_entries, "omitted": False, "emit_null": False}
        )
        union_errors = _validate_union_contexts_with_replacement(
            union_contexts,
            candidate_mp,
        )
        if union_errors:
            mp.error = union_errors[0]
            return ValidationResult.fail(union_errors)
        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            mp,
            candidate_mp.to_python(),
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            mp.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            mp,
            candidate_mp.to_python(),
        )
        if field_errors:
            mp.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        k_node.name = "key"
        v_node.name = "value"
        mp.entries = new_entries
        mp.omitted = False
        mp.emit_null = False
        mp.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    def remove_entry(self, path: str, index: int) -> ValidationResult:
        """Remove the entry at ``index`` from the MappingNode at ``path``."""
        from pydantic_studio.tree import snapshots as _snap

        mp, union_contexts, walked_groups = self._walk_to_mapping_with_union_contexts(path)
        index_result = self._validate_index_argument("index", index)
        if not index_result.ok:
            return index_result
        if not (0 <= index < len(mp.entries)):
            return ValidationResult.fail([f"index {index} out of range"])
        length_result = self._validate_mapping_length(mp, len(mp.entries) - 1)
        if not length_result.ok:
            return length_result
        new_entries = [e for i, e in enumerate(mp.entries) if i != index]
        container_errors = _validate_mapping_entries_against_node(mp, new_entries)
        if container_errors:
            return ValidationResult.fail(container_errors)
        candidate_mp = mp.model_copy(
            update={"entries": new_entries, "omitted": False, "emit_null": False}
        )
        union_errors = _validate_union_contexts_with_replacement(
            union_contexts,
            candidate_mp,
        )
        if union_errors:
            mp.error = union_errors[0]
            return ValidationResult.fail(union_errors)
        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            mp,
            candidate_mp.to_python(),
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            mp.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            mp,
            candidate_mp.to_python(),
        )
        if field_errors:
            mp.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        mp.entries = new_entries
        mp.omitted = False
        mp.emit_null = False
        mp.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    def rename_key(
        self, path: str, index: int, new_key: Any
    ) -> ValidationResult:
        """Rename the key at ``index`` in the MappingNode at ``path``."""
        from pydantic_studio.tree import snapshots as _snap
        from pydantic_studio.types.transforms import field_info_from_annotation

        mp, union_contexts, walked_groups = self._walk_to_mapping_with_union_contexts(path)
        index_result = self._validate_index_argument("index", index)
        if not index_result.ok:
            return index_result
        if not (0 <= index < len(mp.entries)):
            return ValidationResult.fail([f"index {index} out of range"])
        _old_key_node, value_node = mp.entries[index]
        key_type = _mapping_key_annotation(mp)
        key_field = field_info_from_annotation(key_type)
        key_builder_result, key_builder = self._find_node_builder(
            self.registry,
            key_type,
        )
        if not key_builder_result.ok:
            return key_builder_result
        assert key_builder is not None
        candidate_key, errors = _build_seeded_node(
            key_builder,
            key_type,
            key_field,
            new_key,
            registry=self.registry,
        )
        if errors:
            return ValidationResult.fail(errors)
        if candidate_key is None:
            return ValidationResult.fail(["mapping key did not build a child node"])
        normalized_key = candidate_key.to_python()
        try:
            is_same_key = normalized_key == _old_key_node.to_python()
        except Exception as exc:
            return ValidationResult.fail(
                [f"could not compare mapping key {normalized_key!r}: {exc}"]
            )
        if is_same_key:
            return ValidationResult.ok()
        candidate_key.name = "key"
        unique_result = self._validate_mapping_unique_key(
            mp,
            normalized_key,
            exclude_index=index,
        )
        if not unique_result.ok:
            return unique_result
        entries = list(mp.entries)
        entries[index] = (candidate_key, value_node)
        container_errors = _validate_mapping_entries_against_node(mp, entries)
        if container_errors:
            return ValidationResult.fail(container_errors)
        candidate_mp = mp.model_copy(
            update={"entries": entries, "omitted": False, "emit_null": False}
        )
        union_errors = _validate_union_contexts_with_replacement(
            union_contexts,
            candidate_mp,
        )
        if union_errors:
            mp.error = union_errors[0]
            return ValidationResult.fail(union_errors)
        alias_sync_actions = _alias_path_sync_actions(
            walked_groups,
            mp,
            candidate_mp.to_python(),
        )
        sync_errors = _validate_alias_path_sync_actions(alias_sync_actions)
        if sync_errors:
            mp.error = sync_errors[0]
            return ValidationResult.fail(sync_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            mp,
            candidate_mp.to_python(),
        )
        if field_errors:
            mp.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        # Validation passed — push snapshot and mutate.
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        mp.entries = entries
        mp.omitted = False
        mp.emit_null = False
        mp.error = None
        _apply_alias_path_sync_actions(alias_sync_actions)
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()

    # ----- snapshot internals -----

    def _push_snapshot(self, snap: bytes) -> None:
        # If the cursor is not at the tail, drop the redo tail before pushing.
        if self.cursor < len(self.snapshots):
            self.snapshots = self.snapshots[: self.cursor]
        self.snapshots.append(snap)
        self.cursor = len(self.snapshots)
        self._trim_snapshot_history()

    def _push_current_snapshot(self) -> ValidationResult:
        from pydantic_studio.tree import snapshots as _snap

        try:
            snap = _snap.take(self.root)
        except PydanticSerializationError as exc:
            return ValidationResult.fail(
                [
                    "could not snapshot current tree: "
                    f"{_snapshot_serialization_error_detail(exc)}"
                ]
            )
        self._push_snapshot(snap)
        return ValidationResult.ok()

    def _trim_snapshot_history(self) -> None:
        """Drop oldest snapshots until the history fits ``snapshot_limit``."""
        while len(self.snapshots) > self.snapshot_limit:
            self.snapshots.pop(0)
            if self.cursor > 0:
                object.__setattr__(self, "cursor", self.cursor - 1)

    def undo(self) -> bool:
        """Restore the previous state. Returns True if anything was undone."""
        from pydantic_studio.tree import snapshots as _snap

        if self.cursor == 0:
            return False
        # The current state isn't yet on the stack; only prior states are.
        # Step back: cursor points to the snapshot that *was* the state before
        # the most recent mutation. To allow redo, capture the current state
        # first if cursor == len(snapshots).
        if self.cursor == len(self.snapshots) and (
            len(self.snapshots) < self.snapshot_limit or self.snapshot_limit > 1
        ):
            self.snapshots.append(_snap.take(self.root))
            self._trim_snapshot_history()
        self.cursor -= 1
        self.root = _snap.restore(self.snapshots[self.cursor], self.schema_class)
        _attach_runtime_annotations_to_group(self.root)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return True

    def redo(self) -> bool:
        """Re-apply a previously undone mutation."""
        from pydantic_studio.tree import snapshots as _snap

        if self.cursor + 1 >= len(self.snapshots):
            return False
        self.cursor += 1
        self.root = _snap.restore(self.snapshots[self.cursor], self.schema_class)
        _attach_runtime_annotations_to_group(self.root)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return True

    def _walk_to_union(self, path: str) -> UnionNode:
        node = self._resolve_path(path)
        if not isinstance(node, UnionNode):
            msg = f"{path!r} is not a UnionNode"
            raise TypeError(msg)
        return node

    def _walk_to_union_with_mutation_contexts(
        self, path: str
    ) -> tuple[UnionNode, list[UnionValidationContext], list[GroupNode]]:
        node, contexts, walked_groups = self._resolve_path_with_mutation_contexts(path)
        if not isinstance(node, UnionNode):
            msg = f"{path!r} is not a UnionNode"
            raise TypeError(msg)
        return node, contexts, walked_groups

    def select_variant(
        self, path: str, variant_index: int, seed: Any = _UNSET_VALUE
    ) -> ValidationResult:
        """Switch the UnionNode at ``path`` to its ``variant_index``-th variant.

        If ``seed`` is provided, the freshly-built variant is initialized
        with that value (otherwise its value is None / default).
        """
        from pydantic_studio.tree import snapshots as _snap
        from pydantic_studio.types.transforms import field_info_from_annotation

        union, union_contexts, walked_groups = self._walk_to_union_with_mutation_contexts(
            path
        )
        index_result = self._validate_index_argument("variant_index", variant_index)
        if not index_result.ok:
            return index_result
        if not (0 <= variant_index < len(union.variant_type_names)):
            return ValidationResult.fail(
                [
                    f"variant index {variant_index} out of range "
                    f"(0..{len(union.variant_type_names) - 1})"
                ]
            )
        v_type = _union_variant_annotation(union, variant_index)
        if variant_index == union.selected_index and seed is _UNSET_VALUE:
            return ValidationResult.ok()
        builder_result, builder = self._find_node_builder(self.registry, v_type)
        if not builder_result.ok:
            return builder_result
        assert builder is not None
        new_selected, errors = _build_seeded_node(
            builder,
            v_type,
            field_info_from_annotation(v_type),
            seed,
            registry=self.registry,
        )
        if errors:
            return ValidationResult.fail(errors)
        if new_selected is None:
            return ValidationResult.fail(
                [f"variant {variant_index!r} did not build a selected node"]
            )
        union_errors = _validate_union_selection_with_contexts(
            union,
            variant_index,
            new_selected,
            union_contexts,
        )
        if union_errors:
            return ValidationResult.fail(union_errors)
        field_errors = _validate_model_field_validators_for_child(
            walked_groups,
            union,
            new_selected.to_python(),
        )
        if field_errors:
            union.error = field_errors[0]
            return ValidationResult.fail(field_errors)
        snapshot_result = self._push_current_snapshot()
        if not snapshot_result.ok:
            return snapshot_result
        union.selected_index = variant_index
        union.selected = new_selected
        union.emit_null = False
        union.error = None
        self._activate_omitted_groups(walked_groups)
        if self.draft_path is not None:
            _snap.draft_save(self, self.draft_path)
        return ValidationResult.ok()
