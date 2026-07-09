"""Builder for nested Pydantic BaseModel subclasses."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast, get_args

from pydantic import (
    BaseModel,
    ValidationError,
)

from pydantic_studio.tree.nodes import GroupNode, MappingNode, SequenceNode
from pydantic_studio.types.aliases import (
    InputPath,
    field_input_paths,
    input_path_or_missing_for_field,
    input_value_or_missing_for_field,
    is_missing_input_value,
)
from pydantic_studio.types.annotated import is_literal_type, is_optional_type, strip_annotated
from pydantic_studio.types.transforms import (
    missing_only_validation_input,
    parse_existing_if_transforming,
    validate_existing,
)
from pydantic_studio.types.utils import EXPLICIT_NULL, field_default

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from pydantic_studio.types.registry import Registry


@dataclass(frozen=True, slots=True)
class _DefaultDerivedModel:
    value: Any


def _is_root_model(model_type: type[BaseModel]) -> bool:
    return bool(getattr(model_type, "__pydantic_root_model__", False))


def _model_allows_extra(model_type: type[BaseModel]) -> bool:
    return model_type.model_config.get("extra") == "allow"


def _root_model_allows_none(model_type: type[BaseModel]) -> bool:
    if not _is_root_model(model_type):
        return False
    root_field = model_type.model_fields.get("root")
    return root_field is not None and _field_allows_none(root_field)


def _field_allows_none(field_info: FieldInfo) -> bool:
    annotation = strip_annotated(field_info.annotation)
    if annotation is Any or annotation is None or annotation is type(None):
        return True
    if is_optional_type(annotation):
        return True
    if is_literal_type(annotation) and None in get_args(annotation):
        return True
    return (
        isinstance(annotation, type)
        and issubclass(annotation, BaseModel)
        and _root_model_allows_none(annotation)
    )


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


def _extra_values_from_model(instance: BaseModel | None) -> dict[str, Any]:
    if instance is None:
        return {}
    extra = getattr(instance, "model_extra", None)
    return dict(extra) if isinstance(extra, Mapping) else {}


def _raw_extra_values(
    model_type: type[BaseModel],
    existing_dict: Mapping[Any, Any],
) -> dict[str, Any]:
    consumed_keys = {
        path[0]
        for field_name, field_info in model_type.model_fields.items()
        for path in field_input_paths(field_name, field_info)
        if path
    }
    return {
        str(key): value
        for key, value in existing_dict.items()
        if key not in consumed_keys and str(key) not in consumed_keys
    }


def _extra_allowed_values(
    model_type: type[BaseModel],
    seed: Any,
    existing_dict: Mapping[Any, Any],
    validated_seed: BaseModel | None,
) -> dict[str, Any]:
    if _is_root_model(model_type) or not _model_allows_extra(model_type):
        return {}
    extra_values = _extra_values_from_model(validated_seed)
    if extra_values:
        return extra_values
    if isinstance(seed, model_type):
        return _extra_values_from_model(seed)
    if seed is not None:
        try:
            return _extra_values_from_model(model_type.model_validate(seed, by_name=True))
        except Exception:
            pass
    return _raw_extra_values(model_type, existing_dict)


def _missing_only_transformed_model_input(
    model_type: type[BaseModel],
    seed: Any,
) -> dict[str, Any] | None:
    if seed is None or isinstance(seed, model_type):
        return None
    try:
        model_type.model_validate(seed, by_name=True)
    except ValidationError as exc:
        available, transformed = missing_only_validation_input(exc)
        if available and isinstance(transformed, dict):
            return transformed
    except Exception:
        return None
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


def _has_model_validators(model_type: type[BaseModel]) -> bool:
    decorators = getattr(model_type, "__pydantic_decorators__", None)
    return bool(getattr(decorators, "model_validators", {}))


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


def _field_validated_or_raw(field_info: FieldInfo, raw: Any) -> Any:
    try:
        return validate_existing(field_info, raw)
    except Exception:
        return raw


def _values_differ(left: Any, right: Any) -> bool:
    try:
        result = left != right
    except Exception:
        return left is not right
    if isinstance(result, bool):
        return result
    try:
        return bool(result)
    except Exception:
        return True


def _model_validator_changed_fields(
    model_type: type[BaseModel],
    existing_dict: dict[str, Any],
    validated_seed: BaseModel,
) -> set[str]:
    fields: set[str] = set()
    for fname, finfo in model_type.model_fields.items():
        raw = input_value_or_missing_for_field(existing_dict, fname, finfo)
        if is_missing_input_value(raw):
            raw = field_default(finfo)
        field_validated = _field_validated_or_raw(finfo, raw)
        if _values_differ(getattr(validated_seed, fname), field_validated):
            fields.add(fname)
    return fields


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
        default_derived_seed = isinstance(existing, _DefaultDerivedModel)
        explicit_null_seed = existing is EXPLICIT_NULL
        seed_from_existing = (
            existing is not None
            and not explicit_null_seed
            and not default_derived_seed
        )
        if default_derived_seed:
            seed = existing.value
        elif explicit_null_seed:
            seed = None
        elif existing is not None:
            seed = existing
        else:
            seed = field_default(field_info)
        validator_fields: set[str] = (
            _field_validator_fields(model_type)
            if seed_from_existing
            else set()
        )
        has_model_validators = (
            seed_from_existing
            and _has_model_validators(model_type)
        )
        prevalidated_seed: BaseModel | None = None
        if _is_root_model(model_type):
            if isinstance(seed, BaseModel):
                existing_dict = {"root": getattr(seed, "root", None)}
            elif seed is None:
                existing_dict = {"root": None} if explicit_null_seed else {}
            else:
                existing_dict = {"root": seed}
        elif isinstance(seed, BaseModel):
            existing_dict = {
                fname: getattr(seed, fname)
                for fname in type(seed).model_fields
            }
        elif isinstance(seed, dict):
            existing_dict = seed
        elif seed is None:
            existing_dict = {}
        elif has_model_validators:
            prevalidated_seed = _validated_existing_model(model_type, seed)
            if prevalidated_seed is None:
                msg = f"expected dict or BaseModel for model value, got {type(seed).__name__}"
                raise TypeError(msg)
            existing_dict = {}
        else:
            msg = f"expected dict or BaseModel for model value, got {type(seed).__name__}"
            raise TypeError(msg)

        if validator_fields or has_model_validators:
            validation_seed = (
                seed
                if has_model_validators or _is_root_model(model_type)
                else _canonical_existing_input(model_type, existing_dict)
            )
            try:
                validated_seed = (
                    prevalidated_seed
                    if prevalidated_seed is not None
                    else _validated_existing_model(model_type, validation_seed)
                )
            except Exception:
                if not has_model_validators or validator_fields:
                    raise
                validated_seed = None
        else:
            validated_seed = None
        if has_model_validators and validated_seed is None:
            partial_input = _missing_only_transformed_model_input(
                model_type,
                validation_seed,
            )
            if partial_input is not None:
                existing_dict = partial_input
        if has_model_validators and validated_seed is not None:
            validator_fields |= _model_validator_changed_fields(
                model_type,
                existing_dict,
                validated_seed,
            )

        provided_model_fields = None
        if isinstance(seed, BaseModel):
            provided_model_fields = seed.model_fields_set if seed_from_existing else set()
        children: list[Any] = []
        for fname, finfo in model_type.model_fields.items():
            child_type = finfo.annotation
            if child_type is None:
                child_type = str  # fallback — shouldn't happen in practice
            child_builder = self._registry.find(child_type)
            child_input_path = input_path_or_missing_for_field(
                existing_dict,
                fname,
                finfo,
            )
            child_existing = input_value_or_missing_for_field(existing_dict, fname, finfo)
            input_missing = is_missing_input_value(child_existing)
            field_was_provided = not input_missing
            if provided_model_fields is not None:
                field_was_provided = fname in provided_model_fields
            model_field_was_omitted = (
                provided_model_fields is not None and not field_was_provided
            )
            if input_missing:
                child_existing = None
            parsed_by_model = (
                not model_field_was_omitted
                and validated_seed is not None
                and fname in validator_fields
            )
            if parsed_by_model:
                child_existing = getattr(validated_seed, fname)
            else:
                child_existing = parse_existing_if_transforming(finfo, child_existing)
            if model_field_was_omitted and isinstance(child_builder, GroupBuilder):
                child_existing = _DefaultDerivedModel(child_existing)
            child = child_builder.build(child_type, finfo, child_existing)
            child.nullable = _field_allows_none(finfo)
            if field_was_provided and child_existing is None:
                _mark_explicit_null(child)
            # The child builder uses ``field_info.alias`` (or "<unnamed>") as a
            # placeholder; overwrite with the real field-attribute name from
            # the parent's ``model_fields`` so users' aliases stay untouched.
            child.name = fname
            if not is_missing_input_value(child_input_path):
                child.validation_input_path = cast("InputPath", child_input_path)
            children.append(child)

        return GroupNode(
            name=field_info.alias or model_type.__name__,
            description=field_info.description,
            required=field_info.is_required(),
            nullable=_root_model_allows_none(model_type),
            schema_class=model_type,
            fields=children,
            extra_values=_extra_allowed_values(
                model_type,
                seed,
                existing_dict,
                validated_seed,
            ),
        )
