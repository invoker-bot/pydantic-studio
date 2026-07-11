from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

import pytest
from pydantic import AliasChoices, AliasPath, BaseModel, Field, RootModel
from pydantic.fields import FieldInfo

from pydantic_studio.exceptions import NoBuilderError
from pydantic_studio.tree.builder import (
    BoolBuilder,
    DecimalBuilder,
    FloatBuilder,
    GroupBuilder,
    IntBuilder,
    NodeBuilder,
    Registry,
    StringBuilder,
    build_form_tree,
    default_registry,
)
from pydantic_studio.tree.nodes import (
    BoolNode,
    DecimalNode,
    FloatNode,
    FormTree,
    GroupNode,
    IntNode,
    StringNode,
)
from tests.fixtures.schemas import Address, Person, Simple


def test_default_registry_is_non_empty():
    """The default registry should already have at least one builder
    (more added in subsequent tasks; for now we just check shape)."""
    assert isinstance(default_registry(), Registry)


def test_registry_no_match_raises_no_builder_error():
    """If no builder matches, the registry raises NoBuilderError(type)."""
    reg = Registry()  # empty
    with pytest.raises(NoBuilderError) as exc_info:
        reg.find(int)
    assert exc_info.value.type_ is int


def test_registry_register_prepends_builder():
    """Registering puts the new builder at the front (overrides earlier)."""

    class Always(NodeBuilder):
        def matches(self, type_: type) -> bool:
            return True

        def build(self, type_, field_info, existing):  # type: ignore[no-untyped-def]
            raise NotImplementedError

    reg = Registry()
    a, b = Always(), Always()
    reg.register(a)
    reg.register(b)  # b prepended
    assert reg.find(int) is b


def _fi(default=None, **kw):
    """Helper: fabricate a FieldInfo with the given metadata."""
    return FieldInfo(default=default, **kw)


def test_string_builder_matches_str():
    b = StringBuilder()
    assert b.matches(str) is True
    assert b.matches(int) is False


def test_string_builder_builds_with_default():
    b = StringBuilder()
    fi = _fi(default="hi", description="a greeting")
    n = b.build(str, fi, existing=None)
    assert isinstance(n, StringNode)
    assert n.default == "hi"
    assert n.description == "a greeting"
    assert n.value == "hi"


def test_string_builder_picks_existing_value_over_default():
    b = StringBuilder()
    fi = _fi(default="hi")
    n = b.build(str, fi, existing="bonjour")
    assert n.value == "bonjour"


def test_int_builder_matches_int_only():
    b = IntBuilder()
    assert b.matches(int) is True
    assert b.matches(bool) is False  # bool is a subclass of int but we don't want it


def test_int_builder_builds():
    b = IntBuilder()
    n = b.build(int, _fi(default=10), existing=None)
    assert isinstance(n, IntNode)
    assert n.value == 10
    assert n.default == 10


def test_float_builder_builds():
    b = FloatBuilder()
    assert b.matches(float)
    n = b.build(float, _fi(default=1.5), existing=None)
    assert isinstance(n, FloatNode)
    assert n.value == 1.5
    assert n.default == 1.5


def test_bool_builder_builds():
    b = BoolBuilder()
    assert b.matches(bool)
    n = b.build(bool, _fi(default=True), existing=None)
    assert isinstance(n, BoolNode)
    assert n.value is True
    assert n.default is True


def test_decimal_builder_builds():
    b = DecimalBuilder()
    assert b.matches(Decimal)
    n = b.build(Decimal, _fi(default=Decimal("0.00")), existing=None)
    assert isinstance(n, DecimalNode)
    assert n.value == Decimal("0.00")
    assert n.default == Decimal("0.00")


def test_string_builder_required_field_has_no_default():
    """A required field (no default) should produce a node with default=None,
    not PydanticUndefined sentinel leakage."""
    from pydantic_core import PydanticUndefined

    b = StringBuilder()
    fi = FieldInfo()  # no default → required
    n = b.build(str, fi, existing=None)
    assert n.default is None
    assert n.default is not PydanticUndefined  # ensure the sentinel was filtered
    assert n.required is True


def test_group_builder_matches_basemodel_subclasses():
    b = GroupBuilder(default_registry())
    assert b.matches(Address) is True
    assert b.matches(int) is False
    assert b.matches(str) is False


def test_group_builder_builds_simple_schema():
    b = GroupBuilder(default_registry())
    fi = FieldInfo(annotation=Simple)
    n = b.build(Simple, fi, existing=None)
    assert isinstance(n, GroupNode)
    assert n.schema_class is Simple
    field_names = [f.name for f in n.fields]
    assert field_names == ["name", "age", "height", "enabled", "balance"]


def test_group_builder_carries_field_info_into_children():
    b = GroupBuilder(default_registry())
    n = b.build(Simple, FieldInfo(annotation=Simple), existing=None)
    name_node = n.find("name")
    assert name_node is not None
    assert name_node.description == "The thing's name"


def test_group_builder_recursive_nested_model():
    b = GroupBuilder(default_registry())
    n = b.build(Person, FieldInfo(annotation=Person), existing=None)
    assert isinstance(n, GroupNode)
    addr_node = n.find("address")
    assert isinstance(addr_node, GroupNode)
    assert addr_node.schema_class is Address
    street = addr_node.find("street")
    assert street is not None
    assert street.kind == "string"


def test_group_builder_populates_existing_values():
    b = GroupBuilder(default_registry())
    existing = {"name": "alice", "age": 30}
    n = b.build(Simple, FieldInfo(annotation=Simple), existing=existing)
    assert n.find("name").value == "alice"
    assert n.find("age").value == 30
    # unspecified fields fall back to schema defaults as editable values
    assert n.find("enabled").value is True
    assert n.find("enabled").default is True


def test_group_builder_populates_flat_validation_alias_values():
    class AliasConfig(BaseModel):
        api_key: str = Field(default="secret", validation_alias="api-key")
        token: str = Field(default="token", validation_alias=AliasChoices("token", "auth-token"))

    tree = build_form_tree(
        AliasConfig,
        existing={"api-key": "rotated", "auth-token": "bearer"},
    )

    assert tree.root.find("api_key").value == "rotated"
    assert tree.root.find("token").value == "bearer"


def test_group_builder_populates_alias_path_values():
    class AliasConfig(BaseModel):
        api_key: str = Field(default="secret", validation_alias=AliasPath("auth", "api-key"))
        token: str = Field(
            default="token",
            validation_alias=AliasChoices("token", AliasPath("auth", "token")),
        )

    tree = build_form_tree(
        AliasConfig,
        existing={"auth": {"api-key": "rotated", "token": "bearer"}},
    )

    assert tree.root.find("api_key").value == "rotated"
    assert tree.root.find("token").value == "bearer"


def test_group_builder_recursive_existing_values():
    b = GroupBuilder(default_registry())
    existing = {"name": "alice", "address": {"street": "1 Main", "city": "Townsville"}}
    n = b.build(Person, FieldInfo(annotation=Person), existing=existing)
    addr = n.find("address")
    assert addr.find("street").value == "1 Main"
    assert addr.find("city").value == "Townsville"


def test_group_builder_rejects_non_mapping_existing_nested_model():
    class Child(BaseModel):
        name: str = "default"

    class Config(BaseModel):
        child: Child = Field(default_factory=Child)

    for bad_child in ("bad", []):
        with pytest.raises(TypeError, match="expected dict or BaseModel for model value"):
            build_form_tree(Config, existing={"child": bad_child})


def test_group_builder_populates_nested_model_field_default_instance():
    class Child(BaseModel):
        name: str = "child-default"

    class Config(BaseModel):
        child: Child = Child(name="field-default")

    tree = build_form_tree(Config)

    assert tree.to_python() == {"child": {"name": "field-default"}}
    assert tree.to_instance() == Config(child=Child(name="field-default"))


def test_group_builder_nested_none_from_model_defaults_is_not_explicit() -> None:
    class Child(BaseModel):
        note: str | None = None

    class DirectDefault(BaseModel):
        child: Child = Child(note=None)

    class FactoryDefault(BaseModel):
        child: Child = Field(default_factory=lambda: Child(note=None))

    for schema in (DirectDefault, FactoryDefault):
        schema_default = schema()
        assert schema_default.model_fields_set == set()

        for tree in (
            build_form_tree(schema),
            build_form_tree(schema, existing=schema_default),
        ):
            child = tree.root.find("child")
            assert isinstance(child, GroupNode)
            note = child.find("note")
            assert note is not None
            assert note.value is None
            assert note.emit_null is False

    factory_calls = 0

    class MarkedChild(BaseModel):
        marker: int
        note: str | None = None

    def make_marked_child() -> MarkedChild:
        nonlocal factory_calls
        factory_calls += 1
        return MarkedChild(marker=factory_calls, note=None)

    class Outer(BaseModel):
        child: MarkedChild = Field(default_factory=make_marked_child)

    outer = Outer()
    assert outer.model_fields_set == set()
    assert factory_calls == 1

    tree = build_form_tree(Outer, existing=outer)
    child = tree.root.find("child")

    assert factory_calls == 1
    assert isinstance(child, GroupNode)
    marker = child.find("marker")
    assert marker is not None
    assert marker.value == outer.child.marker
    note = child.find("note")
    assert note is not None
    assert note.value is None
    assert note.emit_null is False


def test_group_builder_nested_none_from_existing_input_is_explicit() -> None:
    class Child(BaseModel):
        note: str | None = None

    class Config(BaseModel):
        child: Child = Field(default_factory=Child)

    for existing in (
        {"child": {"note": None}},
        Config(child=Child(note=None)),
    ):
        child = build_form_tree(Config, existing=existing).root.find("child")

        assert isinstance(child, GroupNode)
        note = child.find("note")
        assert note is not None
        assert note.value is None
        assert note.emit_null is True


def test_build_form_tree_returns_form_tree_with_root_group():
    tree = build_form_tree(Simple)
    assert isinstance(tree, FormTree)
    assert tree.schema_class is Simple
    assert isinstance(tree.root, GroupNode)
    assert tree.root.schema_class is Simple


def test_build_form_tree_records_schema_name():
    tree = build_form_tree(Simple)
    # 'tests.fixtures.schemas:Simple' or similar — exact format documented
    assert tree.schema_name.endswith(":Simple")


def test_build_form_tree_with_existing_dict():
    tree = build_form_tree(Simple, existing={"name": "carol", "age": 7})
    assert tree.root.find("name").value == "carol"
    assert tree.root.find("age").value == 7


def test_build_form_tree_supports_annotated_model_items():
    class Item(BaseModel):
        name: str = "alpha"

    class Config(BaseModel):
        items: list[Annotated[Item, Field(description="item config")]] = [Item()]

    tree = build_form_tree(Config)

    items = tree.root.find("items")
    first = items.items[0]
    assert isinstance(first, GroupNode)
    assert first.find("name").value == "alpha"
    assert tree.to_instance().items == [Item(name="alpha")]


def test_build_form_tree_materializes_root_model_value():
    class Tags(RootModel[list[str]]):
        pass

    tree = build_form_tree(Tags, existing=["alpha"])
    default_tree = build_form_tree(Tags)

    assert tree.to_python() == ["alpha"]
    assert tree.to_instance() == Tags(["alpha"])
    assert default_tree.to_python() == []
    assert default_tree.to_instance() == Tags([])


def test_build_form_tree_materializes_nested_root_model_value():
    class Tags(RootModel[list[str]]):
        pass

    class Config(BaseModel):
        tags: Tags = Tags(["alpha"])

    tree = build_form_tree(Config)

    assert tree.to_python() == {"tags": ["alpha"]}
    assert tree.to_instance() == Config(tags=Tags(["alpha"]))


def test_build_form_tree_populates_scalar_and_choice_defaults():
    class Defaults(BaseModel):
        name: str = "prod"
        port: int = 8080
        enabled: bool = True
        level: Literal["debug", "info"] = "info"

    tree = build_form_tree(Defaults)

    assert tree.root.find("name").value == "prod"
    assert tree.root.find("port").value == 8080
    assert tree.root.find("enabled").value is True
    assert tree.root.find("level").value == "info"


def test_build_form_tree_populates_container_defaults():
    class Defaults(BaseModel):
        tags: list[str] = ["alpha", "beta"]
        ports: dict[str, int] = {"api": 8080}
        factory_tags: list[str] = Field(default_factory=lambda: ["factory"])

    tree = build_form_tree(Defaults)

    tags = tree.root.find("tags")
    ports = tree.root.find("ports")
    factory_tags = tree.root.find("factory_tags")

    assert [item.value for item in tags.items] == ["alpha", "beta"]
    assert [(key.value, value.value) for key, value in ports.entries] == [("api", 8080)]
    assert [item.value for item in factory_tags.items] == ["factory"]
    assert tree.to_instance() == Defaults()
