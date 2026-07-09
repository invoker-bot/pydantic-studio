"""Tests for TOML I/O — load + save."""

from __future__ import annotations

import stat
import tomllib
from typing import TYPE_CHECKING, Any, Literal

import pytest
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    SecretBytes,
    SecretStr,
    computed_field,
)

from pydantic_studio import build_form_tree
from tests.fixtures.schemas import Server

if TYPE_CHECKING:
    from pathlib import Path


class TestLoadToml:
    def test_load_basic_file(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml

        src = tmp_path / "config.toml"
        src.write_text(
            'name = "prod"\n'
            "port = 8080\n"
            "debug = true\n",
            encoding="utf-8",
        )
        tree = load_toml(src, Server)
        instance = tree.to_instance()
        assert instance.name == "prod"
        assert instance.port == 8080
        assert instance.debug is True

    def test_load_empty_file_yields_defaults(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml

        src = tmp_path / "empty.toml"
        src.write_text("", encoding="utf-8")
        tree = load_toml(src, Server)
        instance = tree.to_instance()
        assert instance.name == "prod"

    def test_load_unknown_field_dropped(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml

        src = tmp_path / "config.toml"
        src.write_text(
            'name = "prod"\n'
            "port = 8080\n"
            'unknown_field = "ignored"\n',
            encoding="utf-8",
        )
        tree = load_toml(src, Server)
        assert {f.name for f in tree.root.fields} == {"name", "port", "debug"}

    def test_load_preserves_extra_allowed_fields(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class FlexibleConfig(BaseModel):
            model_config = ConfigDict(extra="allow")

            name: str = "prod"

        src = tmp_path / "flexible.toml"
        src.write_text(
            'name = "prod"\nfeature_flag = true\n',
            encoding="utf-8",
        )

        tree = load_toml(src, FlexibleConfig)

        assert tree.to_instance().model_extra == {"feature_flag": True}

        save_toml(tree, src)

        reloaded = load_toml(src, FlexibleConfig)
        assert reloaded.to_instance().model_extra == {"feature_flag": True}

    def test_load_missing_file_raises(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml

        with pytest.raises(FileNotFoundError):
            load_toml(tmp_path / "nope.toml", Server)


class TestSaveToml:
    def test_save_uses_field_aliases(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", alias="api-key")

        out = tmp_path / "alias.toml"
        tree = build_form_tree(AliasConfig)
        result = tree.set_value("api_key", "rotated")
        assert result.ok is True

        save_toml(tree, out)

        content = out.read_text(encoding="utf-8")
        assert "api-key" in content
        assert "api_key" not in content
        assert "rotated" in content
        assert load_toml(out, AliasConfig).to_instance().api_key == "rotated"

    def test_save_creates_file_with_values(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import save_toml

        out = tmp_path / "out.toml"
        tree = build_form_tree(Server)
        save_toml(tree, out)
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        assert "prod" in content
        assert "8080" in content

    def test_save_round_trip(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        tree = build_form_tree(Server)
        tree.set_value("port", 9090)
        out = tmp_path / "out.toml"
        save_toml(tree, out)
        reloaded = load_toml(out, Server)
        instance = reloaded.to_instance()
        assert instance.port == 9090

    def test_save_round_trips_non_utf8_bytes_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class BytesConfig(BaseModel):
            blob: bytes = b""

        out = tmp_path / "bytes.toml"
        tree = build_form_tree(BytesConfig)
        result = tree.set_value("blob", b"\xde\xad\xbe\xef")
        assert result.ok is True

        save_toml(tree, out)

        assert 'blob = "deadbeef"' in out.read_text(encoding="utf-8")
        assert load_toml(out, BytesConfig).to_instance().blob == b"\xde\xad\xbe\xef"

    def test_save_round_trips_ascii_bytes_mapping_keys_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class BytesKeyConfig(BaseModel):
            values: dict[bytes, str] = {b"dead": "ascii bytes"}

        out = tmp_path / "bytes-key.toml"
        save_toml(build_form_tree(BytesKeyConfig), out)

        content = out.read_text(encoding="utf-8")
        assert '64656164 = "ascii bytes"' in content
        assert 'dead = "ascii bytes"' not in content
        assert load_toml(out, BytesKeyConfig).to_instance().values == {
            b"dead": "ascii bytes"
        }

    def test_save_round_trips_plain_secret_values(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class SecretConfig(BaseModel):
            api_key: SecretStr = SecretStr("change-me")
            token: SecretBytes = SecretBytes(b"token")

        out = tmp_path / "secrets.toml"
        save_toml(build_form_tree(SecretConfig), out)

        content = out.read_text(encoding="utf-8")
        assert 'api_key = "change-me"' in content
        assert 'token = "746f6b656e"' in content
        reloaded = load_toml(out, SecretConfig).to_instance()
        assert reloaded.api_key.get_secret_value() == "change-me"
        assert reloaded.token.get_secret_value() == b"token"

    def test_save_round_trips_plain_secret_mapping_keys(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class SecretKeyConfig(BaseModel):
            values: dict[SecretStr, str] = {
                SecretStr("alpha"): "alpha value",
                SecretStr("beta"): "beta value",
            }

        out = tmp_path / "secret-keys.toml"
        save_toml(build_form_tree(SecretKeyConfig), out)

        assert tomllib.loads(out.read_text(encoding="utf-8")) == {
            "values": {
                "alpha": "alpha value",
                "beta": "beta value",
            }
        }
        reloaded = load_toml(out, SecretKeyConfig).to_instance().values
        assert {
            key.get_secret_value(): value for key, value in reloaded.items()
        } == {
            "alpha": "alpha value",
            "beta": "beta value",
        }

    def test_save_round_trips_binary_secret_bytes_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class SecretConfig(BaseModel):
            token: SecretBytes = SecretBytes(b"\xde\xad\xbe\xef")

        out = tmp_path / "binary-secrets.toml"
        save_toml(build_form_tree(SecretConfig), out)

        assert 'token = "deadbeef"' in out.read_text(encoding="utf-8")
        assert load_toml(out, SecretConfig).to_instance().token.get_secret_value() == (
            b"\xde\xad\xbe\xef"
        )

    def test_save_omits_computed_fields(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class ComputedConfig(BaseModel):
            value: int = 2

            @computed_field
            @property
            def doubled(self) -> int:
                return self.value * 2

        out = tmp_path / "computed.toml"

        save_toml(build_form_tree(ComputedConfig), out)

        assert tomllib.loads(out.read_text(encoding="utf-8")) == {"value": 2}
        assert load_toml(out, ComputedConfig).to_instance().value == 2

    def test_save_emits_description_comments(self, tmp_path: Path) -> None:
        from pydantic_studio.io.toml import save_toml

        out = tmp_path / "out.toml"
        tree = build_form_tree(Server)
        save_toml(tree, out)
        content = out.read_text(encoding="utf-8")
        assert "Service identifier" in content
        assert "Listening port" in content

    def test_save_omits_none_with_required_serialization_alias_sibling(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class AliasConfig(BaseModel):
            required_value: int = Field(serialization_alias="wire")
            optional: int | None = None

        out = tmp_path / "serialization-alias.toml"
        tree = build_form_tree(AliasConfig, existing={"required_value": 7})

        save_toml(tree, out)

        assert tomllib.loads(out.read_text(encoding="utf-8")) == {"wire": 7}
        assert load_toml(out, AliasConfig).to_instance() == AliasConfig(required_value=7)

    def test_save_rejects_none_sequence_item_without_touching_target(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class Config(BaseModel):
            values: list[int | None]

        out = tmp_path / "values.toml"
        out.write_text("original = true\n", encoding="utf-8")
        out.chmod(0o640)
        tree = build_form_tree(Config, existing={"values": [1, None, 2]})

        with pytest.raises(ValueError, match=r"explicit null at values\.1"):
            save_toml(tree, out)

        assert out.read_text(encoding="utf-8") == "original = true\n"
        assert stat.S_IMODE(out.stat().st_mode) == 0o640

    def test_save_rejects_explicit_none_even_when_schema_default_is_none(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class OptionalNone(BaseModel):
            value: int | None = None

        out = tmp_path / "explicit-none.toml"
        tree = build_form_tree(OptionalNone, existing={"value": None})

        with pytest.raises(ValueError, match="explicit null at value"):
            save_toml(tree, out)

        assert not out.exists()

    def test_save_rejects_explicit_none_when_omission_changes_model_validator_output(
        self, tmp_path: Path
    ) -> None:
        from pydantic import model_validator

        from pydantic_studio.io.toml import save_toml

        class PresenceSensitive(BaseModel):
            value: int | None = None

            @model_validator(mode="before")
            @classmethod
            def distinguish_missing(cls, data):
                if isinstance(data, dict) and "value" not in data:
                    return {**data, "value": 1}
                return data

        out = tmp_path / "presence.toml"
        tree = build_form_tree(PresenceSensitive, existing={"value": None})

        with pytest.raises(ValueError, match="explicit null at value"):
            save_toml(tree, out)

        assert not out.exists()

    def test_save_rejects_explicit_none_that_would_reload_as_non_none_default(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class OptionalDefault(BaseModel):
            name: str | None = "default"

        out = tmp_path / "explicit-null.toml"
        tree = build_form_tree(OptionalDefault, existing={"name": None})

        with pytest.raises(ValueError, match="cannot represent explicit null at name"):
            save_toml(tree, out)

        assert not out.exists()

    def test_save_rejects_nested_explicit_none_that_would_reload_as_non_none_default(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class Inner(BaseModel):
            name: str | None = "default"

        class Outer(BaseModel):
            inner: Inner = Field(default_factory=Inner)

        out = tmp_path / "nested-explicit-null.toml"
        tree = build_form_tree(Outer, existing={"inner": {"name": None}})

        with pytest.raises(ValueError, match=r"cannot represent explicit null at inner\.name"):
            save_toml(tree, out)

        assert not out.exists()

    def test_save_rejects_model_list_explicit_none_that_would_reload_as_default(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class Item(BaseModel):
            name: str | None = "default"

        class ListHost(BaseModel):
            items: list[Item] = Field(default_factory=list)

        out = tmp_path / "list-explicit-null.toml"
        tree = build_form_tree(ListHost, existing={"items": [{"name": None}]})

        with pytest.raises(ValueError, match=r"cannot represent explicit null at items\.0\.name"):
            save_toml(tree, out)

        assert not out.exists()

    def test_save_rejects_model_mapping_explicit_none_that_would_reload_as_default(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class Item(BaseModel):
            name: str | None = "default"

        class MappingHost(BaseModel):
            items: dict[str, Item] = Field(default_factory=dict)

        out = tmp_path / "mapping-explicit-null.toml"
        tree = build_form_tree(MappingHost, existing={"items": {"one": {"name": None}}})

        with pytest.raises(ValueError, match=r"cannot represent explicit null at items\.one\.name"):
            save_toml(tree, out)

        assert not out.exists()

    def test_save_rejects_mapping_list_model_explicit_none_that_reloads_as_default(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class Item(BaseModel):
            name: str | None = "default"

        class MappingListHost(BaseModel):
            values: dict[str, list[Item]] = Field(
                default_factory=lambda: {"group": [Item(name=None)]},
            )

        out = tmp_path / "mapping-list-explicit-null.toml"

        with pytest.raises(
            ValueError,
            match=r"cannot represent explicit null at values\.group\.0\.name",
        ):
            save_toml(build_form_tree(MappingListHost), out)

        assert not out.exists()

    def test_save_rejects_none_mapping_keys_and_values_before_creating_temp_file(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import pydantic_studio.io.toml as toml_io

        class MappingHost(BaseModel):
            values: dict[str | None, int | None]

        class AnyHost(BaseModel):
            payload: Any

        class ExtraHost(BaseModel):
            model_config = ConfigDict(extra="allow")

            value: int

        original = b"original = true\n"
        monkeypatch.setattr(
            toml_io.tempfile,
            "mkstemp",
            lambda *_args, **_kwargs: pytest.fail("temporary file was created"),
        )

        for filename, schema, existing, path in (
            (
                "mapping-null-key.toml",
                MappingHost,
                {"values": {None: 1}},
                "values.None",
            ),
            (
                "mapping-null-value.toml",
                MappingHost,
                {"values": {"one": None}},
                "values.one",
            ),
            (
                "any-mapping-null-key.toml",
                AnyHost,
                {"payload": {None: 1}},
                "payload.None",
            ),
            (
                "extra-mapping-null-key.toml",
                ExtraHost,
                {"value": 1, "extra_payload": {None: 1}},
                "extra_payload.None",
            ),
        ):
            out = tmp_path / filename
            out.write_bytes(original)
            out.chmod(0o640)
            tree = build_form_tree(schema, existing=existing)

            with pytest.raises(ValueError, match=rf"explicit null at {path}"):
                toml_io.save_toml(tree, out)

            assert out.read_bytes() == original
            assert stat.S_IMODE(out.stat().st_mode) == 0o640

    def test_save_rejects_root_model_mapping_explicit_none_that_reloads_as_default(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class Item(BaseModel):
            name: str | None = "default"

        class RootItems(RootModel[dict[str, Item]]):
            root: dict[str, Item]

        out = tmp_path / "root-model-mapping-explicit-null.toml"
        tree = build_form_tree(RootItems, existing={"one": {"name": None}})

        with pytest.raises(ValueError, match=r"cannot represent explicit null at one\.name"):
            save_toml(tree, out)

        assert not out.exists()

    def test_save_omits_none_values_inside_optional_nested_model(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class OptionalInner(BaseModel):
            enabled: bool = True
            note: str | None = None

        class OptionalOuter(BaseModel):
            inner: OptionalInner | None = Field(default_factory=OptionalInner)

        out = tmp_path / "optional-nested.toml"
        tree = build_form_tree(OptionalOuter)

        save_toml(tree, out)

        content = out.read_text(encoding="utf-8")
        assert "enabled = true" in content
        assert "note" not in content
        assert load_toml(out, OptionalOuter).to_instance().inner == OptionalInner()

    def test_save_omits_none_values_inside_model_list_items(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class Item(BaseModel):
            enabled: bool = True
            note: str | None = None

        class ListHost(BaseModel):
            items: list[Item] = Field(default_factory=lambda: [Item()])

        out = tmp_path / "model-list.toml"
        tree = build_form_tree(ListHost)

        save_toml(tree, out)

        content = out.read_text(encoding="utf-8")
        assert "enabled = true" in content
        assert "note" not in content
        assert load_toml(out, ListHost).to_instance().items == [Item()]

    def test_save_omits_none_values_inside_model_mapping_items_in_lists(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class Item(BaseModel):
            enabled: bool = True
            note: str | None = None

        class ListHost(BaseModel):
            values: list[dict[str, Item]] = Field(
                default_factory=lambda: [{"one": Item()}],
            )

        out = tmp_path / "model-map-list.toml"
        tree = build_form_tree(ListHost)

        save_toml(tree, out)

        content = out.read_text(encoding="utf-8")
        assert "enabled = true" in content
        assert "note" not in content
        assert load_toml(out, ListHost).to_instance().values == [{"one": Item()}]

    def test_save_omits_none_values_inside_union_model_list_items(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class VariantA(BaseModel):
            kind: Literal["a"] = "a"
            note: str | None = None

        class VariantB(BaseModel):
            kind: Literal["b"] = "b"
            note: str | None = None

        class ListHost(BaseModel):
            items: list[VariantA | VariantB] = Field(default_factory=lambda: [VariantA()])

        out = tmp_path / "union-model-list.toml"
        tree = build_form_tree(ListHost)

        save_toml(tree, out)

        content = out.read_text(encoding="utf-8")
        assert 'kind = "a"' in content
        assert "note" not in content
        assert load_toml(out, ListHost).to_instance().items == [VariantA()]

    def test_save_omits_none_values_inside_union_model_list_variant(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class Item(BaseModel):
            enabled: bool = True
            note: str | None = None

        class UnionListHost(BaseModel):
            payload: list[Item] | str = Field(default_factory=lambda: [Item()])

        out = tmp_path / "union-model-list-variant.toml"

        save_toml(build_form_tree(UnionListHost), out)

        content = out.read_text(encoding="utf-8")
        assert "enabled = true" in content
        assert "note" not in content
        assert load_toml(out, UnionListHost).to_instance().payload == [Item()]

    def test_save_rejects_union_container_null_using_actual_selected_variant(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class GenericItem(BaseModel):
            name: str | None = None

        class SpecificItem(BaseModel):
            name: str | None = "default"
            extra: int = 0

        class UnionListHost(BaseModel):
            payload: list[GenericItem] | list[SpecificItem] = Field(
                default_factory=lambda: [SpecificItem(name=None, extra=3)],
            )

        out = tmp_path / "union-specific-list-null.toml"

        with pytest.raises(ValueError, match=r"cannot represent explicit null at payload\.0\.name"):
            save_toml(build_form_tree(UnionListHost), out)

        assert not out.exists()

    def test_save_omits_none_values_inside_union_model_mapping_variant(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class Item(BaseModel):
            enabled: bool = True
            note: str | None = None

        class UnionMappingHost(BaseModel):
            payload: dict[str, Item] | str = Field(default_factory=lambda: {"one": Item()})

        out = tmp_path / "union-model-mapping-variant.toml"

        save_toml(build_form_tree(UnionMappingHost), out)

        content = out.read_text(encoding="utf-8")
        assert "enabled = true" in content
        assert "note" not in content
        assert load_toml(out, UnionMappingHost).to_instance().payload == {"one": Item()}

    def test_save_rejects_none_values_inside_optional_scalar_lists_without_touching_target(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class OptionalListHost(BaseModel):
            values: list[int | None] = [1, None, 2]

        out = tmp_path / "optional-list.toml"
        out.write_text("original = true\n", encoding="utf-8")

        with pytest.raises(ValueError, match=r"explicit null at values\.1"):
            save_toml(build_form_tree(OptionalListHost), out)

        assert out.read_text(encoding="utf-8") == "original = true\n"

    def test_save_rejects_none_values_inside_any_lists_without_touching_target(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class AnyListHost(BaseModel):
            payload: Any = [1, None, 2]

        out = tmp_path / "any-list.toml"
        out.write_text("original = true\n", encoding="utf-8")

        with pytest.raises(ValueError, match=r"explicit null at payload\.1"):
            save_toml(build_form_tree(AnyListHost), out)

        assert out.read_text(encoding="utf-8") == "original = true\n"

    def test_save_rejects_any_list_mapping_none_values_that_would_drop_keys(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class AnyListHost(BaseModel):
            payload: Any = [{"one": None, "two": "kept"}]

        out = tmp_path / "any-list-mapping-null.toml"

        with pytest.raises(ValueError, match=r"cannot represent explicit null at payload\.0\.one"):
            save_toml(build_form_tree(AnyListHost), out)

        assert not out.exists()

    def test_save_rejects_typed_list_mapping_none_values_that_would_drop_keys(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import save_toml

        class TypedListHost(BaseModel):
            payload: list[dict[str, str | None]] = [{"one": None, "two": "kept"}]

        out = tmp_path / "typed-list-mapping-null.toml"

        with pytest.raises(ValueError, match=r"cannot represent explicit null at payload\.0\.one"):
            save_toml(build_form_tree(TypedListHost), out)

        assert not out.exists()

    def test_save_omits_none_values_inside_model_mapping_values(
        self, tmp_path: Path
    ) -> None:
        from pydantic_studio.io.toml import load_toml, save_toml

        class Item(BaseModel):
            enabled: bool = True
            note: str | None = None

        class MappingHost(BaseModel):
            items: dict[str, Item] = Field(default_factory=lambda: {"one": Item()})

        out = tmp_path / "model-map.toml"
        tree = build_form_tree(MappingHost)

        save_toml(tree, out)

        content = out.read_text(encoding="utf-8")
        assert "enabled = true" in content
        assert "note" not in content
        assert load_toml(out, MappingHost).to_instance().items == {"one": Item()}
