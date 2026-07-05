from __future__ import annotations

from collections.abc import Callable
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from pydantic_studio import build_form_tree, load_yaml
from pydantic_studio.exceptions import CancelledByUser
from pydantic_studio.outcome import EditOutcome
from pydantic_studio.renderers.console import run_console_app
from pydantic_studio.tree.snapshots import draft_load, draft_save
from pydantic_studio.variants import VariantRegistry, VariantSpec, build_variant_form_tree


class PromptSchema(BaseModel):
    name: str = "prod"
    port: int = 8080
    debug: bool = False
    level: Literal["debug", "info"] = "info"


class PromptAnySchema(BaseModel):
    payload: Any = None


class PromptNumericLiteralSchema(BaseModel):
    choice: Literal[2, "x"] = 2


class PromptDuplicateTextLiteralSchema(BaseModel):
    choice: Literal[2, "2"] = 2


class PromptNoneLiteralSchema(BaseModel):
    flag: Literal[None, "off"] = None


class PromptUnsupportedKeySchema(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    callbacks: dict[Callable[[], None], str]


class PromptConstrainedListSchema(BaseModel):
    tags: list[str] = Field(default_factory=lambda: ["a"], min_length=1)


class PromptConstrainedDictSchema(BaseModel):
    settings: dict[str, int] = Field(default_factory=lambda: {"a": 1}, min_length=1)


class ConsoleEmail(BaseModel):
    address: str = "ops@example.com"


class ConsoleSlack(BaseModel):
    channel: str = "#ops"


def _input_from(values: list[str]):
    prompts: list[str] = []
    iterator = iter(values)

    def input_func(prompt: str) -> str:
        prompts.append(prompt)
        return next(iterator)

    return input_func, prompts


def test_console_prompts_each_leaf_and_saves_yaml(tmp_path) -> None:
    tree = build_form_tree(PromptSchema)
    out = tmp_path / "config.yaml"
    input_func, prompts = _input_from(["staging", "9090", "y", "debug"])
    lines: list[str] = []

    outcome = run_console_app(tree, out, input_func=input_func, print_func=lines.append)

    reloaded = load_yaml(out, PromptSchema).to_instance()
    assert reloaded == PromptSchema(
        name="staging",
        port=9090,
        debug=True,
        level="debug",
    )
    assert prompts == [
        "name [prod]: ",
        "port [8080]: ",
        "debug [false]: ",
        "level (debug/info) [info]: ",
    ]
    assert lines[-1] == f"saved to {out}"
    assert outcome == EditOutcome(status="submitted")


def test_console_returns_submitted_outcome_without_save_path() -> None:
    tree = build_form_tree(PromptSchema)
    input_func, _ = _input_from(["", "", "", ""])

    outcome = run_console_app(tree, None, input_func=input_func, print_func=lambda _: None)

    assert outcome == EditOutcome(status="submitted")


def test_console_blank_answers_keep_defaults(tmp_path) -> None:
    tree = build_form_tree(PromptSchema)
    out = tmp_path / "config.yaml"
    input_func, _ = _input_from(["", "", "", ""])

    run_console_app(tree, out, input_func=input_func, print_func=lambda _: None)

    assert load_yaml(out, PromptSchema).to_instance() == PromptSchema()


def test_console_reprompts_after_parse_error(tmp_path) -> None:
    tree = build_form_tree(PromptSchema)
    out = tmp_path / "config.yaml"
    input_func, _ = _input_from(["prod", "abc", "9091", "", ""])
    lines: list[str] = []

    run_console_app(tree, out, input_func=input_func, print_func=lines.append)

    assert load_yaml(out, PromptSchema).to_instance().port == 9091
    assert "cannot parse 'abc' as int" in lines


def test_console_eof_cancels_without_leaking_eof_error() -> None:
    tree = build_form_tree(PromptSchema)
    lines: list[str] = []

    def input_func(_prompt: str) -> str:
        raise EOFError

    try:
        run_console_app(tree, None, input_func=input_func, print_func=lines.append)
    except CancelledByUser:
        pass
    else:  # pragma: no cover - assertion explains the expected exception
        raise AssertionError("EOF should cancel the console session")

    assert lines == ["Editing PromptSchema", "cancelled"]


def test_console_any_preserves_non_standard_json_as_plain_text() -> None:
    from pydantic_studio.renderers.console import _parse_node_value

    tree = build_form_tree(PromptAnySchema)
    node = tree.root.find("payload")
    assert node is not None

    for raw in ("NaN", "Infinity", "-Infinity", '{"a": 1, "a": 2}'):
        ok, parsed = _parse_node_value(node, raw)
        assert ok is True
        assert parsed == raw


def test_console_literal_prefers_numeric_label_over_choice_index() -> None:
    from pydantic_studio.renderers.console import _parse_node_value

    tree = build_form_tree(PromptNumericLiteralSchema)
    node = tree.root.find("choice")
    assert node is not None

    ok, parsed = _parse_node_value(node, "2")

    assert ok is True
    assert parsed == 2
    assert type(parsed) is int


def test_console_literal_accepts_json_string_for_duplicate_text_choice() -> None:
    from pydantic_studio.renderers.console import _parse_node_value

    tree = build_form_tree(PromptDuplicateTextLiteralSchema)
    node = tree.root.find("choice")
    assert node is not None

    ok, parsed = _parse_node_value(node, '"2"')

    assert ok is True
    assert parsed == "2"
    assert type(parsed) is str


def test_console_prompt_renders_none_literal_default() -> None:
    from pydantic_studio.renderers.console import _prompt_for

    tree = build_form_tree(PromptNoneLiteralSchema)
    node = tree.root.find("flag")
    assert node is not None

    assert _prompt_for(node, "flag") == "flag (None/off) [None]: "


def test_console_reports_unsupported_mapping_key_without_crashing() -> None:
    tree = build_form_tree(PromptUnsupportedKeySchema)
    input_func, _ = _input_from(["1"])
    lines: list[str] = []

    outcome = run_console_app(
        tree,
        None,
        input_func=input_func,
        print_func=lines.append,
    )

    assert outcome == EditOutcome(status="submitted")
    assert any("No NodeBuilder registered" in line for line in lines)
    assert lines[-1] == "PromptUnsupportedKeySchema(callbacks={})"


def test_console_sequence_count_below_min_reports_error_without_retry() -> None:
    from pydantic_studio.renderers.console import _edit_sequence

    tree = build_form_tree(PromptConstrainedListSchema)
    node = tree.root.find("tags")
    input_func, _ = _input_from(["0", ""])
    lines: list[str] = []
    calls = 0

    class TreeProxy:
        def __getattr__(self, name: str):
            return getattr(tree, name)

        def remove_item(self, path: str, index: int):
            nonlocal calls
            calls += 1
            if calls > 1:
                raise AssertionError("remove_item retried after validation failure")
            return tree.remove_item(path, index)

    _edit_sequence(
        tree=TreeProxy(),
        node=node,
        path="tags",
        input_func=input_func,
        print_func=lines.append,
    )

    assert calls == 1
    assert lines == ["length must be >= 1"]
    assert tree.to_python() == {"tags": ["a"]}


def test_console_mapping_count_below_min_reports_error_without_retry() -> None:
    from pydantic_studio.renderers.console import _edit_mapping

    tree = build_form_tree(PromptConstrainedDictSchema)
    node = tree.root.find("settings")
    input_func, _ = _input_from(["0", "", ""])
    lines: list[str] = []
    calls = 0

    class TreeProxy:
        def __getattr__(self, name: str):
            return getattr(tree, name)

        def remove_entry(self, path: str, index: int):
            nonlocal calls
            calls += 1
            if calls > 1:
                raise AssertionError("remove_entry retried after validation failure")
            return tree.remove_entry(path, index)

    _edit_mapping(
        tree=TreeProxy(),
        node=node,
        path="settings",
        input_func=input_func,
        print_func=lines.append,
    )

    assert calls == 1
    assert lines == ["length must be >= 1"]
    assert tree.to_python() == {"settings": {"a": 1}}


def test_console_adds_local_enum_mapping_key_after_draft_load(tmp_path) -> None:
    class LocalKey(Enum):
        PRIMARY = "primary"
        BACKUP = "backup"

    class LocalConfig(BaseModel):
        values: dict[LocalKey, int] = Field(default_factory=dict)

    draft_path = tmp_path / "draft.json"
    tree = build_form_tree(LocalConfig)

    draft_save(tree, draft_path)
    loaded = draft_load(draft_path, LocalConfig)
    input_func, _ = _input_from(["1", "PRIMARY", "", "2"])

    outcome = run_console_app(
        loaded,
        None,
        input_func=input_func,
        print_func=lambda _: None,
    )

    assert outcome == EditOutcome(status="submitted")
    assert loaded.to_python() == {"values": {LocalKey.PRIMARY: 2}}


def test_console_prompts_for_root_variant_before_fields(tmp_path) -> None:
    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=ConsoleEmail, label="Email"),
                VariantSpec(id="slack", model=ConsoleSlack, label="Slack"),
            ]
        ),
        selected_id="email",
        discriminator="class_name",
        persistence="inline_discriminator",
    )
    out = tmp_path / "config.yaml"
    input_func, prompts = _input_from(["slack", "#alerts"])

    run_console_app(tree, out, input_func=input_func, print_func=lambda _: None)

    assert prompts[0] == "variant (email/slack) [email]: "
    assert prompts[1] == "channel [#ops]: "
    assert "class_name: slack" in out.read_text(encoding="utf-8")
