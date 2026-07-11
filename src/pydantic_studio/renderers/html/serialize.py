"""JSON serialization + mutation dispatch for the HTML renderer's JSON API.

The browser SPA built in later phases consumes ``tree_to_json`` to render
the form, and ``dispatch_mutation`` to apply edits. Both functions are
pure (no I/O, no FastAPI imports) so they can be unit-tested in isolation
from the route layer.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from pydantic_studio.tree.validation import ValidationResult

if TYPE_CHECKING:
    from pydantic_studio.tree.nodes import FormTree
    from pydantic_studio.types.registry import Registry


# Fields on FormTree itself that should not ship over the wire:
# - schema_class: a Python class object, not JSON-serialisable
# - snapshots:    list[bytes] of prior tree states (undo ring); each
#                 snapshot is ~the size of the tree, so including it N
#                 times bloats every response by Nx
# - created_at, cursor, snapshot_limit, draft_path: internal history/draft controls.
#                 The SPA receives the stable, derived ``history`` state
#                 instead of these implementation details.
_TREE_EXCLUDE: set[str] = {
    "schema_class",
    "snapshots",
    "created_at",
    "cursor",
    "snapshot_limit",
    "draft_path",
}
_JS_MAX_SAFE_INTEGER = 2**53 - 1
_INT_NODE_WIRE_FIELDS = {"value", "default", "ge", "le", "gt", "lt", "multiple_of"}
_ANY_INT_STRING_ENCODING = "int-string"
_JSON_INTEGER_RE = re.compile(r"^-?(0|[1-9]\d*)$")


def tree_to_json(tree: FormTree, *, reveal_secrets: bool = False) -> dict[str, Any]:
    """Serialize a FormTree to a JSON-ready dict.

    The output shape mirrors §5.1 of the design spec: ``schema_name``,
    ``root`` (the root GroupNode), a top-level ``unsaved_count``
    (derived from the snapshot ring) for the header badge,
    ``missing_required_paths`` (the server-authoritative required
    guidance source), and ``preview`` (YAML rendering of the effective
    config values via ``render_yaml_preview``) for the SPA's live-preview
    pane. By default, real runtime SecretNode values/defaults are replaced
    with null plus ``has_value`` on this wire copy only. ``reveal_secrets``
    restores the legacy plaintext shape without mutating the FormTree.
    """
    from pydantic_studio.renderers.html.render import render_yaml_preview
    from pydantic_studio.tree.nodes import ANY_JSON_DISPLAY_CONTEXT_KEY

    data = tree.model_dump(
        mode="json",
        exclude=_TREE_EXCLUDE,
        context={ANY_JSON_DISPLAY_CONTEXT_KEY: True},
    )
    _attach_mapping_key_descriptors(
        tree.root,
        data["root"],
        tree.registry,
        reveal_secrets=reveal_secrets,
    )
    if not reveal_secrets:
        _redact_secret_nodes(tree.root, data["root"])
    _strip_node_internal_fields(data["root"])
    _stringify_unsafe_int_node_values(data["root"])
    data["variant"] = (
        tree.variant.model_dump(mode="json") if tree.variant is not None else None
    )
    data["history"] = {
        "can_undo": tree.cursor > 0,
        "can_redo": tree.cursor + 1 < len(tree.snapshots),
    }
    data["unsaved_count"] = len(tree.snapshots)
    data["missing_required_paths"] = tree.missing_required_paths()
    data["preview"] = render_yaml_preview(tree)
    return _json_safe_non_finite(data)


def _redact_secret_nodes(runtime_node: Any, wire_node: dict[str, Any]) -> None:
    """Redact real runtime SecretNode values from the browser wire tree."""
    from pydantic_studio.tree.nodes import (
        GroupNode,
        MappingNode,
        SecretNode,
        SequenceNode,
        UnionNode,
    )

    if isinstance(runtime_node, SecretNode):
        wire_node["value"] = None
        wire_node["default"] = None
        wire_node["has_value"] = bool(runtime_node.value)
        return

    if isinstance(runtime_node, GroupNode):
        for runtime_child, wire_child in zip(
            runtime_node.fields,
            wire_node["fields"],
            strict=True,
        ):
            _redact_secret_nodes(runtime_child, wire_child)
        return

    if isinstance(runtime_node, SequenceNode):
        for runtime_child, wire_child in zip(
            runtime_node.items,
            wire_node["items"],
            strict=True,
        ):
            _redact_secret_nodes(runtime_child, wire_child)
        return

    if isinstance(runtime_node, MappingNode):
        for runtime_entry, wire_entry in zip(
            runtime_node.entries,
            wire_node["entries"],
            strict=True,
        ):
            for runtime_child, wire_child in zip(
                runtime_entry,
                wire_entry,
                strict=True,
            ):
                _redact_secret_nodes(runtime_child, wire_child)
        return

    if isinstance(runtime_node, UnionNode) and runtime_node.selected is not None:
        _redact_secret_nodes(runtime_node.selected, wire_node["selected"])


def _attach_mapping_key_descriptors(
    runtime_node: Any,
    wire_node: dict[str, Any],
    registry: Registry,
    *,
    reveal_secrets: bool,
) -> None:
    """Attach fresh mapping-key editor nodes without changing tree state."""
    from pydantic_studio.exceptions import NoBuilderError
    from pydantic_studio.tree.nodes import (
        ANY_JSON_DISPLAY_CONTEXT_KEY,
        GroupNode,
        MappingNode,
        SequenceNode,
        UnionNode,
        _mapping_key_annotation,
    )
    from pydantic_studio.types.transforms import field_info_from_annotation

    if isinstance(runtime_node, MappingNode):
        try:
            key_type = _mapping_key_annotation(runtime_node)
            key_node = registry.find(key_type).build(
                key_type,
                field_info_from_annotation(key_type),
                None,
            )
        except (NoBuilderError, TypeError, ValueError) as exc:
            wire_node["key_descriptor"] = None
            wire_node["key_descriptor_error"] = str(exc)
        else:
            key_node.name = "key"
            key_descriptor = key_node.model_dump(
                mode="json",
                context={ANY_JSON_DISPLAY_CONTEXT_KEY: True},
            )
            _attach_mapping_key_descriptors(
                key_node,
                key_descriptor,
                registry,
                reveal_secrets=reveal_secrets,
            )
            if not reveal_secrets:
                _redact_secret_nodes(key_node, key_descriptor)
            wire_node["key_descriptor"] = key_descriptor
            wire_node["key_descriptor_error"] = None
        for runtime_entry, wire_entry in zip(
            runtime_node.entries,
            wire_node["entries"],
            strict=True,
        ):
            for runtime_child, wire_child in zip(
                runtime_entry,
                wire_entry,
                strict=True,
            ):
                _attach_mapping_key_descriptors(
                    runtime_child,
                    wire_child,
                    registry,
                    reveal_secrets=reveal_secrets,
                )
        return

    if isinstance(runtime_node, GroupNode):
        for runtime_child, wire_child in zip(
            runtime_node.fields,
            wire_node["fields"],
            strict=True,
        ):
            _attach_mapping_key_descriptors(
                runtime_child,
                wire_child,
                registry,
                reveal_secrets=reveal_secrets,
            )
        return

    if isinstance(runtime_node, SequenceNode):
        for runtime_child, wire_child in zip(
            runtime_node.items,
            wire_node["items"],
            strict=True,
        ):
            _attach_mapping_key_descriptors(
                runtime_child,
                wire_child,
                registry,
                reveal_secrets=reveal_secrets,
            )
        return

    if isinstance(runtime_node, UnionNode) and runtime_node.selected is not None:
        _attach_mapping_key_descriptors(
            runtime_node.selected,
            wire_node["selected"],
            registry,
            reveal_secrets=reveal_secrets,
        )


def _stringify_unsafe_int_node_values(value: Any) -> None:
    if isinstance(value, dict):
        if value.get("kind") == "int":
            for field in _INT_NODE_WIRE_FIELDS:
                if field in value:
                    value[field] = _json_safe_int_wire_value(value[field])
        if value.get("kind") == "literal":
            for field in ("value", "default", "choices"):
                if field in value:
                    value[field] = _stringify_unsafe_int_wire_values(value[field])
        if value.get("kind") == "any" and "value" in value:
            value["value"] = _stringify_unsafe_int_wire_values(value["value"])
        for child in value.values():
            _stringify_unsafe_int_node_values(child)
        return
    if isinstance(value, list):
        for child in value:
            _stringify_unsafe_int_node_values(child)


def _json_safe_int_wire_value(value: Any) -> Any:
    if type(value) is int and abs(value) > _JS_MAX_SAFE_INTEGER:
        return str(value)
    return value


def _stringify_unsafe_int_wire_values(value: Any) -> Any:
    if type(value) is int and abs(value) > _JS_MAX_SAFE_INTEGER:
        return str(value)
    if isinstance(value, dict):
        return {
            key: _stringify_unsafe_int_wire_values(child)
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_stringify_unsafe_int_wire_values(child) for child in value]
    return value


def _json_safe_non_finite(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, dict):
        return {key: _json_safe_non_finite(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_json_safe_non_finite(child) for child in value]
    return value


def _strip_node_internal_fields(value: Any) -> None:
    """Remove node implementation details from the JSON API payload."""
    if isinstance(value, dict):
        value.pop("nullable", None)
        value.pop("emit_null", None)
        value.pop("extra_values", None)
        value.pop("value_provided", None)
        value.pop("validation_input_path", None)
        for child in value.get("fields", ()):
            _strip_node_internal_fields(child)
        for child in value.get("items", ()):
            _strip_node_internal_fields(child)
        for entry in value.get("entries", ()):
            if isinstance(entry, list | tuple):
                for child in entry:
                    _strip_node_internal_fields(child)
        key_descriptor = value.get("key_descriptor")
        if key_descriptor is not None:
            _strip_node_internal_fields(key_descriptor)
        selected = value.get("selected")
        if selected is not None:
            _strip_node_internal_fields(selected)


def validation_envelope(tree: FormTree) -> dict[str, Any]:
    """Aggregate the tree's current validation status as the API envelope.

    The envelope is returned alongside every tree-shaped response so the
    client can flag invalid fields without re-walking the tree. ``path``
    is the dotted form-tree path; ``message`` is the human-readable error.
    """
    from pydantic import ValidationError

    from pydantic_studio.exceptions import ValidationFailedError

    try:
        tree.to_output_python(by_alias=True)
    except ValidationFailedError as e:
        return {"ok": False, "errors": list(_iter_failed_errors(tree, e))}
    except ValidationError as e:
        return {
            "ok": False,
            "errors": [
                {
                    "path": _form_error_path_from_loc(tree, err["loc"]),
                    "message": err["msg"],
                }
                for err in e.errors()
            ],
        }
    except (ValueError, TypeError) as e:
        return {"ok": False, "errors": [{"path": "", "message": str(e)}]}
    return {"ok": True, "errors": []}


def _iter_failed_errors(tree: FormTree, e: Any) -> Any:
    """Yield structured validation errors from ValidationFailedError."""
    yield from failed_errors_to_json(
        tree,
        getattr(e, "errors", []) or [],
        getattr(e, "paths", []) or [],
    )


def failed_errors_to_json(
    tree: FormTree,
    errors: Sequence[Any],
    paths: Sequence[Any] = (),
) -> list[dict[str, str]]:
    """Map validation failure errors and optional paths to form-path JSON errors."""
    path_strings = [str(path) for path in paths]
    items: list[dict[str, str]] = []
    for index, raw in enumerate(errors):
        text = str(raw)
        if index < len(path_strings):
            path = path_strings[index]
            items.append(
                {
                    "path": _form_error_path(tree, path),
                    "message": _failed_error_message(text, path),
                }
            )
        else:
            items.append({"path": _form_error_path(tree, ""), "message": text})
    return items


def failed_errors_with_paths_to_json(
    tree: FormTree,
    errors: Sequence[Any],
    paths: Sequence[Any],
) -> list[dict[str, str]]:
    """Map structured validation failures while preserving pathless model errors."""
    path_strings = [str(path) for path in paths]
    items: list[dict[str, str]] = []
    for index, raw in enumerate(errors):
        text = str(raw)
        if index < len(path_strings):
            path = path_strings[index]
            items.append(
                {
                    "path": _form_error_path(tree, path),
                    "message": _failed_error_message(text, path),
                }
            )
        else:
            items.append({"path": "", "message": text})
    return items


def _failed_error_message(text: str, path: str) -> str:
    prefix = f"{path}: "
    if text.startswith(prefix):
        return text.removeprefix(prefix)
    return text


def _form_error_path(tree: FormTree, validation_path: str) -> str:
    if validation_path and _form_path_resolves(tree, validation_path):
        return validation_path
    if validation_path:
        mapped = _map_validation_segments_to_form_path(tree.root, (validation_path,))
        if mapped is not None:
            return mapped
    segments = tuple(validation_path.split(".")) if validation_path else ()
    return _form_error_path_from_segments(
        tree,
        segments,
        validation_path,
        allow_dotted_segment_expansion=True,
    )


def _form_path_resolves(tree: FormTree, path: str) -> bool:
    try:
        tree._resolve_path(path)
    except Exception:
        return False
    return True


def _form_error_path_from_loc(tree: FormTree, loc: Sequence[Any]) -> str:
    segments = tuple(str(segment) for segment in loc)
    return _form_error_path_from_segments(tree, segments, ".".join(segments))


def _form_error_path_from_segments(
    tree: FormTree,
    segments: tuple[str, ...],
    fallback_path: str,
    *,
    allow_dotted_segment_expansion: bool = False,
) -> str:
    mapped = _map_validation_segments_to_form_path(
        tree.root,
        segments,
        allow_dotted_segment_expansion=allow_dotted_segment_expansion,
    )
    if mapped is not None:
        return mapped
    if not getattr(tree.root.schema_class, "__pydantic_root_model__", False):
        return fallback_path
    if not segments:
        return "root"
    root_child = tree.root.find("root")
    if segments == ("root",):
        return "root"
    if segments[0] == "root":
        if root_child is None:
            return fallback_path
        child_path = _map_validation_segments_to_form_path(
            root_child,
            segments[1:],
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
        if child_path is None:
            return fallback_path
        return f"root.{child_path}" if child_path else "root"
    if root_child is not None:
        child_path = _map_validation_segments_to_form_path(
            root_child,
            segments,
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
        if child_path is not None:
            return f"root.{child_path}" if child_path else "root"
    return f"root.{fallback_path}" if fallback_path else "root"


def _map_validation_path_to_form_path(node: Any, validation_path: str) -> str | None:
    segments = tuple(validation_path.split(".")) if validation_path else ()
    return _map_validation_segments_to_form_path(
        node,
        segments,
        allow_dotted_segment_expansion=True,
    )


def _map_validation_segments_to_form_path(
    node: Any,
    segments: tuple[str, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> str | None:
    mapped = _map_validation_segments_to_form_segments(
        node,
        segments,
        allow_dotted_segment_expansion=allow_dotted_segment_expansion,
    )
    if mapped is None:
        return None
    return ".".join(mapped)


def _map_validation_segments_to_form_segments(
    node: Any,
    segments: tuple[str, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> tuple[str, ...] | None:
    kind = getattr(node, "kind", None)
    if kind == "group":
        return _map_group_validation_segments(
            node,
            segments,
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
    if kind == "sequence":
        return _map_indexed_child_validation_segments(
            getattr(node, "items", ()),
            segments,
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
    if kind == "mapping":
        return _map_mapping_validation_segments(
            node,
            segments,
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
    if kind == "union":
        selected = getattr(node, "selected", None)
        if selected is None:
            return segments if segments else None
        return _map_validation_segments_to_form_segments(
            selected,
            segments,
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
    return segments if segments else ()


def _map_group_validation_segments(
    node: Any,
    segments: tuple[str, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> tuple[str, ...] | None:
    if not segments:
        return None

    from pydantic_studio.types.aliases import field_input_paths

    fields = getattr(node.schema_class, "model_fields", {})
    for child in getattr(node, "fields", ()):
        field_info = fields.get(child.name)
        input_paths = (
            field_input_paths(child.name, field_info)
            if field_info is not None
            else ((child.name,),)
        )
        for input_path in sorted(
            input_paths,
            key=lambda path: _validation_input_path_max_length(
                path,
                allow_dotted_segment_expansion=allow_dotted_segment_expansion,
            ),
            reverse=True,
        ):
            consumed = _validation_input_path_prefix_length(
                segments,
                input_path,
                allow_dotted_segment_expansion=allow_dotted_segment_expansion,
            )
            if consumed is None:
                continue
            rest = segments[consumed:]
            if not rest:
                return (child.name,)
            child_segments = _map_validation_segments_to_form_segments(
                child,
                rest,
                allow_dotted_segment_expansion=allow_dotted_segment_expansion,
            )
            tail = child_segments if child_segments is not None else rest
            return (child.name, *tail)
    return None


def _validation_input_path_prefix_length(
    segments: tuple[str, ...],
    input_path: tuple[str | int, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> int | None:
    for candidate in _validation_input_path_candidates(
        input_path,
        allow_dotted_segment_expansion=allow_dotted_segment_expansion,
    ):
        if len(candidate) > len(segments):
            continue
        if all(
            expected == actual
            for expected, actual in zip(candidate, segments, strict=False)
        ):
            return len(candidate)
    return None


def _validation_input_path_max_length(
    input_path: tuple[str | int, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> int:
    return max(
        len(candidate)
        for candidate in _validation_input_path_candidates(
            input_path,
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
    )


def _validation_input_path_candidates(
    input_path: tuple[str | int, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> tuple[tuple[str, ...], ...]:
    exact = tuple(str(expected) for expected in input_path)
    if not allow_dotted_segment_expansion:
        return (exact,)
    expanded = tuple(
        part
        for expected in input_path
        for part in str(expected).split(".")
    )
    return (exact,) if expanded == exact else (exact, expanded)


def _map_indexed_child_validation_segments(
    children: Sequence[Any],
    segments: tuple[str, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> tuple[str, ...] | None:
    if not segments:
        return None
    first = segments[0]
    if not _is_non_negative_int_string(first):
        return segments
    index = int(first)
    if index >= len(children):
        return segments
    rest = segments[1:]
    if not rest:
        return (first,)
    child_segments = _map_validation_segments_to_form_segments(
        children[index],
        rest,
        allow_dotted_segment_expansion=allow_dotted_segment_expansion,
    )
    tail = child_segments if child_segments is not None else rest
    return (first, *tail)


def _map_mapping_validation_segments(
    node: Any,
    segments: tuple[str, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> tuple[str, ...] | None:
    if not segments:
        return None
    first = segments[0]
    entries = cast("Sequence[tuple[Any, Any]]", getattr(node, "entries", ()))
    for index, (key_node, value_node) in enumerate(entries):
        key_segment_count = _mapping_key_prefix_length(
            key_node,
            segments,
            allow_dotted_segment_expansion=allow_dotted_segment_expansion,
        )
        if key_segment_count is None and str(index) == first:
            key_segment_count = 1
        if key_segment_count is not None:
            rest = segments[key_segment_count:]
            index_segment = str(index)
            if not rest:
                return (index_segment,)
            child_segments = _map_validation_segments_to_form_segments(
                value_node,
                rest,
                allow_dotted_segment_expansion=allow_dotted_segment_expansion,
            )
            return (
                index_segment,
                *(child_segments if child_segments is not None else rest),
            )
    return segments


def _mapping_key_prefix_length(
    key_node: Any,
    segments: tuple[str, ...],
    *,
    allow_dotted_segment_expansion: bool = False,
) -> int | None:
    if not segments:
        return None
    try:
        key = str(key_node.to_python())
    except Exception:
        return None
    for candidate in _validation_input_path_candidates(
        (key,),
        allow_dotted_segment_expansion=allow_dotted_segment_expansion,
    ):
        if len(candidate) > len(segments):
            continue
        if all(
            expected == actual
            for expected, actual in zip(candidate, segments, strict=False)
        ):
            return len(candidate)
    return None


def _is_non_negative_int_string(value: str) -> bool:
    return value.isdigit()


def _resolve(tree: FormTree, path: str) -> Any:
    """Resolve a target node using FormTree's path semantics."""
    return tree._resolve_path(path)


def _maybe_coerce_typed_value(tree: FormTree, path: str, value: Any) -> Any:
    """Translate wire-format values for a typed FormNode into the Python
    values its builders and ``validate_value`` expect.

    Most primitive nodes accept the SPA's wire format directly. String
    representations for scalar keys and caller-supplied JSON API payloads
    are coerced where the target node expects a concrete Python type. Whole
    structured replacements use the same recursive seed coercion as
    ``select_variant(seed=...)`` so JSON payloads can replace groups,
    sequences, mappings, and structured union variants without requiring
    browser callers to pre-materialize Python-native values.

    The kinds that need coercion are those whose ``validate_value`` does
    an exact-type check that the JSON wire format can't satisfy
    directly:

    - ``enum`` — wire value is the member's ``.name`` (str); look up the
      matching Enum member by name.
    - ``bool`` / ``int`` / ``float`` — mapping key inputs arrive as strings
      in the browser; parse them before node validation.
    - ``datetime`` / ``date`` / ``time`` — wire value is an ISO 8601
      string; parse via ``fromisoformat`` (handles ``+00:00`` and ``Z``
      on 3.11+).
    - ``timedelta`` — wire value is an ISO 8601 duration string
      (e.g. ``PT1H30M``); parse via ``TypeAdapter(timedelta)``.
    - ``decimal`` — wire value is a string (JSON doesn't have a decimal
      type); construct via ``Decimal(value)``.
    - ``uuid`` — wire value is a UUID string; construct via ``UUID(value)``.
    - ``bytes`` — wire value is hex (per BytesNode's JSON serializer);
      decode via ``bytes.fromhex(value)``.
- ``secret`` with ``secret_kind == "bytes"`` — wire value is hex, matching
  ``BytesNode`` and SecretBytes config output; decode via
  ``bytes.fromhex(value)``.

    Contract: returns ``value`` unchanged when no coercion applies, or
    when node lookup fails. The node's builder / ``validate_value`` still
    runs on whatever this returns, so a malformed wire string surfaces as
    the canonical validation error.
    """
    try:
        node = _resolve(tree, path)
    except Exception:
        return value  # let set_value's own path-resolution fail clearly

    from pydantic_studio.exceptions import PydanticStudioError

    try:
        return _maybe_coerce_set_value_for_node(tree, node, value)
    except PydanticStudioError:
        return value


def _maybe_decode_encoded_set_value(
    tree: FormTree,
    path: str,
    value: Any,
    mutation: Mapping[str, Any],
) -> Any:
    if mutation.get("value_encoding") != _ANY_INT_STRING_ENCODING:
        return value
    if not isinstance(value, str) or _JSON_INTEGER_RE.fullmatch(value) is None:
        return value
    try:
        node = _resolve(tree, path)
    except Exception:
        return value

    from pydantic_studio.tree.nodes import AnyValueNode, LiteralNode

    if not isinstance(node, AnyValueNode):
        if isinstance(node, LiteralNode):
            decoded = int(value)
            return decoded if decoded in node.choices else value
        return value
    return int(value)


def _maybe_decode_literal_choice_index(
    tree: FormTree,
    path: str,
    value: Any,
    mutation: Mapping[str, Any],
) -> Any:
    choice_index = mutation.get("choice_index")
    try:
        node = _resolve(tree, path)
    except Exception:
        return value
    return _maybe_decode_literal_choice_index_for_node(node, value, choice_index)


def _maybe_decode_literal_choice_index_for_node(
    node: Any,
    value: Any,
    choice_index: Any,
) -> Any:
    """Restore an indexed Literal choice before normal wire coercion."""
    if type(choice_index) is not int:
        return value

    from pydantic_studio.tree.nodes import LiteralNode

    if not isinstance(node, LiteralNode):
        return value
    if choice_index < 0 or choice_index >= len(node.choices):
        return value
    return node.choices[choice_index]


def _maybe_coerce_set_value_for_node(tree: FormTree, node: Any, value: Any) -> Any:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import (
        GroupNode,
        MappingNode,
        SequenceNode,
        UnionNode,
        _union_variant_annotation,
    )

    registry = tree.registry
    if isinstance(node, UnionNode):
        candidates: list[Any] = []
        if node.selected is not None:
            candidates.append(
                _maybe_coerce_wire_seed_for_node(
                    node.selected,
                    value,
                    registry=registry,
                )
            )

        for index, _type_name in enumerate(node.variant_type_names):
            try:
                variant_type = _union_variant_annotation(node, index)
                variant_node = registry.find(variant_type).build(
                    variant_type, FieldInfo(annotation=variant_type), None
                )
            except Exception:
                continue
            candidates.append(
                _maybe_coerce_wire_seed_for_node(
                    variant_node,
                    value,
                    registry=registry,
                )
            )

        for candidate in candidates:
            result, _, _ = tree._build_union_variant_for_value(node, candidate)
            if result.ok:
                return candidate

        if candidates:
            return candidates[0]
        return value

    if isinstance(node, (GroupNode, SequenceNode, MappingNode)):
        return _maybe_coerce_wire_seed_for_node(node, value, registry=registry)

    return _maybe_coerce_wire_value_for_node(node, value)


def _maybe_coerce_wire_value_for_node(node: Any, value: Any) -> Any:
    if not isinstance(value, str):
        return value

    from datetime import date, datetime, time, timedelta
    from decimal import Decimal, InvalidOperation
    from uuid import UUID

    from pydantic import TypeAdapter

    from pydantic_studio.tree.nodes import (
        BoolNode,
        BytesNode,
        DateNode,
        DatetimeNode,
        DecimalNode,
        EnumNode,
        FloatNode,
        IntNode,
        SecretNode,
        TimedeltaNode,
        TimeNode,
        UnionNode,
        UuidNode,
    )

    if isinstance(node, UnionNode) and node.selected is not None:
        return _maybe_coerce_wire_value_for_node(node.selected, value)
    if isinstance(node, BoolNode):
        lowered = value.strip().lower()
        if lowered in {"y", "yes", "true", "1", "on"}:
            return True
        if lowered in {"n", "no", "false", "0", "off"}:
            return False
        return value
    if isinstance(node, IntNode):
        try:
            return int(value)
        except ValueError:
            return value
    if isinstance(node, FloatNode):
        try:
            return float(value)
        except ValueError:
            return value
    # Enum: look up the member by name (existing Phase 1 logic).
    if isinstance(node, EnumNode):
        for name, member in node.choices:
            if name == value:
                return member
        return value  # not a recognized name; let validate_value reject

    # Temporals: fromisoformat is forgiving on 3.11+ (accepts both
    # 'YYYY-MM-DDTHH:MM' and 'YYYY-MM-DDTHH:MM:SS', with optional
    # timezone). On parse failure, fall through to validate_value's
    # error path.
    if isinstance(node, DatetimeNode):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(node, DateNode):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(node, TimeNode):
        try:
            return time.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(node, TimedeltaNode):
        # ISO 8601 duration strings (PT1H30M, P1DT2H, etc.). Pydantic's
        # TypeAdapter handles the parse; a malformed string raises
        # ValidationError which we swallow so validate_value owns the
        # error surface.
        try:
            return TypeAdapter(timedelta).validate_python(value)
        except Exception:
            return value
    if isinstance(node, DecimalNode):
        try:
            return Decimal(value)
        except (InvalidOperation, ValueError):
            return value
    if isinstance(node, UuidNode):
        try:
            return UUID(value)
        except ValueError:
            return value
    if isinstance(node, BytesNode):
        try:
            return bytes.fromhex(value)
        except ValueError:
            return value
    if isinstance(node, SecretNode) and node.secret_kind == "bytes":
        try:
            return bytes.fromhex(value)
        except ValueError:
            return value

    return value


def _maybe_coerce_wire_seed_for_node(
    node: Any,
    seed: Any,
    *,
    registry: Registry,
) -> Any:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import (
        GroupNode,
        MappingNode,
        SequenceNode,
        UnionNode,
        _mapping_key_annotation,
        _mapping_value_annotation,
        _sequence_item_annotation,
    )

    if isinstance(node, GroupNode):
        if getattr(node.schema_class, "__pydantic_root_model__", False):
            root = node.find("root")
            return (
                seed
                if root is None
                else _maybe_coerce_wire_seed_for_node(root, seed, registry=registry)
            )
        if not isinstance(seed, dict):
            return seed
        from pydantic_studio.types.aliases import (
            field_input_paths,
            input_value_or_missing_for_field,
            is_missing_input_value,
        )

        input_paths = tuple(
            path
            for field_name, field_info in node.schema_class.model_fields.items()
            for path in field_input_paths(field_name, field_info)
        )
        accepted_keys = {path[0] for path in input_paths if path}
        multi_segment_keys = {path[0] for path in input_paths if len(path) > 1}
        coerced_fields: dict[str, Any] = {
            key: value
            for key, value in seed.items()
            if key not in accepted_keys or key in multi_segment_keys
        }
        for child in node.fields:
            field_info = node.schema_class.model_fields.get(child.name)
            if field_info is None:
                continue
            value = input_value_or_missing_for_field(seed, child.name, field_info)
            if is_missing_input_value(value):
                continue
            coerced_value = _maybe_coerce_wire_seed_for_node(
                child,
                value,
                registry=registry,
            )
            input_paths = field_input_paths(child.name, field_info)
            if child.name in seed or any(
                len(input_path) == 1 and input_path[0] in seed
                for input_path in input_paths
            ):
                coerced_fields[child.name] = coerced_value
            for input_path in input_paths:
                if len(input_path) > 1:
                    coerced_fields = _replace_seed_input_path_value(
                        coerced_fields,
                        input_path,
                        coerced_value,
                    )
        return coerced_fields
    if isinstance(node, SequenceNode):
        if not isinstance(seed, list | tuple):
            return seed
        values = list(seed)
        item_type_names = (
            node.slot_type_names
            if node.origin == "tuple_fixed"
            else [node.item_type_name] * len(values)
        )
        coerced_items: list[Any] = []
        for index, value in enumerate(values):
            if item_type_names is None or index >= len(item_type_names):
                coerced_items.append(value)
                continue
            item_type = _sequence_item_annotation(node, index)
            if item_type is None:
                coerced_items.append(value)
                continue
            item_node = registry.find(item_type).build(
                item_type, FieldInfo(annotation=item_type), None
            )
            coerced_items.append(
                _maybe_coerce_wire_seed_for_node(
                    item_node,
                    value,
                    registry=registry,
                )
            )
        return coerced_items
    if isinstance(node, MappingNode):
        if not isinstance(seed, dict):
            return seed
        key_type = _mapping_key_annotation(node)
        value_type = _mapping_value_annotation(node)
        key_node = registry.find(key_type).build(
            key_type, FieldInfo(annotation=key_type), None
        )
        value_node = registry.find(value_type).build(
            value_type, FieldInfo(annotation=value_type), None
        )
        coerced_entries: dict[Any, Any] = {}
        for key, value in seed.items():
            coerced_key = _maybe_coerce_wire_seed_for_node(
                key_node,
                key,
                registry=registry,
            )
            if coerced_key in coerced_entries:
                msg = f"duplicate key {coerced_key!r} after coercion"
                raise ValueError(msg)
            coerced_entries[coerced_key] = _maybe_coerce_wire_seed_for_node(
                value_node,
                value,
                registry=registry,
            )
        return coerced_entries
    if isinstance(node, UnionNode) and node.selected is not None:
        return _maybe_coerce_wire_seed_for_node(
            node.selected,
            seed,
            registry=registry,
        )
    return _maybe_coerce_wire_value_for_node(node, seed)


def _replace_seed_input_path_value(
    seed: object,
    path: tuple[str | int, ...],
    value: Any,
) -> dict[Any, Any]:
    replaced = _replace_seed_path_value(seed, path, value)
    return replaced if isinstance(replaced, dict) else {}


def _replace_seed_path_value(
    seed: object,
    path: tuple[str | int, ...],
    value: Any,
) -> object:
    if not path:
        return value
    segment = path[0]
    tail = path[1:]
    if isinstance(seed, Mapping):
        if segment not in seed:
            return seed
        updated = dict(seed)
        updated[segment] = _replace_seed_path_value(seed[segment], tail, value)
        return updated
    if (
        isinstance(seed, Sequence)
        and not isinstance(seed, str | bytes | bytearray)
        and isinstance(segment, int)
    ):
        if segment < 0 or segment >= len(seed):
            return seed
        updated = list(seed)
        updated[segment] = _replace_seed_path_value(seed[segment], tail, value)
        return tuple(updated) if isinstance(seed, tuple) else updated
    return seed


def _sequence_item_arg(tree: FormTree, path: str, value: Any) -> Any:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import (
        SequenceNode,
        UnionNode,
        _sequence_item_annotation,
    )

    registry = tree.registry
    try:
        node = _resolve(tree, path)
        if isinstance(node, UnionNode) and isinstance(node.selected, SequenceNode):
            node = node.selected
        if not isinstance(node, SequenceNode) or node.item_type_name is None:
            return value
        item_type = _sequence_item_annotation(node, len(node.items))
        if item_type is None:
            return value
        item_node = registry.find(item_type).build(
            item_type, FieldInfo(annotation=item_type), None
        )
    except Exception:
        return value
    return _maybe_coerce_wire_seed_for_node(item_node, value, registry=registry)


def _union_variant_seed_arg(
    tree: FormTree, path: str, variant_index: int, seed: Any
) -> Any:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import UnionNode, _union_variant_annotation

    registry = tree.registry
    try:
        node = _resolve(tree, path)
        if not isinstance(node, UnionNode):
            return seed
        if not (0 <= variant_index < len(node.variant_type_names)):
            return seed
        variant_type = _union_variant_annotation(node, variant_index)
        variant_node = registry.find(variant_type).build(
            variant_type, FieldInfo(annotation=variant_type), None
        )
    except Exception:
        return seed
    return _maybe_coerce_wire_seed_for_node(variant_node, seed, registry=registry)


def _root_variant_seed_arg(tree: FormTree, variant_id: str, seed: Any) -> Any:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import _variant_option_model

    registry = tree.registry
    try:
        if tree.variant is None:
            return seed
        option = next(
            (candidate for candidate in tree.variant.options if candidate.id == variant_id),
            None,
        )
        if option is None:
            return seed
        model = _variant_option_model(option)
        root_node = registry.find(model).build(
            model, FieldInfo(annotation=model), None
        )
    except Exception:
        return seed
    return _maybe_coerce_wire_seed_for_node(root_node, seed, registry=registry)


def _mapping_key_template(tree: FormTree, path: str) -> Any:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import (
        MappingNode,
        UnionNode,
        _mapping_key_annotation,
    )

    node = _resolve(tree, path)
    if isinstance(node, UnionNode) and isinstance(node.selected, MappingNode):
        node = node.selected
    if not isinstance(node, MappingNode):
        msg = f"{path!r} is not a MappingNode"
        raise TypeError(msg)
    key_type = _mapping_key_annotation(node)
    return tree.registry.find(key_type).build(
        key_type, FieldInfo(annotation=key_type), None
    )


def _mapping_value_template(tree: FormTree, path: str) -> Any:
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.nodes import (
        MappingNode,
        UnionNode,
        _mapping_value_annotation,
    )

    node = _resolve(tree, path)
    if isinstance(node, UnionNode) and isinstance(node.selected, MappingNode):
        node = node.selected
    if not isinstance(node, MappingNode):
        msg = f"{path!r} is not a MappingNode"
        raise TypeError(msg)
    value_type = _mapping_value_annotation(node)
    return tree.registry.find(value_type).build(
        value_type, FieldInfo(annotation=value_type), None
    )


def _mapping_key_arg(tree: FormTree, mutation: dict[str, Any], key: str) -> Any:
    from pydantic_studio.exceptions import PydanticStudioError

    path = _path_arg(mutation)
    value = _required_arg(mutation, key)
    try:
        key_node = _mapping_key_template(tree, path)
    except PydanticStudioError:
        return value
    value = _maybe_decode_literal_choice_index_for_node(
        key_node,
        value,
        mutation.get(f"{key}_choice_index"),
    )
    if key_node.kind == "string" and not isinstance(value, str):
        msg = f"{key} must be a string"
        raise TypeError(msg)
    return _maybe_coerce_wire_seed_for_node(
        key_node,
        value,
        registry=tree.registry,
    )


def _mapping_value_arg(tree: FormTree, path: str, value: Any) -> Any:
    from pydantic_studio.exceptions import PydanticStudioError

    try:
        value_node = _mapping_value_template(tree, path)
    except PydanticStudioError:
        return value
    return _maybe_coerce_wire_seed_for_node(
        value_node,
        value,
        registry=tree.registry,
    )


def _required_arg(mutation: dict[str, Any], key: str) -> Any:
    try:
        return mutation[key]
    except KeyError as exc:
        msg = f"{key} is required"
        raise ValueError(msg) from exc


def _required_string_arg(mutation: dict[str, Any], key: str) -> str:
    value = _required_arg(mutation, key)
    if not isinstance(value, str):
        msg = f"{key} must be a string"
        raise TypeError(msg)
    return value


def _required_int_arg(mutation: dict[str, Any], key: str) -> int:
    value = _required_arg(mutation, key)
    if type(value) is not int:
        msg = f"{key} must be an integer"
        raise TypeError(msg)
    return value


def _path_arg(mutation: dict[str, Any]) -> str:
    return _required_string_arg(mutation, "path")


def _op_arg(mutation: dict[str, Any]) -> str:
    return _required_string_arg(mutation, "op")


def dispatch_mutation(tree: FormTree, mutation: dict[str, Any]) -> ValidationResult:
    """Apply one mutation from the JSON API onto the FormTree.

    Translates the JSON op into the matching ``FormTree`` mutator. Returns
    the mutator's ``ValidationResult`` on success or a failure result if:
    - the ``op`` is unknown / missing
    - the request is missing a required key (``index``, ``key``, etc.)
    - a coercion fails (e.g., non-numeric ``index``)
    - the path is not a string
    - the path doesn't resolve to a node

    The route layer turns malformed requests into 400 responses and keeps
    valid mutation validation failures in the standard 200 response with
    ``validation.ok = false``.
    """
    try:
        op = _op_arg(mutation)
        if op == "set_value":
            path = _path_arg(mutation)
            value = _required_arg(mutation, "value")
            value = _maybe_decode_literal_choice_index(tree, path, value, mutation)
            value = _maybe_decode_encoded_set_value(tree, path, value, mutation)
            try:
                value = _maybe_coerce_typed_value(tree, path, value)
            except ValueError as exc:
                return ValidationResult.fail([str(exc)])
            return tree.set_value(path, value)
        if op == "undo":
            if tree.undo():
                return ValidationResult.ok()
            return ValidationResult.fail(["nothing to undo"])
        if op == "redo":
            if tree.redo():
                return ValidationResult.ok()
            return ValidationResult.fail(["nothing to redo"])
        if op == "add_item":
            path = _path_arg(mutation)
            if "value" in mutation:
                try:
                    value = _sequence_item_arg(tree, path, mutation["value"])
                except ValueError as exc:
                    return ValidationResult.fail([str(exc)])
                return tree.add_item(path, value)
            return tree.add_item(path)
        if op == "insert_item":
            path = _path_arg(mutation)
            index = _required_int_arg(mutation, "index")
            if "value" in mutation:
                try:
                    value = _sequence_item_arg(tree, path, mutation["value"])
                except ValueError as exc:
                    return ValidationResult.fail([str(exc)])
                return tree.insert_item(path, index, value)
            return tree.insert_item(path, index)
        if op == "remove_item":
            return tree.remove_item(
                _path_arg(mutation), _required_int_arg(mutation, "index")
            )
        if op == "move_item":
            return tree.move_item(
                _path_arg(mutation),
                _required_int_arg(mutation, "from"),
                _required_int_arg(mutation, "to"),
            )
        if op == "add_entry":
            path = _path_arg(mutation)
            key = _mapping_key_arg(tree, mutation, "key")
            if "value" in mutation:
                try:
                    value = _mapping_value_arg(tree, path, mutation["value"])
                except ValueError as exc:
                    return ValidationResult.fail([str(exc)])
                return tree.add_entry(
                    path,
                    key=key,
                    value=value,
                )
            return tree.add_entry(path, key=key)
        if op == "remove_entry":
            return tree.remove_entry(
                _path_arg(mutation), _required_int_arg(mutation, "index")
            )
        if op == "rename_key":
            path = _path_arg(mutation)
            return tree.rename_key(
                path,
                _required_int_arg(mutation, "index"),
                _mapping_key_arg(tree, mutation, "new_key"),
            )
        if op == "select_variant":
            path = _path_arg(mutation)
            variant_index = _required_int_arg(mutation, "variant_index")
            if "seed" in mutation:
                try:
                    seed = _union_variant_seed_arg(
                        tree, path, variant_index, mutation["seed"]
                    )
                except ValueError as exc:
                    return ValidationResult.fail([str(exc)])
                return tree.select_variant(path, variant_index, seed)
            return tree.select_variant(
                path,
                variant_index,
            )
        if op == "select_root_variant":
            variant_id = _required_string_arg(mutation, "variant_id")
            if "seed" in mutation:
                try:
                    seed = _root_variant_seed_arg(tree, variant_id, mutation["seed"])
                except ValueError as exc:
                    return ValidationResult.fail([str(exc)])
                return tree.select_root_variant(variant_id, seed)
            return tree.select_root_variant(variant_id)
    except (KeyError, ValueError, TypeError) as exc:
        return ValidationResult.fail([f"mutation failed: {exc}"])
    return ValidationResult.fail([f"unknown op: {op!r}"])
