"""Shared editing-session lifecycle for renderers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import ValidationError

from pydantic_studio.exceptions import ValidationFailedError
from pydantic_studio.outcome import EditOutcome
from pydantic_studio.tree.paths import Path as TreePath

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pydantic_studio.tree.nodes import FormTree


@dataclass(frozen=True)
class SubmitResult:
    """Result of an explicit submit attempt."""

    ok: bool
    outcome: EditOutcome | None = None
    errors: tuple[str, ...] = ()
    paths: tuple[str, ...] = ()


class EditSession:
    """Renderer-neutral edit session state.

    Renderers own pixels and input handling. This object owns the shared tree,
    readonly paths, dirty tracking, and submit/cancel outcome.
    """

    def __init__(
        self,
        tree: FormTree,
        save_path: str | Path | None = None,
        readonly_paths: Iterable[str] = (),
    ) -> None:
        self.tree = tree
        self.save_path = Path(save_path) if save_path is not None else None
        self.readonly_paths = _validate_readonly_paths(readonly_paths)
        self.outcome: EditOutcome | None = None
        self._initial_state = _session_state(tree)

    @property
    def dirty(self) -> bool:
        return not _session_states_equal(_session_state(self.tree), self._initial_state)

    @property
    def submitted(self) -> bool:
        return self.outcome == EditOutcome("submitted")

    @property
    def cancelled(self) -> bool:
        return self.outcome == EditOutcome("cancelled")

    @property
    def done(self) -> bool:
        return self.outcome is not None

    def submit(self) -> SubmitResult:
        """Validate and optionally persist the current tree."""
        from pydantic_studio import save_config

        if self.submitted:
            return SubmitResult(ok=True, outcome=self.outcome)
        if self.cancelled:
            return SubmitResult(
                ok=False,
                outcome=self.outcome,
                errors=("session already cancelled",),
            )

        try:
            if self.save_path is not None:
                try:
                    save_config(self.tree, self.save_path)
                except (OSError, TypeError, ValueError) as exc:
                    return SubmitResult(
                        ok=False,
                        errors=(f"could not save to {self.save_path}: {exc}",),
                    )
            else:
                self.tree.to_output_python(by_alias=True)
        except ValidationFailedError as exc:
            return SubmitResult(
                ok=False,
                errors=tuple(exc.errors),
                paths=tuple(exc.paths),
            )
        except ValidationError as exc:
            errors = tuple(str(err) for err in exc.errors())
            paths = tuple(
                ".".join(str(part) for part in err.get("loc", ()))
                for err in exc.errors()
            )
            return SubmitResult(ok=False, errors=errors, paths=paths)
        except (ValueError, TypeError) as exc:
            return SubmitResult(ok=False, errors=(str(exc),))

        self._initial_state = _session_state(self.tree)
        self.outcome = EditOutcome("submitted")
        return SubmitResult(ok=True, outcome=self.outcome)

    def cancel(self) -> EditOutcome:
        if self.outcome is None:
            self.outcome = EditOutcome("cancelled")
        return self.outcome


def _validate_readonly_paths(readonly_paths: Iterable[str]) -> frozenset[str]:
    if isinstance(readonly_paths, str):
        msg = "read-only paths must be an iterable of path strings, not a string"
        raise ValueError(msg)
    validated: set[str] = set()
    for readonly_path in readonly_paths:
        if not isinstance(readonly_path, str):
            msg = f"read-only path must be a string, got {type(readonly_path).__name__}"
            raise ValueError(msg)
        try:
            TreePath.parse(readonly_path)
        except ValueError as exc:
            msg = f"invalid read-only path {readonly_path!r}: {exc}"
            raise ValueError(msg) from exc
        validated.add(readonly_path)
    return frozenset(validated)


def _session_state(tree: FormTree) -> object:
    return (_schema_session_state(tree), _copy_session_state(tree.to_python()))


def _session_states_equal(left: object, right: object) -> bool:
    if left is right:
        return True
    try:
        result = left == right
    except Exception:
        return False
    if isinstance(result, bool):
        return result
    try:
        return bool(result)
    except Exception:
        return False


def _schema_session_state(tree: FormTree) -> object:
    schema_class = tree.schema_class
    schema_identity = (
        None
        if schema_class is None
        else (schema_class, tree.schema_name)
    )
    if tree.variant is None:
        return (schema_identity, None)
    return (
        schema_identity,
        tree.variant.selected_id,
        tree.variant.discriminator,
        tree.variant.persistence,
    )


def _copy_session_state(value: object) -> object:
    if isinstance(value, Mapping):
        return {
            _copy_session_state(key): _copy_session_state(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_copy_session_state(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_copy_session_state(item) for item in value)
    if isinstance(value, set):
        return {_copy_session_state(item) for item in value}
    if isinstance(value, frozenset):
        return frozenset(_copy_session_state(item) for item in value)
    return value


def _reject_session_parameter_conflicts(
    owner: str,
    session: EditSession | None,
    *,
    tree: object | None,
    save_path: object | None,
    readonly_paths: object,
) -> None:
    if session is None:
        return
    conflicts: list[str] = []
    if tree is not None:
        conflicts.append("tree")
    if save_path is not None:
        conflicts.append("save_path")
    if readonly_paths != ():
        conflicts.append("readonly_paths")
    if conflicts:
        joined = ", ".join(conflicts)
        msg = (
            f"{owner} received session plus {joined}; pass tree, save_path, "
            "and readonly_paths to EditSession instead"
        )
        raise TypeError(msg)
