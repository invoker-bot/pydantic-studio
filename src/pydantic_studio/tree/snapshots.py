"""Snapshot serialization helpers used by FormTree.

A snapshot is the bytes from ``model_dump_json`` of a ``GroupNode``; the
snapshot ring lives on ``FormTree.snapshots``. ``draft_save`` /
``draft_load`` handle full-FormTree persistence to disk.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path as FsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pydantic import BaseModel

    from pydantic_studio.tree.nodes import FormTree, GroupNode
    from pydantic_studio.types.registry import Registry


def take(root: GroupNode) -> bytes:
    """Serialize a root node into a snapshot."""
    from pydantic_studio.tree.nodes import ANY_SNAPSHOT_CONTEXT_KEY

    return root.model_dump_json(
        context={ANY_SNAPSHOT_CONTEXT_KEY: True},
    ).encode("utf-8")


def restore(
    snapshot: bytes,
    schema: type[BaseModel] | None = None,
) -> GroupNode:
    """Reconstruct a root node from a snapshot."""
    from pydantic_studio.tree.nodes import (
        ANY_SNAPSHOT_CONTEXT_KEY,
        SCHEMA_CLASS_LOOKUP_CONTEXT_KEY,
        GroupNode,
        _attach_runtime_annotations_to_group,
        schema_class_lookup_context,
    )

    context: dict[str, object] = {ANY_SNAPSHOT_CONTEXT_KEY: True}
    if schema is not None:
        context[SCHEMA_CLASS_LOOKUP_CONTEXT_KEY] = schema_class_lookup_context(schema)
    root = GroupNode.model_validate_json(
        snapshot,
        context=context,
    )
    if schema is not None:
        _attach_runtime_annotations_to_group(root)
    return root


def draft_save(tree: FormTree, target: FsPath) -> None:
    """Atomically write the FormTree (excluding schema_class) to ``target``.

    ``schema_class`` is omitted because it is a Python type object with no
    JSON representation; ``draft_load`` re-attaches it from the caller's
    ``schema`` argument via validation context.
    """
    target = FsPath(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    from pydantic_studio.tree.nodes import ANY_SNAPSHOT_CONTEXT_KEY

    payload = tree.model_dump_json(
        exclude={"schema_class"},
        context={ANY_SNAPSHOT_CONTEXT_KEY: True},
    ).encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=".tmp-draft-", dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(payload)
        os.replace(tmp, target)
    except Exception:
        FsPath(tmp).unlink(missing_ok=True)
        raise


def draft_load(
    source: FsPath,
    schema: type[BaseModel],
    *,
    registry: Registry | None = None,
) -> FormTree:
    """Load a previously-saved draft and re-bind ``schema_class`` from ``schema``."""
    from pydantic_studio.tree.builder import default_registry
    from pydantic_studio.tree.nodes import (
        ANY_SNAPSHOT_CONTEXT_KEY,
        SCHEMA_CLASS_LOOKUP_CONTEXT_KEY,
        FormTree,
        schema_class_lookup_context,
    )

    raw = FsPath(source).read_bytes()
    tree = FormTree.model_validate_json(
        raw,
        context={
            "schema_class": schema,
            ANY_SNAPSHOT_CONTEXT_KEY: True,
            SCHEMA_CLASS_LOOKUP_CONTEXT_KEY: schema_class_lookup_context(schema),
        },
    )
    return tree.bind_registry(
        registry if registry is not None else default_registry()
    )
