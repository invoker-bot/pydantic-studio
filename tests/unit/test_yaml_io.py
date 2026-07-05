"""Tests for YAML I/O — load + save + round-trip + smart comments."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import (
    AliasChoices,
    AliasPath,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    SecretBytes,
    SecretStr,
    computed_field,
    model_validator,
)

from pydantic_studio import load_yaml
from pydantic_studio.tree.builder import build_form_tree
from tests.fixtures.schemas import Person, Server

if TYPE_CHECKING:
    from pathlib import Path


class TestLoadYaml:
    def test_load_basic_file(self, tmp_path: Path) -> None:
        src = tmp_path / "config.yaml"
        src.write_text(
            "name: prod\nport: 8080\ndebug: true\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Server)
        instance = tree.to_instance()
        assert instance.name == "prod"
        assert instance.port == 8080
        assert instance.debug is True

    def test_load_empty_file_yields_defaults(self, tmp_path: Path) -> None:
        src = tmp_path / "empty.yaml"
        src.write_text("", encoding="utf-8")
        tree = load_yaml(src, Server)
        instance = tree.to_instance()
        # All defaults applied.
        assert instance.name == "prod"
        assert instance.port == 8080
        assert instance.debug is False

    def test_load_non_mapping_top_level_raises_clear_error(
        self, tmp_path: Path
    ) -> None:
        for name, content in {
            "list": "- name\n- port\n",
            "scalar": "42\n",
        }.items():
            src = tmp_path / f"{name}.yaml"
            src.write_text(content, encoding="utf-8")

            with pytest.raises(ValueError, match="expected YAML mapping at top level"):
                load_yaml(src, Server)

    def test_load_top_level_root_model_list(self, tmp_path: Path) -> None:
        class Tags(RootModel[list[str]]):
            pass

        src = tmp_path / "tags.yaml"
        src.write_text("- alpha\n", encoding="utf-8")

        tree = load_yaml(src, Tags)

        assert tree.to_python() == ["alpha"]
        assert tree.to_instance() == Tags(["alpha"])

    def test_load_top_level_nullable_root_model_list_null(self, tmp_path: Path) -> None:
        class Tags(RootModel[list[str] | None]):
            pass

        src = tmp_path / "tags.yaml"
        src.write_text("null\n", encoding="utf-8")

        tree = load_yaml(src, Tags)

        assert tree.to_python() is None
        assert tree.to_instance() == Tags(None)

    def test_load_preserves_source_for_round_trip(self, tmp_path: Path) -> None:
        src = tmp_path / "config.yaml"
        src.write_text(
            "# top-level comment\nname: alpha  # inline comment\nport: 9090\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Server)
        # yaml_source must be a CommentedMap (or at least a dict containing the data).
        assert tree.yaml_source is not None
        assert tree.yaml_source.get("name") == "alpha"

    def test_load_unknown_field_warns_and_drops(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Unknown YAML fields warn to stderr and do not reach the FormTree."""
        src = tmp_path / "config.yaml"
        src.write_text(
            "name: prod\nport: 8080\nunknown_field: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Server)
        captured = capsys.readouterr()
        # FormTree only knows about schema fields.
        assert {f.name for f in tree.root.fields} == {"name", "port", "debug"}
        assert "dropping unknown YAML field(s) unknown_field" in captured.err

    def test_load_preserves_extra_allowed_fields(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class FlexibleConfig(BaseModel):
            model_config = ConfigDict(extra="allow")

            name: str = "prod"

        src = tmp_path / "flexible.yaml"
        src.write_text("name: prod\nfeature_flag: true\n", encoding="utf-8")

        tree = load_yaml(src, FlexibleConfig)
        captured = capsys.readouterr()

        assert tree.to_instance().model_extra == {"feature_flag": True}
        assert captured.err == ""

        save_yaml(tree, src)

        reloaded = load_yaml(src, FlexibleConfig)
        assert reloaded.to_instance().model_extra == {"feature_flag": True}

    def test_load_nested_unknown_field_warns_with_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        src = tmp_path / "person.yaml"
        src.write_text(
            "name: Ada\n"
            "address:\n"
            "  street: Example Road\n"
            "  city: London\n"
            "  obsolete_zip: SW1A\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Person)
        captured = capsys.readouterr()

        assert tree.to_instance().address.city == "London"
        assert "address.obsolete_zip" in captured.err

    def test_load_optional_nested_unknown_field_warns_with_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class OptionalInner(BaseModel):
            known: str = "ok"

        class OptionalOuter(BaseModel):
            inner: OptionalInner | None = None

        src = tmp_path / "optional-nested.yaml"
        src.write_text(
            "inner:\n"
            "  known: yes\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, OptionalOuter)
        captured = capsys.readouterr()

        assert tree.to_instance().inner == OptionalInner(known="yes")
        assert "inner.stale" in captured.err

    def test_load_list_item_unknown_field_warns_with_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Item(BaseModel):
            known: str = "ok"

        class ListConfig(BaseModel):
            items: list[Item] = Field(default_factory=list)

        src = tmp_path / "list-items.yaml"
        src.write_text(
            "items:\n"
            "  - known: yes\n"
            "    stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, ListConfig)
        captured = capsys.readouterr()

        assert tree.to_instance().items == [Item(known="yes")]
        assert "items.0.stale" in captured.err

    def test_load_mapping_item_unknown_field_warns_with_path(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Item(BaseModel):
            known: str = "ok"

        class MappingConfig(BaseModel):
            items: dict[str, Item] = Field(default_factory=dict)

        src = tmp_path / "mapping-items.yaml"
        src.write_text(
            "items:\n"
            "  primary:\n"
            "    known: yes\n"
            "    stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, MappingConfig)
        captured = capsys.readouterr()

        assert tree.to_instance().items == {"primary": Item(known="yes")}
        assert "items.primary.stale" in captured.err

    def test_load_union_model_unknown_field_warns_with_path(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        class Payload(BaseModel):
            known: str = "ok"

        class UnionConfig(BaseModel):
            value: str | Payload

        src = tmp_path / "union-model.yaml"
        src.write_text(
            "value:\n"
            "  known: yes\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, UnionConfig)
        captured = capsys.readouterr()

        assert tree.to_instance() == UnionConfig(value=Payload(known="yes"))
        assert "value.stale" in captured.err

    def test_load_nested_root_model_mapping_value_does_not_warn_as_unknown(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        class Tags(RootModel[dict[str, int]]):
            pass

        class Config(BaseModel):
            tags: Tags

        src = tmp_path / "root-model-mapping.yaml"
        src.write_text("tags:\n  alpha: 1\n", encoding="utf-8")

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        assert tree.to_instance() == Config(tags=Tags({"alpha": 1}))
        assert captured.err == ""

    def test_load_nested_root_model_alias_value_does_not_warn_as_unknown(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        class Inner(BaseModel):
            api_key: str = Field(alias="api-key")

        class AliasRoot(RootModel[Inner]):
            pass

        class Config(BaseModel):
            inner: AliasRoot

        src = tmp_path / "root-model-alias.yaml"
        src.write_text("inner:\n  api-key: rotated\n", encoding="utf-8")

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        expected = Config.model_validate(
            {"inner": AliasRoot(Inner.model_validate({"api-key": "rotated"}))}
        )
        assert tree.to_instance() == expected
        assert captured.err == ""

    def test_load_top_level_root_model_unknown_model_field_warns_with_path(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        class Inner(BaseModel):
            known: str = "ok"

        class Config(RootModel[Inner]):
            pass

        src = tmp_path / "root-model-unknown.yaml"
        src.write_text("known: yes\nstale: ignored\n", encoding="utf-8")

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        assert tree.to_instance() == Config(Inner(known="yes"))
        assert "dropping unknown YAML field(s) stale" in captured.err

    def test_load_alias_field_does_not_warn_as_unknown(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", alias="api-key")

        src = tmp_path / "alias.yaml"
        src.write_text("api-key: rotated\n", encoding="utf-8")

        tree = load_yaml(src, AliasConfig)
        captured = capsys.readouterr()

        assert tree.to_instance().api_key == "rotated"
        assert captured.err == ""

    def test_load_nested_alias_field_does_not_warn_as_unknown(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Inner(BaseModel):
            api_key: str = Field(default="secret", alias="api-key")

        class Outer(BaseModel):
            inner: Inner = Inner()

        src = tmp_path / "nested-alias.yaml"
        src.write_text("inner:\n  api-key: rotated\n", encoding="utf-8")

        tree = load_yaml(src, Outer)
        captured = capsys.readouterr()

        assert tree.to_instance().inner.api_key == "rotated"
        assert captured.err == ""

    def test_load_flat_validation_alias_fields_do_not_warn_as_unknown(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", validation_alias="api-key")
            token: str = Field(
                default="token",
                validation_alias=AliasChoices("token", "auth-token"),
            )

        src = tmp_path / "validation-alias.yaml"
        src.write_text("api-key: rotated\nauth-token: bearer\n", encoding="utf-8")

        tree = load_yaml(src, AliasConfig)
        captured = capsys.readouterr()

        instance = tree.to_instance()
        assert instance.api_key == "rotated"
        assert instance.token == "bearer"
        assert captured.err == ""

    def test_load_alias_path_fields_do_not_warn_as_unknown(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", validation_alias=AliasPath("auth", "api-key"))
            token: str = Field(
                default="token",
                validation_alias=AliasChoices("token", AliasPath("auth", "token")),
            )

        src = tmp_path / "alias-path.yaml"
        src.write_text("auth:\n  api-key: rotated\n  token: bearer\n", encoding="utf-8")

        tree = load_yaml(src, AliasConfig)
        captured = capsys.readouterr()

        instance = tree.to_instance()
        assert instance.api_key == "rotated"
        assert instance.token == "bearer"
        assert captured.err == ""

    def test_load_alias_path_warns_for_unknown_nested_sibling(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", validation_alias=AliasPath("auth", "api-key"))

        src = tmp_path / "alias-path-unknown.yaml"
        src.write_text("auth:\n  api-key: rotated\n  stale: ignored\n", encoding="utf-8")

        tree = load_yaml(src, AliasConfig)
        captured = capsys.readouterr()

        assert tree.to_instance().api_key == "rotated"
        assert "auth.stale" in captured.err
        assert "auth.api-key" not in captured.err

    def test_load_alias_path_shared_with_nested_field_warns_only_for_unknown_siblings(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class AuthConfig(BaseModel):
            token: str = "default-token"

        class AliasConfig(BaseModel):
            api_key: str = Field(
                default="secret",
                validation_alias=AliasPath("auth", "api-key"),
            )
            auth: AuthConfig = Field(default_factory=AuthConfig)

        src = tmp_path / "alias-path-with-nested-field.yaml"
        src.write_text(
            "auth:\n"
            "  api-key: rotated\n"
            "  token: bearer\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, AliasConfig)
        captured = capsys.readouterr()

        instance = tree.to_instance()
        assert instance.api_key == "rotated"
        assert instance.auth.token == "bearer"
        assert "auth.stale" in captured.err
        assert "auth.api-key" not in captured.err
        assert "auth.token" not in captured.err

    def test_load_alias_path_list_warns_for_unknown_nested_sibling(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class AliasConfig(BaseModel):
            api_key: str = Field(
                default="secret",
                validation_alias=AliasPath("auth", 0, "api-key"),
            )

        src = tmp_path / "alias-path-list.yaml"
        src.write_text(
            "auth:\n"
            "  - api-key: rotated\n"
            "    stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, AliasConfig)
        captured = capsys.readouterr()

        assert tree.to_instance().api_key == "rotated"
        assert "auth.0.stale" in captured.err
        assert "auth.0.api-key" not in captured.err

    def test_load_model_before_validator_consumed_key_does_not_warn_as_unknown(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
                    return {"tag": data["legacy_tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before.yaml"
        src.write_text("profile:\n  legacy_tag: raw\n", encoding="utf-8")

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        assert tree.to_instance().profile.tag == "raw"
        assert captured.err == ""

    def test_load_model_before_validator_still_warns_for_unconsumed_key(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
                    return {"tag": data["legacy_tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before-stale.yaml"
        src.write_text(
            "profile:\n"
            "  legacy_tag: raw\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        assert tree.to_instance().profile.tag == "raw"
        assert "profile.stale" in captured.err
        assert "profile.legacy_tag" not in captured.err

    def test_load_model_before_validator_consumed_dotted_key_does_not_warn(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy.tag" in data:
                    return {"tag": data["legacy.tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before-dotted.yaml"
        src.write_text(
            "profile:\n"
            "  legacy.tag: raw\n"
            "  stale.key: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        assert tree.to_instance().profile.tag == "raw"
        assert "profile.stale.key" in captured.err
        assert "profile.legacy.tag" not in captured.err

    def test_load_model_before_validator_consumed_default_value_does_not_warn(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
                    return {"tag": data["legacy_tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before-default.yaml"
        src.write_text(
            "profile:\n"
            "  legacy_tag: default\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        assert tree.to_instance().profile.tag == "default"
        assert "profile.stale" in captured.err
        assert "profile.legacy_tag" not in captured.err

    def test_load_model_before_validator_consumed_key_with_missing_required_field(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        class Profile(BaseModel):
            required: str
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
                    return {**data, "tag": data["legacy_tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before-partial.yaml"
        src.write_text(
            "profile:\n"
            "  legacy_tag: raw\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )

        tree = load_yaml(src, Config)
        captured = capsys.readouterr()

        assert tree.root.find("profile").find("tag").value == "raw"
        assert "profile.stale" in captured.err
        assert "profile.legacy_tag" not in captured.err

    def test_load_missing_file_raises(self, tmp_path: Path) -> None:
        src = tmp_path / "nonexistent.yaml"
        with pytest.raises(FileNotFoundError):
            load_yaml(src, Server)

    def test_load_malformed_yaml_raises(self, tmp_path: Path) -> None:
        from ruamel.yaml import YAMLError

        src = tmp_path / "bad.yaml"
        src.write_text(
            "name: prod\nport: [unclosed\n",
            encoding="utf-8",
        )
        with pytest.raises(YAMLError):
            load_yaml(src, Server)


class TestSaveYamlNewFile:
    """save_yaml when no source file exists — must auto-generate
    description comments from the schema."""

    def test_save_creates_file_with_values(self, tmp_path: Path) -> None:
        from pydantic_studio import save_yaml

        tree = build_form_tree(Server)
        out = tmp_path / "config.yaml"
        save_yaml(tree, out)
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        # Default values appear.
        assert "prod" in content
        assert "8080" in content

    def test_save_emits_description_comments(self, tmp_path: Path) -> None:
        from pydantic_studio import save_yaml

        tree = build_form_tree(Server)
        out = tmp_path / "config.yaml"
        save_yaml(tree, out)
        content = out.read_text(encoding="utf-8")
        # Each field's description should appear as a comment.
        assert "Service identifier" in content
        assert "Listening port" in content
        assert "Enable debug logging" in content

    def test_save_preserves_schema_field_order(self, tmp_path: Path) -> None:
        from pydantic_studio import save_yaml

        tree = build_form_tree(Server)
        out = tmp_path / "config.yaml"
        save_yaml(tree, out)
        content = out.read_text(encoding="utf-8")
        # Per spec §10.1 rule #1: schema definition order, not arbitrary.
        # Server defines name → port → debug.
        i_name = content.index("name:")
        i_port = content.index("port:")
        i_debug = content.index("debug:")
        assert i_name < i_port < i_debug

    def test_save_round_trip_load_back(self, tmp_path: Path) -> None:
        """Save a tree, reload it, confirm the FormTree state matches."""
        tree = build_form_tree(Server)
        tree.set_value("port", 9999)
        out = tmp_path / "config.yaml"
        from pydantic_studio import save_yaml

        save_yaml(tree, out)
        reloaded = load_yaml(out, Server)
        instance = reloaded.to_instance()
        assert instance.port == 9999
        assert instance.name == "prod"  # default unchanged

    def test_save_round_trips_top_level_root_model_list(self, tmp_path: Path) -> None:
        from ruamel.yaml import YAML

        from pydantic_studio import save_yaml

        class Tags(RootModel[list[str]]):
            root: list[str] = Field(default_factory=lambda: ["alpha"])

        out = tmp_path / "tags.yaml"

        save_yaml(build_form_tree(Tags), out)

        assert YAML(typ="safe").load(out.read_text(encoding="utf-8")) == ["alpha"]
        assert load_yaml(out, Tags).to_instance() == Tags(["alpha"])

    def test_save_top_level_root_model_sequence_unknown_item_field_warns(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from pydantic_studio import save_yaml

        class Item(BaseModel):
            known: str = "ok"

        class Items(RootModel[list[Item]]):
            root: list[Item] = Field(default_factory=lambda: [Item(known="yes")])

        out = tmp_path / "items.yaml"
        out.write_text("- known: old\n  stale: ignored\n", encoding="utf-8")

        save_yaml(build_form_tree(Items), out)
        captured = capsys.readouterr()

        content = out.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "known: yes" in content
        assert "dropping unknown YAML field(s) 0.stale" in captured.err

    def test_save_round_trips_binary_secret_bytes_as_hex(self, tmp_path: Path) -> None:
        from pydantic import SecretBytes
        from ruamel.yaml import YAML

        from pydantic_studio import save_yaml

        class SecretConfig(BaseModel):
            token: SecretBytes = SecretBytes(b"\xde\xad\xbe\xef")

        out = tmp_path / "binary-secrets.yaml"
        save_yaml(build_form_tree(SecretConfig), out)

        yaml = YAML(typ="safe")
        assert yaml.load(out.read_text(encoding="utf-8")) == {"token": "deadbeef"}
        assert load_yaml(out, SecretConfig).to_instance().token.get_secret_value() == (
            b"\xde\xad\xbe\xef"
        )

    def test_save_atomic_temp_rename(self, tmp_path: Path) -> None:
        """A failed write must not corrupt an existing file. We test the
        atomicity by writing twice and checking no .tmp leftovers."""
        from pydantic_studio import save_yaml

        tree = build_form_tree(Server)
        out = tmp_path / "config.yaml"
        save_yaml(tree, out)
        save_yaml(tree, out)
        # No temp files left behind.
        leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".tmp-")]
        assert leftovers == []

    def test_save_creates_parent_directory(self, tmp_path: Path) -> None:
        """Like draft_save, save_yaml should create parent dirs as needed."""
        from pydantic_studio import save_yaml

        tree = build_form_tree(Server)
        out = tmp_path / "nested" / "subdir" / "config.yaml"
        save_yaml(tree, out)
        assert out.exists()

    def test_save_uses_field_aliases(self, tmp_path: Path) -> None:
        from pydantic_studio import save_yaml

        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", alias="api-key")

        out = tmp_path / "alias.yaml"
        tree = build_form_tree(AliasConfig)
        result = tree.set_value("api_key", "rotated")
        assert result.ok is True

        save_yaml(tree, out)

        content = out.read_text(encoding="utf-8")
        assert "api-key: rotated" in content
        assert "api_key" not in content
        assert load_yaml(out, AliasConfig).to_instance().api_key == "rotated"

    def test_save_round_trips_non_utf8_bytes_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio import save_yaml

        class BytesConfig(BaseModel):
            blob: bytes = b""

        out = tmp_path / "bytes.yaml"
        tree = build_form_tree(BytesConfig)
        result = tree.set_value("blob", b"\xde\xad\xbe\xef")
        assert result.ok is True

        save_yaml(tree, out)

        assert load_yaml(out, BytesConfig).to_instance().blob == b"\xde\xad\xbe\xef"
        assert "blob: deadbeef" in out.read_text(encoding="utf-8")

    def test_save_round_trips_ascii_bytes_mapping_keys_as_hex(self, tmp_path: Path) -> None:
        from ruamel.yaml import YAML

        from pydantic_studio import save_yaml

        class BytesKeyConfig(BaseModel):
            values: dict[bytes, str] = {b"dead": "ascii bytes"}

        out = tmp_path / "bytes-key.yaml"
        save_yaml(build_form_tree(BytesKeyConfig), out)

        content = out.read_text(encoding="utf-8")
        assert YAML(typ="safe").load(content) == {
            "values": {"64656164": "ascii bytes"}
        }
        assert "dead: ascii bytes" not in content
        assert load_yaml(out, BytesKeyConfig).to_instance().values == {
            b"dead": "ascii bytes"
        }

    def test_save_round_trips_plain_secret_values(self, tmp_path: Path) -> None:
        from pydantic_studio import save_yaml

        class SecretConfig(BaseModel):
            api_key: SecretStr = SecretStr("change-me")
            token: SecretBytes = SecretBytes(b"token")

        out = tmp_path / "secrets.yaml"
        save_yaml(build_form_tree(SecretConfig), out)

        content = out.read_text(encoding="utf-8")
        assert "api_key: change-me" in content
        assert "token: 746f6b656e" in content
        reloaded = load_yaml(out, SecretConfig).to_instance()
        assert reloaded.api_key.get_secret_value() == "change-me"
        assert reloaded.token.get_secret_value() == b"token"

    def test_save_round_trips_top_level_secret_root_model_values(
        self,
        tmp_path: Path,
    ) -> None:
        from ruamel.yaml import YAML

        from pydantic_studio import save_yaml

        class SecretText(RootModel[SecretStr]):
            root: SecretStr = SecretStr("change-me")

        class SecretBlob(RootModel[SecretBytes]):
            root: SecretBytes = SecretBytes(b"\xde\xad\xbe\xef")

        text_out = tmp_path / "secret-text.yaml"
        blob_out = tmp_path / "secret-blob.yaml"

        save_yaml(build_form_tree(SecretText), text_out)
        save_yaml(build_form_tree(SecretBlob), blob_out)

        yaml = YAML(typ="safe")
        assert yaml.load(text_out.read_text(encoding="utf-8")) == "change-me"
        assert yaml.load(blob_out.read_text(encoding="utf-8")) == "deadbeef"
        assert load_yaml(text_out, SecretText).to_instance().root.get_secret_value() == (
            "change-me"
        )
        assert load_yaml(blob_out, SecretBlob).to_instance().root.get_secret_value() == (
            b"\xde\xad\xbe\xef"
        )

    def test_save_round_trips_plain_secret_mapping_keys(self, tmp_path: Path) -> None:
        from ruamel.yaml import YAML

        from pydantic_studio import save_yaml

        class SecretKeyConfig(BaseModel):
            values: dict[SecretStr, str] = {
                SecretStr("alpha"): "alpha value",
                SecretStr("beta"): "beta value",
            }

        out = tmp_path / "secret-keys.yaml"
        save_yaml(build_form_tree(SecretKeyConfig), out)

        assert YAML(typ="safe").load(out.read_text(encoding="utf-8")) == {
            "values": {
                "alpha": "alpha value",
                "beta": "beta value",
            }
        }
        reloaded = load_yaml(out, SecretKeyConfig).to_instance().values
        assert {
            key.get_secret_value(): value for key, value in reloaded.items()
        } == {
            "alpha": "alpha value",
            "beta": "beta value",
        }

    def test_save_omits_computed_fields(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from ruamel.yaml import YAML

        from pydantic_studio import save_yaml

        class ComputedConfig(BaseModel):
            value: int = 2

            @computed_field
            @property
            def doubled(self) -> int:
                return self.value * 2

        out = tmp_path / "computed.yaml"

        save_yaml(build_form_tree(ComputedConfig), out)
        reloaded = load_yaml(out, ComputedConfig)
        captured = capsys.readouterr()

        assert YAML(typ="safe").load(out.read_text(encoding="utf-8")) == {"value": 2}
        assert reloaded.to_instance().value == 2
        assert captured.err == ""


class TestSaveYamlPreservesComments:
    """When a source file or yaml_source exists, save_yaml must preserve
    user-edited comments on fields that still exist in the schema."""

    def test_user_comment_survives_round_trip(self, tmp_path: Path) -> None:
        from pydantic_studio import save_yaml

        # User-authored YAML with a custom comment.
        src = tmp_path / "config.yaml"
        src.write_text(
            "# my custom note about the service\n"
            "name: prod\n"
            "port: 8080\n"
            "debug: false\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Server)
        tree.set_value("port", 9090)
        save_yaml(tree, src)

        content = src.read_text(encoding="utf-8")
        # User comment must still appear.
        assert "my custom note about the service" in content
        # Updated value applied.
        assert "9090" in content
        assert "8080" not in content

    def test_unknown_field_warns_and_is_dropped_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Per spec §10.1 rule #4 — fields no longer in the schema get
        dropped on save with a stderr warning."""
        from pydantic_studio import save_yaml

        src = tmp_path / "config.yaml"
        src.write_text(
            "name: prod\n"
            "port: 8080\n"
            "obsolete_field: gone\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Server)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()
        content = src.read_text(encoding="utf-8")
        assert "obsolete_field" not in content
        assert "gone" not in content
        assert "dropping unknown YAML field(s) obsolete_field" in captured.err

    def test_nested_unknown_field_warns_and_is_dropped_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        src = tmp_path / "person.yaml"
        src.write_text(
            "name: Ada\n"
            "address:\n"
            "  street: Example Road\n"
            "  city: London\n"
            "  obsolete_zip: SW1A\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Person)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "obsolete_zip" not in content
        assert "address.obsolete_zip" in captured.err

    def test_model_before_validator_consumed_key_does_not_warn_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
                    return {"tag": data["legacy_tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before.yaml"
        src.write_text("profile:\n  legacy_tag: raw\n", encoding="utf-8")
        tree = load_yaml(src, Config)
        capsys.readouterr()

        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "legacy_tag" not in content
        assert "tag: raw" in content
        assert captured.err == ""

    def test_model_before_validator_save_still_warns_for_unconsumed_key(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
                    return {"tag": data["legacy_tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before-stale.yaml"
        src.write_text(
            "profile:\n"
            "  legacy_tag: raw\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Config)
        capsys.readouterr()

        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "legacy_tag" not in content
        assert "stale" not in content
        assert "tag: raw" in content
        assert "profile.stale" in captured.err
        assert "profile.legacy_tag" not in captured.err

    def test_model_before_validator_consumed_dotted_key_does_not_warn_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy.tag" in data:
                    return {"tag": data["legacy.tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before-dotted.yaml"
        src.write_text(
            "profile:\n"
            "  legacy.tag: raw\n"
            "  stale.key: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Config)
        capsys.readouterr()

        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "legacy.tag" not in content
        assert "stale.key" not in content
        assert "tag: raw" in content
        assert "profile.stale.key" in captured.err
        assert "profile.legacy.tag" not in captured.err

    def test_model_before_validator_consumed_default_value_does_not_warn_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class Profile(BaseModel):
            tag: str = "default"

            @model_validator(mode="before")
            @classmethod
            def accept_legacy_tag(cls, data: Any) -> Any:
                if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
                    return {"tag": data["legacy_tag"]}
                return data

        class Config(BaseModel):
            profile: Profile

        src = tmp_path / "model-before-default.yaml"
        src.write_text(
            "profile:\n"
            "  legacy_tag: default\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Config)
        capsys.readouterr()

        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "legacy_tag" not in content
        assert "stale" not in content
        assert "tag: default" in content
        assert "profile.stale" in captured.err
        assert "profile.legacy_tag" not in captured.err

    def test_nested_unknown_field_under_field_name_source_warns_when_alias_saved(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class Inner(BaseModel):
            known: str = Field(default="ok", alias="known-key")

        class Outer(BaseModel):
            inner: Inner = Field(default_factory=Inner, alias="inner-key")

        src = tmp_path / "aliased-nested.yaml"
        src.write_text(
            "inner:\n"
            "  known: yes\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Outer)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "inner.stale" in captured.err

    def test_optional_nested_unknown_field_warns_and_is_dropped_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class OptionalInner(BaseModel):
            known: str = "ok"

        class OptionalOuter(BaseModel):
            inner: OptionalInner | None = None

        src = tmp_path / "optional-nested.yaml"
        src.write_text(
            "inner:\n"
            "  known: yes\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, OptionalOuter)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "inner.stale" in captured.err

    def test_union_model_unknown_field_warns_and_is_dropped_on_save(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from pydantic_studio import save_yaml

        class Payload(BaseModel):
            known: str = "ok"

        class UnionConfig(BaseModel):
            value: str | Payload

        src = tmp_path / "union-model.yaml"
        src.write_text(
            "value:\n"
            "  known: yes\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, UnionConfig)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "value.stale" in captured.err

    def test_list_item_unknown_field_warns_and_is_dropped_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class Item(BaseModel):
            known: str = "ok"

        class ListConfig(BaseModel):
            items: list[Item] = Field(default_factory=list)

        src = tmp_path / "list-items.yaml"
        src.write_text(
            "items:\n"
            "  - known: yes\n"
            "    stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, ListConfig)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "items.0.stale" in captured.err

    def test_mapping_item_unknown_field_warns_and_is_dropped_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class Item(BaseModel):
            known: str = "ok"

        class MappingConfig(BaseModel):
            items: dict[str, Item] = Field(default_factory=dict)

        src = tmp_path / "mapping-items.yaml"
        src.write_text(
            "items:\n"
            "  primary:\n"
            "    known: yes\n"
            "    stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, MappingConfig)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "items.primary.stale" in captured.err

    def test_alias_path_unknown_sibling_warns_and_is_dropped_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", validation_alias=AliasPath("auth", "api-key"))

        src = tmp_path / "alias-path.yaml"
        src.write_text(
            "auth:\n"
            "  api-key: rotated\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, AliasConfig)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "auth.stale" in captured.err
        assert "auth.api-key" not in captured.err

    def test_alias_path_shared_with_nested_field_save_warns_only_for_unknown_siblings(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class AuthConfig(BaseModel):
            token: str = "default-token"

        class AliasConfig(BaseModel):
            api_key: str = Field(
                default="secret",
                validation_alias=AliasPath("auth", "api-key"),
            )
            auth: AuthConfig = Field(default_factory=AuthConfig)

        src = tmp_path / "alias-path-with-nested-field.yaml"
        src.write_text(
            "auth:\n"
            "  api-key: rotated\n"
            "  token: bearer\n"
            "  stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, AliasConfig)
        capsys.readouterr()

        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "api_key: rotated" in content
        assert "token: bearer" in content
        assert "stale" not in content
        assert "auth.stale" in captured.err
        assert "auth.api-key" not in captured.err
        assert "auth.token" not in captured.err

    def test_alias_path_list_unknown_sibling_warns_and_is_dropped_on_save(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pydantic_studio import save_yaml

        class AliasConfig(BaseModel):
            api_key: str = Field(
                default="secret",
                validation_alias=AliasPath("auth", 0, "api-key"),
            )

        src = tmp_path / "alias-path-list.yaml"
        src.write_text(
            "auth:\n"
            "  - api-key: rotated\n"
            "    stale: ignored\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, AliasConfig)
        capsys.readouterr()
        save_yaml(tree, src)
        captured = capsys.readouterr()

        content = src.read_text(encoding="utf-8")
        assert "stale" not in content
        assert "auth.0.stale" in captured.err
        assert "auth.0.api-key" not in captured.err

    def test_save_to_existing_file_without_load(self, tmp_path: Path) -> None:
        """If the user calls save_yaml with a tree that was NOT loaded from
        the target path but the path already exists, comments from the file
        should still be preserved (re-load on save semantics)."""
        from pydantic_studio import save_yaml

        # Pre-existing file with a comment.
        src = tmp_path / "config.yaml"
        src.write_text(
            "# pre-existing comment\n"
            "name: alpha\n"
            "port: 7777\n",
            encoding="utf-8",
        )

        # Build a fresh tree (NOT loaded from the file).
        tree = build_form_tree(Server)
        tree.set_value("port", 9090)
        save_yaml(tree, src)

        content = src.read_text(encoding="utf-8")
        assert "pre-existing comment" in content
        assert "9090" in content

    def test_inline_comment_preserved(self, tmp_path: Path) -> None:
        """Inline (end-of-line) comments must also survive."""
        from pydantic_studio import save_yaml

        src = tmp_path / "config.yaml"
        src.write_text(
            "name: prod  # production deployment\n"
            "port: 8080  # standard HTTP\n"
            "debug: false\n",
            encoding="utf-8",
        )
        tree = load_yaml(src, Server)
        tree.set_value("port", 9090)
        save_yaml(tree, src)

        content = src.read_text(encoding="utf-8")
        assert "production deployment" in content
        assert "standard HTTP" in content


class TestSaveYamlEnumBearing:
    """Regression: save_yaml on schemas with Enum fields."""

    def test_save_yaml_with_enum_field(self, tmp_path: Path) -> None:
        from enum import Enum

        from pydantic_studio import build_form_tree, save_yaml

        class Color(Enum):
            RED = "red"
            BLUE = "blue"

        class M(BaseModel):
            favorite: Color = Color.RED

        out = tmp_path / "out.yaml"
        tree = build_form_tree(M)
        save_yaml(tree, out)
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        assert "red" in content
