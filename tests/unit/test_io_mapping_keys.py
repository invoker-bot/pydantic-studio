"""Cross-format persistence checks for typed mapping keys."""

from __future__ import annotations

import stat
from typing import TYPE_CHECKING

import pytest
from pydantic import BaseModel, Field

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
