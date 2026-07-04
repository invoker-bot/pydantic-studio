"""Unit tests for render.py — YAML preview + the _coerce_to_yaml_safe shim.

The preview path has two sources: ``model_dump(mode="json")`` on success,
``tree.to_python()`` on validation/serialization failure. The latter can
return Enum/Decimal/UUID/time/timedelta/HttpUrl objects that ruamel.yaml
refuses to represent. ``_coerce_to_yaml_safe`` flattens these before the
dump so the preview never crashes.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import IntEnum, StrEnum
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from pydantic import (
    BaseModel,
    Field,
    RootModel,
    SecretBytes,
    SecretStr,
    field_serializer,
    model_serializer,
    model_validator,
)
from ruamel.yaml import YAML

from pydantic_studio import build_form_tree
from pydantic_studio.renderers.html.render import (
    _coerce_to_yaml_safe,
    render_yaml_preview,
)


class _Level(StrEnum):
    INFO = "info"


class _Tier(IntEnum):
    GOLD = 1


def test_coerce_passes_through_yaml_native_scalars() -> None:
    for v in ("x", 1, 1.5, True, False, None):
        assert _coerce_to_yaml_safe(v) == v


def test_coerce_passes_through_yaml_native_temporals() -> None:
    d = date(2025, 1, 1)
    dt = datetime(2025, 1, 1, 12, 0, 0)
    assert _coerce_to_yaml_safe(d) is d
    assert _coerce_to_yaml_safe(dt) is dt


def test_coerce_serializes_bytes_as_saved_hex() -> None:
    b = b"\xde\xad\xbe\xef"
    assert _coerce_to_yaml_safe(b) == "deadbeef"


def test_coerce_str_enum_unwraps_to_str() -> None:
    out = _coerce_to_yaml_safe(_Level.INFO)
    assert out == "info"
    assert type(out) is str


def test_coerce_int_enum_unwraps_to_int() -> None:
    out = _coerce_to_yaml_safe(_Tier.GOLD)
    assert out == 1
    assert type(out) is int


def test_coerce_decimal_to_str() -> None:
    assert _coerce_to_yaml_safe(Decimal("0.00")) == "0.00"


def test_coerce_uuid_to_str() -> None:
    u = UUID("00000000-0000-0000-0000-000000000000")
    assert _coerce_to_yaml_safe(u) == "00000000-0000-0000-0000-000000000000"


def test_coerce_time_and_timedelta_to_str() -> None:
    assert _coerce_to_yaml_safe(time(2, 30, 0)) == "02:30:00"
    assert _coerce_to_yaml_safe(timedelta(hours=1)) == "1:00:00"


def test_coerce_path_to_str() -> None:
    assert _coerce_to_yaml_safe(PurePosixPath("/etc/conf")) == "/etc/conf"


def test_coerce_secrets_are_masked() -> None:
    assert _coerce_to_yaml_safe(SecretStr("hunter2")) == "**********"
    assert _coerce_to_yaml_safe(SecretBytes(b"hunter2")) == "**********"


def test_coerce_walks_nested_dicts_and_lists() -> None:
    payload = {
        "level": _Level.INFO,
        "amounts": [Decimal("1.0"), Decimal("2.5")],
        "ids": {"primary": UUID(int=1)},
    }
    out = _coerce_to_yaml_safe(payload)
    assert out == {
        "level": "info",
        "amounts": ["1.0", "2.5"],
        "ids": {"primary": "00000000-0000-0000-0000-000000000001"},
    }


def test_coerce_unknown_object_falls_back_to_str() -> None:
    class _Custom:
        def __str__(self) -> str:
            return "custom-stringified"

    assert _coerce_to_yaml_safe(_Custom()) == "custom-stringified"


def test_render_yaml_preview_survives_non_utf8_bytes_field() -> None:
    """Regression: pydantic v2's model_dump(mode='json') raises
    UnicodeDecodeError on non-UTF8 bytes. The preview must fall back to
    tree.to_python() and coerce, not 500 the /api/tree response.
    """

    class M(BaseModel):
        name: str = ""
        salt: bytes = b""

    tree = build_form_tree(M)
    tree.set_value("name", "demo")
    tree.set_value("salt", b"\xde\xad\xbe\xef")
    out = render_yaml_preview(tree)
    assert "name: demo" in out
    assert not out.startswith("<preview error")
    assert "salt: deadbeef" in out
    assert "!!binary" not in out


def test_render_yaml_preview_fallback_serializes_bytes_as_saved_hex() -> None:
    class M(BaseModel):
        required_field: str
        salt: bytes = b"\xde\xad\xbe\xef"

    out = render_yaml_preview(build_form_tree(M))

    assert "salt: deadbeef" in out
    assert "!!binary" not in out


def test_render_yaml_preview_fallback_preserves_nested_model_serializer_shape() -> None:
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

    class M(BaseModel):
        required_field: str
        token: SecretValue = SecretValue()
        leverage: int = 1

    out = render_yaml_preview(build_form_tree(M))

    assert not out.startswith("<preview error")
    data = YAML(typ="safe").load(out)
    assert data == {"token": "ENC[real]", "leverage": 1}


def test_render_yaml_preview_fallback_preserves_root_model_serializer_shape() -> None:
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

    out = render_yaml_preview(build_form_tree(SecretRoot))

    assert not out.startswith("<preview error")
    data = YAML(typ="safe").load(out)
    assert data == {"api_key_token": "ENC[real]"}


def test_render_yaml_preview_fallback_preserves_root_field_serializer_shape() -> None:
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

    out = render_yaml_preview(build_form_tree(SecretRoot))

    assert not out.startswith("<preview error")
    data = YAML(typ="safe").load(out)
    assert data == {"api_key_token": "ENC[real]"}


def test_render_yaml_preview_skips_missing_required_field_before_exclude_if() -> None:
    class MissingExcludeIfDraft(BaseModel):
        required_field: str
        count: int = Field(exclude_if=lambda value: value > 0)
        name: str = "demo"

    out = render_yaml_preview(build_form_tree(MissingExcludeIfDraft))

    assert not out.startswith("<preview error")
    data = YAML(typ="safe").load(out)
    assert data == {"name": "demo"}


def test_render_yaml_preview_inlines_enum_value() -> None:
    class M(BaseModel):
        level: _Level = _Level.INFO

    tree = build_form_tree(M)
    tree.set_value("level", _Level.INFO)
    out = render_yaml_preview(tree)
    assert "level: info" in out


def test_render_yaml_preview_uses_saved_alias_keys() -> None:
    class M(BaseModel):
        api_key: str = Field(default="secret", alias="api-key")

    tree = build_form_tree(M)

    out = render_yaml_preview(tree)

    assert "api-key: secret" in out
    assert "api_key" not in out


def test_render_yaml_preview_dumps_top_level_root_model_sequence() -> None:
    class Tags(RootModel[list[str]]):
        root: list[str] = Field(default_factory=lambda: ["alpha"])

    class EmptyTags(RootModel[list[str]]):
        root: list[str] = Field(default_factory=list)

    out = render_yaml_preview(build_form_tree(Tags))
    empty_out = render_yaml_preview(build_form_tree(EmptyTags))

    assert not out.startswith("<preview error")
    assert YAML(typ="safe").load(out) == ["alpha"]
    assert empty_out != "<empty>"
    assert YAML(typ="safe").load(empty_out) == []


def test_render_yaml_preview_masks_secret_mapping_keys_without_error() -> None:
    class M(BaseModel):
        values: dict[SecretStr, str] = {
            SecretStr("alpha-key"): "alpha value",
            SecretStr("beta-key"): "beta value",
        }

    out = render_yaml_preview(build_form_tree(M))

    assert not out.startswith("<preview error")
    assert "alpha-key" not in out
    assert "beta-key" not in out
    data = YAML(typ="safe").load(out)
    assert data == {
        "values": {
            "**********": "alpha value",
            "**********#2": "beta value",
        }
    }


def test_render_yaml_preview_masks_secret_bytes_mapping_keys_without_error() -> None:
    class M(BaseModel):
        values: dict[SecretBytes, str] = {
            SecretBytes(b"\xde\xad"): "binary value",
            SecretBytes(b"token-two"): "ascii value",
        }

    out = render_yaml_preview(build_form_tree(M))

    assert not out.startswith("<preview error")
    assert "dead" not in out
    assert "746f6b656e2d74776f" not in out
    data = YAML(typ="safe").load(out)
    assert data == {
        "values": {
            "**********": "binary value",
            "**********#2": "ascii value",
        }
    }


def test_render_yaml_preview_masks_any_secret_mapping_keys_without_error() -> None:
    class M(BaseModel):
        payload: Any = {
            SecretStr("alpha-key"): "alpha value",
            SecretStr("beta-key"): "beta value",
        }

    out = render_yaml_preview(build_form_tree(M))

    assert not out.startswith("<preview error")
    assert "alpha-key" not in out
    assert "beta-key" not in out
    data = YAML(typ="safe").load(out)
    assert data == {
        "payload": {
            "**********": "alpha value",
            "**********#2": "beta value",
        }
    }


def test_render_yaml_preview_rejects_any_mapping_keys_that_collapse_to_duplicates() -> None:
    class M(BaseModel):
        payload: Any = {1: "integer key", "1": "string key"}

    out = render_yaml_preview(build_form_tree(M))

    assert out.startswith("<preview error:")
    assert "duplicate JSON key '1'" in out


def test_render_yaml_preview_rejects_serializer_keys_that_collapse_to_duplicates() -> None:
    class M(BaseModel):
        payload: Any = {"raw": "value"}

        @field_serializer("payload")
        def serialize_payload(self, value: Any) -> dict[Any, str]:
            return {1: "integer key", "1": "string key"}

    out = render_yaml_preview(build_form_tree(M))

    assert out.startswith("<preview error:")
    assert "duplicate JSON key '1'" in out
    assert "raw: value" not in out


def test_render_yaml_preview_fallback_coerces_non_native_mapping_keys() -> None:
    class M(BaseModel):
        required_name: str
        values: dict[Decimal, str] = {Decimal("1.5"): "one point five"}

    out = render_yaml_preview(build_form_tree(M))

    assert not out.startswith("<preview error")
    data = YAML(typ="safe").load(out)
    assert data == {"values": {"1.5": "one point five"}}


def test_render_yaml_preview_fallback_masks_secret_mapping_keys_without_error() -> None:
    class M(BaseModel):
        required_name: str
        values: dict[SecretStr, str] = {
            SecretStr("alpha-key"): "alpha value",
            SecretStr("beta-key"): "beta value",
        }

    out = render_yaml_preview(build_form_tree(M))

    assert not out.startswith("<preview error")
    assert "alpha-key" not in out
    assert "beta-key" not in out
    data = YAML(typ="safe").load(out)
    assert data == {
        "values": {
            "**********": "alpha value",
            "**********#2": "beta value",
        }
    }
