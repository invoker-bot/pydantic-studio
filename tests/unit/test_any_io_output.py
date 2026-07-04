from __future__ import annotations

import json
import tomllib
from typing import Annotated, Any

import pytest
from pydantic import BaseModel, PlainSerializer, RootModel, field_serializer

from pydantic_studio import build_form_tree, load_yaml


class _AnyConfig(BaseModel):
    payload: Any = None


_SerializedAny = Annotated[
    Any,
    PlainSerializer(lambda value: f"SER:{value['secret']}", return_type=str),
]


class _SerializedAnyConfig(BaseModel):
    payload: _SerializedAny = {"secret": "raw"}


class _FieldSerializedAnyConfig(BaseModel):
    payload: Any = {"secret": "raw"}

    @field_serializer("payload")
    def serialize_payload(self, value: Any) -> str:
        return f"SER:{value['secret']}"


class _OpaqueValue:
    def __str__(self) -> str:
        return "opaque-value"


def _tree_with_opaque_any():
    return build_form_tree(_AnyConfig, existing={"payload": _OpaqueValue()})


def _tree_with_non_finite_any():
    return build_form_tree(_AnyConfig, existing={"payload": float("nan")})


def _tree_with_colliding_any_mapping_keys():
    return build_form_tree(_AnyConfig, existing={"payload": {1: "integer key", "1": "string key"}})


def test_save_json_serializes_non_json_native_any_value(tmp_path) -> None:
    from pydantic_studio.io.json_ import save_json

    out = tmp_path / "config.json"

    save_json(_tree_with_opaque_any(), out)

    assert json.loads(out.read_text(encoding="utf-8")) == {"payload": "opaque-value"}


def test_save_json_preserves_annotated_any_serializer_output(tmp_path) -> None:
    from pydantic_studio.io.json_ import save_json

    out = tmp_path / "config.json"

    save_json(build_form_tree(_SerializedAnyConfig), out)

    assert json.loads(out.read_text(encoding="utf-8")) == {"payload": "SER:raw"}


def test_save_json_preserves_any_field_serializer_output(tmp_path) -> None:
    from pydantic_studio.io.json_ import save_json

    out = tmp_path / "config.json"

    save_json(build_form_tree(_FieldSerializedAnyConfig), out)

    assert json.loads(out.read_text(encoding="utf-8")) == {"payload": "SER:raw"}


def test_save_yaml_serializes_non_json_native_any_value(tmp_path) -> None:
    from pydantic_studio.io.yaml import save_yaml

    out = tmp_path / "config.yaml"

    save_yaml(_tree_with_opaque_any(), out)

    assert load_yaml(out, _AnyConfig).to_instance().payload == "opaque-value"


def test_save_toml_serializes_non_json_native_any_value(tmp_path) -> None:
    from pydantic_studio.io.toml import save_toml

    out = tmp_path / "config.toml"

    save_toml(_tree_with_opaque_any(), out)

    assert tomllib.loads(out.read_text(encoding="utf-8")) == {"payload": "opaque-value"}


def test_save_json_serializes_non_finite_any_value_as_text(tmp_path) -> None:
    from pydantic_studio.io.json_ import save_json

    out = tmp_path / "config.json"

    save_json(_tree_with_non_finite_any(), out)

    assert json.loads(out.read_text(encoding="utf-8")) == {"payload": "nan"}


def test_save_yaml_serializes_non_finite_any_value_as_text(tmp_path) -> None:
    from pydantic_studio.io.yaml import save_yaml

    out = tmp_path / "config.yaml"

    save_yaml(_tree_with_non_finite_any(), out)

    assert load_yaml(out, _AnyConfig).to_instance().payload == "nan"


def test_save_toml_serializes_non_finite_any_value_as_text(tmp_path) -> None:
    from pydantic_studio.io.toml import save_toml

    out = tmp_path / "config.toml"

    save_toml(_tree_with_non_finite_any(), out)

    assert tomllib.loads(out.read_text(encoding="utf-8")) == {"payload": "nan"}


def test_save_json_rejects_any_mapping_keys_that_collapse_to_duplicate_json_keys(
    tmp_path,
) -> None:
    from pydantic_studio.io.json_ import save_json

    out = tmp_path / "config.json"

    with pytest.raises(ValueError, match="duplicate JSON key"):
        save_json(_tree_with_colliding_any_mapping_keys(), out)

    assert not out.exists()


def test_save_json_rejects_root_model_any_mapping_keys_that_collapse_to_duplicates(
    tmp_path,
) -> None:
    from pydantic_studio.io.json_ import save_json

    class AnyRoot(RootModel[Any]):
        root: Any = None

    out = tmp_path / "config.json"
    tree = build_form_tree(
        AnyRoot,
        existing={1: "integer key", "1": "string key"},
    )

    with pytest.raises(ValueError, match="duplicate JSON key"):
        save_json(tree, out)

    assert not out.exists()
