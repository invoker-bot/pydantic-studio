"""readonly_paths — fields the user may inspect but not edit.

Downstream CLIs own some field values (e.g. the HFT config name, which
the CLI force-overrides on save). Pre-v0.2 the TUI happily let users
edit them and the edit silently did nothing. Now the row is marked,
edits are rejected with a visible message, and the HelpBar says
read-only.
"""

from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from pydantic_studio import build_form_tree
from pydantic_studio.renderers.textual_ import StudioApp
from pydantic_studio.renderers.textual_.widgets.cells import Cell
from pydantic_studio.renderers.textual_.widgets.field_list import (
    FieldListView,
    is_readonly_path,
)
from pydantic_studio.renderers.textual_.widgets.field_row import FieldRow
from pydantic_studio.renderers.textual_.widgets.help_bar import HelpBar


class _Schema(BaseModel):
    path: str = "okx/okx"
    debug: bool = False
    name: str = "alpha"


class _Profile(BaseModel):
    name: str = "alpha"
    enabled: bool = False


class _NestedSchema(BaseModel):
    profile: _Profile = Field(default_factory=_Profile)
    name: str = "outer"


class _TagsSchema(BaseModel):
    tags: list[str] = ["locked", "free"]
    name: str = "outer"


class _EnvSchema(BaseModel):
    env: dict[str, str] = {"LOCKED": "value", "free": "value"}
    name: str = "outer"


def test_bracket_and_dotted_readonly_paths_overlap() -> None:
    assert is_readonly_path("tags.0", frozenset({"tags[0]"})) is True


@pytest.mark.asyncio
async def test_enter_on_readonly_row_does_not_edit() -> None:
    tree = build_form_tree(_Schema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"path"})
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
        cell = app.screen.query_one(FieldListView).query(Cell).first()
        assert cell.editing is False


@pytest.mark.asyncio
async def test_readonly_row_marker_and_disabled_input() -> None:
    """Form mode enforces read-only physically: the cell is disabled —
    no focus, no typing — and the label carries the marker."""
    tree = build_form_tree(_Schema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"path"})
    async with app.run_test() as pilot:
        await pilot.pause()
        row = app.screen.query(FieldRow).first()
        assert "🔒" in row.label_text
        from pydantic_studio.renderers.textual_.widgets.cells import Cell as _Cell

        assert row.query_one(_Cell).disabled is True
        for ch in "junk":
            await pilot.press(ch)
        await pilot.pause()
        assert tree._resolve_path("path").value == "okx/okx", (
            "typing must not reach a read-only field"
        )


@pytest.mark.asyncio
async def test_readonly_parent_marks_descendant_rows_after_drilldown() -> None:
    tree = build_form_tree(_NestedSchema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"profile"})
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()

        row = app.screen.query(FieldRow).first()
        assert row.path == "profile.name"
        assert "🔒" in row.label_text
        assert row.query_one(Cell).disabled is True
        for ch in "junk":
            await pilot.press(ch)
        await pilot.pause()
        assert tree._resolve_path("profile.name").value == "alpha", (
            "typing must not reach a descendant of a read-only parent"
        )


@pytest.mark.asyncio
async def test_readonly_bracket_path_marks_dotted_descendant_row_after_drilldown() -> None:
    tree = build_form_tree(_TagsSchema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"tags[0]"})
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()

        row = app.screen.query(FieldRow).first()
        assert row.path == "tags.0"
        assert "🔒" in row.label_text
        assert row.query_one(Cell).disabled is True
        for ch in "junk":
            await pilot.press(ch)
        await pilot.pause()
        assert tree._resolve_path("tags.0").value == "locked", (
            "typing must not reach a bracket-form read-only item"
        )


@pytest.mark.asyncio
async def test_readonly_sequence_descendant_blocks_structure_actions() -> None:
    tree = build_form_tree(_TagsSchema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"tags[0]"})
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()

        field_list = app.screen.query_one(FieldListView)
        before = [item.value for item in tree.root.find("tags").items]

        field_list.action_delete_focused()
        field_list.action_move_focused_down()
        field_list.action_add_item()
        await pilot.pause()

        assert [item.value for item in tree.root.find("tags").items] == before
        row = app.screen.query(FieldRow).first()
        assert "read-only" in row.helper_text


@pytest.mark.asyncio
async def test_readonly_mapping_descendant_blocks_structure_actions() -> None:
    tree = build_form_tree(_EnvSchema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"env.0"})
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()

        field_list = app.screen.query_one(FieldListView)
        env = tree.root.find("env")
        before = [(key.value, value.value) for key, value in env.entries]

        field_list.action_delete_focused()
        field_list.action_add_entry()
        result = field_list.rename_key_at(0, "RENAMED")
        await pilot.pause()

        assert not result.ok
        assert [(key.value, value.value) for key, value in env.entries] == before
        row = app.screen.query(FieldRow).first()
        assert "read-only" in row.helper_text


@pytest.mark.asyncio
async def test_space_on_readonly_bool_does_not_toggle() -> None:
    tree = build_form_tree(_Schema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"debug"})
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("space")
        await pilot.pause()
        assert tree._resolve_path("debug").value is False


@pytest.mark.asyncio
async def test_help_bar_mentions_readonly() -> None:
    tree = build_form_tree(_Schema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"path"})
    async with app.run_test() as pilot:
        await pilot.pause()
        bar = app.screen.query_one(HelpBar)
        assert "read-only" in bar.text


@pytest.mark.asyncio
async def test_editable_rows_unaffected() -> None:
    tree = build_form_tree(_Schema)
    app = StudioApp(tree=tree, save_path=None, readonly_paths={"path"})
    async with app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("down")
        await pilot.press("space")
        await pilot.pause()
        assert tree._resolve_path("debug").value is True
