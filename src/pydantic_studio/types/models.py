"""Builder for nested Pydantic BaseModel subclasses."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, get_args

from pydantic import (
    BaseModel,
    ValidationError,
)

from pydantic_studio.tree.nodes import GroupNode, MappingNode, SequenceNode
from pydantic_studio.types.aliases import (
    input_value_or_missing_for_field,
    is_missing_input_value,
)
from pydantic_studio.types.annotated import is_literal_type, is_optional_type, strip_annotated
from pydantic_studio.types.transforms import (
    parse_existing_if_transforming,
)
from pydantic_studio.types.utils import field_default

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from pydantic_studio.types.registry import Registry


def _is_root_model(model_type: type[BaseModel]) -> bool:
    return bool(getattr(model_type, "__pydantic_root_model__", False))


def _field_allows_none(field_info: FieldInfo) -> bool:
    annotation = strip_annotated(field_info.annotation)
    if annotation is Any or annotation is None or annotation is type(None):
        return True
    if is_optional_type(annotation):
        return True
    return is_literal_type(annotation) and None in get_args(annotation)


def _mark_explicit_null(child: Any) -> None:
    child.emit_null = True
    if hasattr(child, "omitted"):
        child.omitted = True
    if isinstance(child, GroupNode):
        return
    if isinstance(child, SequenceNode):
        child.items = []
        return
    if isinstance(child, MappingNode):
        child.entries = []
        return
    if hasattr(child, "selected"):
        child.selected = None
    if hasattr(child, "selected_index"):
        child.selected_index = None
    if hasattr(child, "value"):
        child.value = None


def _validated_existing_model(model_type: type[BaseModel], seed: Any) -> BaseModel | None:
    if seed is None:
        return None
    if isinstance(seed, model_type):
        return seed
    try:
        return model_type.model_validate(seed, by_name=True)
    except ValidationError:
        return None


def _field_validator_fields(model_type: type[BaseModel]) -> set[str]:
    decorators = getattr(model_type, "__pydantic_decorators__", None)
    field_validators = getattr(decorators, "field_validators", {})
    fields: set[str] = set()
    for decorator in field_validators.values():
        fields.update(
            field
            for field in decorator.info.fields
            if isinstance(field, str)
        )
    if "*" in fields:
        return set(model_type.model_fields)
    return fields


def _canonical_existing_input(
    model_type: type[BaseModel],
    existing_dict: dict[str, Any],
) -> dict[str, Any]:
    canonical: dict[str, Any] = {}
    for fname, finfo in model_type.model_fields.items():
        value = input_value_or_missing_for_field(existing_dict, fname, finfo)
        if not is_missing_input_value(value):
            canonical[fname] = value
    return canonical


class GroupBuilder:
    """Recursive builder for any ``BaseModel`` subclass.

    Owns a back-reference to the registry so it can dispatch each field of
    the model to whichever builder matches that field's annotation.
    """

    def __init__(self, registry: Registry) -> None:
        self._registry = registry

    def matches(self, type_: type) -> bool:
        unwrapped = strip_annotated(type_)
        return isinstance(unwrapped, type) and issubclass(unwrapped, BaseModel)

    def build(self, type_: type, field_info: FieldInfo, existing: Any) -> GroupNode:
        model_type = strip_annotated(type_)
        assert issubclass(model_type, BaseModel)
        # ``UnionBuilder._preselect`` validates dict-shaped seeds against
        # BaseModel variants and passes the resulting runtime instance
        # through to the inner builder. Pull field attributes directly:
        # ``model_dump(mode="python")`` still applies field serializers,
        # which would turn runtime values back into output wire values
        # before node construction.
        seed = existing if existing is not None else field_default(field_info)
        if _is_root_model(model_type):
            if isinstance(seed, BaseModel):
                existing_dict = {"root": getattr(seed, "root", None)}
            elif seed is None:
                existing_dict = {}
            else:
                existing_dict = {"root": seed}
        elif isinstance(seed, BaseModel):
            existing_dict = {
                fname: getattr(seed, fname)
                for fname in type(seed).model_fields
            }
        elif isinstance(seed, dict):
            existing_dict = seed
        else:
            existing_dict = {}

        validator_fields = (
            _field_validator_fields(model_type)
            if existing is not None
            else set()
        )
        if validator_fields:
            validation_seed = (
                seed
                if _is_root_model(model_type)
                else _canonical_existing_input(model_type, existing_dict)
            )
            validated_seed = _validated_existing_model(model_type, validation_seed)
        else:
            validated_seed = None

        children: list[Any] = []
        for fname, finfo in model_type.model_fields.items():
            child_type = finfo.annotation
            if child_type is None:
                child_type = str  # fallback — shouldn't happen in practice
            child_builder = self._registry.find(child_type)
            child_existing = input_value_or_missing_for_field(existing_dict, fname, finfo)
            explicit_null = child_existing is None
            if is_missing_input_value(child_existing):
                child_existing = None
            parsed_by_model = validated_seed is not None and fname in validator_fields
            if parsed_by_model:
                child_existing = getattr(validated_seed, fname)
                explicit_null = child_existing is None
            else:
                child_existing = parse_existing_if_transforming(finfo, child_existing)
            child = child_builder.build(child_type, finfo, child_existing)
            child.nullable = _field_allows_none(finfo)
            if explicit_null:
                _mark_explicit_null(child)
            # The child builder uses ``field_info.alias`` (or "<unnamed>") as a
            # placeholder; overwrite with the real field-attribute name from
            # the parent's ``model_fields`` so users' aliases stay untouched.
            child.name = fname
            children.append(child)

        return GroupNode(
            name=field_info.alias or model_type.__name__,
            description=field_info.description,
            required=field_info.is_required(),
            schema_class=model_type,
            fields=children,
        )
