"""JSON load + save for pydantic-studio.

JSON has no comment support (spec line 451 — accepted limitation).
``save_json`` uses ``model_dump_json(indent=2, by_alias=True)``.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic_studio.io._json_strict import load_strict_json
from pydantic_studio.io._shape import is_root_model_schema, require_mapping_output
from pydantic_studio.tree.builder import build_form_tree

if TYPE_CHECKING:
    from pydantic import BaseModel

    from pydantic_studio.tree.nodes import FormTree
    from pydantic_studio.types.registry import Registry


def load_json(
    path: str | Path,
    schema: type[BaseModel],
    *,
    registry: Registry | None = None,
) -> FormTree:
    """Load a JSON file into a FormTree bound to ``schema``.

    Raises:
        FileNotFoundError: if ``path`` does not exist.
        json.JSONDecodeError: if the file is malformed.
        ValueError: if a non-RootModel schema receives a non-object top-level value.
    """
    path = Path(path)
    with path.open("r", encoding="utf-8") as f:
        data = load_strict_json(f)
    if not isinstance(data, dict) and not is_root_model_schema(schema):
        msg = f"expected JSON object at top level, got {type(data).__name__}"
        raise ValueError(msg)
    return build_form_tree(schema, existing=data, registry=registry)


def save_json(tree: FormTree, path: str | Path) -> None:
    """Write a FormTree to a JSON file with indent=2.

    Raises:
        ValidationFailedError: if the tree is incomplete/invalid.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    data = tree.to_output_python(by_alias=True)
    if not is_root_model_schema(tree.schema_class):
        data = require_mapping_output(data, kind="JSON object")
    payload = json.dumps(
        data,
        indent=2,
        allow_nan=False,
    )

    fd, tmp = tempfile.mkstemp(prefix=".tmp-json-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise
