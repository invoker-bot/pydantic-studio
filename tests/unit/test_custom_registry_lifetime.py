"""Regression tests for retaining caller-owned builder registries."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel, ConfigDict, Field
from pydantic.fields import FieldInfo  # noqa: TC002

from pydantic_studio import build_form_tree
from pydantic_studio.tree.nodes import ANY_SNAPSHOT_CONTEXT_KEY, StringNode
from pydantic_studio.types.models import GroupBuilder
from pydantic_studio.types.primitives import StringBuilder
from pydantic_studio.types.registry import Registry
from pydantic_studio.types.sequences import ListBuilder
from pydantic_studio.types.utils import field_default

if TYPE_CHECKING:
    from pathlib import Path


class Token:
    def __init__(self, value: str) -> None:
        self.value = value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Token) and other.value == self.value


class TokenList(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    values: list[Token] = Field(default_factory=list)


class TokenBuilder:
    def matches(self, type_: type) -> bool:
        return type_ is Token

    def build(self, type_: type, field_info: FieldInfo, existing: Any) -> StringNode:
        default = field_default(field_info)
        value = existing.value if isinstance(existing, Token) else existing
        return StringNode(
            name=field_info.alias or "<unnamed>",
            description=field_info.description,
            required=field_info.is_required(),
            value=value if value is not None else default,
            default=default,
            target_type_name=f"{Token.__module__}.{Token.__name__}",
        )


def _token_registry() -> Registry:
    registry = Registry()
    registry.register(StringBuilder())
    registry.register(TokenBuilder())
    registry.register(ListBuilder(registry))
    registry.register(GroupBuilder(registry))
    return registry


def test_custom_registry_survives_sequence_mutation() -> None:
    registry = _token_registry()
    tree = build_form_tree(TokenList, registry=registry)

    result = tree.add_item("values", Token("second"))

    assert result.ok, result.errors
    assert tree.to_instance().values == [Token("second")]


def test_failed_custom_registry_mutation_keeps_history_clean() -> None:
    registry = _token_registry()
    tree = build_form_tree(TokenList, registry=registry)
    before = tree.model_dump_json(
        exclude={"schema_class"},
        context={ANY_SNAPSHOT_CONTEXT_KEY: True},
    )

    result = tree.add_item("values", object())

    assert result.ok is False
    assert tree.snapshots == []
    assert (
        tree.model_dump_json(
            exclude={"schema_class"},
            context={ANY_SNAPSHOT_CONTEXT_KEY: True},
        )
        == before
    )


@pytest.mark.parametrize(
    "loader_name",
    [
        "load_json",
        "load_toml",
        "load_yaml",
        "load_config",
        "load_draft",
        "snapshot_draft_load",
    ],
)
def test_load_api_rebinds_custom_registry(
    loader_name: str,
    tmp_path: Path,
) -> None:
    registry = _token_registry()

    if loader_name == "load_json":
        from pydantic_studio.io.json_ import load_json

        source = tmp_path / "config.json"
        source.write_text('{"values": []}\n', encoding="utf-8")
        tree = load_json(source, TokenList, registry=registry)
    elif loader_name == "load_toml":
        from pydantic_studio.io.toml import load_toml

        source = tmp_path / "config.toml"
        source.write_text("values = []\n", encoding="utf-8")
        tree = load_toml(source, TokenList, registry=registry)
    elif loader_name == "load_yaml":
        from pydantic_studio.io.yaml import load_yaml

        source = tmp_path / "config.yaml"
        source.write_text("values: []\n", encoding="utf-8")
        tree = load_yaml(source, TokenList, registry=registry)
    elif loader_name == "load_config":
        from pydantic_studio.io.dispatch import load_config

        source = tmp_path / "config.json"
        source.write_text('{"values": []}\n', encoding="utf-8")
        tree = load_config(source, TokenList, registry=registry)
    elif loader_name == "load_draft":
        from pydantic_studio.tree.draft import load_draft, save_draft

        source = tmp_path / "draft.json"
        save_draft(build_form_tree(TokenList, registry=registry), source)
        tree = load_draft(source, TokenList, registry=registry)
    else:
        from pydantic_studio.tree.snapshots import draft_load, draft_save

        source = tmp_path / "snapshot-draft.json"
        draft_save(build_form_tree(TokenList, registry=registry), source)
        tree = draft_load(source, TokenList, registry=registry)

    assert tree.registry is registry
    result = tree.add_item("values", Token("loaded"))
    assert result.ok, result.errors
    assert tree.to_instance().values == [Token("loaded")]


@pytest.mark.parametrize("loader_name", ["load_draft", "snapshot_draft_load"])
def test_deserialized_tree_keeps_empty_caller_registry(
    loader_name: str,
    tmp_path: Path,
) -> None:
    source_registry = _token_registry()
    source_tree = build_form_tree(TokenList, registry=source_registry)
    empty_registry = Registry()
    source = tmp_path / "draft.json"

    if loader_name == "load_draft":
        from pydantic_studio.tree.draft import load_draft, save_draft

        save_draft(source_tree, source)
        loaded = load_draft(source, TokenList, registry=empty_registry)
    else:
        from pydantic_studio.tree.snapshots import draft_load, draft_save

        draft_save(source_tree, source)
        loaded = draft_load(source, TokenList, registry=empty_registry)

    assert loaded.registry is empty_registry


def test_registry_is_runtime_only_in_tree_snapshots_and_drafts(tmp_path: Path) -> None:
    from pydantic_studio.tree.draft import save_draft

    registry = _token_registry()
    tree = build_form_tree(TokenList, registry=registry)

    dumped = tree.model_dump(
        exclude={"schema_class"},
        context={ANY_SNAPSHOT_CONTEXT_KEY: True},
    )
    assert "_registry" not in dumped

    result = tree.add_item("values", Token("saved"))
    assert result.ok, result.errors
    assert tree.snapshots
    assert all(b'"_registry":' not in snapshot for snapshot in tree.snapshots)

    draft_path = tmp_path / "draft.json"
    save_draft(tree, draft_path)
    assert '"_registry"' not in draft_path.read_text(encoding="utf-8")
