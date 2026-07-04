from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, SecretStr, model_serializer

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
