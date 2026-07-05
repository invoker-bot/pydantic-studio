from __future__ import annotations

import pytest
from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator

from pydantic_studio.io.yaml import save_yaml
from pydantic_studio.tree.snapshots import draft_load, draft_save
from pydantic_studio.variants import (
    VariantRegistry,
    VariantSpec,
    build_variant_form_tree,
)


class EmailSettings(BaseModel):
    address: str = "ops@example.com"


class SlackSettings(BaseModel):
    channel: str = "#ops"


class TypeErrorSlackSettings(BaseModel):
    channel: str

    @field_validator("channel")
    @classmethod
    def reject_bad_channel(cls, value: str) -> str:
        if value == "bad":
            raise TypeError("bad root variant channel")
        return value


def _raise_type_error_default() -> str:
    raise TypeError("root variant default exploded")


class TypeErrorDefaultSlackSettings(BaseModel):
    channel: str = Field(default_factory=_raise_type_error_default)


class PortSettings(BaseModel):
    port: int = 443


class RequiredPortSettings(BaseModel):
    port: int


class ForbidExtraPortSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    port: int = 443


class CollidingDiscriminatorSettings(BaseModel):
    class_name: str = "model-field"


def test_variant_registry_keeps_order_and_labels() -> None:
    registry = VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="slack", model=SlackSettings),
        ]
    )

    assert [spec.id for spec in registry] == ["email", "slack"]
    assert registry.get("email").label == "Email"
    assert registry.get("slack").label == "SlackSettings"


def test_variant_registry_rejects_duplicate_ids() -> None:
    with pytest.raises(ValueError, match="duplicate variant id: email"):
        VariantRegistry(
            [
                VariantSpec(id="email", model=EmailSettings),
                VariantSpec(id="email", model=SlackSettings),
            ]
        )


def test_variant_registry_rejects_empty_id() -> None:
    with pytest.raises(ValueError, match="variant id must be non-empty"):
        VariantSpec(id=" ", model=EmailSettings)


def _registry() -> VariantRegistry:
    return VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="slack", model=SlackSettings, label="Slack"),
        ]
    )


def test_build_variant_form_tree_attaches_metadata() -> None:
    tree = build_variant_form_tree(
        _registry(),
        selected_id="email",
        discriminator="class_name",
        persistence="inline_discriminator",
    )

    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert [option.id for option in tree.variant.options] == ["email", "slack"]
    assert tree.to_output_python()["class_name"] == "email"


def test_build_variant_form_tree_reads_inline_discriminator_from_existing() -> None:
    tree = build_variant_form_tree(
        _registry(),
        existing={"class_name": "slack", "channel": "#alerts"},
        discriminator="class_name",
        persistence="inline_discriminator",
    )

    assert tree.schema_class is SlackSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "slack"
    assert tree.to_output_python() == {"class_name": "slack", "channel": "#alerts"}


def test_build_variant_form_tree_strips_inline_discriminator_from_root_mapping(
    tmp_path,
) -> None:
    class Labels(RootModel[dict[str, int]]):
        root: dict[str, int] = Field(default_factory=dict)

    registry = VariantRegistry([VariantSpec(id="labels", model=Labels)])
    tree = build_variant_form_tree(
        registry,
        existing={"class_name": "labels", "alpha": 1},
        discriminator="class_name",
        persistence="inline_discriminator",
    )
    out = tmp_path / "labels.yaml"

    assert tree.to_python() == {"alpha": 1}
    save_yaml(tree, out)

    assert out.read_text(encoding="utf-8").splitlines() == [
        "class_name: labels",
        "alpha: 1",
    ]


def test_build_variant_form_tree_rejects_selected_id_conflicting_with_existing() -> None:
    with pytest.raises(ValueError, match="conflicts with inline discriminator"):
        build_variant_form_tree(
            _registry(),
            selected_id="email",
            existing={"class_name": "slack", "channel": "#alerts"},
            discriminator="class_name",
            persistence="inline_discriminator",
        )


def test_build_variant_form_tree_rejects_model_field_persistence_until_supported() -> None:
    with pytest.raises(ValueError, match="unknown variant persistence"):
        build_variant_form_tree(_registry(), persistence="model_field")


def test_select_root_variant_rebuilds_schema_and_root() -> None:
    tree = build_variant_form_tree(_registry(), selected_id="email")

    result = tree.select_root_variant("slack")

    assert result.ok is True
    assert tree.schema_class is SlackSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "slack"
    assert tree.root.find("channel") is not None
    assert tree.root.find("address") is None


def test_select_root_variant_accepts_local_model_classes() -> None:
    class LocalEmailSettings(BaseModel):
        address: str = "ops@example.com"

    class LocalSlackSettings(BaseModel):
        channel: str = "#ops"

    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=LocalEmailSettings),
                VariantSpec(id="slack", model=LocalSlackSettings),
            ]
        ),
        selected_id="email",
    )

    try:
        result = tree.select_root_variant("slack")
    except Exception as exc:  # pragma: no cover - assertion explains failure
        pytest.fail(f"select_root_variant raised {exc!r}")

    assert result.ok is True
    assert tree.schema_class is LocalSlackSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "slack"
    assert tree.root.find("channel").value == "#ops"
    assert tree.root.find("address") is None


def test_draft_load_preserves_local_root_variant_switching(tmp_path) -> None:
    class LocalEmailSettings(BaseModel):
        address: str = "ops@example.com"

    class LocalSlackSettings(BaseModel):
        channel: str = "#ops"

    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=LocalEmailSettings),
                VariantSpec(id="slack", model=LocalSlackSettings),
            ]
        ),
        selected_id="email",
    )
    target = tmp_path / "draft.json"

    draft_save(tree, target)
    loaded = draft_load(target, LocalEmailSettings)
    result = loaded.select_root_variant("slack")

    assert result.ok is True, result.errors
    assert loaded.schema_class is LocalSlackSettings
    assert loaded.variant is not None
    assert loaded.variant.selected_id == "slack"
    assert loaded.root.find("channel").value == "#ops"
    assert loaded.root.find("address") is None


def test_select_root_variant_rejects_type_errors_without_mutating() -> None:
    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=EmailSettings),
                VariantSpec(id="slack", model=TypeErrorSlackSettings),
            ]
        ),
        selected_id="email",
    )
    root_before = tree.root
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.select_root_variant("slack", {"channel": "bad"})

    assert result.ok is False
    assert result.errors == ("bad root variant channel",)
    assert tree.schema_class is EmailSettings
    assert tree.root is root_before
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_select_root_variant_rejects_default_factory_type_errors_without_mutating() -> None:
    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=EmailSettings),
                VariantSpec(id="slack", model=TypeErrorDefaultSlackSettings),
            ]
        ),
        selected_id="email",
    )
    root_before = tree.root
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.select_root_variant("slack")

    assert result.ok is False
    assert result.errors == ("root variant default exploded",)
    assert tree.schema_class is EmailSettings
    assert tree.root is root_before
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_select_root_variant_current_id_is_noop_without_seed() -> None:
    tree = build_variant_form_tree(_registry(), selected_id="email")
    assert tree.set_value("address", "edited@example.com").ok is True
    root_before = tree.root
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.select_root_variant("email")

    assert result.ok is True
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root is root_before
    assert tree.root.find("address").value == "edited@example.com"
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_select_root_variant_without_seed_argument_builds_default_skeleton() -> None:
    """Omitting ``seed`` entirely must not trigger full-model validation.

    Switching variants is a lightweight structural operation: the caller
    hasn't supplied any field values yet, so building a default-valued
    skeleton (deferring to per-field validation as the user fills the form)
    is correct — full ``model_validate({})`` is not. Regression test for a
    bug where the omitted-seed default silently degraded to ``seed={}``,
    which *is* a dict and therefore triggered full validation, making it
    impossible to switch to any variant with a required field.
    """
    registry = VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="port", model=RequiredPortSettings, label="Port"),
        ]
    )
    tree = build_variant_form_tree(registry, selected_id="email")

    result = tree.select_root_variant("port")

    assert result.ok is True, result.errors
    assert tree.schema_class is RequiredPortSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "port"
    assert tree.root.find("port") is not None
    assert tree.root.find("address") is None


def test_select_root_variant_rejects_unknown_id_without_mutating() -> None:
    tree = build_variant_form_tree(_registry(), selected_id="email")

    result = tree.select_root_variant("pager")

    assert result.ok is False
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"


def test_select_root_variant_rejects_unresolvable_model_without_mutating() -> None:
    tree = build_variant_form_tree(_registry(), selected_id="email")
    assert tree.variant is not None
    stale_option = tree.variant.options[1]
    stale_option.model_class = None
    stale_option.model_type_name = "missing.module.SlackSettings"

    try:
        result = tree.select_root_variant("slack")
    except Exception as exc:  # pragma: no cover - assertion explains failure
        pytest.fail(f"select_root_variant raised {exc!r}")

    assert result.ok is False
    assert any("missing.module.SlackSettings" in error for error in result.errors)
    assert tree.schema_class is EmailSettings
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("channel") is None
    assert tree.snapshots == []


def test_select_root_variant_rejects_invalid_seed_without_mutating() -> None:
    registry = VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="port", model=PortSettings, label="Port"),
        ]
    )
    tree = build_variant_form_tree(registry, selected_id="email")

    result = tree.select_root_variant("port", seed={"port": "not-an-int"})

    assert result.ok is False
    assert any("expected int" in error for error in result.errors)
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("port") is None
    assert tree.snapshots == []


def test_select_root_variant_rejects_falsy_invalid_seed_without_mutating() -> None:
    tree = build_variant_form_tree(_registry(), selected_id="email")

    result = tree.select_root_variant("slack", seed="")

    assert result.ok is False
    assert result.errors == ("expected dict/BaseModel for group seed, got str",)
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("channel") is None
    assert tree.snapshots == []


def test_select_root_variant_rejects_explicit_none_seed_argument_without_mutating() -> None:
    tree = build_variant_form_tree(_registry(), selected_id="email")

    result = tree.select_root_variant("slack", seed=None)

    assert result.ok is False
    assert result.errors == ("expected dict/BaseModel for group seed, got NoneType",)
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("channel") is None
    assert tree.snapshots == []


def test_select_root_variant_rejects_wrong_model_seed_without_mutating() -> None:
    tree = build_variant_form_tree(_registry(), selected_id="email")

    result = tree.select_root_variant("slack", seed=EmailSettings())

    assert result.ok is False
    assert result.errors == (
        "expected SlackSettings BaseModel for group seed, got EmailSettings",
    )
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("channel") is None
    assert tree.snapshots == []


def test_select_root_variant_rejects_explicit_none_seed_without_mutating() -> None:
    registry = VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="port", model=RequiredPortSettings, label="Port"),
        ]
    )
    tree = build_variant_form_tree(registry, selected_id="email")

    result = tree.select_root_variant("port", seed={"port": None})

    assert result.ok is False
    assert result.errors == ("port: value is required",)
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("port") is None
    assert tree.snapshots == []


def test_select_root_variant_rejects_extra_forbidden_seed_field_without_mutating() -> None:
    registry = VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="port", model=ForbidExtraPortSettings, label="Port"),
        ]
    )
    tree = build_variant_form_tree(registry, selected_id="email")

    result = tree.select_root_variant("port", seed={"port": 8443, "stale": True})

    assert result.ok is False
    assert any("extra seed field 'stale'" in error for error in result.errors)
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("port") is None
    assert tree.snapshots == []


def test_select_root_variant_ignores_inline_discriminator_seed_field() -> None:
    registry = VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="port", model=ForbidExtraPortSettings, label="Port"),
        ]
    )
    tree = build_variant_form_tree(
        registry,
        selected_id="email",
        discriminator="class_name",
        persistence="inline_discriminator",
    )

    result = tree.select_root_variant(
        "port",
        seed={"class_name": "port", "port": 8443},
    )

    assert result.ok is True
    assert tree.schema_class is ForbidExtraPortSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "port"
    assert tree.to_output_python() == {"class_name": "port", "port": 8443}


def test_select_root_variant_rejects_conflicting_inline_discriminator_seed() -> None:
    registry = VariantRegistry(
        [
            VariantSpec(id="email", model=EmailSettings, label="Email"),
            VariantSpec(id="port", model=PortSettings, label="Port"),
        ]
    )
    tree = build_variant_form_tree(
        registry,
        selected_id="email",
        discriminator="class_name",
        persistence="inline_discriminator",
    )

    result = tree.select_root_variant(
        "port",
        seed={"class_name": "email", "port": 8443},
    )

    assert result.ok is False
    assert result.errors == (
        "selected variant 'port' conflicts with inline discriminator "
        "'class_name' value 'email'",
    )
    assert tree.schema_class is EmailSettings
    assert tree.variant is not None
    assert tree.variant.selected_id == "email"
    assert tree.root.find("address") is not None
    assert tree.root.find("port") is None


def test_save_yaml_includes_inline_discriminator(tmp_path) -> None:
    tree = build_variant_form_tree(
        _registry(),
        selected_id="email",
        discriminator="class_name",
        persistence="inline_discriminator",
    )
    out = tmp_path / "settings.yaml"

    save_yaml(tree, out)

    text = out.read_text(encoding="utf-8")
    assert text.splitlines()[0] == "class_name: email"
    assert "address: ops@example.com" in text


def test_save_yaml_rejects_inline_discriminator_for_non_mapping_root_variant(
    tmp_path,
) -> None:
    class Tags(RootModel[list[str]]):
        pass

    registry = VariantRegistry([VariantSpec(id="tags", model=Tags)])
    tree = build_variant_form_tree(
        registry,
        selected_id="tags",
        discriminator="class_name",
        persistence="inline_discriminator",
    )
    out = tmp_path / "tags.yaml"

    with pytest.raises(ValueError, match="inline discriminator requires mapping output"):
        save_yaml(tree, out)

    assert not out.exists()


def test_inline_discriminator_rejects_model_output_key_collision() -> None:
    registry = VariantRegistry(
        [
            VariantSpec(id="colliding", model=CollidingDiscriminatorSettings),
            VariantSpec(id="slack", model=SlackSettings),
        ]
    )
    tree = build_variant_form_tree(
        registry,
        selected_id="colliding",
        discriminator="class_name",
        persistence="inline_discriminator",
    )

    with pytest.raises(ValueError, match="inline discriminator"):
        tree.to_output_python()
