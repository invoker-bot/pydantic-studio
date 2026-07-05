"""FormTree.missing_required_paths — the data source behind required-field
guidance (the `n` jump key, the HelpBar counter, save-failure cursor jump).
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, RootModel

from pydantic_studio import build_form_tree
from pydantic_studio.tree.nodes import UnionNode


class _Inner(BaseModel):
    network: str
    address: str


class _Schema(BaseModel):
    name: str = "alpha"
    api_key: str = Field(...)
    api_secret: str = Field(...)
    timeout: int = 30


class _Nested(BaseModel):
    title: str = "t"
    inner: _Inner
    items: list[_Inner] = Field(default_factory=list)


class _RequiredContainers(BaseModel):
    items: list[str]
    labels: dict[str, int]


class _RequiredNullableContainers(BaseModel):
    items: list[str] | None
    labels: dict[str, int] | None


class _WithUnion(BaseModel):
    mode: Literal["a", "b"] = "a"
    payload: _Inner | int


class _WithOptionalModel(BaseModel):
    mode: Literal["a", "b"] = "a"
    payload: _Inner | None = None


class _RequiredNullableScalar(BaseModel):
    value: str | None


class _RequiredScalar(BaseModel):
    value: str


class _NullableLiteralSequence(BaseModel):
    flags: list[Literal[None, "off"]] = Field(default_factory=list)


class _NullableLiteralMapping(BaseModel):
    flags: dict[str, Literal[None, "off"]] = Field(default_factory=dict)


class _NullableTextRoot(RootModel[str | None]):
    pass


class _TextRoot(RootModel[str]):
    pass


class _InnerRoot(RootModel[_Inner]):
    pass


class _NullableInnerRoot(RootModel[_Inner | None]):
    pass


class _NullableUnionRoot(RootModel[_Inner | int | None]):
    pass


class _RequiredNullableRootModelHost(BaseModel):
    item: _NullableTextRoot


def test_flat_schema_lists_missing_required_in_field_order() -> None:
    tree = build_form_tree(_Schema)
    assert tree.missing_required_paths() == ["api_key", "api_secret"]


def test_filled_required_fields_drop_out() -> None:
    tree = build_form_tree(_Schema)
    tree.set_value("api_key", "k")
    assert tree.missing_required_paths() == ["api_secret"]


def test_nested_group_paths_are_dotted() -> None:
    tree = build_form_tree(_Nested)
    assert tree.missing_required_paths() == ["inner.network", "inner.address"]


def test_sequence_items_are_walked() -> None:
    tree = build_form_tree(_Nested)
    tree.set_value("inner.network", "n")
    tree.set_value("inner.address", "a")
    tree.add_item("items")
    missing = tree.missing_required_paths()
    assert missing == ["items.0.network", "items.0.address"]


def test_required_sequence_loaded_from_null_is_missing_at_container_path() -> None:
    tree = build_form_tree(_RequiredContainers, existing={"items": None, "labels": {}})
    assert tree.missing_required_paths() == ["items"]


def test_required_mapping_loaded_from_null_is_missing_at_container_path() -> None:
    tree = build_form_tree(_RequiredContainers, existing={"items": [], "labels": None})
    assert tree.missing_required_paths() == ["labels"]


def test_required_nullable_containers_loaded_from_null_are_not_missing() -> None:
    tree = build_form_tree(
        _RequiredNullableContainers,
        existing={"items": None, "labels": None},
    )

    assert tree.missing_required_paths() == []
    assert tree.to_instance().items is None
    assert tree.to_instance().labels is None


def test_required_nullable_containers_set_to_null_are_not_missing() -> None:
    tree = build_form_tree(_RequiredNullableContainers)

    assert tree.missing_required_paths() == []
    assert tree.to_instance().items == []
    assert tree.to_instance().labels == {}

    items_result = tree.set_value("items", None)
    labels_result = tree.set_value("labels", None)

    assert items_result.ok is True, items_result.errors
    assert labels_result.ok is True, labels_result.errors
    assert tree.missing_required_paths() == []
    assert tree.to_instance().items is None
    assert tree.to_instance().labels is None


def test_required_nullable_scalar_is_missing_until_explicit_null() -> None:
    tree = build_form_tree(_RequiredNullableScalar)

    assert tree.missing_required_paths() == ["value"]

    result = tree.set_value("value", None)

    assert result.ok is True, result.errors
    assert tree.missing_required_paths() == []
    assert tree.to_instance().value is None


def test_required_scalar_loaded_from_null_is_missing() -> None:
    tree = build_form_tree(_RequiredScalar, existing={"value": None})

    assert tree.missing_required_paths() == ["value"]


def test_sequence_nullable_literal_item_is_not_missing() -> None:
    tree = build_form_tree(_NullableLiteralSequence)

    result = tree.add_item("flags")

    assert result.ok is True, result.errors
    assert tree.missing_required_paths() == []
    assert tree.to_instance().flags == [None]


def test_mapping_nullable_literal_value_is_not_missing() -> None:
    tree = build_form_tree(_NullableLiteralMapping)

    result = tree.add_entry("flags", "primary", None)

    assert result.ok is True, result.errors
    assert tree.missing_required_paths() == []
    assert tree.to_instance().flags == {"primary": None}


def test_required_nullable_root_model_is_missing_until_explicit_null() -> None:
    tree = build_form_tree(_RequiredNullableRootModelHost)

    assert tree.missing_required_paths() == ["item"]

    result = tree.set_value("item", None)

    assert result.ok is True, result.errors
    assert tree.missing_required_paths() == []
    assert tree.to_instance().item == _NullableTextRoot(None)

    loaded = build_form_tree(_RequiredNullableRootModelHost, existing={"item": None})
    assert loaded.missing_required_paths() == []
    assert loaded.to_instance().item == _NullableTextRoot(None)


def test_top_level_non_nullable_root_models_loaded_from_null_are_missing() -> None:
    scalar = build_form_tree(_TextRoot, existing=None)
    model = build_form_tree(_InnerRoot, existing=None)

    assert scalar.missing_required_paths() == ["root"]
    assert model.missing_required_paths() == ["root"]


def test_top_level_nullable_root_model_group_is_not_missing() -> None:
    tree = build_form_tree(_NullableInnerRoot)

    assert tree.missing_required_paths() == []
    assert tree.to_instance() == _NullableInnerRoot(None)

    loaded = build_form_tree(_NullableInnerRoot, existing=None)
    assert loaded.missing_required_paths() == []
    assert loaded.to_instance() == _NullableInnerRoot(None)


def test_top_level_nullable_root_model_union_is_not_missing() -> None:
    tree = build_form_tree(_NullableUnionRoot)

    assert tree.missing_required_paths() == []
    assert tree.to_instance() == _NullableUnionRoot(None)

    loaded = build_form_tree(_NullableUnionRoot, existing=None)
    assert loaded.missing_required_paths() == []
    assert loaded.to_instance() == _NullableUnionRoot(None)


def test_untouched_optional_model_is_not_missing() -> None:
    """Optional[Model] = None collapses to an optional GroupNode; while
    its subtree is untouched it resolves to the field default and must
    not surface phantom required children (matching to_instance)."""
    tree = build_form_tree(_WithOptionalModel)
    assert tree.missing_required_paths() == []
    tree.to_instance()  # fresh tree of this schema must validate


def test_partially_filled_optional_model_surfaces_remaining_required() -> None:
    tree = build_form_tree(_WithOptionalModel)
    tree.set_value("payload.network", "TRC20")
    assert tree.missing_required_paths() == ["payload.address"]


def test_union_required_regressions_are_not_conditional_skips() -> None:
    source = Path(__file__).read_text(encoding="utf-8")

    assert "pytest.skip(\"payload did not build as a UnionNode\")" not in source


def test_required_unselected_union_is_missing() -> None:
    tree = build_form_tree(_WithUnion)
    node = tree._resolve_path("payload")
    assert isinstance(node, UnionNode)
    assert tree.missing_required_paths() == ["payload"]


def test_selected_union_variant_is_walked() -> None:
    tree = build_form_tree(_WithUnion)
    node = tree._resolve_path("payload")
    assert isinstance(node, UnionNode)
    names = node.variant_type_names
    idx = next(i for i, n in enumerate(names) if n.endswith("_Inner"))
    tree.select_variant("payload", idx)
    missing = tree.missing_required_paths()
    assert "payload.network" in missing
    assert "payload.address" in missing


def test_complete_tree_returns_empty() -> None:
    tree = build_form_tree(_Schema)
    tree.set_value("api_key", "k")
    tree.set_value("api_secret", "s")
    assert tree.missing_required_paths() == []
