"""MappingNode + DictBuilder + entry mutations."""

from __future__ import annotations

import typing
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, Field, PlainValidator, create_model, field_validator

from pydantic_studio import build_form_tree
from pydantic_studio.exceptions import ValidationFailedError
from pydantic_studio.tree.builder import default_registry
from pydantic_studio.tree.nodes import IntNode, MappingNode, StringNode
from pydantic_studio.tree.snapshots import draft_load, draft_save
from tests.fixtures.schemas import WithDict


class WithIntDict(BaseModel):
    ports: dict[int, str] = Field(default_factory=dict)


class WithOrderedDict(BaseModel):
    values: OrderedDict[str, int] = Field(default_factory=OrderedDict)


class WithOrderedDictDefault(BaseModel):
    values: OrderedDict[str, int] = Field(
        default_factory=lambda: OrderedDict([("a", 1), ("b", 2)])
    )


class WithDefaultDict(BaseModel):
    values: defaultdict[str, int] = Field(default_factory=lambda: defaultdict(int))


class WithDefaultDictDefault(BaseModel):
    values: defaultdict[str, int] = Field(
        default_factory=lambda: defaultdict(int, {"a": 1, "b": 2})
    )


class WithCounter(BaseModel):
    values: Counter[str] = Field(default_factory=Counter)


class WithCounterDefault(BaseModel):
    values: Counter[str] = Field(default_factory=lambda: Counter({"a": 2, "b": 1}))


class WithPathDict(BaseModel):
    paths: dict[Path, int] = Field(default_factory=dict)


class NestedWithPathDict(BaseModel):
    items: dict[str, WithPathDict] = Field(default_factory=dict)


class WithTupleStringDict(BaseModel):
    routes: dict[tuple[str, str], str] = Field(default_factory=dict)


class WithAnyKeyDict(BaseModel):
    values: dict[Any, int] = Field(default_factory=dict)


class ExplodingEqKey:
    def __hash__(self) -> int:
        return 42

    def __eq__(self, other: object) -> bool:
        raise RuntimeError("comparison exploded")

    def __repr__(self) -> str:
        return "ExplodingEqKey()"


class ConstrainedDict(BaseModel):
    settings: dict[str, int] = Field(
        default_factory=lambda: {"a": 1}, min_length=1, max_length=2
    )


class OptionalDictHost(BaseModel):
    labels: dict[str, int] | None = None
    seeded: dict[str, int] | None = Field(default_factory=lambda: {"default": 1})


class OptionalGroupDictHost(BaseModel):
    class Child(BaseModel):
        labels: dict[str, int] = Field(default_factory=dict)

    child: Child | None = None


class AnnotatedMappingHost(BaseModel):
    limits: dict[
        Annotated[str, Field(min_length=2)],
        Annotated[int, Field(gt=0)],
    ] = Field(default_factory=dict)


def test_draft_load_add_entry_uses_local_value_runtime_annotation(tmp_path) -> None:
    class LocalChild(BaseModel):
        count: int = 1

    class LocalConfig(BaseModel):
        children: dict[str, LocalChild] = Field(default_factory=dict)

    tree = build_form_tree(LocalConfig)
    target = tmp_path / "draft.json"

    draft_save(tree, target)
    loaded = draft_load(target, LocalConfig)
    result = loaded.add_entry("children", key="primary", value={"count": 2})

    assert result.ok is True, result.errors
    children = loaded.root.find("children")
    assert isinstance(children, MappingNode)
    value = children.entries[0][1]
    assert value.schema_class is LocalChild
    assert loaded.to_python() == {"children": {"primary": {"count": 2}}}


def _reject_zero_mapping_value(value: Any) -> int:
    value = int(value)
    if value == 0:
        raise ValueError("zero mapping value blocked")
    return value


class AbstractMappingAnnotatedValueHost(BaseModel):
    values: Mapping[
        str,
        Annotated[int, PlainValidator(_reject_zero_mapping_value)],
    ] = Field(default_factory=dict)


class OrderedDictAnnotatedValueHost(BaseModel):
    values: OrderedDict[
        str,
        Annotated[int, PlainValidator(_reject_zero_mapping_value)],
    ] = Field(default_factory=OrderedDict)


class RequiredUnsupportedValueDictHost(BaseModel):
    callbacks: dict[str, Callable[[], None]]


class EmptyDefaultUnsupportedValueDictHost(BaseModel):
    callbacks: dict[str, Callable[[], None]] = Field(default_factory=dict)


def _reject_empty_mapping(value: Any) -> dict[str, int]:
    if value == {}:
        raise ValueError("empty mapping blocked")
    return dict(value)


class PlainValidatorDictHost(BaseModel):
    values: Annotated[dict[str, int], PlainValidator(_reject_empty_mapping)] = {"a": 1}


class FieldValidatorDictHost(BaseModel):
    values: dict[str, int] = Field(default_factory=lambda: {"a": 1, "b": 2})

    @field_validator("values")
    @classmethod
    def reject_invalid_values(cls, value: dict[str, int]) -> dict[str, int]:
        if not value:
            raise TypeError("values cannot be empty")
        if "bad" in value:
            raise TypeError("bad key blocked")
        return value


class TypeErrorMappingValue(BaseModel):
    name: str

    @field_validator("name")
    @classmethod
    def reject_bad_name(cls, value: str) -> str:
        if value == "bad":
            raise TypeError("bad mapping value")
        return value


class TypeErrorMappingValueHost(BaseModel):
    values: dict[str, TypeErrorMappingValue] = Field(default_factory=dict)


def _reject_null_mapping(value: Any) -> Any:
    if value is None:
        raise ValueError("null mapping blocked")
    return value


class NullRejectingOptionalDictHost(BaseModel):
    values: Annotated[
        dict[str, int] | None,
        PlainValidator(_reject_null_mapping),
    ] = Field(default_factory=lambda: {"a": 1})


def test_dict_builder_constructs_mapping_node() -> None:
    tree = build_form_tree(WithDict)
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.key_type_name == "builtins.str"
    assert settings.value_type_name == "builtins.int"
    assert settings.entries == []


def test_bare_dict_uses_any_keys_and_values() -> None:
    model = create_model("BareMapping", value=(dict, {}))

    tree = build_form_tree(model, existing={"value": {1: "one"}})

    value = tree.root.find("value")
    assert isinstance(value, MappingNode)
    assert value.key_annotation is Any
    assert value.value_annotation is Any
    assert value.key_type_name == "typing.Any"
    assert value.value_type_name == "typing.Any"
    assert tree.to_instance().value == {1: "one"}


def test_bare_dict_empty_container_accepts_any_entry_mutation() -> None:
    model = create_model("EmptyBareMapping", value=(dict, {}))
    tree = build_form_tree(model)

    result = tree.add_entry("value", 1, {"nested": [True]})

    value = tree.root.find("value")
    assert result.ok is True, result.errors
    assert isinstance(value, MappingNode)
    assert value.key_annotation is Any
    assert value.value_annotation is Any
    assert value.key_type_name == "typing.Any"
    assert value.value_type_name == "typing.Any"
    assert tree.to_instance().value == {1: {"nested": [True]}}


@pytest.mark.parametrize(
    "annotation",
    [
        pytest.param(typing.Mapping, id="mapping"),
        pytest.param(typing.MutableMapping, id="mutable-mapping"),
    ],
)
def test_unparameterized_abstract_mapping_retains_str_key_and_value_metadata(
    annotation: Any,
) -> None:
    model = create_model(
        "UnparameterizedAbstractMapping",
        value=(annotation, Field(default_factory=dict)),
    )

    builder = default_registry().find(annotation)
    value = builder.build(annotation, model.model_fields["value"], None)

    assert isinstance(value, MappingNode)
    assert value.key_annotation is str
    assert value.value_annotation is str
    assert value.key_type_name == "builtins.str"
    assert value.value_type_name == "builtins.str"


def test_dict_builder_rejects_non_mapping_existing_value() -> None:
    with pytest.raises(TypeError, match="expected dict for mapping value, got list"):
        build_form_tree(WithDict, existing={"settings": []})


def test_dict_pre_populates_from_existing() -> None:
    tree = build_form_tree(
        WithDict, existing={"settings": {"timeout": 30, "retries": 3}}
    )
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert len(settings.entries) == 2
    assert all(isinstance(k, StringNode) for k, _ in settings.entries)
    assert all(isinstance(v, IntNode) for _, v in settings.entries)
    assert {(k.value, v.value) for k, v in settings.entries} == {
        ("timeout", 30),
        ("retries", 3),
    }


def test_dict_to_python_returns_dict() -> None:
    tree = build_form_tree(
        WithDict, existing={"settings": {"timeout": 30}}
    )
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.to_python() == {"timeout": 30}


def test_dict_to_instance_round_trip() -> None:
    tree = build_form_tree(
        WithDict, existing={"settings": {"a": 1, "b": 2}}
    )
    instance = tree.to_instance()
    assert instance.settings == {"a": 1, "b": 2}


def test_ordered_dict_builder_round_trips_instance() -> None:
    tree = build_form_tree(WithOrderedDict, existing={"values": {"a": 1, "b": 2}})

    values = tree.root.find("values")

    assert isinstance(values, MappingNode)
    assert [(k.value, v.value) for k, v in values.entries] == [("a", 1), ("b", 2)]
    assert tree.to_instance().values == OrderedDict([("a", 1), ("b", 2)])


def test_ordered_dict_builder_pre_populates_from_default() -> None:
    tree = build_form_tree(WithOrderedDictDefault)

    values = tree.root.find("values")

    assert isinstance(values, MappingNode)
    assert [(k.value, v.value) for k, v in values.entries] == [("a", 1), ("b", 2)]
    assert tree.to_instance().values == OrderedDict([("a", 1), ("b", 2)])


def test_defaultdict_builder_round_trips_instance() -> None:
    tree = build_form_tree(WithDefaultDict, existing={"values": {"a": 1, "b": 2}})

    values = tree.root.find("values")
    instance_value = tree.to_instance().values

    assert isinstance(values, MappingNode)
    assert {(k.value, v.value) for k, v in values.entries} == {("a", 1), ("b", 2)}
    assert isinstance(instance_value, defaultdict)
    assert instance_value.default_factory is int
    assert dict(instance_value) == {"a": 1, "b": 2}


def test_defaultdict_builder_pre_populates_from_default() -> None:
    tree = build_form_tree(WithDefaultDictDefault)

    values = tree.root.find("values")
    instance_value = tree.to_instance().values

    assert isinstance(values, MappingNode)
    assert {(k.value, v.value) for k, v in values.entries} == {("a", 1), ("b", 2)}
    assert isinstance(instance_value, defaultdict)
    assert instance_value.default_factory is int
    assert dict(instance_value) == {"a": 1, "b": 2}


def test_counter_builder_round_trips_instance_with_int_counts() -> None:
    tree = build_form_tree(WithCounter, existing={"values": {"a": 2, "b": 1}})

    values = tree.root.find("values")
    instance_value = tree.to_instance().values

    assert isinstance(values, MappingNode)
    assert all(isinstance(value, IntNode) for _, value in values.entries)
    assert {(k.value, v.value) for k, v in values.entries} == {("a", 2), ("b", 1)}
    assert instance_value == Counter({"a": 2, "b": 1})


def test_counter_builder_pre_populates_from_default() -> None:
    tree = build_form_tree(WithCounterDefault)

    values = tree.root.find("values")
    instance_value = tree.to_instance().values

    assert isinstance(values, MappingNode)
    assert all(isinstance(value, IntNode) for _, value in values.entries)
    assert {(k.value, v.value) for k, v in values.entries} == {("a", 2), ("b", 1)}
    assert instance_value == Counter({"a": 2, "b": 1})


def test_optional_dict_default_none_stays_omitted_and_materializes_none() -> None:
    tree = build_form_tree(OptionalDictHost)

    assert "labels" not in tree.to_python()
    assert tree.to_instance().labels is None


def test_optional_dict_existing_null_overrides_seeded_default() -> None:
    tree = build_form_tree(OptionalDictHost, existing={"seeded": None})

    assert tree.to_python()["seeded"] is None
    assert tree.to_instance().seeded is None


def test_set_value_can_clear_optional_dict_to_null() -> None:
    tree = build_form_tree(OptionalDictHost, existing={"labels": {"a": 1}})

    result = tree.set_value("labels", None)

    assert result.ok is True
    assert tree.to_python()["labels"] is None
    assert tree.to_instance().labels is None


def test_set_value_rejects_null_mapping_plain_validator_without_mutating() -> None:
    tree = build_form_tree(NullRejectingOptionalDictHost)
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)

    result = tree.set_value("values", None)

    assert result.ok is False
    assert result.errors == ("Value error, null mapping blocked",)
    assert values.to_python() == {"a": 1}
    assert tree.snapshots == []


def test_add_entry_after_clearing_optional_dict_does_not_restore_old_entries() -> None:
    tree = build_form_tree(OptionalDictHost, existing={"labels": {"old": 1}})

    clear_result = tree.set_value("labels", None)
    add_result = tree.add_entry("labels", "new", 2)

    assert clear_result.ok is True
    assert add_result.ok is True
    assert tree.to_python()["labels"] == {"new": 2}
    assert tree.to_instance().labels == {"new": 2}


def test_add_entry_after_existing_null_does_not_restore_seeded_default() -> None:
    tree = build_form_tree(OptionalDictHost, existing={"seeded": None})

    result = tree.add_entry("seeded", "new", 2)

    assert result.ok is True
    assert tree.to_python()["seeded"] == {"new": 2}
    assert tree.to_instance().seeded == {"new": 2}


def test_add_entry_inside_omitted_optional_group_materializes_parent() -> None:
    tree = build_form_tree(OptionalGroupDictHost)

    result = tree.add_entry("child.labels", "new", 2)

    assert result.ok is True
    assert tree.to_python() == {"child": {"labels": {"new": 2}}}
    assert tree.to_instance().child == OptionalGroupDictHost.Child(labels={"new": 2})


def test_add_entry_appends() -> None:
    tree = build_form_tree(WithDict)
    result = tree.add_entry("settings", "timeout", 30)
    assert result.ok is True
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert len(settings.entries) == 1
    k, v = settings.entries[0]
    assert k.value == "timeout"
    assert v.value == 30


def test_add_entry_rejects_invalid_typed_key_without_mutating() -> None:
    tree = build_form_tree(WithIntDict)

    result = tree.add_entry("ports", "not-an-int", "http")

    assert result.ok is False
    assert any("expected int" in error for error in result.errors)
    ports = tree.root.find("ports")
    assert isinstance(ports, MappingNode)
    assert ports.entries == []
    assert tree.snapshots == []


def test_add_entry_rejects_invalid_typed_value_without_mutating() -> None:
    tree = build_form_tree(WithDict)

    result = tree.add_entry("settings", "timeout", "not-an-int")

    assert result.ok is False
    assert any("expected int" in error for error in result.errors)
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.entries == []
    assert tree.snapshots == []


def test_add_entry_rejects_unsupported_required_value_type_without_mutating() -> None:
    tree = build_form_tree(RequiredUnsupportedValueDictHost)
    callbacks = tree.root.find("callbacks")
    assert isinstance(callbacks, MappingNode)

    result = tree.add_entry("callbacks", "startup")

    assert result.ok is False
    assert any("No NodeBuilder registered" in error for error in result.errors)
    assert callbacks.entries == []
    assert tree.snapshots == []


def test_empty_default_unsupported_mapping_value_builds_until_user_adds_entry() -> None:
    tree = build_form_tree(EmptyDefaultUnsupportedValueDictHost)
    callbacks = tree.root.find("callbacks")
    assert isinstance(callbacks, MappingNode)
    assert callbacks.entries == []

    result = tree.add_entry("callbacks", "startup")

    assert result.ok is False
    assert any("No NodeBuilder registered" in error for error in result.errors)
    assert callbacks.entries == []
    assert tree.snapshots == []


def test_add_entry_rejects_annotated_key_constraint_without_mutating() -> None:
    tree = build_form_tree(AnnotatedMappingHost)

    result = tree.add_entry("limits", "x", 1)

    assert result.ok is False
    assert result.errors == ("length must be >= 2",)
    limits = tree.root.find("limits")
    assert isinstance(limits, MappingNode)
    assert limits.entries == []
    assert tree.snapshots == []


def test_add_entry_rejects_annotated_value_constraint_without_mutating() -> None:
    tree = build_form_tree(AnnotatedMappingHost)

    result = tree.add_entry("limits", "ok", -1)

    assert result.ok is False
    assert result.errors == ("must be > 0",)
    limits = tree.root.find("limits")
    assert isinstance(limits, MappingNode)
    assert limits.entries == []
    assert tree.snapshots == []


def test_supported_mapping_value_plain_validator_rejects_invalid_edit() -> None:
    for schema in (AbstractMappingAnnotatedValueHost, OrderedDictAnnotatedValueHost):
        tree = build_form_tree(schema, existing={"values": {"a": 1}})
        values = tree.root.find("values")
        assert isinstance(values, MappingNode)
        value_node = values.entries[0][1]
        assert value_node.validation_field_info is not None

        result = tree.set_value("values.0", 0)

        assert result.ok is False
        assert result.errors == ("Value error, zero mapping value blocked",)
        assert values.to_python() == {"a": 1}
        assert tree.snapshots == []


def test_add_entry_rejects_explicit_none_value_without_mutating() -> None:
    tree = build_form_tree(WithDict)

    result = tree.add_entry("settings", "timeout", None)

    assert result.ok is False
    assert result.errors == ("value is required",)
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.entries == []
    assert tree.snapshots == []


def test_remove_entry() -> None:
    tree = build_form_tree(
        WithDict, existing={"settings": {"a": 1, "b": 2, "c": 3}}
    )
    tree.remove_entry("settings", 1)
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert {(k.value, v.value) for k, v in settings.entries} == {
        ("a", 1),
        ("c", 3),
    }


def test_rename_key() -> None:
    tree = build_form_tree(
        WithDict, existing={"settings": {"old": 1}}
    )
    tree.rename_key("settings", 0, "new")
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    k, v = settings.entries[0]
    assert k.value == "new"
    assert v.value == 1


def test_rename_key_same_normalized_key_is_noop_without_snapshot() -> None:
    tree = build_form_tree(
        WithDict, existing={"settings": {"port": 80, "rps": 100}}
    )
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    entries_before = list(settings.entries)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.rename_key("settings", 0, "port")

    assert result.ok is True
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.entries == entries_before
    assert settings.to_python() == {"port": 80, "rps": 100}
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_add_entry_pushes_snapshot_for_undo() -> None:
    tree = build_form_tree(WithDict)
    tree.add_entry("settings", "k", 1)
    assert tree.undo() is True
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.entries == []


def test_add_entry_rejects_mapping_max_length_without_mutating() -> None:
    tree = build_form_tree(ConstrainedDict, existing={"settings": {"a": 1, "b": 2}})
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)

    result = tree.add_entry("settings", "c", 3)

    assert result.ok is False
    assert result.errors == ("length must be <= 2",)
    assert settings.to_python() == {"a": 1, "b": 2}
    assert tree.snapshots == []


def test_add_entry_rejects_duplicate_key_without_mutating() -> None:
    tree = build_form_tree(WithDict, existing={"settings": {"a": 1}})
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)

    result = tree.add_entry("settings", "a", 2)

    assert result.ok is False
    assert result.errors == ("duplicate key 'a'",)
    assert settings.to_python() == {"a": 1}
    assert tree.snapshots == []


def test_add_entry_rejects_unhashable_any_key_without_mutating() -> None:
    tree = build_form_tree(WithAnyKeyDict)
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)

    result = tree.add_entry("values", {"nested": "key"}, 1)

    assert result.ok is False
    assert result.errors == ("mapping key {'nested': 'key'} is not hashable",)
    assert values.entries == []
    assert tree.snapshots == []


def test_add_entry_rejects_incomparable_any_key_without_mutating() -> None:
    key = ExplodingEqKey()
    tree = build_form_tree(WithAnyKeyDict, existing={"values": {key: 1}})
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)

    result = tree.add_entry("values", "safe", 2)

    assert result.ok is False
    assert result.errors == ("could not compare mapping key 'safe': comparison exploded",)
    assert len(values.entries) == 1
    assert values.entries[0][0].to_python() is key
    assert values.entries[0][1].to_python() == 1
    assert tree.snapshots == []


def test_remove_entry_rejects_mapping_min_length_without_mutating() -> None:
    tree = build_form_tree(ConstrainedDict, existing={"settings": {"a": 1}})
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)

    result = tree.remove_entry("settings", 0)

    assert result.ok is False
    assert result.errors == ("length must be >= 1",)
    assert settings.to_python() == {"a": 1}
    assert tree.snapshots == []


def test_remove_entry_rejects_container_plain_validator_without_mutating() -> None:
    tree = build_form_tree(PlainValidatorDictHost)
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)

    result = tree.remove_entry("values", 0)

    assert result.ok is False
    assert result.errors == ("Value error, empty mapping blocked",)
    assert values.to_python() == {"a": 1}
    assert tree.snapshots == []


def test_add_entry_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(FieldValidatorDictHost)
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)
    entries_before = list(values.entries)

    result = tree.add_entry("values", "bad", 3)

    assert result.ok is False
    assert result.errors == ("bad key blocked",)
    assert values.entries == entries_before
    assert values.to_python() == {"a": 1, "b": 2}
    assert values.error == "bad key blocked"
    assert tree.snapshots == []


def test_remove_entry_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(FieldValidatorDictHost, existing={"values": {"a": 1}})
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)
    entries_before = list(values.entries)

    result = tree.remove_entry("values", 0)

    assert result.ok is False
    assert result.errors == ("values cannot be empty",)
    assert values.entries == entries_before
    assert values.to_python() == {"a": 1}
    assert values.error == "values cannot be empty"
    assert tree.snapshots == []


@pytest.mark.parametrize(
    ("operation", "expected_error"),
    [
        (lambda tree: tree.remove_entry("settings", True), "index must be an integer"),
        (lambda tree: tree.remove_entry("settings", 1.2), "index must be an integer"),
        (lambda tree: tree.rename_key("settings", True, "x"), "index must be an integer"),
        (lambda tree: tree.rename_key("settings", 1.2, "x"), "index must be an integer"),
    ],
)
def test_mapping_index_mutations_reject_non_integer_indexes_without_mutating(
    operation,
    expected_error: str,
) -> None:
    tree = build_form_tree(
        WithDict, existing={"settings": {"a": 1, "b": 2, "c": 3}}
    )
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    entries_before = list(settings.entries)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = operation(tree)

    assert result.ok is False
    assert result.errors == (expected_error,)
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.entries == entries_before
    assert settings.to_python() == {"a": 1, "b": 2, "c": 3}
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_rename_key_rejects_duplicate_key_without_mutating() -> None:
    tree = build_form_tree(WithDict, existing={"settings": {"a": 1, "b": 2}})
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)

    result = tree.rename_key("settings", 1, "a")

    assert result.ok is False
    assert result.errors == ("duplicate key 'a'",)
    assert settings.to_python() == {"a": 1, "b": 2}
    assert tree.snapshots == []


def test_rename_key_rejects_annotated_key_constraint_without_mutating() -> None:
    tree = build_form_tree(AnnotatedMappingHost, existing={"limits": {"ok": 1}})
    limits = tree.root.find("limits")
    assert isinstance(limits, MappingNode)

    result = tree.rename_key("limits", 0, "x")

    assert result.ok is False
    assert result.errors == ("length must be >= 2",)
    assert limits.to_python() == {"ok": 1}
    assert tree.snapshots == []


def test_rename_key_rejects_unhashable_any_key_without_mutating() -> None:
    tree = build_form_tree(WithAnyKeyDict, existing={"values": {"safe": 1}})
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)
    entries_before = list(values.entries)

    result = tree.rename_key("values", 0, {"nested": "key"})

    assert result.ok is False
    assert result.errors == ("mapping key {'nested': 'key'} is not hashable",)
    assert values.entries == entries_before
    assert values.to_python() == {"safe": 1}
    assert tree.snapshots == []


def test_rename_key_rejects_incomparable_any_key_without_mutating() -> None:
    key = ExplodingEqKey()
    tree = build_form_tree(WithAnyKeyDict, existing={"values": {key: 1, "old": 2}})
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)

    result = tree.rename_key("values", 1, "safe")

    assert result.ok is False
    assert result.errors == ("could not compare mapping key 'safe': comparison exploded",)
    assert len(values.entries) == 2
    assert values.entries[0][0].to_python() is key
    assert values.entries[0][1].to_python() == 1
    assert values.entries[1][0].to_python() == "old"
    assert values.entries[1][1].to_python() == 2
    assert tree.snapshots == []


def test_rename_key_rejects_incomparable_new_any_key_without_mutating() -> None:
    tree = build_form_tree(WithAnyKeyDict, existing={"values": {"old": 1}})
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)

    result = tree.rename_key("values", 0, ExplodingEqKey())

    assert result.ok is False
    assert result.errors == (
        "could not compare mapping key ExplodingEqKey(): comparison exploded",
    )
    assert len(values.entries) == 1
    assert values.entries[0][0].to_python() == "old"
    assert values.entries[0][1].to_python() == 1
    assert tree.snapshots == []


def test_rename_key_rejects_normalized_duplicate_key_without_mutating() -> None:
    tree = build_form_tree(
        WithPathDict,
        existing={"paths": {Path("existing.yaml"): 1, Path("other.yaml"): 2}},
    )
    paths = tree.root.find("paths")
    assert isinstance(paths, MappingNode)

    result = tree.rename_key("paths", 1, "existing.yaml")

    assert result.ok is False
    assert result.errors == ("duplicate key PosixPath('existing.yaml')",)
    assert paths.to_python() == {
        Path("existing.yaml"): 1,
        Path("other.yaml"): 2,
    }
    assert tree.snapshots == []


def test_rename_key_rejects_model_field_validator_without_mutating() -> None:
    tree = build_form_tree(FieldValidatorDictHost)
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)
    entries_before = list(values.entries)

    result = tree.rename_key("values", 0, "bad")

    assert result.ok is False
    assert result.errors == ("bad key blocked",)
    assert values.entries == entries_before
    assert values.to_python() == {"a": 1, "b": 2}
    assert values.error == "bad key blocked"
    assert tree.snapshots == []


def test_set_value_rejects_container_plain_validator_without_mutating() -> None:
    tree = build_form_tree(PlainValidatorDictHost)
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)

    result = tree.set_value("values", {})

    assert result.ok is False
    assert result.errors == ("Value error, empty mapping blocked",)
    assert values.to_python() == {"a": 1}
    assert tree.snapshots == []


def test_set_value_rejects_mapping_value_type_errors_without_mutating() -> None:
    tree = build_form_tree(TypeErrorMappingValueHost)
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.set_value("values", {"first": {"name": "bad"}})

    assert result.ok is False
    assert result.errors == ("['first']: bad mapping value",)
    assert values.to_python() == {}
    assert values.error == "['first']: bad mapping value"
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_set_value_replaces_mapping_entries_and_undoes() -> None:
    tree = build_form_tree(WithDict, existing={"settings": {"old": 1}})
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)

    result = tree.set_value("settings", {"timeout": 30, "retries": 3})

    assert result.ok is True
    assert settings.to_python() == {"timeout": 30, "retries": 3}
    assert tree.undo() is True
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)
    assert settings.to_python() == {"old": 1}


def test_set_value_rejects_invalid_mapping_value_without_mutating() -> None:
    tree = build_form_tree(WithDict, existing={"settings": {"old": 1}})
    settings = tree.root.find("settings")
    assert isinstance(settings, MappingNode)

    result = tree.set_value("settings", {"timeout": "not-an-int"})

    assert result.ok is False
    assert result.errors == ("['timeout']: expected int, got str",)
    assert settings.to_python() == {"old": 1}
    assert tree.snapshots == []


def test_set_value_rejects_unsupported_mapping_value_type_without_mutating() -> None:
    tree = build_form_tree(RequiredUnsupportedValueDictHost)
    callbacks = tree.root.find("callbacks")
    assert isinstance(callbacks, MappingNode)

    result = tree.set_value("callbacks", {"startup": lambda: None})

    assert result.ok is False
    assert any("No NodeBuilder registered" in error for error in result.errors)
    assert callbacks.entries == []
    assert tree.snapshots == []


def test_set_value_rejects_annotated_mapping_key_without_mutating() -> None:
    tree = build_form_tree(AnnotatedMappingHost, existing={"limits": {"ok": 1}})
    limits = tree.root.find("limits")
    assert isinstance(limits, MappingNode)

    result = tree.set_value("limits", {"x": 1})

    assert result.ok is False
    assert result.errors == ("key 'x': length must be >= 2",)
    assert limits.to_python() == {"ok": 1}
    assert tree.snapshots == []


def test_set_value_rejects_annotated_mapping_value_without_mutating() -> None:
    tree = build_form_tree(AnnotatedMappingHost, existing={"limits": {"ok": 1}})
    limits = tree.root.find("limits")
    assert isinstance(limits, MappingNode)

    result = tree.set_value("limits", {"ok": -1})

    assert result.ok is False
    assert result.errors == ("['ok']: must be > 0",)
    assert limits.to_python() == {"ok": 1}
    assert tree.snapshots == []


def test_set_value_rejects_normalized_duplicate_mapping_keys_without_mutating() -> None:
    tree = build_form_tree(
        WithPathDict,
        existing={"paths": {Path("old.yaml"): 1}},
    )
    paths = tree.root.find("paths")
    assert isinstance(paths, MappingNode)

    result = tree.set_value(
        "paths",
        {
            Path("existing.yaml"): 1,
            "existing.yaml": 2,
        },
    )

    assert result.ok is False
    assert result.errors == ("duplicate key PosixPath('existing.yaml')",)
    assert paths.to_python() == {Path("old.yaml"): 1}
    assert tree.snapshots == []


def test_set_value_rejects_incomparable_mapping_keys_without_mutating() -> None:
    tree = build_form_tree(WithAnyKeyDict, existing={"values": {"old": 1}})
    values = tree.root.find("values")
    assert isinstance(values, MappingNode)
    key = ExplodingEqKey()

    result = tree.set_value("values", {key: 1, "safe": 2})

    assert result.ok is False
    assert result.errors == ("could not compare mapping key 'safe': comparison exploded",)
    assert values.to_python() == {"old": 1}
    assert tree.snapshots == []


def test_to_instance_rejects_existing_normalized_duplicate_mapping_keys() -> None:
    tree = build_form_tree(
        WithPathDict,
        existing={"paths": {Path("same.yaml"): 1, "same.yaml": 2}},
    )
    paths = tree.root.find("paths")
    assert isinstance(paths, MappingNode)
    assert [(key.to_python(), value.to_python()) for key, value in paths.entries] == [
        (Path("same.yaml"), 1),
        (Path("same.yaml"), 2),
    ]

    with pytest.raises(ValidationFailedError) as exc_info:
        tree.to_instance()

    assert exc_info.value.errors == ["paths: duplicate key PosixPath('same.yaml')"]
    assert exc_info.value.paths == ["paths"]


def test_to_instance_reports_nested_mapping_key_errors_with_form_paths() -> None:
    tree = build_form_tree(
        NestedWithPathDict,
        existing={
            "items": {
                "alpha": {
                    "paths": {Path("same.yaml"): 1, "same.yaml": 2},
                },
            },
        },
    )

    with pytest.raises(ValidationFailedError) as exc_info:
        tree.to_instance()

    assert exc_info.value.errors == [
        "items.0.paths: duplicate key PosixPath('same.yaml')"
    ]
    assert exc_info.value.paths == ["items.0.paths"]


def test_to_instance_reports_mapping_key_constraint_errors_with_key_form_path() -> None:
    tree = build_form_tree(AnnotatedMappingHost, existing={"limits": {"x": 1}})

    with pytest.raises(ValidationFailedError) as exc_info:
        tree.to_instance()

    assert exc_info.value.errors == [
        "limits.0.key: String should have at least 2 characters"
    ]
    assert exc_info.value.paths == ["limits.0.key"]


def test_to_output_python_rejects_mapping_keys_that_collapse_after_dump() -> None:
    tree = build_form_tree(
        WithTupleStringDict,
        existing={"routes": {("a,b", "c"): "first", ("a", "b,c"): "second"}},
    )

    with pytest.raises(ValueError, match="duplicate JSON key 'a,b,c'"):
        tree.to_output_python()
