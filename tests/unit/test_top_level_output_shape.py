from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel, model_serializer

from pydantic_studio import build_form_tree, save_json, save_toml, save_yaml

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


class _ListSerializedConfig(BaseModel):
    value: int = 1

    @model_serializer
    def serialize_model(self) -> list[int]:
        return [self.value]


@pytest.mark.parametrize(
    ("save_func", "suffix"),
    [
        (save_json, ".json"),
        (save_toml, ".toml"),
        (save_yaml, ".yaml"),
    ],
)
def test_regular_writers_reject_non_mapping_root_output(
    save_func: Callable[[Any, str | Path], None],
    suffix: str,
    tmp_path: Path,
) -> None:
    out = tmp_path / f"config{suffix}"

    with pytest.raises(ValueError, match=r"expected .* at top level, got list"):
        save_func(build_form_tree(_ListSerializedConfig), out)

    assert not out.exists()
