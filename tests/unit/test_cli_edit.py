"""Tests for the `pydantic-studio edit` CLI subcommand.

Interactive renderers block under CliRunner, so these tests patch each
renderer's run function and verify routing plus tree/save-path setup.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field
from typer.testing import CliRunner

from pydantic_studio.cli import app

runner = CliRunner()


class EditFragileExcludeIfSchema(BaseModel):
    visible: str = "shown"
    count: int | None = Field(default=None, exclude_if=lambda value: value > 0)


def test_edit_with_existing_file(tmp_path: Path, monkeypatch) -> None:
    """edit loads an existing YAML and launches the default console renderer."""
    cfg = tmp_path / "config.yaml"
    cfg.write_text("name: prod\nport: 9090\n", encoding="utf-8")

    captured: dict[str, object] = {}

    def fake_run(tree, save_path=None) -> None:
        captured["tree"] = tree
        captured["save_path"] = save_path

    import pydantic_studio.renderers.console as console_module

    monkeypatch.setattr(console_module, "run_console_app", fake_run)

    result = runner.invoke(
        app,
        ["edit", "tests.fixtures.schemas:Server", str(cfg)],
    )
    assert result.exit_code == 0
    tree = captured["tree"]
    assert tree is not None
    # The loaded port is 9090, not the default 8080.
    port_node = tree.root.find("port")
    assert port_node is not None
    assert port_node.value == 9090
    assert captured["save_path"] == cfg


def test_edit_without_file_builds_fresh_tree(tmp_path: Path, monkeypatch) -> None:
    """edit without a path argument launches with a fresh tree and default output."""
    captured: dict[str, object] = {}

    def fake_run(tree, save_path=None) -> None:
        captured["tree"] = tree
        captured["save_path"] = save_path

    import pydantic_studio.renderers.console as console_module

    monkeypatch.setattr(console_module, "run_console_app", fake_run)

    result = runner.invoke(app, ["edit", "tests.fixtures.schemas:Server"])
    assert result.exit_code == 0
    assert captured["save_path"] == Path("Server.yaml")
    tree = captured["tree"]
    port_node = tree.root.find("port")
    assert port_node is not None
    # A freshly-built tree should expose schema defaults as editable values.
    assert port_node.value == 8080
    assert port_node.default == 8080


def test_edit_new_file_with_unknown_extension_errors_before_renderer(
    tmp_path: Path, monkeypatch
) -> None:
    called = False
    cfg = tmp_path / "config.ini"

    def fake_run(tree, save_path=None) -> None:
        nonlocal called
        called = True

    import pydantic_studio.renderers.console as console_module

    monkeypatch.setattr(console_module, "run_console_app", fake_run)

    result = runner.invoke(
        app,
        ["edit", "tests.fixtures.schemas:Server", str(cfg)],
    )

    assert result.exit_code == 1
    assert "unsupported config file extension" in result.output
    assert "edit failed" not in result.output.lower()
    assert called is False


def test_edit_existing_file_with_unknown_extension_uses_edit_extension_error(
    tmp_path: Path,
) -> None:
    cfg = tmp_path / "config.ini"
    cfg.write_text("name = prod\n", encoding="utf-8")

    result = runner.invoke(
        app,
        ["edit", "tests.fixtures.schemas:Server", str(cfg)],
    )

    assert result.exit_code == 1
    assert "unsupported config file extension" in result.output
    assert "edit failed" not in result.output.lower()
    assert "could not load" not in result.output


def test_edit_file_extension_is_rejected_before_schema_import(tmp_path: Path) -> None:
    result = runner.invoke(app, ["edit", "nosuch:Foo", str(tmp_path / "config.ini")])

    assert result.exit_code == 1
    assert "unsupported config file extension" in result.output
    assert "edit failed" not in result.output.lower()
    assert "nosuch" not in result.output.lower()


def test_edit_console_failure_reports_clean_error(monkeypatch) -> None:
    def fake_run(tree, save_path=None) -> None:
        raise OSError("disk full")

    import pydantic_studio.renderers.console as console_module

    monkeypatch.setattr(console_module, "run_console_app", fake_run)

    result = runner.invoke(app, ["edit", "tests.fixtures.schemas:Server"])

    assert result.exit_code == 1
    assert "edit failed" in result.output.lower()
    assert "disk full" in result.output


def test_edit_console_save_type_error_reports_clean_error(tmp_path: Path) -> None:
    out = tmp_path / "fragile.yaml"

    result = runner.invoke(
        app,
        [
            "edit",
            "tests.unit.test_cli_edit:EditFragileExcludeIfSchema",
            str(out),
        ],
        input="\n\n",
    )

    assert result.exit_code == 1
    assert not isinstance(result.exception, TypeError)
    assert "edit failed" in result.output.lower()
    assert "'>' not supported" in result.output
    assert not out.exists()


def test_edit_console_validation_failure_reports_validation_error(monkeypatch) -> None:
    from pydantic_studio.exceptions import ValidationFailedError

    def fake_run(tree, save_path=None) -> None:
        raise ValidationFailedError(["name: value is required"], paths=["name"])

    import pydantic_studio.renderers.console as console_module

    monkeypatch.setattr(console_module, "run_console_app", fake_run)

    result = runner.invoke(app, ["edit", "tests.fixtures.schemas:Server"])

    assert result.exit_code == 1
    assert "validation failed" in result.output.lower()
    assert "edit failed" not in result.output.lower()
    assert "name: value is required" in result.output


def test_edit_console_cancel_exits_without_failure_message(monkeypatch) -> None:
    from pydantic_studio.exceptions import CancelledByUser

    def fake_run(tree, save_path=None) -> None:
        raise CancelledByUser()

    import pydantic_studio.renderers.console as console_module

    monkeypatch.setattr(console_module, "run_console_app", fake_run)

    result = runner.invoke(app, ["edit", "tests.fixtures.schemas:Server"])

    assert result.exit_code == 1
    assert not isinstance(result.exception, CancelledByUser)
    assert "edit failed" not in result.output.lower()


def test_edit_tui_submitted_outcome_routes_to_run_app(monkeypatch) -> None:
    from pydantic_studio.outcome import EditOutcome

    captured: dict[str, object] = {}

    def fail_if_studio_app_is_constructed(*args, **kwargs) -> None:
        raise AssertionError("CLI bypassed run_app")

    def fake_run_app(tree, save_path=None, readonly_paths=()) -> EditOutcome:
        captured["tree"] = tree
        captured["save_path"] = save_path
        captured["readonly_paths"] = readonly_paths
        return EditOutcome("submitted")

    import pydantic_studio.renderers.textual_ as textual_module

    monkeypatch.setattr(textual_module, "run_app", fake_run_app)
    monkeypatch.setattr(textual_module, "StudioApp", fail_if_studio_app_is_constructed)

    result = runner.invoke(
        app,
        ["edit", "--frontend", "tui", "tests.fixtures.schemas:Server"],
    )

    assert result.exit_code == 0
    assert captured["save_path"] == Path("Server.yaml")
    assert captured["readonly_paths"] == ()
    assert captured["tree"].root.find("port").value == 8080


def test_edit_tui_cancelled_outcome_exits_without_failure_message(monkeypatch) -> None:
    from pydantic_studio.outcome import EditOutcome

    called = False

    def fail_if_studio_app_is_constructed(*args, **kwargs) -> None:
        raise AssertionError("CLI bypassed run_app")

    def fake_run_app(tree, save_path=None, readonly_paths=()) -> EditOutcome:
        nonlocal called
        called = True
        assert tree.root.find("port").value == 8080
        assert save_path == Path("Server.yaml")
        assert readonly_paths == ()
        return EditOutcome("cancelled")

    import pydantic_studio.renderers.textual_ as textual_module

    monkeypatch.setattr(textual_module, "run_app", fake_run_app)
    monkeypatch.setattr(textual_module, "StudioApp", fail_if_studio_app_is_constructed)

    result = runner.invoke(
        app,
        ["edit", "--frontend", "tui", "tests.fixtures.schemas:Server"],
    )

    assert result.exit_code == 1
    assert called is True
    assert "edit failed" not in result.output.lower()


def test_edit_unknown_schema_errors() -> None:
    result = runner.invoke(app, ["edit", "nosuch:Foo"])
    assert result.exit_code != 0


def test_edit_web_frontend(tmp_path, monkeypatch) -> None:
    """edit --frontend web routes to run_html_app."""
    captured: dict[str, object] = {}

    def fake_run(tree, save_path=None) -> None:
        captured["tree"] = tree
        captured["save_path"] = save_path

    import pydantic_studio.renderers.html as html_module

    monkeypatch.setattr(html_module, "run_html_app", fake_run)

    result = runner.invoke(
        app,
        ["edit", "--frontend", "web", "tests.fixtures.schemas:Server"],
    )
    assert result.exit_code == 0
    assert "tree" in captured


def test_edit_web_cancelled_outcome_exits_without_failure_message(monkeypatch) -> None:
    from pydantic_studio.outcome import EditOutcome

    def fake_run(tree, save_path=None) -> EditOutcome:
        return EditOutcome("cancelled")

    import pydantic_studio.renderers.html as html_module

    monkeypatch.setattr(html_module, "run_html_app", fake_run)

    result = runner.invoke(
        app,
        ["edit", "--frontend", "web", "tests.fixtures.schemas:Server"],
    )

    assert result.exit_code == 1
    assert "edit failed" not in result.output.lower()


def test_edit_unknown_frontend_errors() -> None:
    result = runner.invoke(
        app,
        ["edit", "--frontend", "vr", "tests.fixtures.schemas:Server"],
    )
    assert result.exit_code != 0


def test_edit_unknown_frontend_is_rejected_before_schema_import() -> None:
    result = runner.invoke(app, ["edit", "--frontend", "vr", "nosuch:Foo"])

    assert result.exit_code != 0
    assert "frontend" in result.output.lower()
    assert "nosuch" not in result.output.lower()


def test_edit_help_names_supported_file_formats() -> None:
    from pydantic_studio import supported_extensions

    result = runner.invoke(app, ["edit", "--help"])

    assert result.exit_code == 0
    for extension in supported_extensions():
        assert extension in result.output
