"""Optional[BaseModel] fields defaulting to None must round-trip None.

Regression for the section-expansion bug: an untouched ``Optional[Model] =
None`` field used to materialize as a fully-defaulted model instance on
``to_instance()`` (the demoted GroupNode pre-fills every child with its
schema default, so the all-None optional-group rule never fired). Editing
any child must still activate the group, and ``None``-only annotations
must build instead of raising ``NoBuilderError``.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from pydantic_studio import build_form_tree
from pydantic_studio.exceptions import ValidationFailedError


class Section(BaseModel):
    a: int = 1
    b: str = "x"


class Host(BaseModel):
    x: int = 1
    simulate: Section | None = None


class RequiredSection(BaseModel):
    must: int


class RequiredNullableHost(BaseModel):
    sec: RequiredSection | None


class RequiredNullableDefaultChildHost(BaseModel):
    simulate: Section | None


def test_untouched_optional_model_resolves_to_none() -> None:
    tree = build_form_tree(Host)
    inst = tree.to_instance()
    assert inst.simulate is None


def test_editing_child_field_activates_group() -> None:
    tree = build_form_tree(Host)
    result = tree.set_value("simulate.a", 5)
    assert result.ok, result.errors
    inst = tree.to_instance()
    assert inst.simulate == Section(a=5)


def test_existing_section_data_is_kept() -> None:
    tree = build_form_tree(Host, existing={"simulate": {"a": 3}})
    inst = tree.to_instance()
    assert inst.simulate == Section(a=3)


def test_set_value_none_clears_existing_optional_model() -> None:
    tree = build_form_tree(Host, existing={"simulate": {"a": 3, "b": "custom"}})

    result = tree.set_value("simulate", None)

    assert result.ok is True
    simulate = tree.root.find("simulate")
    assert simulate is not None
    assert simulate.omitted is True
    assert tree.to_instance().simulate is None

    a = simulate.find("a")
    b = simulate.find("b")
    assert a is not None
    assert b is not None
    assert a.value == 1
    assert b.value == "x"


def test_set_value_none_clear_can_be_undone() -> None:
    tree = build_form_tree(Host, existing={"simulate": {"a": 3, "b": "custom"}})

    result = tree.set_value("simulate", None)
    assert result.ok is True

    assert tree.undo() is True
    inst = tree.to_instance()
    assert inst.simulate == Section(a=3, b="custom")
    simulate = tree.root.find("simulate")
    assert simulate is not None
    assert simulate.omitted is False


def test_set_value_none_on_omitted_optional_model_is_noop() -> None:
    tree = build_form_tree(Host)

    result = tree.set_value("simulate", None)

    assert result.ok is True
    assert tree.snapshots == []
    assert tree.to_instance().simulate is None


def test_set_value_dict_activates_omitted_optional_model() -> None:
    tree = build_form_tree(Host)

    result = tree.set_value("simulate", {"a": 7})

    assert result.ok is True
    simulate = tree.root.find("simulate")
    assert simulate is not None
    assert simulate.omitted is False
    assert tree.to_instance().simulate == Section(a=7)


def test_default_factory_optional_model_keeps_prefill() -> None:
    class HostFactory(BaseModel):
        simulate: Section | None = Field(default_factory=Section)

    inst = build_form_tree(HostFactory).to_instance()
    assert inst.simulate == Section()


def test_missing_required_skips_unactivated_group() -> None:
    class HostRequired(BaseModel):
        sec: RequiredSection | None = None

    tree = build_form_tree(HostRequired)
    assert tree.missing_required_paths() == []
    assert tree.to_instance().sec is None


def test_required_nullable_model_is_missing_until_explicit_null() -> None:
    tree = build_form_tree(RequiredNullableHost)

    assert tree.missing_required_paths() == ["sec"]
    with pytest.raises(ValidationFailedError):
        tree.to_instance()

    result = tree.set_value("sec", None)

    assert result.ok is True, result.errors
    assert tree.missing_required_paths() == []
    assert tree.to_instance().sec is None


def test_required_nullable_model_existing_null_is_not_missing() -> None:
    tree = build_form_tree(RequiredNullableHost, existing={"sec": None})

    assert tree.missing_required_paths() == []
    assert tree.to_instance().sec is None


def test_required_nullable_model_with_default_children_stays_missing() -> None:
    tree = build_form_tree(RequiredNullableDefaultChildHost)

    assert tree.missing_required_paths() == ["simulate"]
    with pytest.raises(ValidationFailedError):
        tree.to_instance()


def test_none_only_annotation_builds_and_resolves_none() -> None:
    class HostMarker(BaseModel):
        marker: None = None

    tree = build_form_tree(HostMarker)
    assert tree.to_instance().marker is None

    explicit_tree = build_form_tree(HostMarker, existing={"marker": None})
    explicit_marker = explicit_tree.root.find("marker")
    assert explicit_marker is not None
    assert explicit_marker.emit_null is True


def test_none_only_annotation_rejects_non_none_without_mutating() -> None:
    class HostMarker(BaseModel):
        marker: None = None

    tree = build_form_tree(HostMarker)
    before = tree.to_python()
    marker = tree.root.find("marker")
    assert marker is not None
    assert marker.emit_null is False

    result = tree.set_value("marker", "not-null")

    assert result.ok is False
    assert tree.to_python() == before
    assert marker.value is None
    assert tree.snapshots == []
