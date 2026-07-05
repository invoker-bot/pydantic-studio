"""Unit tests for ChoiceCell (enum + literal) and ChooserScreen for
the >7 choices case.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

import pytest
from pydantic import BaseModel, field_validator
from textual.app import App
from textual.widgets import Static

from pydantic_studio import build_form_tree
from pydantic_studio.renderers.textual_ import StudioApp
from pydantic_studio.renderers.textual_.screens import ChooserScreen
from pydantic_studio.renderers.textual_.widgets.cells.choice_cell import ChoiceCell
from pydantic_studio.renderers.textual_.widgets.field_list import FieldListView
from pydantic_studio.renderers.textual_.widgets.field_row import FieldRow


class _Level(StrEnum):
    DEBUG = "debug"
    INFO = "info"
    WARN = "warn"


class _Small(BaseModel):
    level: _Level = _Level.INFO


class _RequiredSmall(BaseModel):
    level: _Level


class _Literal(BaseModel):
    color: Literal["red", "green", "blue"] = "green"


class _NoneLiteral(BaseModel):
    flag: Literal[None, "off"] = None


class _BoolIntLiteral(BaseModel):
    choice: Literal[0, False] = False


class _BigEnum(StrEnum):
    A = "a"
    B = "b"
    C = "c"
    D = "d"
    E = "e"
    F = "f"
    G = "g"
    H = "h"


class _Large(BaseModel):
    letter: _BigEnum = _BigEnum.A


class _RejectWarnSmall(BaseModel):
    level: _Level = _Level.INFO

    @field_validator("level")
    @classmethod
    def reject_warn(cls, value: _Level) -> _Level:
        if value == _Level.WARN:
            raise ValueError("warn disabled")
        return value


class _RejectLargeChoice(BaseModel):
    letter: _BigEnum = _BigEnum.A

    @field_validator("letter")
    @classmethod
    def reject_e(cls, value: _BigEnum) -> _BigEnum:
        if value == _BigEnum.E:
            raise ValueError("letter e disabled")
        return value


class _Host(App):
    def __init__(self, cell: ChoiceCell) -> None:
        super().__init__()
        self._cell = cell

    def compose(self):
        yield self._cell


def _make_cell(schema_class: type[BaseModel], field: str, initial):
    tree = build_form_tree(schema_class)
    tree.set_value(field, initial)
    node = tree.root.find(field)
    assert node is not None
    return tree, ChoiceCell(node=node, path=field, form_tree=tree)


@pytest.mark.asyncio
async def test_choice_cell_small_renders_chevron_chip() -> None:
    _, cell = _make_cell(_Small, "level", _Level.INFO)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        # Small (3 choices) renders the inline-cycle chrome.
        assert cell.value_text.startswith("‹")  # noqa: RUF001
        assert cell.value_text.endswith("›")  # noqa: RUF001
        assert "info" in cell.value_text


@pytest.mark.asyncio
async def test_choice_cell_small_cycle_next() -> None:
    tree, cell = _make_cell(_Small, "level", _Level.INFO)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        cell.cycle_next()
        await pilot.pause()
        # info -> warn (third in DEBUG, INFO, WARN order)
        assert tree.root.find("level").value == _Level.WARN


@pytest.mark.asyncio
async def test_choice_cell_small_cycle_prev() -> None:
    tree, cell = _make_cell(_Small, "level", _Level.INFO)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        cell.cycle_prev()
        await pilot.pause()
        # info -> debug
        assert tree.root.find("level").value == _Level.DEBUG


@pytest.mark.asyncio
async def test_choice_cell_small_cycle_wraps() -> None:
    tree, cell = _make_cell(_Small, "level", _Level.WARN)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        cell.cycle_next()
        await pilot.pause()
        # warn -> debug (wraps)
        assert tree.root.find("level").value == _Level.DEBUG


@pytest.mark.asyncio
async def test_choice_cell_small_cycle_validation_failure_shows_error() -> None:
    tree = build_form_tree(_RejectWarnSmall)
    app = StudioApp(tree=tree, save_path=None)
    async with app.run_test() as pilot:
        await pilot.pause()

        field_list = app.screen.query_one(FieldListView)
        field_list.action_cycle_next_focused()
        await pilot.pause()

        assert tree.root.find("level").value == _Level.INFO
        row = app.screen.query(FieldRow).first()
        assert "warn disabled" in row.helper_text


@pytest.mark.asyncio
async def test_choice_cell_small_cycle_next_from_blank_selects_first_choice() -> None:
    tree = build_form_tree(_RequiredSmall)
    node = tree.root.find("level")
    assert node is not None
    cell = ChoiceCell(node=node, path="level", form_tree=tree)

    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        cell.cycle_next()
        await pilot.pause()

    assert tree.root.find("level").value == _Level.DEBUG


@pytest.mark.asyncio
async def test_choice_cell_literal_works_like_enum() -> None:
    tree, cell = _make_cell(_Literal, "color", "green")
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        cell.cycle_next()
        await pilot.pause()
        assert tree.root.find("color").value == "blue"


@pytest.mark.asyncio
async def test_choice_cell_literal_none_choice_renders_as_value() -> None:
    _, cell = _make_cell(_NoneLiteral, "flag", None)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        assert cell.value_text == "‹ None ›"  # noqa: RUF001


@pytest.mark.asyncio
async def test_choice_cell_literal_distinguishes_bool_from_equal_int() -> None:
    tree, cell = _make_cell(_BoolIntLiteral, "choice", False)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        assert cell.value_text == "‹ False ›"  # noqa: RUF001

        cell.cycle_next()
        await pilot.pause()

    value = tree.root.find("choice").value
    assert value == 0
    assert type(value) is int


@pytest.mark.asyncio
async def test_choice_cell_large_renders_drill_chip() -> None:
    _, cell = _make_cell(_Large, "letter", _BigEnum.A)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        # >7 choices: no chevron, just the value (drill marker is on FieldRow).
        assert cell.value_text == "a"
        assert cell.large_choice is True


@pytest.mark.asyncio
async def test_choice_cell_large_open_chooser_screen() -> None:
    """When ChoiceCell.open_chooser() is called for a large-choice
    field, a ChooserScreen is pushed onto the app's screen stack."""
    from pydantic_studio.renderers.textual_.screens import ChooserScreen

    _, cell = _make_cell(_Large, "letter", _BigEnum.A)
    async with _Host(cell).run_test() as pilot:
        await pilot.pause()
        cell.open_chooser()
        await pilot.pause()
        assert isinstance(cell.app.screen, ChooserScreen)


@pytest.mark.asyncio
async def test_chooser_screen_lists_all_options_and_commits_on_select() -> None:
    """The ChooserScreen exposes a list of options; calling its
    select(idx) commits the choice and pops the screen."""
    from pydantic_studio.renderers.textual_.screens import ChooserScreen

    tree = build_form_tree(_Large)
    tree.set_value("letter", _BigEnum.A)
    node = tree.root.find("letter")
    screen = ChooserScreen(node=node, path="letter", form_tree=tree)

    class _AppHost(App):
        def on_mount(self) -> None:
            self.push_screen(screen)

    async with _AppHost().run_test() as pilot:
        await pilot.pause()
        # 8 options for _BigEnum.
        assert len(screen.options) == 8
        # Pick the 5th option (E).
        screen.select(4)
        await pilot.pause()
        assert tree.root.find("letter").value == _BigEnum.E


@pytest.mark.asyncio
async def test_large_choice_selection_refreshes_parent_row_value() -> None:
    tree = build_form_tree(_Large)
    app = StudioApp(tree=tree, save_path=None)
    async with app.run_test() as pilot:
        await pilot.pause()
        row = app.screen.query(FieldRow).first()
        assert str(row.query_one(".field-row--value", Static).render()) == "a"

        field_list = app.screen.query_one(FieldListView)
        field_list.action_activate_focused()
        await pilot.pause()
        assert isinstance(app.screen, ChooserScreen)

        app.screen.select(4)
        await pilot.pause()

        assert tree.root.find("letter").value == _BigEnum.E
        row = app.screen.query(FieldRow).first()
        assert str(row.query_one(".field-row--value", Static).render()) == "e"


@pytest.mark.asyncio
async def test_chooser_screen_validation_failure_stays_open_with_error() -> None:
    tree = build_form_tree(_RejectLargeChoice)
    app = StudioApp(tree=tree, save_path=None)
    async with app.run_test() as pilot:
        await pilot.pause()
        field_list = app.screen.query_one(FieldListView)
        field_list.action_activate_focused()
        await pilot.pause()

        assert isinstance(app.screen, ChooserScreen)
        chooser = app.screen
        chooser.select(4)
        await pilot.pause()

        assert app.screen is chooser
        assert tree.root.find("letter").value == _BigEnum.A
        assert "letter e disabled" in chooser.error_text


@pytest.mark.asyncio
async def test_chooser_screen_labels_match_cell_labels() -> None:
    """ChooserScreen option labels must match what ChoiceCell would
    display inline (both use enum_label - prefer .value over .name).
    Regression: before the fix, ChooserScreen showed .name (uppercase)
    while ChoiceCell showed .value (lowercase)."""
    from pydantic_studio.renderers.textual_.screens import ChooserScreen

    tree = build_form_tree(_Large)
    tree.set_value("letter", _BigEnum.A)
    node = tree.root.find("letter")
    screen = ChooserScreen(node=node, path="letter", form_tree=tree)

    class _AppHost(App):
        def on_mount(self) -> None:
            self.push_screen(screen)

    async with _AppHost().run_test() as pilot:
        await pilot.pause()
        labels = [label for label, _ in screen.options]
        # _BigEnum values are lowercase ("a", "b", ...) so the screen
        # labels must also be lowercase (not the uppercase .name).
        assert labels == ["a", "b", "c", "d", "e", "f", "g", "h"]
