"""Shared output-shape guards for regular config writers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast


def is_root_model_schema(schema: type[Any] | None) -> bool:
    return bool(getattr(schema, "__pydantic_root_model__", False))


def require_mapping_output(data: Any, *, kind: str) -> dict[str, Any]:
    """Return mapping-shaped writer output or raise a clear top-level error."""
    if not isinstance(data, Mapping):
        msg = f"expected {kind} at top level, got {type(data).__name__}"
        raise ValueError(msg)
    return cast("dict[str, Any]", dict(data))
