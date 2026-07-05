"""Tests for the draft persistence + recovery API."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, SecretBytes, SecretStr

from pydantic_studio import build_form_tree
from tests.fixtures.schemas import Server

if TYPE_CHECKING:
    from pathlib import Path


class AnyDraftModel(BaseModel):
    payload: Any = None
    name: str = "ok"


def test_save_and_load_draft(tmp_path: Path) -> None:
    from pydantic_studio.tree.draft import load_draft, save_draft

    out = tmp_path / "draft.json"
    tree = build_form_tree(Server)
    tree.set_value("port", 9090)
    save_draft(tree, out)
    assert out.exists()

    reloaded = load_draft(out, Server)
    port = reloaded.root.find("port")
    assert port is not None
    assert port.value == 9090


def test_save_and_load_draft_rebinds_local_schema_classes(tmp_path: Path) -> None:
    from pydantic_studio.tree.draft import load_draft, save_draft

    class LocalChild(BaseModel):
        token: str = "child"

    class LocalConfig(BaseModel):
        name: str = "ok"
        child: LocalChild = LocalChild()

    out = tmp_path / "draft.json"
    tree = build_form_tree(LocalConfig)
    tree.set_value("child.token", "edited")

    save_draft(tree, out)
    reloaded = load_draft(out, LocalConfig)

    assert reloaded.schema_class is LocalConfig
    assert reloaded.root.schema_class is LocalConfig
    assert reloaded.root.find("child").schema_class is LocalChild
    assert reloaded.to_python() == {"name": "ok", "child": {"token": "edited"}}


def test_save_and_load_draft_round_trips_abstract_mapping_with_local_models(
    tmp_path: Path,
) -> None:
    from pydantic_studio.tree.draft import load_draft, save_draft

    class LocalChild(BaseModel):
        token: str = "child"

    class LocalConfig(BaseModel):
        children: Mapping[str, LocalChild] = Field(default_factory=dict)

    out = tmp_path / "draft.json"
    tree = build_form_tree(
        LocalConfig,
        existing={"children": {"primary": {"token": "edited"}}},
    )

    save_draft(tree, out)
    reloaded = load_draft(out, LocalConfig)

    children = reloaded.root.find("children")
    assert children is not None
    assert children.entries[0][1].schema_class is LocalChild
    assert reloaded.to_instance().children["primary"].token == "edited"


def test_save_and_load_draft_round_trips_any_mapping_with_colliding_json_keys(
    tmp_path: Path,
) -> None:
    from pydantic_studio.tree.draft import load_draft, save_draft

    original = {1: "integer key", "1": "string key"}
    out = tmp_path / "draft.json"
    tree = build_form_tree(AnyDraftModel, existing={"payload": original})

    save_draft(tree, out)
    reloaded = load_draft(out, AnyDraftModel)

    assert reloaded.to_python() == {"payload": original, "name": "ok"}


def test_save_and_load_draft_round_trips_any_secret_mapping_keys(
    tmp_path: Path,
) -> None:
    from pydantic_studio.tree.draft import load_draft, save_draft

    original = {
        SecretStr("alpha"): "alpha value",
        SecretStr("beta"): "beta value",
    }
    out = tmp_path / "draft.json"
    tree = build_form_tree(AnyDraftModel, existing={"payload": original})

    save_draft(tree, out)
    reloaded = load_draft(out, AnyDraftModel)

    restored = reloaded.root.find("payload").value
    assert {
        key.get_secret_value(): value for key, value in restored.items()
    } == {
        "alpha": "alpha value",
        "beta": "beta value",
    }


def test_save_and_load_draft_round_trips_any_secret_bytes_mapping_keys(
    tmp_path: Path,
) -> None:
    from pydantic_studio.tree.draft import load_draft, save_draft

    original = {
        SecretBytes(b"alpha"): "alpha value",
        SecretBytes(b"beta"): "beta value",
    }
    out = tmp_path / "draft.json"
    tree = build_form_tree(AnyDraftModel, existing={"payload": original})

    save_draft(tree, out)
    reloaded = load_draft(out, AnyDraftModel)

    restored = reloaded.root.find("payload").value
    assert {
        key.get_secret_value(): value for key, value in restored.items()
    } == {
        b"alpha": "alpha value",
        b"beta": "beta value",
    }


def test_load_draft_preserves_legacy_any_mapping_that_matches_snapshot_marker(
    tmp_path: Path,
) -> None:
    from pydantic_studio.tree.draft import load_draft

    payload = {
        "__pydantic_studio_any_snapshot_v1__": {
            "type": "scalar",
            "value": "user-data",
        }
    }
    out = tmp_path / "draft.json"
    tree = build_form_tree(AnyDraftModel, existing={"payload": payload})
    out.write_text(tree.model_dump_json(exclude={"schema_class"}), encoding="utf-8")

    reloaded = load_draft(out, AnyDraftModel)

    assert reloaded.to_python() == {"payload": payload, "name": "ok"}


def test_delete_draft(tmp_path: Path) -> None:
    from pydantic_studio.tree.draft import delete_draft, save_draft

    out = tmp_path / "draft.json"
    tree = build_form_tree(Server)
    save_draft(tree, out)
    assert out.exists()
    delete_draft(out)
    assert not out.exists()
    delete_draft(out)  # idempotent


def test_find_draft_returns_none_when_missing(tmp_path: Path) -> None:
    from pydantic_studio.tree.draft import find_draft

    assert find_draft(tmp_path) is None


def test_find_draft_returns_path_when_present(tmp_path: Path) -> None:
    from pydantic_studio.tree.draft import find_draft

    draft_path = tmp_path / ".pydantic-studio.draft.json"
    draft_path.write_text("{}", encoding="utf-8")
    found = find_draft(tmp_path)
    assert found == draft_path


def test_draft_newer_than(tmp_path: Path) -> None:
    """draft_newer_than returns True if draft mtime > source mtime."""
    import time

    from pydantic_studio.tree.draft import draft_newer_than

    source = tmp_path / "source.yaml"
    source.write_text("name: prod", encoding="utf-8")
    time.sleep(0.05)
    draft = tmp_path / ".pydantic-studio.draft.json"
    draft.write_text("{}", encoding="utf-8")
    assert draft_newer_than(draft, source) is True

    # Reverse case.
    time.sleep(0.05)
    source.touch()
    assert draft_newer_than(draft, source) is False
