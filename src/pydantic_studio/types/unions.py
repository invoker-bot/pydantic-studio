"""Builder for union and Optional annotations.

Optional unions (T | None) are demoted: we strip None and return whatever
the inner builder produces, preserving the field's required-ness while
marking the node nullable. True multi-variant unions become a UnionNode.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from pydantic_studio.tree.nodes import GroupNode, MappingNode, SequenceNode, UnionNode
from pydantic_studio.types.annotated import (
    get_union_args,
    is_optional_type,
    is_union_type,
    strip_annotated,
)
from pydantic_studio.types.transforms import (
    field_info_from_annotation,
    has_transforming_validator,
    parse_existing_if_transforming,
    validate_existing,
)
from pydantic_studio.types.utils import _fq, field_default

if TYPE_CHECKING:
    from pydantic.fields import FieldInfo

    from pydantic_studio.types.registry import Registry


class UnionBuilder:
    """Builds either a UnionNode (true union) or delegates to the inner
    builder (Optional with one non-None variant)."""

    def __init__(self, registry: Registry) -> None:
        self._registry = registry

    def matches(self, type_: type) -> bool:
        return is_union_type(type_)

    def build(self, type_: type, field_info: FieldInfo, existing: Any) -> Any:
        unwrapped = strip_annotated(type_)
        non_none_args = tuple(
            t for t in get_union_args(unwrapped) if t is not type(None)
        )

        # Optional[T] with a single non-None variant → just the inner builder
        # with nullable=True. "Allows None" and "has a default" are separate
        # Pydantic concepts, so keep the field's required-ness intact.
        if is_optional_type(unwrapped) and len(non_none_args) == 1:
            inner_type = non_none_args[0]
            inner_builder = self._registry.find(inner_type)
            inner_field_info = type(field_info).merge_field_infos(
                field_info,
                field_info_from_annotation(inner_type),
            )
            existing = parse_existing_if_transforming(inner_field_info, existing)
            inner = inner_builder.build(inner_type, inner_field_info, existing)
            inner.required = field_info.is_required()
            inner.nullable = True
            # Optional containers and models defaulting to None start
            # *omitted*: their child nodes may carry schema defaults for
            # display, but the field value is still None until the user
            # activates it. Without the flag, to_instance() would
            # materialize empty/defaulted structures instead of
            # round-tripping None.
            if (
                isinstance(inner, (GroupNode, SequenceNode, MappingNode))
                and existing is None
                and field_default(field_info) is None
            ):
                inner.omitted = True
            return inner

        variants = list(non_none_args)
        selected_index, selected = self._preselect(variants, existing)

        if selected is None:
            default = field_default(field_info)
            if default is not None:
                selected_index, selected = self._preselect(variants, default)

        union = UnionNode(
            name=field_info.alias or "<unnamed>",
            description=field_info.description,
            required=field_info.is_required(),
            nullable=is_optional_type(unwrapped),
            variant_type_names=[_fq(v) for v in variants],
            variant_annotations=variants,
            selected_index=selected_index,
            selected=selected,
        )
        union.validation_field_info = field_info if has_transforming_validator(field_info) else None
        return union

    def _preselect(
        self, variants: list[Any], candidate: Any
    ) -> tuple[int | None, Any]:
        """Find the first variant that ``candidate`` belongs to.

        Strategy: exact-type first (prevents bool being captured by int),
        then Pydantic validation for wire/config values, then isinstance
        for already-built instances. For BaseModel variants where those
        fail, try model_validate (covers dict→model coercion). Build the
        variant node on success.
        """
        if candidate is None:
            return None, None
        exact = self._preselect_exact_type(variants, candidate)
        if exact is not None:
            return exact
        validated_union = self._preselect_validated_union(variants, candidate)
        if validated_union is not None:
            return validated_union
        transform_fallback: tuple[int, Any] | None = None
        for i, v_type in enumerate(variants):
            variant_field_info = field_info_from_annotation(v_type)
            if has_transforming_validator(variant_field_info):
                try:
                    parsed = validate_existing(variant_field_info, candidate)
                except ValidationError:
                    if transform_fallback is None:
                        v_builder = self._registry.find(v_type)
                        transform_fallback = (
                            i,
                            v_builder.build(v_type, variant_field_info, candidate),
                        )
                    continue
                v_builder = self._registry.find(v_type)
                selected = v_builder.build(v_type, variant_field_info, parsed)
                return i, selected
            try:
                validated = validate_existing(variant_field_info, candidate)
            except Exception:
                pass
            else:
                v_builder = self._registry.find(v_type)
                selected = v_builder.build(v_type, variant_field_info, validated)
                return i, selected
            try:
                if isinstance(candidate, v_type):
                    v_builder = self._registry.find(v_type)
                    selected = v_builder.build(
                        v_type, variant_field_info, candidate
                    )
                    return i, selected
            except TypeError:
                # Some types (Annotated, generics) reject isinstance; skip.
                continue
            # Dict→BaseModel coercion: when isinstance fails for a BaseModel
            # variant, see whether Pydantic could validate the candidate.
            if (
                isinstance(v_type, type)
                and issubclass(v_type, BaseModel)
                and isinstance(candidate, dict)
            ):
                try:
                    validated = v_type.model_validate(candidate)
                except Exception:
                    continue
                v_builder = self._registry.find(v_type)
                selected = v_builder.build(
                    v_type, variant_field_info, validated
                )
                return i, selected
        if transform_fallback is not None:
            return transform_fallback
        return None, None

    def _preselect_exact_type(
        self,
        variants: list[Any],
        candidate: Any,
    ) -> tuple[int, Any] | None:
        candidate_type = type(candidate)
        for i, v_type in enumerate(variants):
            concrete_type = strip_annotated(v_type)
            if not isinstance(concrete_type, type) or candidate_type is not concrete_type:
                continue
            variant_field_info = field_info_from_annotation(v_type)
            if has_transforming_validator(variant_field_info):
                continue
            v_builder = self._registry.find(v_type)
            selected = v_builder.build(v_type, variant_field_info, candidate)
            return i, selected
        return None

    def _preselect_validated_union(
        self,
        variants: list[Any],
        candidate: Any,
    ) -> tuple[int, Any] | None:
        try:
            validated = TypeAdapter(_union_annotation(variants)).validate_python(candidate)
        except Exception:
            return None
        exact = self._preselect_exact_type(variants, validated)
        if exact is not None:
            return exact
        for i, v_type in enumerate(variants):
            variant_field_info = field_info_from_annotation(v_type)
            try:
                parsed = validate_existing(variant_field_info, candidate)
            except Exception:
                continue
            if not _same_validated_value(parsed, validated):
                continue
            v_builder = self._registry.find(v_type)
            selected = v_builder.build(v_type, variant_field_info, parsed)
            return i, selected
        for i, v_type in enumerate(variants):
            variant_field_info = field_info_from_annotation(v_type)
            try:
                parsed = validate_existing(variant_field_info, validated)
            except Exception:
                continue
            v_builder = self._registry.find(v_type)
            selected = v_builder.build(v_type, variant_field_info, parsed)
            return i, selected
        return None


def _same_validated_value(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, BaseModel):
        return left == right
    if isinstance(left, list | tuple):
        return len(left) == len(right) and all(
            _same_validated_value(left_item, right_item)
            for left_item, right_item in zip(left, right, strict=True)
        )
    if isinstance(left, dict):
        if len(left) != len(right):
            return False
        matched_right_indexes: set[int] = set()
        right_items = list(right.items())
        for left_key, left_value in left.items():
            matched_index = None
            matched_value = None
            for right_index, (right_key, right_value) in enumerate(right_items):
                if right_index in matched_right_indexes:
                    continue
                if _same_validated_value(left_key, right_key):
                    matched_index = right_index
                    matched_value = right_value
                    break
            if matched_index is None or not _same_validated_value(
                left_value, matched_value
            ):
                return False
            matched_right_indexes.add(matched_index)
        return True
    if isinstance(left, set | frozenset):
        if len(left) != len(right):
            return False
        unmatched = list(right)
        for left_item in left:
            for index, right_item in enumerate(unmatched):
                if _same_validated_value(left_item, right_item):
                    unmatched.pop(index)
                    break
            else:
                return False
        return True
    return left == right


def _union_annotation(variants: list[Any]) -> Any:
    annotation = variants[0]
    for variant in variants[1:]:
        annotation = annotation | variant
    return annotation
