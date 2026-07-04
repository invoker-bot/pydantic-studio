from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

import pytest
from pydantic import AliasChoices, AliasPath, BaseModel, ConfigDict, Field

from pydantic_studio.exceptions import ValidationFailedError
from pydantic_studio.tree.builder import build_form_tree
from tests.fixtures.schemas import Person, Simple

if TYPE_CHECKING:
    from pathlib import Path


def test_to_instance_simple_full_population():
    tree = build_form_tree(Simple)
    tree.set_value("name", "alice")
    tree.set_value("age", 30)
    tree.set_value("height", 1.75)
    tree.set_value("enabled", False)
    tree.set_value("balance", Decimal("12.50"))
    inst = tree.to_instance()
    assert isinstance(inst, Simple)
    assert inst.name == "alice"
    assert inst.age == 30
    assert inst.height == 1.75
    assert inst.enabled is False
    assert inst.balance == Decimal("12.50")


def test_to_instance_uses_defaults_for_omitted_fields():
    tree = build_form_tree(Simple)
    tree.set_value("name", "alice")
    inst = tree.to_instance()
    assert inst.name == "alice"
    assert inst.age == 0  # schema default
    assert inst.enabled is True


def test_to_instance_raises_on_required_missing():
    tree = build_form_tree(Simple)  # 'name' has no default → required
    with pytest.raises(ValidationFailedError) as exc_info:
        tree.to_instance()
    assert any("name" in e for e in exc_info.value.errors)


def test_to_instance_round_trip_with_nested_model():
    tree = build_form_tree(Person)
    tree.set_value("name", "alice")
    tree.set_value("address.street", "1 Main St")
    tree.set_value("address.city", "Springfield")
    inst = tree.to_instance()
    assert isinstance(inst, Person)
    assert inst.address.street == "1 Main St"


def test_to_instance_load_then_edit_then_save_round_trip():
    """The flagship round-trip: load existing dict → edit → emit identical dict modulo edits."""
    initial = {
        "name": "alice",
        "age": 30,
        "height": 1.7,
        "enabled": True,
        "balance": Decimal("0.00"),
    }
    tree = build_form_tree(Simple, existing=initial)
    tree.set_value("age", 31)
    inst = tree.to_instance()
    assert inst.model_dump() == {**initial, "age": 31}


def test_to_instance_preserves_alias_field_edits():
    class AliasConfig(BaseModel):
        api_key: str = Field(default="secret", alias="api-key")

    tree = build_form_tree(AliasConfig)
    result = tree.set_value("api_key", "rotated")

    assert result.ok is True
    assert tree.to_instance().api_key == "rotated"


def test_to_instance_preserves_alias_path_value_inside_sibling_field():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"auth": {"port": "15432"}}},
    )

    instance = tree.to_instance()

    assert instance.profile.auth == {"port": 15432}
    assert instance.profile.port == 15432


def test_set_value_syncs_alias_path_value_inside_sibling_field():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"auth": {"port": "15432"}}},
    )

    result = tree.set_value("profile.port", 25432)

    assert result.ok is True
    profile = tree.root.find("profile")
    auth = profile.find("auth")
    assert [(key.value, value.value) for key, value in auth.entries] == [
        ("port", 25432)
    ]
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 25432}
    assert instance.profile.port == 25432


def test_set_value_syncs_sibling_field_back_to_alias_path_value():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"auth": {"port": "15432"}}},
    )

    result = tree.set_value("profile.auth.0", 25432)

    assert result.ok is True
    profile = tree.root.find("profile")
    assert profile.find("port").value == 25432
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 25432}
    assert instance.profile.port == 25432


def test_set_value_syncs_mapping_replacement_into_alias_path_sibling():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(AppConfig, existing={"profile": {"auth": {}}})

    result = tree.set_value("profile.auth", {"port": 25432})

    assert result.ok is True
    profile = tree.root.find("profile")
    assert profile.find("port").value == 25432
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 25432}
    assert instance.profile.port == 25432


def test_add_entry_syncs_alias_path_value_into_sibling_field():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(AppConfig, existing={"profile": {"auth": {}}})

    result = tree.add_entry("profile.auth", "port", 25432)

    assert result.ok is True
    profile = tree.root.find("profile")
    assert profile.find("port").value == 25432
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 25432}
    assert instance.profile.port == 25432


def test_set_value_syncs_sequence_replacement_into_alias_path_sibling():
    class PortsConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ports: list[int] = Field(default_factory=list)
        first: int = Field(validation_alias=AliasPath("ports", 0))

    tree = build_form_tree(PortsConfig, existing={"ports": []})

    result = tree.set_value("ports", [25432])

    assert result.ok is True
    assert tree.root.find("first").value == 25432
    instance = tree.to_instance()
    assert instance.ports == [25432]
    assert instance.first == 25432


def test_add_item_syncs_alias_path_value_into_sibling_field():
    class PortsConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ports: list[int] = Field(default_factory=list)
        first: int = Field(validation_alias=AliasPath("ports", 0))

    tree = build_form_tree(PortsConfig, existing={"ports": []})

    result = tree.add_item("ports", 25432)

    assert result.ok is True
    assert tree.root.find("first").value == 25432
    instance = tree.to_instance()
    assert instance.ports == [25432]
    assert instance.first == 25432


def test_set_value_syncs_group_replacement_into_alias_path_sibling():
    class AuthConfig(BaseModel):
        port: int | None = None

    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: AuthConfig = Field(default_factory=AuthConfig)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    tree = build_form_tree(PortConfig, existing={"auth": {}})

    result = tree.set_value("auth", {"port": 25432})

    assert result.ok is True
    assert tree.root.find("port").value == 25432
    instance = tree.to_instance()
    assert instance.auth.port == 25432
    assert instance.port == 25432


def test_sequence_structure_rejects_required_alias_path_removal_without_mutating():
    class PortsConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        ports: list[int] = Field(default_factory=list)
        first: int = Field(validation_alias=AliasPath("ports", 0))

    tree = build_form_tree(PortsConfig, existing={"ports": ["15432"]})
    ports = tree.root.find("ports")
    items_before = list(ports.items)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.set_value("ports", [])

    assert result.ok is False
    assert result.errors == ("value is required",)
    ports = tree.root.find("ports")
    assert ports.items == items_before
    assert ports.to_python() == [15432]
    assert tree.root.find("first").value == 15432
    assert tree.to_instance().first == 15432
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_group_structure_rejects_required_alias_path_removal_without_mutating():
    class AuthConfig(BaseModel):
        port: int | None = None

    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: AuthConfig = Field(default_factory=AuthConfig)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    tree = build_form_tree(PortConfig, existing={"auth": {"port": "15432"}})
    auth = tree.root.find("auth")
    fields_before = list(auth.fields)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = tree.set_value("auth", {})

    assert result.ok is False
    assert result.errors == ("value is required",)
    auth = tree.root.find("auth")
    assert auth.fields == fields_before
    assert auth.to_python() == {"port": 15432}
    assert tree.root.find("port").value == 15432
    assert tree.to_instance().port == 15432
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


@pytest.mark.parametrize(
    "operation",
    [
        lambda tree: tree.set_value("profile.auth", {"db_port": 25432}),
        lambda tree: tree.rename_key("profile.auth", 0, "db_port"),
        lambda tree: tree.remove_entry("profile.auth", 0),
    ],
)
def test_mapping_structure_rejects_required_alias_path_removal_without_mutating(
    operation,
):
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(validation_alias=AliasPath("auth", "port"))

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"auth": {"port": "15432"}}},
    )
    profile = tree.root.find("profile")
    auth = profile.find("auth")
    entries_before = list(auth.entries)
    snapshots_before = list(tree.snapshots)
    cursor_before = tree.cursor

    result = operation(tree)

    assert result.ok is False
    assert result.errors == ("value is required",)
    profile = tree.root.find("profile")
    auth = profile.find("auth")
    assert auth.entries == entries_before
    assert [(key.value, value.value) for key, value in auth.entries] == [
        ("port", 15432)
    ]
    assert profile.find("port").value == 15432
    assert tree.to_instance().profile.port == 15432
    assert tree.snapshots == snapshots_before
    assert tree.cursor == cursor_before


def test_set_value_syncs_alias_choices_path_value_into_sibling_field():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(
            validation_alias=AliasChoices("port", AliasPath("auth", "port")),
        )

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"auth": {"port": "15432"}}},
    )

    result = tree.set_value("profile.auth.0", 25432)

    assert result.ok is True
    profile = tree.root.find("profile")
    assert profile.find("port").value == 25432
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 25432}
    assert instance.profile.port == 25432


def test_set_value_syncs_alias_choices_field_back_to_existing_path_value():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(
            validation_alias=AliasChoices("port", AliasPath("auth", "port")),
        )

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"auth": {"port": "15432"}}},
    )

    result = tree.set_value("profile.port", 25432)

    assert result.ok is True
    profile = tree.root.find("profile")
    auth = profile.find("auth")
    assert [(key.value, value.value) for key, value in auth.entries] == [
        ("port", 25432)
    ]
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 25432}
    assert instance.profile.port == 25432


def test_alias_choices_preserves_canonical_field_when_editing_existing_fallback_path():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(
            validation_alias=AliasChoices("port", AliasPath("auth", "port")),
        )

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"port": "80", "auth": {"port": "15432"}}},
    )

    result = tree.set_value("profile.auth.0", 25432)

    assert result.ok is True
    profile = tree.root.find("profile")
    assert profile.find("port").value == 80
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 25432}
    assert instance.profile.port == 80


def test_alias_choices_preserves_existing_fallback_path_when_editing_canonical_field():
    class PortConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")

        auth: dict[str, int] = Field(default_factory=dict)
        port: int = Field(
            validation_alias=AliasChoices("port", AliasPath("auth", "port")),
        )

    class AppConfig(BaseModel):
        profile: PortConfig

    tree = build_form_tree(
        AppConfig,
        existing={"profile": {"port": "80", "auth": {"port": "15432"}}},
    )

    result = tree.set_value("profile.port", 25432)

    assert result.ok is True
    profile = tree.root.find("profile")
    auth = profile.find("auth")
    assert [(key.value, value.value) for key, value in auth.entries] == [
        ("port", 15432)
    ]
    instance = tree.to_instance()
    assert instance.profile.auth == {"port": 15432}
    assert instance.profile.port == 25432


def test_saved_serialization_aliases_reload_across_formats(tmp_path: Path) -> None:
    from pydantic_studio import load_config, save_config

    class AliasConfig(BaseModel):
        api_key: str = Field(
            default="secret",
            alias="api-key",
            serialization_alias="apiKey",
        )

    tree = build_form_tree(AliasConfig)
    result = tree.set_value("api_key", "rotated")
    assert result.ok is True

    for suffix in ("yaml", "toml", "json"):
        path = tmp_path / f"config.{suffix}"
        save_config(tree, path)

        assert "apiKey" in path.read_text(encoding="utf-8")
        assert load_config(path, AliasConfig).to_instance().api_key == "rotated"


def test_load_config_prefers_alias_over_field_name_across_formats(
    tmp_path: Path,
) -> None:
    from pydantic_studio import load_config

    class AliasConfig(BaseModel):
        model_config = ConfigDict(populate_by_name=True)

        api_key: str = Field(default="secret", alias="api-key")

    contents = {
        "yaml": 'api_key: field-name\napi-key: alias\n',
        "toml": 'api_key = "field-name"\napi-key = "alias"\n',
        "json": '{"api_key": "field-name", "api-key": "alias"}\n',
    }

    for suffix, content in contents.items():
        path = tmp_path / f"config.{suffix}"
        path.write_text(content, encoding="utf-8")

        loaded = load_config(path, AliasConfig)

        assert loaded.to_instance().api_key == "alias"
