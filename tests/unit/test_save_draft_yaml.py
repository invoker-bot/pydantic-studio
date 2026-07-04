"""Tests for save_draft_yaml — partial-tree YAML writer."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

import pytest
from pydantic import (
    BaseModel,
    Field,
    PlainSerializer,
    PlainValidator,
    RootModel,
    SecretBytes,
    SecretStr,
    field_serializer,
    model_serializer,
    model_validator,
)
from ruamel.yaml import YAML

from pydantic_studio import build_form_tree
from pydantic_studio.variants import VariantRegistry, VariantSpec, build_variant_form_tree

if TYPE_CHECKING:
    from pathlib import Path


def test_save_draft_yaml_partial_tree(tmp_path: Path) -> None:
    """save_draft_yaml emits whatever to_python() returns; no validation."""
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class M(BaseModel):
        required_field: str
        optional_field: int = 42

    tree = build_form_tree(M)
    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)
    assert out.exists()


def test_save_draft_yaml_with_set_value(tmp_path: Path) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class M(BaseModel):
        required_field: str
        optional_field: int = 42

    tree = build_form_tree(M)
    tree.set_value("optional_field", 99)
    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)
    content = out.read_text(encoding="utf-8")
    assert "99" in content


def test_save_draft_yaml_uses_aliases_without_validating_required_fields(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class AliasDraft(BaseModel):
        required_field: str
        api_key: str = Field(default="secret", alias="api-key")

    tree = build_form_tree(AliasDraft)
    result = tree.set_value("api_key", "rotated")
    assert result.ok is True

    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)

    content = out.read_text(encoding="utf-8")
    assert "api-key: rotated" in content
    assert "api_key" not in content


def test_save_draft_yaml_rejects_duplicate_field_output_aliases(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class AliasCollisionDraft(BaseModel):
        first: str = Field(default="one", serialization_alias="dup")
        second: str = Field(default="two", serialization_alias="dup")

    out = tmp_path / "draft.yaml"

    with pytest.raises(ValueError, match="duplicate output key 'dup'"):
        save_draft_yaml(build_form_tree(AliasCollisionDraft), out)

    assert not out.exists()


def test_save_draft_yaml_omits_excluded_fields(tmp_path: Path) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class ExcludedDraft(BaseModel):
        visible: str = "shown"
        hidden: str = Field(default="secret", exclude=True)

    out = tmp_path / "draft.yaml"

    save_draft_yaml(build_form_tree(ExcludedDraft), out)

    assert YAML(typ="safe").load(out.read_text(encoding="utf-8")) == {
        "visible": "shown"
    }


def test_save_draft_yaml_omits_exclude_if_fields(tmp_path: Path) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class ExcludeIfDraft(BaseModel):
        visible: str = "shown"
        hidden: str = Field(default="omit", exclude_if=lambda value: value == "omit")

    out = tmp_path / "draft.yaml"

    save_draft_yaml(build_form_tree(ExcludeIfDraft), out)

    assert YAML(typ="safe").load(out.read_text(encoding="utf-8")) == {
        "visible": "shown"
    }


def test_save_draft_yaml_uses_aliases_inside_selected_union_branch(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class EmailDraft(BaseModel):
        address: str = "ops@example.com"

    class SlackDraft(BaseModel):
        api_key: str = Field(default="secret", alias="api-key")

    class UnionDraft(BaseModel):
        channel: EmailDraft | SlackDraft = Field(default_factory=SlackDraft)
        required_field: str

    tree = build_form_tree(UnionDraft)
    result = tree.set_value("channel.api_key", "rotated")
    assert result.ok is True

    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)

    content = out.read_text(encoding="utf-8")
    assert "api-key: rotated" in content
    assert "api_key" not in content


def test_save_draft_yaml_serializes_json_safe_scalar_values_without_validating(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class ScalarDraft(BaseModel):
        required_field: str
        amount: Decimal = Decimal("12.50")
        at: time = time(3, 4, 5)
        elapsed: timedelta = timedelta(seconds=90)
        uid: UUID = UUID("12345678-1234-5678-1234-567812345678")
        when: datetime = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
        tags: set[str] = {"alpha", "beta"}

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(ScalarDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data["amount"] == "12.50"
    assert data["at"] == "03:04:05"
    assert data["elapsed"] == "PT1M30S"
    assert data["uid"] == "12345678-1234-5678-1234-567812345678"
    assert data["when"] == "2026-01-02T03:04:05Z"
    assert sorted(data["tags"]) == ["alpha", "beta"]


def test_save_draft_yaml_preserves_plain_secret_values(tmp_path: Path) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class SecretDraft(BaseModel):
        required_field: str
        api_key: SecretStr = SecretStr("change-me")
        token: SecretBytes = SecretBytes(b"token")

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(SecretDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data == {"api_key": "change-me", "token": "746f6b656e"}
    reloaded = load_yaml(out, SecretDraft)
    assert reloaded.root.find("api_key").value == "change-me"
    assert reloaded.root.find("token").value == b"token"


def test_save_draft_yaml_preserves_annotated_secret_serializer(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class CodecError(RuntimeError):
        pass

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise CodecError(f"not a token: {token!r}")

    def decrypt_secret(value: str | SecretStr) -> SecretStr:
        if isinstance(value, SecretStr):
            return value
        return SecretStr(decode(value))

    EncryptedSecret = Annotated[
        SecretStr,
        PlainSerializer(lambda s: encode(s.get_secret_value()), return_type=str),
        PlainValidator(decrypt_secret),
    ]

    class SecretDraft(BaseModel):
        api_key: EncryptedSecret
        leverage: int = 1

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(
        SecretDraft,
        existing={"api_key": "ENC[real]", "leverage": 2},
    )
    assert tree.set_value("leverage", 5).ok is True

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"api_key": "ENC[real]", "leverage": 5}
    reloaded = load_yaml(out, SecretDraft)
    assert reloaded.root.find("api_key").value == "real"
    assert reloaded.root.find("leverage").value == 5


def test_save_draft_yaml_preserves_model_field_secret_serializer(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class CodecError(RuntimeError):
        pass

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise CodecError(f"not a token: {token!r}")

    def decrypt_secret(value: str | SecretStr) -> SecretStr:
        if isinstance(value, SecretStr):
            return value
        return SecretStr(decode(value))

    EncryptedSecret = Annotated[
        SecretStr,
        PlainValidator(decrypt_secret),
    ]

    class SecretDraft(BaseModel):
        api_key: EncryptedSecret
        leverage: int = 1

        @field_serializer("api_key")
        def serialize_api_key(self, value: SecretStr) -> str:
            return encode(value.get_secret_value())

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(
        SecretDraft,
        existing={"api_key": "ENC[real]", "leverage": 2},
    )
    assert tree.set_value("leverage", 5).ok is True

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"api_key": "ENC[real]", "leverage": 5}
    reloaded = load_yaml(out, SecretDraft)
    assert reloaded.root.find("api_key").value == "real"
    assert reloaded.root.find("leverage").value == 5


def test_save_draft_yaml_preserves_field_serializer_without_required_fields(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise ValueError(f"not a token: {token!r}")

    def decrypt_secret(value: str | SecretStr) -> SecretStr:
        if isinstance(value, SecretStr):
            return value
        return SecretStr(decode(value))

    EncryptedSecret = Annotated[
        SecretStr,
        PlainValidator(decrypt_secret),
    ]

    class SecretDraft(BaseModel):
        required_field: str
        api_key: EncryptedSecret = SecretStr("real")
        leverage: int = 1

        @field_serializer("api_key")
        def serialize_api_key(self, value: SecretStr) -> str:
            return encode(value.get_secret_value())

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(SecretDraft)
    assert tree.set_value("leverage", 5).ok is True

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"api_key": "ENC[real]", "leverage": 5}
    reloaded = load_yaml(out, SecretDraft)
    assert reloaded.root.find("api_key").value == "real"
    assert reloaded.root.find("leverage").value == 5


def test_save_draft_yaml_preserves_model_serializer_without_required_fields(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise ValueError(f"not a token: {token!r}")

    class SecretDraft(BaseModel):
        required_field: str
        api_key: str = "real"
        leverage: int = 1

        @model_serializer
        def serialize_model(self) -> dict[str, object]:
            return {
                "api_key_token": encode(self.api_key),
                "leverage": self.leverage,
            }

        @model_validator(mode="before")
        @classmethod
        def deserialize_model(cls, data: Any) -> Any:
            if isinstance(data, dict) and "api_key_token" in data:
                return {**data, "api_key": decode(data["api_key_token"])}
            return data

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(SecretDraft)
    assert tree.set_value("leverage", 5).ok is True

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"api_key_token": "ENC[real]", "leverage": 5}
    reloaded = load_yaml(out, SecretDraft)
    assert reloaded.root.find("api_key").value == "real"
    assert reloaded.root.find("leverage").value == 5


def test_save_draft_yaml_preserves_nested_model_serializer_scalar_without_required_fields(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise ValueError(f"not a token: {token!r}")

    class SecretValue(BaseModel):
        api_key: str = "real"

        @model_serializer
        def serialize_model(self) -> str:
            return encode(self.api_key)

        @model_validator(mode="before")
        @classmethod
        def deserialize_model(cls, data: Any) -> Any:
            if isinstance(data, str):
                return {"api_key": decode(data)}
            return data

    class SecretDraft(BaseModel):
        required_field: str
        token: SecretValue = SecretValue()
        leverage: int = 1

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(SecretDraft)
    assert tree.set_value("leverage", 5).ok is True

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"token": "ENC[real]", "leverage": 5}
    reloaded = load_yaml(out, SecretDraft)
    assert reloaded.root.find("token").find("api_key").value == "real"
    assert reloaded.root.find("leverage").value == 5


def test_save_draft_yaml_preserves_root_model_serializer_without_required_inner_fields(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise ValueError(f"not a token: {token!r}")

    class SecretValue(BaseModel):
        required_field: str
        api_key: str = "real"

    class SecretRoot(RootModel[SecretValue]):
        @model_serializer
        def serialize_model(self) -> dict[str, object]:
            return {"api_key_token": encode(self.root.api_key)}

        @model_validator(mode="before")
        @classmethod
        def deserialize_model(cls, data: Any) -> Any:
            if isinstance(data, dict) and "api_key_token" in data:
                return {"api_key": decode(data["api_key_token"])}
            return data

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(SecretRoot)

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"api_key_token": "ENC[real]"}
    reloaded = load_yaml(out, SecretRoot)
    root = reloaded.root.find("root")
    assert root is not None
    assert root.find("api_key").value == "real"


def test_save_draft_yaml_preserves_root_field_serializer_without_required_inner_fields(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise ValueError(f"not a token: {token!r}")

    class SecretValue(BaseModel):
        required_field: str
        api_key: str = "real"

    class SecretRoot(RootModel[SecretValue]):
        @field_serializer("root")
        def serialize_root(self, value: SecretValue) -> dict[str, object]:
            return {"api_key_token": encode(value.api_key)}

        @model_validator(mode="before")
        @classmethod
        def deserialize_root(cls, data: Any) -> Any:
            if isinstance(data, dict) and "api_key_token" in data:
                return {"api_key": decode(data["api_key_token"])}
            return data

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(SecretRoot)

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"api_key_token": "ENC[real]"}
    reloaded = load_yaml(out, SecretRoot)
    root = reloaded.root.find("root")
    assert root is not None
    assert root.find("api_key").value == "real"


def test_save_draft_yaml_skips_missing_required_field_before_exclude_if(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class MissingExcludeIfDraft(BaseModel):
        required_field: str
        count: int = Field(exclude_if=lambda value: value > 0)
        name: str = "demo"

    out = tmp_path / "draft.yaml"

    save_draft_yaml(build_form_tree(MissingExcludeIfDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"name": "demo"}


def test_save_draft_yaml_preserves_annotated_secret_mapping_key_serializer(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class CodecError(RuntimeError):
        pass

    def encode(plain: str) -> str:
        return f"ENC[{plain}]"

    def decode(token: str) -> str:
        if token.startswith("ENC[") and token.endswith("]"):
            return token[4:-1]
        raise CodecError(f"not a token: {token!r}")

    def decrypt_secret(value: str | SecretStr) -> SecretStr:
        if isinstance(value, SecretStr):
            return value
        return SecretStr(decode(value))

    EncryptedSecret = Annotated[
        SecretStr,
        PlainSerializer(lambda s: encode(s.get_secret_value()), return_type=str),
        PlainValidator(decrypt_secret),
    ]

    class SecretDraft(BaseModel):
        tokens: dict[EncryptedSecret, int]
        leverage: int = 1

    out = tmp_path / "draft.yaml"
    tree = build_form_tree(
        SecretDraft,
        existing={"tokens": {"ENC[primary]": 1}, "leverage": 2},
    )
    assert tree.set_value("leverage", 5).ok is True

    save_draft_yaml(tree, out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"tokens": {"ENC[primary]": 1}, "leverage": 5}
    reloaded = load_yaml(out, SecretDraft)
    assert {
        key.get_secret_value(): value
        for key, value in reloaded.root.find("tokens").to_python().items()
    } == {"primary": 1}
    assert reloaded.root.find("leverage").value == 5


def test_save_draft_yaml_serializes_binary_values_as_hex(tmp_path: Path) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class BinaryDraft(BaseModel):
        required_field: str
        blob: bytes = b"\xde\xad\xbe\xef"
        token: SecretBytes = SecretBytes(b"\xde\xad\xbe\xef")

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(BinaryDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data == {"blob": "deadbeef", "token": "deadbeef"}
    reloaded = load_yaml(out, BinaryDraft)
    assert reloaded.root.find("blob").value == b"\xde\xad\xbe\xef"
    assert reloaded.root.find("token").value == b"\xde\xad\xbe\xef"


def test_save_draft_yaml_serializes_nested_root_model_as_root_value(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class Tags(RootModel[list[str]]):
        pass

    class RootModelDraft(BaseModel):
        tags: Tags = Tags(["alpha"])

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(RootModelDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == {"tags": ["alpha"]}
    reloaded = load_yaml(out, RootModelDraft)
    assert reloaded.to_instance() == RootModelDraft(tags=Tags(["alpha"]))


def test_save_draft_yaml_serializes_top_level_root_model_as_root_value(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class Tags(RootModel[list[str]]):
        root: list[str] = Field(default_factory=lambda: ["alpha"])

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(Tags), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert data == ["alpha"]
    reloaded = load_yaml(out, Tags)
    assert reloaded.to_instance() == Tags(["alpha"])


def test_save_draft_yaml_serializes_json_safe_mapping_keys_without_validating(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class TupleKeyDraft(BaseModel):
        required_field: str
        values: dict[tuple[int, int], str] = {(1, 2): "one-two"}

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(TupleKeyDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data["values"] == {"1,2": "one-two"}


def test_save_draft_yaml_serializes_bytes_mapping_keys_as_hex(tmp_path: Path) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class BytesKeyDraft(BaseModel):
        required_field: str
        values: dict[bytes, str] = {b"dead": "ascii bytes"}

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(BytesKeyDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data["values"] == {"64656164": "ascii bytes"}
    reloaded = load_yaml(out, BytesKeyDraft)
    assert reloaded.root.find("values").to_python() == {b"dead": "ascii bytes"}


def test_save_draft_yaml_keeps_colliding_bytes_mapping_keys_distinct(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class BytesKeyDraft(BaseModel):
        required_field: str
        values: dict[bytes, str] = {
            b"\xde\xad": "binary bytes",
            b"dead": "ascii bytes",
        }

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(BytesKeyDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data["values"] == {
        "dead": "binary bytes",
        "64656164": "ascii bytes",
    }
    reloaded = load_yaml(out, BytesKeyDraft)
    assert reloaded.root.find("values").to_python() == {
        b"\xde\xad": "binary bytes",
        b"dead": "ascii bytes",
    }


def test_save_draft_yaml_serializes_plain_secret_mapping_keys(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class SecretKeyDraft(BaseModel):
        required_field: str
        values: dict[SecretStr, str] = {
            SecretStr("alpha"): "alpha value",
            SecretStr("beta"): "beta value",
        }

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(SecretKeyDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data["values"] == {
        "alpha": "alpha value",
        "beta": "beta value",
    }
    reloaded = load_yaml(out, SecretKeyDraft).root.find("values").to_python()
    assert {
        key.get_secret_value(): value for key, value in reloaded.items()
    } == {
        "alpha": "alpha value",
        "beta": "beta value",
    }


def test_save_draft_yaml_serializes_binary_secret_mapping_keys_as_hex(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml import load_yaml
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class SecretKeyDraft(BaseModel):
        required_field: str
        values: dict[SecretBytes, str] = {
            SecretBytes(b"\xde\xad"): "binary secret bytes",
            SecretBytes(b"dead"): "ascii secret bytes",
        }

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(SecretKeyDraft), out)

    data = YAML(typ="safe").load(out.read_text(encoding="utf-8"))
    assert "required_field" not in data
    assert data["values"] == {
        "dead": "binary secret bytes",
        "64656164": "ascii secret bytes",
    }
    reloaded = load_yaml(out, SecretKeyDraft).root.find("values").to_python()
    assert {
        key.get_secret_value(): value for key, value in reloaded.items()
    } == {
        b"\xde\xad": "binary secret bytes",
        b"dead": "ascii secret bytes",
    }


def test_save_draft_yaml_rejects_any_mapping_keys_that_collapse_to_duplicates(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class AnyDraft(BaseModel):
        payload: Any = {1: "integer key", "1": "string key"}

    out = tmp_path / "draft.yaml"
    with pytest.raises(ValueError, match="duplicate JSON key"):
        save_draft_yaml(build_form_tree(AnyDraft), out)

    assert not out.exists()


def test_save_draft_yaml_masks_any_secret_mapping_keys_without_duplicates(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class AnyDraft(BaseModel):
        payload: Any = {
            SecretStr("alpha-key"): "first value",
            SecretStr("beta-key"): "second value",
        }

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(AnyDraft), out)

    content = out.read_text(encoding="utf-8")
    assert "alpha-key" not in content
    assert "beta-key" not in content
    data = YAML(typ="safe").load(content)
    assert data == {
        "payload": {
            "**********": "first value",
            "**********#2": "second value",
        }
    }


def test_save_draft_yaml_masks_any_secret_bytes_mapping_keys_without_duplicates(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class AnyDraft(BaseModel):
        payload: Any = {
            SecretBytes(b"\xde\xad"): "binary value",
            SecretBytes(b"token-two"): "ascii value",
        }

    out = tmp_path / "draft.yaml"
    save_draft_yaml(build_form_tree(AnyDraft), out)

    content = out.read_text(encoding="utf-8")
    assert "dead" not in content
    assert "746f6b656e2d74776f" not in content
    assert "b'**********'" not in content
    data = YAML(typ="safe").load(content)
    assert data == {
        "payload": {
            "**********": "binary value",
            "**********#2": "ascii value",
        }
    }


def test_save_draft_yaml_includes_inline_root_variant_discriminator(
    tmp_path: Path,
) -> None:
    from pydantic_studio.io.yaml_draft import save_draft_yaml

    class Email(BaseModel):
        address: str = "ops@example.com"

    class Slack(BaseModel):
        channel: str = "#ops"

    tree = build_variant_form_tree(
        VariantRegistry(
            [
                VariantSpec(id="email", model=Email),
                VariantSpec(id="slack", model=Slack),
            ]
        ),
        selected_id="slack",
        discriminator="class_name",
        persistence="inline_discriminator",
    )

    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)

    assert out.read_text(encoding="utf-8").splitlines()[0] == "class_name: slack"


def test_save_draft_yaml_atomic(tmp_path: Path) -> None:
    """Verify no .tmp- leftover after success."""
    from pydantic_studio.io.yaml_draft import save_draft_yaml
    from tests.fixtures.schemas import Server

    tree = build_form_tree(Server)
    out = tmp_path / "draft.yaml"
    save_draft_yaml(tree, out)
    leftovers = [p for p in tmp_path.iterdir() if p.name.startswith(".tmp-")]
    assert leftovers == []
