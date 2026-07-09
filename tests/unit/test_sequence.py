"""SequenceNode shape and discriminator round-trip."""

from __future__ import annotations

import typing
from collections import deque
from collections.abc import Callable, MutableSequence, MutableSet, Sequence, Set
from typing import Annotated, Any, cast

import pytest
from pydantic import BaseModel, Field, PlainValidator, create_model, field_validator

from pydantic_studio import build_form_tree
from pydantic_studio.tree.builder import default_registry
from pydantic_studio.tree.nodes import GroupNode, IntNode, SequenceNode, StringNode
from pydantic_studio.tree.snapshots import draft_load, draft_save
from tests.fixtures.schemas import WithFixedTuple, WithList, WithSet, WithTuple


class ConstrainedList(BaseModel):
    tags: list[str] = Field(default_factory=lambda: ["a"], min_length=1, max_length=2)


class OptionalListHost(BaseModel):
    tags: list[str] | None = None
    seeded: list[str] | None = Field(default_factory=lambda: ["default"])


class AbstractSequenceHost(BaseModel):
    values: Sequence[str] = Field(default_factory=list)


class MutableSequenceHost(BaseModel):
    values: MutableSequence[str] = Field(default_factory=list)


class DequeHost(BaseModel):
    values: deque[str] = Field(default_factory=deque)


class DequeDefaultHost(BaseModel):
    values: deque[str] = Field(default_factory=lambda: deque(["a", "b"]))


class OptionalGroupListHost(BaseModel):
    class Child(BaseModel):
        tags: list[str] = Field(default_factory=list)

    child: Child | None = None


class AnnotatedItemListHost(BaseModel):
    values: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list)


def test_draft_load_add_item_uses_local_runtime_annotation(tmp_path) -> None:
    class LocalChild(BaseModel):
        count: int = 1

    class LocalConfig(BaseModel):
        children: list[LocalChild] = Field(default_factory=list)

    tree = build_form_tree(LocalConfig)
    target = tmp_path / "draft.json"

    draft_save(tree, target)
    loaded = draft_load(target, LocalConfig)
    result = loaded.add_item("children", {"count": 2})

    assert result.ok is True, result.errors
    children = loaded.root.find("children")
    assert isinstance(children, SequenceNode)
    assert isinstance(children.items[0], GroupNode)
    assert children.items[0].schema_class is LocalChild
    assert loaded.to_python() == {"children": [{"count": 2}]}


def _reject_zero_sequence_item(value: Any) -> int:
    value = int(value)
    if value == 0:
        raise ValueError("zero sequence item blocked")
    return value


class AbstractSequenceAnnotatedItemHost(BaseModel):
    values: Sequence[Annotated[int, PlainValidator(_reject_zero_sequence_item)]] = (
        Field(default_factory=list)
    )


class RequiredUnsupportedItemListHost(BaseModel):
    callbacks: list[Callable[[], None]]


class EmptyDefaultUnsupportedItemListHost(BaseModel):
    callbacks: list[Callable[[], None]] = Field(default_factory=list)


class WithAnySet(BaseModel):
    values: set[Any] = Field(default_factory=set)


class WithFrozenSet(BaseModel):
    flags: frozenset[str] = Field(default_factory=frozenset)


class AbstractSetHost(BaseModel):
    values: Set[str] = Field(default_factory=frozenset)


class MutableSetHost(BaseModel):
    values: MutableSet[str] = Field(default_factory=set)


class PlainTupleHost(BaseModel):
    payload: tuple = ()


class NullableFixedTupleHost(BaseModel):
    pair: tuple[int | None, str | None]


class ExplodingEqItem:
    def __hash__(self) -> int:
        return 42

    def __eq__(self, other: object) -> bool:
        raise RuntimeError("comparison exploded")

    def __repr__(self) -> str:
        return "ExplodingEqItem()"


def _reject_empty_sequence(value: Any) -> list[int]:
    if value == []:
        raise ValueError("empty sequence blocked")
    return list(value)


class PlainValidatorListHost(BaseModel):
    values: Annotated[list[int], PlainValidator(_reject_empty_sequence)] = [1]


def _reject_empty_nested_sequence(value: Any) -> list[int]:
    values = list(value)
    if not values:
        raise ValueError("empty nested sequence blocked")
    return values


class NestedPlainValidatorSequenceHost(BaseModel):
    values: list[
        Annotated[list[int], PlainValidator(_reject_empty_nested_sequence)]
    ] = Field(default_factory=list)


class FieldValidatorListHost(BaseModel):
    values: list[int] = Field(default_factory=lambda: [1, 2])

    @field_validator("values")
    @classmethod
    def reject_invalid_values(cls, value: list[int]) -> list[int]:
        if not value:
            raise TypeError("values cannot be empty")
        if 0 in value:
            raise TypeError("values cannot contain zero")
        if value != sorted(value):
            raise TypeError("values must stay sorted")
        return value


class TypeErrorSequenceItem(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def reject_bad_name(cls, value: str) -> str:
        if value == "bad":
            raise TypeError("bad sequence item")
        return value


class TypeErrorSequenceItemHost(BaseModel):
    values: list[TypeErrorSequenceItem] = Field(default_factory=list)


def _reject_null_sequence(value: Any) -> Any:
    if value is None:
        raise ValueError("null sequence blocked")
    return value


class NullRejectingOptionalListHost(BaseModel):
    values: Annotated[list[int] | None, PlainValidator(_reject_null_sequence)] = Field(
        default_factory=lambda: [1]
    )


def test_sequence_node_construct() -> None:
    node = SequenceNode(
        name="tags",
        origin="list",
        items=[StringNode(name="0", value="a"), StringNode(name="1", value="b")],
        item_type_name="builtins.str",
    )
    assert node.kind == "sequence"
    assert node.origin == "list"
    assert len(node.items) == 2


def test_sequence_node_round_trips_through_group() -> None:
    """A SequenceNode embedded in a GroupNode must serialize and rehydrate
    without losing its kind discriminator."""
    seq = SequenceNode(
        name="tags",
        origin="list",
        items=[StringNode(name="0", value="a")],
        item_type_name="builtins.str",
    )
    group = GroupNode.model_construct(
        name="root",
        kind="group",
        schema_class=__import__("pydantic").BaseModel,
        fields=[seq],
    )
    raw = group.model_dump_json()
    rehydrated = GroupNode.model_validate_json(raw)
    inner = rehydrated.fields[0]
    assert isinstance(inner, SequenceNode)
    assert inner.origin == "list"
    assert inner.items[0].value == "a"


def test_sequence_to_python_returns_list_of_item_values() -> None:
    seq = SequenceNode(
        name="tags",
        origin="list",
        items=[StringNode(name="0", value="a"), StringNode(name="1", value="b")],
        item_type_name="builtins.str",
    )
    assert seq.to_python() == ["a", "b"]


def test_sequence_to_python_for_set_origin_returns_set() -> None:
    seq = SequenceNode(
        name="tags",
        origin="set",
        items=[StringNode(name="0", value="a"), StringNode(name="1", value="b")],
        item_type_name="builtins.str",
    )
    assert seq.to_python() == {"a", "b"}


def test_sequence_to_python_for_tuple_origin_returns_tuple() -> None:
    seq = SequenceNode(
        name="tags",
        origin="tuple",
        items=[StringNode(name="0", value="a")],
        item_type_name="builtins.str",
    )
    assert seq.to_python() == ("a",)


def test_list_builder_constructs_sequence_node() -> None:
    tree = build_form_tree(WithList)
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert tags.origin == "list"
    assert tags.item_type_name == "builtins.str"
    assert tags.items == []


@pytest.mark.parametrize(
    ("annotation", "existing", "expected"),
    [(list, [1, "two"], [1, "two"]), (set, {1, "two"}, {1, "two"})],
)
def test_bare_sequence_uses_any_items(
    annotation: type,
    existing: Any,
    expected: Any,
) -> None:
    model = create_model("BareSequence", value=(annotation, annotation()))

    tree = build_form_tree(model, existing={"value": existing})

    value = tree.root.find("value")
    assert isinstance(value, SequenceNode)
    assert value.item_annotation is Any
    assert value.item_type_name == "typing.Any"
    assert tree.to_instance().value == expected


@pytest.mark.parametrize(
    ("annotation", "new_item", "expected"),
    [(list, {"nested": True}, [{"nested": True}]), (set, 3, {3})],
)
def test_bare_sequence_empty_container_accepts_any_item_mutation(
    annotation: type,
    new_item: Any,
    expected: Any,
) -> None:
    model = create_model("EmptyBareSequence", value=(annotation, annotation()))
    tree = build_form_tree(model)

    result = tree.add_item("value", new_item)

    value = tree.root.find("value")
    assert result.ok is True, result.errors
    assert isinstance(value, SequenceNode)
    assert value.item_annotation is Any
    assert value.item_type_name == "typing.Any"
    assert tree.to_instance().value == expected


@pytest.mark.parametrize(
    ("annotation", "default_factory"),
    [
        pytest.param(typing.Sequence, list, id="sequence"),
        pytest.param(typing.MutableSequence, list, id="mutable-sequence"),
        pytest.param(typing.Set, set, id="set"),  # noqa: UP006 - legacy alias regression
        pytest.param(typing.MutableSet, set, id="mutable-set"),
    ],
)
def test_unparameterized_abstract_sequence_retains_str_item_metadata(
    annotation: Any,
    default_factory: Callable[[], Any],
) -> None:
    model = create_model(
        "UnparameterizedAbstractSequence",
        value=(annotation, Field(default_factory=default_factory)),
    )

    builder = default_registry().find(annotation)
    value = builder.build(annotation, model.model_fields["value"], None)

    assert isinstance(value, SequenceNode)
    assert value.item_annotation is str
    assert value.item_type_name == "builtins.str"


def test_list_builder_pre_populates_from_existing() -> None:
    tree = build_form_tree(WithList, existing={"tags": ["a", "b", "c"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert len(tags.items) == 3
    assert all(isinstance(it, StringNode) for it in tags.items)
    str_items = [cast("StringNode", it) for it in tags.items]
    assert [it.value for it in str_items] == ["a", "b", "c"]


def test_abstract_sequence_builders_construct_list_node_and_round_trip() -> None:
    for schema in (AbstractSequenceHost, MutableSequenceHost):
        tree = build_form_tree(schema, existing={"values": ["a", "b"]})

        values = tree.root.find("values")

        assert isinstance(values, SequenceNode)
        assert values.origin == "list"
        str_items = [cast("StringNode", it) for it in values.items]
        assert [it.value for it in str_items] == ["a", "b"]
        assert tree.to_instance().values == ["a", "b"]


def test_abstract_sequence_item_plain_validator_rejects_invalid_edit() -> None:
    tree = build_form_tree(AbstractSequenceAnnotatedItemHost, existing={"values": [1]})
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    item = values.items[0]
    assert item.validation_field_info is not None

    result = tree.set_value("values.0", 0)

    assert result.ok is False
    assert result.errors == ("Value error, zero sequence item blocked",)
    assert values.to_python() == [1]
    assert tree.snapshots == []


def test_deque_builder_constructs_list_node_and_round_trips_instance() -> None:
    tree = build_form_tree(DequeHost, existing={"values": ["a", "b"]})

    values = tree.root.find("values")

    assert isinstance(values, SequenceNode)
    assert values.origin == "list"
    str_items = [cast("StringNode", it) for it in values.items]
    assert [it.value for it in str_items] == ["a", "b"]
    assert tree.to_instance().values == deque(["a", "b"])


def test_deque_builder_pre_populates_from_default_deque() -> None:
    tree = build_form_tree(DequeDefaultHost)

    values = tree.root.find("values")

    assert isinstance(values, SequenceNode)
    str_items = [cast("StringNode", it) for it in values.items]
    assert [it.value for it in str_items] == ["a", "b"]
    assert tree.to_instance().values == deque(["a", "b"])


def test_list_of_int_dispatches_through_int_builder() -> None:
    tree = build_form_tree(WithList, existing={"counts": [1, 2, 3]})
    counts = tree.root.find("counts")
    assert isinstance(counts, SequenceNode)
    assert all(isinstance(it, IntNode) for it in counts.items)
    int_items = [cast("IntNode", it) for it in counts.items]
    assert [it.value for it in int_items] == [1, 2, 3]


def test_set_builder_constructs_sequence_node_origin_set() -> None:
    tree = build_form_tree(WithSet, existing={"flags": {"a", "b"}})
    flags = tree.root.find("flags")
    assert isinstance(flags, SequenceNode)
    assert flags.origin == "set"
    str_items = [cast("StringNode", it) for it in flags.items]
    assert {it.value for it in str_items} == {"a", "b"}


def test_frozenset_builder_constructs_set_node_and_round_trips_instance() -> None:
    tree = build_form_tree(WithFrozenSet, existing={"flags": ["a", "b"]})

    flags = tree.root.find("flags")

    assert isinstance(flags, SequenceNode)
    assert flags.origin == "set"
    str_items = [cast("StringNode", it) for it in flags.items]
    assert {it.value for it in str_items} == {"a", "b"}
    assert tree.to_instance().flags == frozenset({"a", "b"})


def test_abstract_set_builders_construct_set_node_and_round_trip() -> None:
    cases = (
        (AbstractSetHost, frozenset({"a", "b"})),
        (MutableSetHost, {"a", "b"}),
    )
    for schema, expected in cases:
        tree = build_form_tree(schema, existing={"values": ["a", "b"]})

        values = tree.root.find("values")

        assert isinstance(values, SequenceNode)
        assert values.origin == "set"
        str_items = [cast("StringNode", it) for it in values.items]
        assert {it.value for it in str_items} == {"a", "b"}
        assert tree.to_instance().values == expected


def test_list_to_instance_round_trip() -> None:
    tree = build_form_tree(WithList, existing={"tags": ["x", "y"]})
    instance = tree.to_instance()
    assert instance.tags == ["x", "y"]


def test_optional_list_default_none_stays_omitted_and_materializes_none() -> None:
    tree = build_form_tree(OptionalListHost)

    assert "tags" not in tree.to_python()
    assert tree.to_instance().tags is None


def test_optional_list_existing_null_overrides_seeded_default() -> None:
    tree = build_form_tree(OptionalListHost, existing={"seeded": None})

    assert tree.to_python()["seeded"] is None
    assert tree.to_instance().seeded is None


def test_set_value_can_clear_optional_list_to_null() -> None:
    tree = build_form_tree(OptionalListHost, existing={"tags": ["a"]})

    result = tree.set_value("tags", None)

    assert result.ok is True
    assert tree.to_python()["tags"] is None
    assert tree.to_instance().tags is None


def test_set_value_rejects_null_sequence_plain_validator_without_mutating() -> None:
    tree = build_form_tree(NullRejectingOptionalListHost)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)

    result = tree.set_value("values", None)

    assert result.ok is False
    assert result.errors == ("Value error, null sequence blocked",)
    assert values.to_python() == [1]
    assert tree.snapshots == []


def test_add_item_after_clearing_optional_list_does_not_restore_old_items() -> None:
    tree = build_form_tree(OptionalListHost, existing={"tags": ["old"]})

    clear_result = tree.set_value("tags", None)
    add_result = tree.add_item("tags", "new")

    assert clear_result.ok is True
    assert add_result.ok is True
    assert tree.to_python()["tags"] == ["new"]
    assert tree.to_instance().tags == ["new"]


def test_add_item_after_existing_null_does_not_restore_seeded_default() -> None:
    tree = build_form_tree(OptionalListHost, existing={"seeded": None})

    result = tree.add_item("seeded", "new")

    assert result.ok is True
    assert tree.to_python()["seeded"] == ["new"]
    assert tree.to_instance().seeded == ["new"]


def test_add_item_inside_omitted_optional_group_materializes_parent() -> None:
    tree = build_form_tree(OptionalGroupListHost)

    result = tree.add_item("child.tags", "new")

    assert result.ok is True
    assert tree.to_python() == {"child": {"tags": ["new"]}}
    assert tree.to_instance().child == OptionalGroupListHost.Child(tags=["new"])


def test_set_to_instance_round_trip() -> None:
    tree = build_form_tree(WithSet, existing={"flags": {"x", "y"}})
    instance = tree.to_instance()
    assert instance.flags == {"x", "y"}


def test_variadic_tuple_uses_origin_tuple() -> None:
    tree = build_form_tree(WithTuple, existing={"coords": (1, 2, 3)})
    coords = tree.root.find("coords")
    assert isinstance(coords, SequenceNode)
    assert coords.origin == "tuple"
    assert [cast("IntNode", it).value for it in coords.items] == [1, 2, 3]


def test_plain_tuple_preserves_existing_values_as_any_items() -> None:
    tree = build_form_tree(
        PlainTupleHost,
        existing={"payload": (1, "two", {"nested": True})},
    )
    payload = tree.root.find("payload")
    assert isinstance(payload, SequenceNode)
    assert payload.origin == "tuple"
    assert payload.item_type_name == "typing.Any"
    assert payload.to_python() == (1, "two", {"nested": True})
    assert tree.to_instance().payload == (1, "two", {"nested": True})


def test_fixed_tuple_uses_origin_tuple_fixed() -> None:
    tree = build_form_tree(WithFixedTuple, existing={"rgb": (10, 20, 30)})
    rgb = tree.root.find("rgb")
    assert isinstance(rgb, SequenceNode)
    assert rgb.origin == "tuple_fixed"
    assert rgb.slot_type_names == ["builtins.int", "builtins.int", "builtins.int"]
    assert [cast("IntNode", it).value for it in rgb.items] == [10, 20, 30]


def test_fixed_tuple_heterogeneous_slot_types() -> None:
    tree = build_form_tree(WithFixedTuple, existing={"pair": ("hello", 7)})
    pair = tree.root.find("pair")
    assert isinstance(pair, SequenceNode)
    assert pair.origin == "tuple_fixed"
    assert pair.slot_type_names == ["builtins.str", "builtins.int"]
    assert cast("StringNode", pair.items[0]).value == "hello"
    assert cast("IntNode", pair.items[1]).value == 7


def test_fixed_tuple_to_instance_round_trip() -> None:
    tree = build_form_tree(WithFixedTuple, existing={"rgb": (1, 2, 3)})
    instance = tree.to_instance()
    assert instance.rgb == (1, 2, 3)


def test_fixed_tuple_preserves_explicit_all_null_existing_value() -> None:
    tree = build_form_tree(
        NullableFixedTupleHost,
        existing={"pair": (None, None)},
    )
    pair = tree.root.find("pair")

    assert pair.to_python() == (None, None)
    assert tree.to_instance().pair == (None, None)


def test_fixed_tuple_rejects_string_existing_value() -> None:
    with pytest.raises(
        TypeError,
        match="expected list/tuple/set/deque for sequence value, got str",
    ):
        build_form_tree(WithFixedTuple, existing={"rgb": "123"})


def test_fixed_tuple_rejects_extra_existing_items() -> None:
    with pytest.raises(ValueError, match="length must be exactly 3"):
        build_form_tree(WithFixedTuple, existing={"rgb": (1, 2, 3, 4)})


def test_fixed_tuple_to_python_returns_none_when_all_slots_none() -> None:
    """All-None tuple_fixed must return None so the parent group filters
    the key — letting Pydantic apply the schema default for the field."""
    seq = SequenceNode(
        name="rgb",
        origin="tuple_fixed",
        items=[
            IntNode(name="0", value=None),
            IntNode(name="1", value=None),
            IntNode(name="2", value=None),
        ],
        slot_type_names=["builtins.int", "builtins.int", "builtins.int"],
    )
    assert seq.to_python() is None


def test_fixed_tuple_no_existing_uses_schema_default() -> None:
    """When existing data is omitted, the default tuple from the schema
    flows through to the materialized instance."""
    tree = build_form_tree(WithFixedTuple)
    instance = tree.to_instance()
    assert instance.rgb == (0, 0, 0)
    assert instance.pair == ("k", 0)


def test_add_item_appends_default_child() -> None:
    tree = build_form_tree(WithList)
    result = tree.add_item("tags")
    assert result.ok is True
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert len(tags.items) == 1
    assert isinstance(tags.items[0], StringNode)
    assert tags.items[0].name == "0"


def test_add_item_with_explicit_value() -> None:
    tree = build_form_tree(WithList)
    tree.add_item("tags", "hello")
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert cast("StringNode", tags.items[0]).value == "hello"


def test_add_item_rejects_invalid_typed_value_without_mutating() -> None:
    tree = build_form_tree(WithList)

    result = tree.add_item("counts", "not-an-int")

    assert result.ok is False
    assert any("expected int" in error for error in result.errors)
    counts = tree.root.find("counts")
    assert isinstance(counts, SequenceNode)
    assert counts.items == []
    assert tree.snapshots == []


def test_add_item_rejects_unsupported_required_item_type_without_mutating() -> None:
    tree = build_form_tree(RequiredUnsupportedItemListHost)
    callbacks = tree.root.find("callbacks")
    assert isinstance(callbacks, SequenceNode)

    result = tree.add_item("callbacks")

    assert result.ok is False
    assert any("No NodeBuilder registered" in error for error in result.errors)
    assert callbacks.items == []
    assert tree.snapshots == []


def test_empty_default_unsupported_item_list_builds_until_user_adds_item() -> None:
    tree = build_form_tree(EmptyDefaultUnsupportedItemListHost)
    callbacks = tree.root.find("callbacks")
    assert isinstance(callbacks, SequenceNode)
    assert callbacks.items == []

    result = tree.add_item("callbacks")

    assert result.ok is False
    assert any("No NodeBuilder registered" in error for error in result.errors)
    assert callbacks.items == []
    assert tree.snapshots == []


def test_add_item_rejects_annotated_item_constraint_without_mutating() -> None:
    tree = build_form_tree(AnnotatedItemListHost)

    result = tree.add_item("values", -1)

    assert result.ok is False
    assert result.errors == ("must be > 0",)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    assert values.items == []
    assert tree.snapshots == []


def test_add_item_rejects_explicit_none_without_mutating() -> None:
    tree = build_form_tree(WithList)

    result = tree.add_item("counts", None)

    assert result.ok is False
    assert result.errors == ("value is required",)
    counts = tree.root.find("counts")
    assert isinstance(counts, SequenceNode)
    assert counts.items == []
    assert tree.snapshots == []


def test_add_item_rejects_duplicate_set_item_without_mutating() -> None:
    tree = build_form_tree(WithSet, existing={"flags": {"a"}})
    flags = tree.root.find("flags")
    assert isinstance(flags, SequenceNode)

    result = tree.add_item("flags", "a")

    assert result.ok is False
    assert result.errors == ("duplicate set item 'a'",)
    flags = tree.root.find("flags")
    assert isinstance(flags, SequenceNode)
    assert [cast("StringNode", item).value for item in flags.items] == ["a"]
    assert tree.to_python()["flags"] == {"a"}
    assert tree.snapshots == []


def test_add_item_rejects_incomparable_set_item_without_mutating() -> None:
    item = ExplodingEqItem()
    tree = build_form_tree(WithAnySet, existing={"values": {item}})
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)

    result = tree.add_item("values", ExplodingEqItem())

    assert result.ok is False
    assert result.errors == (
        "could not compare set item ExplodingEqItem(): comparison exploded",
    )
    assert len(values.items) == 1
    assert values.items[0].to_python() is item
    assert tree.snapshots == []


def test_set_value_rejects_duplicate_set_items_without_mutating() -> None:
    tree = build_form_tree(WithSet, existing={"flags": {"a"}})
    flags = tree.root.find("flags")
    assert isinstance(flags, SequenceNode)

    result = tree.set_value("flags", ["b", "b"])

    assert result.ok is False
    assert result.errors == ("duplicate set item 'b'",)
    flags = tree.root.find("flags")
    assert isinstance(flags, SequenceNode)
    assert [cast("StringNode", item).value for item in flags.items] == ["a"]
    assert tree.to_python()["flags"] == {"a"}
    assert tree.snapshots == []


def test_set_value_rejects_incomparable_set_items_without_mutating() -> None:
    original = ExplodingEqItem()
    tree = build_form_tree(WithAnySet, existing={"values": {original}})
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)

    result = tree.set_value("values", [ExplodingEqItem(), ExplodingEqItem()])

    assert result.ok is False
    assert result.errors == (
        "could not compare set item ExplodingEqItem(): comparison exploded",
    )
    assert len(values.items) == 1
    assert values.items[0].to_python() is original
    assert tree.snapshots == []


def test_remove_item_renumbers() -> None:
    tree = build_form_tree(WithList, existing={"tags": ["a", "b", "c"]})
    tree.remove_item("tags", 1)
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    str_items = [cast("StringNode", it) for it in tags.items]
    assert [it.value for it in str_items] == ["a", "c"]
    assert [it.name for it in tags.items] == ["0", "1"]


def test_insert_item_at_index() -> None:
    tree = build_form_tree(WithList, existing={"tags": ["a", "c"]})
    tree.insert_item("tags", 1, "b")
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    str_items = [cast("StringNode", it) for it in tags.items]
    assert [it.value for it in str_items] == ["a", "b", "c"]


def test_insert_item_rejects_invalid_typed_value_without_mutating() -> None:
    tree = build_form_tree(WithList, existing={"counts": [1, 3]})

    result = tree.insert_item("counts", 1, "not-an-int")

    assert result.ok is False
    assert any("expected int" in error for error in result.errors)
    counts = tree.root.find("counts")
    assert isinstance(counts, SequenceNode)
    int_items = [cast("IntNode", item) for item in counts.items]
    assert [item.value for item in int_items] == [1, 3]
    assert [item.name for item in counts.items] == ["0", "1"]
    assert tree.snapshots == []


def test_insert_item_rejects_explicit_none_without_mutating() -> None:
    tree = build_form_tree(WithList, existing={"counts": [1, 3]})

    result = tree.insert_item("counts", 1, None)

    assert result.ok is False
    assert result.errors == ("value is required",)
    counts = tree.root.find("counts")
    assert isinstance(counts, SequenceNode)
    int_items = [cast("IntNode", item) for item in counts.items]
    assert [item.value for item in int_items] == [1, 3]
    assert [item.name for item in counts.items] == ["0", "1"]
    assert tree.snapshots == []


@pytest.mark.parametrize(
    ("operation", "expected_error"),
    [
        (lambda tree: tree.insert_item("tags", True, "x"), "index must be an integer"),
        (lambda tree: tree.insert_item("tags", 1.2, "x"), "index must be an integer"),
        (lambda tree: tree.remove_item("tags", True), "index must be an integer"),
        (lambda tree: tree.remove_item("tags", 1.2), "index must be an integer"),
        (lambda tree: tree.move_item("tags", True, 0), "from_index must be an integer"),
        (lambda tree: tree.move_item("tags", 1.2, 0), "from_index must be an integer"),
        (lambda tree: tree.move_item("tags", 0, True), "to_index must be an integer"),
        (lambda tree: tree.move_item("tags", 0, 1.2), "to_index must be an integer"),
    ],
)
def test_sequence_index_mutations_reject_non_integer_indexes_without_mutating(
    operation,
    expected_error: str,
) -> None:
    tree = build_form_tree(WithList, existing={"tags": ["a", "b", "c"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    items_before = list(tags.items)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = operation(tree)

    assert result.ok is False
    assert result.errors == (expected_error,)
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert tags.items == items_before
    assert [cast("StringNode", item).value for item in tags.items] == ["a", "b", "c"]
    assert [item.name for item in tags.items] == ["0", "1", "2"]
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_move_item_reorders() -> None:
    tree = build_form_tree(WithList, existing={"tags": ["a", "b", "c"]})
    tree.move_item("tags", 0, 2)
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    str_items = [cast("StringNode", it) for it in tags.items]
    assert [it.value for it in str_items] == ["b", "c", "a"]


def test_move_item_same_index_is_noop_without_snapshot() -> None:
    tree = build_form_tree(WithList, existing={"tags": ["a", "b", "c"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    items_before = list(tags.items)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.move_item("tags", 1, 1)

    assert result.ok is True
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert tags.items == items_before
    assert [item.name for item in tags.items] == ["0", "1", "2"]
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_add_item_pushes_snapshot_so_undo_works() -> None:
    tree = build_form_tree(WithList)
    tree.add_item("tags", "x")
    assert tree.undo() is True
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert tags.items == []


def test_add_item_fails_on_fixed_tuple() -> None:
    tree = build_form_tree(WithFixedTuple)
    result = tree.add_item("rgb")
    assert result.ok is False
    assert any("fixed-length" in e for e in result.errors)


def test_add_item_rejects_sequence_max_length_without_mutating() -> None:
    tree = build_form_tree(ConstrainedList, existing={"tags": ["a", "b"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)

    result = tree.add_item("tags", "c")

    assert result.ok is False
    assert result.errors == ("length must be <= 2",)
    assert [cast("StringNode", item).value for item in tags.items] == ["a", "b"]
    assert tree.snapshots == []


def test_add_item_rejects_non_none_for_list_none_without_mutating() -> None:
    class ListNoneHost(BaseModel):
        markers: list[None] = Field(default_factory=list)

    tree = build_form_tree(ListNoneHost)
    before = tree.to_python()
    markers = tree.root.find("markers")
    assert isinstance(markers, SequenceNode)

    result = tree.add_item("markers", "not-null")

    assert result.ok is False
    assert tree.to_python() == before
    assert markers.items == []
    assert tree.snapshots == []


def test_insert_item_rejects_sequence_max_length_without_mutating() -> None:
    tree = build_form_tree(ConstrainedList, existing={"tags": ["a", "b"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)

    result = tree.insert_item("tags", 1, "c")

    assert result.ok is False
    assert result.errors == ("length must be <= 2",)
    assert [cast("StringNode", item).value for item in tags.items] == ["a", "b"]
    assert [item.name for item in tags.items] == ["0", "1"]
    assert tree.snapshots == []


def test_remove_item_rejects_sequence_min_length_without_mutating() -> None:
    tree = build_form_tree(ConstrainedList, existing={"tags": ["a"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)

    result = tree.remove_item("tags", 0)

    assert result.ok is False
    assert result.errors == ("length must be >= 1",)
    assert [cast("StringNode", item).value for item in tags.items] == ["a"]
    assert tree.snapshots == []


def test_remove_item_rejects_container_plain_validator_without_mutating() -> None:
    tree = build_form_tree(PlainValidatorListHost)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)

    result = tree.remove_item("values", 0)

    assert result.ok is False
    assert result.errors == ("Value error, empty sequence blocked",)
    assert values.to_python() == [1]
    assert tree.snapshots == []


def test_remove_nested_item_rejects_item_container_plain_validator_without_mutating() -> None:
    tree = build_form_tree(NestedPlainValidatorSequenceHost, existing={"values": [[1]]})
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    nested = values.items[0]
    assert isinstance(nested, SequenceNode)
    nested_items_before = list(nested.items)

    result = tree.remove_item("values.0", 0)

    assert result.ok is False
    assert result.errors == ("Value error, empty nested sequence blocked",)
    assert nested.items == nested_items_before
    assert tree.to_python() == {"values": [[1]]}
    assert tree.snapshots == []


def test_add_item_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(FieldValidatorListHost)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    items_before = list(values.items)

    result = tree.add_item("values", 0)

    assert result.ok is False
    assert result.errors == ("values cannot contain zero",)
    assert values.items == items_before
    assert values.to_python() == [1, 2]
    assert values.error == "values cannot contain zero"
    assert tree.snapshots == []


def test_remove_item_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(FieldValidatorListHost, existing={"values": [1]})
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    items_before = list(values.items)

    result = tree.remove_item("values", 0)

    assert result.ok is False
    assert result.errors == ("values cannot be empty",)
    assert values.items == items_before
    assert values.to_python() == [1]
    assert values.error == "values cannot be empty"
    assert tree.snapshots == []


def test_insert_item_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(FieldValidatorListHost)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    items_before = list(values.items)

    result = tree.insert_item("values", 1, 0)

    assert result.ok is False
    assert result.errors == ("values cannot contain zero",)
    assert values.items == items_before
    assert values.to_python() == [1, 2]
    assert values.error == "values cannot contain zero"
    assert tree.snapshots == []


def test_move_item_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(FieldValidatorListHost)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    items_before = list(values.items)

    result = tree.move_item("values", 0, 1)

    assert result.ok is False
    assert result.errors == ("values must stay sorted",)
    assert values.items == items_before
    assert values.to_python() == [1, 2]
    assert values.error == "values must stay sorted"
    assert tree.snapshots == []


def test_set_value_replaces_sequence_items_and_undoes() -> None:
    tree = build_form_tree(WithList, existing={"tags": ["old"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)

    result = tree.set_value("tags", ["red", "blue"])

    assert result.ok is True
    assert [cast("StringNode", item).value for item in tags.items] == ["red", "blue"]
    assert [item.name for item in tags.items] == ["0", "1"]
    assert tree.undo() is True
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)
    assert [cast("StringNode", item).value for item in tags.items] == ["old"]


def test_set_value_rejects_container_plain_validator_without_mutating() -> None:
    tree = build_form_tree(PlainValidatorListHost)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)

    result = tree.set_value("values", [])

    assert result.ok is False
    assert result.errors == ("Value error, empty sequence blocked",)
    assert values.to_python() == [1]
    assert tree.snapshots == []


def test_set_value_rejects_sequence_item_type_errors_without_mutating() -> None:
    tree = build_form_tree(TypeErrorSequenceItemHost)
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.set_value("values", [{"name": "bad"}])

    assert result.ok is False
    assert result.errors == ("[0]: bad sequence item",)
    assert values.to_python() == []
    assert values.error == "[0]: bad sequence item"
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_set_value_rejects_invalid_sequence_item_without_mutating() -> None:
    tree = build_form_tree(WithList, existing={"counts": [1, 2]})
    counts = tree.root.find("counts")
    assert isinstance(counts, SequenceNode)

    result = tree.set_value("counts", ["not-an-int"])

    assert result.ok is False
    assert result.errors == ("[0]: expected int, got str",)
    assert [cast("IntNode", item).value for item in counts.items] == [1, 2]
    assert [item.name for item in counts.items] == ["0", "1"]
    assert tree.snapshots == []


def test_set_value_rejects_unsupported_sequence_item_type_without_mutating() -> None:
    tree = build_form_tree(RequiredUnsupportedItemListHost)
    callbacks = tree.root.find("callbacks")
    assert isinstance(callbacks, SequenceNode)

    result = tree.set_value("callbacks", [lambda: None])

    assert result.ok is False
    assert any("No NodeBuilder registered" in error for error in result.errors)
    assert callbacks.items == []
    assert tree.snapshots == []


def test_set_value_rejects_annotated_sequence_item_without_mutating() -> None:
    tree = build_form_tree(AnnotatedItemListHost, existing={"values": [1]})
    values = tree.root.find("values")
    assert isinstance(values, SequenceNode)

    result = tree.set_value("values", [-1])

    assert result.ok is False
    assert result.errors == ("[0]: must be > 0",)
    assert [cast("IntNode", item).value for item in values.items] == [1]
    assert [item.name for item in values.items] == ["0"]
    assert tree.snapshots == []


def test_set_value_rejects_sequence_length_without_mutating() -> None:
    tree = build_form_tree(ConstrainedList, existing={"tags": ["a"]})
    tags = tree.root.find("tags")
    assert isinstance(tags, SequenceNode)

    result = tree.set_value("tags", [])

    assert result.ok is False
    assert result.errors == ("length must be >= 1",)
    assert [cast("StringNode", item).value for item in tags.items] == ["a"]
    assert tree.snapshots == []


def test_set_value_replaces_fixed_tuple_items() -> None:
    tree = build_form_tree(WithFixedTuple)
    rgb = tree.root.find("rgb")
    assert isinstance(rgb, SequenceNode)

    result = tree.set_value("rgb", (10, 20, 30))

    assert result.ok is True
    assert [cast("IntNode", item).value for item in rgb.items] == [10, 20, 30]
    assert [item.name for item in rgb.items] == ["0", "1", "2"]
    assert tree.to_instance().rgb == (10, 20, 30)
