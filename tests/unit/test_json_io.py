"""Tests for JSON I/O — load + save."""

from __future__ import annotations

import json
import stat
from typing import TYPE_CHECKING, Any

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


def test_strict_json_dump_rejects_keys_that_collapse_to_duplicate_json_keys() -> None:
    from pydantic_studio.io._json_strict import dumps_strict_json

    with pytest.raises(ValueError, match="duplicate JSON key"):
        dumps_strict_json({1: "integer key", "1": "string key"})


class TestLoadJson:
    def test_load_basic_file(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json

        src = tmp_path / "config.json"
        src.write_text(
            '{"name": "prod", "port": 8080, "debug": true}\n',
            encoding="utf-8",
        )
        tree = load_json(src, Server)
        instance = tree.to_instance()
        assert instance.name == "prod"
        assert instance.port == 8080
        assert instance.debug is True

    def test_load_empty_object_yields_defaults(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json

        src = tmp_path / "empty.json"
        src.write_text("{}", encoding="utf-8")
        tree = load_json(src, Server)
        instance = tree.to_instance()
        assert instance.name == "prod"

    def test_load_unknown_field_dropped(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json

        src = tmp_path / "config.json"
        src.write_text(
            '{"name": "prod", "port": 8080, "extra": "ignored"}',
            encoding="utf-8",
        )
        tree = load_json(src, Server)
        assert {f.name for f in tree.root.fields} == {"name", "port", "debug"}

    def test_load_preserves_extra_allowed_fields(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class FlexibleConfig(BaseModel):
            model_config = ConfigDict(extra="allow")

            name: str = "prod"

        src = tmp_path / "flexible.json"
        src.write_text(
            '{"name": "prod", "feature_flag": true}',
            encoding="utf-8",
        )

        tree = load_json(src, FlexibleConfig)

        assert tree.to_instance().model_extra == {"feature_flag": True}

        save_json(tree, src)

        reloaded = load_json(src, FlexibleConfig)
        assert reloaded.to_instance().model_extra == {"feature_flag": True}

    def test_load_top_level_root_model_list(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json

        class Tags(RootModel[list[str]]):
            pass

        src = tmp_path / "tags.json"
        src.write_text('["alpha"]\n', encoding="utf-8")

        tree = load_json(src, Tags)

        assert tree.to_python() == ["alpha"]
        assert tree.to_instance() == Tags(["alpha"])

    def test_load_top_level_nullable_root_model_list_null(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json

        class Tags(RootModel[list[str] | None]):
            pass

        src = tmp_path / "tags.json"
        src.write_text("null\n", encoding="utf-8")

        tree = load_json(src, Tags)

        assert tree.to_python() is None
        assert tree.to_instance() == Tags(None)

    def test_load_rejects_non_finite_numbers(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json

        class FloatConfig(BaseModel):
            value: float = 0.0

        for constant in ("NaN", "Infinity", "-Infinity"):
            src = tmp_path / f"{constant}.json"
            src.write_text(f'{{"value": {constant}}}', encoding="utf-8")

            with pytest.raises(ValueError, match="non-finite JSON constant"):
                load_json(src, FloatConfig)

    def test_load_rejects_duplicate_keys(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json

        class NestedConfig(BaseModel):
            settings: dict[str, int] = {}

        cases = {
            "top": '{"settings": {}, "settings": {"timeout": 30}}',
            "nested": '{"settings": {"timeout": 30, "timeout": 60}}',
        }
        for name, content in cases.items():
            src = tmp_path / f"{name}.json"
            src.write_text(content, encoding="utf-8")

            with pytest.raises(ValueError, match="duplicate JSON key"):
                load_json(src, NestedConfig)


class TestSaveJson:
    def test_save_creates_file_with_values(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import save_json

        out = tmp_path / "out.json"
        tree = build_form_tree(Server)
        save_json(tree, out)
        assert out.exists()
        content = out.read_text(encoding="utf-8")
        assert "prod" in content
        assert "8080" in content

    def test_save_preserves_existing_mode(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import save_json

        out = tmp_path / "out.json"
        out.write_text("old", encoding="utf-8")
        out.chmod(0o644)

        save_json(build_form_tree(Server), out)

        assert stat.S_IMODE(out.stat().st_mode) == 0o644

    def test_save_round_trip(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        tree = build_form_tree(Server)
        tree.set_value("port", 9090)
        out = tmp_path / "out.json"
        save_json(tree, out)
        reloaded = load_json(out, Server)
        instance = reloaded.to_instance()
        assert instance.port == 9090

    def test_save_round_trips_top_level_root_model_list(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class Tags(RootModel[list[str]]):
            root: list[str] = Field(default_factory=lambda: ["alpha"])

        out = tmp_path / "tags.json"

        save_json(build_form_tree(Tags), out)

        assert json.loads(out.read_text(encoding="utf-8")) == ["alpha"]
        assert load_json(out, Tags).to_instance() == Tags(["alpha"])

    def test_save_uses_indent_two(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import save_json

        out = tmp_path / "out.json"
        tree = build_form_tree(Server)
        save_json(tree, out)
        content = out.read_text(encoding="utf-8")
        assert "\n  " in content

    def test_save_rejects_non_finite_numbers(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import save_json

        class FloatConfig(BaseModel):
            value: float = float("nan")

        with pytest.raises(ValueError, match="JSON compliant"):
            save_json(build_form_tree(FloatConfig), tmp_path / "out.json")

    def test_save_rejects_mapping_keys_that_collapse_to_duplicate_json_keys(
        self,
        tmp_path: Path,
    ) -> None:
        from pydantic_studio.io.json_ import save_json

        class MappingConfig(BaseModel):
            values: dict[Any, str] = {}

        out = tmp_path / "out.json"
        tree = build_form_tree(
            MappingConfig,
            existing={"values": {1: "integer key", "1": "string key"}},
        )

        with pytest.raises(ValueError, match="duplicate JSON key"):
            save_json(tree, out)

        assert not out.exists()

    def test_save_uses_field_aliases(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import save_json

        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", alias="api-key")

        out = tmp_path / "out.json"
        tree = build_form_tree(AliasConfig)
        save_json(tree, out)
        content = out.read_text(encoding="utf-8")
        assert '"api-key": "secret"' in content
        assert "api_key" not in content

    def test_save_rejects_duplicate_field_output_aliases(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import save_json

        class AliasCollisionConfig(BaseModel):
            first: str = Field(default="one", serialization_alias="dup")
            second: str = Field(default="two", serialization_alias="dup")

        out = tmp_path / "out.json"

        with pytest.raises(ValueError, match="duplicate output key 'dup'"):
            save_json(build_form_tree(AliasCollisionConfig), out)

        assert not out.exists()

    def test_save_allows_excluded_field_output_alias_collision(
        self,
        tmp_path: Path,
    ) -> None:
        from pydantic_studio.io.json_ import save_json

        class ExcludedAliasCollisionConfig(BaseModel):
            visible: str = Field(default="shown", serialization_alias="dup")
            hidden: str = Field(default="secret", serialization_alias="dup", exclude=True)

        out = tmp_path / "out.json"

        save_json(build_form_tree(ExcludedAliasCollisionConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {"dup": "shown"}

    def test_save_allows_exclude_if_field_output_alias_collision(
        self,
        tmp_path: Path,
    ) -> None:
        from pydantic_studio.io.json_ import save_json

        class ExcludeIfAliasCollisionConfig(BaseModel):
            visible: str = Field(default="shown", serialization_alias="dup")
            hidden: Any = Field(
                default=None,
                serialization_alias="dup",
                exclude_if=lambda value: value is None,
            )

        out = tmp_path / "out.json"

        save_json(build_form_tree(ExcludeIfAliasCollisionConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {"dup": "shown"}

    def test_save_omits_computed_fields(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class ComputedConfig(BaseModel):
            value: int = 2

            @computed_field
            @property
            def doubled(self) -> int:
                return self.value * 2

        out = tmp_path / "computed.json"

        save_json(build_form_tree(ComputedConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {"value": 2}
        assert load_json(out, ComputedConfig).to_instance().value == 2

    def test_save_preserves_edited_alias_field_value(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import save_json

        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", alias="api-key")

        out = tmp_path / "out.json"
        tree = build_form_tree(AliasConfig)
        result = tree.set_value("api_key", "rotated")
        assert result.ok is True
        save_json(tree, out)

        content = out.read_text(encoding="utf-8")
        assert '"api-key": "rotated"' in content

    def test_save_alias_field_round_trips_through_load(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class AliasConfig(BaseModel):
            api_key: str = Field(default="secret", alias="api-key")

        out = tmp_path / "out.json"
        tree = build_form_tree(AliasConfig)
        result = tree.set_value("api_key", "rotated")
        assert result.ok is True
        save_json(tree, out)

        reloaded = load_json(out, AliasConfig)

        assert reloaded.to_instance().api_key == "rotated"

    def test_save_round_trips_non_utf8_bytes_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class BytesConfig(BaseModel):
            blob: bytes = b""

        out = tmp_path / "bytes.json"
        tree = build_form_tree(BytesConfig)
        result = tree.set_value("blob", b"\xde\xad\xbe\xef")
        assert result.ok is True

        save_json(tree, out)

        assert json.loads(out.read_text(encoding="utf-8")) == {"blob": "deadbeef"}
        assert load_json(out, BytesConfig).to_instance().blob == b"\xde\xad\xbe\xef"

    def test_save_round_trips_root_model_ascii_bytes_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class BytesRoot(RootModel[bytes]):
            root: bytes = b"dead"

        out = tmp_path / "bytes-root.json"
        save_json(build_form_tree(BytesRoot), out)

        assert json.loads(out.read_text(encoding="utf-8")) == "64656164"
        assert load_json(out, BytesRoot).to_instance().root == b"dead"

    def test_save_round_trips_root_model_bytes_sequence_as_hex(
        self,
        tmp_path: Path,
    ) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class BytesListRoot(RootModel[list[bytes]]):
            root: list[bytes] = [b"dead", b"\xde\xad"]

        out = tmp_path / "bytes-list-root.json"
        save_json(build_form_tree(BytesListRoot), out)

        assert json.loads(out.read_text(encoding="utf-8")) == ["64656164", "dead"]
        assert load_json(out, BytesListRoot).to_instance().root == [
            b"dead",
            b"\xde\xad",
        ]

    def test_save_round_trips_ascii_bytes_mapping_keys_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class BytesKeyConfig(BaseModel):
            values: dict[bytes, str] = {b"dead": "ascii bytes"}

        out = tmp_path / "bytes-key.json"
        save_json(build_form_tree(BytesKeyConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {
            "values": {"64656164": "ascii bytes"}
        }
        assert load_json(out, BytesKeyConfig).to_instance().values == {
            b"dead": "ascii bytes"
        }

    def test_save_keeps_colliding_bytes_mapping_keys_distinct(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class BytesKeyConfig(BaseModel):
            values: dict[bytes, str] = {
                b"\xde\xad": "binary bytes",
                b"dead": "ascii bytes",
            }

        out = tmp_path / "bytes-keys.json"
        save_json(build_form_tree(BytesKeyConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {
            "values": {
                "dead": "binary bytes",
                "64656164": "ascii bytes",
            }
        }
        assert load_json(out, BytesKeyConfig).to_instance().values == {
            b"\xde\xad": "binary bytes",
            b"dead": "ascii bytes",
        }

    def test_save_round_trips_plain_secret_values(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class SecretConfig(BaseModel):
            api_key: SecretStr = SecretStr("change-me")
            token: SecretBytes = SecretBytes(b"token")

        out = tmp_path / "secrets.json"
        save_json(build_form_tree(SecretConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {
            "api_key": "change-me",
            "token": "746f6b656e",
        }
        reloaded = load_json(out, SecretConfig).to_instance()
        assert reloaded.api_key.get_secret_value() == "change-me"
        assert reloaded.token.get_secret_value() == b"token"

    def test_save_round_trips_binary_secret_bytes_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class SecretConfig(BaseModel):
            token: SecretBytes = SecretBytes(b"\xde\xad\xbe\xef")

        out = tmp_path / "binary-secrets.json"
        save_json(build_form_tree(SecretConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {"token": "deadbeef"}
        assert load_json(out, SecretConfig).to_instance().token.get_secret_value() == (
            b"\xde\xad\xbe\xef"
        )

    def test_save_round_trips_top_level_secret_root_model_values(
        self,
        tmp_path: Path,
    ) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class SecretText(RootModel[SecretStr]):
            root: SecretStr = SecretStr("change-me")

        class SecretBlob(RootModel[SecretBytes]):
            root: SecretBytes = SecretBytes(b"\xde\xad\xbe\xef")

        text_out = tmp_path / "secret-text.json"
        blob_out = tmp_path / "secret-blob.json"

        save_json(build_form_tree(SecretText), text_out)
        save_json(build_form_tree(SecretBlob), blob_out)

        assert json.loads(text_out.read_text(encoding="utf-8")) == "change-me"
        assert json.loads(blob_out.read_text(encoding="utf-8")) == "deadbeef"
        assert load_json(text_out, SecretText).to_instance().root.get_secret_value() == (
            "change-me"
        )
        assert load_json(blob_out, SecretBlob).to_instance().root.get_secret_value() == (
            b"\xde\xad\xbe\xef"
        )

    def test_save_round_trips_plain_secret_mapping_keys(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class SecretKeyConfig(BaseModel):
            values: dict[SecretStr, str] = {
                SecretStr("alpha"): "alpha value",
                SecretStr("beta"): "beta value",
            }

        out = tmp_path / "secret-keys.json"
        save_json(build_form_tree(SecretKeyConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {
            "values": {
                "alpha": "alpha value",
                "beta": "beta value",
            }
        }
        reloaded = load_json(out, SecretKeyConfig).to_instance().values
        assert {
            key.get_secret_value(): value for key, value in reloaded.items()
        } == {
            "alpha": "alpha value",
            "beta": "beta value",
        }

    def test_save_round_trips_binary_secret_mapping_keys_as_hex(self, tmp_path: Path) -> None:
        from pydantic_studio.io.json_ import load_json, save_json

        class SecretKeyConfig(BaseModel):
            values: dict[SecretBytes, str] = {
                SecretBytes(b"\xde\xad"): "binary secret bytes",
                SecretBytes(b"dead"): "ascii secret bytes",
            }

        out = tmp_path / "secret-byte-keys.json"
        save_json(build_form_tree(SecretKeyConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {
            "values": {
                "dead": "binary secret bytes",
                "64656164": "ascii secret bytes",
            }
        }
        reloaded = load_json(out, SecretKeyConfig).to_instance().values
        assert {
            key.get_secret_value(): value for key, value in reloaded.items()
        } == {
            b"\xde\xad": "binary secret bytes",
            b"dead": "ascii secret bytes",
        }

    def test_save_any_secret_mapping_keys_uses_unique_masked_placeholders(
        self,
        tmp_path: Path,
    ) -> None:
        from pydantic_studio.io.json_ import save_json

        class SecretAnyConfig(BaseModel):
            payload: Any = {
                SecretStr("alpha"): "alpha value",
                SecretStr("beta"): "beta value",
            }

        out = tmp_path / "any-secret-keys.json"
        save_json(build_form_tree(SecretAnyConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {
            "payload": {
                "**********": "alpha value",
                "**********#2": "beta value",
            }
        }

    def test_save_any_secret_bytes_mapping_keys_uses_unique_masked_placeholders(
        self,
        tmp_path: Path,
    ) -> None:
        from pydantic_studio.io.json_ import save_json

        class SecretAnyConfig(BaseModel):
            payload: Any = {
                SecretBytes(b"alpha"): "alpha value",
                SecretBytes(b"beta"): "beta value",
            }

        out = tmp_path / "any-secret-byte-keys.json"
        save_json(build_form_tree(SecretAnyConfig), out)

        assert json.loads(out.read_text(encoding="utf-8")) == {
            "payload": {
                "**********": "alpha value",
                "**********#2": "beta value",
            }
        }
