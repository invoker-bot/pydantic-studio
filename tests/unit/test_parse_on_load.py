"""Parse-on-load: existing values for fields with transforming validators
must round-trip through the field's validator before entering the tree.

The motivating field report (HFT): ``Annotated[SecretStr,
PlainSerializer(encrypt), PlainValidator(decrypt)]``. ``load_yaml`` used
to copy the *ciphertext* into SecretNode.value; ``to_instance`` skipped
decryption (value already SecretStr) and ``model_dump`` re-encrypted —
every edit cycle wrapped secrets in another encryption layer.

The fixed contract: the tree holds the *runtime* representation for any
field whose metadata carries PlainValidator / BeforeValidator /
WrapValidator; saving re-applies the serializer exactly once.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, Self

import pytest
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    PlainSerializer,
    PlainValidator,
    SecretStr,
    field_serializer,
    field_validator,
    model_validator,
)

from pydantic_studio import build_form_tree, load_yaml, save_yaml
from pydantic_studio.tree.nodes import UnionNode


class _CodecError(RuntimeError):
    """Stands in for cryptography's InvalidToken (NOT a ValueError)."""


def _encode(plain: str) -> str:
    return f"ENC[{plain}]"


def _decode(token: str) -> str:
    if token.startswith("ENC[") and token.endswith("]"):
        return token[4:-1]
    raise _CodecError(f"not a token: {token!r}")


def _decrypt_secret(value: str | SecretStr) -> SecretStr:
    # Mirrors HFT's validator: runtime instances pass through untouched,
    # wire strings get decoded.
    if isinstance(value, SecretStr):
        return value
    return SecretStr(_decode(value))


_EncryptedSecret = Annotated[
    SecretStr,
    PlainSerializer(lambda s: _encode(s.get_secret_value()), return_type=str),
    PlainValidator(_decrypt_secret),
]


def _encode_bytes(value: bytes) -> str:
    return f"ENC_BYTES[{value.hex()}]"


def _decode_bytes(value: Any) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if isinstance(value, str) and value.startswith("ENC_BYTES[") and value.endswith("]"):
        return bytes.fromhex(value[10:-1])
    raise ValueError(f"not encoded bytes: {value!r}")


_EncryptedBytes = Annotated[
    bytes,
    PlainSerializer(lambda b: _encode_bytes(bytes(b)), return_type=str),
    PlainValidator(_decode_bytes),
]


class _Vault(BaseModel):
    api_key: _EncryptedSecret
    leverage: int = 1


class _ByteVault(BaseModel):
    blob: _EncryptedBytes
    leverage: int = 1


class _ByteKeyVault(BaseModel):
    blobs: dict[_EncryptedBytes, int]
    leverage: int = 1


class _FieldSerializedBytesVault(BaseModel):
    blob: bytes = b"\xde\xad\xbe\xef"
    leverage: int = 1

    @field_serializer("blob")
    def serialize_blob(self, value: bytes) -> str:
        return _encode_bytes(value)


_SerializedSecret = Annotated[
    SecretStr,
    PlainSerializer(lambda s: _encode(s.get_secret_value()), return_type=str),
]


class _SerializedSecretVault(BaseModel):
    api_key: _SerializedSecret = SecretStr("real")
    leverage: int = 1


class _FieldSerializedSecretVault(BaseModel):
    api_key: SecretStr = SecretStr("real")
    leverage: int = 1

    @field_serializer("api_key")
    def serialize_api_key(self, value: SecretStr) -> str:
        return _encode(value.get_secret_value())


class _OptionalVault(BaseModel):
    api_key: _EncryptedSecret | None = None
    leverage: int = 1


class _Outer(BaseModel):
    vault: _Vault
    note: str = ""


class _VaultList(BaseModel):
    api_keys: list[_EncryptedSecret]
    leverage: int = 1


class _VaultMap(BaseModel):
    api_keys: dict[str, _EncryptedSecret]
    leverage: int = 1


class _SecretKeyVault(BaseModel):
    api_keys: dict[_EncryptedSecret, int]
    leverage: int = 1


class _OptionalVaultList(BaseModel):
    api_keys: list[_EncryptedSecret | None]
    leverage: int = 1


class _OptionalVaultMap(BaseModel):
    api_keys: dict[str, _EncryptedSecret | None]
    leverage: int = 1


class _OptionalVaultTuple(BaseModel):
    api_keys: tuple[_EncryptedSecret | None, ...]
    leverage: int = 1


class _CredentialRef(BaseModel):
    name: str


class _SerializedEvent(BaseModel):
    at: datetime

    @field_serializer("at")
    def serialize_at(self, value: datetime) -> str:
        return value.strftime("%Y%m%d")


class _UnionSerializedEvent(BaseModel):
    event: str | _SerializedEvent


class _UnionVault(BaseModel):
    credential: _EncryptedSecret | _CredentialRef
    leverage: int = 1


class _UnionVaultList(BaseModel):
    credentials: list[_EncryptedSecret | _CredentialRef]
    leverage: int = 1


def _normalize(value: Any) -> str:
    return f"<{value}>" if not str(value).startswith("<") else str(value)


_NormalizedStr = Annotated[str, PlainValidator(_normalize)]


class _Normalizing(BaseModel):
    tag: _NormalizedStr = "<default>"


_AfterNormalizedStr = Annotated[str, AfterValidator(_normalize)]


class _AfterNormalizing(BaseModel):
    tag: _AfterNormalizedStr = "<default>"
    leverage: int = 1


class _FieldValidatorNormalizing(BaseModel):
    tag: str = "<default>"
    leverage: int = 1

    @field_validator("tag")
    @classmethod
    def normalize_tag(cls, value: str) -> str:
        return _normalize(value)


class _ModelValidatorNormalizing(BaseModel):
    tag: str = "<default>"
    leverage: int = 1

    @model_validator(mode="after")
    def normalize_tag(self) -> Self:
        self.tag = _normalize(self.tag)
        return self


class _ModelBeforeLegacyInput(BaseModel):
    model_config = ConfigDict(extra="ignore")

    tag: str = "<default>"
    leverage: int = 1

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_tag(cls, data: Any) -> Any:
        if isinstance(data, dict) and "tag" not in data and "legacy_tag" in data:
            return {**data, "tag": data["legacy_tag"]}
        return data


class _ModelValidatorTypeErrorOnExisting(BaseModel):
    tag: str = "<default>"
    leverage: int = 1

    @model_validator(mode="before")
    @classmethod
    def reject_blocked_tag(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("tag") == "blocked":
            raise TypeError("model validator exploded")
        return data


def test_existing_wire_value_is_parsed_into_runtime_form() -> None:
    tree = build_form_tree(_Vault, existing={"api_key": "ENC[real]"})
    assert tree._resolve_path("api_key").value == "real"


def test_single_serialization_after_load_edit_save_cycle() -> None:
    tree = build_form_tree(_Vault, existing={"api_key": "ENC[real]", "leverage": 3})
    tree.set_value("leverage", 5)  # the user only touches leverage
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["api_key"] == "ENC[real]", (
        f"expected single encoding, got {dumped['api_key']!r} "
        "(double-encoding regression)"
    )


def test_nested_group_fields_are_parsed_too() -> None:
    tree = build_form_tree(
        _Outer, existing={"vault": {"api_key": "ENC[nested]", "leverage": 2}}
    )
    assert tree._resolve_path("vault.api_key").value == "nested"
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["vault"]["api_key"] == "ENC[nested]"


def test_optional_transforming_value_is_parsed_too() -> None:
    tree = build_form_tree(
        _OptionalVault, existing={"api_key": "ENC[maybe]", "leverage": 2}
    )

    assert tree._resolve_path("api_key").value == "maybe"
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["api_key"] == "ENC[maybe]"


def test_sequence_items_with_transforming_validators_are_parsed_too() -> None:
    tree = build_form_tree(
        _VaultList, existing={"api_keys": ["ENC[first]"], "leverage": 2}
    )

    assert tree._resolve_path("api_keys[0]").value == "first"
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["api_keys"] == ["ENC[first]"]


def test_mapping_values_with_transforming_validators_are_parsed_too() -> None:
    tree = build_form_tree(
        _VaultMap, existing={"api_keys": {"primary": "ENC[first]"}, "leverage": 2}
    )
    api_keys = tree._resolve_path("api_keys")

    assert api_keys.entries[0][1].value == "first"
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["api_keys"] == {"primary": "ENC[first]"}


def test_optional_sequence_items_with_transforming_validators_are_parsed_too() -> None:
    tree = build_form_tree(
        _OptionalVaultList,
        existing={"api_keys": ["ENC[first]", None], "leverage": 2},
    )

    assert tree._resolve_path("api_keys[0]").value == "first"
    assert tree._resolve_path("api_keys[1]").value is None
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["api_keys"] == ["ENC[first]", None]


def test_optional_mapping_values_with_transforming_validators_are_parsed_too() -> None:
    tree = build_form_tree(
        _OptionalVaultMap,
        existing={"api_keys": {"primary": "ENC[first]", "empty": None}, "leverage": 2},
    )
    api_keys = tree._resolve_path("api_keys")

    assert api_keys.entries[0][1].value == "first"
    assert api_keys.entries[1][1].value is None
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["api_keys"] == {"primary": "ENC[first]", "empty": None}


def test_optional_tuple_items_with_transforming_validators_are_parsed_too() -> None:
    tree = build_form_tree(
        _OptionalVaultTuple,
        existing={"api_keys": ("ENC[first]", None), "leverage": 2},
    )

    assert tree._resolve_path("api_keys[0]").value == "first"
    assert tree._resolve_path("api_keys[1]").value is None
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["api_keys"] == ["ENC[first]", None]


def test_true_union_transforming_variant_is_preselected_from_wire_value() -> None:
    tree = build_form_tree(
        _UnionVault,
        existing={"credential": "ENC[union]", "leverage": 2},
    )
    credential = tree._resolve_path("credential")

    assert isinstance(credential, UnionNode)
    assert credential.selected_index == 0
    assert credential.selected is not None
    assert credential.selected.value == "union"
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["credential"] == "ENC[union]"


def test_true_union_transform_validation_error_keeps_raw_value_for_repair() -> None:
    def _strict(value: Any) -> str:
        if value == "bad":
            raise ValueError("nope")
        return str(value)

    class _StrictUnion(BaseModel):
        value: Annotated[str, PlainValidator(_strict)] | int

    tree = build_form_tree(_StrictUnion, existing={"value": "bad"})
    value = tree._resolve_path("value")

    assert isinstance(value, UnionNode)
    assert value.selected_index == 0
    assert value.selected is not None
    assert value.selected.value == "bad"


def test_sequence_true_union_transforming_variant_is_preselected() -> None:
    tree = build_form_tree(
        _UnionVaultList,
        existing={"credentials": ["ENC[first]"], "leverage": 2},
    )
    credential = tree._resolve_path("credentials[0]")

    assert isinstance(credential, UnionNode)
    assert credential.selected_index == 0
    assert credential.selected is not None
    assert credential.selected.value == "first"
    tree.set_value("leverage", 5)
    dumped = tree.to_instance().model_dump(mode="json")
    assert dumped["credentials"] == ["ENC[first]"]


def test_union_model_preselect_preserves_serializer_runtime_values() -> None:
    expected = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

    tree = build_form_tree(
        _UnionSerializedEvent,
        existing={"event": {"at": "2026-01-02T03:04:05Z"}},
    )

    event = tree._resolve_path("event")
    assert isinstance(event, UnionNode)
    assert event.selected_index == 1
    assert event.selected is not None
    at_node = event.selected.find("at")
    assert at_node.value == expected
    instance = tree.to_instance()
    assert isinstance(instance.event, _SerializedEvent)
    assert instance.event.at == expected
    assert instance.model_dump(mode="json")["event"]["at"] == "20260102"


def test_plain_validator_transform_applies_to_non_secret_types() -> None:
    tree = build_form_tree(_Normalizing, existing={"tag": "raw"})
    assert tree._resolve_path("tag").value == "<raw>"


def test_after_validator_transform_applies_to_existing_values() -> None:
    tree = build_form_tree(
        _AfterNormalizing,
        existing={"tag": "raw", "leverage": 2},
    )

    assert tree._resolve_path("tag").value == "<raw>"
    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True) == {"tag": "<raw>", "leverage": 5}


def test_field_validator_transform_applies_to_existing_values() -> None:
    tree = build_form_tree(
        _FieldValidatorNormalizing,
        existing={"tag": "raw", "leverage": 2},
    )

    assert tree._resolve_path("tag").value == "<raw>"
    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True) == {"tag": "<raw>", "leverage": 5}


def test_model_validator_transform_applies_to_existing_values() -> None:
    tree = build_form_tree(
        _ModelValidatorNormalizing,
        existing={"tag": "raw", "leverage": 2},
    )

    assert tree._resolve_path("tag").value == "<raw>"
    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True) == {"tag": "<raw>", "leverage": 5}


def test_model_before_validator_sees_legacy_existing_keys() -> None:
    tree = build_form_tree(
        _ModelBeforeLegacyInput,
        existing={"legacy_tag": "raw", "leverage": 2},
    )

    assert tree._resolve_path("tag").value == "raw"
    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True) == {"tag": "raw", "leverage": 5}


def test_model_validator_type_error_does_not_crash_existing_load() -> None:
    tree = build_form_tree(
        _ModelValidatorTypeErrorOnExisting,
        existing={"tag": "blocked", "leverage": 2},
    )

    assert tree._resolve_path("tag").value == "blocked"
    assert tree._resolve_path("leverage").value == 2


def test_transforming_bytes_output_preserves_schema_serializer() -> None:
    tree = build_form_tree(
        _ByteVault,
        existing={"blob": "ENC_BYTES[deadbeef]", "leverage": 2},
    )

    assert tree._resolve_path("blob").value == b"\xde\xad\xbe\xef"
    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True)["blob"] == "ENC_BYTES[deadbeef]"


def test_transforming_bytes_mapping_key_preserves_schema_serializer() -> None:
    tree = build_form_tree(
        _ByteKeyVault,
        existing={"blobs": {"ENC_BYTES[aa]": 1}, "leverage": 2},
    )

    blobs = tree._resolve_path("blobs")
    assert blobs.entries[0][0].value == b"\xaa"
    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True)["blobs"] == {"ENC_BYTES[aa]": 1}


def test_transforming_secret_mapping_key_preserves_schema_serializer(
    tmp_path,
) -> None:
    path = tmp_path / "vault.yaml"
    tree = build_form_tree(
        _SecretKeyVault,
        existing={"api_keys": {"ENC[primary]": 1}, "leverage": 2},
    )

    api_keys = tree._resolve_path("api_keys")
    assert api_keys.entries[0][0].value == "primary"
    tree.set_value("leverage", 5)
    save_yaml(tree, path)

    assert "ENC[primary]" in path.read_text(encoding="utf-8")
    reloaded = load_yaml(path, _SecretKeyVault)
    assert {
        key.get_secret_value(): value
        for key, value in reloaded.root.find("api_keys").to_python().items()
    } == {"primary": 1}


def test_bytes_field_serializer_output_is_not_overlaid_with_hex() -> None:
    tree = build_form_tree(_FieldSerializedBytesVault)

    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True)["blob"] == "ENC_BYTES[deadbeef]"


def test_serialized_secret_output_preserves_schema_serializer() -> None:
    tree = build_form_tree(_SerializedSecretVault)

    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True)["api_key"] == "ENC[real]"


def test_secret_field_serializer_output_is_not_overlaid_with_plaintext() -> None:
    tree = build_form_tree(_FieldSerializedSecretVault)

    tree.set_value("leverage", 5)
    assert tree.to_output_python(by_alias=True)["api_key"] == "ENC[real]"


def test_validation_error_falls_back_to_raw_value() -> None:
    def _strict(value: Any) -> str:
        if value == "bad":
            raise ValueError("nope")
        return str(value)

    class _Strict(BaseModel):
        tag: Annotated[str, PlainValidator(_strict)] = "ok"

    tree = build_form_tree(_Strict, existing={"tag": "bad"})
    # The user is repairing a broken file — show what's on disk as-is.
    assert tree._resolve_path("tag").value == "bad"


def test_non_validation_errors_propagate() -> None:
    with pytest.raises(_CodecError):
        build_form_tree(_Vault, existing={"api_key": "garbage-not-a-token"})


def test_fields_without_transforms_keep_raw_path() -> None:
    class _Plain(BaseModel):
        count: int = 1

    tree = build_form_tree(_Plain, existing={"count": 7})
    assert tree._resolve_path("count").value == 7


def test_model_instance_existing_uses_runtime_value_for_transform_fields() -> None:
    """The BaseModel-instance branch (union preselect path) must not
    re-serialize transform fields via model_dump — that re-encrypts."""
    from pydantic.fields import FieldInfo

    from pydantic_studio.tree.builder import default_registry

    instance = _Vault(api_key="ENC[live]", leverage=2)
    assert instance.api_key.get_secret_value() == "live"

    reg = default_registry()
    builder = reg.find(_Vault)
    node = builder.build(_Vault, FieldInfo(annotation=_Vault), instance)
    api_key_node = next(c for c in node.fields if c.name == "api_key")
    assert api_key_node.value == "live", (
        f"expected runtime plaintext, got {api_key_node.value!r} "
        "(model_dump re-serialization regression)"
    )


def test_yaml_end_to_end_no_double_encoding(tmp_path) -> None:
    """The literal downstream scenario: gen → edit (touch one field) →
    saved secret still decodes to the original plaintext in one step."""
    path = tmp_path / "vault.yaml"
    tree = build_form_tree(_Vault)
    tree.set_value("api_key", "real")
    save_yaml(tree, path)

    tree2 = load_yaml(path, _Vault)
    tree2.set_value("leverage", 9)
    save_yaml(tree2, path)

    tree3 = load_yaml(path, _Vault)
    assert tree3._resolve_path("api_key").value == "real"
    assert tree3._resolve_path("leverage").value == 9
