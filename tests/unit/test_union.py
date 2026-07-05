"""UnionNode + UnionBuilder coverage. select_variant lives in T15."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, PlainValidator, field_validator

from pydantic_studio import build_form_tree
from pydantic_studio.tree.nodes import BoolNode, FloatNode, IntNode, StringNode, UnionNode
from pydantic_studio.tree.snapshots import draft_load, draft_save
from tests.fixtures.schemas import WithOptional, WithUnion


class _DUEmail(BaseModel):
    """Discriminated-union variant: email channel."""

    kind: Literal["email"] = "email"
    address: str


class _DUSlack(BaseModel):
    """Discriminated-union variant: slack channel."""

    kind: Literal["slack"] = "slack"
    channel: str


_DUNotifier = Annotated[_DUEmail | _DUSlack, Field(discriminator="kind")]


class _DUJob(BaseModel):
    """Holder model for the seeded discriminated-union regression test."""

    notifiers: list[_DUNotifier] = Field(default_factory=list)


class _SeededListPayload(BaseModel):
    items: list[int] = Field(default_factory=list, min_length=1)


class _SeededListUnionHolder(BaseModel):
    value: str | _SeededListPayload


class _SeededMappingPayload(BaseModel):
    settings: dict[str, int] = Field(default_factory=dict)


class _SeededMappingUnionHolder(BaseModel):
    value: str | _SeededMappingPayload


class _ForbidExtraPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = 0


class _ForbidExtraUnionHolder(BaseModel):
    value: str | _ForbidExtraPayload


class _RequiredUnionHolder(BaseModel):
    value: int | str


class _UnsupportedUnionHolder(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    value: int | Callable[[int], int] = 1


class _UnsupportedFirstRequiredUnionHolder(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    value: Callable[[int], int] | int


class _IntBoolUnionHolder(BaseModel):
    value: int | bool = True


class _BoolIntUnionHolder(BaseModel):
    value: bool | int = False


class _FloatIntUnionHolder(BaseModel):
    value: float | int = 0.0


class _RequiredIntBoolUnionHolder(BaseModel):
    value: int | bool


class _RequiredBoolIntUnionHolder(BaseModel):
    value: bool | int


class _RequiredFloatIntUnionHolder(BaseModel):
    value: float | int


class _GeneralPayload(BaseModel):
    x: int


class _SpecificPayload(BaseModel):
    x: int
    y: int


class _SmartModelUnionHolder(BaseModel):
    value: _GeneralPayload | _SpecificPayload


class _SmartGenericListUnionHolder(BaseModel):
    value: list[int] | list[str]


class _AnnotatedUnionHolder(BaseModel):
    value: Annotated[int, Field(gt=0)] | Annotated[str, Field(min_length=2)]


def _reject_blocked_union_value(value: Any) -> int | str:
    if value == "blocked":
        raise ValueError("union blocked")
    return value


class _PlainValidatorUnionHolder(BaseModel):
    value: Annotated[
        int | str,
        PlainValidator(_reject_blocked_union_value),
    ] = 1


class _FieldValidatorUnionHolder(BaseModel):
    value: int | str = 1

    @field_validator("value")
    @classmethod
    def reject_bad_variant(cls, value: Any) -> Any:
        if value == "bad":
            raise TypeError("bad union variant blocked")
        return value


class _RequiredPlainValidatorUnionHolder(BaseModel):
    value: Annotated[
        int | str,
        PlainValidator(_reject_blocked_union_value),
    ]


def _reject_null_union_value(value: Any) -> Any:
    if value is None:
        raise ValueError("null union blocked")
    return value


class _NullRejectingOptionalUnionHolder(BaseModel):
    value: Annotated[
        int | str | None,
        PlainValidator(_reject_null_union_value),
    ] = 1


def _reject_blocked_payload(value: Any) -> str | _SeededListPayload:
    candidate = (
        _SeededListPayload.model_validate(value)
        if isinstance(value, dict)
        else value
    )
    if isinstance(candidate, _SeededListPayload) and 9 in candidate.items:
        raise ValueError("payload blocked")
    return candidate


class _PlainValidatorGroupUnionHolder(BaseModel):
    value: Annotated[
        str | _SeededListPayload,
        PlainValidator(_reject_blocked_payload),
    ] = Field(default_factory=_SeededListPayload)


def _reject_blocked_sequence(value: Any) -> str | list[int]:
    if value == [9]:
        raise ValueError("sequence blocked")
    return value


class _PlainValidatorSequenceUnionHolder(BaseModel):
    value: Annotated[
        str | list[int],
        PlainValidator(_reject_blocked_sequence),
    ] = "start"


def _reject_blocked_mapping(value: Any) -> str | dict[str, int]:
    if value == {"x": 9}:
        raise ValueError("mapping blocked")
    return value


class _PlainValidatorMappingUnionHolder(BaseModel):
    value: Annotated[
        str | dict[str, int],
        PlainValidator(_reject_blocked_mapping),
    ] = "start"


class _NestedUnionPayload(BaseModel):
    choice: int | str = 1


def _reject_bad_nested_union_payload(value: Any) -> str | _NestedUnionPayload:
    candidate = _NestedUnionPayload.model_validate(value) if isinstance(value, dict) else value
    if isinstance(candidate, _NestedUnionPayload) and candidate.choice == "bad":
        raise ValueError("payload choice blocked")
    return candidate


class _PlainValidatorNestedUnionHolder(BaseModel):
    value: Annotated[
        str | _NestedUnionPayload,
        PlainValidator(_reject_bad_nested_union_payload),
    ] = Field(default_factory=_NestedUnionPayload)


def _reject_empty_variant_sequence(value: Any) -> Any:
    if value == []:
        raise ValueError("variant sequence blocked")
    return value


class _PlainValidatorSequenceVariantUnionHolder(BaseModel):
    value: str | Annotated[
        list[int],
        PlainValidator(_reject_empty_variant_sequence),
    ] = "start"


def _reject_empty_variant_mapping(value: Any) -> Any:
    if value == {}:
        raise ValueError("variant mapping blocked")
    return value


class _PlainValidatorMappingVariantUnionHolder(BaseModel):
    value: str | Annotated[
        dict[str, int],
        PlainValidator(_reject_empty_variant_mapping),
    ] = "start"


class _OptionalAnnotatedHolder(BaseModel):
    maybe_count: Annotated[int, Field(gt=0)] | None = None
    maybe_name: Annotated[str, Field(min_length=2)] | None = None


class _OptionalGroupUnionHolder(BaseModel):
    class Child(BaseModel):
        value: int | str = 1

    child: Child | None = None


class _GroupUnionHolder(BaseModel):
    class Child(BaseModel):
        value: int | str = 1

    child: Child = Child()


def test_optional_demotes_to_inner_type_node() -> None:
    """``str | None`` becomes a StringNode with required=False, NOT a UnionNode."""
    tree = build_form_tree(WithOptional)
    nick = tree.root.find("nickname")
    assert isinstance(nick, StringNode)
    assert nick.required is False
    age = tree.root.find("age")
    assert isinstance(age, IntNode)
    assert age.required is False


def test_optional_annotated_int_preserves_constraints_without_mutating() -> None:
    tree = build_form_tree(_OptionalAnnotatedHolder)
    count = tree.root.find("maybe_count")
    assert isinstance(count, IntNode)

    result = tree.set_value("maybe_count", -1)

    assert result.ok is False
    assert result.errors == ("must be > 0",)
    assert "maybe_count" not in tree.to_python()
    assert tree.snapshots == []


def test_optional_annotated_string_preserves_constraints_without_mutating() -> None:
    tree = build_form_tree(_OptionalAnnotatedHolder)
    name = tree.root.find("maybe_name")
    assert isinstance(name, StringNode)

    result = tree.set_value("maybe_name", "x")

    assert result.ok is False
    assert result.errors == ("length must be >= 2",)
    assert "maybe_name" not in tree.to_python()
    assert tree.snapshots == []


def test_true_union_becomes_union_node() -> None:
    tree = build_form_tree(WithUnion)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.variant_type_names == ["builtins.int", "builtins.str"]


def test_union_pre_populated_from_existing_int() -> None:
    tree = build_form_tree(WithUnion, existing={"value": 42})
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 42


def test_union_pre_populated_from_existing_str() -> None:
    tree = build_form_tree(WithUnion, existing={"value": "hi"})
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "hi"


@pytest.mark.parametrize("existing", [True, False])
def test_union_preselect_preserves_existing_bool_when_int_variant_is_first(
    existing: bool,
) -> None:
    tree = build_form_tree(_IntBoolUnionHolder, existing={"value": existing})
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, BoolNode)
    assert val.selected.value is existing
    assert tree.to_instance().value is existing


def test_union_preselect_preserves_default_bool_when_int_variant_is_first() -> None:
    tree = build_form_tree(_IntBoolUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, BoolNode)
    assert val.selected.value is True
    assert tree.to_instance().value is True


@pytest.mark.parametrize(
    ("model", "existing", "selected_index", "node_type", "expected"),
    [
        (_RequiredIntBoolUnionHolder, "1", 0, IntNode, 1),
        (_RequiredIntBoolUnionHolder, "true", 1, BoolNode, True),
        (_RequiredBoolIntUnionHolder, "1", 0, BoolNode, True),
        (_RequiredFloatIntUnionHolder, "1", 0, FloatNode, 1.0),
    ],
)
def test_union_preselect_parses_existing_wire_values_before_required_check(
    model: type[BaseModel],
    existing: str,
    selected_index: int,
    node_type: type,
    expected: int | float | bool,
) -> None:
    tree = build_form_tree(model, existing={"value": existing})
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == selected_index
    assert isinstance(val.selected, node_type)
    assert val.selected.value == expected
    assert tree.to_instance().value == expected


def test_union_preselect_keeps_more_specific_model_payload_fields() -> None:
    tree = build_form_tree(
        _SmartModelUnionHolder,
        existing={"value": {"x": "1", "y": "2"}},
    )
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert val.to_python() == {"x": 1, "y": 2}
    instance_value = tree.to_instance().value
    assert isinstance(instance_value, _SpecificPayload)
    assert instance_value.model_dump() == {"x": 1, "y": 2}


def test_union_preselect_preserves_smart_generic_list_choice() -> None:
    tree = build_form_tree(
        _SmartGenericListUnionHolder,
        existing={"value": ["1", "2"]},
    )

    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert val.to_python() == ["1", "2"]
    instance_value = tree.to_instance().value
    assert instance_value == ["1", "2"]
    assert all(isinstance(item, str) for item in instance_value)


def test_union_to_python_returns_inner_value() -> None:
    tree = build_form_tree(WithUnion, existing={"value": 7})
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.to_python() == 7


def test_union_to_instance_round_trip() -> None:
    tree = build_form_tree(WithUnion, existing={"value": "hello"})
    instance = tree.to_instance()
    assert instance.value == "hello"


def test_select_variant_switches_to_str() -> None:
    tree = build_form_tree(WithUnion, existing={"value": 42})
    result = tree.select_variant("value", 1)  # switch to str
    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, StringNode)
    assert val.selected.value is None  # fresh; previous int 42 is discarded


def test_select_variant_inside_omitted_optional_group_materializes_parent() -> None:
    tree = build_form_tree(_OptionalGroupUnionHolder)

    result = tree.select_variant("child.value", 1, seed="seeded")

    assert result.ok is True
    assert tree.to_python() == {"child": {"value": "seeded"}}
    assert tree.to_instance().child == _OptionalGroupUnionHolder.Child(value="seeded")


def test_set_value_group_replacement_can_switch_nested_union_variant() -> None:
    tree = build_form_tree(_GroupUnionHolder)

    result = tree.set_value("child", {"value": "seeded"})

    assert result.ok is True
    value = tree.root.find("child").find("value")
    assert isinstance(value, UnionNode)
    assert value.selected_index == 1
    assert isinstance(value.selected, StringNode)
    assert value.selected.value == "seeded"
    assert tree.to_instance().child == _GroupUnionHolder.Child(value="seeded")


def test_select_variant_current_index_is_noop_without_seed() -> None:
    tree = build_form_tree(WithUnion, existing={"value": "initial"})
    assert tree.set_value("value", "edited").ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    selected_before = val.selected
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.select_variant("value", 1)

    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert val.selected is selected_before
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "edited"
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_select_variant_undo_restores() -> None:
    tree = build_form_tree(WithUnion, existing={"value": 42})
    tree.select_variant("value", 1)
    assert tree.undo() is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 42


def test_select_variant_out_of_range_returns_error() -> None:
    tree = build_form_tree(WithUnion)
    result = tree.select_variant("value", 99)
    assert result.ok is False
    assert any("out of range" in e for e in result.errors)


@pytest.mark.parametrize("bad_index", [True, 1.2])
def test_select_variant_rejects_non_integer_index_without_mutating(bad_index) -> None:
    tree = build_form_tree(WithUnion, existing={"value": 42})
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    selected_before = val.selected
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.select_variant("value", bad_index)

    assert result.ok is False
    assert result.errors == ("variant_index must be an integer",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert val.selected is selected_before
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 42
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_select_variant_with_seed_value() -> None:
    """Optional second arg lets caller seed the new variant's value."""
    tree = build_form_tree(WithUnion)
    result = tree.select_variant("value", 1, seed="seeded")
    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected.value == "seeded"
    assert val.error is None


def test_select_variant_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(_FieldValidatorUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    selected_before = val.selected
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.select_variant("value", 1, seed="bad")

    assert result.ok is False
    assert result.errors == ("bad union variant blocked",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert val.selected is selected_before
    assert val.to_python() == 1
    assert val.error == "bad union variant blocked"
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_select_variant_clears_stale_union_error_after_prior_failure() -> None:
    tree = build_form_tree(WithUnion)
    failed = tree.set_value("value", ["not", "supported"])
    assert failed.ok is False
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.error is not None

    result = tree.select_variant("value", 1, seed="recovered")

    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "recovered"
    assert val.error is None


def test_set_value_keeps_matching_selected_union_variant() -> None:
    tree = build_form_tree(WithUnion)

    result = tree.set_value("value", 42)

    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 42


def test_set_value_switches_to_later_matching_union_variant() -> None:
    tree = build_form_tree(WithUnion)

    result = tree.set_value("value", "ready")

    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "ready"


def test_set_value_selects_matching_unselected_required_union_variant() -> None:
    tree = build_form_tree(_RequiredUnionHolder)

    result = tree.set_value("value", "ready")

    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "ready"


def test_set_value_rejects_unmatched_unselected_union_without_mutating() -> None:
    tree = build_form_tree(_RequiredUnionHolder)

    result = tree.set_value("value", ["not", "supported"])

    assert result.ok is False
    assert result.errors == (
        "no union variant accepted value: "
        "variant 0 (builtins.int): expected int, got list; "
        "variant 1 (builtins.str): expected str, got list",
    )
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index is None
    assert val.selected is None
    assert tree.snapshots == []


def test_set_value_rejects_annotated_unselected_union_variant_without_mutating() -> None:
    tree = build_form_tree(_AnnotatedUnionHolder)

    result = tree.set_value("value", -1)

    assert result.ok is False
    assert result.errors == (
        "no union variant accepted value: "
        "variant 0 (builtins.int): must be > 0; "
        "variant 1 (builtins.str): expected str, got int",
    )
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index is None
    assert val.selected is None
    assert tree.snapshots == []


def test_set_value_rejects_union_field_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_PlainValidatorUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1

    result = tree.set_value("value", "blocked")

    assert result.ok is False
    assert result.errors == ("Value error, union blocked",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1
    assert tree.snapshots == []


def test_set_value_rejects_unselected_union_field_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_RequiredPlainValidatorUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index is None
    assert val.selected is None

    result = tree.set_value("value", "blocked")

    assert result.ok is False
    assert result.errors == ("Value error, union blocked",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index is None
    assert val.selected is None
    assert tree.snapshots == []


def test_set_value_rejects_selected_group_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(
        _PlainValidatorGroupUnionHolder,
        existing={"value": {"items": [1]}},
    )

    result = tree.set_value("value", {"items": [9]})

    assert result.ok is False
    assert result.errors == ("Value error, payload blocked",)
    assert tree.to_instance().value == _SeededListPayload(items=[1])
    assert tree.snapshots == []


def test_set_value_rejects_nested_group_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(
        _PlainValidatorGroupUnionHolder,
        existing={"value": {"items": [1]}},
    )

    result = tree.set_value("value.items", [9])

    assert result.ok is False
    assert result.errors == ("Value error, payload blocked",)
    assert tree.to_instance().value == _SeededListPayload(items=[1])
    assert tree.snapshots == []


def test_add_item_rejects_nested_group_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(
        _PlainValidatorGroupUnionHolder,
        existing={"value": {"items": [1]}},
    )

    result = tree.add_item("value.items", 9)

    assert result.ok is False
    assert result.errors == ("Value error, payload blocked",)
    assert tree.to_instance().value == _SeededListPayload(items=[1])
    assert tree.snapshots == []


def test_set_value_rejects_nested_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(
        _PlainValidatorNestedUnionHolder,
        existing={"value": {"choice": 1}},
    )

    result = tree.set_value("value.choice", "bad")

    assert result.ok is False
    assert result.errors == ("Value error, payload choice blocked",)
    assert tree.to_instance().value == _NestedUnionPayload(choice=1)
    assert tree.snapshots == []


def test_select_variant_rejects_nested_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(
        _PlainValidatorNestedUnionHolder,
        existing={"value": {"choice": 1}},
    )

    result = tree.select_variant("value.choice", 1, seed="bad")

    assert result.ok is False
    assert result.errors == ("Value error, payload choice blocked",)
    assert tree.to_instance().value == _NestedUnionPayload(choice=1)
    assert tree.snapshots == []


def test_set_value_rejects_selected_sequence_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_PlainValidatorSequenceUnionHolder)
    assert tree.select_variant("value", 1, seed=[1]).ok is True

    result = tree.set_value("value", [9])

    assert result.ok is False
    assert result.errors == ("Value error, sequence blocked",)
    assert tree.to_instance().value == [1]
    assert len(tree.snapshots) == 1


def test_set_value_rejects_selected_mapping_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_PlainValidatorMappingUnionHolder)
    assert tree.select_variant("value", 1, seed={"x": 1}).ok is True

    result = tree.set_value("value", {"x": 9})

    assert result.ok is False
    assert result.errors == ("Value error, mapping blocked",)
    assert tree.to_instance().value == {"x": 1}
    assert len(tree.snapshots) == 1


def test_set_value_rejects_sequence_variant_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_PlainValidatorSequenceVariantUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "start"

    result = tree.set_value("value", [])

    assert result.ok is False
    assert result.errors == (
        "no union variant accepted value: "
        "variant 0 (builtins.str): expected str, got list; "
        'variant 1 (typing.List["builtins.int"]): '
        "Value error, variant sequence blocked",
    )
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "start"
    assert tree.snapshots == []


def test_select_variant_rejects_invalid_seed_without_mutating() -> None:
    tree = build_form_tree(WithUnion, existing={"value": "keep-me"})

    result = tree.select_variant("value", 0, seed="not-an-int")

    assert result.ok is False
    assert any("expected int" in error for error in result.errors)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "keep-me"
    assert tree.snapshots == []


def test_select_variant_rejects_annotated_seed_without_mutating() -> None:
    tree = build_form_tree(_AnnotatedUnionHolder)

    result = tree.select_variant("value", 1, seed="x")

    assert result.ok is False
    assert result.errors == ("length must be >= 2",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index is None
    assert val.selected is None
    assert tree.snapshots == []


def test_select_variant_rejects_explicit_none_seed_without_mutating() -> None:
    tree = build_form_tree(WithUnion, existing={"value": "keep-me"})

    result = tree.select_variant("value", 0, seed=None)

    assert result.ok is False
    assert result.errors == ("value is required",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "keep-me"
    assert tree.snapshots == []


def test_select_variant_rejects_unsupported_variant_without_mutating() -> None:
    tree = build_form_tree(_UnsupportedUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1

    result = tree.select_variant("value", 1)

    assert result.ok is False
    assert result.errors == (
        "No NodeBuilder registered for type: collections.abc.Callable[[int], int]",
    )
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1
    assert tree.snapshots == []


def test_set_value_skips_unsupported_union_variant_and_accepts_supported_later() -> None:
    tree = build_form_tree(_UnsupportedFirstRequiredUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index is None
    assert val.selected is None

    result = tree.set_value("value", 2)

    assert result.ok is True
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 1
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 2


def test_set_value_reports_unsupported_union_variant_without_mutating() -> None:
    tree = build_form_tree(_UnsupportedUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1

    result = tree.set_value("value", "not-an-int")

    assert result.ok is False
    assert result.errors == (
        "no union variant accepted value: "
        "variant 0 (builtins.int): expected int, got str; "
        "variant 1 (collections.abc.Callable): "
        "No NodeBuilder registered for type: collections.abc.Callable[[int], int]",
    )
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1
    assert tree.snapshots == []


def test_set_value_rejects_null_union_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_NullRejectingOptionalUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1

    result = tree.set_value("value", None)

    assert result.ok is False
    assert result.errors == ("Value error, null union blocked",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1
    assert tree.snapshots == []


def test_select_variant_rejects_union_field_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_PlainValidatorUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1

    result = tree.select_variant("value", 1, seed="blocked")

    assert result.ok is False
    assert result.errors == ("Value error, union blocked",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, IntNode)
    assert val.selected.value == 1
    assert tree.snapshots == []


def test_select_variant_rejects_mapping_variant_plain_validator_without_mutating() -> None:
    tree = build_form_tree(_PlainValidatorMappingVariantUnionHolder)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "start"

    result = tree.select_variant("value", 1, seed={})

    assert result.ok is False
    assert result.errors == ("Value error, variant mapping blocked",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "start"
    assert tree.snapshots == []


def test_select_variant_rejects_group_seed_shape_without_mutating() -> None:
    tree = build_form_tree(_SeededListUnionHolder, existing={"value": "keep-me"})

    result = tree.select_variant("value", 1, seed="not-a-model")

    assert result.ok is False
    assert result.errors == ("expected dict/BaseModel for group seed, got str",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "keep-me"
    assert tree.snapshots == []


def test_select_variant_rejects_sequence_seed_constraint_without_mutating() -> None:
    tree = build_form_tree(_SeededListUnionHolder, existing={"value": "keep-me"})

    result = tree.select_variant("value", 1, seed={"items": []})

    assert result.ok is False
    assert result.errors == ("items: length must be >= 1",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "keep-me"
    assert tree.snapshots == []


def test_select_variant_rejects_sequence_seed_item_without_mutating() -> None:
    tree = build_form_tree(_SeededListUnionHolder, existing={"value": "keep-me"})

    result = tree.select_variant("value", 1, seed={"items": ["1"]})

    assert result.ok is False
    assert result.errors == ("items: [0]: expected int, got str",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "keep-me"
    assert tree.snapshots == []


def test_select_variant_rejects_mapping_seed_value_without_mutating() -> None:
    tree = build_form_tree(_SeededMappingUnionHolder, existing={"value": "keep-me"})

    result = tree.select_variant("value", 1, seed={"settings": {"workers": "1"}})

    assert result.ok is False
    assert result.errors == ("settings: ['workers']: expected int, got str",)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "keep-me"
    assert tree.snapshots == []


def test_set_value_replaces_selected_group_union_variant_and_undoes() -> None:
    tree = build_form_tree(_SeededListUnionHolder, existing={"value": {"items": [1]}})

    result = tree.set_value("value", {"items": [2, 3]})

    assert result.ok is True
    assert tree.to_instance().value == _SeededListPayload(items=[2, 3])
    assert tree.undo() is True
    assert tree.to_instance().value == _SeededListPayload(items=[1])


def test_set_value_rejects_invalid_selected_group_union_variant_without_mutating() -> None:
    tree = build_form_tree(_SeededListUnionHolder, existing={"value": {"items": [1]}})

    result = tree.set_value("value", {"items": []})

    assert result.ok is False
    assert result.errors == ("items: length must be >= 1",)
    assert tree.to_instance().value == _SeededListPayload(items=[1])
    assert tree.snapshots == []


def test_select_variant_rejects_extra_forbidden_seed_field_without_mutating() -> None:
    tree = build_form_tree(_ForbidExtraUnionHolder, existing={"value": "keep-me"})

    result = tree.select_variant("value", 1, seed={"count": 1, "stale": "ignored"})

    assert result.ok is False
    assert any("extra seed field 'stale'" in error for error in result.errors)
    val = tree.root.find("value")
    assert isinstance(val, UnionNode)
    assert val.selected_index == 0
    assert isinstance(val.selected, StringNode)
    assert val.selected.value == "keep-me"
    assert tree.snapshots == []


def test_discriminated_union_in_list_preserves_inner_field_values() -> None:
    """Regression: ``UnionBuilder._preselect`` validates a dict seed into
    a BaseModel instance and passes that instance to the inner builder.
    Previously ``GroupBuilder.build`` only accepted dict-shaped ``existing``,
    so the validated instance got dropped and every inner field was None —
    ``to_instance()`` then failed with ``union_tag_not_found``.
    """
    tree = build_form_tree(
        _DUJob,
        existing={
            "notifiers": [
                {"kind": "email", "address": "ops@example.com"},
                {"kind": "slack", "channel": "#ops"},
            ],
        },
    )
    instance = tree.to_instance()
    assert len(instance.notifiers) == 2
    assert isinstance(instance.notifiers[0], _DUEmail)
    assert instance.notifiers[0].address == "ops@example.com"
    assert isinstance(instance.notifiers[1], _DUSlack)
    assert instance.notifiers[1].channel == "#ops"


def test_select_variant_with_annotated_variant() -> None:
    """Regression (Sentry hft-python #15 — ``NoBuilderError: typing.Annotated``):
    selecting a union variant that is itself ``Annotated[T, ...]`` must build
    T's node, not crash. ``variant_type_names`` stored each variant via ``_fq``,
    which collapsed ``Annotated[bool, Strict()]`` (``pydantic.StrictBool``) to the
    bare ``typing.Annotated`` — the inner type lost — so ``select_variant``
    raised NoBuilderError at registry lookup. Mirrors ``hft``'s
    ``condition: Optional[Union[StrictBool, str]]`` executor field that crashed
    ``hft config gen executor --web``.
    """
    from pydantic import StrictBool

    class M(BaseModel):
        condition: StrictBool | str | None = None

    tree = build_form_tree(M)
    union = tree.root.find("condition")
    assert isinstance(union, UnionNode)
    # The StrictBool variant must not collapse to the builder-less special form.
    assert "typing.Annotated" not in union.variant_type_names
    result = tree.select_variant("condition", 0)  # the StrictBool (bool) variant
    assert result.ok is True, result.errors
    union = tree.root.find("condition")
    assert isinstance(union, UnionNode)
    assert union.selected_index == 0
    assert isinstance(union.selected, BoolNode)


def test_draft_load_select_variant_uses_local_runtime_annotation(tmp_path) -> None:
    class LocalEmail(BaseModel):
        address: str = "ops@example.com"

    class LocalSlack(BaseModel):
        channel: str = "#ops"

    class Config(BaseModel):
        notifier: LocalEmail | LocalSlack | None = None

    tree = build_form_tree(Config)
    target = tmp_path / "draft.json"

    draft_save(tree, target)
    loaded = draft_load(target, Config)
    result = loaded.select_variant("notifier", 1)

    assert result.ok is True, result.errors
    notifier = loaded.root.find("notifier")
    assert isinstance(notifier, UnionNode)
    assert notifier.selected_index == 1
    assert notifier.selected.to_python() == {"channel": "#ops"}
