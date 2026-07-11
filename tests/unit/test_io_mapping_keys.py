"""Cross-format persistence checks for typed mapping keys."""

from __future__ import annotations

import stat
from collections import deque
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import (
    BaseModel,
    Field,
    GetCoreSchemaHandler,
    SerializationInfo,
    field_serializer,
    field_validator,
    model_serializer,
)
from pydantic_core import core_schema

from pydantic_studio import build_form_tree, load_config, save_config

if TYPE_CHECKING:
    from pathlib import Path


class NestedTupleKeyConfig(BaseModel):
    routes: list[dict[tuple[int, int], str]] = Field(
        default_factory=lambda: [{(1, 2): "route"}],
    )


class ExcludedTupleKeyConfig(BaseModel):
    visible: str = "ok"
    hidden: dict[tuple[int, int], str] = Field(
        default_factory=lambda: {(1, 2): "not persisted"},
        exclude=True,
    )


class SerializedTupleKeyConfig(BaseModel):
    routes: dict[tuple[int, int], str] = Field(
        default_factory=lambda: {(1, 2): "route"},
    )

    @field_validator("routes", mode="before")
    @classmethod
    def restore_routes(cls, value: object) -> object:
        if isinstance(value, list):
            return {tuple(key): item for key, item in value}
        return value

    @field_serializer("routes", when_used="json")
    def serialize_routes(
        self,
        value: dict[tuple[int, int], str],
    ) -> list[list[object]]:
        return [[list(key), item] for key, item in value.items()]


class ValidatorRestoredTupleKeyConfig(BaseModel):
    routes: dict[tuple[int, int], str] = Field(
        default_factory=lambda: {(1, 2): "route"},
    )

    @field_validator("routes", mode="before")
    @classmethod
    def restore_string_keys(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        return {
            tuple(int(part) for part in key.split(","))
            if isinstance(key, str)
            else key: item
            for key, item in value.items()
        }


class AmbiguousTupleKeyConfig(BaseModel):
    routes: dict[tuple[int, int] | str, str] = Field(
        default_factory=lambda: {(1, 2): "route"},
    )


class AliasSensitiveTupleKeyConfig(BaseModel):
    routes: dict[tuple[int, int], str] = Field(
        default_factory=lambda: {(1, 2): "route"},
    )

    @field_validator("routes", mode="before")
    @classmethod
    def restore_routes(cls, value: object) -> object:
        if isinstance(value, list):
            return {tuple(key): item for key, item in value}
        return value

    @field_serializer("routes", when_used="json")
    def serialize_routes(
        self,
        value: dict[tuple[int, int], str],
        info: SerializationInfo,
    ) -> object:
        if info.by_alias:
            return {}
        return [[list(key), item] for key, item in value.items()]


class TruncatedTupleKeyListConfig(BaseModel):
    routes: list[dict[tuple[int, int], str]] = Field(
        default_factory=lambda: [{}, {(1, 2): "tail"}],
    )

    @field_serializer("routes", when_used="json")
    def serialize_routes(
        self,
        value: list[dict[tuple[int, int], str]],
    ) -> list[object]:
        return []


class DequeTupleKeyConfig(BaseModel):
    routes: deque[dict[tuple[int, int], str]] = Field(
        default_factory=lambda: deque([{(1, 2): "route"}]),
    )


class DroppingFieldSerializerConfig(BaseModel):
    routes: dict[tuple[int, int], str] = Field(default_factory=dict)

    @field_serializer("routes")
    def serialize_routes(
        self,
        value: dict[tuple[int, int], str],
    ) -> dict[str, str]:
        return {}


class DroppingModelSerializerConfig(BaseModel):
    routes: dict[tuple[int, int], str] = Field(default_factory=dict)

    @model_serializer
    def serialize_model(self) -> dict[str, object]:
        return {"routes": {}}


class TupleMappingWrapper:
    def __init__(self, mapping: dict[tuple[int, int], str]) -> None:
        self.mapping = dict(mapping)

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source: object,
        _handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_wrap_validator_function(
            cls._validate,
            core_schema.dict_schema(
                core_schema.tuple_schema(
                    [core_schema.int_schema(), core_schema.int_schema()],
                ),
                core_schema.str_schema(),
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda value: value.mapping,
            ),
        )

    @classmethod
    def _validate(cls, value: object, handler: Any) -> TupleMappingWrapper:
        if isinstance(value, cls):
            return value
        return cls(handler(value))


class TupleMappingListWrapper:
    def __init__(self, items: list[dict[tuple[int, int], str]]) -> None:
        self.items = list(items)

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source: object,
        _handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        mapping_schema = core_schema.dict_schema(
            core_schema.tuple_schema(
                [core_schema.int_schema(), core_schema.int_schema()],
            ),
            core_schema.str_schema(),
        )
        return core_schema.no_info_wrap_validator_function(
            cls._validate,
            core_schema.list_schema(mapping_schema),
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda value: value.items,
            ),
        )

    @classmethod
    def _validate(cls, value: object, handler: Any) -> TupleMappingListWrapper:
        if isinstance(value, cls):
            return value
        return cls(handler(value))


class UnserializedTupleMappingWrapper:
    def __init__(self, mapping: dict[tuple[int, int], str]) -> None:
        self.mapping = dict(mapping)

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source: object,
        _handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_wrap_validator_function(
            cls._validate,
            core_schema.dict_schema(
                core_schema.tuple_schema(
                    [core_schema.int_schema(), core_schema.int_schema()],
                ),
                core_schema.str_schema(),
            ),
        )

    @classmethod
    def _validate(cls, value: object, handler: Any) -> UnserializedTupleMappingWrapper:
        if isinstance(value, cls):
            return value
        return cls(handler(value))


class UnserializedTupleMappingListWrapper:
    def __init__(self, items: list[dict[tuple[int, int], str]]) -> None:
        self.items = list(items)

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source: object,
        _handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        mapping_schema = core_schema.dict_schema(
            core_schema.tuple_schema(
                [core_schema.int_schema(), core_schema.int_schema()],
            ),
            core_schema.str_schema(),
        )
        return core_schema.no_info_wrap_validator_function(
            cls._validate,
            core_schema.list_schema(mapping_schema),
        )

    @classmethod
    def _validate(
        cls,
        value: object,
        handler: Any,
    ) -> UnserializedTupleMappingListWrapper:
        if isinstance(value, cls):
            return value
        return cls(handler(value))


class DroppingTupleMappingWrapper:
    def __init__(self, mapping: dict[tuple[int, int], str]) -> None:
        self.mapping = dict(mapping)

    @classmethod
    def __get_pydantic_core_schema__(
        cls,
        _source: object,
        _handler: GetCoreSchemaHandler,
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_wrap_validator_function(
            cls._validate,
            core_schema.dict_schema(
                core_schema.tuple_schema(
                    [core_schema.int_schema(), core_schema.int_schema()],
                ),
                core_schema.str_schema(),
            ),
            serialization=core_schema.plain_serializer_function_ser_schema(
                lambda _value: {},
            ),
        )

    @classmethod
    def _validate(cls, value: object, handler: Any) -> DroppingTupleMappingWrapper:
        if isinstance(value, cls):
            return value
        return cls(handler(value))


class WrappedTupleMappingConfig(BaseModel):
    routes: TupleMappingWrapper


class WrappedTupleMappingListConfig(BaseModel):
    routes: TupleMappingListWrapper


class UnserializedWrappedTupleMappingConfig(BaseModel):
    routes: UnserializedTupleMappingWrapper


class UnserializedWrappedTupleMappingListConfig(BaseModel):
    routes: UnserializedTupleMappingListWrapper


class DroppingWrappedTupleMappingConfig(BaseModel):
    routes: DroppingTupleMappingWrapper


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_lossy_tuple_mapping_keys_before_replacing_target(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    original = b"existing configuration\n"
    target.write_bytes(original)
    target.chmod(0o640)

    with pytest.raises(
        ValueError,
        match=r"routes\[0\].*mapping key \(1, 2\).*cannot round-trip",
    ):
        save_config(build_form_tree(NestedTupleKeyConfig), target)

    assert target.read_bytes() == original
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert list(tmp_path.glob(".tmp-*")) == []


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_ignores_lossy_tuple_keys_in_excluded_fields(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"

    save_config(build_form_tree(ExcludedTupleKeyConfig), target)

    reloaded = load_config(target, ExcludedTupleKeyConfig).to_instance()
    assert reloaded.visible == "ok"


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_honors_reversible_tuple_mapping_serializer(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"

    save_config(build_form_tree(SerializedTupleKeyConfig), target)

    assert load_config(target, SerializedTupleKeyConfig).to_instance().routes == {
        (1, 2): "route",
    }


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_honors_validator_that_restores_projected_tuple_keys(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"

    save_config(build_form_tree(ValidatorRestoredTupleKeyConfig), target)

    assert load_config(
        target,
        ValidatorRestoredTupleKeyConfig,
    ).to_instance().routes == {(1, 2): "route"}


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_tuple_key_when_union_reloads_projection_as_string(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"

    with pytest.raises(
        ValueError,
        match=r"routes.*mapping key \(1, 2\).*cannot round-trip",
    ):
        save_config(build_form_tree(AmbiguousTupleKeyConfig), target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_checks_alias_mode_used_by_writers(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"

    with pytest.raises(ValueError, match=r"routes.*mapping key \(1, 2\)"):
        save_config(build_form_tree(AliasSensitiveTupleKeyConfig), target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_tuple_mapping_in_truncated_sequence_tail(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"

    with pytest.raises(
        ValueError,
        match=r"routes\[1\].*mapping key \(1, 2\)",
    ):
        save_config(build_form_tree(TruncatedTupleKeyListConfig), target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_tuple_mapping_inside_deque(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"

    with pytest.raises(
        ValueError,
        match=r"routes\[0\].*mapping key \(1, 2\)",
    ):
        save_config(build_form_tree(DequeTupleKeyConfig), target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_field_serializer_that_drops_tuple_mapping(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    tree = build_form_tree(
        DroppingFieldSerializerConfig,
        existing={"routes": {(1, 2): "route"}},
    )

    with pytest.raises(ValueError, match=r"routes.*mapping key \(1, 2\)"):
        save_config(tree, target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_model_serializer_that_drops_tuple_mapping(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    tree = build_form_tree(
        DroppingModelSerializerConfig,
        existing={"routes": {(1, 2): "route"}},
    )

    with pytest.raises(ValueError, match=r"routes.*mapping key \(1, 2\)"):
        save_config(tree, target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_tuple_mapping_in_core_schema_dict_wrapper(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    tree = build_form_tree(
        WrappedTupleMappingConfig,
        existing={"routes": {(1, 2): "route"}},
    )

    with pytest.raises(ValueError, match=r"routes.*mapping key \(1, 2\)"):
        save_config(tree, target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_tuple_mapping_in_core_schema_list_wrapper(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    tree = build_form_tree(
        WrappedTupleMappingListConfig,
        existing={"routes": [{(1, 2): "route"}]},
    )

    with pytest.raises(
        ValueError,
        match=r"routes\[0\].*mapping key \(1, 2\)",
    ):
        save_config(tree, target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_tuple_mapping_in_unserialized_core_schema_dict_wrapper(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    tree = build_form_tree(
        UnserializedWrappedTupleMappingConfig,
        existing={"routes": {(1, 2): "route"}},
    )

    with pytest.raises(ValueError, match=r"routes.*mapping key \(1, 2\)"):
        save_config(tree, target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_tuple_mapping_in_unserialized_core_schema_list_wrapper(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    tree = build_form_tree(
        UnserializedWrappedTupleMappingListConfig,
        existing={"routes": [{(1, 2): "route"}]},
    )

    with pytest.raises(
        ValueError,
        match=r"routes\[0\].*mapping key \(1, 2\)",
    ):
        save_config(tree, target)

    assert not target.exists()


@pytest.mark.parametrize("suffix", [".json", ".yaml", ".toml"])
def test_save_rejects_core_schema_serializer_that_drops_tuple_mapping(
    tmp_path: Path,
    suffix: str,
) -> None:
    target = tmp_path / f"config{suffix}"
    tree = build_form_tree(
        DroppingWrappedTupleMappingConfig,
        existing={"routes": {(1, 2): "route"}},
    )

    with pytest.raises(ValueError, match=r"routes.*mapping key \(1, 2\)"):
        save_config(tree, target)

    assert not target.exists()
