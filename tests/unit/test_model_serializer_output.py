from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel, SecretStr, field_serializer, model_serializer

from pydantic_studio import build_form_tree
from pydantic_studio.io.json_ import save_json


class _ModelSerializedPayload(BaseModel):
    payload: Any = {"secret": "raw"}
    blob: bytes = b"raw"
    token: SecretStr = SecretStr("raw")

    @model_serializer
    def serialize_model(self) -> dict[str, str]:
        return {
            "payload": "SER:any",
            "blob": "SER:bytes",
            "token": "SER:secret",
        }


class _NestedModelSerializedPayload(BaseModel):
    inner: _ModelSerializedPayload = _ModelSerializedPayload()
    name: str = "config"


class _ModelSerializedCollidingKeys(BaseModel):
    value: int = 1

    @model_serializer
    def serialize_model(self) -> dict[Any, str]:
        return {1: "integer key", "1": "string key"}


class _FieldSerializedCollidingKeys(BaseModel):
    payload: Any = {"raw": "value"}

    @field_serializer("payload")
    def serialize_payload(self, value: Any) -> dict[Any, str]:
        return {1: "integer key", "1": "string key"}


def test_save_json_preserves_root_model_serializer_output(tmp_path) -> None:
    out = tmp_path / "root-model-serializer.json"

    save_json(build_form_tree(_ModelSerializedPayload), out)

    assert json.loads(out.read_text(encoding="utf-8")) == {
        "payload": "SER:any",
        "blob": "SER:bytes",
        "token": "SER:secret",
    }


def test_save_json_preserves_nested_model_serializer_output(tmp_path) -> None:
    out = tmp_path / "nested-model-serializer.json"

    save_json(build_form_tree(_NestedModelSerializedPayload), out)

    assert json.loads(out.read_text(encoding="utf-8")) == {
        "inner": {
            "payload": "SER:any",
            "blob": "SER:bytes",
            "token": "SER:secret",
        },
        "name": "config",
    }


def test_save_json_rejects_model_serializer_keys_that_collapse_to_duplicates(
    tmp_path,
) -> None:
    out = tmp_path / "model-serializer-colliding-keys.json"

    with pytest.raises(ValueError, match="duplicate JSON key '1'"):
        save_json(build_form_tree(_ModelSerializedCollidingKeys), out)

    assert not out.exists()


def test_save_json_rejects_field_serializer_keys_that_collapse_to_duplicates(
    tmp_path,
) -> None:
    out = tmp_path / "field-serializer-colliding-keys.json"

    with pytest.raises(ValueError, match="duplicate JSON key '1'"):
        save_json(build_form_tree(_FieldSerializedCollidingKeys), out)

    assert not out.exists()
