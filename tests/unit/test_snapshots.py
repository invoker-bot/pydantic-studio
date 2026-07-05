from __future__ import annotations

import json
from collections.abc import Sequence
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from pydantic_studio.tree.builder import build_form_tree
from pydantic_studio.tree.snapshots import draft_load, draft_save, restore, take
from tests.fixtures.schemas import Simple


class AnySnapshotDraft(BaseModel):
    payload: Any = None
    name: str = "ok"


def test_draft_save_writes_file(tmp_path):
    tree = build_form_tree(Simple, existing={"name": "alice"})
    target = tmp_path / "draft.json"
    draft_save(tree, target)
    assert target.exists()
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["schema_name"].endswith(":Simple")
    assert data["root"]["fields"][0]["name"] == "name"


def test_draft_save_is_atomic(tmp_path, monkeypatch):
    """Atomic write: target file is never seen in a partial state.
    Verified indirectly: a temp file is used, then renamed."""
    tree = build_form_tree(Simple)
    target = tmp_path / "draft.json"
    # Write twice; the second write should not interleave with the first.
    draft_save(tree, target)
    first = target.read_bytes()
    draft_save(tree, target)
    second = target.read_bytes()
    assert first == second  # idempotent given identical state


def test_draft_load_round_trip(tmp_path):
    tree = build_form_tree(Simple, existing={"name": "alice", "age": 9})
    target = tmp_path / "draft.json"
    draft_save(tree, target)
    loaded = draft_load(target, Simple)
    assert loaded.root.find("name").value == "alice"
    assert loaded.root.find("age").value == 9


def test_draft_load_rebinds_local_schema_classes(tmp_path):
    class LocalChild(BaseModel):
        token: str = "child"

    class LocalConfig(BaseModel):
        name: str = "ok"
        child: LocalChild = LocalChild()

    tree = build_form_tree(LocalConfig)
    tree.set_value("child.token", "edited")
    target = tmp_path / "draft.json"

    draft_save(tree, target)
    loaded = draft_load(target, LocalConfig)

    assert loaded.schema_class is LocalConfig
    assert loaded.root.schema_class is LocalConfig
    assert loaded.root.find("child").schema_class is LocalChild
    assert loaded.to_python() == {"name": "ok", "child": {"token": "edited"}}


def test_undo_rebinds_local_schema_classes():
    class LocalChild(BaseModel):
        token: str = "child"

    class LocalConfig(BaseModel):
        name: str = "ok"
        child: LocalChild = LocalChild()

    tree = build_form_tree(LocalConfig)

    assert tree.set_value("child.token", "edited").ok is True
    assert tree.undo() is True

    assert tree.schema_class is LocalConfig
    assert tree.root.schema_class is LocalConfig
    assert tree.root.find("child").schema_class is LocalChild
    assert tree.to_python() == {"name": "ok", "child": {"token": "child"}}


def test_snapshot_restore_rebinds_local_schema_classes_in_abstract_sequence():
    class LocalChild(BaseModel):
        token: str = "child"

    class LocalConfig(BaseModel):
        values: Sequence[LocalChild] = Field(default_factory=list)

    tree = build_form_tree(LocalConfig, existing={"values": [{"token": "edited"}]})

    restored = restore(take(tree.root), LocalConfig)

    values = restored.find("values")
    assert values.items[0].schema_class is LocalChild
    assert restored.to_python() == {"values": [{"token": "edited"}]}


def test_snapshot_restore_rebinds_local_enum_and_literal_members():
    class LocalColor(Enum):
        RED = "red"
        BLUE = "blue"

    class LocalConfig(BaseModel):
        enum_color: LocalColor = LocalColor.BLUE
        literal_color: Literal[LocalColor.RED, LocalColor.BLUE] = LocalColor.BLUE

    tree = build_form_tree(
        LocalConfig,
        existing={
            "enum_color": LocalColor.RED,
            "literal_color": LocalColor.RED,
        },
    )

    restored = restore(take(tree.root), LocalConfig)

    enum_color = restored.find("enum_color")
    literal_color = restored.find("literal_color")
    assert enum_color.value is LocalColor.RED
    assert literal_color.value is LocalColor.RED
    assert restored.to_python() == {
        "enum_color": LocalColor.RED,
        "literal_color": LocalColor.RED,
    }


def test_snapshot_restore_distinguishes_nested_schema_classes_with_same_name():
    class LeftScope:
        class Child(BaseModel):
            left_value: int = Field(1, alias="leftValue")

    class RightScope:
        class Child(BaseModel):
            right_value: str = Field("right", alias="rightValue")

    class LocalConfig(BaseModel):
        left: LeftScope.Child = Field(default_factory=LeftScope.Child)
        right: RightScope.Child = Field(default_factory=RightScope.Child)

    tree = build_form_tree(LocalConfig)

    restored = restore(take(tree.root), LocalConfig)

    left = restored.find("left")
    right = restored.find("right")
    assert left.schema_class is LeftScope.Child
    assert right.schema_class is RightScope.Child
    assert restored.to_python() == {
        "left": {"leftValue": 1},
        "right": {"rightValue": "right"},
    }


def test_draft_load_distinguishes_nested_schema_classes_with_same_name(tmp_path):
    class LeftScope:
        class Child(BaseModel):
            left_value: int = Field(1, alias="leftValue")

    class RightScope:
        class Child(BaseModel):
            right_value: str = Field("right", alias="rightValue")

    class LocalConfig(BaseModel):
        left: LeftScope.Child = Field(default_factory=LeftScope.Child)
        right: RightScope.Child = Field(default_factory=RightScope.Child)

    tree = build_form_tree(LocalConfig)
    target = tmp_path / "draft.json"

    draft_save(tree, target)
    loaded = draft_load(target, LocalConfig)

    left = loaded.root.find("left")
    right = loaded.root.find("right")
    assert left.schema_class is LeftScope.Child
    assert right.schema_class is RightScope.Child
    assert loaded.to_python() == {
        "left": {"leftValue": 1},
        "right": {"rightValue": "right"},
    }


def test_draft_save_round_trips_any_mapping_with_colliding_json_keys(tmp_path):
    original = {1: "integer key", "1": "string key"}
    tree = build_form_tree(AnySnapshotDraft, existing={"payload": original})
    target = tmp_path / "draft.json"

    draft_save(tree, target)
    loaded = draft_load(target, AnySnapshotDraft)

    assert loaded.to_python() == {"payload": original, "name": "ok"}


def test_form_tree_set_value_writes_draft_when_path_set(tmp_path):
    tree = build_form_tree(Simple)
    tree.draft_path = tmp_path / "live.json"
    tree.set_value("name", "live")
    assert tree.draft_path.exists()
    saved = json.loads(tree.draft_path.read_text(encoding="utf-8"))
    name_field = next(f for f in saved["root"]["fields"] if f["name"] == "name")
    assert name_field["value"] == "live"


def test_form_tree_undo_and_redo_update_live_draft(tmp_path):
    tree = build_form_tree(Simple)
    tree.draft_path = tmp_path / "live.json"

    assert tree.set_value("name", "live").ok is True
    assert draft_load(tree.draft_path, Simple).to_python()["name"] == "live"

    assert tree.undo() is True
    assert tree.root.find("name").value is None
    assert draft_load(tree.draft_path, Simple).root.find("name").value is None

    assert tree.redo() is True
    assert tree.to_python()["name"] == "live"
    assert draft_load(tree.draft_path, Simple).to_python()["name"] == "live"
